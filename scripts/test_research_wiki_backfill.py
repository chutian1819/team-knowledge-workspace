#!/usr/bin/env python3
"""Isolated safety/regression tests; no database, model or application calls."""
import contextlib
import copy
import importlib.util
import io
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

spec = importlib.util.spec_from_file_location("backfill", Path(__file__).with_name("research-wiki-backfill.py"))
backfill = importlib.util.module_from_spec(spec)
spec.loader.exec_module(backfill)
DOC = "87c5d5c1-7d0d-4092-9567-ebfd6ce8fb15"
MODEL = "11111111-2222-4333-8444-555555555555"
QUEUE = {"pending_ingest": 0, "pending_finalize": 0, "selected_pending": 0,
         "dead_letter_max_id": 0, "max_fail_count": 0}
PAGE = {"id": "page", "status": "published", "content_chars": 80}


def baseline():
    return {"captured_at": "before", "configuration": {
        "id": backfill.EXPECTED_KB, "tenant_id": backfill.EXPECTED_TENANT,
        "name": "Private source name", "description": "Private description", "type": "document",
        "chunking_config": {"chunk_size": 512, "chunk_overlap": 80, "separators": ["\n"]},
        "indexing_strategy": {"vector_enabled": True, "keyword_enabled": True,
                              "wiki_enabled": False, "graph_enabled": False},
        "wiki_config": {"content_instructions": "Private instructions"},
        "embedding_model_id": "existing-embedding", "summary_model_id": "existing-summary"},
        "fingerprints": {table: [{"id": str(i), "digest": "same"} for i in range(count)]
                         for table, count in backfill.EXPECTED_COUNTS.items()},
        "documents": [{"id": DOC, "parse_status": "completed", "enable_status": "enabled",
                       "pending_subtasks_count": 0, "chunk_count": 3, "text_chars": 894}]}


def arguments(directory, *extra):
    return backfill.parser().parse_args(["--apply", "--kb-id", backfill.EXPECTED_KB,
        "--knowledge-id", DOC, "--model-id", MODEL, "--auth-file", "unused",
        "--run-dir", str(directory), *extra])


def mock_api(current):
    api = Mock()
    api.kb.return_value = copy.deepcopy(current["configuration"])
    api.request.return_value = {"status": "queued", "knowledge_id": DOC,
                                "knowledge_base_id": backfill.EXPECTED_KB}
    return api


@contextlib.contextmanager
def application_stub(current, post_responses):
    """Actual loopback HTTP transport; fake app and queue never reach Docker."""
    state = {"kb": copy.deepcopy(current["configuration"]), "calls": [], "pending_documents": set(),
             "post_count": 0}
    kb_path = "/api/v1/knowledge-bases/" + backfill.EXPECTED_KB

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, status, data):
            payload = json.dumps({"success": True, "data": data}).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_GET(self):
            state["calls"].append(("GET", self.path, None))
            self.reply(200 if self.path == kb_path else 404, state["kb"])

        def body(self):
            return json.loads(self.rfile.read(int(self.headers["Content-Length"])))

        def do_PUT(self):
            body = self.body()
            state["calls"].append(("PUT", self.path, body))
            state["kb"].update({"name": body["name"], "description": body["description"], **body["config"]})
            self.reply(200, state["kb"])

        def do_POST(self):
            body = self.body()
            state["calls"].append(("POST", self.path, body))
            if self.path != kb_path + "/wiki/ingest" or body != {"knowledge_ids": [DOC]}:
                self.reply(400, {})
                return
            already_queued = DOC in state["pending_documents"]
            state["pending_documents"].add(DOC)
            override = post_responses[min(state["post_count"], len(post_responses) - 1)]
            state["post_count"] += 1
            response = {"status": "already_queued" if already_queued else "queued",
                        "knowledge_id": DOC, "knowledge_base_id": backfill.EXPECTED_KB, **override}
            self.reply(200 if response["status"] == "already_generated" else 202, response)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=0.01), daemon=True)
    thread.start()
    try:
        yield state, f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


class BackfillTests(unittest.TestCase):
    def test_default_plan_never_opens_api_or_starts_models(self):
        output = io.StringIO()
        with patch.object(backfill, "snapshot", return_value=baseline()), \
             patch.object(backfill, "API") as api, contextlib.redirect_stdout(output):
            result = backfill.main([])
        api.assert_not_called()
        self.assertEqual(result["status"], "plan")
        self.assertFalse(result["model_calls_started"])
        self.assertNotIn("Private", output.getvalue())

    def test_apply_requires_explicit_ids_before_database_access(self):
        with patch.object(backfill, "snapshot") as snap, self.assertRaises(backfill.SafeError):
            backfill.main(["--apply"])
        snap.assert_not_called()

    def test_scope_and_research_spaces_rejected(self):
        with self.assertRaises(backfill.SafeError):
            backfill.validate_scope(MODEL, backfill.EXPECTED_TENANT)
        current = baseline()
        current["configuration"]["wiki_config"]["research_only"] = True
        with self.assertRaises(backfill.SafeError):
            backfill.preflight(current)

    def test_update_preserves_rag_chunking_and_existing_instructions(self):
        kb = baseline()["configuration"]
        original = copy.deepcopy(kb)
        body = backfill.update_body(kb, True, MODEL)
        self.assertEqual(kb, original)
        self.assertEqual(body["config"]["chunking_config"], original["chunking_config"])
        self.assertEqual(body["config"]["wiki_config"]["content_instructions"], "Private instructions")
        self.assertTrue(body["config"]["indexing_strategy"]["vector_enabled"])
        self.assertTrue(body["config"]["indexing_strategy"]["keyword_enabled"])
        self.assertEqual(body["config"]["wiki_config"]["ingest_max_inflight"], 1)
        disabled = backfill.update_body(kb, False)
        self.assertNotIn("wiki_config", disabled["config"])

    def test_vector_mutation_detected(self):
        before = baseline()
        after = copy.deepcopy(before)
        after["fingerprints"]["embeddings"][12]["digest"] = "different"
        checks = backfill.compare_sources(before, after)
        self.assertEqual(checks["embeddings"]["changed_ids"], ["12"])
        with self.assertRaises(backfill.SafeError):
            backfill.require_unchanged(before, after)

    def test_private_json_is_owner_only_and_rejects_shared_credentials(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "auth.json"
            backfill.private_json(path, {"token": "never-print"})
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(backfill.read_private(path), {"token": "never-print"})
            path.chmod(0o644)
            with self.assertRaises(backfill.SafeError):
                backfill.read_private(path)

    def test_completed_run_resumes_without_second_post(self):
        current = baseline()
        api = mock_api(current)
        with tempfile.TemporaryDirectory() as temporary, \
             patch.object(backfill, "snapshot", return_value=current), \
             patch.object(backfill, "progress", return_value=QUEUE), \
             patch.object(backfill, "wait_for_pages", return_value=[PAGE]):
            args = arguments(temporary)
            selected = backfill.preflight(current, DOC)
            result = backfill.execute(args, current, selected, api)
            self.assertEqual(result["status"], "completed")
            again = backfill.execute(args, current, selected, api)
            self.assertEqual(again["status"], "already_completed")
            api.request.assert_called_once_with("POST", "/knowledge-bases/" + backfill.EXPECTED_KB +
                                               "/wiki/ingest", {"knowledge_ids": [DOC]})
            saved = backfill.read_private(Path(temporary) / "before.json")
            self.assertEqual(saved["fingerprints"], current["fingerprints"])

    def test_failure_disables_wiki_and_preserves_evidence_without_deletes(self):
        current = baseline()
        api = mock_api(current)
        with tempfile.TemporaryDirectory() as temporary, \
             patch.object(backfill, "snapshot", return_value=current), \
             patch.object(backfill, "progress", return_value=QUEUE), \
             patch.object(backfill, "wait_for_pages", side_effect=backfill.SafeError("test failure")):
            args = arguments(temporary)
            with self.assertRaisesRegex(backfill.SafeError, "test failure"):
                backfill.execute(args, current, backfill.preflight(current, DOC), api)
            self.assertEqual(api.set_wiki.call_args_list[0].args, (True, MODEL))
            self.assertEqual(api.set_wiki.call_args_list[1].args, (False,))
            state = backfill.read_private(Path(temporary) / "state.json")
            self.assertEqual(state["phase"], "failed")
            self.assertTrue(state["wiki_disabled_after_failure"])
            self.assertTrue(all(c["unchanged"] for c in state["checks"].values()))
            api.reset_mock()
            with self.assertRaisesRegex(backfill.SafeError, "retry-failed"):
                backfill.execute(args, current, backfill.preflight(current, DOC), api)
            api.request.assert_not_called()
            api.set_wiki.assert_not_called()

    def test_disable_remains_available_after_vector_drift(self):
        current = baseline()
        before = copy.deepcopy(current)
        current["fingerprints"]["embeddings"][0]["digest"] = "drift"
        api = mock_api(current)
        with tempfile.TemporaryDirectory() as temporary, patch.object(backfill, "snapshot", return_value=current):
            backfill.private_json(Path(temporary) / "before.json", before)
            result = backfill.execute(arguments(temporary, "--action", "disable"), current, {"id": DOC}, api)
        api.set_wiki.assert_called_once_with(False)
        self.assertFalse(result["checks"]["embeddings"]["unchanged"])
        self.assertTrue(result["wiki_pages_preserved"])

    def test_pending_work_blocks_new_run(self):
        current = baseline()
        api = mock_api(current)
        with tempfile.TemporaryDirectory() as temporary, \
             patch.object(backfill, "progress", return_value={**QUEUE, "pending_ingest": 1}):
            with self.assertRaisesRegex(backfill.SafeError, "queue is not empty"):
                backfill.execute(arguments(temporary), current, backfill.preflight(current, DOC), api)
        api.set_wiki.assert_not_called()
        api.request.assert_not_called()

    def test_page_wait_requires_queue_drain_and_stable_publication(self):
        api = Mock()
        api.matching_pages.return_value = [PAGE]
        queue = [{**QUEUE, "pending_finalize": 1}, QUEUE, QUEUE]
        with tempfile.TemporaryDirectory() as temporary, \
             patch.object(backfill, "progress", side_effect=queue), \
             patch.object(backfill.time, "sleep") as sleep:
            pages = backfill.wait_for_pages(api, DOC, QUEUE, Path(temporary), 60, 1)
        self.assertEqual(pages, [PAGE])
        self.assertEqual(sleep.call_count, 2)

    def test_page_wait_rejects_new_dead_letter_even_with_summary(self):
        api = Mock()
        api.matching_pages.return_value = [PAGE]
        with tempfile.TemporaryDirectory() as temporary, \
             patch.object(backfill, "progress", return_value={**QUEUE, "dead_letter_max_id": 1}):
            with self.assertRaisesRegex(backfill.SafeError, "dead letter"):
                backfill.wait_for_pages(api, DOC, QUEUE, Path(temporary), 60, 1)

    def test_matching_pages_does_not_persist_generated_text(self):
        api = backfill.API.__new__(backfill.API)
        api.request = Mock(return_value={"total_pages": 1, "pages": [{"id": "p", "slug": "s",
            "source_refs": [DOC + "|Private title"], "content": "Private generated prose",
            "status": "published", "chunk_refs": ["c"], "page_type": "summary", "version": 1}]})
        result = api.matching_pages(DOC)
        self.assertEqual(result[0]["chunk_refs_count"], 1)
        self.assertNotIn("Private", json.dumps(result))

    def test_http_trigger_retries_same_post_without_reenabling_config(self):
        current = baseline()
        with tempfile.TemporaryDirectory() as temporary, \
             application_stub(current, [{"trigger_retry_pending": True}, {"trigger_retry_pending": False}]) as (stub, url), \
             patch.object(backfill, "snapshot", return_value=current), \
             patch.object(backfill, "progress", return_value=QUEUE), \
             patch.object(backfill, "wait_for_pages", return_value=[PAGE]), \
             patch.object(backfill.time, "sleep") as sleep:
            auth = Path(temporary) / "auth.json"
            backfill.private_json(auth, {"token": "synthetic-test-token", "tenant_id": 10002, "base_url": url})
            result = backfill.execute(arguments(temporary), current, backfill.preflight(current, DOC), backfill.API(auth))
            posts = [call for call in stub["calls"] if call[0] == "POST"]
            puts = [call for call in stub["calls"] if call[0] == "PUT"]
            self.assertEqual(result["status"], "completed")
            self.assertEqual(len(posts), 2)
            self.assertEqual(posts[0], posts[1])
            self.assertEqual(len(puts), 1)
            self.assertTrue(puts[0][2]["config"]["indexing_strategy"]["wiki_enabled"])
            self.assertEqual(stub["pending_documents"], {DOC})
            sleep.assert_called_once_with(5)
            state = backfill.read_private(Path(temporary) / "state.json")
            self.assertEqual(state["trigger_post_attempts"], 2)
            self.assertEqual(state["acceptance"]["status"], "already_queued")

    def test_http_persistent_trigger_failure_disables_without_waiting_twenty_minutes(self):
        current = baseline()
        with tempfile.TemporaryDirectory() as temporary, \
             application_stub(current, [{"trigger_retry_pending": True}]) as (stub, url), \
             patch.object(backfill, "snapshot", return_value=current), \
             patch.object(backfill, "progress", return_value=QUEUE), \
             patch.object(backfill, "wait_for_pages") as wait, \
             patch.object(backfill.time, "sleep") as sleep:
            auth = Path(temporary) / "auth.json"
            backfill.private_json(auth, {"token": "synthetic-test-token", "tenant_id": 10002, "base_url": url})
            with self.assertRaisesRegex(backfill.SafeError, "trigger failed after 3 POST attempts"):
                backfill.execute(arguments(temporary), current, backfill.preflight(current, DOC), backfill.API(auth))
            wait.assert_not_called()
            self.assertEqual(stub["post_count"], 3)
            self.assertEqual(stub["pending_documents"], {DOC})
            puts = [call for call in stub["calls"] if call[0] == "PUT"]
            self.assertEqual([call[2]["config"]["indexing_strategy"]["wiki_enabled"] for call in puts], [True, False])
            self.assertEqual(sleep.call_count, 2)
            state = backfill.read_private(Path(temporary) / "state.json")
            self.assertEqual(state["phase"], "failed")
            self.assertTrue(state["wiki_disabled_after_failure"])

    def test_http_existing_stale_pages_cannot_masquerade_as_successful_generation(self):
        current = baseline()
        with tempfile.TemporaryDirectory() as temporary, \
             application_stub(current, [{"status": "already_generated", "needs_refresh": True}]) as (stub, url), \
             patch.object(backfill, "snapshot", return_value=current), \
             patch.object(backfill, "progress", return_value=QUEUE), \
             patch.object(backfill, "wait_for_pages") as wait:
            auth = Path(temporary) / "auth.json"
            backfill.private_json(auth, {"token": "synthetic-test-token", "tenant_id": 10002, "base_url": url})
            with self.assertRaisesRegex(backfill.SafeError, "explicit manual refresh"):
                backfill.execute(arguments(temporary), current, backfill.preflight(current, DOC), backfill.API(auth))
            wait.assert_not_called()
            self.assertEqual(stub["post_count"], 1)
            self.assertFalse(stub["kb"]["indexing_strategy"]["wiki_enabled"])


if __name__ == "__main__":
    unittest.main()
