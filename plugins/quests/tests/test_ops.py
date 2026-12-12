import tempfile
import unittest
from pathlib import Path
from unittest import mock

from quests import asks, ops, store


def seed(root):
    store.write_meta(root, {"code_repo": "example/repo"})


def create_ops():
    return [
        {"op": "create_goal", "at": "2026-10-18T09:00:00Z", "session": "s1",
         "id": "g-1", "title": "Example goal", "order": 1, "links": []},
        {"op": "create_ticket", "at": "2026-10-18T09:01:00Z", "session": "s1",
         "id": "t-1", "title": "Set up backups", "goal": "g-1", "parent": None, "links": []},
    ]


def owner(session="s1", label="alice"):
    return {"session": session, "label": label, "where": "local",
            "claimed_at": "2026-10-18T10:00:00Z"}


class OpsTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        seed(self.root)

    def run_ops(self, items):
        warnings = []
        for o in items:
            warnings += ops.apply_op(self.root, o)
        return warnings

    def ticket(self, tid="t-1"):
        return store.load_quests(self.root).tickets[tid]

    def test_apply_create_and_note(self):
        self.run_ops(create_ops())
        self.run_ops([{"op": "note", "at": "2026-10-18T11:00:00Z", "session": "s2",
                       "id": "t-1", "text": "hello"}])
        b = store.load_quests(self.root)
        self.assertEqual(b.goals["g-1"].title, "Example goal")
        t = b.tickets["t-1"]
        self.assertEqual(t.status, "todo")
        self.assertEqual(t.goal, "g-1")
        self.assertEqual(t.updated, "2026-10-18T11:00:00Z")
        self.assertEqual((t.log[-1].session, t.log[-1].text), ("s2", "hello"))

    def test_the_first_ask_raises_the_log_format(self):
        self.run_ops(create_ops())
        self.assertLess(store.read_format(self.root), store.FORMAT)
        ask = {"op": "ask", "at": "2026-10-18T10:00:00Z", "session": "s9", "id": "t-1",
               "text": asks.format_ask("coordinator", "todo", "yes", "Push?")}
        self.run_ops([ask])
        self.assertEqual(store.read_format(self.root), ops.ASK_FORMAT)
        self.run_ops([ask])
        self.assertEqual(store.read_format(self.root), ops.ASK_FORMAT)

    def test_a_refusal_note_survives_an_op_missing_its_fields(self):
        note = ops.refusal_note(ops.Rejected("refused", {"op": "set_status"}, ask=True))
        self.assertEqual((note["op"], note["text"]), ("note", "refused"))
        self.assertTrue(all(note[k] for k in ("at", "session")))

    def test_an_answer_op_without_its_ask_or_answerer_is_refused(self):
        self.run_ops(create_ops())
        base = {"op": "answer", "at": "2026-10-18T11:00:00Z", "session": "s2", "id": "t-1",
                "ask": "2026-10-18T10:00:00Z#abcd", "by": "coordinator", "text": "ok"}
        for missing in ("ask", "by", "text"):
            with self.subTest(missing):
                warnings = self.run_ops([{k: v for k, v in base.items() if k != missing}])
                self.assertEqual(warnings, [f"answer: missing field(s) {missing}"])

    def test_claiming_a_quest_with_an_open_ask_records_the_owner_and_leaves_it_blocked(self):
        self.run_ops(create_ops())
        self.run_ops([{"op": "ask", "at": "2026-10-18T10:00:00Z", "session": "s9", "id": "t-1",
                       "text": asks.format_ask("coordinator", "todo", "yes", "Push?")},
                      {"op": "claim", "at": "2026-10-18T10:05:00Z", "session": "s1", "id": "t-1", "owner": owner()}])
        t = self.ticket()
        self.assertEqual((t.status, t.owner.session), ("blocked", "s1"))
        self.run_ops([{"op": "answer", "at": "2026-10-18T11:00:00Z", "session": "s2", "id": "t-1",
                       "ask": asks.open_asks(t)[0].id, "by": "coordinator", "text": "ok"}])
        self.assertEqual(self.ticket().status, "in_progress")

    def test_done_releases_owner(self):
        self.run_ops(create_ops())
        self.run_ops([
            {"op": "claim", "at": "2026-10-18T10:00:00Z", "session": "s1", "id": "t-1", "owner": owner()},
            {"op": "set_status", "at": "2026-10-18T12:00:00Z", "session": "s1", "id": "t-1", "status": "done"},
        ])
        t = self.ticket()
        self.assertEqual(t.status, "done")
        self.assertIsNone(t.owner)

    def test_take_sets_in_progress_and_release_restores_todo(self):
        self.run_ops(create_ops())
        self.run_ops([{"op": "claim", "at": "2026-10-18T10:00:00Z", "session": "s1",
                       "id": "t-1", "owner": owner()}])
        self.assertEqual(self.ticket().status, "in_progress")
        self.assertEqual(self.ticket().owner.label, "alice")
        self.run_ops([{"op": "release", "at": "2026-10-18T10:30:00Z", "session": "s1", "id": "t-1"}])
        self.assertEqual(self.ticket().status, "todo")
        self.assertIsNone(self.ticket().owner)

    def test_take_lost_race_logs_and_warns(self):
        self.run_ops(create_ops())
        self.run_ops([{"op": "claim", "at": "2026-10-18T10:00:00Z", "session": "s1",
                       "id": "t-1", "owner": owner()}])
        w = self.run_ops([{"op": "claim", "at": "2026-10-18T10:05:00Z", "session": "s2",
                           "id": "t-1", "owner": owner("s2", "bob")}])
        self.assertEqual(len(w), 1)
        t = self.ticket()
        self.assertEqual(t.owner.session, "s1")
        self.assertEqual(t.log[-1].text, "claim by s2 lost to alice")

    def test_claims_get_increasing_sequence_and_replay_keeps_it(self):
        self.run_ops(create_ops() + [{**create_ops()[1], "id": "t-2"}])
        c1 = {"op": "claim", "at": "2026-10-18T10:00:00Z", "session": "s1", "id": "t-1", "owner": owner()}
        c2 = {"op": "claim", "at": "2026-10-18T10:00:00Z", "session": "s1", "id": "t-2", "owner": owner()}
        self.run_ops([c1, c2])
        self.assertEqual((self.ticket("t-1").owner.seq, self.ticket("t-2").owner.seq), (1, 2))
        self.run_ops([c1])  # same op replayed: unchanged
        self.assertEqual(self.ticket("t-1").owner.seq, 1)
        later = {**c1, "at": "2026-10-18T10:05:00Z", "owner": {**owner(), "claimed_at": "2026-10-18T10:05:00Z"}}
        self.run_ops([later])  # a fresh take by the same session is newer than t-2's
        self.assertEqual(self.ticket("t-1").owner.seq, 3)

    def test_take_same_session_is_refresh(self):
        self.run_ops(create_ops())
        self.run_ops([{"op": "claim", "at": "2026-10-18T10:00:00Z", "session": "s1",
                       "id": "t-1", "owner": owner()}])
        w = self.run_ops([{"op": "claim", "at": "2026-10-18T10:05:00Z", "session": "s1",
                           "id": "t-1", "owner": owner()}])
        self.assertEqual(w, [])
        self.assertEqual(self.ticket().owner.session, "s1")

    def test_take_takeover_from_stale_owner(self):
        self.run_ops(create_ops())
        self.run_ops([{"op": "claim", "at": "2026-10-18T10:00:00Z", "session": "s1",
                       "id": "t-1", "owner": owner()}])
        w = self.run_ops([{"op": "claim", "at": "2026-10-18T15:00:00Z", "session": "s2",
                           "id": "t-1", "owner": owner("s2", "bob"), "takeover_from": "s1"}])
        self.assertEqual(w, [])
        t = self.ticket()
        self.assertEqual(t.owner.session, "s2")
        self.assertEqual(t.log[-1].text, "claim taken over from alice")

    def test_take_takeover_naming_wrong_session_loses(self):
        self.run_ops(create_ops())
        self.run_ops([{"op": "claim", "at": "2026-10-18T10:00:00Z", "session": "s1",
                       "id": "t-1", "owner": owner()}])
        w = self.run_ops([{"op": "claim", "at": "2026-10-18T15:00:00Z", "session": "s2",
                           "id": "t-1", "owner": owner("s2", "bob"), "takeover_from": "s9"}])
        self.assertEqual(len(w), 1)
        self.assertEqual(self.ticket().owner.session, "s1")

    def test_replay_is_idempotent(self):
        items = create_ops() + [
            {"op": "claim", "at": "2026-10-18T10:00:00Z", "session": "s1", "id": "t-1", "owner": owner()},
            {"op": "add_link", "at": "2026-10-18T10:01:00Z", "session": "s1", "id": "t-1", "link": "https://example.com/x"},
        ]
        self.run_ops(items)
        first = {p.name: p.read_text() for p in sorted(self.root.rglob("*.md"))}
        self.run_ops(items)
        second = {p.name: p.read_text() for p in sorted(self.root.rglob("*.md"))}
        self.assertEqual(first, second)

    def test_unknown_id_warns(self):
        w = self.run_ops([{"op": "note", "at": "2026-10-18T11:00:00Z", "session": "s1",
                           "id": "t-nope", "text": "x"}])
        self.assertEqual(len(w), 1)
        self.assertFalse((self.root / "tickets" / "t-nope.md").exists())

    def test_note_replay_appends_once(self):
        self.run_ops(create_ops())
        n = {"op": "note", "at": "2026-10-18T11:00:00Z", "session": "s2", "id": "t-1", "text": "hello"}
        self.run_ops([n, n])
        self.assertEqual([e.text for e in self.ticket().log].count("hello"), 1)

    def test_lost_claim_replay_logs_once(self):
        self.run_ops(create_ops())
        self.run_ops([{"op": "claim", "at": "2026-10-18T10:00:00Z", "session": "s1",
                       "id": "t-1", "owner": owner()}])
        c = {"op": "claim", "at": "2026-10-18T10:05:00Z", "session": "s2",
             "id": "t-1", "owner": owner("s2", "bob")}
        self.run_ops([c, c])
        texts = [e.text for e in self.ticket().log]
        self.assertEqual(texts.count("claim by s2 lost to alice"), 1)

    def test_missing_fields_warn_without_raising(self):
        self.run_ops(create_ops())
        for bad in (
            {"op": "note", "at": "2026-10-18T11:00:00Z", "session": "s1", "id": "t-1"},
            {"op": "claim", "at": "2026-10-18T11:00:00Z", "session": "s1", "id": "t-1", "owner": {"session": "s1"}},
            {"op": "create_ticket", "at": "2026-10-18T11:00:00Z", "session": "s1", "id": "t-9"},
            {"op": "set_status", "session": "s1", "id": "t-1", "status": "done"},
            {"op": "retitle_ticket", "at": "2026-10-18T11:00:00Z", "session": "s1", "id": "t-1"},
        ):
            self.assertEqual(len(self.run_ops([bad])), 1, bad)
        self.assertEqual(self.ticket().status, "todo")
        self.assertFalse((self.root / "tickets" / "t-9.md").exists())

    def test_invalid_status_warns_and_changes_nothing(self):
        self.run_ops(create_ops())
        w = self.run_ops([{"op": "set_status", "at": "2026-10-18T11:00:00Z", "session": "s1",
                           "id": "t-1", "status": "finished"}])
        self.assertEqual(len(w), 1)
        t = self.ticket()
        self.assertEqual((t.status, t.updated), ("todo", "2026-10-18T09:01:00Z"))

    def test_take_done_ticket_warns_and_changes_nothing(self):
        self.run_ops(create_ops())
        self.run_ops([{"op": "set_status", "at": "2026-10-18T10:00:00Z", "session": "s1",
                       "id": "t-1", "status": "done"}])
        w = self.run_ops([{"op": "claim", "at": "2026-10-18T11:00:00Z", "session": "s1",
                           "id": "t-1", "owner": owner()}])
        self.assertEqual(len(w), 1)
        t = self.ticket()
        self.assertEqual((t.status, t.owner, t.updated), ("done", None, "2026-10-18T10:00:00Z"))

    def test_unknown_op_warns(self):
        w = self.run_ops([{"op": "frobnicate", "at": "2026-10-18T11:00:00Z", "session": "s1"}])
        self.assertEqual(len(w), 1)

    def test_set_goal_and_add_link(self):
        self.run_ops(create_ops())
        self.run_ops([
            {"op": "create_goal", "at": "2026-10-18T09:02:00Z", "session": "s1",
             "id": "g-2", "title": "Second goal", "order": 2, "links": []},
            {"op": "set_goal", "at": "2026-10-18T09:03:00Z", "session": "s1", "id": "t-1", "goal": "g-2"},
            {"op": "add_link", "at": "2026-10-18T09:04:00Z", "session": "s1", "id": "t-1", "link": "https://example.com/y"},
        ])
        t = self.ticket()
        self.assertEqual(t.goal, "g-2")
        self.assertEqual(t.links, ["https://example.com/y"])

    def rt(self, name, tid, title, at="2026-10-18T12:00:00Z"):
        return {"op": name, "at": at, "session": "s2", "id": tid, "title": title}

    def test_retitle_ticket_logs_old_title_and_replays_once(self):
        self.run_ops(create_ops())
        op = self.rt("retitle_ticket", "t-1", "Back up the NAS")
        self.assertEqual(self.run_ops([op, op]), [])
        t = self.ticket()
        self.assertEqual((t.title, t.updated), ("Back up the NAS", "2026-10-18T12:00:00Z"))
        self.assertEqual([e.text for e in t.log], ["created", 'retitled from "Set up backups"'])

    def test_retitle_same_title_writes_nothing(self):
        self.run_ops(create_ops())
        before = self.ticket()
        with mock.patch.object(store, "write_goal") as write_goal:
            self.run_ops([self.rt("retitle_ticket", "t-1", "Set up backups"),
                          self.rt("retitle_goal", "g-1", "Example goal")])
        write_goal.assert_not_called()
        self.assertEqual(self.ticket(), before)

    def test_retitle_goal(self):
        self.run_ops(create_ops())
        self.assertEqual(self.run_ops([self.rt("retitle_goal", "g-1", "Renamed goal")]), [])
        g = store.load_quests(self.root).goals["g-1"]
        self.assertEqual((g.title, g.order), ("Renamed goal", 1))

    def test_retitle_unknown_ids_warn(self):
        self.assertEqual(self.run_ops([self.rt("retitle_ticket", "t-x", "A")]),
                         ["retitle_ticket: unknown ticket t-x"])
        self.assertEqual(self.run_ops([self.rt("retitle_goal", "g-x", "A")]),
                         ["retitle_goal: unknown main quest g-x"])


def mk(tid, minute, goal="g-1"):
    return {"op": "create_ticket", "at": f"2026-10-18T09:{minute:02d}:00Z", "session": "s1",
            "id": tid, "title": f"Task {tid}", "goal": goal, "parent": None, "links": []}


def mv(kind, tid, to):
    return {"op": kind, "at": "2026-10-18T12:00:00Z", "session": "s1", "id": tid, "to": to}


class MoveTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        seed(self.root)
        self.run_ops([create_ops()[0], mk("a", 1), mk("b", 2), mk("c", 3), mk("x", 4, goal=None)])

    def run_ops(self, items):
        warnings = []
        for o in items:
            warnings += ops.apply_op(self.root, o)
        return warnings

    def order(self, goal="g-1"):
        q = store.load_quests(self.root)
        return [t.id for t in sorted((t for t in q.tickets.values() if t.goal == goal),
                                     key=store.ticket_key)]

    def files(self):
        return {p.name: p.read_text() for p in sorted(self.root.rglob("*")) if p.is_file()}

    def test_unranked_tickets_keep_creation_order_and_no_rank_in_file(self):
        self.assertEqual(self.order(), ["a", "b", "c"])
        self.assertNotIn("rank", (self.root / "tickets" / "a.md").read_text())

    def test_top_bottom_up_down(self):
        self.assertEqual(self.run_ops([mv("move_ticket", "c", "top")]), [])
        self.assertEqual(self.order(), ["c", "a", "b"])
        self.run_ops([mv("move_ticket", "c", "bottom")])
        self.assertEqual(self.order(), ["a", "b", "c"])
        self.run_ops([mv("move_ticket", "c", "up")])
        self.assertEqual(self.order(), ["a", "c", "b"])
        self.run_ops([mv("move_ticket", "a", "down")])
        self.assertEqual(self.order(), ["c", "a", "b"])
        ranks = [store.load_quests(self.root).tickets[i].rank for i in "cab"]
        self.assertEqual(ranks, sorted(ranks))
        self.assertEqual(len(set(ranks)), 3)

    def test_before_and_after(self):
        self.run_ops([mv("move_ticket", "c", {"before": "a"})])
        self.assertEqual(self.order(), ["c", "a", "b"])
        self.run_ops([mv("move_ticket", "c", {"after": "a"})])
        self.assertEqual(self.order(), ["a", "c", "b"])

    def test_up_and_down_step_past_active_siblings_only(self):
        self.run_ops([{"op": "set_status", "at": "2026-10-18T10:00:00Z", "session": "s1",
                       "id": "b", "status": "done"}])
        self.run_ops([mv("move_ticket", "c", "up")])
        self.assertEqual(self.order(), ["c", "a", "b"])  # past a, not stopping at done b
        self.run_ops([mv("move_ticket", "c", "down")])
        self.assertEqual(self.order(), ["a", "c", "b"])

    def test_up_and_down_skip_siblings_that_are_not_ready(self):
        self.run_ops([{"op": "claim", "at": "2026-10-18T10:00:00Z", "session": "s1", "id": "b",
                       "owner": owner()}])
        self.run_ops([mv("move_ticket", "c", "up")])
        self.assertEqual(self.order(), ["c", "a", "b"])  # past a, not stopping at in-progress b

    def test_rejections_are_marked_with_their_op(self):
        op = mv("move_ticket", "zzz", "top")
        (w,) = ops.apply_op(self.root, op)
        self.assertIsInstance(w, ops.Rejected)
        self.assertEqual(w.op, op)

    def test_noop_moves_change_nothing(self):
        before = self.files()
        for to in ("top", "up", {"before": "a"}, {"after": "a"}):
            self.assertEqual(self.run_ops([mv("move_ticket", "a", to)]), [], to)
        self.assertEqual(self.run_ops([mv("move_ticket", "c", "bottom"), mv("move_ticket", "c", "down")]), [])
        self.assertEqual(self.files(), before)
        self.assertEqual(store.read_format(self.root), 1)

    def test_errors_change_nothing(self):
        before = self.files()
        for op in (mv("move_ticket", "zzz", "top"),
                   mv("move_ticket", "a", {"before": "zzz"}),
                   mv("move_ticket", "a", {"after": "x"}),  # x is in another group
                   mv("move_ticket", "a", "sideways"),
                   mv("move_ticket", "a", {"before": "b", "after": "c"}),
                   mv("move_goal", "g-nope", "top"),
                   mv("move_goal", "g-1", {"after": "g-nope"})):
            w = self.run_ops([op])
            self.assertEqual(len(w), 1, op)
            self.assertTrue(w[0].startswith(op["op"] + ":"), w)
        self.assertIn("different main quest", self.run_ops([mv("move_ticket", "a", {"after": "x"})])[0])
        self.assertEqual(self.files(), before)

    def test_group_none_is_its_own_group(self):
        self.run_ops([mk("y", 5, goal=None), mv("move_ticket", "y", "top")])
        self.assertEqual(self.order(None), ["y", "x"])
        self.assertEqual(self.order(), ["a", "b", "c"])

    def test_first_move_bumps_format_and_replay_is_stable(self):
        self.assertEqual(store.read_format(self.root), 1)
        self.run_ops([mv("move_ticket", "c", "top")])
        self.assertEqual(store.read_format(self.root), 2)
        self.assertEqual(store.load_quests(self.root).meta["code_repo"], "example/repo")
        first = self.files()
        self.run_ops([mv("move_ticket", "c", "top")])
        self.assertEqual(self.files(), first)

    def test_new_ticket_goes_to_bottom_of_ranked_group_only(self):
        self.run_ops([mk("d", 6)])
        self.assertIsNone(store.load_quests(self.root).tickets["d"].rank)
        self.run_ops([mv("move_ticket", "c", "top"), mk("e", 7), mk("f", 8, goal="g-other")])
        q = store.load_quests(self.root)
        self.assertEqual(q.tickets["e"].rank, max(q.tickets[i].rank for i in "abcd") + 1000)
        self.assertEqual(self.order()[-1], "e")
        self.assertIsNone(q.tickets["f"].rank)

    def test_set_goal_takes_bottom_of_ranked_group_else_drops_rank(self):
        self.run_ops([create_ops()[0] | {"id": "g-2", "order": 2}, mk("p", 9, goal="g-2")])
        self.run_ops([mv("move_ticket", "c", "top")])
        self.run_ops([{"op": "set_goal", "at": "2026-10-18T13:00:00Z", "session": "s1",
                       "id": "x", "goal": "g-1"}])
        self.assertEqual(self.order()[-1], "x")
        self.run_ops([{"op": "set_goal", "at": "2026-10-18T13:01:00Z", "session": "s1",
                       "id": "c", "goal": "g-2"}])
        self.assertIsNone(store.load_quests(self.root).tickets["c"].rank)
        self.assertEqual(self.order("g-2"), ["c", "p"])  # unranked: by creation

    def test_move_goal(self):
        g = create_ops()[0]
        self.run_ops([g | {"id": "g-2", "order": 2}, g | {"id": "g-3", "order": 3}])
        goals = lambda: [x.id for x in sorted(store.load_quests(self.root).goals.values(),
                                              key=lambda x: (x.order, x.id))]
        self.assertEqual(self.run_ops([mv("move_goal", "g-3", "top")]), [])
        self.assertEqual(goals(), ["g-3", "g-1", "g-2"])
        self.run_ops([mv("move_goal", "g-3", "down")])
        self.assertEqual(goals(), ["g-1", "g-3", "g-2"])
        self.run_ops([mv("move_goal", "g-1", {"after": "g-2"})])
        self.assertEqual(goals(), ["g-3", "g-2", "g-1"])
        self.run_ops([mv("move_goal", "g-3", "bottom"), mv("move_goal", "g-3", "up")])
        self.assertEqual(goals(), ["g-2", "g-3", "g-1"])
        self.assertEqual(sorted(x.order for x in store.load_quests(self.root).goals.values()), [1, 2, 3])
        self.assertEqual(store.read_format(self.root), 1)  # goals already had order



if __name__ == "__main__":
    unittest.main()
