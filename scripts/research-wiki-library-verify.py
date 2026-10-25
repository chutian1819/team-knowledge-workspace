#!/usr/bin/env python3
"""Bounded Wiki/original library acceptance. Default: offline plan only.

--apply reads the current library, embeds at most one search query per text
source, and runs 2–3 real assistant questions. It never reparses a document,
rebuilds an index, changes Wiki, or writes source embeddings. Only its own
temporary sessions are created and soft-deleted. Run after Wiki ingest settles.

Optional before/after snapshots use research-wiki-backfill.py's fingerprint
format. They prove preservation of existing rows, not semantic answer quality.
All source text, questions and model trajectories stay in the private run dir.
"""
import argparse
import hashlib
import html
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

ROOT = Path(__file__).resolve().parents[1]
AGENT = "builtin-research-assistant"
READ_TOOLS = {"wiki_search", "wiki_read_page", "search_knowledge", "read_document", "list_documents"}
TEXT_TYPES = {"", "text", "image_ocr", "image_caption"}
# Existing parser summaries have their own vectors. They are legitimate
# canonical source hits, but do not satisfy the raw-text recall requirement.
SOURCE_TYPES = TEXT_TYPES | {"summary"}
FINGERPRINT_KEY = "_wiki_source_fingerprints_v1"
UUID_RE = re.compile(r"^[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$")


class VerifyError(Exception):
    """Messages are fixed codes, never server bodies, credentials or source text."""


def require(condition, code):
    if not condition:
        raise VerifyError(code)


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                    separators=(",", ":")).encode()).hexdigest()


def write_private(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    require(not path.is_symlink(), "output_symlink_rejected")
    fd, temporary = tempfile.mkstemp(prefix=".verify-", dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def read_json(path, private=False):
    path = Path(path)
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and not path.is_symlink(), "input_not_regular_file")
    require(not private or info.st_mode & 0o077 == 0, "private_input_permissions")
    require(info.st_size <= 32 * 1024 * 1024, "input_size_limit")
    return json.loads(path.read_text(encoding="utf-8"))


def unwrap(value):
    require(isinstance(value, (dict, list)), "invalid_api_shape")
    if isinstance(value, dict):
        require(value.get("success") is not False, "api_rejected_request")
        return value.get("data", value)
    return value


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise VerifyError("redirect_rejected")


class API:
    """Explicit endpoint allowlist prevents this verifier from becoming a writer."""
    def __init__(self, auth, kb_id, tenant_id, timeout=240):
        require(auth.get("tenant_id") == tenant_id, "auth_tenant_mismatch")
        base = urllib.parse.urlsplit(auth.get("base_url", "http://127.0.0.1:8091"))
        require(base.scheme == "http" and base.hostname in {"127.0.0.1", "localhost", "::1"}
                and not base.username and not base.password and not base.query and not base.fragment
                and base.path.rstrip("/") in {"", "/api/v1"}, "loopback_api_required")
        require(isinstance(auth.get("token"), str) and bool(auth["token"]), "token_missing")
        self.base = urllib.parse.urlunsplit((base.scheme, base.netloc, "/api/v1", "", ""))
        self.headers = {"Authorization": "Bearer " + auth["token"], "X-Tenant-ID": str(tenant_id),
                        "Content-Type": "application/json", "Accept-Language": "zh-CN"}
        self.kb = kb_id
        self.timeout = timeout
        self.sessions = set()
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())

    def allowed(self, method, path, body):
        plain = urllib.parse.urlsplit(path).path
        kb = re.escape(self.kb)
        ident = r"[0-9a-fA-F-]{36}"
        if method == "GET":
            return bool(re.fullmatch(rf"/knowledge-bases/{kb}(?:/knowledge)?", plain)
                        or re.fullmatch(rf"/knowledge/{ident}", plain)
                        or re.fullmatch(rf"/chunks/(?:by-id/)?{ident}", plain)
                        or plain == "/agents/" + AGENT
                        or re.fullmatch(rf"/knowledgebase/{kb}/wiki/pages(?:/.+)?", plain)
                        or any(plain == f"/messages/{sid}/load" for sid in self.sessions))
        if method == "DELETE":
            return any(plain == f"/sessions/{sid}" for sid in self.sessions)
        if method == "POST" and plain == f"/knowledge-bases/{self.kb}/hybrid-search":
            return (body.get("disable_keywords_match") is True
                    and body.get("disable_vector_match") is False
                    and body.get("skip_context_enrichment") is True
                    and not body.get("knowledge_ids") and not body.get("knowledge_base_ids")
                    and not body.get("tag_ids") and not body.get("scope_tag_ids")
                    and 1 <= body.get("match_count", 0) <= 20)
        if method == "POST" and plain == "/sessions":
            return set(body) == {"title"} and body["title"].startswith("验收 · Wiki全库 · ")
        if method == "POST" and any(plain == f"/agent-chat/{sid}" for sid in self.sessions):
            return (body.get("agent_id") == AGENT and body.get("knowledge_ids")
                    and body.get("knowledge_base_ids") == []
                    and body.get("web_search_enabled") is False
                    and body.get("local_browser_enabled") is False)
        return False

    def request(self, method, path, body=None, stream=False):
        require(path.startswith("/") and not path.startswith("//") and not urllib.parse.urlsplit(path).netloc,
                "invalid_api_path")
        require(self.allowed(method, path, body or {}), "endpoint_not_allowed")
        request = urllib.request.Request(self.base + path, method=method, headers=self.headers,
            data=json.dumps(body).encode() if body is not None else None)
        try:
            with self.opener.open(request, timeout=self.timeout) as response:
                # read1 returns available bytes instead of waiting for the
                # entire stream. A perpetually trickling SSE stream therefore
                # cannot reset the wall-clock budget indefinitely.
                deadline, parts, size = time.monotonic() + self.timeout, [], 0
                while True:
                    require(time.monotonic() <= deadline, "response_time_limit")
                    block = response.read1(65536)
                    if not block:
                        break
                    size += len(block)
                    require(size <= 16 * 1024 * 1024, "response_size_limit")
                    parts.append(block)
                raw = b"".join(parts)
        except urllib.error.HTTPError as exc:
            raise VerifyError("http_status_" + str(exc.code)) from None
        except (urllib.error.URLError, TimeoutError, OSError):
            raise VerifyError("transport_failed") from None
        if stream:
            return raw.decode("utf-8")
        result = json.loads(raw)
        unwrap(result)
        return result


def paged(api, path, key, limit, query=None):
    rows, seen, expected = [], set(), None
    for page in range(1, limit // 100 + 2):
        params = [("page", page), ("page_size", 100), *(query or [])]
        result = api.request("GET", path + "?" + urllib.parse.urlencode(params))
        data = unwrap(result)
        batch = data.get(key, []) if isinstance(data, dict) else data
        total = data.get("total") if isinstance(data, dict) else result.get("total")
        require(isinstance(batch, list) and isinstance(total, int) and 0 <= total <= limit,
                "pagination_shape_or_limit")
        require(expected is None or total == expected, "inventory_changed_during_pagination")
        expected = total
        for row in batch:
            ident = row.get("id")
            require(ident and ident not in seen, "duplicate_pagination_row")
            seen.add(ident)
            rows.append(row)
        require(len(rows) <= total, "pagination_count_mismatch")
        if len(rows) == total:
            return rows
        require(bool(batch), "pagination_incomplete")
    raise VerifyError("pagination_limit")


def original_chunk(chunk, kb, source, allow_summary=False):
    return (chunk.get("knowledge_base_id") == kb and chunk.get("knowledge_id") == source
            and chunk.get("chunk_type", "") in (SOURCE_TYPES if allow_summary else TEXT_TYPES)
            and not chunk.get("deleted_at")
            and chunk.get("is_enabled") is True and chunk.get("index_status", "ready") in {"", "ready"}
            and bool(str(chunk.get("content", "")).strip()))


def inventory(api, args):
    sources = paged(api, f"/knowledge-bases/{args.kb_id}/knowledge", "data", args.max_sources,
                    [("sort_by", "created_at"), ("sort_order", "asc")])
    chunks, documents = {}, {}
    for listed in sources:
        require(listed.get("knowledge_base_id") == args.kb_id, "source_kb_mismatch")
        require(UUID_RE.fullmatch(listed["id"]), "source_id_invalid")
        # Resolve the same original-document endpoint used by source links;
        # merely seeing an ID in a Wiki page is not a successful link check.
        source = unwrap(api.request("GET", "/knowledge/" + listed["id"]))
        require(source.get("id") == listed["id"] and source.get("knowledge_base_id") == args.kb_id,
                "source_link_binding_mismatch")
        documents[source["id"]] = source
        rows = paged(api, "/chunks/" + source["id"], "data", args.max_chunks_per_source,
                     [("chunk_type", kind) for kind in sorted(SOURCE_TYPES)])
        for row in rows:
            require(row.get("knowledge_base_id") == args.kb_id and row.get("knowledge_id") == source["id"],
                    "chunk_source_mismatch")
            require(row["id"] not in chunks, "duplicate_chunk_id")
            chunks[row["id"]] = row
    return {"sources": documents, "chunks": chunks}


def eligible_sources(current, kb):
    result = {}
    for ident, source in current["sources"].items():
        original = sorted((c for c in current["chunks"].values() if original_chunk(c, kb, ident)),
                          key=lambda c: (c.get("chunk_index", 0), c["id"]))
        if (source.get("parse_status") == "completed" and source.get("enable_status") == "enabled"
                and not source.get("deleted_at") and original):
            result[ident] = original
    return result


def source_refs(page):
    refs = page.get("source_refs")
    if refs is None:
        refs = []
    require(isinstance(refs, list) and all(isinstance(ref, str) for ref in refs), "wiki_source_refs_invalid")
    return {ref.split("|", 1)[0].strip() for ref in refs if ref.strip()}


def fetch_wiki(api, args):
    path = f"/knowledgebase/{args.kb_id}/wiki/pages"
    listed = paged(api, path, "pages", args.max_pages,
                   [("status", "published"), ("sort_by", "slug"), ("sort_order", "asc")])
    pages = {}
    for row in listed:
        slug = row.get("slug")
        require(isinstance(slug, str) and slug and slug not in pages, "wiki_slug_invalid")
        detail = unwrap(api.request("GET", path + "/" + urllib.parse.quote(slug, safe="")))
        require(detail.get("slug") == slug and detail.get("knowledge_base_id") == args.kb_id
                and detail.get("status") == "published", "wiki_page_binding_mismatch")
        pages[slug] = detail
    return pages


def coverage(current, pages, kb):
    eligible = eligible_sources(current, kb)
    source_ids = set(current["sources"])
    page_rows, covered, automatic = [], set(), set()
    for page in pages.values():
        refs = source_refs(page)
        metadata = page.get("page_metadata") or {}
        if isinstance(metadata, str):
            metadata = json.loads(metadata)
        snapshots = metadata.get(FINGERPRINT_KEY, {})
        has_snapshot = bool(refs) and isinstance(snapshots, dict) and all(snapshots.get(r) for r in refs)
        links_valid = refs <= source_ids
        covered.update(refs & set(eligible))
        if has_snapshot and links_valid and page.get("content", "").strip():
            automatic.update(refs & set(eligible))
        page_rows.append({"page_id": page["id"], "source_ids": sorted(refs),
                          "source_links_resolve_in_same_kb": links_valid,
                          "has_recorded_source_fingerprints": has_snapshot,
                          "has_content": bool(page.get("content", "").strip())})
    return {"source_count": len(source_ids), "text_source_count": len(eligible),
            "excluded_source_ids": sorted(source_ids - set(eligible)), "page_count": len(pages),
            "pages": page_rows, "uncovered_source_ids": sorted(set(eligible) - covered),
            "without_recorded_wiki_evidence": sorted(set(eligible) - automatic),
            "checks": {"eligible_text_sources_exist": bool(eligible),
                       "all_text_sources_covered": set(eligible) <= automatic,
                       "all_source_links_resolve": all(r["source_links_resolve_in_same_kb"] for r in page_rows)},
            "freshness_note": "Recorded fingerprints are inventoried; presence alone does not prove freshness. The strict assistant checks current fingerprints when reading Wiki."}


def vector_probe(api, args, current, source_id, chunks):
    source = current["sources"][source_id]
    query = (str(source.get("title", ""))[:120] + " " + chunks[len(chunks) // 2]["content"][:240]).strip()
    payload = {"query_text": query, "match_count": args.top_k, "vector_threshold": 0.0,
               "disable_keywords_match": True, "disable_vector_match": False, "skip_context_enrichment": True}
    hits = unwrap(api.request("POST", f"/knowledge-bases/{args.kb_id}/hybrid-search", payload))
    require(isinstance(hits, list) and len(hits) <= args.top_k, "vector_result_shape")
    rows, valid = [], True
    for hit in hits:
        ident = hit.get("id")
        chunk = current["chunks"].get(ident, {})
        bound = (hit.get("knowledge_base_id") == args.kb_id
                 and hit.get("knowledge_id") == chunk.get("knowledge_id")
                 and original_chunk(chunk, args.kb_id, hit.get("knowledge_id"), allow_summary=True)
                 and hit.get("content") == chunk.get("content") and hit.get("match_type") == 0)
        valid &= bound
        rows.append({"chunk_id": ident, "knowledge_id": hit.get("knowledge_id"),
                     "score": hit.get("score"), "chunk_type": chunk.get("chunk_type"),
                     "canonical_original_match": bound,
                     "raw_text_hit": bound and chunk.get("chunk_type", "") in TEXT_TYPES})
    return {"knowledge_id": source_id, "query_sha256": digest(query), "top_k": args.top_k,
            "hits": rows, "checks": {"hits_are_canonical_vector_originals": bool(hits) and valid,
            "target_source_raw_text_recalled": any(r["knowledge_id"] == source_id and r["raw_text_hit"] for r in rows)}}, {"query": query, "hits": hits}


def wiki_link(text):
    match = re.search(r"\[\[([^\]|]+)(?:\|[^\]]*)?\]\]", text)
    return html.unescape(match.group(1).strip()) if match else None


def tool_results(evidence):
    found = []
    def walk(value):
        if isinstance(value, dict):
            if value.get("tool_name") and ("output" in value or "success" in value):
                found.append({**value, **(value.get("data") if isinstance(value.get("data"), dict) else {})})
            for child in value.values():
                walk(child)
        elif isinstance(value, list):
            for child in value:
                walk(child)
    walk(evidence)
    return found


def evaluate(evidence, kb, selected, current, pages):
    selected = set(selected)
    results = tool_results(evidence)
    names = {row["tool_name"] for row in results}
    original_ids, raw_ids, wiki_pages, wiki_sources = set(), set(), set(), set()
    scoped, wiki_bound = True, True
    for row in results:
        if row.get("success") is False:
            continue
        name = row["tool_name"]
        if name in {"wiki_search", "wiki_read_page"}:
            tag = "page" if name == "wiki_search" else "wiki_page"
            blocks = re.findall(rf"<{tag}>(.*?)</{tag}>", row.get("output", ""), re.S)
            for block in blocks:
                binding = re.search(r"<knowledge_base_id>(.*?)</knowledge_base_id>", block, re.S)
                link = re.search(r"<link>(.*?)</link>", block, re.S)
                slug = wiki_link(link.group(1)) if link else None
                page = pages.get(slug, {})
                refs = source_refs(page)
                valid = (binding is not None and binding.group(1).strip() == kb
                         and page.get("knowledge_base_id") == kb and bool(refs) and refs <= selected)
                if name == "wiki_read_page":
                    emitted = set(re.findall(r'<source\s+knowledge_id="([^"]+)"', block))
                    valid &= emitted == refs
                wiki_bound &= valid
                if valid:
                    wiki_pages.add(slug)
                    wiki_sources.update(refs)
        elif name in {"read_document", "search_knowledge"}:
            rows = row.get("results", []) if name == "search_knowledge" else [
                {"chunk_id": cid, "knowledge_id": row.get("knowledge_id"),
                 "knowledge_base_id": row.get("knowledge_base_id")} for cid in row.get("chunk_ids", [])]
            for hit in rows:
                cid, sid = hit.get("chunk_id"), hit.get("knowledge_id")
                chunk = current["chunks"].get(cid, {})
                valid = (sid in selected and hit.get("knowledge_base_id") == kb
                         and original_chunk(chunk, kb, sid, allow_summary=True))
                scoped &= valid
                if valid:
                    original_ids.add(cid)
                    if chunk.get("chunk_type", "") in TEXT_TYPES:
                        raw_ids.add(cid)
    answers = [m.get("content", "") for m in evidence.get("messages", [])
               if m.get("role") == "assistant" and m.get("content")]
    citations = [dict(re.findall(r'(\w+)="([^"]*)"', tag)) for answer in answers
                 for tag in re.findall(r"<kb\s+[^>]*>", answer)]
    answer_wiki = {html.unescape(m.group(1).strip()) for answer in answers
                   for m in re.finditer(r"\[\[([^\]|]+)(?:\|[^\]]*)?\]\]", answer)}
    return {"tool_names": sorted(names), "wiki_page_ids": sorted(pages[s]["id"] for s in wiki_pages),
            "wiki_source_ids": sorted(wiki_sources), "original_chunk_ids": sorted(original_ids),
            "original_raw_chunk_ids": sorted(raw_ids),
            "original_raw_source_ids": sorted({current["chunks"][cid]["knowledge_id"] for cid in raw_ids}),
            "citation_chunk_ids": [c.get("chunk_id") for c in citations],
            "checks": {"wiki_evidence_has_selected_source_refs": bool(wiki_pages) and wiki_bound,
                       "original_evidence_is_selected": bool(raw_ids) and scoped,
                       "answer_saved": bool(answers),
                       "answer_wiki_links_are_observed": answer_wiki <= wiki_pages,
                       "citations_reference_observed_original_chunks": bool(citations) and all(
                           c.get("kb_id") == kb and c.get("chunk_id") in original_ids for c in citations),
                       "answer_cites_observed_raw_text": any(
                           c.get("kb_id") == kb and c.get("chunk_id") in raw_ids for c in citations),
                       "only_read_tools": bool(names) and names <= READ_TOOLS,
                       "no_tool_errors": not any(r.get("error") or r.get("success") is False for r in results)}}


def parse_sse(stream):
    events = []
    for block in stream.replace("\r\n", "\n").split("\n\n"):
        value = "\n".join(line[5:].strip() for line in block.splitlines() if line.startswith("data:"))
        if value and value != "[DONE]":
            try:
                events.append(json.loads(value))
            except json.JSONDecodeError:
                raise VerifyError("malformed_sse_event") from None
    require(bool(events), "empty_agent_stream")
    require(not any(isinstance(e, dict) and (e.get("event") in {"error", "agent_error"}
                    or e.get("type") in {"error", "agent_error"}) for e in events),
            "agent_stream_error")
    return events


def cases_for(args, current, eligible):
    if args.qa_cases:
        cases = read_json(args.qa_cases, private=True)
        require(isinstance(cases, list) and 2 <= len(cases) <= 3, "qa_cases_count")
    else:
        ordered = sorted(eligible, key=lambda sid: (sum(len(c["content"]) for c in eligible[sid]), sid))
        require(len(ordered) >= 2, "two_text_sources_required_for_qa")
        scopes = [[ordered[-1]], [ordered[0]]]
        if args.qa_count == 3:
            scopes.append([ordered[len(ordered) // 2]] if len(ordered) > 2 else [ordered[0], ordered[-1]])
        cases = []
        for scope in scopes:
            titles = "、".join(str(current["sources"][sid].get("title", sid))[:160] for sid in scope)
            cases.append({"knowledge_ids": scope, "query":
                f"请仅依据我选择的资料《{titles}》，结合可用的 Wiki 整理与原文，概括其核心要点和适用边界。"
                "回答不超过300字，附上使用过的Wiki页面链接与可核对的原文引用；Wiki及它的来源不算两份独立证据。"})
    for case in cases:
        ids = case.get("knowledge_ids")
        require(isinstance(ids, list) and 1 <= len(ids) <= 4 and len(set(ids)) == len(ids)
                and set(ids) <= set(eligible), "qa_source_scope_invalid")
        require(isinstance(case.get("query"), str) and 1 <= len(case["query"]) <= 1600, "qa_question_invalid")
    return cases


def run_case(api, args, case, agent, current, pages, private, number):
    report = {"case": number, "selected_knowledge_ids": case["knowledge_ids"], "cleaned_up": False}
    session_id = None
    try:
        session = unwrap(api.request("POST", "/sessions", {"title": "验收 · Wiki全库 · " + uuid.uuid4().hex[:10]}))
        candidate = session.get("id")
        require(isinstance(candidate, str) and UUID_RE.fullmatch(candidate), "created_session_id_invalid")
        session_id = candidate
        api.sessions.add(session_id)
        report["session_id"] = session_id
        write_private(private / f"session-{number}.json", report)
        payload = {"query": case["query"], "knowledge_ids": case["knowledge_ids"], "knowledge_base_ids": [],
                   "agent_id": AGENT, "agent_enabled": True, "summary_model_id": agent["config"]["model_id"],
                   "disable_title": True, "web_search_enabled": False, "local_browser_enabled": False, "channel": "web"}
        stream = api.request("POST", "/agent-chat/" + session_id, payload, stream=True)
        write_private(private / f"stream-{number}.json", {"request": payload, "stream": stream})
        events = parse_sse(stream)
        messages = unwrap(api.request("GET", f"/messages/{session_id}/load?limit=10"))
        if isinstance(messages, dict):
            messages = messages.get("messages", messages.get("data", []))
        require(isinstance(messages, list), "messages_shape")
        evidence = {"events": events, "messages": messages}
        write_private(private / f"evidence-{number}.json", evidence)
        report.update(evaluate(evidence, args.kb_id, case["knowledge_ids"], current, pages))
    except Exception as exc:
        report["error_code"] = str(exc) if isinstance(exc, VerifyError) else type(exc).__name__
        if session_id is None:
            report["session_creation_outcome"] = "unknown_no_id_available_do_not_retry_automatically"
    finally:
        if session_id in api.sessions:
            try:
                api.request("DELETE", "/sessions/" + session_id)
                report["cleaned_up"] = True
                api.sessions.remove(session_id)
            except Exception as exc:
                report["cleanup_error_code"] = str(exc) if isinstance(exc, VerifyError) else type(exc).__name__
        write_private(private / f"session-{number}.json", report)
    return report


def compare_snapshots(before, after, kb, tenant):
    for value in (before, after):
        require(value.get("configuration", {}).get("id") == kb
                and value["configuration"].get("tenant_id") == tenant, "snapshot_scope_mismatch")
    result = {}
    for table in ("knowledges", "chunks", "embeddings"):
        mappings = []
        for value in (before, after):
            rows = value.get("fingerprints", {}).get(table)
            require(isinstance(rows, list) and bool(rows), "snapshot_fingerprints_missing")
            mapping = {r["id"]: r["digest"] for r in rows}
            require(len(mapping) == len(rows) and all(mapping.values()), "snapshot_fingerprints_invalid")
            mappings.append(mapping)
        old, new = mappings
        result[table] = {"before_count": len(old), "after_count": len(new),
                         "changed_ids": sorted(k for k in old.keys() & new.keys() if old[k] != new[k]),
                         "removed_ids": sorted(old.keys() - new.keys()), "added_ids": sorted(new.keys() - old.keys())}
    result["existing_rows_preserved"] = all(not row["changed_ids"] and not row["removed_ids"] for row in result.values())
    result["note"] = "New IDs are reported separately. Existing source/chunk/embedding row changes fail preservation; timestamps and concurrent edits can also change a full-row digest."
    return result


def original_state(current):
    # Excludes expiring URLs and UI-only metadata; DB snapshots remain the
    # authoritative proof for source embedding rows, which the API cannot read.
    fields = ("id", "knowledge_base_id", "parse_status", "enable_status", "file_hash", "embedding_model_id",
              "pending_subtasks_count", "chunk_count", "title", "content")
    chunk_fields = ("id", "knowledge_id", "knowledge_base_id", "chunk_type", "content", "chunk_index",
                    "is_enabled", "index_status", "updated_at", "deleted_at")
    return {"sources": {k: digest({f: v.get(f) for f in fields}) for k, v in current["sources"].items()},
            "chunks": {k: digest({f: v.get(f) for f in chunk_fields}) for k, v in current["chunks"].items()}}


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--apply", action="store_true")
    p.add_argument("--kb-id", default="5f053b86-ee3e-54b0-bcc8-e389cf8080af")
    p.add_argument("--tenant-id", type=int, default=10002)
    p.add_argument("--auth-file", type=Path, default=ROOT / ".research-private/wiki-rag-auth.json")
    p.add_argument("--before-snapshot", type=Path)
    p.add_argument("--after-snapshot", type=Path)
    p.add_argument("--qa-cases", type=Path, help="Private JSON list of 2–3 {knowledge_ids, query} cases")
    p.add_argument("--qa-count", type=int, choices=(2, 3), default=3)
    p.add_argument("--top-k", type=int, default=12)
    p.add_argument("--max-sources", type=int, default=64)
    p.add_argument("--max-pages", type=int, default=512)
    p.add_argument("--max-chunks-per-source", type=int, default=2048)
    p.add_argument("--timeout", type=int, default=240)
    p.add_argument("--private-dir", type=Path, default=ROOT / ".research-private/wiki-library-verify")
    p.add_argument("--output", type=Path, default=ROOT / "artifacts/research/wiki-library-verify.json")
    return p


def main(argv=None):
    args = parser().parse_args(argv)
    report = {"status": "plan", "knowledge_base_id": args.kb_id, "tenant_id": args.tenant_id,
              "agent": AGENT, "qa_count": args.qa_count, "dynamic_source_inventory": True,
              "bounds": {"max_sources": args.max_sources, "max_pages": args.max_pages,
                         "max_chunks_per_source": args.max_chunks_per_source, "top_k": args.top_k},
              "actions": ["enumerate current source chunks and published Wiki pages",
                          "one sequential vector-only query per eligible original, no source filter",
                          "2–3 exact-scope read-only assistant questions with Wiki and original citations",
                          "soft-delete only session IDs created by this invocation"],
              "limitations": ["No model/API calls without --apply.",
                              "Structural provenance checks do not certify semantic answer correctness.",
                              "Wiki summarizes selected material; coverage does not mean every detail of a long original was included.",
                              "Without before/after DB snapshots, source embedding preservation is not independently verified."]}
    try:
        require(UUID_RE.fullmatch(args.kb_id) and args.tenant_id > 0, "scope_invalid")
        require(1 <= args.top_k <= 20 and 2 <= args.max_sources <= 256 and 1 <= args.max_pages <= 2048
                and 1 <= args.max_chunks_per_source <= 10000 and 10 <= args.timeout <= 360, "bounds_invalid")
        require(bool(args.before_snapshot) == bool(args.after_snapshot), "both_snapshots_required")
        if args.before_snapshot:
            report["snapshot_preservation"] = compare_snapshots(read_json(args.before_snapshot),
                read_json(args.after_snapshot), args.kb_id, args.tenant_id)
        if not args.apply:
            print(json.dumps(report, ensure_ascii=False))
            return 0 if report.get("snapshot_preservation", {}).get("existing_rows_preserved", True) else 1
        api = API(read_json(args.auth_file, private=True), args.kb_id, args.tenant_id, args.timeout)
        private = args.private_dir / (time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8])
        report.update({"status": "running", "private_evidence_dir": str(private), "qa": [], "vector_search": []})
        kb = unwrap(api.request("GET", "/knowledge-bases/" + args.kb_id))
        require(kb.get("id") == args.kb_id and kb.get("tenant_id") == args.tenant_id
                and kb.get("indexing_strategy", {}).get("wiki_enabled") is True, "wiki_kb_scope_or_disabled")
        current = inventory(api, args)
        pages = fetch_wiki(api, args)
        write_private(private / "inventory-before.json", {**current, "wiki_pages": pages})
        report["coverage"] = coverage(current, pages, args.kb_id)
        eligible = eligible_sources(current, args.kb_id)
        require(all(report["coverage"]["checks"].values()), "wiki_coverage_failed")
        for sid, chunks in eligible.items():
            result, evidence = vector_probe(api, args, current, sid, chunks)
            report["vector_search"].append(result)
            write_private(private / ("vector-" + sid + ".json"), evidence)
            write_private(args.output, report)
        agent = unwrap(api.request("GET", "/agents/" + AGENT))
        config = agent.get("config", {})
        require(set(config.get("allowed_tools", [])) == READ_TOOLS and bool(config.get("model_id")),
                "readonly_assistant_configuration_mismatch")
        for number, case in enumerate(cases_for(args, current, eligible), 1):
            result = run_case(api, args, case, agent, current, pages, private, number)
            report["qa"].append(result)
            write_private(args.output, report)
            if result.get("error_code") or not result["cleaned_up"]:
                break  # Never compound uncertain session creation/cleanup or transport failures.
        after = inventory(api, args)
        write_private(private / "inventory-after.json", after)
        report["original_api_state_unchanged"] = original_state(current) == original_state(after)
        report["checks"] = {"wiki_coverage": all(report["coverage"]["checks"].values()),
            "every_text_source_vector_recalled": bool(report["vector_search"]) and all(
                all(r["checks"].values()) for r in report["vector_search"]),
            "representative_qa": len(report["qa"]) == len(cases_for(args, current, eligible)) and all(
                bool(r.get("checks")) and all(r["checks"].values()) and r["cleaned_up"] and not r.get("error_code") for r in report["qa"]),
            "original_api_state_unchanged": report["original_api_state_unchanged"],
            "provided_snapshots_preserved": report.get("snapshot_preservation", {}).get("existing_rows_preserved", True)}
        report["status"] = "passed" if all(report["checks"].values()) else "failed"
    except Exception as exc:
        report.update(status="failed", error_code=str(exc) if isinstance(exc, VerifyError) else type(exc).__name__)
    if args.apply:
        write_private(args.output, report)
    print(json.dumps(report, ensure_ascii=False))
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
