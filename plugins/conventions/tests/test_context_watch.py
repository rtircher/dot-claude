"""Tests for the context-watch hook, run as Claude Code runs it.

Run: python3 -m unittest discover -s plugins/conventions/tests
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "..", "scripts", "context-watch.py")
CONTEXT = 120_000


class ContextWatch(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        self.transcript = os.path.join(self.tmp, "t.jsonl")
        with open(self.transcript, "w") as f:
            f.write(json.dumps({"type": "assistant", "message": {
                "model": "claude-opus-5", "usage": {"input_tokens": CONTEXT}}}) + "\n")

    def advice_at(self, pct, **extra):
        """The text injected with the context at pct% of the budget, or None."""
        env = {k: v for k, v in os.environ.items() if not k.startswith("CONTEXT_WATCH")}
        env.update(TMPDIR=self.tmp, CONTEXT_WATCH_WINDOW=str(CONTEXT * 100 // pct))
        out = subprocess.run(
            [sys.executable, SCRIPT], text=True, capture_output=True, env=env, check=True,
            input=json.dumps({"transcript_path": self.transcript, "session_id": "s"} | extra),
        ).stdout
        return json.loads(out)["hookSpecificOutput"]["additionalContext"] if out else None

    def test_silent_below_the_band(self):
        self.assertIsNone(self.advice_at(50))

    def test_nudges_to_delegate_once(self):
        advice = self.advice_at(65).lower()
        self.assertIn("subagents", advice)
        for word in ("respawn", "handover", "hand over", "wrap up", "fresh session"):
            self.assertNotIn(word, advice)
        self.assertIsNone(self.advice_at(90))
        self.assertIsNone(self.advice_at(120))

    def test_nudges_again_after_a_compaction(self):
        self.assertIsNotNone(self.advice_at(65))
        self.assertIsNone(self.advice_at(30))
        self.assertIsNotNone(self.advice_at(65))

    def test_subagent_does_not_use_up_the_nudge(self):
        self.assertIsNone(self.advice_at(65, agent_id="a919ff86"))
        self.assertIsNotNone(self.advice_at(65))

    def test_api_error_entry_does_not_count_as_a_compaction(self):
        self.assertIsNotNone(self.advice_at(65))
        with open(self.transcript, "a") as f:
            f.write(json.dumps({"type": "assistant", "message": {
                "model": "<synthetic>", "usage": {"input_tokens": 0}}}) + "\n")
        self.assertIsNone(self.advice_at(65))
        self.assertIsNotNone(self.advice_at(65, session_id="other"))


if __name__ == "__main__":
    unittest.main()
