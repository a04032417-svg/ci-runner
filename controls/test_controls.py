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
        fixture = {"pn": "fixture", "passages": [[
            {"loc": "example 1", "text": "A lamp illuminates a table."},
            {"loc": "example 2", "text": "A table stands next to a window."},
        ]]}

        def model(_system, _prompt, label):
            quote = "lamp illuminates the ceiling" if label == "invented" else "lamp illuminates a table"
            passage = {"wrong": "Px.2", "missing": None}.get(label, "Px.1")
            return json.dumps({"limitations": [{"id": "x", "verdict": "disclosed", "quote": quote, "passage": passage}]})

        self.assertEqual(quote_judge.judge(limits, fixture, model, ["valid", "valid"])["label"], "VERIFIED")
        for invalid in ("invented", "wrong", "missing"):
            with self.subTest(passage=invalid):
                verdict = quote_judge.judge(limits, fixture, model, ["valid", invalid])
                self.assertEqual(verdict["label"], "NEAR")
                self.assertFalse(verdict["judges"][1]["rows"][0]["quote_ok"])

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
                "| STAMPED-DEMO | Stamped | Tester | Active | — | Check timestamp | — |\n"
            )
            (root / "LOG.md").write_text(
                "- 2024-01-01 | ACTIVE-DEMO | Tester | Started | —\n"
                "- 2024-01-01T01:00:00Z | STAMPED-DEMO | Tester | Started | —\n"
            )
            (root / "HANDOFF.md").write_text("1. ACTIVE-DEMO: fixture only.\n")
            git("add", ".")
            git("commit", "-qm", "fixtures", env={**os.environ, "GIT_AUTHOR_DATE": since.isoformat(),
                                                    "GIT_COMMITTER_DATE": (since + timedelta(hours=4)).isoformat()})
            previous = Path.cwd()
            try:
                os.chdir(tmp)
                self.assertNotIn("ACTIVE-DEMO", pulse.build(since + timedelta(hours=2)))
                late = pulse.build(since + timedelta(hours=2, seconds=1))
                self.assertIn("ACTIVE-DEMO", late)
                self.assertNotIn("DONE-DEMO", late)
                self.assertNotIn("STAMPED-DEMO", late)
                self.assertIn("STAMPED-DEMO", pulse.build(since + timedelta(hours=3, seconds=1)))
            finally:
                os.chdir(previous)
