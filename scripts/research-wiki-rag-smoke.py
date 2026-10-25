#!/usr/bin/env python3
"""One bounded real-model acceptance on the retained source library.

Default is a plan. --apply creates one temporary conversation, records private
tool evidence, and soft-deletes that exact conversation after verification.
No source, index, Wiki page, account, model or other conversation is changed.
"""
import argparse
import importlib.util
import json
from pathlib import Path
import re
import urllib.request
import uuid

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("wiki_backfill", ROOT / "scripts/research-wiki-backfill.py")
ops = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ops)
KB = ops.EXPECTED_KB
DOC = "87c5d5c1-7d0d-4092-9567-ebfd6ce8fb15"
AGENT = "builtin-research-assistant"
QUERY = "请先查看Wiki整理，再用原文检索核对：这个演示资料库介绍了哪些资料类型，完整的工作流程是什么？用不超过300字回答并提供可核对的原文引用。Wiki和它的来源不应算作两份独立证据。"
EXPECTED_TOOLS = {"wiki_search", "wiki_read_page", "search_knowledge", "read_document", "list_documents"}


def evaluate_evidence(evidence):
    """Check actual source access and citations, not a preferred tool ordering."""
    outputs = []
    def walk(value):
        if isinstance(value, dict):
            if value.get("tool_name") and ("output" in value or "success" in value):
                outputs.append(value)
            for child in value.values():
                walk(child)
        elif isinstance(value, list):
            for child in value:
                walk(child)
    walk(evidence)
    names = sorted({item["tool_name"] for item in outputs})
    source_ids, chunk_ids, wiki_sources = set(), set(), set()
    scoped = True
    for item in outputs:
        if item.get("success") is False:
            continue
        if item["tool_name"] == "wiki_read_page":
            wiki_sources.update(re.findall(r'<source knowledge_id="([^"]+)"', item.get("output", "")))
        elif item["tool_name"] == "read_document":
            source_ids.add(item.get("knowledge_id"))
            scoped &= item.get("knowledge_base_id") == KB
            chunk_ids.update(item.get("chunk_ids", []))
        elif item["tool_name"] == "search_knowledge":
            for row in item.get("results", []):
                source_ids.add(row.get("knowledge_id"))
                scoped &= row.get("knowledge_base_id") == KB
                if row.get("chunk_id"):
                    chunk_ids.add(row["chunk_id"])
    answers = [m for m in evidence.get("messages", []) if m.get("role") == "assistant" and m.get("content")]
    citations = [dict(re.findall(r'(\w+)="([^"]*)"', tag)) for answer in answers
                 for tag in re.findall(r'<kb\s+[^>]*>', answer["content"])]
    checks = {
        "wiki_search_executed": "wiki_search" in names,
        "wiki_page_read_executed": "wiki_read_page" in names,
        "wiki_sources_are_selected_original": wiki_sources == {DOC},
        "original_evidence_obtained": bool(chunk_ids) and source_ids == {DOC} and scoped,
        "answer_saved": bool(answers),
        "citations_reference_retrieved_original_chunks": bool(citations) and all(
            c.get("chunk_id") in chunk_ids and c.get("kb_id") == KB for c in citations),
        "no_write_tools": bool(names) and set(names) <= EXPECTED_TOOLS,
        "no_tool_errors": not any(item.get("error") or item.get("success") is False for item in outputs),
    }
    return {"tool_names": names, "checks": checks,
            "original_evidence_methods": sorted(set(names) & {"search_knowledge", "read_document"}),
            "original_chunk_ids": sorted(chunk_ids), "citation_count": len(citations)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--auth-file", type=Path, default=ROOT / ".research-private/wiki-rag-auth.json")
    parser.add_argument("--output", type=Path, default=ROOT / "artifacts/research/wiki-rag-20261024/combined-qa.json")
    parser.add_argument("--reevaluate-evidence", type=Path,
                        help="Recheck a saved private run; makes no API/model calls and changes no conversation")
    args = parser.parse_args()
    if args.reevaluate_evidence:
        assert not args.apply, "offline reevaluation cannot be combined with --apply"
        evidence_path = args.reevaluate_evidence.resolve()
        assert evidence_path.is_relative_to((ROOT / ".research-private/wiki-rag-acceptance").resolve())
        report = json.loads(args.output.read_text())
        assert report["session_id"] == evidence_path.parent.name and report.get("cleaned_up") is True
        report.update(evaluate_evidence(ops.read_private(evidence_path)))
        report["validation_note"] = "Offline reevaluation of the same real run: direct original reads and original search both satisfy source verification; vector-only retrieval is checked separately."
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
        print(json.dumps(report, ensure_ascii=False))
        assert all(report["checks"].values()), "saved evidence failed verification"
        return
    if not args.apply:
        print(json.dumps({"status": "plan", "knowledge_base_id": KB, "knowledge_id": DOC,
                          "agent": AGENT, "conversations": 1, "cleanup": "soft-delete created conversation"}))
        return
    auth = ops.read_private(args.auth_file)
    assert auth["tenant_id"] == ops.EXPECTED_TENANT
    base = auth["base_url"].rstrip("/") + "/api/v1"
    assert base == "http://127.0.0.1:8091/api/v1"
    headers = {"Content-Type": "application/json", "Accept-Language": "zh-CN", "Authorization": "Bearer " + auth["token"],
               "X-Tenant-ID": str(auth["tenant_id"])}
    opener = urllib.request.build_opener(ops.NoRedirect())

    def request(method, path, body=None, stream=False):
        req = urllib.request.Request(base + path, method=method, headers=headers,
            data=json.dumps(body).encode() if body is not None else None)
        with opener.open(req, timeout=360) as response:
            if stream:
                return response.read().decode()
            result = json.load(response)
        assert result.get("success") is not False, "API rejected the acceptance operation"
        return result.get("data", result)

    agent = request("GET", "/agents/" + AGENT)
    assert set(agent["config"]["allowed_tools"]) == EXPECTED_TOOLS
    assert agent["config"]["model_id"] and agent["config"]["rerank_model_id"]
    session = request("POST", "/sessions", {"title": "验收 · Wiki与原文协同 · " + uuid.uuid4().hex[:8]})
    session_id = session["id"]
    report = {"session_id": session_id, "knowledge_base_id": KB, "knowledge_id": DOC,
              "agent": AGENT, "checks": {}, "cleaned_up": False}
    private = ROOT / ".research-private/wiki-rag-acceptance" / session_id
    try:
        stream = request("POST", "/agent-chat/" + session_id, {
            "query": QUERY, "knowledge_ids": [DOC], "knowledge_base_ids": [],
            "agent_id": AGENT, "agent_enabled": True,
            "summary_model_id": agent["config"]["model_id"], "disable_title": True,
            "web_search_enabled": False, "local_browser_enabled": False, "channel": "web"}, stream=True)
        events = []
        for block in stream.replace("\r\n", "\n").split("\n\n"):
            lines = block.splitlines()
            raw = "\n".join(line[5:].strip() for line in lines if line.startswith("data:"))
            if raw and raw != "[DONE]":
                try:
                    events.append(json.loads(raw))
                except json.JSONDecodeError:
                    pass
        messages = request("GET", f"/messages/{session_id}/load?limit=10")
        if isinstance(messages, dict):
            messages = messages.get("messages", messages.get("data", []))
        evidence = {"events": events, "messages": messages}
        ops.private_json(private / "evidence.json", evidence)
        # Inspect the persisted tool trajectory as well as SSE, so a UI-only
        # event omission cannot masquerade as an absent/failed model tool call.
        report.update(evaluate_evidence(evidence))
        report["private_evidence"] = str(private / "evidence.json")
        assert all(report["checks"].values()), "one or more combined retrieval checks failed; inspect private evidence"
    finally:
        request("DELETE", "/sessions/" + session_id)
        report["cleaned_up"] = True
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
        print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    main()
