import contextlib
import io
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from quests import asks, checks, cli, inbox, locate, ops, store, sync, views
from quests.locate import QuestsRef
from quests.render_html import render_html
from quests.store import Goal, LogEntry, Owner, QuestLog, Ticket

from tests import gitfixture as gf

NOW = datetime(2026, 10, 18, 12, 0, 0, tzinfo=timezone.utc)
TS = "2026-10-18T09:00:00Z"
CONFIRM = "Open the page and see the total"


def at(minute):
    return f"2026-10-18T10:{minute:02d}:00Z"


def ticket(status="todo", id="t-ab12c", log=(), owner=None, **over):
    base = dict(id=id, title=f"Title {id}", status=status, goal="g1", parent=None, blocked_by=[],
                owner=owner, links=[], created=TS, updated=TS, log=list(log))
    base.update(over)
    return Ticket(**base)


def checked(id="t-ab12c", minute=0, confirm=CONFIRM, **over):
    return ticket("blocked", id, [LogEntry(at(minute), "s1", checks.format_check(confirm))], **over)


def op(name, minute, **fields):
    return {"op": name, "id": "t-ab12c", "at": at(minute), "session": "s1", **fields}


def check_op(minute, text=CONFIRM):
    return op("check", minute, text=text)


def status_op(minute, status, **fields):
    return op("set_status", minute, status=status, **fields)


def claim_op(minute):
    return op("claim", minute, owner={"session": "s1", "label": "alpha", "claimed_at": at(minute)})


def replay(t, *operations):
    """The quest after applying the ops to a log holding t, and the warnings."""
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        store.write_meta(root, {"code_repo": "example/repo"})
        store.write_ticket(root, t)
        warnings = []
        for o in operations:
            warnings += ops.apply_op(root, o)
        return store.load_quests(root).tickets[t.id], warnings, store.load_quests(root).meta


def qlog(*tickets):
    return QuestLog({"code_repo": "example/repo"}, {"g1": Goal("g1", "Example goal", 1, [])},
                    {t.id: t for t in tickets})


class CheckOpTest(unittest.TestCase):
    def test_check_blocks_with_a_note_and_clears_the_owner_without_raising_the_format(self):
        t, warnings, meta = replay(ticket("in_progress", owner=Owner("s1", "alpha", "local", TS)), check_op(1))
        self.assertEqual(warnings, [])
        self.assertEqual((t.status, t.owner), ("blocked", None))
        self.assertEqual(t.log[-1].text, f"[check] {CONFIRM}")
        self.assertEqual(checks.display_status(t), "to_check")
        self.assertEqual(checks.open_check(t).confirm, CONFIRM)
        self.assertNotIn("format", meta)

    def test_a_second_check_replaces_the_text(self):
        t, _, _ = replay(ticket(), check_op(1), check_op(2, "Try the refund"))
        self.assertEqual(checks.open_check(t).confirm, "Try the refund")

    def test_multiline_text_is_one_line_and_replays_as_the_same_entry(self):
        t, _, _ = replay(ticket(), check_op(1, "one\ntwo"), check_op(1, "one\ntwo"))
        self.assertEqual([e.text for e in t.log], ["[check] one / two"])

    def test_refused_while_an_ask_is_open_or_when_closed(self):
        ask = asks.format_ask("t-zz99z", "todo", "yes", "Ship it?")
        for before in (ticket("blocked", log=[LogEntry(TS, "s1", ask)]), ticket("done"), ticket("dropped")):
            t, warnings, _ = replay(before, check_op(1))
            self.assertEqual(t, before)
            self.assertEqual(len(warnings), 1)
            self.assertTrue(warnings[0].ask, "the refused op must not stay in the journal")

    def test_status_and_claim_close_the_check_and_a_later_blocked_does_not_revive_it(self):
        cases = [(status_op(2, "done"), "done", "confirmed"), (status_op(2, "todo"), "todo", "todo"),
                 (status_op(2, "blocked"), "blocked", "blocked"),
                 (claim_op(2), "in_progress", "in_progress")]
        for closing, status, word in cases:
            with self.subTest(word):
                t, _, _ = replay(ticket(), check_op(1), closing)
                self.assertEqual(t.status, status)
                self.assertEqual(t.log[-1].text, f"[check-closed] {word}")
                again, _, _ = replay(t, status_op(3, "blocked"))
                self.assertIsNone(checks.open_check(again))
                self.assertEqual(checks.display_status(again), "blocked")

    def test_replay_of_a_check_behind_a_close_does_not_reopen_it(self):
        t, warnings, _ = replay(ticket(), check_op(1), status_op(2, "done"), check_op(1))
        self.assertEqual((t.status, warnings), ("done", []))
        t, _, _ = replay(ticket(), check_op(1), status_op(2, "todo"), check_op(1))
        self.assertEqual(t.status, "todo")

    def test_an_op_made_before_the_check_leaves_it_to_check_and_says_so(self):
        cases = {"claim": claim_op(1), **{s: status_op(1, s) for s in ("todo", "in_progress", "blocked")}}
        for name, earlier in cases.items():
            with self.subTest(name):
                landed, _, _ = replay(ticket(), earlier, check_op(2))
                again, warnings, _ = replay(landed, earlier, check_op(2))
                self.assertEqual(again, landed)
                self.assertEqual(checks.display_status(again), "to_check")
                (warning,) = warnings
                self.assertIn(at(2), warning)
                self.assertFalse(warning.ask, "the op may stay in the journal: it can never apply")

    def test_a_replay_that_left_its_own_note_is_silent(self):
        for earlier in (claim_op(2), status_op(2, "todo")):
            with self.subTest(earlier["op"]):
                landed, _, _ = replay(checked(minute=1), earlier, check_op(3))
                self.assertEqual(replay(landed, earlier)[:2], (landed, []))

    def test_a_confirmation_applies_only_to_a_quest_still_to_check(self):
        confirm = status_op(3, "done", confirm=True)
        done, warnings, _ = replay(ticket(), check_op(1), confirm)
        self.assertEqual((done.status, warnings), ("done", []))
        self.assertEqual(replay(done, confirm)[:2], (done, []))
        taken, warnings, _ = replay(ticket(), check_op(1), claim_op(2), confirm)
        self.assertEqual((taken.status, taken.owner.session), ("in_progress", "s1"))
        self.assertTrue(warnings[0].ask, "the refused op must not stay in the journal")

    def test_a_done_or_drop_made_before_the_check_still_closes_it(self):
        for status in ("done", "dropped"):
            with self.subTest(status):
                t, _, _ = replay(checked(minute=2), status_op(1, status))
                self.assertEqual(t.status, status)
                self.assertIsNone(checks.pending(t))

    def test_an_ask_keeps_the_check_and_its_answer_brings_it_back(self):
        t, _, _ = replay(ticket(), check_op(1))
        asked, _, _ = replay(t, *asks.ask_ops(t, "coordinator", "yes", "Which total?", at(2), "s1"))
        self.assertEqual(checks.display_status(asked), "blocked")
        answered, _, _ = replay(asked, *asks.answer_ops(asked, asks.open_asks(asked)[0].id, "coordinator",
                                                       "The gross one", at(3), "s1"))
        self.assertEqual(checks.display_status(answered), "to_check")

    def test_free_notes_never_parse_as_check_notes(self):
        for text in ("[check] not one", "[check-closed] confirmed"):
            self.assertEqual(asks.plain_note(text), f"note: {text}")
        t, _, _ = replay(checked(), op("note", 2, text="[check-closed] confirmed"))
        self.assertEqual(checks.display_status(t), "to_check")


class ViewsTest(unittest.TestCase):
    def summ(self, *tickets):
        return views.summary(qlog(*tickets), {}, NOW, None, True)

    def test_summary_lists_to_check_oldest_first_and_leaves_other_counts_alone(self):
        s = self.summ(checked("t-new", 5), checked("t-old", 1), ticket("todo", "t-free"),
                      ticket("blocked", "t-stuck"))
        self.assertEqual(s["to_check"], [
            {"id": i, "title": f"Title {i}", "goal": "g1", "confirm": CONFIRM, "at": at(m)}
            for i, m in (("t-old", 1), ("t-new", 5))])
        self.assertEqual([n["id"] for n in s["next"]], ["t-free"])
        self.assertEqual(s["stale"], [])
        self.assertEqual((s["goals"][0]["done"], s["goals"][0]["total"]), (0, 4))

    def test_text_section_sits_after_in_progress(self):
        mine = ticket("in_progress", "t-mine", owner=Owner("s1", "alpha", "local", "2026-10-18T11:59:00Z"))
        lines = views.render_text(self.summ(mine, checked("t-old"), ticket("todo", "t-free"))).splitlines()
        heads = [x for x in lines if not x.startswith(" ")][1:]
        self.assertEqual(heads, ["Main quests", "In progress", "To check", "Next up"])
        self.assertIn(f"  t-old Title t-old: {CONFIRM}", lines)

    def test_text_stays_in_budget_with_every_section_full(self):
        goals = {f"g{i}": Goal(f"g{i}", f"Goal {i}", i, []) for i in range(20)}
        tickets = [checked(f"t-c{i}", i) for i in range(20)]
        tickets += [ticket("in_progress", f"t-p{i}", goal="g1",
                           owner=Owner(f"s{i}", f"l{i}", "local", "2026-10-18T11:59:00Z")) for i in range(20)]
        tickets += [ticket("in_progress", f"t-s{i}", owner=Owner(f"d{i}", "old", "local",
                    "2026-10-01T00:00:00Z")) for i in range(20)]
        tickets += [ticket("todo", f"t-n{i}") for i in range(20)]
        b = QuestLog({"code_repo": "example/repo"}, goals, {t.id: t for t in tickets})
        lines = views.render_text(views.summary(b, {}, NOW, None, True)).splitlines()
        self.assertLessEqual(len(lines), 25)
        start = lines.index("To check")
        self.assertTrue(lines[start + 1].startswith("  t-c0 "), lines)
        self.assertIn("more quests", "\n".join(lines[start:start + 5]))
        self.assertIn("Next up", lines)
        self.assertIn("Stale quests", lines)

    def test_inbox_lists_to_check_once_and_not_as_blocked(self):
        ref = QuestsRef("o/repo", "same", "https://example.invalid/r.git", "claude/quests")
        box = inbox.collect([(ref, qlog(checked("t-old", 1), ticket("blocked", "t-stuck")), NOW)], {}, NOW)
        self.assertEqual(box["check"], [{"repo": "o/repo", "alias": "repo", "id": "t-old",
                                         "title": "Title t-old", "confirm": CONFIRM, "at": at(1)}])
        self.assertEqual([x["id"] for x in box["blocked"]], ["t-stuck"])
        self.assertEqual(inbox.render_text(box, NOW).splitlines(), [
            "Needs you: 0 asks, 1 to check, 1 blocked, 0 stale",
            f"check repo t-old Title t-old: {CONFIRM} (1h)",
            "blocked repo t-stuck Title t-stuck"])

    def test_html_shows_the_badge_and_the_escaped_text(self):
        b = qlog(checked(confirm="See <b>"))
        page = render_html(b, views.summary(b, {}, NOW, None, True))
        self.assertIn('<span class="badge to_check">to check</span>', page)
        self.assertIn('<div class="confirm">Confirm: See &lt;b&gt;</div>', page)


class CliTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        ctx = gf.isolated(self.tmp)
        self.state = ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)
        for k in ("QUESTS_SESSION_ID", "CLAUDE_CODE_SESSION_ID", "QUESTS_SESSION_LABEL",
                  "QUESTS_WHERE", "CLAUDE_CODE_REMOTE"):
            os.environ.pop(k, None)
        self.repo = gf.make_code_repo(self.tmp, gf.make_remote(self.tmp, "origin.git", branch=None))
        self.assertEqual(self.run_cli("init", "--mode", "same")[0], 0)
        self.tid = self.run_cli("add", "Set up backups")[1].split()[0]

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(list(argv), cwd=self.repo)
        return code, out.getvalue(), err.getvalue()

    def show(self):
        return json.loads(self.run_cli("show", self.tid, "--json")[1])

    def journal(self):
        return "".join(p.read_text() for p in (self.state / "journal").glob("*.jsonl"))

    def test_check_shows_as_to_check_and_done_confirms_it(self):
        self.assertEqual(self.run_cli("take", self.tid, "--session", "s1")[0], 0)
        code, out, err = self.run_cli("check", self.tid, CONFIRM, "--session", "s1")
        self.assertEqual((code, out.strip(), err), (0, f"To check: {self.tid}", ""))
        q = self.show()
        self.assertEqual((q["status"], q["check"], q["owner"]), ("to_check", CONFIRM, None))
        text = self.run_cli("show", self.tid)[1]
        self.assertIn("status: to_check", text)
        self.assertIn(f"check: {CONFIRM}", text)
        self.assertEqual(self.run_cli("done", self.tid)[0], 0)
        q = self.show()
        self.assertEqual((q["status"], q["check"]), ("done", None))
        self.assertIn("[check-closed] confirmed", [e["text"] for e in q["log"]])

    def test_usage_and_unknown_or_closed_quest(self):
        self.assertEqual(self.run_cli("check", self.tid, " \n ")[0], 1)
        self.assertEqual(self.run_cli("check", "t-nope", CONFIRM)[0], 2)
        self.assertEqual(self.run_cli("done", self.tid)[0], 0)
        code, out, _ = self.run_cli("check", self.tid, CONFIRM)
        self.assertEqual(code, 2)
        self.assertIn("done", out)

    def test_refused_with_an_open_ask(self):
        self.assertEqual(self.run_cli("ask", self.tid, "Ship it?", "--consent")[0], 0)
        code, out, _ = self.run_cli("check", self.tid, CONFIRM)
        self.assertEqual(code, 3)
        self.assertIn("open ask", out)
        self.assertEqual(self.journal(), "")

    def test_an_ask_arriving_before_the_check_applies_refuses_it_and_drops_the_op(self):
        real = sync._append_journal
        ask = asks.format_ask("coordinator", "todo", "yes", "Ship it?")

        def racing(ref, items):
            other = {"op": "ask", "id": self.tid, "at": TS, "session": "s2", "text": ask}
            real(ref, [other, *items] if items[0]["op"] == "check" else items)

        with mock.patch.object(sync, "_append_journal", racing):
            code, out, err = self.run_cli("check", self.tid, CONFIRM)
        self.assertEqual(code, 3, out + err)
        self.assertIn("open ask", out)
        self.assertNotIn("warning:", err)
        self.assertEqual(self.journal(), "")
        notes = [e["text"] for e in self.show()["log"]]
        self.assertNotIn(f"[check] {CONFIRM}", notes)
        self.assertFalse([n for n in notes if "refused" in n], "the caller already heard about it")

    def test_take_and_status_report_a_newer_check(self):
        later = "2099-01-01T00:00:00Z"
        with mock.patch.object(store, "now_iso", return_value=later):
            self.assertEqual(self.run_cli("check", self.tid, CONFIRM)[0], 0)
        for command in (("take", self.tid, "--session", "s1"), ("status", self.tid, "todo")):
            with self.subTest(command[0]):
                code, out, err = self.run_cli(*command)
                self.assertEqual((code, err), (3, ""), out)
                self.assertIn(later, out)
                self.assertIn(CONFIRM, out)
        q = self.show()
        self.assertEqual((q["status"], q["owner"]), ("to_check", None))

    def test_done_confirm_changes_nothing_once_the_quest_is_no_longer_to_check(self):
        self.assertEqual(self.run_cli("check", self.tid, CONFIRM)[0], 0)
        self.assertEqual(self.run_cli("take", self.tid, "--session", "s2")[0], 0)
        before = self.show()
        code, out, _ = self.run_cli("done", self.tid, "--confirm")
        self.assertEqual(code, 3)
        self.assertIn("no longer to check", out)
        self.assertIn("in_progress", out)
        self.assertEqual(self.show(), before)
        # The same text within the same second would count as a replay of the first check.
        self.assertEqual(self.run_cli("check", self.tid, f"{CONFIRM} again")[0], 0)
        self.assertEqual(self.run_cli("done", self.tid, "--confirm")[0], 0)
        self.assertEqual(self.show()["status"], "done")


if __name__ == "__main__":
    unittest.main()
