#!/usr/bin/env python3
"""Serial Wiki-only backfill of the reviewed retained library.

Default is a read-only plan. --apply restores the existing Wiki low-load
settings and submits one guarded/idempotent source at a time. Never reparses,
rebuilds embeddings, disables existing Wiki, deletes records, or restarts any
service. An error stops further submissions; already queued work may finish.
"""
import argparse
import datetime as dt
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import time
import urllib.request
import uuid

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("wiki_backfill", ROOT / "scripts/research-wiki-backfill.py")
ops = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ops)
KB = ops.EXPECTED_KB
RUN = ROOT / ".research-private/wiki-full-backfill-20261024"


def preserved(before, after):
    """New user uploads are reported separately; never erase or adopt them silently."""
    result = ops.compare_sources(before, after)
    if any(v["missing_ids"] or v["changed_ids"] for v in result.values()):
        raise ops.SafeError("existing source/index rows changed; stop submissions and inspect snapshots")
    return result


def validate_config(kb):
    strategy = kb.get("indexing_strategy") or {}
    if kb.get("type") != "document" or (kb.get("wiki_config") or {}).get("research_only"):
        raise ops.SafeError("only the retained ordinary document library is permitted")
    if not all(strategy.get(k) for k in ("wiki_enabled", "vector_enabled", "keyword_enabled")):
        raise ops.SafeError("existing Wiki/vector/keyword paths must all remain enabled")


def require_bindings(kb, baseline):
    for key in ("embedding_model_id", "summary_model_id", "chunking_config"):
        if kb.get(key) != baseline.get(key):
            raise ops.SafeError("a source/model setting changed during backfill: " + key)
    if (kb.get("wiki_config") or {}).get("synthesis_model_id") != (baseline.get("wiki_config") or {}).get("synthesis_model_id"):
        raise ops.SafeError("Wiki synthesis model changed during backfill")


def require_limits(kb, baseline=None):
    validate_config(kb)
    if baseline is not None:
        require_bindings(kb, baseline)
    if any((kb.get("wiki_config") or {}).get(k) != v for k, v in ops.LOW_LOAD.items()):
        raise ops.SafeError("Wiki low-load settings changed; stop before submitting another source")


def all_pages(api):
    pages = []
    for n in range(1, 101):
        data = api.request("GET", f"/knowledgebase/{KB}/wiki/pages?page={n}&page_size=100")
        batch = data.get("pages") or []
        pages.extend(batch)
        if n >= data.get("total_pages", 1) or not batch:
            return pages
    raise ops.SafeError("Wiki listing exceeded bounded pagination")


def resource_guard():
    host_free = shutil.disk_usage("/System/Volumes/Data").free
    r = subprocess.run(["colima", "ssh", "--", "df", "-Pk", "/var/lib/docker"],
                       capture_output=True, text=True, timeout=20, check=True)
    disk = r.stdout.strip().splitlines()[-1].split()
    vm_free, vm_percent = int(disk[3]) * 1024, int(disk[4].rstrip("%"))
    r = subprocess.run(["colima", "ssh", "--", "free", "-b"],
                       capture_output=True, text=True, timeout=20, check=True)
    mem = next(line.split() for line in r.stdout.splitlines() if line.startswith("Mem:"))
    available_memory = int(mem[-1])
    health = []
    for name in ("context-workspace-app", "context-workspace-postgres", "context-workspace-docreader",
                 "research-embedding", "research-embedding-ingest"):
        r = subprocess.run(["docker", "inspect", "--format", "{{json .State}}", name],
                           capture_output=True, text=True, timeout=10, check=True)
        state = json.loads(r.stdout)
        health.append({"name": name, "running": state["Running"],
                       "health": (state.get("Health") or {}).get("Status")})
    request = urllib.request.Request("http://127.0.0.1:8091/api/v1/auth/config",
                                     headers={"X-Forwarded-Proto": "https"})
    with urllib.request.build_opener(ops.NoRedirect()).open(request, timeout=8) as response:
        config = json.load(response)
        gateway_ok = response.status == 200 and config.get("registration_mode") in ("invite_register", "invite_only")
    result = {"checked_at": ops.now(), "host_free_bytes": host_free, "vm_free_bytes": vm_free,
              "vm_used_percent": vm_percent, "available_memory_bytes": available_memory,
              "gateway_ok": gateway_ok, "containers": health}
    if (host_free < 10 * 1024**3 or vm_free < 5 * 1024**3 or vm_percent >= 92 or
            available_memory < 512 * 1024**2 or not gateway_ok or
            not all(c["running"] and c["health"] in (None, "healthy") for c in health)):
        raise ops.SafeError("resource/service guard reached; no further Wiki source will be submitted")
    return result


def background_limit_guard(model_id):
    model_id = str(uuid.UUID(model_id))
    rows = ops.sql("SELECT json_build_object('max_concurrency',parameters->'max_concurrency') "
                   f"FROM models WHERE id='{model_id}' AND deleted_at IS NULL;")
    limit = (rows[0].get("max_concurrency") if rows else None)
    if not isinstance(limit, int) or not 1 <= limit <= 2:
        raise ops.SafeError("existing synthesis model background concurrency is no longer bounded by 2")
    runtime = subprocess.run(["docker", "inspect", "--format", "{{json .Config.Env}}", "context-workspace-app"],
                             capture_output=True, text=True, timeout=8, check=True)
    env = dict(value.split("=", 1) for value in json.loads(runtime.stdout) if "=" in value)
    password, user = env.get("REDIS_PASSWORD", ""), env.get("REDIS_USERNAME", "")
    if "\n" in password or "\n" in user:
        raise ops.SafeError("unsupported Redis authentication configuration")
    # Credentials remain in process memory/stdin, never in argv or artifacts.
    shell = 'IFS= read -r REDISCLI_AUTH; export REDISCLI_AUTH; IFS= read -r redis_user; if [ -n "$redis_user" ]; then exec redis-cli --user "$redis_user" ping; else exec redis-cli ping; fi'
    result = subprocess.run(["docker", "exec", "-i", "context-workspace-redis", "sh", "-c", shell],
                            input=password + "\n" + user + "\n", capture_output=True, text=True, timeout=8, check=True)
    if result.stdout.strip() != "PONG":
        raise ops.SafeError("background concurrency Redis is unavailable; stop before submitting")
    return {"background_model_limit": limit, "redis_ping": "PONG"}


def wait_complete(api, document, initial, folder, timeout, interval):
    until = time.monotonic() + timeout
    stable = 0
    while time.monotonic() < until:
        queue = ops.progress(document)
        pages = api.matching_pages(document)
        ops.private_json(folder / "progress.json", {"captured_at": ops.now(), "queue": queue, "pages": pages})
        if queue["dead_letter_max_id"] > initial["dead_letter_max_id"]:
            raise ops.SafeError("new Wiki dead letter; stop further submissions, preserve existing Wiki")
        complete = any(p["slug"] == "summary/" + document and p["status"] == "published" and
                       p["content_chars"] > 0 for p in pages)
        quiet = queue["pending_ingest"] == queue["pending_finalize"] == 0
        stable = stable + 1 if complete and quiet else 0
        if stable >= 2:
            return pages
        time.sleep(interval)
    raise ops.SafeError("Wiki source exceeded wait budget; preserve queued work and existing Wiki")


def run(args):
    api = ops.API(args.auth_file)
    kb = api.kb()
    validate_config(kb)
    current = ops.snapshot()
    docs = sorted(current["documents"], key=lambda d: (d["text_chars"], d["id"]))
    if not docs or any(d["parse_status"] != "completed" or d["enable_status"] != "enabled" or
                       d["pending_subtasks_count"] != 0 or d["chunk_count"] == 0 for d in docs):
        raise ops.SafeError("all inventoried sources must be completed, enabled and idle before backfill")
    pages = all_pages(api)
    summaries = {p["slug"][8:] for p in pages if p.get("page_type") == "summary" and
                 p["slug"].startswith("summary/") and p.get("status") == "published"}
    model = (kb.get("wiki_config") or {}).get("synthesis_model_id")
    if not model:
        raise ops.SafeError("use the existing Wiki synthesis model; no new model is configured")
    plan = {"status": "plan", "knowledge_base_id": KB, "source_ids": [d["id"] for d in docs],
            "existing_summary_sources": sorted(summaries), "missing_source_count": sum(d["id"] not in summaries for d in docs),
            "counts": {k: len(v) for k, v in current["fingerprints"].items()},
            "limits": ops.LOW_LOAD, "model_id": model, "resource_check": resource_guard(),
            "background_limit": background_limit_guard(model),
            "embedding_rebuild_requested": False, "reparse_requested": False,
            "failure_policy": "stop further submissions; leave existing Wiki enabled and preserve all data",
            "concurrency_note": "one source/batch/map/reduce/inflight; deployed citation subpass has a separate cap of 4 plus the parallel summary"}
    if not args.apply:
        print(json.dumps(plan, ensure_ascii=False, indent=2))
        return
    RUN.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (RUN / ".lock").open("a") as lock:
        os.chmod(RUN / ".lock", 0o600)
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        before_path = RUN / "before.json"
        before = ops.read_private(before_path) if before_path.exists() else current
        checks = preserved(before, current)
        if any(v["added_ids"] for v in checks.values()):
            raise ops.SafeError("new user sources appeared since inventory; review additions before expanding this batch")
        if not before_path.exists():
            ops.private_json(before_path, before)
        for name, value in [("plan.json", plan), ("kb-before.json", kb), ("wiki-before.json", pages)]:
            if not (RUN / name).exists():
                ops.private_json(RUN / name, value)
        initial = ops.progress(docs[0]["id"])
        if initial["pending_ingest"] or initial["pending_finalize"]:
            raise ops.SafeError("existing Wiki queue has work; let it drain before this serial rollout")
        report = {"started_at": ops.now(), "knowledge_base_id": KB, "status": "running", "documents": [],
                  "embedding_rebuild_requested": False, "reparse_requested": False, "service_restarts": 0}
        try:
            # One preserving configuration update, not one update per document.
            require_bindings(api.kb(), kb)
            api.set_wiki(True, model)
            require_limits(api.kb(), kb)
            for doc in docs:
                folder = RUN / "sources" / doc["id"]
                require_limits(api.kb(), kb)
                preserved(before, ops.snapshot())
                resources = {**resource_guard(), **background_limit_guard(model)}
                ops.private_json(folder / "resources-before.json", resources)
                queue = ops.progress(doc["id"])
                if queue["pending_ingest"] or queue["pending_finalize"]:
                    raise ops.SafeError("another Wiki operation is active; stop before adding concurrent work")
                state = {"knowledge_id": doc["id"], "phase": "submitting", "started_at": ops.now()}
                ops.private_json(folder / "state.json", state)
                acceptance = ops.submit_ingest(api, doc["id"], state, folder / "state.json")
                found = wait_complete(api, doc["id"], queue, folder, args.timeout, args.poll_interval)
                # This second idempotent call checks the stored snapshot through
                # the application's own freshness check, without starting a new job.
                verified = api.request("POST", f"/knowledge-bases/{KB}/wiki/ingest", {"knowledge_ids": [doc["id"]]})
                if verified.get("status") != "already_generated" or verified.get("needs_refresh"):
                    raise ops.SafeError("generated summary did not pass server-side source freshness verification")
                checks = preserved(before, ops.snapshot())
                state.update({"phase": "completed", "completed_at": ops.now(), "acceptance": acceptance,
                              "page_count": len(found), "freshness_verified": True})
                ops.private_json(folder / "state.json", state)
                report["documents"].append({k: state[k] for k in ("knowledge_id", "acceptance", "page_count", "freshness_verified")})
                ops.private_json(RUN / "state.json", report)
                print(json.dumps({"completed": len(report["documents"]), "total": len(docs),
                                  "knowledge_id": doc["id"], "status": acceptance["status"],
                                  "source_pages": len(found)}, ensure_ascii=False), flush=True)
                time.sleep(args.cooldown)
            after = ops.snapshot()
            report.update({"status": "completed", "completed_at": ops.now(), "source_checks": preserved(before, after),
                           "queue": ops.progress(docs[-1]["id"]), "resources_after": resource_guard()})
            ops.private_json(RUN / "after.json", after)
            ops.private_json(RUN / "wiki-after.json", all_pages(api))
        except (Exception, KeyboardInterrupt) as error:
            report.update({"status": "stopped", "stopped_at": ops.now(),
                           "reason": str(error) if isinstance(error, ops.SafeError) else type(error).__name__,
                           "existing_wiki_left_enabled": True, "pending_work_may_finish": True})
            ops.private_json(RUN / "state.json", report)
            raise
        finally:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
        ops.private_json(RUN / "state.json", report)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--auth-file", type=Path, default=ROOT / ".research-private/wiki-rag-auth.json")
    parser.add_argument("--output", type=Path, default=ROOT / "artifacts/research/wiki-full-backfill-20261024/backfill-result.json")
    parser.add_argument("--timeout", type=int, default=1200, help="maximum wait seconds per source")
    parser.add_argument("--poll-interval", type=int, default=10)
    parser.add_argument("--cooldown", type=int, default=10)
    args = parser.parse_args()
    if args.timeout < 30 or args.poll_interval < 5 or args.cooldown < 5:
        raise ops.SafeError("timeouts and cooldown must remain bounded and low-load")
    run(args)


if __name__ == "__main__":
    try:
        main()
    except (Exception, KeyboardInterrupt) as error:
        print(json.dumps({"status": "stopped", "reason": str(error) if isinstance(error, ops.SafeError)
                          else type(error).__name__}, ensure_ascii=False))
        raise SystemExit(1)
