import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from quests import encumbrance, locate, settings, views

from tests import gitfixture as gf

NOW = datetime(2026, 1, 10, 12, 0, 0, tzinfo=timezone.utc)  # noqa: UP017 matches the rest of the plugin


class EncumbranceTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        ctx = gf.isolated(self.tmp)
        self.state = ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)

    def write_settings(self, obj):
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / "settings.json").write_text(json.dumps(obj), encoding="utf-8")

    def beat(self, sid, last_seen=NOW, **fields):
        d = {"session": sid, "label": sid, "where": "local", "repo_key": None, "state": "active",
             "last_seen": views.format_ts(last_seen)}
        d.update(fields)
        (self.state / "sessions").mkdir(parents=True, exist_ok=True)
        (self.state / "sessions" / f"{sid}.json").write_text(json.dumps(d), encoding="utf-8")

    def transcript(self, name, age):
        p = self.tmp / name
        p.write_text("{}", encoding="utf-8")
        t = (NOW - age).timestamp()
        os.utime(p, (t, t))
        return str(p)

    def test_settings_default_off(self):
        self.assertEqual(encumbrance.load_settings(), encumbrance.Settings(False, 3, None))

    def test_settings_round_trip_keeps_other_keys(self):
        self.write_settings({"asks": {"stop_hook": True}})
        encumbrance.save_settings(encumbrance.Settings(True, 5, "example/repo"))
        self.assertEqual(settings.load()["asks"], {"stop_hook": True})
        self.assertEqual(encumbrance.load_settings(), encumbrance.Settings(True, 5, "example/repo"))

    def test_malformed_settings_are_off(self):
        for bad in ({"encumbrance": "on"}, {"encumbrance": {"enabled": "yes", "cap": "x"}},
                    {"encumbrance": {"enabled": True, "cap": 0}}, {"encumbrance": {"cap": True}}):
            self.write_settings(bad)
            self.assertEqual(encumbrance.load_settings(), encumbrance.Settings(), bad)

    def test_exempt_by_flag(self):
        self.assertTrue(encumbrance.is_exempt({"WIP_EXEMPT": "1"}))
        self.assertFalse(encumbrance.is_exempt({"WIP_EXEMPT": "0"}))
        self.assertFalse(encumbrance.is_exempt({}))

    def test_exempt_by_print_entrypoint(self):
        with mock.patch.object(encumbrance, "PRINT_ENTRYPOINTS", frozenset({"probe"})):
            self.assertTrue(encumbrance.is_exempt({"CLAUDE_CODE_ENTRYPOINT": "probe"}))
            self.assertFalse(encumbrance.is_exempt({"CLAUDE_CODE_ENTRYPOINT": "cli"}))

    def test_count_skips_ended_exempt_and_old_transcripts(self):
        fresh = timedelta(minutes=5)
        self.beat("active", transcript_path=self.transcript("a", fresh), exempt=False)
        self.beat("ended", state="ended", transcript_path=self.transcript("b", fresh), exempt=False)
        self.beat("exempt", transcript_path=self.transcript("c", fresh), exempt=True)
        self.beat("old", last_seen=NOW, transcript_path=self.transcript("d", timedelta(hours=13)), exempt=False)
        self.beat("legacy", last_seen=NOW - timedelta(hours=1))
        self.assertEqual(sorted(encumbrance.open_sessions(NOW)), ["active", "legacy"])

    def test_missing_transcript_falls_back_to_last_seen(self):
        gone = str(self.tmp / "gone")
        self.beat("recent", last_seen=NOW - timedelta(hours=1), transcript_path=gone)
        self.beat("stale", last_seen=NOW - timedelta(hours=13), transcript_path=gone)
        self.assertEqual(encumbrance.open_sessions(NOW), ["recent"])

    def test_touch_alive_sets_the_marker(self):
        encumbrance.touch_alive()
        self.assertTrue((locate.state_dir() / encumbrance.ALIVE_FILE).exists())


if __name__ == "__main__":
    unittest.main()
