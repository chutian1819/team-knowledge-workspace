#!/usr/bin/env python3
"""Enable one existing document's Wiki without reparsing or rebuilding its index.

Default is a read-only plan, including exact source/chunk/vector fingerprints.
An operator must pass --apply, --kb-id, --knowledge-id and --model-id to start
generation. Only the reviewed production KB/tenant is accepted. Authentication
comes from a private JSON file (token, tenant_id, optional base_url) or an actor
in an existing private state file; credentials and document text are not logged.

Uses the application's guarded Wiki-only ingest API. Never writes SQL or Redis.
On failure it disables Wiki through the KB API; saved/generated pages remain.
The durable run directory makes an interrupted submission resumable. Reusing a
failed run requires --retry-failed explicitly. --action disable --apply stops
future Wiki work and hides Wiki retrieval; it does not cancel an in-flight LLM
request. The worker must recheck the Wiki switch before publishing.
"""
from __future__ import annotations

import argparse
import copy
import datetime as dt
import fcntl
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

ROOT = Path(__file__).resolve().parents[1]
EXPECTED_KB = "5f053b86-ee3e-54b0-bcc8-e389cf8080af"
EXPECTED_TENANT = 10002
EXPECTED_COUNTS = {"knowledges": 7, "chunks": 223, "embeddings": 223}
LOW_LOAD = {"ingest_batch_size": 1, "ingest_map_parallel": 1,
            "ingest_reduce_parallel": 1, "ingest_max_inflight": 1,
            "max_pages_per_ingest": 3, "extraction_granularity": "focused"}
TRIGGER_POST_ATTEMPTS = 3
TRIGGER_RETRY_INTERVAL = 5


class SafeError(RuntimeError):
    """Messages are deliberately content-free and safe for the terminal."""


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, file_pointer, code, message, headers, new_url):
        raise SafeError("loopback API redirects are not permitted")


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat()


def private_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(path.parent, 0o700)
    fd, temporary = tempfile.mkstemp(prefix=".wiki-", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as handle:
            os.fchmod(handle.fileno(), 0o600)
            json.dump(value, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def read_private(path):
    path = Path(path)
    if path.is_symlink() or not path.is_file() or stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise SafeError("private JSON file must be a regular owner-only file (0600)")
    return json.loads(path.read_text())


def sql(query):
    # All database work in this program is READ ONLY, including progress checks.
    result = subprocess.run(["docker", "exec", "-i", "context-workspace-postgres", "sh", "-c",
        'exec psql -X -q -t -A -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"'],
        input="BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;\n" + query + "\nCOMMIT;",
        capture_output=True, text=True, timeout=120)
    if result.returncode:
        raise SafeError("read-only database check failed; database output withheld")
    pending, rows, decoder = result.stdout.strip(), [], json.JSONDecoder()
    while pending:
        item, end = decoder.raw_decode(pending)
        rows.append(item)
        pending = pending[end:].lstrip()
    return rows


def validate_scope(kb_id, tenant_id):
    if str(uuid.UUID(kb_id)) != EXPECTED_KB or int(tenant_id) != EXPECTED_TENANT:
        raise SafeError("only the explicitly reviewed knowledge base and tenant are permitted")


def snapshot(kb_id=EXPECTED_KB, tenant_id=EXPECTED_TENANT):
    validate_scope(kb_id, tenant_id)
    condition = f"tenant_id={int(tenant_id)} AND knowledge_base_id='{kb_id}'"
    statements = [f"""SELECT json_build_object('category','configuration','data',
      json_build_object('id',id,'tenant_id',tenant_id,'name',name,'description',description,
        'type',type,'chunking_config',chunking_config,'indexing_strategy',indexing_strategy,
        'wiki_config',wiki_config,'embedding_model_id',embedding_model_id,
        'summary_model_id',summary_model_id))
      FROM knowledge_bases WHERE id='{kb_id}' AND tenant_id={int(tenant_id)} AND deleted_at IS NULL;"""]
    for table in EXPECTED_COUNTS:
        # Include every column. Track the seven live source rows and all of
        # their existing KB index rows; archiving a source also changes the set.
        table_condition = condition if table != "embeddings" else f"knowledge_base_id='{kb_id}'"
        if table == "knowledges":
            table_condition += " AND deleted_at IS NULL"
        statements.append(f"""SELECT json_build_object('category','{table}','rows',
          coalesce(json_agg(r ORDER BY id),'[]'::json)) FROM
          (SELECT id::text AS id,md5(to_jsonb(t)::text) AS digest FROM {table} t
          WHERE {table_condition}) r;""")
    statements.append(f"""SELECT json_build_object('category','documents','rows',
      coalesce(json_agg(r ORDER BY text_chars,id),'[]'::json)) FROM
      (SELECT k.id,k.parse_status,k.enable_status,k.pending_subtasks_count,
        count(c.id) AS chunk_count,
        coalesce(sum(length(c.content)) FILTER (WHERE c.chunk_type='text' AND c.deleted_at IS NULL),0) AS text_chars
       FROM knowledges k LEFT JOIN chunks c ON c.knowledge_id=k.id
       WHERE k.tenant_id={int(tenant_id)} AND k.knowledge_base_id='{kb_id}' AND k.deleted_at IS NULL
       GROUP BY k.id) r;""")
    result = {item["category"]: item for item in sql("\n".join(statements))}
    if "configuration" not in result:
        raise SafeError("reviewed knowledge base is missing or archived")
    return {"captured_at": now(), "configuration": result["configuration"]["data"],
            "fingerprints": {table: result[table]["rows"] for table in EXPECTED_COUNTS},
            "documents": result["documents"]["rows"]}


def compare_sources(before, after):
    checks = {}
    for table in EXPECTED_COUNTS:
        old = {item["id"]: item["digest"] for item in before["fingerprints"][table]}
        new = {item["id"]: item["digest"] for item in after["fingerprints"][table]}
        checks[table] = {"unchanged": old == new, "before_count": len(old), "after_count": len(new),
                         "missing_ids": sorted(old.keys() - new.keys()),
                         "added_ids": sorted(new.keys() - old.keys()),
                         "changed_ids": sorted(k for k in old.keys() & new.keys() if old[k] != new[k])}
    return checks


def require_unchanged(before, after):
    result = compare_sources(before, after)
    if not all(item["unchanged"] for item in result.values()):
        raise SafeError("source/chunk/vector fingerprints changed; inspect private before/after snapshots")
    return result


def preflight(current, knowledge_id=None, expected_counts=None):
    config = current["configuration"]
    validate_scope(config["id"], config["tenant_id"])
    if config.get("type") != "document" or (config.get("wiki_config") or {}).get("research_only"):
        raise SafeError("Wiki backfill is allowed only in a normal document knowledge base")
    strategy = config.get("indexing_strategy") or {}
    if not strategy.get("vector_enabled") or not strategy.get("keyword_enabled"):
        raise SafeError("both existing vector and keyword indexes must remain enabled")
    for table, count in (expected_counts or EXPECTED_COUNTS).items():
        if len(current["fingerprints"][table]) != count:
            raise SafeError("source/index cardinality differs from the explicitly reviewed baseline")
    candidates = [item for item in current["documents"]
                  if item["parse_status"] == "completed" and item["enable_status"] == "enabled"
                  and item["pending_subtasks_count"] == 0 and item["text_chars"] >= 256]
    candidates.sort(key=lambda item: (item["text_chars"], item["id"]))
    if knowledge_id:
        knowledge_id = str(uuid.UUID(knowledge_id))
        candidates = [item for item in candidates if item["id"] == knowledge_id]
    if not candidates:
        raise SafeError("no eligible completed document with at least 256 text characters")
    return candidates[0]


def update_body(kb, enabled, model_id=None):
    # UpdateKnowledgeBase replaces chunking_config unconditionally whenever
    # config is provided. Copy it exactly; never change vector or keyword flags.
    strategy = copy.deepcopy(kb.get("indexing_strategy") or {})
    if not strategy.get("vector_enabled") or not strategy.get("keyword_enabled"):
        raise SafeError("existing RAG indexes are not both enabled")
    strategy["wiki_enabled"] = enabled
    body = {"name": kb["name"], "description": kb.get("description") or "", "config": {
        "chunking_config": copy.deepcopy(kb["chunking_config"]), "indexing_strategy": strategy}}
    if enabled:
        config = copy.deepcopy(kb.get("wiki_config") or {})
        if config.get("research_only"):
            raise SafeError("research-only spaces cannot become automatic Wiki libraries")
        config.update(LOW_LOAD)
        config["synthesis_model_id"] = str(uuid.UUID(model_id))
        body["config"]["wiki_config"] = config
    return body


class API:
    def __init__(self, path, actor=None):
        auth = read_private(path)
        base = auth.get("base_url", "http://127.0.0.1:8091")
        if actor:
            auth = auth["actors"][actor]
        tenant = auth.get("tenant_id") or auth.get("active_tenant")
        if isinstance(tenant, dict):
            tenant = tenant.get("id") or tenant.get("tenant_id")
        if int(tenant or 0) != EXPECTED_TENANT:
            raise SafeError("authentication file does not identify the reviewed tenant")
        parsed = urllib.parse.urlsplit(base)
        if parsed.scheme not in ("http", "https") or parsed.hostname not in ("localhost", "127.0.0.1", "::1"):
            raise SafeError("the runtime API is restricted to loopback")
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise SafeError("unsupported API URL")
        self.base = base.rstrip("/")
        if not self.base.endswith("/api/v1"):
            self.base += "/api/v1"
        self.token = auth["token"]

    def request(self, method, path, body=None):
        headers = {"Authorization": "Bearer " + self.token, "X-Tenant-ID": str(EXPECTED_TENANT),
                   "Accept-Language": "zh-CN"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(self.base + path, method=method, headers=headers,
            data=json.dumps(body, ensure_ascii=False).encode() if body is not None else None)
        try:
            with urllib.request.build_opener(NoRedirect).open(request, timeout=45) as response:
                payload = json.loads(response.read())
        except urllib.error.HTTPError as error:
            # Error bodies may contain model or internal service information.
            raise SafeError(f"application API returned HTTP {error.code}; response body withheld") from None
        except (urllib.error.URLError, TimeoutError, OSError, ValueError):
            raise SafeError("application API request failed; outcome may be unknown") from None
        if isinstance(payload, dict) and payload.get("success") is False:
            raise SafeError("application API rejected the request; response body withheld")
        return payload.get("data", payload) if isinstance(payload, dict) else payload

    def kb(self):
        data = self.request("GET", "/knowledge-bases/" + EXPECTED_KB)
        validate_scope(data["id"], data["tenant_id"])
        return data

    def set_wiki(self, enabled, model_id=None):
        kb = self.kb()
        body = update_body(kb, enabled, model_id)
        self.request("PUT", "/knowledge-bases/" + EXPECTED_KB, body)
        after = self.kb()
        if after["indexing_strategy"] != body["config"]["indexing_strategy"]:
            raise SafeError("application did not retain the requested indexing strategy")
        for field in ("chunking_config", "embedding_model_id", "summary_model_id", "vlm_config", "extract_config"):
            if after.get(field) != kb.get(field):
                raise SafeError("a non-Wiki knowledge-base setting changed: " + field)
        if enabled and after.get("wiki_config") != body["config"]["wiki_config"]:
            raise SafeError("application did not retain the requested Wiki limits")
        return after

    def matching_pages(self, knowledge_id):
        matches = []
        for page in range(1, 101):
            data = self.request("GET", "/knowledgebase/" + EXPECTED_KB +
                                f"/wiki/pages?page={page}&page_size=100")
            items = data.get("pages") or []
            for item in items:
                if any(ref.split("|", 1)[0].strip() == knowledge_id for ref in item.get("source_refs") or []):
                    # The API contains full prose; persist only identifiers and
                    # integrity hashes, not generated text, titles or references.
                    matches.append({"id": item["id"], "slug": item["slug"],
                        "page_type": item.get("page_type"), "status": item.get("status"),
                        "version": item.get("version"), "content_chars": len(item.get("content") or ""),
                        "content_sha256": hashlib.sha256((item.get("content") or "").encode()).hexdigest(),
                        "chunk_refs_count": len(item.get("chunk_refs") or [])})
            if page >= data.get("total_pages", 1) or not items:
                return matches
        raise SafeError("Wiki listing exceeded bounded pagination")


def progress(knowledge_id):
    doc = str(uuid.UUID(knowledge_id))
    return sql(f"""SELECT json_build_object(
      'pending_ingest',(SELECT count(*) FROM task_pending_ops WHERE tenant_id={EXPECTED_TENANT}
        AND scope='knowledge_base' AND scope_id='{EXPECTED_KB}' AND task_type='wiki:ingest'),
      'pending_finalize',(SELECT count(*) FROM task_pending_ops WHERE tenant_id={EXPECTED_TENANT}
        AND scope='knowledge_base' AND scope_id='{EXPECTED_KB}' AND task_type LIKE 'wiki:%' AND task_type<>'wiki:ingest'),
      'selected_pending',(SELECT count(*) FROM task_pending_ops WHERE tenant_id={EXPECTED_TENANT}
        AND scope='knowledge_base' AND scope_id='{EXPECTED_KB}' AND task_type='wiki:ingest' AND dedup_key='{doc}'),
      'dead_letter_max_id',(SELECT coalesce(max(id),0) FROM task_dead_letters WHERE tenant_id={EXPECTED_TENANT}
        AND scope_id='{EXPECTED_KB}' AND task_type LIKE 'wiki:%'),
      'max_fail_count',(SELECT coalesce(max(fail_count),0) FROM task_pending_ops WHERE tenant_id={EXPECTED_TENANT}
        AND scope_id='{EXPECTED_KB}' AND task_type='wiki:ingest' AND dedup_key='{doc}'));
    """)[0]


def wait_for_pages(api, knowledge_id, initial, run_dir, timeout, interval):
    deadline = time.monotonic() + timeout
    stable = 0
    while time.monotonic() < deadline:
        queue = progress(knowledge_id)
        pages = api.matching_pages(knowledge_id)
        private_json(run_dir / "progress.json", {"captured_at": now(), "queue": queue, "pages": pages})
        if queue["dead_letter_max_id"] > initial["dead_letter_max_id"]:
            raise SafeError("Wiki generation reached a dead letter; Wiki will be disabled")
        # Require the full KB ingest/finalize lane to drain. A first summary
        # page alone does not prove the reduction/link finalization succeeded.
        complete = bool(pages) and all(p["status"] == "published" and p["content_chars"] for p in pages)
        quiet = queue["pending_ingest"] == queue["pending_finalize"] == 0
        stable = stable + 1 if complete and quiet else 0
        if stable >= 2:
            return pages
        time.sleep(interval)
    raise SafeError("Wiki generation did not complete within the time budget; Wiki will be disabled")


def submit_ingest(api, knowledge_id, state, state_path):
    """Re-arm a persisted op at most twice, without repeating configuration PUTs.

    The server atomically deduplicates this exact document's queued/claimed
    operation. A known trigger failure is safe to retry through that API; raw
    task/Redis writes and automatic page refresh are deliberately unsupported.
    """
    for attempt in range(TRIGGER_POST_ATTEMPTS):
        accepted = api.request("POST", "/knowledge-bases/" + EXPECTED_KB + "/wiki/ingest",
                               {"knowledge_ids": [knowledge_id]})
        if (not isinstance(accepted, dict) or accepted.get("knowledge_id") != knowledge_id or
                accepted.get("knowledge_base_id") != EXPECTED_KB or
                accepted.get("status") not in ("queued", "already_queued", "already_generated")):
            raise SafeError("Wiki ingest API returned an unexpected acceptance contract")
        state["trigger_post_attempts"] = state.get("trigger_post_attempts", 0) + 1
        state["acceptance"] = {key: accepted[key] for key in
            ("status", "knowledge_id", "knowledge_base_id", "trigger_retry_pending", "needs_refresh")
            if key in accepted}
        private_json(state_path, state)
        if accepted.get("needs_refresh"):
            raise SafeError("existing Wiki pages need explicit manual refresh; no successful backfill claimed")
        if not accepted.get("trigger_retry_pending"):
            return accepted
        if attempt + 1 < TRIGGER_POST_ATTEMPTS:
            time.sleep(TRIGGER_RETRY_INTERVAL)
    raise SafeError("Wiki task persisted but trigger failed after 3 POST attempts; Wiki will be disabled")


def execute(args, current, selected, api):
    run_dir = args.run_dir or ROOT / ".research-private/wiki-backfill" / EXPECTED_KB / selected["id"]
    run_dir = Path(run_dir)
    run_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(run_dir, 0o700)
    with (run_dir / ".lock").open("a") as lock:
        os.chmod(run_dir / ".lock", 0o600)
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SafeError("another backfill process owns this run directory") from None
        return execute_locked(args, current, selected, api, run_dir)


def execute_locked(args, current, selected, api, run_dir):
    before_path, state_path = run_dir / "before.json", run_dir / "state.json"
    old_state = read_private(state_path) if state_path.exists() else None
    if old_state and (old_state["knowledge_id"] != selected["id"] or old_state["kb_id"] != EXPECTED_KB):
        raise SafeError("run directory belongs to another document")
    if old_state and args.action != "disable" and old_state.get("model_id") != args.model_id:
        raise SafeError("resume must use the original model id")
    before = read_private(before_path) if before_path.exists() else current
    if args.action != "disable":
        require_unchanged(before, current)
    if not before_path.exists():
        private_json(before_path, before)
    if args.action == "disable":
        api.set_wiki(False)
        after = snapshot()
        private_json(run_dir / "after-disabled.json", after)
        checks = compare_sources(before, after)
        return {"status": "wiki_disabled", "wiki_pages_preserved": True, "checks": checks,
                "run_dir": str(run_dir)}
    if old_state and old_state.get("phase") == "failed" and not args.retry_failed:
        raise SafeError("previous run failed; inspect it and use --retry-failed to explicitly resume")
    if old_state and old_state.get("phase") == "completed":
        return {"status": "already_completed", "checks": require_unchanged(before, current),
                "run_dir": str(run_dir), "model_calls_started": False,
                "wiki_enabled": current["configuration"]["indexing_strategy"].get("wiki_enabled", False)}
    queue = progress(selected["id"])
    if not old_state and (queue["pending_ingest"] or queue["pending_finalize"]):
        raise SafeError("Wiki queue is not empty; finish existing work before this one-document rollout")
    state = old_state or {"kb_id": EXPECTED_KB, "tenant_id": EXPECTED_TENANT,
        "knowledge_id": selected["id"], "model_id": args.model_id, "created_at": now(),
        "initial_queue": queue, "phase": "prepared"}
    if args.retry_failed:
        state.update({"phase": "prepared", "initial_queue": queue})
    private_json(state_path, state)
    mutation_attempted = False
    try:
        # Save the exact API representation too, privately, before enabling.
        kb = api.kb()
        if not (run_dir / "before-api.json").exists():
            private_json(run_dir / "before-api.json", kb)
        mutation_attempted = True
        api.set_wiki(True, args.model_id)
        require_unchanged(before, snapshot())
        if state["phase"] == "prepared":
            # Persist intent BEFORE POST. A timeout or crash can be resumed via
            # the server's guarded/idempotent enqueue instead of raw queue writes.
            state["phase"] = "submitting"
            private_json(state_path, state)
        if state["phase"] == "submitting":
            submit_ingest(api, selected["id"], state, state_path)
            state["phase"] = "submitted"
            private_json(state_path, state)
        pages = wait_for_pages(api, selected["id"], state["initial_queue"], run_dir, args.timeout, args.poll_interval)
        after = snapshot()
        private_json(run_dir / "after.json", after)
        checks = require_unchanged(before, after)
        state.update({"phase": "completed", "completed_at": now(), "page_count": len(pages)})
        private_json(state_path, state)
        report = {"status": "completed", "knowledge_id": selected["id"], "page_count": len(pages),
                  "checks": checks, "run_dir": str(run_dir), "wiki_enabled": True,
                  "rag_indexes_preserved": True, "reparse_requested": False, "embedding_requested": False}
        private_json(run_dir / "result.json", report)
        return report
    except (Exception, KeyboardInterrupt) as error:
        # Do not print raw provider/API/process exceptions. Failure never deletes
        # pages, documents, chunks, vectors, pending operations or dead letters.
        state.update({"phase": "failed", "failed_at": now(),
                      "failure": str(error) if isinstance(error, SafeError) else type(error).__name__,
                      "source_changes_may_be_concurrent_uploads": True,
                      "source_cleanup_performed": False})
        if mutation_attempted:
            try:
                api.set_wiki(False)
                state["wiki_disabled_after_failure"] = True
            except Exception:
                state["wiki_disabled_after_failure"] = False
        try:
            after = snapshot()
            private_json(run_dir / "after-failure.json", after)
            state["checks"] = compare_sources(before, after)
        except Exception:
            state["fingerprints_after_failure_unavailable"] = True
        private_json(state_path, state)
        message = state["failure"]
        if mutation_attempted and not state.get("wiki_disabled_after_failure"):
            message += "; automatic Wiki disable failed: operator action required"
        raise SafeError(message + "; private evidence: " + str(run_dir)) from None


def parser():
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("--apply", action="store_true")
    result.add_argument("--action", choices=("backfill", "disable"), default="backfill")
    result.add_argument("--kb-id", help="Required explicitly for --apply")
    result.add_argument("--knowledge-id", help="Required explicitly for --apply")
    result.add_argument("--tenant-id", type=int, default=EXPECTED_TENANT)
    result.add_argument("--model-id", help="Existing configured synthesis model; required to backfill")
    result.add_argument("--expected-documents", type=int, default=EXPECTED_COUNTS["knowledges"],
                        help="Reviewed live document count (default: 7); never deletes unexpected uploads")
    result.add_argument("--expected-chunks", type=int, default=EXPECTED_COUNTS["chunks"])
    result.add_argument("--expected-vectors", type=int, default=EXPECTED_COUNTS["embeddings"])
    result.add_argument("--auth-file", type=Path, help="0600 JSON token/tenant_id/base_url, or existing state file")
    result.add_argument("--actor", help="Actor key when --auth-file is an existing state file")
    result.add_argument("--run-dir", type=Path, help="Private durable backup/resume directory")
    result.add_argument("--retry-failed", action="store_true")
    result.add_argument("--timeout", type=int, default=1200)
    result.add_argument("--poll-interval", type=int, default=5)
    return result


def main(argv=None):
    args = parser().parse_args(argv)
    if args.timeout < 30 or args.poll_interval < 1:
        raise SafeError("invalid timeout/poll interval")
    expected_counts = {"knowledges": args.expected_documents, "chunks": args.expected_chunks,
                       "embeddings": args.expected_vectors}
    if any(count <= 0 for count in expected_counts.values()):
        raise SafeError("expected source/index counts must be positive")
    validate_scope(args.kb_id or EXPECTED_KB, args.tenant_id)
    if args.apply and (not args.kb_id or not args.knowledge_id or not args.auth_file
                       or (args.action == "backfill" and not args.model_id)):
        raise SafeError("--apply requires exact --kb-id, --knowledge-id, --auth-file and backfill --model-id")
    current = snapshot()
    selected = ({"id": str(uuid.UUID(args.knowledge_id))} if args.action == "disable" and args.knowledge_id
                else preflight(current, args.knowledge_id, expected_counts))
    if not args.apply:
        report = {"status": "plan", "action": args.action, "knowledge_base_id": EXPECTED_KB,
            "tenant_id": EXPECTED_TENANT, "recommended_document": selected,
            "counts": {table: len(current["fingerprints"][table]) for table in EXPECTED_COUNTS},
            "expected_counts": expected_counts,
            "rag_indexes_preserved": True, "wiki_currently_enabled":
                current["configuration"]["indexing_strategy"].get("wiki_enabled", False),
            "wiki_limits": LOW_LOAD, "model_calls_started": False, "writes_performed": False}
        if args.run_dir:
            private_json(args.run_dir / "plan.json", current)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return report
    report = execute(args, current, selected, API(args.auth_file, args.actor))
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return report


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(json.dumps({"status": "failed", "reason": str(error) if isinstance(error, SafeError)
                          else type(error).__name__}, ensure_ascii=False), file=sys.stderr)
        raise SystemExit(1)
