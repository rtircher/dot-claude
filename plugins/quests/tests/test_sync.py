import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from quests import asks, ops, store, sync
from quests.locate import QuestsRef

from tests import gitfixture as gf

T = "2026-10-18T09:00:00Z"


def ticket_op(tid, session="s1"):
    return {"op": "create_ticket", "at": T, "session": session, "id": tid,
            "title": "Set up backups", "goal": None, "parent": None, "links": []}


def note_op(tid, text, session="s1", at=T):
    return {"op": "note", "at": at, "session": session, "id": tid, "text": text}


def hook_op(tid, question, session="s1", at=T):
    """What a hook spools: an ask."""
    return {"op": "ask", "at": at, "session": session, "id": tid,
            "text": asks.format_ask("coordinator", "todo", "unknown", question)}


def hook_note(question):
    return asks.format_ask("coordinator", "todo", "unknown", question)


class SyncTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        ctx = gf.isolated(self.tmp)
        self.state = ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)
        self.remote = gf.make_remote(self.tmp)
        self.ref = QuestsRef("example.com/acme/widgets", "same", str(self.remote), "claude/quests")

    def remote_tickets(self):
        view = self.tmp / "view"
        shutil.rmtree(view, ignore_errors=True)
        gf.git(self.tmp, "clone", "-q", "--branch", "claude/quests", str(self.remote), str(view))
        return store.load_quests(view).tickets, view

    def machine(self, name):
        """Context manager switching QUESTS_STATE_DIR to another simulated machine."""
        import contextlib

        @contextlib.contextmanager
        def cm():
            old = os.environ["QUESTS_STATE_DIR"]
            os.environ["QUESTS_STATE_DIR"] = str(self.tmp / name)
            try:
                yield
            finally:
                os.environ["QUESTS_STATE_DIR"] = old

        return cm()

    def test_submit_pushes_and_clears_journal(self):
        res = sync.submit(self.ref, ticket_op("t-1"))
        self.assertTrue(res.synced)
        self.assertEqual(res.warnings, [])
        tickets, view = self.remote_tickets()
        self.assertIn("t-1", tickets)
        journal = self.state / "journal" / "example-com-acme-widgets.jsonl"
        self.assertEqual(journal.read_text(), "")
        log = gf.git(view, "log", "--format=%s").stdout.splitlines()
        self.assertEqual(log[0], "quests: create_ticket t-1")

    def test_stale_index_lock_is_removed_and_fresh_one_kept(self):
        sync.submit(self.ref, ticket_op("t-1"))
        lock = sync.checkout_dir(self.ref) / ".git" / "index.lock"
        lock.write_text("")
        self.assertRaisesRegex(RuntimeError, "index.lock", sync.submit, self.ref, ticket_op("t-2"))
        self.assertTrue(lock.exists())
        old = time.time() - sync.STALE_INDEX_LOCK - 5
        os.utime(lock, (old, old))
        res = sync.submit(self.ref, ticket_op("t-3"))
        self.assertTrue(res.synced)
        self.assertFalse(lock.exists())
        self.assertTrue({"t-1", "t-2", "t-3"} <= set(self.remote_tickets()[0]))

    def test_noop_op_makes_no_commit(self):
        sync.submit(self.ref, ticket_op("t-1"))
        sync.submit(self.ref, ticket_op("t-1"))  # already exists: no file change
        _, view = self.remote_tickets()
        subjects = gf.git(view, "log", "--format=%s").stdout.splitlines()
        self.assertEqual(subjects.count("quests: create_ticket t-1"), 1)

    def test_warnings_are_returned(self):
        res = sync.submit(self.ref, {"op": "bogus", "at": T, "session": "s1"})
        self.assertTrue(res.synced)
        self.assertTrue(any("unknown op" in w for w in res.warnings))

    def test_an_op_from_a_newer_version_waits_until_it_is_understood(self):
        sync.submit(self.ref, ticket_op("t-1"))
        known = dict(ops._HANDLERS)
        check = {"op": "check", "at": T, "session": "s1", "id": "t-1", "text": "Pull the plug"}
        sync._append_journal(self.ref, [check])
        with mock.patch.dict(ops._HANDLERS):
            del ops._HANDLERS["check"]
            for _ in range(2):
                res = sync.sync(self.ref)
                self.assertTrue(res.synced)
                self.assertTrue(any("unknown op: check" in w for w in res.warnings))
            self.assertTrue(sync.sync(self.ref, push=False).synced)
            sync.spool_append(self.ref, [note_op("t-1", "spooled")])
            shown = sync.sync(self.ref, push=False)
            self.assertFalse(shown.synced)
            self.assertEqual(len(shown.warnings), 1)
            self.assertTrue(sync.submit(self.ref, note_op("t-1", "from the older version")).synced)
            self.assertEqual([e.text for e in self.remote_tickets()[0]["t-1"].log],
                             ["created", "spooled", "from the older version"])
            self.assertEqual(sync._read_journal(self.ref)[0], [check])
        self.assertEqual(ops._HANDLERS, known)
        self.assertTrue(sync.sync(self.ref).synced)
        self.assertEqual(self.remote_tickets()[0]["t-1"].status, "blocked")
        self.assertEqual(sync._read_journal(self.ref)[0], [])

    def test_a_journal_entry_that_names_no_op_is_dropped(self):
        sync.submit(self.ref, ticket_op("t-1"))
        sync._append_journal(self.ref, [{"at": T, "session": "s1"}])
        self.assertTrue(sync.sync(self.ref).synced)
        self.assertEqual(sync._read_journal(self.ref)[0], [])

    def test_submit_built_pushes_when_one_fetch_uses_up_the_time_limit(self):
        sync.submit(self.ref, ticket_op("t-1"))
        real = sync.run_git
        fetches = []

        def slow_fetch(args, cwd, timeout=None):
            p = real(args, cwd, timeout)
            if args[0] == "fetch":
                fetches.append(1)
                time.sleep(1.1)
            return p

        with mock.patch.object(sync, "run_git", slow_fetch):
            res, _, fetched, sent = sync.submit_built(
                self.ref, lambda qlog, _: ([note_op("t-1", "slow line")], None), timeout=1)
        self.assertTrue(res.synced and res.fetched and fetched and sent)
        self.assertEqual(len(fetches), 1)
        self.assertIn("slow line", [e.text for e in self.remote_tickets()[0]["t-1"].log])

    def test_a_first_submit_pushes_from_its_clone_without_another_fetch(self):
        real = sync.run_git
        network = []

        def spy(args, cwd, timeout=None):
            network.extend(a for a in args if a in ("clone", "fetch", "push"))
            return real(args, cwd, timeout)

        with mock.patch.object(sync, "run_git", spy):
            self.assertTrue(sync.submit(self.ref, ticket_op("t-1")).synced)
        self.assertEqual(network, ["clone", "push"])
        self.assertIsNotNone(sync.last_sync(self.ref))

    def test_submit_built_fetches_again_when_another_push_wins(self):
        sync.submit(self.ref, ticket_op("t-1"))

        def build(qlog, _):
            with self.machine("m2"):
                sync.submit(self.ref, note_op("t-1", "other machine", "s2"))
            return [note_op("t-1", "this machine")], None

        self.assertTrue(sync.submit_built(self.ref, build)[0].synced)
        texts = [e.text for e in self.remote_tickets()[0]["t-1"].log]
        self.assertEqual(texts, ["created", "other machine", "this machine"])

    def test_two_clones_concurrent_notes_both_survive(self):
        sync.submit(self.ref, ticket_op("t-1"))
        with self.machine("m1"):
            sync.sync(self.ref)
            offline = self.remote.rename(self.tmp / "away.git")
            r1 = sync.submit(self.ref, note_op("t-1", "first machine note", "s1"))
            self.assertFalse(r1.synced)
            offline.rename(self.remote)
        with self.machine("m2"):
            r2 = sync.submit(self.ref, note_op("t-1", "second machine note", "s2"))
            self.assertTrue(r2.synced)
        with self.machine("m1"):
            self.assertTrue(sync.sync(self.ref).synced)
        tickets, _ = self.remote_tickets()
        texts = [e.text for e in tickets["t-1"].log]
        self.assertIn("first machine note", texts)
        self.assertIn("second machine note", texts)

    def test_two_clones_moves_on_one_group_both_apply_in_sync_order(self):
        for tid, minute in (("t-a", 1), ("t-b", 2), ("t-c", 3)):
            op = ticket_op(tid)
            op["at"] = f"2026-10-18T09:0{minute}:00Z"
            sync.submit(self.ref, op)

        def move(tid, to, session):
            return {"op": "move_ticket", "at": T, "session": session, "id": tid, "to": to}

        with self.machine("m1"):
            sync.sync(self.ref)
        with self.machine("m2"):
            sync.sync(self.ref)
        with self.machine("m1"):
            offline = self.remote.rename(self.tmp / "away.git")
            self.assertFalse(sync.submit(self.ref, move("t-c", "top", "s1")).synced)
            offline.rename(self.remote)
        with self.machine("m2"):
            self.assertTrue(sync.submit(self.ref, move("t-b", "top", "s2")).synced)
        with self.machine("m1"):
            self.assertTrue(sync.sync(self.ref).synced)  # replays t-c top onto the tip with t-b first
        tickets, view = self.remote_tickets()
        order = sorted(tickets.values(), key=store.ticket_key)
        self.assertEqual([t.id for t in order], ["t-c", "t-b", "t-a"])
        ranks = [t.rank for t in order]
        self.assertEqual(len(set(ranks)), 3)
        self.assertEqual(store.read_format(view), 2)
        subjects = gf.git(view, "log", "--format=%s").stdout.splitlines()
        self.assertIn("quests: move_ticket t-b", subjects)
        self.assertIn("quests: move_ticket t-c", subjects)
        with self.machine("m2"):
            self.assertTrue(sync.sync(self.ref).synced)
            local = store.load_quests(sync.checkout_dir(self.ref))
            self.assertEqual([t.id for t in sorted(local.tickets.values(), key=store.ticket_key)],
                             ["t-c", "t-b", "t-a"])

    def test_two_local_sessions_share_lock(self):
        sync.submit(self.ref, ticket_op("t-0"))
        errors = []

        def worker(n):
            try:
                for i in range(20):
                    r = sync.submit(self.ref, ticket_op(f"t-{n}-{i}", f"s{n}"), timeout=30)
                    if not r.synced:
                        errors.append(r)
            except Exception as e:  # noqa: BLE001
                errors.append(e)

        threads = [threading.Thread(target=worker, args=(n,)) for n in (1, 2)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(errors, [])
        tickets, _ = self.remote_tickets()
        self.assertEqual(len(tickets), 41)

    def test_offline_keeps_journal_and_shows_pending(self):
        sync.submit(self.ref, ticket_op("t-1"))
        away = self.remote.rename(self.tmp / "away.git")
        res = sync.submit(self.ref, ticket_op("t-2"))
        self.assertFalse(res.synced)
        qlog = store.load_quests(sync.checkout_dir(self.ref))
        self.assertIn("t-2", qlog.tickets)
        journal = self.state / "journal" / "example-com-acme-widgets.jsonl"
        self.assertNotEqual(journal.read_text().strip(), "")
        # a second offline sync does not duplicate or lose anything
        self.assertFalse(sync.sync(self.ref).synced)
        self.assertIn("t-2", store.load_quests(sync.checkout_dir(self.ref)).tickets)
        away.rename(self.remote)
        self.assertTrue(sync.sync(self.ref).synced)
        self.assertEqual(journal.read_text(), "")
        tickets, _ = self.remote_tickets()
        self.assertEqual(set(tickets), {"t-1", "t-2"})

    def push_format(self, n):
        other = self.tmp / "fmt"
        gf.git(self.tmp, "clone", "-q", "--branch", "claude/quests", str(self.remote), str(other))
        store.write_meta(other, {"code_repo": "example/repo", "format": n})
        gf.git(other, "add", "-A")
        gf.git(other, "commit", "-q", "-m", "bump format")
        gf.git(other, "push", "-q", "origin", "HEAD:claude/quests")

    def test_too_new_remote_keeps_pending_op_unapplied(self):
        sync.submit(self.ref, ticket_op("t-1"))
        away = self.remote.rename(self.tmp / "away.git")
        self.assertFalse(sync.submit(self.ref, ticket_op("t-2")).synced)
        away.rename(self.remote)
        self.push_format(store.FORMAT + 1)
        res = sync.sync(self.ref)
        self.assertFalse(res.synced)
        self.assertEqual(res.too_new, store.FORMAT + 1)
        journal = self.state / "journal" / "example-com-acme-widgets.jsonl"
        self.assertIn("t-2", journal.read_text())
        self.assertNotIn("t-2", self.remote_tickets()[0])
        self.assertNotIn("t-2", store.load_quests(sync.checkout_dir(self.ref)).tickets)

    def test_too_new_remote_refuses_submit_and_reads_still_work(self):
        sync.submit(self.ref, ticket_op("t-1"))
        self.push_format(store.FORMAT + 1)
        res = sync.submit(self.ref, ticket_op("t-2"))
        self.assertEqual(res.too_new, store.FORMAT + 1)
        self.assertIn("t-2", (self.state / "journal" / "example-com-acme-widgets.jsonl").read_text())
        read = sync.sync(self.ref)  # nothing new to push for a reader once the journal is parked
        self.assertIn("t-1", store.load_quests(sync.checkout_dir(self.ref)).tickets)
        self.assertEqual(read.too_new, store.FORMAT + 1)

    def test_clone_failure_keeps_journal(self):
        away = self.remote.rename(self.tmp / "away.git")
        res = sync.submit(self.ref, ticket_op("t-1"))
        self.assertFalse(res.synced)
        self.assertEqual(res.warnings, ["quests remote unreachable"])
        journal = self.state / "journal" / "example-com-acme-widgets.jsonl"
        self.assertNotEqual(journal.read_text().strip(), "")
        away.rename(self.remote)
        self.assertTrue(sync.sync(self.ref).synced)
        self.assertIn("t-1", self.remote_tickets()[0])

    def test_push_rejection_retries(self):
        sync.submit(self.ref, ticket_op("t-1"))
        real = sync.run_git
        raced = []

        def racing(args, cwd, timeout=None):
            if args[0] == "push" and not raced:
                raced.append(1)
                other = self.tmp / "other"
                gf.git(self.tmp, "clone", "-q", "--branch", "claude/quests", str(self.remote), str(other))
                ops.apply_op(other, ticket_op("t-other", "s9"))
                gf.git(other, "add", "-A")
                gf.git(other, "commit", "-q", "-m", "quests: create_ticket t-other")
                gf.git(other, "push", "-q", "origin", "HEAD:claude/quests")
            return real(args, cwd, timeout)

        with mock.patch.object(sync, "run_git", racing):
            res = sync.submit(self.ref, ticket_op("t-2"))
        self.assertTrue(res.synced)
        self.assertEqual(raced, [1])
        tickets, _ = self.remote_tickets()
        self.assertEqual(set(tickets), {"t-1", "t-2", "t-other"})

    def test_non_rejection_push_failure_does_not_retry(self):
        real = sync.run_git
        pushes = []

        def failing(args, cwd, timeout=None):
            if args[0] == "push":
                pushes.append(1)
                return subprocess.CompletedProcess(args, 128, "", "fatal: unable to access remote")
            return real(args, cwd, timeout)

        with mock.patch.object(sync, "run_git", failing):
            res = sync.submit(self.ref, ticket_op("t-1"))
        self.assertFalse(res.synced)
        self.assertEqual(len(pushes), 1)

    def test_push_that_lands_then_times_out_is_cleared_on_next_sync(self):
        real = sync.run_git

        def lands_then_times_out(args, cwd, timeout=None):
            p = real(args, cwd, timeout)
            if args[0] == "push":
                raise subprocess.TimeoutExpired(args, timeout)
            return p

        def push_times_out(args, cwd, timeout=None):
            if args[0] == "push":
                raise subprocess.TimeoutExpired(args, timeout)
            return real(args, cwd, timeout)

        with mock.patch.object(sync, "run_git", lands_then_times_out):
            self.assertFalse(sync.submit(self.ref, ticket_op("t-1")).synced)
        self.assertIn("t-1", self.remote_tickets()[0])
        with mock.patch.object(sync, "run_git", push_times_out):
            self.assertTrue(sync.sync(self.ref).synced)
        journal = self.state / "journal" / "example-com-acme-widgets.jsonl"
        self.assertEqual(journal.read_text(), "")

    def test_push_runs_to_its_floor_after_the_deadline_passed(self):
        real = sync.run_git
        budgets = []

        def slow_fetch(args, cwd, timeout=None):
            if args[0] == "fetch":
                p = real(args, cwd, timeout)
                time.sleep(1.2)
                return p
            if args[0] == "push":
                budgets.append(timeout)
            return real(args, cwd, timeout)

        sync.sync(self.ref)  # clone outside the measured run
        with mock.patch.object(sync, "run_git", slow_fetch):
            res = sync.submit(self.ref, ticket_op("t-1"), timeout=1, push_min=3)
        self.assertTrue(res.synced)
        self.assertEqual(budgets, [3])

    def test_commit_identity_fallback_only_without_user_email(self):
        cfg = Path(os.environ["GIT_CONFIG_GLOBAL"])
        cfg.write_text("[init]\n\tdefaultBranch = main\n[protocol \"file\"]\n\tallow = always\n")
        sync.submit(self.ref, ticket_op("t-1"))
        _, view = self.remote_tickets()
        self.assertEqual(gf.git(view, "log", "-1", "--format=%ae").stdout.strip(), "quests@users.noreply.invalid")

    def test_user_identity_used_when_configured(self):
        sync.submit(self.ref, ticket_op("t-1"))
        _, view = self.remote_tickets()
        self.assertEqual(gf.git(view, "log", "-1", "--format=%ae").stdout.strip(), "user@example.invalid")

    def test_reused_checkout_is_repointed_at_ref_url(self):
        sync.submit(self.ref, ticket_op("t-1"))
        moved = self.remote.rename(self.tmp / "moved.git")
        self.assertFalse(sync.sync(self.ref).synced)
        new_ref = QuestsRef(self.ref.key, "same", str(moved), self.ref.branch)
        self.assertTrue(sync.submit(new_ref, ticket_op("t-2")).synced)
        url = gf.git(sync.checkout_dir(new_ref), "config", "remote.origin.url").stdout.strip()
        self.assertEqual(url, str(moved))

    def test_hooks_do_not_run_in_checkout(self):
        hooks = self.tmp / "hooks"
        hooks.mkdir()
        marker = self.tmp / "hook-ran"
        for name in ("post-checkout", "pre-commit", "post-commit"):
            (hooks / name).write_text(f"#!/bin/sh\ntouch {marker}\n")
            (hooks / name).chmod(0o755)
        cfg = Path(os.environ["GIT_CONFIG_GLOBAL"])
        cfg.write_text(cfg.read_text() + f"[core]\n\thooksPath = {hooks}\n")
        self.assertTrue(sync.submit(self.ref, ticket_op("t-1")).synced)
        self.assertFalse(marker.exists())

    def test_lock_wait_outlasts_default_hold(self):
        import inspect

        timeout = inspect.signature(sync.sync).parameters["timeout"].default
        self.assertGreater(sync.LOCK_WAIT, timeout + sync.PUSH_MIN)

    def test_lock_busy_raises(self):
        import fcntl

        path = self.state / "locks" / "example-com-acme-widgets.lock"
        path.parent.mkdir(parents=True)
        with open(path, "a+") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            with mock.patch.object(sync, "LOCK_WAIT", 0.2):
                with self.assertRaises(sync.QuestsBusy):
                    sync.sync(self.ref)

    def test_deadline_bounds_fetch_and_clone(self):
        # The push is exempt: it runs to its floor (test_push_runs_to_its_floor_after_the_deadline_passed).
        calls = []
        real = sync.run_git

        def slow(args, cwd, timeout=None):
            if args[0] not in ("fetch", "clone"):
                return real(args, cwd, timeout)
            calls.append(timeout)
            raise subprocess.TimeoutExpired(args, timeout)

        sync.submit(self.ref, ticket_op("t-1"))
        with mock.patch.object(sync, "run_git", slow):
            t0 = time.monotonic()
            res = sync.sync(self.ref, timeout=0.5)
        self.assertFalse(res.synced)
        self.assertLess(time.monotonic() - t0, 2)
        self.assertTrue(all(c is None or c <= 0.5 for c in calls))

    def test_git_env_policy(self):
        from quests import gitutil

        env = gitutil.git_env()
        self.assertEqual(env["GIT_TERMINAL_PROMPT"], "0")
        self.assertEqual(env["LC_ALL"], "C")
        self.assertIn("BatchMode=yes", env["GIT_SSH_COMMAND"])
        os.environ["GIT_SSH_COMMAND"] = "ssh -i custom"
        self.assertEqual(gitutil.git_env()["GIT_SSH_COMMAND"], "ssh -i custom")

    def _spool_file(self):
        return self.state / "journal" / "example-com-acme-widgets.hooks.jsonl"

    def _spool_lines(self):
        return [ln for ln in self._spool_file().read_text().splitlines() if ln.strip()]

    def test_spool_append_does_not_take_the_log_lock(self):
        sync.submit(self.ref, ticket_op("t-1"))
        with sync.lock_slug(sync.slug(self.ref.key)):
            sync.spool_append(self.ref, [hook_op("t-1", "from a hook")])
        self.assertEqual(len(self._spool_lines()), 1)

    def test_sync_drains_the_spool_onto_the_remote(self):
        sync.submit(self.ref, ticket_op("t-1"))
        sync.spool_append(self.ref, [hook_op("t-1", "from a hook")])
        self.assertTrue(sync.sync(self.ref).synced)
        tickets, _ = self.remote_tickets()
        self.assertEqual(tickets["t-1"].log[-1].text, hook_note("from a hook"))
        self.assertEqual(self._spool_lines(), [])

    def test_op_spooled_during_push_survives(self):
        sync.submit(self.ref, ticket_op("t-1"))
        early = hook_op("t-1", "early")
        late = hook_op("t-1", "late", at="2026-10-18T09:05:00Z")
        sync.spool_append(self.ref, [early])
        real = sync.run_git

        def racing(args, cwd, timeout=None):
            if args[0] == "push":
                sync.spool_append(self.ref, [late])
            return real(args, cwd, timeout)

        with mock.patch.object(sync, "run_git", racing):
            self.assertTrue(sync.sync(self.ref).synced)
        self.assertEqual([json.loads(ln) for ln in self._spool_lines()], [late])
        self.assertTrue(sync.sync(self.ref).synced)
        texts = [e.text for e in self.remote_tickets()[0]["t-1"].log]
        self.assertIn(hook_note("late"), texts)

    def test_submit_journals_behind_the_spool(self):
        sync.submit(self.ref, ticket_op("t-1"))
        sync.spool_append(self.ref, [hook_op("t-1", "from a hook")])
        sync.submit(self.ref, note_op("t-1", "from a command", at="2026-10-18T09:05:00Z"))
        texts = [e.text for e in self.remote_tickets()[0]["t-1"].log]
        self.assertEqual(texts[-2:], [hook_note("from a hook"), "from a command"])

    def test_read_local_overlays_journal_and_spool(self):
        sync.submit(self.ref, ticket_op("t-1"))
        sync._append_journal(self.ref, [note_op("t-1", "from a command", at="2026-10-18T09:01:00Z")])
        sync.spool_append(self.ref, [hook_op("t-1", "from a hook", at="2026-10-18T09:02:00Z")])
        log = sync.read_local(self.ref)
        self.assertEqual([e.text for e in log.tickets["t-1"].log][-2:], ["from a command", hook_note("from a hook")])
        status = gf.git(sync.checkout_dir(self.ref), "status", "--porcelain").stdout
        self.assertEqual(status.strip(), "")

    def _three(self):
        ops_ = [ticket_op(f"t-{i}") for i in (1, 2, 3)]
        for i, op in enumerate(ops_):
            op["at"] = f"2026-10-18T09:0{i}:00Z"
        sync.submit(self.ref, ops_)

    def _move_down(self, tid="t-1"):
        return {"op": "move_ticket", "at": "2026-10-18T10:00:00Z", "session": "s1", "id": tid, "to": "down"}

    def _order(self, log):
        return [t.id for t in sorted(log.tickets.values(), key=store.ticket_key)]

    def test_read_local_after_offline_sync_applies_each_op_once(self):
        self._three()
        base = self._order(sync.read_local(self.ref))
        away = self.remote.rename(self.tmp / "away.git")
        try:
            self.assertFalse(sync.submit(self.ref, self._move_down()).synced)
        finally:
            away.rename(self.remote)
        self.assertEqual(self._order(sync.read_local(self.ref)), [base[1], base[0], base[2]])

    def test_read_local_after_failed_push_applies_each_op_once(self):
        self._three()
        base = self._order(sync.read_local(self.ref))
        real = sync.run_git

        def failing(args, cwd, timeout=None):
            if args[0] == "push":
                return subprocess.CompletedProcess(args, 1, "", "remote hung up")
            return real(args, cwd, timeout)

        with mock.patch.object(sync, "run_git", failing):
            self.assertFalse(sync.submit(self.ref, self._move_down()).synced)
        self.assertEqual(self._order(sync.read_local(self.ref)), [base[1], base[0], base[2]])

    def test_read_local_none_when_tracking_ref_is_gone(self):
        sync.submit(self.ref, ticket_op("t-1"))
        gf.git(sync.checkout_dir(self.ref), "update-ref", "-d", "refs/remotes/origin/claude/quests")
        self.assertIsNone(sync.read_local(self.ref))

    def test_op_in_journal_and_spool_is_applied_once(self):
        self._three()
        sync.spool_append(self.ref, [hook_op("t-1", "twice")])
        journal = self.state / "journal" / "example-com-acme-widgets.jsonl"
        journal.write_text(json.dumps(hook_op("t-1", "twice")) + "\n")
        texts = [e.text for e in sync.read_local(self.ref).tickets["t-1"].log]
        self.assertEqual(texts.count(hook_note("twice")), 1)

    def test_read_local_keeps_an_op_a_sync_acknowledges_mid_read(self):
        sync.submit(self.ref, ticket_op("t-1"))
        real = sync.run_git

        def failing(args, cwd, timeout=None):
            if args[0] == "push":
                return subprocess.CompletedProcess(args, 1, "", "remote hung up")
            return real(args, cwd, timeout)

        with mock.patch.object(sync, "run_git", failing):
            sync.submit(self.ref, note_op("t-1", "acked"))

        def racing(args, cwd, timeout=None):
            result = real(args, cwd, timeout)
            if args[0] == "archive":
                with mock.patch.object(sync, "run_git", real):
                    self.assertTrue(sync.sync(self.ref).synced)
            return result

        with mock.patch.object(sync, "run_git", racing):
            log = sync.read_local(self.ref)
        self.assertIn("acked", [e.text for e in log.tickets["t-1"].log])

    def test_a_refused_status_change_is_replaced_by_a_note_in_the_journal(self):
        sync.submit(self.ref, ticket_op("t-1"))
        sync.submit(self.ref, {"op": "ask", "at": "2026-10-18T09:01:00Z", "session": "s1", "id": "t-1",
                               "text": asks.format_ask("coordinator", "todo", "yes", "Push?")})
        done = {"op": "set_status", "at": "2026-10-18T09:02:00Z", "session": "s1", "id": "t-1", "status": "done"}
        sync._append_journal(self.ref, [done])
        away = self.remote.rename(self.tmp / "away.bare")
        try:
            res = sync.sync(self.ref)
        finally:
            away.rename(self.remote)
        self.assertTrue([w for w in res.warnings if isinstance(w, ops.Rejected) and w.op == done])
        path = self.state / "journal" / "example-com-acme-widgets.jsonl"
        journal = [json.loads(ln) for ln in path.read_text().splitlines()]
        self.assertEqual([(o["op"], o["id"]) for o in journal], [("note", "t-1")])
        self.assertIn("refused", journal[0]["text"])
        self.assertTrue(sync.sync(self.ref).synced)
        t = self.remote_tickets()[0]["t-1"]
        self.assertEqual(t.status, "blocked")
        self.assertIn("refused", t.log[-1].text)
        self.assertEqual(path.read_text(), "")

    def _asked_t1(self):
        sync.submit(self.ref, ticket_op("t-1"))
        sync.submit(self.ref, {"op": "ask", "at": "2026-10-18T09:01:00Z", "session": "s1", "id": "t-1",
                               "text": asks.format_ask("coordinator", "todo", "yes", "Push?")})
        return self.state / "journal" / "example-com-acme-widgets.jsonl"

    def test_a_refusal_in_the_middle_of_the_journal_keeps_its_neighbours_in_order(self):
        path = self._asked_t1()
        a = note_op("t-1", "first", at="2026-10-18T09:02:00Z")
        done = {"op": "set_status", "at": "2026-10-18T09:03:00Z", "session": "s1", "id": "t-1", "status": "done"}
        b = note_op("t-1", "last", at="2026-10-18T09:04:00Z")
        sync._append_journal(self.ref, [a, done, b])
        away = self.remote.rename(self.tmp / "away.bare")
        try:
            res = sync.sync(self.ref)
        finally:
            away.rename(self.remote)
        self.assertEqual(len([w for w in res.warnings if isinstance(w, ops.Rejected)]), 1)
        journal = [json.loads(ln) for ln in path.read_text().splitlines()]
        self.assertEqual([(o["op"], o["at"]) for o in journal],
                         [("note", a["at"]), ("note", done["at"]), ("note", b["at"])])
        self.assertEqual([o["text"] for o in journal][::2], ["first", "last"])

    def test_the_op_a_submit_itself_had_refused_is_dropped_not_noted(self):
        path = self._asked_t1()
        done = {"op": "set_status", "at": "2026-10-18T09:02:00Z", "session": "s1", "id": "t-1", "status": "done"}
        res = sync.submit(self.ref, done)
        self.assertTrue([w for w in res.warnings if isinstance(w, ops.Rejected) and w.op == done])
        self.assertEqual(path.read_text(), "")
        self.assertNotIn("refused", " ".join(e.text for e in self.remote_tickets()[0]["t-1"].log))

    def test_only_an_ask_refusal_becomes_a_note(self):
        path = self._asked_t1()
        bad = {"op": "set_status", "at": "2026-10-18T09:02:00Z", "session": "s1", "id": "t-1", "status": "nope"}
        sync._append_journal(self.ref, [bad])
        away = self.remote.rename(self.tmp / "away.bare")
        try:
            sync.sync(self.ref)
        finally:
            away.rename(self.remote)
        self.assertEqual([json.loads(ln)["op"] for ln in path.read_text().splitlines()], ["set_status"])

    def test_a_journal_rewrite_that_fails_keeps_the_old_journal(self):
        path = self._asked_t1()
        sync._append_journal(self.ref, [note_op("t-1", "pending")])
        before = path.read_text()
        with mock.patch.object(sync.os, "replace", side_effect=OSError("killed")), self.assertRaises(OSError):
            sync._rewrite_journal(self.ref, [note_op("t-1", "other")])
        self.assertEqual(path.read_text(), before)

    def test_spool_append_refuses_non_replayable_ops(self):
        link = {"op": "add_link", "id": "t-1", "link": "x", "at": "2026-01-01T00:00:00Z", "session": "s"}
        for op in (self._move_down(), link):
            with self.assertRaises(ValueError):
                sync.spool_append(self.ref, [op])
        self.assertFalse(self._spool_file().exists())

    def test_spool_append_after_a_torn_line_keeps_the_new_op(self):
        sync.submit(self.ref, ticket_op("t-1"))
        self._spool_file().write_text('{"op": "no')
        sync.spool_append(self.ref, [hook_op("t-1", "after torn")])
        self.assertTrue(sync.sync(self.ref).synced)
        self.assertEqual(self.remote_tickets()[0]["t-1"].log[-1].text, hook_note("after torn"))

    def test_submit_after_a_torn_spool_keeps_the_new_op(self):
        sync.submit(self.ref, ticket_op("t-1"))
        self._spool_file().write_text('{"op": "no')
        self.assertTrue(sync.submit(self.ref, note_op("t-1", "after torn")).synced)
        self.assertEqual(self.remote_tickets()[0]["t-1"].log[-1].text, "after torn")

    def test_invalid_utf8_in_journal_does_not_break_sync(self):
        sync.submit(self.ref, ticket_op("t-1"))
        journal = self.state / "journal" / "example-com-acme-widgets.jsonl"
        journal.write_bytes(b"\xff\xfe not json\n" + json.dumps(note_op("t-1", "ok")).encode() + b"\n")
        res = sync.sync(self.ref)
        self.assertTrue(res.synced)
        self.assertTrue(any("unreadable" in w for w in res.warnings))
        self.assertEqual(self.remote_tickets()[0]["t-1"].log[-1].text, "ok")

    def test_read_local_skips_the_overlay_on_a_newer_format(self):
        sync.submit(self.ref, ticket_op("t-1"))
        sync.spool_append(self.ref, [hook_op("t-1", "pending")])
        with mock.patch.object(store, "FORMAT", 0):
            log = sync.read_local(self.ref)
        self.assertNotIn(hook_note("pending"), [e.text for e in log.tickets["t-1"].log])

    def test_read_local_does_not_create_the_spool(self):
        sync.submit(self.ref, ticket_op("t-1"))
        self.assertFalse(self._spool_file().exists())
        sync.read_local(self.ref)
        self.assertFalse(self._spool_file().exists())

    def test_read_local_none_on_an_unsafe_or_unsupported_extract(self):
        sync.submit(self.ref, ticket_op("t-1"))
        for err in (sync.tarfile.TarError("x"), TypeError("filter")):
            with mock.patch.object(sync.tarfile.TarFile, "extractall", side_effect=err):
                self.assertIsNone(sync.read_local(self.ref))

    def test_last_sync_ignores_a_failed_fetch(self):
        sync.submit(self.ref, ticket_op("t-1"))
        marker = self.state / "journal" / "example-com-acme-widgets.synced"
        os.utime(marker, (1000, 1000))
        away = self.remote.rename(self.tmp / "away.git")
        try:
            self.assertFalse(sync.sync(self.ref).synced)
        finally:
            away.rename(self.remote)
        self.assertEqual(sync.last_sync(self.ref).timestamp(), 1000)

    def test_read_local_none_before_first_fetch(self):
        self.assertIsNone(sync.read_local(self.ref))

    def test_submit_accepts_a_list(self):
        sync.submit(self.ref, ticket_op("t-1"))
        res = sync.submit(self.ref, [note_op("t-1", "one"), note_op("t-1", "two", at="2026-10-18T09:01:00Z")])
        self.assertTrue(res.synced)
        self.assertTrue(res.fetched)
        _, view = self.remote_tickets()
        subjects = gf.git(view, "log", "--format=%s").stdout.splitlines()
        self.assertEqual(subjects.count("quests: note t-1"), 2)

    def test_last_sync_none_until_a_fetch_then_the_marker_mtime(self):
        self.assertIsNone(sync.last_sync(self.ref))
        sync.submit(self.ref, ticket_op("t-1"))
        marker = self.state / "journal" / "example-com-acme-widgets.synced"
        os.utime(marker, (1000, 1000))
        self.assertEqual(sync.last_sync(self.ref), datetime.fromtimestamp(1000, timezone.utc))


if __name__ == "__main__":
    unittest.main()
