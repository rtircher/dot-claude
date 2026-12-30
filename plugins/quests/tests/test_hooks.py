import io
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from quests import asks, encumbrance, hooks, locate, store, sync

from tests import gitfixture as gf

ROOT = Path(__file__).resolve().parents[1]
ENTRY = ROOT / "lib" / "quests_hooks.py"
QUEST_BIN = ROOT / "bin" / "quest"


class HooksTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        ctx = gf.isolated(self.tmp)
        self.state = ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)
        for k in ("QUESTS_SESSION_ID", "CLAUDE_CODE_SESSION_ID", "QUESTS_SESSION_LABEL",
                  "QUESTS_WHERE", "CLAUDE_CODE_REMOTE", "CLAUDE_ENV_FILE", "CLAUDE_PLUGIN_ROOT"):
            os.environ.pop(k, None)
        self.origin = gf.make_remote(self.tmp, "origin.git", branch=None)
        self.repo = gf.make_code_repo(self.tmp, self.origin)

    def hook(self, event, payload, **env):
        e = dict(os.environ)
        e.update(env)
        t0 = time.monotonic()
        p = subprocess.run([sys.executable, str(ENTRY), event], input=json.dumps(payload),
                           capture_output=True, text=True, env=e, timeout=30)
        self.elapsed = time.monotonic() - t0
        return p

    def init_quests(self):
        e = dict(os.environ)
        p = subprocess.run([str(QUEST_BIN), "init", "--mode", "same"], cwd=self.repo,
                           capture_output=True, text=True, env=e)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        p = subprocess.run([str(QUEST_BIN), "add", "Set up backups", "--session", "x"], cwd=self.repo,
                           capture_output=True, text=True, env=e)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

    def heartbeat(self, sid):
        return json.loads((self.state / "sessions" / f"{sid}.json").read_text())

    def test_session_label(self):
        repo = self.repo
        self.assertEqual(hooks.session_label(repo), "main")
        gf.git(repo, "checkout", "-q", "-b", "team/utm-backups-a095ad")
        self.assertEqual(hooks.session_label(repo), "utm-backups")
        gf.git(repo, "checkout", "-q", "--detach")
        self.assertEqual(hooks.session_label(repo), "code")

    def test_session_start_no_repo_prints_one_line_exit_0(self):
        plain = self.tmp / "plain"
        plain.mkdir()
        p = self.hook("session-start", {"session_id": "s1", "cwd": str(plain)})
        self.assertEqual(p.returncode, 0)
        self.assertEqual(p.stdout.strip(),
                         'Quests: none for this repo (say "set up quests" to create it).')
        self.assertNotIn("Traceback", p.stdout + p.stderr)
        self.assertIsNone(self.heartbeat("s1")["repo_key"])

    def test_session_start_summary_sees_heartbeats_of_sessions_started_in_another_repo(self):
        self.init_quests()
        self.claim("Rotate keys", session="s-alpha")
        sdir = self.state / "sessions"
        sdir.mkdir(parents=True, exist_ok=True)
        (sdir / "s-alpha.json").write_text(json.dumps(
            {"session": "s-alpha", "label": "alpha", "where": "local", "repo_key": "example/other",
             "state": "ended", "last_seen": "2026-01-01T00:00:00Z"}))
        p = self.hook("session-start", {"session_id": "s-new", "cwd": str(self.repo)})
        self.assertIn("Stale quests", p.stdout)
        self.assertIn("Rotate keys", p.stdout.split("Stale quests")[1])

    def test_session_start_replay_keeps_an_answer_the_ask_moved_away_from(self):
        self.init_quests()
        tid = self.claim("Rotate keys")
        self.quest("ask", tid, "Which colour?", "--info", "--session", "s1")
        state_a = os.environ["QUESTS_STATE_DIR"]
        os.environ["QUESTS_STATE_DIR"] = str(self.tmp / "machine-b")
        try:
            self.quest("init", "--mode", "same")
            self.quest("sync")
        finally:
            os.environ["QUESTS_STATE_DIR"] = state_a
        gone = self.tmp / "gone.git"
        self.origin.rename(gone)
        self.quest("answer", tid, "blue")
        gone.rename(self.origin)
        os.environ["QUESTS_STATE_DIR"] = str(self.tmp / "machine-b")
        try:
            self.quest("ask", tid, "May I force-push main?", "--consent")
        finally:
            os.environ["QUESTS_STATE_DIR"] = state_a
        p = self.hook("session-start", {"session_id": "s1", "cwd": str(self.repo)})
        self.assertEqual(p.returncode, 0, p.stderr)
        texts = [e.text for e in sync.read_local(locate.resolve(self.repo)).tickets[tid].log]
        self.assertTrue([t for t in texts if t.startswith("[answer-skipped]") and t.endswith(":: blue")], texts)
        self.assertIn("warning: answer on", p.stdout)
        self.assertIn("kept as a skipped note", p.stdout)

    def test_session_start_summary_and_heartbeat(self):
        self.init_quests()
        p = self.hook("session-start", {"session_id": "s1", "cwd": str(self.repo)})
        self.assertEqual(p.returncode, 0, p.stderr)
        lines = p.stdout.splitlines()
        self.assertTrue(lines[0].startswith("Quests: "), p.stdout)
        self.assertNotIn("unsynced", lines[0])
        self.assertIn("Set up backups", p.stdout)
        self.assertIn("Take a quest before starting work; file side quests with `quest side`.", p.stdout)
        self.assertIn(f"Quests CLI: {QUEST_BIN}; session: s1", p.stdout)  # no CLAUDE_ENV_FILE
        self.assertLessEqual(len(lines), 25)
        hb = self.heartbeat("s1")
        self.assertEqual((hb["state"], hb["where"], hb["session"]), ("active", "local", "s1"))
        self.assertEqual(hb["repo_key"], locate.repo_key(self.repo))

    def test_session_start_reports_too_new_log(self):
        from quests import store
        self.init_quests()
        other = self.tmp / "newer"
        gf.git(self.tmp, "clone", "-q", "--branch", gf.BRANCH, str(self.origin), str(other))
        store.write_meta(other, {"schema": 1, "code_repo": "example/repo", "format": store.FORMAT + 1})
        gf.git(other, "add", "-A")
        gf.git(other, "commit", "-q", "-m", "bump format")
        gf.git(other, "push", "-q", "origin", f"HEAD:{gf.BRANCH}")
        p = self.hook("session-start", {"session_id": "s1", "cwd": str(self.repo)})
        self.assertIn(store.too_new_message(store.FORMAT + 1), p.stdout.splitlines())
        self.assertIn("Set up backups", p.stdout)

    def test_session_start_git_lock_falls_back_to_local_checkout(self):
        self.init_quests()
        self.hook("session-start", {"session_id": "s1", "cwd": str(self.repo)})
        checkout = sync.checkout_dir(locate.resolve(self.repo))
        (checkout / ".git" / "index.lock").write_text("", encoding="utf-8")
        p = self.hook("session-start", {"session_id": "s2", "cwd": str(self.repo)})
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(p.stdout.splitlines()[0], f"Quests: {locate.repo_key(self.repo)} "
                         "(unsynced: quest checkout locked by another git process)")
        self.assertIn("Set up backups", p.stdout)
        self.assertNotIn("unreadable", p.stdout)
        self.assertIn("session-start sync lock", (self.state / "hook-errors.log").read_text())

    def test_session_start_non_lock_sync_error_is_unreadable(self):
        from unittest import mock

        self.init_quests()
        with mock.patch.object(sync, "sync", side_effect=RuntimeError("git merge failed: boom")):
            out = hooks.session_start({"session_id": "s1", "cwd": str(self.repo)})
        self.assertIn("(unreadable; see hook-errors.log)", out[0])
        log = (self.state / "hook-errors.log").read_text()
        self.assertNotIn("session-start sync lock", log)

    def test_session_start_offline_within_timeout(self):
        self.init_quests()
        self.origin.rename(self.tmp / "gone.git")
        p = self.hook("session-start", {"session_id": "s1", "cwd": str(self.repo)})
        self.assertEqual(p.returncode, 0)
        self.assertTrue(p.stdout.startswith("Quests: "), p.stdout)
        self.assertIn("(unsynced)", p.stdout.splitlines()[0])
        self.assertIn("Set up backups", p.stdout)
        self.assertLess(self.elapsed, 8)

    def test_session_start_sync_worst_case_fits_hook_timeout(self):
        from unittest import mock

        self.init_quests()
        declared = json.loads((ROOT / "hooks" / "hooks.json").read_text())
        limit = declared["hooks"]["SessionStart"][0]["hooks"][0]["timeout"]
        seen = {}

        def capture(ref, timeout=5, lock_wait=None, push_min=hooks.sync.PUSH_MIN, push=True):
            seen.update(timeout=timeout, lock_wait=lock_wait, push_min=push_min, push=push)
            return hooks.sync.SyncResult(False, [])

        landed = hooks.landed
        for used, pushes in ((0.0, True), (3.0, True), (hooks.SESSION_NET_BUDGET, False)):
            with self.subTest(used=used), mock.patch.object(hooks.sync, "sync", capture):
                hooks._summary_text(locate.resolve(self.repo), "s1", used=used)
                self.assertEqual(seen["push"], pushes)
                # fetch may use the whole timeout, then the push gets its floor; the slack left by the limit
                # covers python startup, the heartbeat, local git in the checkout and rendering the summary
                synced = seen["lock_wait"] + seen["timeout"] + (seen["push_min"] if pushes else 0)
                self.assertLessEqual(used + synced, limit - 2)
                fetched = landed.FETCH_BUDGET + landed.TERM_GRACE
                compared = landed.GIT_BUDGET + landed.STATE_LOCK_WAIT
                self.assertLess(used + max(synced, fetched) + compared, limit)

    def test_session_start_writes_env_file(self):
        self.init_quests()
        envf = self.tmp / "envfile"
        root = self.tmp / "plug root"
        p = self.hook("session-start", {"session_id": "s 1", "cwd": str(self.repo)},
                      CLAUDE_ENV_FILE=str(envf), CLAUDE_PLUGIN_ROOT=str(root))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertNotIn("Quests CLI:", p.stdout)
        sh = subprocess.run(["bash", "-c", f'. "{envf}"; echo "$QUESTS_SESSION_ID|$QUESTS_WHERE|$PATH"'],
                            capture_output=True, text=True).stdout
        sid, wh, path = sh.strip().split("|", 2)
        self.assertEqual((sid, wh), ("s 1", "local"))
        self.assertTrue(path.startswith(f"{root}/bin:"), path)
        self.assertIn("QUESTS_SESSION_LABEL", envf.read_text())

    def test_cloud_prints_cli_line_even_with_env_file(self):
        self.init_quests()
        p = self.hook("session-start", {"session_id": "s1", "cwd": str(self.repo)},
                      CLAUDE_ENV_FILE=str(self.tmp / "e"), CLAUDE_CODE_REMOTE="true")
        self.assertIn("Quests CLI:", p.stdout)
        self.assertEqual(self.heartbeat("s1")["where"], "cloud")

    def test_prompt_emits_additional_context_json(self):
        p = self.hook("prompt", {"session_id": "s1", "cwd": str(self.repo),
                                 "prompt": "park it for now"})
        self.assertEqual(p.returncode, 0)
        out = json.loads(p.stdout)["hookSpecificOutput"]
        self.assertEqual(out["hookEventName"], "UserPromptSubmit")
        self.assertTrue(out["additionalContext"].startswith("Quests cue: the user is parking something."))
        p = self.hook("prompt", {"session_id": "s1", "cwd": str(self.repo), "prompt": "btw how?"})
        self.assertIn("answer the btw first", json.loads(p.stdout)["hookSpecificOutput"]["additionalContext"])
        p = self.hook("prompt", {"session_id": "s1", "cwd": str(self.repo), "prompt": "hello"})
        self.assertEqual(p.stdout, "")
        self.assertEqual(self.heartbeat("s1")["state"], "active")

    def test_hook_swallows_exceptions(self):
        self.init_quests()
        bad = self.tmp / "bad"
        gf.git(self.tmp, "clone", "-q", "--branch", gf.BRANCH, str(self.origin), str(bad))
        (bad / "board.json").write_text("{not json", encoding="utf-8")
        gf.git(bad, "commit", "-qam", "corrupt")
        gf.git(bad, "push", "-q", "origin", gf.BRANCH)
        p = self.hook("session-start", {"session_id": "s1", "cwd": str(self.repo)})
        self.assertEqual(p.returncode, 0)
        self.assertNotIn("Traceback", p.stdout + p.stderr)
        self.assertTrue((self.state / "hook-errors.log").exists())
        self.assertEqual(p.stdout.splitlines()[0].split(" (")[1], "unreadable; see hook-errors.log)")
        self.assertTrue(p.stdout.startswith("Quests: "))

    def test_write_failures_do_not_hide_summary(self):
        self.init_quests()
        (self.state / "sessions").write_text("file, not dir")
        bad_env = self.tmp / "envdir"
        bad_env.mkdir()
        p = self.hook("session-start", {"session_id": "s1", "cwd": str(self.repo)},
                      CLAUDE_ENV_FILE=str(bad_env))
        self.assertEqual(p.returncode, 0)
        self.assertIn("Set up backups", p.stdout)
        self.assertIn("Quests CLI:", p.stdout)
        self.assertNotIn("Traceback", p.stdout + p.stderr)
        self.assertTrue((self.state / "hook-errors.log").exists())

    def test_empty_session_id_skips_env_exports(self):
        self.init_quests()
        envf = self.tmp / "envfile"
        self.hook("session-start", {"cwd": str(self.repo)}, CLAUDE_ENV_FILE=str(envf))
        self.assertFalse(envf.exists())

    def test_import_failure_exits_0(self):
        shim = self.tmp / "shim"
        (shim / "lib" / "quests").mkdir(parents=True)
        (shim / "lib" / "quests" / "__init__.py").write_text("")
        (shim / "lib" / "quests" / "hooks.py").write_text("raise ImportError('boom')\n")
        (shim / "lib" / "quests_hooks.py").write_text(ENTRY.read_text())
        p = subprocess.run([sys.executable, str(shim / "lib" / "quests_hooks.py"), "prompt"],
                           input="{}", capture_output=True, text=True)
        self.assertEqual(p.returncode, 0)
        self.assertNotIn("Traceback", p.stdout + p.stderr)
        self.assertIn("boom", (self.state / "hook-errors.log").read_text())

    def test_garbage_stdin_exit_0(self):
        p = subprocess.run([sys.executable, str(ENTRY), "prompt"], input="nope",
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 0)

    def test_stop_and_end_update_heartbeat_state(self):
        payload = {"session_id": "s1", "cwd": str(self.repo)}
        self.hook("prompt", dict(payload, prompt="x"))
        self.assertEqual(self.heartbeat("s1")["state"], "active")
        self.assertEqual(self.hook("stop", payload).returncode, 0)
        self.assertEqual(self.heartbeat("s1")["state"], "waiting")
        self.assertEqual(self.hook("end", payload).returncode, 0)
        self.assertEqual(self.heartbeat("s1")["state"], "ended")

    def test_session_start_arms_gate_on_startup_only(self):
        for source, gate in (("startup", "armed"), ("resume", None), ("compact", None), ("clear", None)):
            sid = f"g-{source}"
            self.hook("session-start", {"session_id": sid, "cwd": str(self.repo), "source": source})
            self.assertEqual(self.heartbeat(sid).get("gate"), gate, source)

    def test_later_heartbeats_keep_transcript_exempt_and_gate(self):
        payload = {"session_id": "s1", "cwd": str(self.repo), "source": "startup", "transcript_path": "/tmp/t.jsonl"}
        self.hook("session-start", payload, WIP_EXEMPT="1")
        for event, gate in (("stop", "armed"), ("end", "armed"), ("prompt", "done"), ("stop", "done")):
            self.hook(event, dict(payload, prompt="x"))
            hb = self.heartbeat("s1")
            self.assertEqual((hb["transcript_path"], hb["exempt"], hb["gate"]), ("/tmp/t.jsonl", True, gate), event)

    def test_session_start_records_exempt_flag(self):
        payload = {"session_id": "s1", "cwd": str(self.repo), "source": "startup"}
        self.hook("session-start", payload, WIP_EXEMPT="1")
        self.assertIs(self.heartbeat("s1")["exempt"], True)
        self.hook("session-start", dict(payload, session_id="s2"), WIP_EXEMPT="0")
        self.assertIs(self.heartbeat("s2")["exempt"], False)

    def test_session_start_touches_alive_only_when_enabled(self):
        alive = self.state / "encumbrance.alive"
        payload = {"session_id": "s1", "cwd": str(self.repo), "source": "startup"}
        self.hook("session-start", payload)
        self.assertFalse(alive.exists())
        (self.state / "settings.json").write_text(json.dumps({"encumbrance": {"enabled": True}}), encoding="utf-8")
        self.hook("session-start", payload)
        self.assertTrue(alive.exists())

    def test_read_heartbeat_is_empty_when_absent_or_unreadable(self):
        self.assertEqual(hooks.read_heartbeat("nope"), {})
        (self.state / "sessions").mkdir(parents=True)
        (self.state / "sessions" / "bad.json").write_text("{x", encoding="utf-8")
        self.assertEqual(hooks.read_heartbeat("bad"), {})

    def gate_setup(self, cap=1, others=2, enabled=True):
        """A quest log, `others` fresh heartbeats of other sessions, settings, and session s1 started."""
        self.init_quests()
        self.ref = locate.resolve(self.repo)
        if enabled:
            (self.state / "settings.json").write_text(json.dumps({"encumbrance": {"enabled": True, "cap": cap}}))
        for i in range(others):
            sid = f"other{i}"
            (self.state / "sessions").mkdir(parents=True, exist_ok=True)
            (self.state / "sessions" / f"{sid}.json").write_text(json.dumps(
                {"session": sid, "label": sid, "where": "local", "repo_key": None, "state": "active",
                 "last_seen": store.now_iso()}))

    def start(self, sid="s1", cwd=None, source="startup", **env):
        p = self.hook("session-start", {"session_id": sid, "cwd": str(cwd or self.repo), "source": source}, **env)
        self.assertEqual(p.returncode, 0, p.stderr)

    def first_prompt(self, text="Please set up backups\nwith details", sid="s1", cwd=None, **env):
        p = self.hook("prompt", {"session_id": sid, "cwd": str(cwd or self.repo), "prompt": text}, **env)
        self.assertEqual(p.returncode, 0, p.stderr)
        return json.loads(p.stdout) if p.stdout.strip() else None

    def gate_titles(self):
        return {t.id: t for t in sync.read_local(self.ref).tickets.values()}

    def test_gate_files_and_reports_over_cap(self):
        self.gate_setup()
        self.start()
        before = gf.git(self.origin, "rev-parse", f"refs/heads/{gf.BRANCH}").stdout
        out = self.first_prompt()
        (new,) = [t for t in self.gate_titles().values() if t.title == "Please set up backups"]
        self.assertEqual(out["systemMessage"], f"Over-encumbered (3/1). Filed as {new.id}: "
                                               "start anyway, or archive this session to leave it queued.")
        self.assertEqual(new.status, "todo")
        self.assertIn("filed by Encumbrance from session s1", [e.text for e in new.log])
        ctx = out["hookSpecificOutput"]["additionalContext"]
        self.assertIn(f"quest take {new.id} --repo {shlex.quote(self.ref.key)}`", ctx)
        self.assertTrue(ctx.endswith(f" Tell the user verbatim: {out['systemMessage']}"))
        self.assertEqual(gf.git(self.origin, "rev-parse", f"refs/heads/{gf.BRANCH}").stdout, before)

    def test_gate_runs_once(self):
        self.gate_setup()
        self.start()
        self.assertIsNotNone(self.first_prompt())
        self.assertIsNone(self.first_prompt("again"))
        self.assertEqual(self.heartbeat("s1")["gate"], "done")

    def test_gate_does_not_rearm_after_it_ran(self):
        self.gate_setup()
        for events in (("start", "prompt", "start", "prompt"), ("prompt", "start", "prompt")):
            sid = f"s{len(events)}"
            outs = []
            for ev in events:
                if ev == "start":
                    self.start(sid=sid)
                else:
                    outs.append(self.first_prompt("later request", sid=sid))
            self.assertIsNone(outs[-1], events)
            self.assertEqual(self.heartbeat(sid)["gate"], "done")

    def test_gate_not_armed_on_resume(self):
        self.gate_setup()
        self.start(source="resume")
        self.assertIsNone(self.first_prompt())

    def test_gate_passes_without_a_heartbeat(self):
        self.gate_setup()
        self.assertIsNone(self.first_prompt())

    def test_gate_passes_under_cap(self):
        self.gate_setup(cap=3)
        self.start()
        self.assertIsNone(self.first_prompt())

    def test_gate_passes_with_quest_id_on_first_line(self):
        self.gate_setup()
        tid = json.loads(self.quest("add", "Set up restores", "--session", "x", "--json"))["id"]
        self.start()
        self.assertIsNone(self.first_prompt(f"{tid} go ahead"))
        self.assertEqual(self.heartbeat("s1")["gate"], "done")

    def test_gate_skips_exempt_session(self):
        self.gate_setup()
        self.start(WIP_EXEMPT="1")
        self.assertIsNone(self.first_prompt(WIP_EXEMPT="1"))

    def test_gate_off_by_default(self):
        self.gate_setup(enabled=False, others=4)
        self.start()
        self.assertIsNone(self.first_prompt())
        self.assertEqual(self.heartbeat("s1")["gate"], "done")

    def test_gate_files_in_default_log_outside_a_repo(self):
        self.gate_setup()
        key = locate.repo_key(self.repo)
        (self.state / "settings.json").write_text(json.dumps(
            {"encumbrance": {"enabled": True, "cap": 1, "default_log": locate.alias(key)}}))
        elsewhere = self.tmp / "elsewhere"
        elsewhere.mkdir()
        self.start(cwd=elsewhere)
        out = self.first_prompt(cwd=elsewhere)
        self.assertIn("Filed as t-", out["systemMessage"])
        self.assertTrue([t for t in self.gate_titles().values() if t.title == "Please set up backups"])

    def test_gate_unwritable_spool_reports_and_exits_0(self):
        self.gate_setup()
        self.start()
        spool = self.state / "journal" / f"{locate.slug(self.ref.key)}.hooks.jsonl"
        spool.parent.mkdir(parents=True, exist_ok=True)
        spool.mkdir()  # a directory where the spool file belongs: unwritable even for root
        out = self.first_prompt()
        self.assertEqual(out["systemMessage"], "Over-encumbered (3/1). Nothing could be filed: "
                                               "archive this session, or start anyway.")
        self.assertIn("nothing could be filed", out["hookSpecificOutput"]["additionalContext"])

    def test_gate_never_takes_the_log_lock(self):
        self.gate_setup()
        hooks.session_start({"session_id": "s1", "cwd": str(self.repo), "source": "startup"})
        with mock.patch.object(sync, "lock_slug", side_effect=AssertionError("lock taken")):
            out = hooks.prompt({"session_id": "s1", "cwd": str(self.repo), "prompt": "Please set up backups"})
        self.assertIn("Filed as t-", out["systemMessage"])

    def test_gate_failure_fails_open_and_keeps_the_park_cue(self):
        self.gate_setup()
        hooks.write_heartbeat("s1", self.repo, "active", gate="armed")
        with mock.patch.object(encumbrance, "gate", side_effect=RuntimeError("boom")):
            out = hooks.prompt({"session_id": "s1", "cwd": str(self.repo), "prompt": "park it: later"})
        self.assertEqual(out, {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit",
                                                      "additionalContext": hooks.PARK_CONTEXT}})
        self.assertIn("prompt gate", (self.state / "hook-errors.log").read_text())

    def test_gate_passes_a_session_naming_the_quest_the_gate_just_filed(self):
        self.gate_setup()
        self.start()
        tid = re.search(r"Filed as (t-\w+)", self.first_prompt()["systemMessage"]).group(1)
        self.start(sid="s2")
        self.assertIsNone(self.first_prompt(f"{tid} go", sid="s2"))

    def test_gate_reports_unfiled_without_a_target_log(self):
        self.gate_setup()
        elsewhere = self.tmp / "elsewhere"
        elsewhere.mkdir()
        for n, default_log in enumerate((None, "no-such-repo"), 3):
            (self.state / "settings.json").write_text(json.dumps(
                {"encumbrance": {"enabled": True, "cap": 1, "default_log": default_log}}))
            sid = f"s-{default_log}"
            self.start(sid=sid, cwd=elsewhere)
            out = self.first_prompt(sid=sid, cwd=elsewhere)
            self.assertEqual(out["systemMessage"], f"Over-encumbered ({n}/1). Nothing could be filed: "
                                                   "archive this session, or start anyway.", default_log)

    def test_gate_prefers_the_repos_own_log_over_default_log(self):
        self.gate_setup()
        origin2 = gf.make_remote(self.tmp, "origin2.git", branch=None)
        other = gf.make_code_repo(self.tmp, origin2, "code2")
        p = subprocess.run([str(QUEST_BIN), "init", "--mode", "same"], cwd=other, capture_output=True,
                           text=True, env=dict(os.environ))
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        other_ref = locate.resolve(other)
        (self.state / "settings.json").write_text(json.dumps(
            {"encumbrance": {"enabled": True, "cap": 1, "default_log": other_ref.key}}))
        self.start()
        self.assertIn("Filed as t-", self.first_prompt()["systemMessage"])
        self.assertTrue([t for t in self.gate_titles().values() if t.title == "Please set up backups"])
        self.assertFalse((self.state / "journal" / f"{locate.slug(other_ref.key)}.hooks.jsonl").exists())

    def test_gate_and_park_cue_share_one_context(self):
        self.gate_setup()
        self.start()
        out = self.first_prompt("park it: later")
        ctx = out["hookSpecificOutput"]["additionalContext"]
        gate_part, cue_part = ctx.split("\n", 1)
        self.assertTrue(gate_part.startswith("Encumbrance:"))
        self.assertEqual(cue_part, hooks.PARK_CONTEXT)

    def quest(self, *args):
        p = subprocess.run([str(QUEST_BIN), *args], cwd=self.repo, capture_output=True,
                           text=True, env=dict(os.environ), check=False)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        return p.stdout

    def claim(self, title, session="s1"):
        tid = json.loads(self.quest("add", title, "--session", "x", "--json"))["id"]
        self.quest("take", tid, "--session", session)
        self.quest("status", tid, "in_progress", "--session", session)
        return tid

    def stop_setup(self, enabled=True, titles=("Set up backups",)):
        self.init_quests()
        ids = [self.claim(t) for t in titles]
        if enabled:
            (self.state / "settings.json").write_text(json.dumps({"asks": {"stop_hook": True}}))
        self.ref = locate.resolve(self.repo)
        return ids

    def stop_hook(self, message):
        return self.hook("stop", {"session_id": "s1", "cwd": str(self.repo),
                                  "last_assistant_message": message})

    def local(self, tid):
        return sync.read_local(self.ref).tickets[tid]

    def spool_lines(self):
        path = self.state / "journal" / f"{sync.slug(self.ref.key)}.hooks.jsonl"
        return path.read_text().splitlines() if path.exists() else []

    def test_stop_records_ask_from_question_line(self):
        (tid,) = self.stop_setup()
        p = self.stop_hook("Done with the config.\nQUESTION: Push the branch?")
        self.assertEqual(p.returncode, 0, p.stderr)
        t = self.local(tid)
        self.assertEqual(t.status, "blocked")
        (ask,) = asks.open_asks(t)
        self.assertEqual((ask.consent, ask.asker, ask.question), ("unknown", tid, "Push the branch?"))

    def test_stop_ask_is_spool_only(self):
        self.stop_setup()
        gf.git(self.repo, "remote", "set-url", "origin", str(self.tmp / "gone.git"))
        journal = self.state / "journal" / f"{sync.slug(self.ref.key)}.jsonl"
        before = journal.read_text() if journal.exists() else ""
        with sync.lock_slug(sync.slug(self.ref.key)):
            p = self.stop_hook("QUESTION: Push the branch?")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(len(self.spool_lines()), 1)
        self.assertEqual(journal.read_text() if journal.exists() else "", before)

    def test_stop_without_question_line_writes_nothing(self):
        self.stop_setup()
        for message in ("All done, nothing to ask.", "question: Push the branch?"):
            with self.subTest(message):
                self.stop_hook(message)
                self.assertEqual(self.spool_lines(), [])

    def test_stop_without_exactly_one_owned_quest_writes_nothing(self):
        self.stop_setup(titles=("Set up backups", "Rotate keys"))
        for name, session in (("two owned", "s1"), ("none owned", "s9")):
            with self.subTest(name):
                p = self.hook("stop", {"session_id": session, "cwd": str(self.repo),
                                       "last_assistant_message": "QUESTION: Push the branch?"})
                self.assertEqual(p.returncode, 0, p.stderr)
                self.assertEqual(self.spool_lines(), [])
                self.assertFalse((self.state / "hook-errors.log").exists())

    def test_stop_after_its_own_ask_writes_nothing_more(self):
        (tid,) = self.stop_setup()
        self.quest("ask", tid, "Push the branch?", "--info", "--session", "s1")  # the quest is blocked now
        self.stop_hook("QUESTION: Push the branch now?")
        self.assertEqual(self.spool_lines(), [])

    def test_stop_files_the_last_question_on_this_sessions_in_progress_quest(self):
        (mine,) = self.stop_setup()
        theirs = self.claim("Rotate keys", session="s2")
        idle = self.claim("Tidy the docs")
        self.quest("status", idle, "todo", "--session", "s1")  # owned by s1 but not in progress
        self.stop_hook("QUESTION: First?\nsome work\nQUESTION: Push the branch?")
        self.assertEqual(asks.open_asks(self.local(mine))[0].question, "Push the branch?")
        for tid in (theirs, idle):
            self.assertEqual(asks.open_asks(self.local(tid)), [], tid)

    def test_stop_ignores_payloads_without_a_session_or_a_text_message(self):
        self.stop_setup()
        for name, payload in (("no session", {"last_assistant_message": "QUESTION: Push?"}),
                              ("no message", {"session_id": "s1"}),
                              ("non-text message", {"session_id": "s1", "last_assistant_message": ["QUESTION: Push?"]})):
            with self.subTest(name):
                p = self.hook("stop", dict(payload, cwd=str(self.repo)))
                self.assertEqual(p.returncode, 0, p.stderr)
                self.assertEqual(self.spool_lines(), [])
                self.assertFalse((self.state / "hook-errors.log").exists())

    def test_stop_needs_stop_hook_to_be_exactly_true(self):
        self.stop_setup(enabled=False)
        for name, cfg in (("no settings file", None), ("absent", {"asks": {}}),
                          ("string", {"asks": {"stop_hook": "yes"}}), ("not a dict", {"asks": True})):
            with self.subTest(name):
                settings = self.state / "settings.json"
                settings.unlink(missing_ok=True)
                if cfg is not None:
                    settings.write_text(json.dumps(cfg))
                p = self.stop_hook("QUESTION: Push the branch?")
                self.assertEqual(p.returncode, 0, p.stderr)
                self.assertEqual(self.spool_lines(), [])
                self.assertFalse((self.state / "hook-errors.log").exists())

    def test_end_event_files_nothing(self):
        self.stop_setup()
        self.hook("end", {"session_id": "s1", "cwd": str(self.repo),
                          "last_assistant_message": "QUESTION: Push the branch?"})
        self.assertEqual(self.spool_lines(), [])

    def test_stop_skips_logs_that_cannot_be_read(self):
        (tid,) = self.stop_setup()
        good = locate.resolve(self.repo)
        unfetched = locate.QuestsRef("example/unfetched", "same", "file:///nowhere", "quests")
        broken = locate.QuestsRef("example/broken", "same", "file:///nowhere", "quests")
        real = sync.read_local

        def read(ref, *args):
            if ref.key == broken.key:
                raise ValueError("bad ticket")
            return real(ref, *args)

        data = {"session_id": "s1", "last_assistant_message": "QUESTION: Push the branch?"}
        with mock.patch.object(locate, "configured_refs", return_value=[unfetched, broken, good]), \
                mock.patch.object(sync, "read_local", read):
            hooks.stop(data)
        self.assertEqual(asks.open_asks(self.local(tid))[0].question, "Push the branch?")

    def test_stop_ask_failure_fails_open_and_logs(self):
        self.stop_setup()
        with mock.patch.object(hooks, "stop", side_effect=AttributeError("boom")), \
                mock.patch.object(sys, "stdin", io.StringIO(json.dumps({"event": 1}))):
            self.assertEqual(hooks.main(["stop"]), 0)
        self.assertIn("stop ask", (self.state / "hook-errors.log").read_text())


class SkillTest(unittest.TestCase):
    def test_skill_frontmatter(self):
        path = ROOT / "skills" / "log" / "SKILL.md"
        text = path.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("---\n"))
        front = text.split("\n---\n", 1)[0].splitlines()[1:]
        fields = dict(line.split(": ", 1) for line in front if ": " in line)
        self.assertEqual(fields.get("name"), "log")
        self.assertTrue(fields.get("description", "").strip())
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        for body in (text, readme):
            self.assertNotIn("\u2014", body)
            self.assertNotIn("\u2013", body)
            self.assertNotIn("/Users/", body)


if __name__ == "__main__":
    unittest.main()
