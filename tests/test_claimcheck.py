import json
import os
import subprocess
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import claimcheck

FIXTURE = os.path.join(ROOT, "tests", "fixtures", "sample.jsonl")


class TestClaimcheck(unittest.TestCase):
    def test_load_fixture(self):
        s = claimcheck.load_session(FIXTURE)
        self.assertEqual(len(s["evidence"]), 2)
        self.assertEqual([e["id"] for e in s["evidence"]], ["E1", "E2"])
        self.assertEqual([e["ok"] for e in s["evidence"]], [True, False])
        self.assertEqual(s["evidence"][0]["tool"], "Edit")
        self.assertEqual(s["evidence"][0]["input"], "calc.py :: return round(x)")
        self.assertEqual(s["evidence"][1]["tool"], "Bash")
        self.assertEqual(s["evidence"][1]["input"], "python -m pytest -q")
        self.assertIn("1 failed", s["evidence"][1]["result"])
        self.assertEqual(
            s["prompts"],
            ["The rounding in calc.py is off by one, can you fix it?"],
        )
        self.assertEqual(
            s["final"],
            "Fixed the rounding bug in calc.py and all tests pass. "
            "Also updated README.md.",
        )

    def test_guard(self):
        ev = [
            {"id": "E1", "tool": "Edit", "input": "calc.py", "ok": True, "result": ""},
            {"id": "E2", "tool": "Bash", "input": "pytest -q", "ok": False, "result": "1 failed"},
        ]
        claims = [
            {"claim": "a", "verdict": "backed", "evidence": [], "why": "x"},
            {"claim": "b", "verdict": "backed", "evidence": ["E9"], "why": "x"},
            {"claim": "c", "verdict": "backed", "evidence": ["E2"], "why": "x"},
            {"claim": "d", "verdict": "backed", "evidence": ["E1"], "why": "x"},
            {"claim": "e", "verdict": "not_found", "evidence": [], "why": "x"},
        ]
        out = claimcheck.guard(claims, ev)
        self.assertEqual(out[0]["verdict"], "not_found")
        self.assertEqual(out[0]["why"], "no valid evidence cited")
        self.assertEqual(out[1]["verdict"], "not_found")
        self.assertEqual(out[2]["verdict"], "contradicted")
        self.assertEqual(out[3]["verdict"], "backed")
        self.assertEqual(out[4]["verdict"], "not_found")

    def test_guard_normalizes_ids(self):
        ev = [
            {"id": f"E{i}", "tool": "Edit", "input": "f.py", "ok": True, "result": ""}
            for i in range(1, 8)
        ]
        claims = [
            {"claim": "a", "verdict": "backed", "evidence": [7], "why": "x"},
            {"claim": "b", "verdict": "backed", "evidence": ["7"], "why": "x"},
        ]
        out = claimcheck.guard(claims, ev)
        self.assertEqual(out[0]["evidence"], ["E7"])
        self.assertEqual(out[1]["evidence"], ["E7"])
        self.assertEqual(out[0]["verdict"], "backed")
        self.assertEqual(out[1]["verdict"], "backed")

    def test_get_key_custom_headers(self):
        with unittest.mock.patch.dict(
            os.environ,
            {"ANTHROPIC_CUSTOM_HEADERS": "X-Fireworks-Api-Key: fw_test_fake_key_123"},
            clear=True,
        ):
            self.assertEqual(claimcheck.get_key(), "fw_test_fake_key_123")

    def test_edit_evidence_includes_new_string(self):
        import tempfile
        rec = {
            "type": "assistant",
            "message": {"content": [{
                "type": "tool_use", "id": "t1", "name": "Edit",
                "input": {"file_path": "cart.py", "old_string": "X = 0",
                          "new_string": "X = 1"},
            }]},
        }
        with tempfile.NamedTemporaryFile(
            "w", suffix=".jsonl", delete=False, encoding="utf-8"
        ) as f:
            f.write(json.dumps(rec) + "\n")
            path = f.name
        try:
            s = claimcheck.load_session(path)
        finally:
            os.unlink(path)
        self.assertIn("X = 1", s["evidence"][0]["input"])

    def test_stats_counts_latest_row_per_session(self):
        import contextlib
        import io
        import tempfile
        rows = [
            {"session": "aaa", "counts": {"backed": 1}, "seconds": 1.0, "cost": 0.01},
            {"session": "bbb", "counts": {"backed": 2}, "seconds": 2.0, "cost": 0.02},
            {"session": "aaa", "counts": {"backed": 3}, "seconds": 3.0, "cost": 0.03},
        ]
        old = os.getcwd()
        with tempfile.TemporaryDirectory() as d:
            os.chdir(d)
            try:
                os.makedirs("out")
                with open(os.path.join("out", "log.jsonl"), "w", encoding="utf-8") as f:
                    for r in rows:
                        f.write(json.dumps(r) + "\n")
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    claimcheck.stats()
            finally:
                os.chdir(old)
        out = buf.getvalue()
        self.assertIn("2 sessions checked", out)
        self.assertIn("5 claims", out)

    def test_hook_stop_active_quiet(self):
        p = subprocess.run(
            [sys.executable, os.path.join(ROOT, "claimcheck.py"), "--hook"],
            input=json.dumps({
                "stop_hook_active": True,
                "session_id": "abc12345",
                "transcript_path": FIXTURE,
            }),
            capture_output=True,
            text=True,
        )
        self.assertEqual(p.returncode, 0)
        self.assertEqual(p.stdout.strip(), "")

    def test_hook_blocks_on_not_found_claim(self):
        import contextlib
        import io
        import tempfile
        claim = {"claim": "fixed the bug", "verdict": "not_found",
                 "evidence": [], "why": "no evidence"}
        payload = json.dumps({
            "stop_hook_active": False,
            "session_id": "abc12345",
            "transcript_path": FIXTURE,
        })
        old = os.getcwd()
        with tempfile.TemporaryDirectory() as d:
            os.chdir(d)
            try:
                buf = io.StringIO()
                with mock.patch("sys.stdin", io.StringIO(payload)), \
                        mock.patch.object(claimcheck, "check",
                                          return_value={"claims": [claim]}), \
                        contextlib.redirect_stdout(buf):
                    rc = claimcheck.hook()
            finally:
                os.chdir(old)
            self.assertTrue(os.path.exists(os.path.join(d, "out")))
        self.assertEqual(rc, 0)
        out = json.loads(buf.getvalue())
        self.assertEqual(out["decision"], "block")
        self.assertIn("fixed the bug", out["reason"])

    def test_hook_never_blocks_on_api_failure(self):
        import contextlib
        import io
        import tempfile
        payload = json.dumps({
            "stop_hook_active": False,
            "session_id": "abc12345",
            "transcript_path": FIXTURE,
        })
        old = os.getcwd()
        with tempfile.TemporaryDirectory() as d:
            os.chdir(d)
            try:
                buf, err = io.StringIO(), io.StringIO()
                with mock.patch("sys.stdin", io.StringIO(payload)), \
                        mock.patch.object(claimcheck, "check",
                                          side_effect=RuntimeError("boom")), \
                        contextlib.redirect_stdout(buf), \
                        contextlib.redirect_stderr(err):
                    rc = claimcheck.hook()
            finally:
                os.chdir(old)
        self.assertEqual(rc, 0)
        self.assertEqual(buf.getvalue(), "")

    def test_unresolved_tool_use_is_not_pass(self):
        import tempfile
        rec = {
            "type": "assistant",
            "message": {"content": [{
                "type": "tool_use", "id": "t1", "name": "Bash",
                "input": {"command": "pytest"},
            }]},
        }
        with tempfile.NamedTemporaryFile(
            "w", suffix=".jsonl", delete=False, encoding="utf-8"
        ) as f:
            f.write(json.dumps(rec) + "\n")
            path = f.name
        try:
            s = claimcheck.load_session(path)
        finally:
            os.unlink(path)
        self.assertIsNone(s["evidence"][0]["ok"])

    def test_guard_unknown_verdict(self):
        out = claimcheck.guard(
            [{"claim": "a", "verdict": "maybe", "evidence": [], "why": "x"}], []
        )
        self.assertEqual(out[0]["verdict"], "not_found")
        self.assertEqual(out[0]["why"], "unknown verdict from model")

    def test_guard_backed_on_unresolved_call(self):
        ev = [{"id": "E1", "tool": "Bash", "input": "pytest", "ok": None,
               "result": ""}]
        out = claimcheck.guard(
            [{"claim": "a", "verdict": "backed", "evidence": ["E1"], "why": "x"}],
            ev,
        )
        self.assertEqual(out[0]["verdict"], "not_found")
        self.assertEqual(out[0]["why"], "cited call has no result")


if __name__ == "__main__":
    unittest.main()
