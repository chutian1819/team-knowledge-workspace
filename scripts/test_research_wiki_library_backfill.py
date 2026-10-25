#!/usr/bin/env python3
"""Offline failure-path tests; never access a real API, Docker or model."""
import contextlib
import copy
import importlib.util
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

spec = importlib.util.spec_from_file_location("library_backfill", Path(__file__).with_name("research-wiki-library-backfill.py"))
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)
MODEL = "11111111-2222-4333-8444-555555555555"
DOCS = ["doc-a", "doc-b", "doc-c"]
QUEUE = {"pending_ingest": 0, "pending_finalize": 0, "dead_letter_max_id": 0}


def baseline():
    config = {"type": "document", "embedding_model_id": "existing-embedding",
              "summary_model_id": "existing-summary", "chunking_config": {"chunk_size": 512},
              "indexing_strategy": {"wiki_enabled": True, "vector_enabled": True, "keyword_enabled": True},
              "wiki_config": {"synthesis_model_id": MODEL, **runner.ops.LOW_LOAD}}
    return {"configuration": config,
            "fingerprints": {table: [{"id": doc, "digest": "old-" + doc} for doc in DOCS]
                             for table in ("knowledges", "chunks", "embeddings")},
            "documents": [{"id": doc, "text_chars": i + 1, "parse_status": "completed",
                           "enable_status": "enabled", "pending_subtasks_count": 0, "chunk_count": 1}
                          for i, doc in enumerate(DOCS)]}


class FakeAPI:
    def __init__(self, current):
        self.config = copy.deepcopy(current["configuration"])
        self.events = []
        self.created = set()

    def kb(self):
        return copy.deepcopy(self.config)

    def set_wiki(self, enabled, model):
        self.events.append(("config", enabled))
        if not enabled:
            raise AssertionError("the library runner must never disable existing Wiki")
        self.config["wiki_config"].update(runner.ops.LOW_LOAD)

    def request(self, method, path, body=None):
        if method == "GET" and "/wiki/pages?" in path:
            return {"pages": [], "total_pages": 1}
        if method == "POST" and path == f"/knowledge-bases/{runner.KB}/wiki/ingest":
            doc = body["knowledge_ids"][0]
            self.events.append(("verify", doc))
            return {"status": "already_generated", "knowledge_id": doc, "knowledge_base_id": runner.KB}
        raise AssertionError("unexpected mutation or endpoint: " + method + " " + path)

    def submit(self, api, doc, state, path):
        self.events.append(("submit", doc))
        status = "already_generated" if doc in self.created else "queued"
        self.created.add(doc)
        return {"status": status, "knowledge_id": doc, "knowledge_base_id": runner.KB}

    def wait(self, api, doc, *args):
        self.events.append(("wait", doc))
        return [{"slug": "summary/" + doc, "status": "published", "content_chars": 20}]


class LibrarySafetyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name) / "private"
        self.current = baseline()
        self.api = FakeAPI(self.current)
        self.args = SimpleNamespace(apply=True, auth_file=Path("unused"),
                                    output=Path(self.tmp.name) / "report.json", timeout=30,
                                    poll_interval=5, cooldown=5)

    @contextlib.contextmanager
    def isolated(self, **overrides):
        with contextlib.ExitStack() as stack:
            stack.enter_context(patch.object(runner, "RUN", self.folder))
            stack.enter_context(patch.object(runner.ops, "API", return_value=self.api))
            stack.enter_context(patch.object(runner.ops, "snapshot", side_effect=overrides.get("snapshot", lambda: copy.deepcopy(self.current))))
            stack.enter_context(patch.object(runner.ops, "progress", side_effect=overrides.get("progress", lambda doc: copy.deepcopy(QUEUE))))
            stack.enter_context(patch.object(runner.ops, "submit_ingest", side_effect=overrides.get("submit", self.api.submit)))
            stack.enter_context(patch.object(runner, "wait_complete", side_effect=overrides.get("wait", self.api.wait)))
            stack.enter_context(patch.object(runner, "resource_guard", return_value={"gateway_ok": True}))
            stack.enter_context(patch.object(runner, "background_limit_guard", return_value={"background_model_limit": 2, "redis_ping": "PONG"}))
            stack.enter_context(patch.object(runner.time, "sleep"))
            stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            yield

    def test_plan_is_read_only(self):
        self.args.apply = False
        with self.isolated():
            runner.run(self.args)
        self.assertEqual([], self.api.events)
        self.assertFalse(self.folder.exists())

    def test_sources_are_serial_and_only_native_ingest_routes_used(self):
        with self.isolated():
            runner.run(self.args)
        self.assertEqual([("config", True)] + [(event, doc) for doc in DOCS for event in ("submit", "wait", "verify")], self.api.events)
        result = json.loads(self.args.output.read_text())
        self.assertEqual("completed", result["status"])
        self.assertFalse(result["embedding_rebuild_requested"])
        self.assertFalse(result["reparse_requested"])
        self.assertEqual(0, result["service_restarts"])

    def test_failed_second_source_stops_remaining_and_keeps_wiki_enabled(self):
        def submit(*args):
            if args[1] == DOCS[1]:
                raise runner.ops.SafeError("trigger retry budget exhausted")
            return self.api.submit(*args)
        with self.isolated(submit=submit), self.assertRaises(runner.ops.SafeError):
            runner.run(self.args)
        result = json.loads(self.args.output.read_text())
        self.assertEqual("stopped", result["status"])
        self.assertEqual(1, len(result["documents"]))
        self.assertTrue(result["existing_wiki_left_enabled"])
        self.assertNotIn(("submit", DOCS[2]), self.api.events)
        self.assertEqual([("config", True)], [e for e in self.api.events if e[0] == "config"])

    def test_pending_queue_rejects_before_configuration_update(self):
        with self.isolated(progress=lambda doc: {**QUEUE, "pending_ingest": 1}), self.assertRaises(runner.ops.SafeError):
            runner.run(self.args)
        self.assertEqual([], self.api.events)

    def test_resume_uses_native_idempotence_without_new_logical_jobs(self):
        with self.isolated():
            runner.run(self.args)
            runner.run(self.args)
        self.assertEqual(set(DOCS), self.api.created)
        result = json.loads(self.args.output.read_text())
        self.assertTrue(all(d["acceptance"]["status"] == "already_generated" for d in result["documents"]))
        self.assertEqual(2, len([e for e in self.api.events if e == ("config", True)]))

    def test_source_drift_stops_before_submission(self):
        changed = copy.deepcopy(self.current)
        changed["fingerprints"]["embeddings"][0]["digest"] = "changed"
        snapshots = iter([copy.deepcopy(self.current), changed])
        with self.isolated(snapshot=lambda: next(snapshots)), self.assertRaises(runner.ops.SafeError):
            runner.run(self.args)
        self.assertFalse(any(e[0] == "submit" for e in self.api.events))

    def test_synthesis_drift_before_put_rejects_without_mutation(self):
        original = self.api.kb
        calls = 0
        def kb():
            nonlocal calls
            calls += 1
            value = original()
            if calls >= 2:
                value["wiki_config"]["synthesis_model_id"] = "different"
            return value
        self.api.kb = kb
        with self.isolated(), self.assertRaisesRegex(runner.ops.SafeError, "synthesis model changed"):
            runner.run(self.args)
        self.assertEqual([], self.api.events)

    def test_synthesis_drift_between_sources_stops_before_next_source(self):
        def wait(*args):
            pages = self.api.wait(*args)
            self.api.config["wiki_config"]["synthesis_model_id"] = "different"
            return pages
        with self.isolated(wait=wait), self.assertRaisesRegex(runner.ops.SafeError, "synthesis model changed"):
            runner.run(self.args)
        self.assertEqual([("submit", DOCS[0])], [e for e in self.api.events if e[0] == "submit"])
        self.assertTrue(self.api.config["indexing_strategy"]["wiki_enabled"])

    def test_binding_changes_are_rejected_even_when_limits_match(self):
        original = self.current["configuration"]
        for key, value in (("embedding_model_id", "new"), ("summary_model_id", "new"),
                           ("chunking_config", {"chunk_size": 1024})):
            with self.subTest(key=key):
                changed = copy.deepcopy(original)
                changed[key] = value
                with self.assertRaises(runner.ops.SafeError):
                    runner.require_limits(changed, original)

    def test_missing_low_load_and_disabled_index_rejected(self):
        original = self.current["configuration"]
        for key in runner.ops.LOW_LOAD:
            changed = copy.deepcopy(original)
            del changed["wiki_config"][key]
            with self.subTest(key=key), self.assertRaises(runner.ops.SafeError):
                runner.require_limits(changed, original)
        for key in ("vector_enabled", "keyword_enabled", "wiki_enabled"):
            changed = copy.deepcopy(original)
            changed["indexing_strategy"][key] = False
            with self.subTest(key=key), self.assertRaises(runner.ops.SafeError):
                runner.require_limits(changed, original)

    def test_user_additions_preserved_but_resume_inventory_not_silently_expanded(self):
        added = copy.deepcopy(self.current)
        added["fingerprints"]["knowledges"].append({"id": "user-new", "digest": "new"})
        checks = runner.preserved(self.current, added)
        self.assertEqual(["user-new"], checks["knowledges"]["added_ids"])
        runner.ops.private_json(self.folder / "before.json", self.current)
        with self.isolated(snapshot=lambda: added), self.assertRaisesRegex(runner.ops.SafeError, "new user sources"):
            runner.run(self.args)
        self.assertEqual([], self.api.events)

    def test_deletion_and_existing_row_changes_fail_preservation(self):
        for table in ("knowledges", "chunks", "embeddings"):
            for change in ("delete", "modify"):
                changed = copy.deepcopy(self.current)
                if change == "delete":
                    changed["fingerprints"][table].pop()
                else:
                    changed["fingerprints"][table][0]["digest"] = "new"
                with self.subTest(table=table, change=change), self.assertRaises(runner.ops.SafeError):
                    runner.preserved(self.current, changed)

    def test_wait_rejects_new_dead_letter_without_mutation(self):
        api = Mock()
        api.matching_pages.return_value = []
        with patch.object(runner.ops, "progress", return_value={**QUEUE, "dead_letter_max_id": 1}), self.assertRaisesRegex(runner.ops.SafeError, "dead letter"):
            runner.wait_complete(api, DOCS[0], QUEUE, self.folder, 30, 5)
        api.set_wiki.assert_not_called()

    def test_wait_requires_two_quiet_polls_and_nonempty_summary(self):
        api = Mock()
        api.matching_pages.side_effect = [[], [{"slug": "summary/" + DOCS[0], "status": "published", "content_chars": 30}]] * 2 + [[{"slug": "summary/" + DOCS[0], "status": "published", "content_chars": 30}]]
        with patch.object(runner.ops, "progress", return_value=QUEUE), patch.object(runner.time, "sleep") as sleep:
            pages = runner.wait_complete(api, DOCS[0], QUEUE, self.folder, 30, 5)
        self.assertEqual(5, api.matching_pages.call_count)
        self.assertEqual(4, sleep.call_count)
        self.assertEqual(30, pages[0]["content_chars"])


class ResourceGuardTests(unittest.TestCase):
    def resources(self, host_free=20 * 1024**3, vm_free=7 * 1024**3, vm_percent=87,
                  memory=2 * 1024**3, healthy=True):
        def command(argv, **kwargs):
            if "df" in argv:
                return SimpleNamespace(stdout=f"Filesystem blocks used available use mounted\n/dev/vda 60000000 50000000 {vm_free // 1024} {vm_percent}% /var/lib/docker\n")
            if "free" in argv:
                return SimpleNamespace(stdout=f"Mem: 8589934592 0 0 0 0 {memory}\n")
            if argv[:2] == ["docker", "inspect"]:
                return SimpleNamespace(stdout=json.dumps({"Running": True, "Health": {"Status": "healthy" if healthy else "unhealthy"}}))
            raise AssertionError("unexpected subprocess")
        response = io.StringIO('{"registration_mode":"invite_register"}')
        response.status = 200
        opener = Mock()
        opener.open.return_value = response
        return contextlib.ExitStack(), command, response, opener, host_free

    def invoke(self, **values):
        stack, command, response, opener, host_free = self.resources(**values)
        with stack:
            stack.enter_context(patch.object(runner.shutil, "disk_usage", return_value=SimpleNamespace(free=host_free)))
            stack.enter_context(patch.object(runner.subprocess, "run", side_effect=command))
            stack.enter_context(patch.object(runner.urllib.request, "build_opener", return_value=opener))
            return runner.resource_guard()

    def test_healthy_resources_pass(self):
        self.assertTrue(self.invoke()["gateway_ok"])

    def test_each_resource_threshold_blocks(self):
        for values in ({"host_free": 9 * 1024**3}, {"vm_free": 4 * 1024**3},
                       {"vm_percent": 92}, {"memory": 511 * 1024**2}, {"healthy": False}):
            with self.subTest(values=values), self.assertRaises(runner.ops.SafeError):
                self.invoke(**values)

    def test_background_limit_and_redis_fail_closed_without_exposing_credentials(self):
        for limit in (None, 0, 3, "2"):
            with self.subTest(limit=limit), patch.object(runner.ops, "sql", return_value=[{"max_concurrency": limit}]), patch.object(runner.subprocess, "run") as command, self.assertRaises(runner.ops.SafeError):
                runner.background_limit_guard(MODEL)
            command.assert_not_called()
        calls = []
        def command(argv, **kwargs):
            calls.append((argv, kwargs))
            if "inspect" in argv:
                return SimpleNamespace(stdout=json.dumps(["REDIS_PASSWORD=test-secret", "REDIS_USERNAME=test-user"]))
            return SimpleNamespace(stdout="NOAUTH\n")
        with patch.object(runner.ops, "sql", return_value=[{"max_concurrency": 2}]), patch.object(runner.subprocess, "run", side_effect=command), self.assertRaisesRegex(runner.ops.SafeError, "Redis is unavailable"):
            runner.background_limit_guard(MODEL)
        self.assertNotIn("test-secret", json.dumps(calls[1][0]))
        self.assertEqual("test-secret\ntest-user\n", calls[1][1]["input"])


if __name__ == "__main__":
    unittest.main()
