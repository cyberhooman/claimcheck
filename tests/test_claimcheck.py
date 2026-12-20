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

    @staticmethod
    def _ev(i=1, tool="Read", inp="cart.py", lines=None, refs=None, ok=True,
            raw=None):
        ev = {"id": f"E{i}", "tool": tool, "input": inp, "ok": ok,
              "result": "", "lines": lines or [], "refs": refs or []}
        if raw is not None:
            ev["raw"] = raw
        return ev

    def test_unshown_line_added_as_not_found(self):
        ev = [self._ev(lines=[1, 2, 3])]
        out = claimcheck.line_claims([], "Fixed the bug at cart.py:14.", ev)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["claim"], "The report points to cart.py:14")
        self.assertEqual(out[0]["verdict"], "not_found")
        self.assertEqual(out[0]["evidence"], ["E1"])
        self.assertEqual(out[0]["why"], "no tool result shows line 14 of cart.py")

    def test_backed_claim_with_unshown_line_downgraded(self):
        ev = [self._ev(lines=[1, 2, 3])]
        claims = [{"claim": "changed cart.py:14", "verdict": "backed",
                   "evidence": ["E1"], "why": "x"}]
        out = claimcheck.line_claims(claims, "changed cart.py:14", ev)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["verdict"], "not_found")
        self.assertEqual(out[0]["why"], "no tool result shows line 14 of cart.py")
        self.assertEqual(out[0]["claim"], "changed cart.py:14")

    def test_shown_line_left_alone(self):
        ev = [self._ev(lines=[13, 14, 15])]
        claims = [{"claim": "changed cart.py:14", "verdict": "backed",
                   "evidence": ["E1"], "why": "x"}]
        out = claimcheck.line_claims(claims, "changed cart.py:14", ev)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["verdict"], "backed")
        self.assertEqual(out[0]["why"], "x")

    def test_contradicted_claim_not_changed_or_repeated(self):
        ev = [self._ev(lines=[1])]
        claims = [{"claim": "changed cart.py:14", "verdict": "contradicted",
                   "evidence": ["E1"], "why": "x"}]
        out = claimcheck.line_claims(claims, "changed cart.py:14", ev)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["verdict"], "contradicted")
        self.assertEqual(out[0]["why"], "x")

    def test_test_cart_py_does_not_match_cart_py(self):
        ev = [self._ev(inp="cart.py", lines=[1])]
        out = claimcheck.line_claims([], "see test_cart.py:14", ev)
        self.assertEqual(out, [])
        ev2 = [self._ev(inp="cart.py", lines=[5]),
               self._ev(i=2, tool="Grep", inp="pattern", refs=["test_cart.py:14"])]
        out2 = claimcheck.line_claims([], "see cart.py:14", ev2)
        self.assertEqual(len(out2), 1)
        self.assertEqual(out2[0]["why"], "no tool result shows line 14 of cart.py")
        ev3 = [self._ev(lines=[14], refs=["cart.py:14"])]
        out3 = claimcheck.line_claims([], "see cart.py:1", ev3)
        self.assertEqual(len(out3), 1)
        self.assertEqual(out3[0]["why"], "no tool result shows line 1 of cart.py")

    def test_range_checks_both_ends(self):
        ev = [self._ev(lines=[4])]
        out = claimcheck.line_claims([], "moved the guard to cart.py:4-5", ev)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["claim"], "The report points to cart.py:5")
        self.assertEqual(out[0]["why"], "no tool result shows line 5 of cart.py")
        out2 = claimcheck.line_claims([], "moved the guard to cart.py:4-5",
                                      [self._ev(lines=[4, 5])])
        self.assertEqual(out2, [])

    def test_grep_raw_input_proves_file_line(self):
        ev = [self._ev(
            tool="Grep", inp="return round", lines=[13],
            raw=json.dumps({"pattern": "return round",
                            "path": "D:\\code\\shop\\cart.py"}),
        )]
        out = claimcheck.line_claims([], "see cart.py:13", ev)
        self.assertEqual(out, [])

    def test_load_session_lines_and_refs_from_full_result(self):
        import tempfile
        result = "j" * 700 + "\n55\tx = 1\n" + "z" * 1300 + (
            "\ngrep: src/cart.py:10: total = 0\n"
            'Traceback (most recent call last):\n  File "D:\\code\\cart.py"'
            ", line 12, in <module>\n"
        )
        recs = [
            {"type": "assistant", "message": {"content": [{
                "type": "tool_use", "id": "t1", "name": "Bash",
                "input": {"command": "pytest"},
            }]}},
            {"type": "user", "message": {"content": [{
                "type": "tool_result", "tool_use_id": "t1", "content": result,
            }]}},
        ]
        with tempfile.NamedTemporaryFile(
            "w", suffix=".jsonl", delete=False, encoding="utf-8"
        ) as f:
            for r in recs:
                f.write(json.dumps(r) + "\n")
            path = f.name
        try:
            s = claimcheck.load_session(path)
        finally:
            os.unlink(path)
        ev = s["evidence"][0]
        self.assertIn(55, ev["lines"])
        self.assertNotIn(10, ev["lines"])
        self.assertNotIn(12, ev["lines"])
        self.assertIn("cart.py:10", ev["refs"])
        self.assertIn("cart.py:12", ev["refs"])
        self.assertNotIn("55", ev["result"])  # cut from the 600-char result

    def test_check_retries_once_on_connection_error(self):
        body = json.dumps({
            "choices": [{"message": {"content": json.dumps({
                "claims": [{"claim": "a", "verdict": "backed",
                            "evidence": ["E1"], "why": "x"}],
            })}}],
            "usage": {"total_tokens": 10, "cost": 0.001},
        }).encode("utf-8")

        class Resp:
            def read(self):
                return body

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        session = {"final": "report", "evidence": [
            self._ev(tool="Edit", inp="cart.py :: x = 1")
        ]}
        with mock.patch.object(claimcheck, "get_key", return_value="k"), \
                mock.patch.object(claimcheck.time, "sleep") as slept, \
                mock.patch.object(claimcheck.urllib.request, "urlopen",
                                  side_effect=[ConnectionError("reset"), Resp()]):
            res = claimcheck.check(session)
        self.assertEqual(res["claims"][0]["claim"], "a")
        slept.assert_called_once_with(1)

    def test_check_does_not_retry_http_error(self):
        err = claimcheck.urllib.error.HTTPError(
            "url", 500, "boom", {}, None)
        session = {"final": "report", "evidence": [self._ev(lines=[1])]}
        with mock.patch.object(claimcheck, "get_key", return_value="k"), \
                mock.patch.object(claimcheck.time, "sleep") as slept, \
                mock.patch.object(claimcheck.urllib.request, "urlopen",
                                  side_effect=err):
            with self.assertRaises(claimcheck.urllib.error.HTTPError):
                claimcheck.check(session)
        slept.assert_not_called()


if __name__ == "__main__":
    unittest.main()
