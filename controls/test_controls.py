"""Synthetic fixtures for the runner."""
import json
import os
import subprocess
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pulse
import quote_judge


class ControlsTest(unittest.TestCase):
    def test_quote_verification(self):
        limits = [{"id": "x", "text": "a lamp illuminates a table"}]
        fixture = {"pn": "fixture", "passages": [[{"loc": "example", "text": "A lamp illuminates a table."}]]}

        def model(_system, _prompt, label):
            quote = "lamp illuminates a table" if label == "valid" else "lamp illuminates the ceiling"
            return json.dumps({"limitations": [{"id": "x", "verdict": "disclosed", "quote": quote}]})

        self.assertEqual(quote_judge.judge(limits, fixture, model, ["valid", "valid"])["label"], "VERIFIED")
        self.assertEqual(quote_judge.judge(limits, fixture, model, ["valid", "invented"])["label"], "NEAR")

    def test_pulse_threshold_and_scope(self):
        since = datetime(2024, 1, 1, tzinfo=UTC)
        with tempfile.TemporaryDirectory() as tmp:
            def git(*args, env=None):
                subprocess.run(["git", "-C", tmp, *args], check=True, capture_output=True, env=env)

            git("init", "-q")
            git("config", "user.name", "Fixture")
            git("config", "user.email", "fixture@example.invalid")
            root = Path(tmp)
            (root / "BOARD.md").write_text(
                "| ACTIVE-DEMO | Demo | Tester | Active | — | Run fixture | — |\n"
                "| DONE-DEMO | Done | Tester | Done | — | Archive | — |\n"
            )
            (root / "LOG.md").write_text("- 2024-01-01 | ACTIVE-DEMO | Tester | Started | —\n")
            (root / "HANDOFF.md").write_text("1. ACTIVE-DEMO: fixture only.\n")
            git("add", ".")
            git("commit", "-qm", "fixtures", env={**os.environ, "GIT_AUTHOR_DATE": since.isoformat(),
                                                    "GIT_COMMITTER_DATE": since.isoformat()})
            previous = Path.cwd()
            try:
                os.chdir(tmp)
                self.assertNotIn("ACTIVE-DEMO", pulse.build(since + timedelta(hours=2)))
                late = pulse.build(since + timedelta(hours=2, seconds=1))
                self.assertIn("ACTIVE-DEMO", late)
                self.assertNotIn("DONE-DEMO", late)
            finally:
                os.chdir(previous)
