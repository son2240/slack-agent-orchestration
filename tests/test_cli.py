"""The command line: one JSON line per command, and exit codes a caller can rely on."""
import contextlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agentorch import __main__ as cli
from agentorch import quiet

from fakes import HUMAN

CREATE = ["create", "--id", "t1", "--title", "x", "--objective", "x", "--acceptance", "x",
          "--file", "src", "--assigned", "claude", "--actor", "codex:lead"]


class Cli(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="agentorch-cli-"))
        self.cfg = self.tmp / "agentorch.json"
        agents = {"impl": {"display_name": "Impl", "channels": ["C1"], "session_id": "s-1"}}
        self.cfg.write_text(json.dumps({"humans": [HUMAN], "agents": agents}), encoding="utf-8")

    def run_cli(self, *argv, env=None):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch.dict(os.environ, env or {}):
            code = cli.main(["--config", str(self.cfg), *argv])
        lines = out.getvalue().splitlines()
        return code, (json.loads(lines[-1]) if lines else None)

    def test_dry_run_prints_the_payload_with_its_depth(self):
        code, out = self.run_cli("post", "--as", "impl", "--channel", "C1", "--text", "hi", "--dry-run",
                                 env={"AGENTORCH_SESSION_ID": "s-1"})
        self.assertEqual(code, 0)
        self.assertEqual(out["payload"]["metadata"]["event_payload"], {"depth": 0, "agent": "impl", "cause": "idle"})

    def test_identity_failure_exits_4(self):
        code, out = self.run_cli("post", "--as", "impl", "--channel", "C1", "--text", "hi", "--dry-run",
                                 env={"AGENTORCH_SESSION_ID": "someone-else"})
        self.assertEqual((code, out["error"]), (4, "identity"))

    def test_config_errors_exit_2(self):
        self.cfg.unlink()
        self.assertEqual(self.run_cli("health"), (2, {"ok": False, "error": "ConfigNotFound",
                                                      "detail": f"config not found: {self.cfg} (copy config.example.json)"}))
        self.cfg.write_text("{", encoding="utf-8")
        self.assertEqual(self.run_cli("health")[0], 2)

    def test_ledger_refusals_exit_1_and_io_errors_exit_2(self):
        db = ["ledger", "--db", str(self.tmp / "l.sqlite3")]
        self.assertEqual(self.run_cli(*db, *CREATE)[0], 0)
        code, out = self.run_cli(*db, "claim", "t1", "--actor", "codex:x", "--revision", "1")
        self.assertEqual((code, out["error"]), (1, "wrong_provider"))
        self.run_cli(*db, "claim", "t1", "--actor", "claude:impl", "--revision", "1")
        code, out = self.run_cli(*db, "submit", "t1", "--actor", "claude:impl", "--revision", "2",
                                 "--report", str(self.tmp / "missing.md"))
        self.assertEqual((code, out["error"]), (1, "report_unreadable"))  # was a traceback
        (self.tmp / "folder.sqlite3").mkdir()
        code, out = self.run_cli("ledger", "--db", str(self.tmp / "folder.sqlite3"), "status")
        self.assertEqual((code, out["ok"]), (2, False))  # SQLite cannot open it: an error line, not a traceback

    def test_ledger_file_follows_the_config_not_the_working_directory(self):
        elsewhere, cwd = Path(tempfile.mkdtemp(prefix="agentorch-cwd-")), os.getcwd()
        os.chdir(elsewhere)
        try:
            self.assertEqual(self.run_cli("ledger", *CREATE)[0], 0)
        finally:
            os.chdir(cwd)
        self.assertTrue((self.tmp / ".agentorch" / "ledger.sqlite3").exists())
        self.assertFalse((elsewhere / ".agentorch").exists())

    def test_quiet_returns_a_failing_watcher_as_an_error_with_exit_2(self):
        (self.tmp / ".agentorch").mkdir()
        (self.tmp / ".agentorch" / "state_impl.json").write_text("{broken", encoding="utf-8")
        code, out = self.run_cli("quiet", "--as", "impl", "--budget", "60", "--interval", "1",
                                 env={"SLACK_BOT_TOKEN": "xoxb-test-not-a-real-token"})
        self.assertEqual((code, out["type"], out["error"], out["exit_code"]), (2, "error", "Unreadable", 2))


class QuietRunner(unittest.TestCase):
    def test_hung_watcher_is_an_error_result_not_a_crash(self):
        with mock.patch("subprocess.run", side_effect=subprocess.TimeoutExpired("watch", 1)):
            out = quiet.subprocess_runner("impl", 20)(10)
        self.assertEqual(out, {"type": "error", "agent": "impl", "error": "TimeoutExpired"})

    def test_watcher_keeps_the_callers_pythonpath(self):
        seen = {}

        def fake_run(cmd, **kw):
            seen.update(kw["env"])
            return subprocess.CompletedProcess(cmd, 0, stdout='{"type": "timeout"}\n', stderr="")

        with mock.patch("subprocess.run", fake_run), mock.patch.dict(os.environ, {"PYTHONPATH": "extra"}):
            self.assertEqual(quiet.subprocess_runner("impl", 20)(10), {"type": "timeout"})
        self.assertEqual(seen["PYTHONPATH"].split(os.pathsep)[1:], ["extra"])


if __name__ == "__main__":
    unittest.main()
