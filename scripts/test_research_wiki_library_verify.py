#!/usr/bin/env python3
"""Offline contract tests. No application, Docker, credentials or model calls."""
import contextlib
import copy
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
import urllib.parse
import uuid
from unittest.mock import Mock, patch

spec = importlib.util.spec_from_file_location("library_verify", Path(__file__).with_name("research-wiki-library-verify.py"))
verify = importlib.util.module_from_spec(spec)
spec.loader.exec_module(verify)
KB = "5f053b86-ee3e-54b0-bcc8-e389cf8080af"
DOC = "11111111-1111-4111-8111-111111111111"
DOC2 = "22222222-2222-4222-8222-222222222222"
CHUNK = "33333333-3333-4333-8333-333333333333"
CHUNK2 = "44444444-4444-4444-8444-444444444444"
SESSION = "55555555-5555-4555-8555-555555555555"
TENANT = 10002


def inventory():
    return {"sources": {sid: {"id": sid, "knowledge_base_id": KB, "title": "Private source title",
        "parse_status": "completed", "enable_status": "enabled"} for sid in (DOC, DOC2)},
        "chunks": {cid: {"id": cid, "knowledge_id": sid, "knowledge_base_id": KB,
        "chunk_type": "text", "content": "private original text " + "x" * size,
        "is_enabled": True, "index_status": "ready", "chunk_index": 0}
        for cid, sid, size in ((CHUNK, DOC, 10), (CHUNK2, DOC2, 20))}}


def wiki_pages():
    return {"summary/" + sid: {"id": "page-" + sid, "slug": "summary/" + sid,
        "knowledge_base_id": KB, "status": "published", "source_refs": [sid + "|Private title"],
        "content": "private wiki content", "page_metadata": {verify.FINGERPRINT_KEY: {sid: "hash@snapshot"}}}
        for sid in (DOC, DOC2)}


def evidence(wiki="wiki_search", original="search_knowledge"):
    slug = "summary/" + DOC
    tag = "page" if wiki == "wiki_search" else "wiki_page"
    output = f"<{tag}><knowledge_base_id>{KB}</knowledge_base_id><link>[[{slug}|Title]]</link>"
    if wiki == "wiki_read_page":
        output += f'<sources><source knowledge_id="{DOC}">Title</source></sources>'
    output += f"</{tag}>"
    tools = [{"tool_name": wiki, "success": True, "output": output}]
    original_data = ({"results": [{"knowledge_base_id": KB, "knowledge_id": DOC, "chunk_id": CHUNK}]}
        if original == "search_knowledge" else {"knowledge_base_id": KB, "knowledge_id": DOC, "chunk_ids": [CHUNK]})
    tools.append({"tool_name": original, "success": True, "output": "Original evidence", "data": original_data})
    return {"events": tools, "messages": [{"role": "assistant", "content":
        f'Conclusion [[{slug}|Title]] <kb kb_id="{KB}" chunk_id="{CHUNK}">1</kb>'}]}


def args(*extra):
    return verify.parser().parse_args(list(extra))


class PlanningTests(unittest.TestCase):
    def test_default_plan_cannot_read_auth_or_call_api_or_write(self):
        with patch.object(verify, "API", side_effect=AssertionError("network forbidden")), \
             patch.object(verify, "read_json", side_effect=AssertionError("no auth reads")), \
             patch.object(verify, "write_private", side_effect=AssertionError("no writes")), \
             contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(verify.main([]), 0)
        self.assertEqual(json.loads(output.getvalue())["status"], "plan")

    def test_plan_invalid_bounds_fail_without_auth(self):
        with patch.object(verify, "API", side_effect=AssertionError("network forbidden")), \
             contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(verify.main(["--top-k", "21"]), 1)
        self.assertEqual(json.loads(output.getvalue())["error_code"], "bounds_invalid")

    def test_auth_and_write_allowlist_fail_closed(self):
        auth = {"tenant_id": TENANT, "base_url": "http://127.0.0.1:8091", "token": "fake"}
        api = verify.API(auth, KB, TENANT)
        for method, path in (("PUT", f"/knowledge-bases/{KB}"), ("POST", f"/knowledge-bases/{KB}/wiki/ingest"),
                             ("DELETE", f"/sessions/{SESSION}"), ("POST", f"/knowledge/{DOC}/reparse")):
            self.assertFalse(api.allowed(method, path, {}))
        api.sessions.add(SESSION)
        self.assertTrue(api.allowed("DELETE", f"/sessions/{SESSION}", {}))
        with self.assertRaisesRegex(verify.VerifyError, "loopback_api_required"):
            verify.API({**auth, "base_url": "https://example.com"}, KB, TENANT)
        with self.assertRaisesRegex(verify.VerifyError, "auth_tenant_mismatch"):
            verify.API(auth, KB, 9)


class CoverageTests(unittest.TestCase):
    def test_real_index_page_null_source_refs_is_valid_but_not_source_coverage(self):
        pages = wiki_pages()
        pages["index"] = {"id": "index-page", "slug": "index", "knowledge_base_id": KB,
                          "status": "published", "source_refs": None, "page_metadata": None,
                          "content": "Index links to summaries"}
        self.assertEqual(verify.source_refs(pages["index"]), set())
        report = verify.coverage(inventory(), pages, KB)
        self.assertTrue(all(report["checks"].values()))
        index = next(row for row in report["pages"] if row["page_id"] == "index-page")
        self.assertEqual(index["source_ids"], [])
        self.assertFalse(index["has_recorded_source_fingerprints"])
        index_only = verify.coverage(inventory(), {"index": pages["index"]}, KB)
        self.assertFalse(index_only["checks"]["all_text_sources_covered"])
        self.assertEqual(index_only["uncovered_source_ids"], sorted([DOC, DOC2]))

    def test_null_sources_never_count_as_wiki_evidence_and_malformed_refs_fail_closed(self):
        pages = wiki_pages()
        pages["summary/" + DOC]["source_refs"] = None
        self.assertFalse(verify.evaluate(evidence(), KB, [DOC], inventory(), pages)["checks"]["wiki_evidence_has_selected_source_refs"])
        for refs in (DOC, {DOC: "Title"}, {}, False, 0, [None], [123]):
            with self.subTest(refs=refs), self.assertRaisesRegex(verify.VerifyError, "wiki_source_refs_invalid"):
                verify.source_refs({"source_refs": refs})

    def test_all_sources_and_image_ocr_without_wiki_chunk_refs(self):
        current = inventory()
        current["chunks"][CHUNK]["chunk_type"] = "image_ocr"
        report = verify.coverage(current, wiki_pages(), KB)
        self.assertEqual(report["source_count"], 2)
        self.assertTrue(all(report["checks"].values()))
        self.assertNotIn("chunk_refs", wiki_pages()["summary/" + DOC])

    def test_missing_fingerprints_and_dangling_links_do_not_pass(self):
        pages = wiki_pages()
        pages["summary/" + DOC]["page_metadata"] = {}
        report = verify.coverage(inventory(), pages, KB)
        self.assertEqual(report["without_recorded_wiki_evidence"], [DOC])
        self.assertFalse(report["checks"]["all_text_sources_covered"])
        pages["summary/" + DOC]["source_refs"].append("wrong-library-source|Title")
        self.assertFalse(verify.coverage(inventory(), pages, KB)["checks"]["all_source_links_resolve"])

    def test_disabled_and_incomplete_sources_explicitly_excluded(self):
        current = inventory()
        current["sources"][DOC]["parse_status"] = "processing"
        self.assertEqual(verify.coverage(current, wiki_pages(), KB)["excluded_source_ids"], [DOC])

    def test_pagination_reads_every_page_and_detects_concurrent_change(self):
        rows = [{"id": str(i)} for i in range(101)]
        api = Mock()
        api.request.side_effect = [{"success": True, "data": rows[:100], "total": 101},
                                   {"success": True, "data": rows[100:], "total": 101}]
        self.assertEqual(len(verify.paged(api, "/path", "data", 128)), 101)
        api.request.side_effect = [{"pages": rows[:100], "total": 101}, {"pages": rows[100:], "total": 102}]
        with self.assertRaisesRegex(verify.VerifyError, "inventory_changed"):
            verify.paged(api, "/path", "pages", 128)

    def test_snapshot_existing_rows_unchanged_but_added_rows_separate(self):
        before = {"configuration": {"id": KB, "tenant_id": TENANT}, "fingerprints": {
            name: [{"id": "1", "digest": "old"}] for name in ("knowledges", "chunks", "embeddings")}}
        after = copy.deepcopy(before)
        after["fingerprints"]["embeddings"].append({"id": "2", "digest": "new"})
        report = verify.compare_snapshots(before, after, KB, TENANT)
        self.assertTrue(report["existing_rows_preserved"])
        self.assertEqual(report["embeddings"]["added_ids"], ["2"])
        after["fingerprints"]["embeddings"][0]["digest"] = "changed"
        self.assertFalse(verify.compare_snapshots(before, after, KB, TENANT)["existing_rows_preserved"])


class RetrievalTests(unittest.TestCase):
    def test_vector_query_is_whole_library_vector_only_and_canonical(self):
        current = inventory()
        api = Mock()
        api.request.return_value = {"data": [{**current["chunks"][CHUNK], "match_type": 0, "score": 0.8}]}
        report, _ = verify.vector_probe(api, args(), current, DOC, [current["chunks"][CHUNK]])
        self.assertTrue(all(report["checks"].values()))
        method, path, body = api.request.call_args.args
        self.assertEqual((method, path), ("POST", f"/knowledge-bases/{KB}/hybrid-search"))
        self.assertIs(body["disable_keywords_match"], True)
        self.assertIs(body["disable_vector_match"], False)
        self.assertNotIn("knowledge_ids", body)
        self.assertNotIn("private original", json.dumps(report))

    def test_wrong_original_content_or_keyword_match_fails(self):
        current = inventory()
        api = Mock()
        for changes in ({"content": "stale"}, {"match_type": 1}, {"knowledge_base_id": "other"}):
            api.request.return_value = {"data": [{**current["chunks"][CHUNK], "match_type": 0, **changes}]}
            report, _ = verify.vector_probe(api, args(), current, DOC, [current["chunks"][CHUNK]])
            self.assertFalse(report["checks"]["hits_are_canonical_vector_originals"])

    def test_canonical_parser_summary_is_valid_but_cannot_replace_raw_text_recall(self):
        current = inventory()
        summary_id = str(uuid.UUID(int=1234))
        summary = {**current["chunks"][CHUNK], "id": summary_id, "chunk_type": "summary", "content": "parser summary"}
        current["chunks"][summary_id] = summary
        api = Mock()
        api.request.return_value = {"data": [{**summary, "match_type": 0}]}
        report, _ = verify.vector_probe(api, args(), current, DOC, [current["chunks"][CHUNK]])
        self.assertTrue(report["checks"]["hits_are_canonical_vector_originals"])
        self.assertFalse(report["checks"]["target_source_raw_text_recalled"])
        api.request.return_value["data"].append({**current["chunks"][CHUNK], "match_type": 0})
        report, _ = verify.vector_probe(api, args(), current, DOC, [current["chunks"][CHUNK]])
        self.assertTrue(all(report["checks"].values()))

    def test_qa_accepts_canonical_summary_with_raw_evidence_and_raw_citation(self):
        current, value = inventory(), evidence()
        summary_id = str(uuid.UUID(int=1234))
        current["chunks"][summary_id] = {**current["chunks"][CHUNK], "id": summary_id,
                                       "chunk_type": "summary", "content": "parser summary"}
        value["events"][1]["data"]["results"].insert(0, {"knowledge_base_id": KB,
                    "knowledge_id": DOC, "chunk_id": summary_id})
        report = verify.evaluate(value, KB, [DOC], current, wiki_pages())
        self.assertTrue(all(report["checks"].values()), report)
        self.assertEqual(set(report["original_chunk_ids"]), {CHUNK, summary_id})
        self.assertEqual(report["original_raw_chunk_ids"], [CHUNK])
        self.assertEqual(report["original_raw_source_ids"], [DOC])

    def test_qa_summary_only_never_satisfies_raw_read_or_citation(self):
        current, value = inventory(), evidence()
        current["chunks"][CHUNK]["chunk_type"] = "summary"
        report = verify.evaluate(value, KB, [DOC], current, wiki_pages())
        self.assertTrue(report["checks"]["citations_reference_observed_original_chunks"])
        self.assertFalse(report["checks"]["original_evidence_is_selected"])
        self.assertFalse(report["checks"]["answer_cites_observed_raw_text"])

    def test_qa_reading_raw_but_citing_only_summary_does_not_pass(self):
        current, value = inventory(), evidence()
        summary_id = str(uuid.UUID(int=1234))
        current["chunks"][summary_id] = {**current["chunks"][CHUNK], "id": summary_id,
                                       "chunk_type": "summary", "content": "parser summary"}
        value["events"][1]["data"]["results"].append({"knowledge_base_id": KB,
                    "knowledge_id": DOC, "chunk_id": summary_id})
        value["messages"][0]["content"] = value["messages"][0]["content"].replace(CHUNK, summary_id)
        report = verify.evaluate(value, KB, [DOC], current, wiki_pages())
        self.assertTrue(report["checks"]["original_evidence_is_selected"])
        self.assertFalse(report["checks"]["answer_cites_observed_raw_text"])

    def test_qa_out_of_scope_summary_still_fails_scope(self):
        current, value = inventory(), evidence()
        current["chunks"][CHUNK2]["chunk_type"] = "summary"
        value["events"][1]["data"]["results"].append({"knowledge_base_id": KB,
                    "knowledge_id": DOC2, "chunk_id": CHUNK2})
        report = verify.evaluate(value, KB, [DOC], current, wiki_pages())
        self.assertFalse(report["checks"]["original_evidence_is_selected"])

    def test_wiki_link_in_answer_is_optional_but_if_present_must_be_observed(self):
        value = evidence()
        value["messages"][0]["content"] = f'Original-first answer <kb kb_id="{KB}" chunk_id="{CHUNK}">1</kb>'
        self.assertTrue(all(verify.evaluate(value, KB, [DOC], inventory(), wiki_pages())["checks"].values()))
        value["messages"][0]["content"] += " [[unobserved/page|Title]]"
        self.assertFalse(verify.evaluate(value, KB, [DOC], inventory(), wiki_pages())["checks"]["answer_wiki_links_are_observed"])

    def test_each_wiki_original_tool_combination_and_order_is_accepted(self):
        for wiki in ("wiki_search", "wiki_read_page"):
            for original in ("search_knowledge", "read_document"):
                with self.subTest(wiki=wiki, original=original):
                    value = evidence(wiki, original)
                    value["events"].reverse()
                    report = verify.evaluate(value, KB, [DOC], inventory(), wiki_pages())
                    self.assertTrue(all(report["checks"].values()), report)

    def test_multi_source_wiki_requires_every_source_in_selected_scope(self):
        pages = wiki_pages()
        pages["summary/" + DOC]["source_refs"].append(DOC2)
        report = verify.evaluate(evidence(), KB, [DOC], inventory(), pages)
        self.assertFalse(report["checks"]["wiki_evidence_has_selected_source_refs"])
        report = verify.evaluate(evidence(), KB, [DOC, DOC2], inventory(), pages)
        self.assertTrue(report["checks"]["wiki_evidence_has_selected_source_refs"])

    def test_citation_must_be_observed_original_chunk_and_wiki_same_library(self):
        value = evidence()
        value["messages"][0]["content"] = value["messages"][0]["content"].replace(CHUNK, CHUNK2)
        report = verify.evaluate(value, KB, [DOC, DOC2], inventory(), wiki_pages())
        self.assertFalse(report["checks"]["citations_reference_observed_original_chunks"])
        value = evidence()
        value["events"][0]["output"] = value["events"][0]["output"].replace(KB, "wrong-kb")
        self.assertFalse(verify.evaluate(value, KB, [DOC], inventory(), wiki_pages())["checks"]["wiki_evidence_has_selected_source_refs"])

    def test_write_tool_or_failed_tool_fails_even_if_citations_valid(self):
        value = evidence()
        value["events"].append({"tool_name": "wiki_write_page", "success": True})
        self.assertFalse(verify.evaluate(value, KB, [DOC], inventory(), wiki_pages())["checks"]["only_read_tools"])
        value["events"][-1] = {"tool_name": "wiki_search", "success": False, "error": "private error"}
        self.assertFalse(verify.evaluate(value, KB, [DOC], inventory(), wiki_pages())["checks"]["no_tool_errors"])

    def test_cases_remain_exact_scope_and_longest_first(self):
        current = inventory()
        eligible = verify.eligible_sources(current, KB)
        cases = verify.cases_for(args(), current, eligible)
        self.assertEqual(cases[0]["knowledge_ids"], [DOC2])
        self.assertEqual(cases[2]["knowledge_ids"], [DOC, DOC2])
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cases.json"
            verify.write_private(path, [{"knowledge_ids": [DOC], "query": "question"},
                                        {"knowledge_ids": ["outside"], "query": "question"}])
            with self.assertRaisesRegex(verify.VerifyError, "qa_source_scope_invalid"):
                verify.cases_for(args("--qa-cases", str(path)), current, eligible)

    def test_explicit_four_source_case_is_preserved_without_expansion(self):
        current = inventory()
        eligible = verify.eligible_sources(current, KB)
        ids = [DOC, DOC2, str(uuid.UUID(int=30)), str(uuid.UUID(int=40))]
        for sid in ids[2:]:
            eligible[sid] = [{"content": "source"}]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cases.json"
            verify.write_private(path, [{"knowledge_ids": ids, "query": "Group question"},
                                        {"knowledge_ids": [DOC], "query": "Single question"}])
            result = verify.cases_for(args("--qa-cases", str(path)), current, eligible)
            self.assertEqual(result[0]["knowledge_ids"], ids)


class SessionTests(unittest.TestCase):
    def execute(self, fail=None):
        calls, api = [], Mock()
        api.sessions = set()
        def request(method, path, body=None, stream=False):
            calls.append((method, path, body))
            if method == "POST" and path == "/sessions":
                if fail == "create":
                    raise verify.VerifyError("transport_failed")
                return {"data": {"id": SESSION}}
            if path.startswith("/agent-chat/"):
                if fail == "chat":
                    raise verify.VerifyError("transport_failed")
                return "data: " + json.dumps(evidence()["events"]) + "\n\ndata: [DONE]\n\n"
            if method == "GET":
                return {"data": evidence()["messages"]}
            if method == "DELETE":
                if fail == "delete":
                    raise verify.VerifyError("http_status_503")
                return {"success": True}
            raise AssertionError("unexpected endpoint")
        api.request.side_effect = request
        with tempfile.TemporaryDirectory() as directory:
            report = verify.run_case(api, args(), {"query": "bounded question", "knowledge_ids": [DOC]},
                {"config": {"model_id": "model"}}, inventory(), wiki_pages(), Path(directory), 1)
            journal = json.loads((Path(directory) / "session-1.json").read_text())
        return report, calls, journal

    def test_success_exact_scope_then_soft_delete_own_session(self):
        report, calls, journal = self.execute()
        self.assertTrue(report["cleaned_up"])
        self.assertTrue(all(report["checks"].values()), report)
        payload = next(body for method, path, body in calls if path.startswith("/agent-chat/"))
        self.assertEqual(payload["knowledge_ids"], [DOC])
        self.assertEqual(payload["knowledge_base_ids"], [])
        self.assertEqual(calls[-1], ("DELETE", "/sessions/" + SESSION, None))
        self.assertEqual(journal["session_id"], SESSION)

    def test_chat_failure_still_deletes_session_and_keeps_failure(self):
        report, calls, _ = self.execute("chat")
        self.assertTrue(report["cleaned_up"])
        self.assertEqual(report["error_code"], "transport_failed")
        self.assertEqual(calls[-1][0], "DELETE")

    def test_unknown_create_result_never_deletes_other_session_or_retries(self):
        report, calls, _ = self.execute("create")
        self.assertEqual(len(calls), 1)
        self.assertFalse(report["cleaned_up"])
        self.assertIn("unknown", report["session_creation_outcome"])

    def test_cleanup_failure_is_reported_and_journal_retains_exact_id(self):
        report, _, journal = self.execute("delete")
        self.assertFalse(report["cleaned_up"])
        self.assertEqual(report["cleanup_error_code"], "http_status_503")
        self.assertEqual(journal["session_id"], SESSION)

    def test_sse_bad_data_and_error_fail_closed(self):
        for stream in ("data: broken\n\n", 'data: {"type":"error"}\n\n', ""):
            with self.assertRaises(verify.VerifyError):
                verify.parse_sse(stream)


class FullRunTests(unittest.TestCase):
    def test_apply_dynamic_nine_sources_all_vectors_two_exact_scope_sessions(self):
        """Exercise real orchestration against an in-memory API, no sockets."""
        current, pages, calls, chats = {"sources": {}, "chunks": {}}, {}, [], {}
        for i in range(9):
            sid, cid = str(uuid.UUID(int=100 + i)), str(uuid.UUID(int=200 + i))
            current["sources"][sid] = {"id": sid, "knowledge_base_id": KB, "title": "Private original",
                                        "parse_status": "completed", "enable_status": "enabled"}
            current["chunks"][cid] = {"id": cid, "knowledge_id": sid, "knowledge_base_id": KB,
                "chunk_type": "text", "content": "private " + "x" * (i + 1), "is_enabled": True, "index_status": "ready"}
            slug = "summary/" + sid
            pages[slug] = {"id": "page-" + sid, "slug": slug, "knowledge_base_id": KB, "status": "published",
                "content": "private Wiki", "source_refs": [sid],
                "page_metadata": {verify.FINGERPRINT_KEY: {sid: "hash@snapshot"}}}
        api = Mock()
        api.sessions = set()
        def request(method, path, body=None, stream=False):
            calls.append((method, path, body))
            plain = urllib.parse.urlsplit(path).path
            if plain == "/knowledge-bases/" + KB:
                return {"data": {"id": KB, "tenant_id": TENANT, "indexing_strategy": {"wiki_enabled": True}}}
            if plain.endswith("/knowledge"):
                return {"data": list(current["sources"].values()), "total": 9}
            if plain.startswith("/knowledge/"):
                return {"data": current["sources"][plain.split("/")[-1]]}
            if plain.startswith("/chunks/"):
                rows = [r for r in current["chunks"].values() if r["knowledge_id"] == plain.split("/")[-1]]
                return {"data": rows, "total": len(rows)}
            if plain.endswith("/wiki/pages"):
                return {"pages": list(pages.values()), "total": 9}
            if "/wiki/pages/" in plain:
                return pages[urllib.parse.unquote(plain.split("/wiki/pages/")[1])]
            if plain.endswith("/hybrid-search"):
                return {"data": [{**c, "match_type": 0, "score": 0.8} for c in current["chunks"].values()]}
            if plain == "/agents/" + verify.AGENT:
                return {"data": {"config": {"allowed_tools": list(verify.READ_TOOLS), "model_id": "model"}}}
            if method == "POST" and plain == "/sessions":
                sid = str(uuid.UUID(int=900 + len(chats)))
                chats[sid] = None
                return {"data": {"id": sid}}
            if plain.startswith("/agent-chat/"):
                sid, selected = plain.split("/")[-1], body["knowledge_ids"]
                self.assertEqual(body["knowledge_base_ids"], [])
                rows = [c for c in current["chunks"].values() if c["knowledge_id"] in selected]
                wiki_output = "".join(f'<page><knowledge_base_id>{KB}</knowledge_base_id><link>[[summary/{doc}|Title]]</link></page>' for doc in selected)
                events = [{"tool_name": "wiki_search", "output": wiki_output, "success": True},
                    {"tool_name": "search_knowledge", "success": True, "output": "original", "results": [
                        {"knowledge_base_id": KB, "knowledge_id": c["knowledge_id"], "chunk_id": c["id"]} for c in rows]}]
                chats[sid] = [{"role": "assistant", "content": " ".join(
                    f'[[summary/{c["knowledge_id"]}|Title]] <kb kb_id="{KB}" chunk_id="{c["id"]}">1</kb>' for c in rows)}]
                return "data: " + json.dumps(events) + "\n\ndata: [DONE]\n\n"
            if plain.startswith("/messages/"):
                return {"data": chats[plain.split("/")[2]]}
            if method == "DELETE":
                return {"success": True}
            raise AssertionError((method, path))
        api.request.side_effect = request
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            verify.write_private(root / "auth.json", {"fake": True})
            with patch.object(verify, "API", return_value=api), contextlib.redirect_stdout(io.StringIO()) as output:
                code = verify.main(["--apply", "--qa-count", "2", "--auth-file", str(root / "auth.json"),
                    "--private-dir", str(root / "private"), "--output", str(root / "report.json")])
            report = json.loads(output.getvalue())
            self.assertEqual(code, 0, report)
            self.assertEqual(report["coverage"]["source_count"], 9)
            self.assertEqual(len(report["vector_search"]), 9)
            self.assertEqual(len(report["qa"]), 2)
            self.assertTrue(all(row["cleaned_up"] for row in report["qa"]))
            self.assertEqual(sum(method == "DELETE" for method, _, _ in calls), 2)
            self.assertNotIn("private Wiki", json.dumps(report))
            self.assertEqual((root / "report.json").stat().st_mode & 0o777, 0o600)


if __name__ == "__main__":
    unittest.main()
