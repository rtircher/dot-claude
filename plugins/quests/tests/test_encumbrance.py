import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from quests import encumbrance, locate, settings, views
from quests.store import Owner, QuestLog, Ticket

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
        (self.state / "sessions" / "truncated.json").write_text('{"session": "trunc', encoding="utf-8")
        (self.state / "sessions" / "list.json").write_text("[]", encoding="utf-8")
        self.assertEqual(sorted(encumbrance.open_sessions(NOW)), ["active", "legacy"])

    def test_missing_transcript_falls_back_to_last_seen(self):
        gone = str(self.tmp / "gone")
        self.beat("recent", last_seen=NOW - timedelta(hours=1), transcript_path=gone)
        self.beat("stale", last_seen=NOW - timedelta(hours=13), transcript_path=gone)
        self.assertEqual(encumbrance.open_sessions(NOW), ["recent"])

    def test_title_skips_slash_command_line(self):
        self.assertEqual(encumbrance.title_from("/clear\n\n  Set   up\tbackups  \nmore", "x"), "Set up backups")

    def test_title_redacts_token_like_runs(self):
        for secret in ("xoxb-123-abc", "ghp_abcdef123456", "sk-abc123", "AKIAABCDEFGHIJKLMNOP", "a" * 32):
            title = encumbrance.title_from(f"use {secret} for backups", "x")
            self.assertEqual(title, "use [redacted] for backups", secret)

    def test_title_redacts_credentials_in_urls_and_assignments(self):
        for secret in ("https://user:hunter2pass@example.com/x", "password=Sup3rS3cret!", "API_KEY=abc", "Token=abc"):
            title = encumbrance.title_from(f"use {secret} now", "x")
            self.assertNotIn("hunter2pass", title)
            self.assertNotIn("Sup3rS3cret", title)
            self.assertNotIn("abc", title)
            self.assertIn("[redacted]", title)
        self.assertEqual(encumbrance.title_from("see https://example.com/a?b=1", "x"), "see https://example.com/a?b=1")

    def test_title_keeps_words_that_end_like_a_token_prefix(self):
        text = "fix the task-runner and disk-usage ask-inbox, flask-login, monkey=1"
        self.assertEqual(encumbrance.title_from(text, "x"), text)

    def test_title_fallback_when_only_a_slash_command(self):
        self.assertEqual(encumbrance.title_from("/clear\n/compact", "lab"), "Queued request from session lab")
        self.assertEqual(encumbrance.title_from("  \n", "lab"), "Queued request from session lab")

    def test_title_cut_to_80(self):
        self.assertEqual(len(encumbrance.title_from("word " * 40, "x")), 80)

    def log(self, status="todo", owner=None, tid="t-ab12c"):
        t = Ticket(tid, "Set up backups", status, None, None, [], owner, [], "2026-01-10T00:00:00Z",
                   "2026-01-10T00:00:00Z")
        return QuestLog({}, {}, {tid: t})

    def test_quest_passes_unclaimed(self):
        self.assertTrue(encumbrance.quest_passes("work on t-ab12c please", "s1", [self.log()]))

    def test_quest_passes_claimed_by_this_session(self):
        owner = Owner("s1", "lab", "local", "2026-01-10T00:00:00Z")
        self.assertTrue(encumbrance.quest_passes("t-ab12c", "s1", [self.log("in_progress", owner)]))

    def test_quest_claimed_by_another_session_does_not_pass(self):
        owner = Owner("s2", "lab", "local", "2026-01-10T00:00:00Z")
        self.assertFalse(encumbrance.quest_passes("t-ab12c", "s1", [self.log("in_progress", owner)]))

    def test_done_quest_does_not_pass(self):
        for status in ("done", "dropped"):
            self.assertFalse(encumbrance.quest_passes("t-ab12c", "s1", [self.log(status)]))

    def test_id_on_second_line_does_not_pass(self):
        self.assertFalse(encumbrance.quest_passes("hello\nt-ab12c", "s1", [self.log()]))

    def test_first_usable_line_decides_like_the_title(self):
        log = [self.log()]
        self.assertTrue(encumbrance.quest_passes("/clear\n\n  t-ab12c go", "s1", log))
        self.assertFalse(encumbrance.quest_passes("/clear\nhello\nt-ab12c", "s1", log))

    def test_any_id_shaped_token_on_the_line_can_pass(self):
        self.assertTrue(encumbrance.quest_passes("t-shirt sizes for t-ab12c", "s1", [self.log()]))

    def test_unknown_id_does_not_pass(self):
        self.assertFalse(encumbrance.quest_passes("t-zzzzz", "s1", [self.log()]))
        self.assertFalse(encumbrance.quest_passes("no id here", "s1", [self.log()]))

    def test_file_quest_spools_create_and_note(self):
        ref = locate.QuestsRef("example/repo", "same", str(self.tmp / "origin.git"), gf.BRANCH)
        self.assertEqual(encumbrance.file_quest(ref, None, "Set up backups", "s1")[:2], "t-")
        spooled = [json.loads(line) for line in (self.state / "journal" / f"{locate.slug(ref.key)}.hooks.jsonl")
                   .read_text().splitlines()]
        self.assertEqual([o["op"] for o in spooled], ["create_ticket", "note"])
        self.assertEqual(spooled[1]["text"], "filed by Encumbrance from session s1")
        self.assertEqual(spooled[1]["id"], spooled[0]["id"])

    def test_touch_alive_sets_the_marker(self):
        encumbrance.touch_alive()
        self.assertTrue((locate.state_dir() / encumbrance.ALIVE_FILE).exists())


if __name__ == "__main__":
    unittest.main()
