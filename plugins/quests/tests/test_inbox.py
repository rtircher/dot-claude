import unittest
from datetime import datetime, timedelta, timezone

from quests import asks, inbox
from quests.locate import QuestsRef
from quests.store import Goal, LogEntry, Owner, QuestLog, Ticket
from quests.views import SessionState

NOW = datetime(2026, 10, 18, 12, 0, 0, tzinfo=timezone.utc)
FRESH = NOW - timedelta(minutes=5)


def iso(hours_ago):
    return (NOW - timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


def tk(id, status="todo", log=(), owner=None, **over):
    base = {"id": id, "title": f"Title {id}", "status": status, "goal": "g1", "parent": None,
            "blocked_by": [], "owner": owner, "links": [], "created": iso(48), "updated": iso(48),
            "log": list(log)}
    return Ticket(**{**base, **over})


def ask(hours_ago, consent="yes", asker="coordinator", question="Ok?", prior="in_progress", supersedes=()):
    return LogEntry(iso(hours_ago), "s9", asks.format_ask(asker, prior, consent, question, supersedes))


def ask_id(hours_ago, question):
    return asks.ask_id(iso(hours_ago), "s9", question)


def qlog(*tickets):
    return QuestLog({"code_repo": "example/repo"}, {"g1": Goal("g1", "Example goal", 1, [])},
                    {t.id: t for t in tickets})


def ref(key):
    return QuestsRef(key, "same", f"https://example.invalid/{key}.git", "claude/quests")


def collect(*logs, sessions=None):
    return inbox.collect(list(logs), sessions or {}, NOW)


class InboxTest(unittest.TestCase):
    def test_order_consent_and_unknown_first_then_oldest(self):
        q = qlog(tk("t-aaaaa", "blocked", [ask(1, "no")]), tk("t-bbbbb", "blocked", [ask(2, "yes")]),
                 tk("t-ccccc", "blocked", [ask(5, "no")]), tk("t-ddddd", "blocked", [ask(3, "unknown")]))
        box = collect((ref("o/repo"), q, FRESH))
        self.assertEqual([a["id"] for a in box["asks"]],
                         ["t-ddddd", "t-bbbbb", "t-ccccc", "t-aaaaa"])

    def test_ask_hides_the_stale_claim(self):
        owner = Owner("gone", "main", "local", iso(30))
        q = qlog(tk("t-aaaaa", "blocked", [ask(1)], owner=owner),
                 tk("t-bbbbb", "in_progress", owner=owner),
                 tk("t-ccccc", "in_progress", [ask(1)], owner=owner))
        box = collect((ref("o/repo"), q, FRESH),
                      sessions={"gone": SessionState("gone", "main", "local", "ended", iso(29))})
        self.assertEqual(sorted(a["id"] for a in box["asks"]), ["t-aaaaa", "t-ccccc"])
        self.assertEqual([s["id"] for s in box["stale"]], ["t-bbbbb"])

    def test_blocked_without_ask_listed(self):
        q = qlog(tk("t-aaaaa", "blocked"), tk("t-bbbbb", "blocked", [ask(1)]))
        box = collect((ref("o/repo"), q, FRESH))
        self.assertEqual([b["id"] for b in box["blocked"]], ["t-aaaaa"])

    def test_blocked_quest_with_a_dead_owner_is_listed_once(self):
        owner = Owner("gone", "main", "local", iso(30))
        q = qlog(tk("t-aaaaa", "blocked", owner=owner))
        box = collect((ref("o/repo"), q, FRESH),
                      sessions={"gone": SessionState("gone", "main", "local", "ended", iso(29))})
        self.assertEqual(([b["id"] for b in box["blocked"]], box["stale"]), (["t-aaaaa"], []))

    def test_every_open_ask_is_listed_and_skipped_answers_are_listed_until_answered(self):
        first = ask(3, question="Theme?")
        skipped = LogEntry(iso(1), "s9", asks.format_answer(ask_id(9, "Gone?"), "coordinator", "blue", asks.SKIPPED_TAG))
        q = qlog(tk("t-aaaaa", "blocked", [first, ask(2, question="Force-push?"), skipped]),
                 tk("t-bbbbb", "todo", [skipped]))
        box = collect((ref("o/repo"), q, FRESH))
        self.assertEqual(sorted(a["question"] for a in box["asks"]), ["Force-push?", "Theme?"])
        self.assertEqual([(s["id"], s["answer"]) for s in box["skipped"]], [("t-aaaaa", "blue"), ("t-bbbbb", "blue")])
        self.assertIn("skipped repo t-aaaaa", inbox.render_text(box, NOW))

    def test_a_later_answer_clears_the_skipped_answer(self):
        skipped = LogEntry(iso(3), "s9", asks.format_answer(ask_id(9, "Gone?"), "coordinator", "blue", asks.SKIPPED_TAG))
        answer = LogEntry(iso(2), "s9", asks.format_answer(ask_id(4, "Theme?"), "coordinator", "red"))
        q = qlog(tk("t-aaaaa", "todo", [ask(4, question="Theme?"), skipped, answer]))
        self.assertEqual(collect((ref("o/repo"), q, FRESH))["skipped"], [])

    def test_done_quest_with_open_ask_not_listed(self):
        q = qlog(tk("t-aaaaa", "done", [ask(1)]), tk("t-bbbbb", "dropped", [ask(1)]))
        box = collect((ref("o/repo"), q, FRESH))
        self.assertEqual((box["asks"], box["blocked"], box["stale"]), ([], [], []))

    def test_stale_and_unreadable_logs_flagged_not_hidden(self):
        box = collect((ref("o/one"), qlog(), NOW - timedelta(hours=3)), (ref("o/two"), None, None),
                      (ref("o/three"), qlog(), FRESH))
        self.assertEqual([(x["alias"], x["stale"], x["readable"]) for x in box["logs"]],
                         [("one", True, True), ("two", True, False), ("three", False, True)])
        self.assertIsNone(box["logs"][1]["last_sync"])

    def test_render_text_matches_the_documented_lines(self):
        owner = Owner("gone", "main", "local", iso(30))
        dots = qlog(tk("t-ab12c", "blocked", [ask(5, "yes", "t-ab12c", "First?"),
                                     ask(2, "yes", "t-ab12c", "Push the branch?", supersedes=[ask_id(5, "First?")])],
                       title="Set up backups"),
                    tk("t-gh78i", "in_progress", owner=owner, title="Fix the timer"))
        repo = qlog(tk("t-cd34e", "blocked", [ask(1, "no", "coordinator", "Which region?")],
                       title="Rotate keys"),
                    tk("t-ef56g", "blocked", title="Tidy the docs"))
        box = collect((ref("o/dot-files"), dots, FRESH),
                      (ref("o/repo"), repo, NOW - timedelta(hours=3)),
                      sessions={"gone": SessionState("gone", "main", "local", "ended", iso(29))})
        consent_id, info_id = (a["ask_at"] for a in box["asks"])
        self.assertEqual(consent_id, ask_id(2, "Push the branch?"))
        self.assertEqual(inbox.render_text(box, NOW).split("\n"), [
            "Needs you: 2 asks, 0 to check, 1 blocked, 1 stale",
            "ask [consent] dot-files t-ab12c Set up backups: Push the branch? (from t-ab12c, 5h, at %s)" % consent_id,
            "ask [info] repo t-cd34e Rotate keys: Which region? (from coordinator, 1h, at %s)" % info_id,
            "blocked repo t-ef56g Tidy the docs",
            "stale dot-files t-gh78i Fix the timer (owner: main)",
            "log repo: last sync 3h ago"])

    def test_render_text_log_lines(self):
        newer = qlog(tk("t-aaaaa", "blocked"))
        newer.meta["format"] = 99
        broken = ref("o/broken")
        cases = [
            ("never synced", [(ref("o/repo"), qlog(), None)], frozenset(), "log repo: last sync never"),
            ("newer format", [(ref("o/repo"), newer, FRESH)], frozenset(), "log repo: needs a newer plugin"),
            ("broken", [(broken, None, None)], frozenset({broken.key}), "log broken: unreadable"),
            ("not fetched", [(ref("o/repo"), None, None)], frozenset(), "log repo: not fetched yet"),
        ]
        for name, logs, flagged, want in cases:
            with self.subTest(name):
                box = inbox.collect(logs, {}, NOW, flagged)
                self.assertEqual(inbox.render_text(box, NOW).split("\n")[-1], want)
        self.assertEqual(inbox.collect([(ref("o/repo"), newer, FRESH)], {}, NOW)["blocked"], [])

    def test_age_thresholds(self):
        for secs, want in ((59, "0m"), (60, "1m"), (3599, "59m"), (3600, "1h"), (86399, "23h"),
                           (86400, "1d"), (3 * 86400, "3d"), (-30, "0m")):
            ts = (NOW - timedelta(seconds=secs)).strftime("%Y-%m-%dT%H:%M:%SZ")
            self.assertEqual(inbox._age(ts, NOW), want, secs)

    def test_age_of_an_unparseable_timestamp_is_a_question_mark(self):
        self.assertEqual(inbox._age("yesterday", NOW), "?")
        self.assertEqual(inbox._age(None, NOW), "?")


if __name__ == "__main__":
    unittest.main()
