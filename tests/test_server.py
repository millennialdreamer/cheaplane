"""Regression tests for server.py. Run: uv run --with pytest pytest -q  (or python -m unittest)."""
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import server  # noqa: E402


class _FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class AliasFileTests(unittest.TestCase):
    def _with_map_file(self, content):
        fd, path = tempfile.mkstemp(suffix=".json")
        with os.fdopen(fd, "w") as f:
            f.write(content)
        self.addCleanup(os.remove, path)
        return mock.patch.object(server, "_MAP_FILE", path)

    def test_non_object_map_file_is_ignored(self):
        for content in ("[1, 2, 3]", '"deepseek"', "42", "null"):
            with self.subTest(content=content), self._with_map_file(content):
                err = io.StringIO()
                with redirect_stderr(err):
                    aliases = server._get_aliases()
                self.assertEqual(aliases, server.MODEL_ALIASES)
                self.assertIn("not a JSON object", err.getvalue())

    def test_object_map_file_still_applies(self):
        with self._with_map_file('{"deepseek": "deepseek-v4-flash"}'):
            self.assertEqual(server._get_aliases()["deepseek"], "deepseek-v4-flash")


class UppercaseAliasTests(unittest.TestCase):
    def _sent_model(self, model, map_content):
        fd, path = tempfile.mkstemp(suffix=".json")
        with os.fdopen(fd, "w") as f:
            f.write(map_content)
        self.addCleanup(os.remove, path)
        sent = {}

        def fake_urlopen(req, timeout=None):
            sent.update(json.loads(req.data))
            body = {"choices": [{"message": {"content": "ok"}}], "usage": {}}
            return _FakeResponse(json.dumps(body).encode())

        with mock.patch.object(server, "_MAP_FILE", path), \
             mock.patch.object(server, "NO_LOG", True), \
             mock.patch.object(server.urllib.request, "urlopen", fake_urlopen):
            self.assertEqual(server.delegate("say ok", model=model), "ok")
        return sent["model"]

    def test_uppercase_key_in_map_matches_lowercase_request(self):
        self.assertEqual(self._sent_model("smart", '{"Smart": "big-model"}'), "big-model")

    def test_uppercase_request_matches_lowercase_key(self):
        self.assertEqual(self._sent_model("SMART", '{"smart": "big-model"}'), "big-model")

    def test_uppercase_on_both_sides(self):
        self.assertEqual(self._sent_model("SMART", '{"SMART": "big-model"}'), "big-model")

    def test_unknown_alias_passes_through_unchanged(self):
        self.assertEqual(self._sent_model("Raw-Proxy-Name", "{}"), "Raw-Proxy-Name")


class SavingsLedgerTests(unittest.TestCase):
    def test_non_object_lines_are_skipped(self):
        fd, path = tempfile.mkstemp(suffix=".jsonl")
        good = {"ts": 0, "alias": "deepseek", "model": "deepseek",
                "in_tok": 1000, "out_tok": 500, "task_chars": 4000, "out_chars": 2000}
        with os.fdopen(fd, "w") as f:
            f.write("\n".join([json.dumps(good), "42", "[1, 2]", '"text"', "null", "not json"]) + "\n")
        self.addCleanup(os.remove, path)
        with mock.patch.object(server, "LOG_PATH", path):
            report = server.savings()
        self.assertIn("delegated calls : 1", report)

    def test_only_non_object_lines_reports_empty(self):
        fd, path = tempfile.mkstemp(suffix=".jsonl")
        with os.fdopen(fd, "w") as f:
            f.write("42\n[]\n")
        self.addCleanup(os.remove, path)
        with mock.patch.object(server, "LOG_PATH", path):
            self.assertIn("No delegations logged yet", server.savings())


if __name__ == "__main__":
    unittest.main()
