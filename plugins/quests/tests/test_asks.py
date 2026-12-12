import tempfile
import unittest
from pathlib import Path

from quests import asks, ops, store
from quests.store import LogEntry, Owner, Ticket


def _ticket(status, *notes, owner=None):
    log = [LogEntry("2026-10-18T09:00:00Z", "s1", "created")]
    log += [LogEntry(f"2026-10-18T10:0{i}:00Z", "s1", n) for i, n in enumerate(notes)]
    return Ticket("t-ab12c", "Set up backups", status, "g-1", None, [], owner, [],
                  "2026-10-18T09:00:00Z", "2026-10-18T09:00:00Z", log)


def _ask(prior="in_progress", q="Push the branch?", supersedes=()):
    return asks.format_ask("t-zz99z", prior, "yes", q, supersedes)


def _id(t, n=-1):
    return asks.open_asks(t)[n].id


def _answer(ask_id, text="Yes, push"):
    return asks.format_answer(ask_id, "coordinator", text)


def _apply_with_warnings(t, *op_lists):
    """The quest after replaying the op lists, in order, onto a log whose tip holds t, and the warnings."""
    warnings = []
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        store.write_meta(root, {"code_repo": "example/repo"})
        store.write_ticket(root, t)
        for batch in op_lists:
            for op in batch:
                warnings += ops.apply_op(root, op)
        return store.load_quests(root).tickets[t.id], warnings


def _apply(t, *op_lists):
    return _apply_with_warnings(t, *op_lists)[0]


def _texts(t, tag):
    return [e.text for e in t.log if e.text.startswith(tag)]


class AsksTest(unittest.TestCase):
    def test_format_parse_round_trip(self):
        first = _ticket("blocked", _ask(q="First?"))
        a = asks.open_asks(_ticket("blocked", _ask(q="First?"), _ask("in_progress", "Push the branch?", [_id(first)])))[0]
        self.assertEqual((a.asker, a.prior, a.consent, a.question, a.supersedes),
                         ("t-zz99z", "in_progress", "yes", "Push the branch?", (_id(first),)))

    def test_multiline_question_is_one_line(self):
        self.assertTrue(asks.format_ask("t-ab12c", "todo", "no", "a\nb").endswith(":: a / b"))

    def test_open_asks_table(self):
        one = _ticket("blocked", _ask(q="First?"))
        first = _id(one)
        cases = [
            ("none", _ticket("todo"), []),
            ("one", one, ["First?"]),
            ("superseded", _ticket("blocked", _ask(q="First?"), _ask(q="Again?", supersedes=[first])), ["Again?"]),
            ("answered", _ticket("blocked", _ask(q="First?"), _answer(first)), []),
            ("an ask nobody saw stays open", _ticket("blocked", _ask(q="First?"), _ask(q="Other?"), _answer(first)),
             ["Other?"]),
            ("answer naming another ask", _ticket("blocked", _ask(q="First?"), _answer("2026-01-01T00:00:00Z#abcd")),
             ["First?"]),
            ("new cycle after an answer", _ticket("blocked", _ask(q="First?"), _answer(first), _ask(q="Next?")),
             ["Next?"]),
            ("supersedes an answered ask", _ticket("blocked", _ask(q="First?"), _answer(first),
                                                   _ask(q="Again?", supersedes=[first])), ["Again?"]),
            ("supersedes an id nobody filed", _ticket("blocked", _ask(q="Again?", supersedes=["2026-01-01T00:00:00Z#abcd"])),
             ["Again?"]),
            ("two asks, one answered", _ticket("blocked", _ask(q="First?"), _ask(q="Other?"), _answer(first)),
             ["Other?"]),
        ]
        for name, t, questions in cases:
            with self.subTest(name):
                self.assertEqual([a.question for a in asks.open_asks(t)], questions)

    def test_first_at_is_the_oldest_ask_replaced_while_it_was_open(self):
        one = _ticket("blocked", _ask(q="First?"))
        first = _id(one)
        two = _ticket("blocked", _ask(q="First?"), _ask(q="Again?", supersedes=[first]))
        second = _id(two)
        cases = [
            ("replaced once", two, "2026-10-18T10:01:00Z", "2026-10-18T10:00:00Z"),
            ("replaced twice", _ticket("blocked", _ask(q="First?"), _ask(q="Again?", supersedes=[first]),
                                       _ask(q="Third?", supersedes=[second])),
             "2026-10-18T10:02:00Z", "2026-10-18T10:00:00Z"),
            ("replaced behind an answer to the old ask",
             _ticket("blocked", _ask(q="First?"), _answer(first), _ask(q="Again?", supersedes=[first])),
             "2026-10-18T10:02:00Z", "2026-10-18T10:02:00Z"),
            ("replacing an id nobody filed", _ticket("blocked", _ask(q="Again?", supersedes=["2026-01-01T00:00:00Z#abcd"])),
             "2026-10-18T10:00:00Z", "2026-10-18T10:00:00Z"),
        ]
        for name, t, at, first_at in cases:
            with self.subTest(name):
                (a,) = asks.open_asks(t)
                self.assertEqual((a.at, a.first_at), (at, first_at))

    def test_lookalikes_do_not_open_or_close_anything(self):
        one = _ticket("blocked", _ask(q="First?"))
        first = _id(one)
        for text in ("[ask] maybe later", "[ask] from=a b prior=todo consent=yes :: q",
                     "[ask] from=t-1 prior=done consent=yes :: q", f"re: {_ask(q='Quoted?')}"):
            with self.subTest(text):
                self.assertEqual(asks.open_asks(_ticket("todo", text)), [])
        for text in ("[answer] ok", "[answer] by=me :: no ask named", f"[answer] ask={first} by=me no colons",
                     f"[answer] ask={first} by=a b :: x", f"re: [answer] ask={first} by=me :: x",
                     f"[answer-skipped] ask={first} by=me :: x", "[answer] ask=nope by=me :: x"):
            with self.subTest(text):
                t = _ticket("blocked", _ask(q="First?"), text)
                self.assertEqual([a.question for a in asks.open_asks(t)], ["First?"])
        for text in ("[answer-skipped] ask=nope by=me :: x", f"quoted [answer-skipped] ask={first} by=me :: x"):
            with self.subTest(text):
                self.assertEqual(asks.skipped_answers(_ticket("blocked", text)), [])

    def test_the_persisted_lines_are_exactly_these(self):
        a, b = "2026-10-18T10:00:00Z#abcd", "2026-10-18T10:01:00Z#ef01"
        self.assertEqual(asks.format_ask("t-zz99z", "todo", "no", "Which one?", [a, b]),
                         f"[ask] from=t-zz99z prior=todo consent=no supersedes={a},{b} :: Which one?")
        self.assertEqual(asks.format_ask("coordinator", "blocked", "unknown", "Push?"),
                         "[ask] from=coordinator prior=blocked consent=unknown :: Push?")
        self.assertEqual(asks.format_answer(a, "coordinator", "Yes"), f"[answer] ask={a} by=coordinator :: Yes")
        self.assertEqual(asks.format_answer(a, "coordinator", "Yes", asks.SKIPPED_TAG),
                         f"[answer-skipped] ask={a} by=coordinator :: Yes")

    def test_a_question_that_looks_like_the_grammar_round_trips(self):
        question = "a :: b, supersedes=2026-10-18T10:00:00Z#abcd by=y"
        (a,) = asks.open_asks(_ticket("blocked", _ask(q=question)))
        self.assertEqual((a.question, a.supersedes), (question, ()))
        t = _ticket("blocked", _ask(q=question))
        closed = _ticket("blocked", _ask(q=question), asks.format_answer(_id(t), "coordinator", "x :: y by=z"))
        self.assertEqual(asks.open_asks(closed), [])

    def test_the_same_question_in_the_same_second_from_two_sessions_is_two_asks(self):
        at, text = "2026-10-18T10:00:00Z", _ask(q="Push?")
        t = _ticket("blocked")
        t.log += [LogEntry(at, "s2", text), LogEntry(at, "s9", text)]
        first, second = asks.open_asks(t)
        self.assertNotEqual(first.id, second.id)
        t.log.append(LogEntry("2026-10-18T10:05:00Z", "s1", _answer(first.id)))
        self.assertEqual([a.id for a in asks.open_asks(t)], [second.id])

    def _status_op(self, t, status, **extra):
        return {"op": "set_status", "id": t.id, "at": "2026-10-18T12:05:00Z", "session": "s9", "status": status, **extra}

    def test_a_status_change_is_refused_while_an_ask_is_open_unless_forced(self):
        asked = self._asked()
        seen = [_id(asked)]
        for status in ("todo", "in_progress", "done", "dropped"):
            with self.subTest(status):
                op = self._status_op(asked, status, seen_asks=seen)
                got, warnings = _apply_with_warnings(asked, [op])
                self.assertEqual((got.status, len(asks.open_asks(got)), len(warnings)), ("blocked", 1, 1))
                self.assertIsInstance(warnings[0], ops.Rejected)
                forced, warnings = _apply_with_warnings(asked, [{**op, "force": True}])
                self.assertEqual((forced.status, asks.open_asks(forced), warnings), (status, [], []))
                self.assertEqual(len(_texts(forced, "[answer] ask=")), 1)
        self.assertEqual(_apply_with_warnings(asked, [self._status_op(asked, "blocked")])[1], [])

    def test_a_forced_status_change_closes_only_the_asks_it_saw(self):
        asked = self._asked()
        seen = [_id(asked)]
        unseen = {"op": "ask", "id": asked.id, "at": "2026-10-18T12:00:30Z", "session": "s9",
                  "text": _ask("in_progress", "May I force-push main?")}
        both = _apply(asked, [unseen])
        got, warnings = _apply_with_warnings(both, [self._status_op(both, "in_progress", force=True, seen_asks=seen)])
        self.assertEqual((got.status, len(asks.open_asks(got)), len(warnings)), ("blocked", 2, 1))
        self.assertIsInstance(warnings[0], ops.Rejected)
        self.assertEqual(_texts(got, "[answer]"), [])  # refused whole: nothing partly closed
        self.assertIn('"May I force-push main?"', warnings[0])
        self.assertIn(_id(both, 1), warnings[0])
        no_seen, warnings = _apply_with_warnings(asked, [self._status_op(asked, "todo", force=True)])
        self.assertEqual((no_seen.status, len(warnings)), ("blocked", 1))

    def test_a_note_that_looks_like_an_ask_or_answer_is_stored_with_a_prefix(self):
        asked = self._asked()
        lookalikes = [_ask(q="Phantom?"), _answer(_id(asked)),
                      asks.format_answer(_id(asked), "me", "x", asks.SKIPPED_TAG)]
        for text in lookalikes:
            with self.subTest(text):
                note = {"op": "note", "id": asked.id, "at": "2026-10-18T12:05:00Z", "session": "s9", "text": text}
                got = _apply(asked, [note, note])
                self.assertEqual(got.log[-1].text, f"note: {text}")
                self.assertEqual(sum(e.text == f"note: {text}" for e in got.log), 1)
                self.assertEqual(([a.question for a in asks.open_asks(got)], asks.skipped_answers(got), got.status),
                                 (["Push?"], [], "blocked"))

    def test_a_skip_in_the_same_second_as_the_last_update_is_written(self):
        t = _ticket("todo")
        (op,) = asks.answer_ops(t, "2026-10-18T08:00:00Z#abcd", "coordinator", "blue", t.updated, "s2")
        got, warnings = _apply_with_warnings(t, [op])
        self.assertEqual(len(warnings), 1)
        self.assertEqual(_texts(got, "[answer-skipped]"),
                         [asks.format_answer(op["ask"], "coordinator", "blue", asks.SKIPPED_TAG)])

    def test_format_rejects_bad_inputs(self):
        for args in (("a b", "todo", "yes", "q"), ("t-1", "done", "yes", "q"),
                     ("t-1", "todo", "maybe", "q"), ("t-1", "todo", "yes", "\n"),
                     ("t-1", "todo", "yes", "")):
            with self.subTest(args), self.assertRaises(ValueError):
                asks.format_ask(*args)
        for args in (("2026-10-18T10:00:00Z#abcd", "a b", "x"), ("2026-10-18T10:00:00Z#abcd", "me", "\n")):
            with self.subTest(args), self.assertRaises(ValueError):
                asks.format_answer(*args)

    def test_ask_ops_pick_the_prior_and_supersede_what_is_open(self):
        first = _ticket("blocked", _ask("todo", "First?"))
        two = _ticket("blocked", _ask("todo", "First?"), _ask("todo", "Other?"))
        cases = [
            ("fresh quest", _ticket("in_progress"), "in_progress", ()),
            ("blocked by hand, no ask", _ticket("blocked"), "blocked", ()),
            ("two asks open", two, "todo", tuple(a.id for a in asks.open_asks(two))),
            ("replacing while blocked", first, "todo", (_id(first),)),
            ("worker took it since the ask", _ticket("in_progress", _ask("todo", "First?")), "in_progress",
             (_id(first),)),
            ("after an answer", _ticket("in_progress", _ask("todo", "First?"), _answer(_id(first))), "in_progress", ()),
        ]
        for name, t, prior, sups in cases:
            with self.subTest(name):
                (op,) = asks.ask_ops(t, "t-zz99z", "yes", "Again?", "2026-10-18T12:00:00Z", "s2")
                self.assertEqual(op["op"], "ask")
                self.assertIn(f"prior={prior}", op["text"])
                self.assertEqual(("supersedes=" + ",".join(sups)) in op["text"], bool(sups))
                self.assertEqual("supersedes=" in op["text"], bool(sups))

    def test_ask_ops_refuse_bad_input_done_quests_and_a_repeat_in_the_same_second(self):
        with self.assertRaises(ValueError):
            asks.ask_ops(_ticket("todo"), "a b", "yes", "q", "T", "s2")
        for status in ("done", "dropped"):
            with self.assertRaisesRegex(asks.NotAskable, f"is {status}; nothing asked"):
                asks.ask_ops(_ticket(status), "t-zz99z", "yes", "q", "T", "s2")
        t = _ticket("todo")
        (op,) = asks.ask_ops(t, "t-zz99z", "yes", "q", "2026-10-18T12:00:00Z", "s2")
        asked = _apply(t, [op])
        with self.assertRaisesRegex(ValueError, "just asked"):
            asks.ask_ops(asked, "t-zz99z", "yes", "q", "2026-10-18T12:00:00Z", "s2")

    def test_ask_blocks_while_open_and_a_replay_behind_its_answer_blocks_nothing(self):
        t = _ticket("in_progress")
        batch = asks.ask_ops(t, "t-zz99z", "yes", "Push?", "2026-10-18T12:00:00Z", "s2")
        asked = _apply(t, batch)
        self.assertEqual((asked.status, len(asks.open_asks(asked))), ("blocked", 1))
        answered = _apply(asked, asks.answer_ops(asked, _id(asked), "coordinator", "ok", "2026-10-18T12:01:00Z", "s3"))
        self.assertEqual(_apply(answered, batch).status, "todo")  # ownerless: restored to todo, not blocked again

    def test_ask_on_a_quest_finished_elsewhere_keeps_the_note_and_the_status(self):
        batch = asks.ask_ops(_ticket("in_progress"), "t-zz99z", "yes", "Push?", "2026-10-18T12:00:00Z", "s2")
        got = _apply(_ticket("done"), batch)
        self.assertEqual((got.status, len(asks.open_asks(got))), ("done", 1))
        answered = _apply(got, asks.answer_ops(got, _id(got), "coordinator", "ok", "2026-10-18T12:01:00Z", "s3"))
        self.assertEqual((answered.status, asks.open_asks(answered)), ("done", []))

    def test_session_names_with_spaces_persist_as_the_id_they_hash(self):
        t = _ticket("todo")
        got = _apply(t, asks.ask_ops(t, "t-zz99z", "yes", "Push?", "2026-10-18T12:00:00Z", "worker 1)"))
        self.assertEqual((got.status, len(asks.open_asks(got))), ("blocked", 1))
        self.assertEqual(got.log[-1].session, "worker_1_")
        with self.assertRaisesRegex(ValueError, "just asked"):
            asks.ask_ops(got, "t-zz99z", "yes", "Push?", "2026-10-18T12:00:00Z", "worker 1)")
        mine = asks.answer_ops(got, _id(got), "coordinator", "ok", "2026-10-18T12:01:00Z", "s 3")
        twice = _apply(got, mine, mine)
        self.assertEqual((len(_texts(twice, "[answer]")), _texts(twice, "[answer-skipped]")), (1, []))

    def _asked(self, status="in_progress", owner=None):
        t = _ticket(status, owner=owner)
        t = _apply(t, asks.ask_ops(t, "t-zz99z", "yes", "Push?", "2026-10-18T12:00:00Z", "s2"))
        return t

    def test_answer_closes_its_ask_and_restores_the_status_when_it_was_the_last(self):
        held = Owner("s1", "alpha", "local", "2026-10-18T09:00:00Z")
        cases = [("held in progress", "in_progress", held, "in_progress"),
                 ("owner gone", "in_progress", None, "todo"),
                 ("taken since a todo ask", "todo", held, "in_progress"),
                 ("todo and unheld", "todo", None, "todo"),
                 ("blocked by hand, held", "blocked", held, "blocked"),
                 ("blocked by hand, unheld", "blocked", None, "blocked")]
        for name, status, owner, want in cases:
            with self.subTest(name):
                asked = self._asked(status, owner)
                got = _apply(asked, asks.answer_ops(asked, _id(asked), "coordinator", "ok", "2026-10-18T12:01:00Z", "s3"))
                self.assertEqual((got.status, asks.open_asks(got), got.updated), (want, [], "2026-10-18T12:01:00Z"))

    def test_an_unseen_concurrent_ask_stays_open_and_keeps_the_quest_blocked(self):
        mine = self._asked()
        both = _apply(mine, [{"op": "ask", "id": mine.id, "at": "2026-10-18T12:00:00Z", "session": "s9",
                              "text": _ask("in_progress", "May I force-push main?")}])
        self.assertEqual(len(asks.open_asks(both)), 2)
        got = _apply(both, asks.answer_ops(both, _id(both, 0), "coordinator", "ok", "2026-10-18T12:01:00Z", "s3"))
        self.assertEqual((got.status, [a.question for a in asks.open_asks(got)]),
                         ("blocked", ["May I force-push main?"]))

    def test_identical_answers_to_different_asks_in_one_second_both_land(self):
        t = self._asked()
        first = asks.answer_ops(t, _id(t), "coordinator", "Yes", "2026-10-18T12:05:00Z", "s3")
        t = _apply(t, first)
        t = _apply(t, asks.ask_ops(t, "t-zz99z", "yes", "Another?", "2026-10-18T12:05:01Z", "s2"))
        got = _apply(t, asks.answer_ops(t, _id(t), "coordinator", "Yes", "2026-10-18T12:05:00Z", "s3"))
        self.assertEqual((len(_texts(got, "[answer]")), asks.open_asks(got)), (2, []))

    def test_an_answer_to_a_closed_ask_lands_as_a_skipped_note(self):
        asked = self._asked()
        mine = asks.answer_ops(asked, _id(asked), "coordinator", "blue", "2026-10-18T12:01:00Z", "s2")
        elsewhere = _apply(asked, asks.ask_ops(asked, "t-zz99z", "yes", "Force-push?", "2026-10-18T12:00:30Z", "s9"))
        got = _apply(elsewhere, mine)
        self.assertEqual((_texts(got, "[answer]"), got.status, [a.question for a in asks.open_asks(got)]),
                         ([], "blocked", ["Force-push?"]))
        self.assertEqual([(s.answer, s.ask) for s in asks.skipped_answers(got)], [("blue", _id(asked))])
        answered = _apply(got, asks.answer_ops(got, _id(got), "coordinator", "ok", "2026-10-18T12:02:00Z", "s2"))
        self.assertEqual(asks.skipped_answers(answered), [])  # nothing open: nobody is waiting

    def test_a_skipped_answer_is_listed_until_a_later_answer_lands(self):
        asked = self._asked()
        winner = asks.answer_ops(asked, _id(asked), "coordinator", "yes", "2026-10-18T12:00:30Z", "s9")
        loser = asks.answer_ops(asked, _id(asked), "coordinator", "no", "2026-10-18T12:01:00Z", "s2")
        answered = _apply(asked, winner)
        got, warnings = _apply_with_warnings(answered, loser)
        self.assertEqual(len(warnings), 1)
        self.assertIn("kept as a skipped note", warnings[0])
        self.assertEqual(asks.open_asks(got), [])  # no ask is open, the lost answer is still listed
        self.assertEqual([(s.answer, s.ask) for s in asks.skipped_answers(got)], [("no", _id(asked))])
        again = _apply(got, asks.ask_ops(got, "t-zz99z", "yes", "Next?", "2026-10-18T12:02:00Z", "s2"))
        self.assertEqual(len(asks.skipped_answers(again)), 1)  # a new ask does not clear it
        final = _apply(again, asks.answer_ops(again, _id(again), "coordinator", "ok", "2026-10-18T12:03:00Z", "s3"))
        self.assertEqual(asks.skipped_answers(final), [])

    def test_replaying_an_answer_that_landed_changes_nothing(self):
        asked = self._asked()
        mine = asks.answer_ops(asked, _id(asked), "coordinator", "blue", "2026-10-18T12:01:00Z", "s2")
        once = _apply(asked, mine)
        twice = _apply(once, mine)
        self.assertEqual((_texts(twice, "[answer]"), _texts(twice, "[answer-skipped]")),
                         (_texts(once, "[answer]"), []))
        self.assertEqual(len(_texts(twice, "[answer]")), 1)


if __name__ == "__main__":
    unittest.main()
