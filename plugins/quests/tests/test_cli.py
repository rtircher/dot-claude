import contextlib
import io
import json
import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from quests import asks, cli, locate, store, sync

from tests import gitfixture as gf

BIN = Path(__file__).resolve().parents[1] / "bin" / "quest"


class CliTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        ctx = gf.isolated(self.tmp)
        self.state = ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)
        for k in ("QUESTS_SESSION_ID", "CLAUDE_CODE_SESSION_ID", "QUESTS_SESSION_LABEL",
                  "QUESTS_WHERE", "CLAUDE_CODE_REMOTE"):
            os.environ.pop(k, None)
        self.origin = gf.make_remote(self.tmp, "origin.git", branch=None)
        self.repo = gf.make_code_repo(self.tmp, self.origin)

    def run_cli(self, *argv, cwd=None):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(list(argv), cwd=cwd or self.repo)
        return code, out.getvalue(), err.getvalue()

    def init_same(self):
        code, out, err = self.run_cli("init", "--mode", "same")
        self.assertEqual(code, 0, out + err)

    def test_no_quests_exit_2_with_hint(self):
        code, out, _ = self.run_cli("log")
        self.assertEqual(code, 2)
        self.assertIn("No quest log for this repo. Run: quest init --mode same|external [--url URL]", out)

    def test_sync_bypasses_fresh_negative_cache(self):
        self.assertEqual(self.run_cli("log")[0], 2)
        self.assertTrue((self.state / "negative.json").exists())
        seed = self.tmp / "seed"
        gf.git(self.tmp, "init", "-q", str(seed))
        gf.git(seed, "checkout", "-q", "--orphan", gf.BRANCH)
        (seed / "board.json").write_text('{"code_repo": "example/repo"}\n', encoding="utf-8")
        gf.git(seed, "add", "-A")
        gf.git(seed, "commit", "-q", "-m", "quests: init")
        gf.git(seed, "push", "-q", str(self.origin), f"{gf.BRANCH}:refs/heads/{gf.BRANCH}")
        self.assertEqual(self.run_cli("log")[0], 2)
        code, out, err = self.run_cli("sync")
        self.assertNotEqual(code, 2, out + err)
        self.assertEqual(self.run_cli("log")[0], 0)

    def test_repo_flag_addresses_another_log_from_any_directory(self):
        self.init_same()
        origin_b = gf.make_remote(self.tmp, "repob.git", branch=None)
        repo_b = gf.make_code_repo(self.tmp, origin_b, "codeb")
        self.assertEqual(self.run_cli("init", "--mode", "same", cwd=repo_b)[0], 0)
        plain = self.tmp / "plain"
        plain.mkdir()
        for i, cwd in enumerate((self.repo, plain)):
            title = f"Set up backups {i}"
            code, out, err = self.run_cli("add", title, "--repo", "repob", "--session", "s1", cwd=cwd)
            self.assertEqual(code, 0, out + err)
            data = json.loads(self.run_cli("log", "--json", "--next-limit", "100", cwd=repo_b)[1])
            self.assertIn(title, [q["title"] for q in data["next"]])
        data = json.loads(self.run_cli("log", "--json")[1])
        self.assertEqual(data["next"], [])

    def test_main_subcommands_honour_repo_before_and_after_them(self):
        self.init_same()
        origin_b = gf.make_remote(self.tmp, "repob.git", branch=None)
        repo_b = gf.make_code_repo(self.tmp, origin_b, "codeb")
        self.assertEqual(self.run_cli("init", "--mode", "same", cwd=repo_b)[0], 0)
        for i, argv in enumerate((("main", "--repo", "repob", "add", "Goal 0"),
                                  ("main", "add", "Goal 1", "--repo", "repob"))):
            code, out, err = self.run_cli(*argv)
            self.assertEqual(code, 0, out + err)
            goals = json.loads(self.run_cli("main", "list", "--json", cwd=repo_b)[1])
            self.assertIn(f"Goal {i}", [g["title"] for g in goals])
        self.assertEqual(json.loads(self.run_cli("main", "list", "--json")[1]), [])
        code, out, _ = self.run_cli("main", "--repo", "repob", "list", "--json")
        self.assertEqual(sorted(g["title"] for g in json.loads(out)), ["Goal 0", "Goal 1"])

    def test_common_flags_before_a_main_subcommand_are_kept(self):
        args = cli._parser().parse_args(["main", "--session", "s9", "--json", "add", "Goal"])
        self.assertEqual((args.session, args.as_json, args.repo), ("s9", True, None))
        args = cli._parser().parse_args(["main", "add", "Goal"])
        self.assertEqual((args.session, args.as_json, args.repo), (None, False, None))

    def test_unknown_repo_key_exits_2_and_lists_keys(self):
        self.init_same()
        key = json.loads((self.state / "config.json").read_text()).popitem()[0]
        code, out, _ = self.run_cli("log", "--repo", "nope")
        self.assertEqual(code, 2)
        self.assertIn(f"quest: unknown repo key: nope; configured: {key}", out)
        code, out, _ = self.run_cli("log", "--repo", "")  # empty is a key, not "the current repo"
        self.assertEqual(code, 2)
        self.assertIn("unknown repo key: ", out)

    def test_unknown_repo_key_with_no_configured_keys(self):
        code, out, _ = self.run_cli("log", "--repo", "nope")
        self.assertEqual((code, out.strip()), (2, "quest: unknown repo key: nope; configured: none"))

    def test_repo_flag_is_rejected_for_init_and_migrate(self):
        for cmd in (("init", "--mode", "same"), ("migrate",)):
            code, _, err = self.run_cli(*cmd, "--repo", "repob")
            self.assertEqual(code, 1)
            self.assertIn("--repo does not apply to init or migrate", err)

    def _remote_in_subdir(self):
        sub = self.tmp / "elsewhere"
        sub.mkdir()
        return gf.make_remote(sub, "origin.git", branch=None)

    def test_ambiguous_alias_names_the_matches(self):
        self.init_same()
        other = self._remote_in_subdir()
        repo_c = gf.make_code_repo(self.tmp, other, "codec")
        self.assertEqual(self.run_cli("init", "--mode", "same", cwd=repo_c)[0], 0)
        code, out, _ = self.run_cli("log", "--repo", "origin")
        self.assertEqual(code, 2)
        self.assertIn("quest: ambiguous repo key: origin; matches: ", out)

    def test_outside_git_exit_2(self):
        plain = self.tmp / "plain"
        plain.mkdir()
        code, out, err = self.run_cli("log", cwd=plain)
        self.assertEqual(code, 2)
        self.assertNotIn("Traceback", out + err)

    def test_init_same_then_add_and_log_json(self):
        self.init_same()
        code, out, _ = self.run_cli("main", "add", "Example goal")
        self.assertEqual(code, 0)
        code, _, _ = self.run_cli("add", "Set up backups", "--session", "s1")
        self.assertEqual(code, 0)
        code, out, _ = self.run_cli("log", "--json")
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertEqual(set(data), {"repo", "synced", "goals", "sessions", "next", "next_more", "stale"})
        self.assertTrue(data["synced"])
        self.assertEqual(data["goals"][0]["title"], "Example goal")
        self.assertEqual(data["next"][0]["title"], "Set up backups")
        self.assertEqual(data["repo"], data["repo"] or "")

    def test_log_next_limit(self):
        self.init_same()
        for i in range(7):
            self.run_cli("add", f"Example task {i}", "--session", "s1")
        data = json.loads(self.run_cli("log", "--json")[1])
        self.assertEqual((len(data["next"]), data["next_more"]), (5, 2))
        data = json.loads(self.run_cli("log", "--json", "--next-limit", "100")[1])
        self.assertEqual((len(data["next"]), data["next_more"]), (7, 0))

    def test_html_writes_file_and_prints_path(self):
        self.init_same()
        self.run_cli("main", "add", "Example goal")
        self.run_cli("add", "Set up backups", "--session", "s1")
        out_path = self.tmp / "out" / "quests.html"
        code, out, _ = self.run_cli("html", "--out", str(out_path), "--json")
        self.assertEqual(code, 0, out)
        self.assertEqual(json.loads(out)["path"], str(out_path))
        self.assertIn("Set up backups", out_path.read_text(encoding="utf-8"))
        code, out, _ = self.run_cli("html")
        self.assertEqual(code, 0)
        default = Path(out.strip())
        self.assertTrue(default.exists())
        self.assertEqual(default.parent.name, "html")

    def test_add_prints_id_and_text_summary(self):
        self.init_same()
        code, out, _ = self.run_cli("add", "Title: with \"quotes\" and --- dashes")
        self.assertEqual(code, 0)
        tid = out.strip().split()[0]
        code, out, _ = self.run_cli("show", tid)
        self.assertIn("with \"quotes\" and ---", out)
        code, out, _ = self.run_cli("next")
        self.assertIn(tid, out)

    def test_init_refuses_foreign_branch(self):
        seed = self.tmp / "seed"
        gf.git(self.tmp, "init", "-q", str(seed))
        (seed / "x.txt").write_text("unrelated\n")
        gf.git(seed, "add", "-A")
        gf.git(seed, "commit", "-q", "-m", "unrelated")
        gf.git(seed, "push", "-q", str(self.origin), "HEAD:refs/heads/claude/quests")
        tip = gf.git(self.origin, "rev-parse", "claude/quests").stdout
        code, out, err = self.run_cli("init", "--mode", "same")
        self.assertEqual(code, 4)
        self.assertIn("exists and is not a quest log; nothing changed", out + err)
        self.assertEqual(gf.git(self.origin, "rev-parse", "claude/quests").stdout, tip)

    def test_init_adopts_existing_quests(self):
        seed = self.tmp / "seed"
        gf.git(self.tmp, "init", "-q", str(seed))
        gf.git(seed, "checkout", "-q", "--orphan", "b")
        (seed / "board.json").write_text('{"schema": 1, "code_repo": "x"}\n')
        gf.git(seed, "add", "-A")
        gf.git(seed, "commit", "-q", "-m", "quests: init")
        gf.git(seed, "push", "-q", str(self.origin), "b:refs/heads/claude/quests")
        tip = gf.git(self.origin, "rev-parse", "claude/quests").stdout
        self.init_same()
        self.assertEqual(gf.git(self.origin, "rev-parse", "claude/quests").stdout, tip)
        self.assertEqual(self.run_cli("log")[0], 0)

    def test_init_does_not_touch_code_repo(self):
        before = gf.git(self.repo, "status", "--porcelain").stdout
        head = gf.git(self.repo, "rev-parse", "HEAD").stdout
        branch = gf.git(self.repo, "branch", "--show-current").stdout
        self.init_same()
        self.assertEqual(gf.git(self.repo, "status", "--porcelain").stdout, before)
        self.assertEqual(gf.git(self.repo, "rev-parse", "HEAD").stdout, head)
        self.assertEqual(gf.git(self.repo, "branch", "--show-current").stdout, branch)

    def test_init_same_without_origin_uses_local_repo(self):
        repo = gf.make_code_repo(self.tmp, None, name="solo")
        code, out, err = self.run_cli("init", "--mode", "same", cwd=repo)
        self.assertEqual(code, 0, out + err)
        gf.git(repo, "rev-parse", "--verify", "refs/heads/claude/quests")
        self.assertEqual(self.run_cli("log", cwd=repo)[0], 0)

    def test_init_external_writes_config_and_branch_name(self):
        ext = gf.make_remote(self.tmp, "ext.git", branch=None)
        gf.git(self.repo, "remote", "set-url", "origin", "git@github.com:example/repo.git")
        code, out, err = self.run_cli("init", "--mode", "external", "--url", str(ext))
        self.assertEqual(code, 0, out + err)
        cfg = json.loads((self.state / "config.json").read_text())
        entry = cfg["github.com/example/repo"]
        self.assertEqual(entry["mode"], "external")
        self.assertEqual(entry["url"], str(ext))
        self.assertEqual(entry["branch"], "quests/github-com-example-repo")
        gf.git(ext, "rev-parse", "--verify", "quests/github-com-example-repo")

    def test_take_refused_when_owned(self):
        self.init_same()
        _, out, _ = self.run_cli("add", "Set up backups")
        tid = out.strip().split()[0]
        os.environ["QUESTS_SESSION_LABEL"] = "alpha"
        self.assertEqual(self.run_cli("take", tid, "--session", "s-alpha")[0], 0)
        os.environ["QUESTS_SESSION_LABEL"] = "beta"
        code, out, err = self.run_cli("take", tid, "--session", "s-beta")
        self.assertEqual(code, 3)
        self.assertIn("alpha", out + err)
        # same session may re-claim
        os.environ["QUESTS_SESSION_LABEL"] = "alpha"
        self.assertEqual(self.run_cli("take", tid, "--session", "s-alpha")[0], 0)

    def test_take_takes_over_stale_owner(self):
        self.init_same()
        _, out, _ = self.run_cli("add", "Set up backups")
        tid = out.strip().split()[0]
        sdir = self.state / "sessions"
        sdir.mkdir(parents=True)
        from quests import locate
        rk = locate.repo_key(self.repo)
        os.environ["QUESTS_SESSION_LABEL"] = "alpha"
        self.run_cli("take", tid, "--session", "s-alpha")
        (sdir / "s-alpha.json").write_text(json.dumps(
            {"session": "s-alpha", "label": "alpha", "where": "local", "repo_key": rk,
             "state": "ended", "last_seen": "2026-01-01T00:00:00Z"}))
        os.environ["QUESTS_SESSION_LABEL"] = "beta"
        code, out, err = self.run_cli("take", tid, "--session", "s-beta")
        self.assertEqual(code, 0, out + err)
        code, out, _ = self.run_cli("show", tid)
        self.assertIn("taken over from alpha", out)

    def test_take_through_repo_sees_the_heartbeat_of_a_session_started_elsewhere(self):
        self.init_same()
        origin_b = gf.make_remote(self.tmp, "repob.git", branch=None)
        repo_b = gf.make_code_repo(self.tmp, origin_b, "codeb")
        self.assertEqual(self.run_cli("init", "--mode", "same", cwd=repo_b)[0], 0)
        tid = json.loads(self.run_cli("add", "Set up backups", "--json", cwd=repo_b)[1])["id"]
        os.environ["QUESTS_SESSION_LABEL"] = "alpha"
        self.assertEqual(self.run_cli("take", tid, "--session", "s-alpha", cwd=repo_b)[0], 0)
        sdir = self.state / "sessions"
        sdir.mkdir(parents=True)
        (sdir / "s-alpha.json").write_text(json.dumps(  # started in the first repo, ended since
            {"session": "s-alpha", "label": "alpha", "where": "local", "repo_key": locate.repo_key(self.repo),
             "state": "ended", "last_seen": "2026-01-01T00:00:00Z"}))
        box, _ = self.inbox()
        self.assertEqual([x["id"] for x in box["stale"]], [tid])
        code, out, err = self.run_cli("take", tid, "--session", "s-beta", "--repo", "repob")
        self.assertEqual(code, 0, out + err)
        self.assertIn("taken over from alpha", self.run_cli("show", tid, "--repo", "repob")[1])

    def test_take_takes_over_dead_owners_blocked_ticket(self):
        self.init_same()
        _, out, _ = self.run_cli("add", "Set up backups")
        tid = out.strip().split()[0]
        from quests import locate
        rk = locate.repo_key(self.repo)
        os.environ["QUESTS_SESSION_LABEL"] = "alpha"
        self.run_cli("take", tid, "--session", "s-alpha")
        self.assertEqual(self.run_cli("status", tid, "blocked", "--session", "s-alpha")[0], 0)
        sdir = self.state / "sessions"
        sdir.mkdir(parents=True)
        (sdir / "s-alpha.json").write_text(json.dumps(
            {"session": "s-alpha", "label": "alpha", "where": "local", "repo_key": rk,
             "state": "ended", "last_seen": "2026-01-01T00:00:00Z"}))
        os.environ["QUESTS_SESSION_LABEL"] = "beta"
        code, out, err = self.run_cli("take", tid, "--session", "s-beta")
        self.assertEqual(code, 0, out + err)
        self.assertIn("taken over from alpha", self.run_cli("show", tid)[1])

    def test_only_claims_exit_3_from_replayed_warnings(self):
        from unittest import mock
        self.init_same()
        _, out, _ = self.run_cli("add", "Set up backups")
        tid = out.strip().split()[0]
        replay = ["claim on t999 by s-other lost to alpha"]
        real = cli.sync.submit

        def fake(ref, op):
            res = real(ref, op)
            res.warnings = list(res.warnings) + replay
            return res

        with mock.patch.object(cli.sync, "submit", fake):
            self.assertEqual(self.run_cli("note", tid, "hello", "--session", "s1")[0], 0)
            self.assertEqual(self.run_cli("take", tid, "--session", "s1")[0], 0)
            fake2 = lambda ref, op: type("R", (), {"synced": True, "warnings": [
                f"claim on {tid} by s2 lost to alpha"]})()
        with mock.patch.object(cli.sync, "submit", fake2):
            self.assertEqual(self.run_cli("take", tid, "--session", "s2")[0], 3)

    def test_take_without_session_exits_1(self):
        self.init_same()
        _, out, _ = self.run_cli("add", "Set up backups")
        code, out, err = self.run_cli("take", out.strip().split()[0])
        self.assertEqual(code, 1)
        self.assertNotIn("Traceback", out + err)

    def test_session_from_env(self):
        self.init_same()
        _, out, _ = self.run_cli("add", "Set up backups")
        tid = out.strip().split()[0]
        os.environ["CLAUDE_CODE_SESSION_ID"] = "abcdef123456"
        self.assertEqual(self.run_cli("take", tid)[0], 0)
        _, out, _ = self.run_cli("show", tid, "--json")
        self.assertEqual(json.loads(out)["owner"]["label"], "abcdef12")

    def test_add_side_quest_with_parent(self):
        self.init_same()
        _, out, _ = self.run_cli("add", "Parent work")
        parent = out.strip().split()[0]
        _, out, _ = self.run_cli("add", "Side quest", "--parent", parent)
        child = out.strip().split()[0]
        os.environ["QUESTS_SESSION_LABEL"] = "alpha"
        self.run_cli("take", child, "--session", "s1")
        _, out, _ = self.run_cli("log", "--json", "--session", "s1")
        chain = json.loads(out)["sessions"][0]["chain"]
        self.assertEqual([c["title"] for c in chain], ["Parent work", "Side quest"])

    def test_show_json_says_whether_a_quest_is_ready_to_take(self):
        self.init_same()
        _, out, _ = self.run_cli("add", "Set up backups")
        tid = out.strip().split()[0]

        def ready():
            return json.loads(self.run_cli("show", tid, "--json")[1])["ready"]

        self.assertIs(ready(), True)
        self.run_cli("take", tid, "--session", "s1")
        self.assertIs(ready(), False)
        self.run_cli("drop", tid, "--session", "s1")
        self.run_cli("status", tid, "blocked")
        self.assertIs(ready(), False)

    def test_status_note_link_drop(self):
        self.init_same()
        _, out, _ = self.run_cli("add", "Set up backups")
        tid = out.strip().split()[0]
        self.assertEqual(self.run_cli("note", tid, "line one\nline two")[0], 0)
        self.assertEqual(self.run_cli("link", tid, "https://example.com/x")[0], 0)
        self.assertEqual(self.run_cli("status", tid, "blocked")[0], 0)
        self.assertEqual(self.run_cli("status", tid, "bogus")[0], 1)
        _, out, _ = self.run_cli("show", tid, "--json")
        d = json.loads(out)
        self.assertEqual(d["status"], "blocked")
        self.assertIn("https://example.com/x", d["links"])
        self.assertTrue(any("line one / line two" in e["text"] for e in d["log"]))
        os.environ["QUESTS_SESSION_LABEL"] = "alpha"
        self.run_cli("take", tid, "--session", "s1")
        self.assertEqual(self.run_cli("drop", tid)[0], 0)
        _, out, _ = self.run_cli("show", tid, "--json")
        self.assertEqual(json.loads(out)["status"], "todo")
        self.assertIsNone(json.loads(out)["owner"])

    def test_main_list_and_sync(self):
        self.init_same()
        self.run_cli("main", "add", "Example goal", "--link", "https://example.com/g")
        code, out, _ = self.run_cli("main", "list", "--json")
        self.assertEqual(json.loads(out)[0]["title"], "Example goal")
        self.assertEqual(self.run_cli("sync")[0], 0)

    def test_main_list_marks_finished_goals(self):
        self.init_same()
        self.run_cli("main", "add", "Shipped goal")
        self.run_cli("main", "add", "Open goal")
        goals = json.loads(self.run_cli("main", "list", "--json")[1])
        tid = self.run_cli("add", "Only quest", "--main", goals[0]["id"], "--json")[1]
        self.run_cli("done", json.loads(tid)["id"])
        goals = json.loads(self.run_cli("main", "list", "--json")[1])
        self.assertEqual([g["finished"] for g in goals], [True, False])
        lines = self.run_cli("main", "list")[1].splitlines()
        self.assertEqual([l.endswith("(finished)") for l in lines], [True, False])

    def test_main_list_marks_main_quests_with_only_dropped_quests_retired(self):
        self.init_same()
        gid = json.loads(self.run_cli("main", "add", "Old NAS", "--json")[1])["id"]
        (tid,) = self.add_ids("Replace disk", main=gid)
        self.run_cli("status", tid, "dropped")
        self.assertEqual(self.run_cli("main", "list")[1].strip(), f"{gid}  Old NAS: 0/0 (retired)")
        self.assertNotIn("Old NAS", self.run_cli("log")[1])

    def test_retitle_quest_and_main_quest(self):
        self.init_same()
        gid = json.loads(self.run_cli("main", "add", "Old goal", "--json")[1])["id"]
        tid = json.loads(self.run_cli("add", "Old quest", "--json")[1])["id"]
        code, out, _ = self.run_cli("retitle", tid, "  New\nquest  ", "--json")
        self.assertEqual((code, json.loads(out)), (0, {"id": tid, "title": "New quest", "synced": True}))
        self.assertEqual(json.loads(self.run_cli("show", tid, "--json")[1])["title"], "New quest")
        code, out, _ = self.run_cli("main", "retitle", gid, "New goal")
        self.assertEqual((code, out.strip()), (0, f"Retitled {gid}: New goal"))
        self.assertEqual(json.loads(self.run_cli("main", "list", "--json")[1])[0]["title"], "New goal")

    def test_retitle_refusals(self):
        self.init_same()
        gid = json.loads(self.run_cli("main", "add", "Goal", "--json")[1])["id"]
        tid = json.loads(self.run_cli("add", "Quest", "--json")[1])["id"]
        for argv, code, msg in (
                (("retitle", "t-nope", "X"), 2, "no such quest: t-nope"),
                (("main", "retitle", "g-nope", "X"), 2, "no such main quest: g-nope"),
                (("retitle", tid, " \n "), 1, "empty"),
                (("main", "retitle", gid, ""), 1, "empty")):
            c, out, err = self.run_cli(*argv)
            self.assertEqual(c, code, argv)
            self.assertIn(msg, out + err)
        self.assertEqual(json.loads(self.run_cli("show", tid, "--json")[1])["title"], "Quest")

    def test_side_files_under_current_quest(self):
        self.init_same()
        self.run_cli("main", "add", "Example main quest")
        main_id = json.loads(self.run_cli("main", "list", "--json")[1])[0]["id"]
        _, out, _ = self.run_cli("add", "Parent work", "--main", main_id)
        parent = out.strip().split()[0]
        os.environ["QUESTS_SESSION_LABEL"] = "alpha"
        self.assertEqual(self.run_cli("take", parent, "--session", "s1")[0], 0)
        code, out, err = self.run_cli("side", "Side quest", "--link", "https://example.com/s", "--session", "s1")
        self.assertEqual(code, 0, out + err)
        child = out.strip().split()[0]
        d = json.loads(self.run_cli("show", child, "--json")[1])
        self.assertEqual((d["parent"], d["goal"], d["status"]), (parent, main_id, "todo"))
        self.assertEqual(d["links"], ["https://example.com/s"])
        # the newest take wins, like the chain in the log
        self.run_cli("take", child, "--session", "s1")
        _, out, _ = self.run_cli("side", "Deeper", "--session", "s1", "--json")
        self.assertEqual(json.loads(out)["parent"], child)

    def test_side_without_current_quest_exits_2(self):
        self.init_same()
        code, out, err = self.run_cli("side", "Orphan", "--session", "s1")
        self.assertEqual(code, 2)
        self.assertIn("quest add", out + err)
        self.assertNotIn("Traceback", out + err)
        _, out, _ = self.run_cli("add", "Mine")
        self.run_cli("take", out.strip().split()[0], "--session", "s-other")
        self.assertEqual(self.run_cli("side", "Orphan", "--session", "s1")[0], 2)
        self.assertEqual(self.run_cli("side", "Orphan")[0], 2)  # no session at all

    def test_done_sets_status_and_points_back_to_parent(self):
        self.init_same()
        _, out, _ = self.run_cli("add", "Parent work")
        parent = out.strip().split()[0]
        os.environ["QUESTS_SESSION_LABEL"] = "alpha"
        self.run_cli("take", parent, "--session", "s1")
        _, out, _ = self.run_cli("side", "Side quest", "--session", "s1")
        child = out.strip().split()[0]
        self.run_cli("take", child, "--session", "s1")
        code, out, _ = self.run_cli("done", child, "--session", "s1")
        self.assertEqual(code, 0)
        self.assertIn(f"Back to: {parent} Parent work  (run: quest take {parent})", out)
        self.assertEqual(json.loads(self.run_cli("show", child, "--json")[1])["status"], "done")
        code, out, _ = self.run_cli("done", child, "--json")
        self.assertEqual(json.loads(out)["back_to"], {"id": parent, "title": "Parent work"})
        code, out, _ = self.run_cli("done", parent, "--session", "s1")
        self.assertEqual(code, 0)
        self.assertNotIn("Back to", out)
        code, out, _ = self.run_cli("done", child)
        self.assertNotIn("Back to", out)  # parent is done now

    def test_done_and_status_with_unknown_id_exit_2(self):
        self.init_same()
        for argv in (("done", "t-nope"), ("status", "t-nope", "done")):
            code, out, err = self.run_cli(*argv)
            self.assertEqual(code, 2)
            self.assertIn("no such quest: t-nope", out + err)

    def test_status_still_accepts_all_statuses(self):
        self.init_same()
        _, out, _ = self.run_cli("add", "Set up backups")
        tid = out.strip().split()[0]
        for st in ("todo", "in_progress", "blocked", "done", "dropped"):
            self.assertEqual(self.run_cli("status", tid, st)[0], 0)

    def test_unsynced_line_when_remote_unreachable(self):
        self.init_same()
        self.run_cli("sync")
        cfg = json.loads((self.state / "config.json").read_text())
        for v in cfg.values():
            v["url"] = str(self.tmp / "gone.git")
        (self.state / "config.json").write_text(json.dumps(cfg))
        code, out, _ = self.run_cli("add", "Offline task")
        self.assertEqual(code, 0)
        self.assertIn("(unsynced: will push on next sync)", out)

    def test_no_checkout_yet_prints_unsynced_exit_0(self):
        self.init_same()
        import shutil
        shutil.rmtree(self.state / "checkouts", ignore_errors=True)
        cfg = json.loads((self.state / "config.json").read_text())
        for v in cfg.values():
            v["url"] = str(self.tmp / "gone.git")
        (self.state / "config.json").write_text(json.dumps(cfg))
        code, out, _ = self.run_cli("log")
        self.assertEqual(code, 0)
        self.assertIn("(unsynced, not fetched yet)", out)

    def add_ids(self, *titles, main=None):
        ids = []
        for t in titles:
            extra = ["--main", main] if main else []
            ids.append(json.loads(self.run_cli("add", t, "--session", "s1", "--json", *extra)[1])["id"])
        return ids

    def next_ids(self):
        return [n["id"] for n in json.loads(self.run_cli("log", "--json", "--next-limit", "50")[1])["next"]]

    def test_move_ticket_and_confirmation(self):
        self.init_same()
        gid = json.loads(self.run_cli("main", "add", "Camera work", "--json")[1])["id"]
        a, b, c = self.add_ids("Task a", "Task b", "Task c", main=gid)
        # Tickets made in one second tie on creation time, so fix the order explicitly first.
        for tid in (c, b):
            self.assertEqual(self.run_cli("move", tid, "--top")[0], 0)
        code, out, err = self.run_cli("move", a, "--top")
        self.assertEqual(code, 0, out + err)
        self.assertEqual(out.strip(), f"Moved {a} to #1 in Camera work")
        self.assertEqual(self.next_ids(), [a, b, c])
        self.assertEqual(self.run_cli("move", a, "--down")[0], 0)
        self.assertEqual(self.next_ids(), [b, a, c])
        self.assertEqual(self.run_cli("move", b, "--after", c)[0], 0)
        self.assertEqual(self.next_ids(), [a, c, b])
        self.assertEqual(self.run_cli("move", b, "--before", a)[0], 0)
        self.assertEqual(self.run_cli("move", c, "--bottom")[0], 0)
        self.assertEqual(self.next_ids(), [b, a, c])
        code, out, _ = self.run_cli("move", c, "--up", "--json")
        self.assertEqual(json.loads(out), {"id": c, "position": 2, "synced": True})

    def test_move_that_changes_nothing_says_so(self):
        self.init_same()
        gid = json.loads(self.run_cli("main", "add", "Camera work", "--json")[1])["id"]
        a, b = self.add_ids("Task a", "Task b", main=gid)
        for tid in (b, a):
            self.assertEqual(self.run_cli("move", tid, "--top")[0], 0)
        code, out, _ = self.run_cli("move", a, "--up")
        self.assertEqual((code, out.strip()), (0, f"{a} is already #1 in Camera work"))
        code, out, _ = self.run_cli("main", "move", gid, "--top")
        self.assertEqual((code, out.strip()), (0, "Main quest Camera work is already #1"))

    def test_move_ticket_without_main_quest_names_the_group(self):
        self.init_same()
        a, b = self.add_ids("Task a", "Task b")
        self.assertEqual(self.run_cli("move", a, "--top")[0], 0)  # creation times can tie
        out = self.run_cli("move", b, "--top")[1]
        self.assertEqual(out.strip(), f"Moved {b} to #1 in quests with no main quest")

    def test_move_errors(self):
        self.init_same()
        gid = json.loads(self.run_cli("main", "add", "Goal", "--json")[1])["id"]
        (a,) = self.add_ids("Task a", main=gid)
        (loose,) = self.add_ids("Loose task")
        code, out, _ = self.run_cli("move", "t-nope", "--top")
        self.assertEqual((code, out.strip()), (2, "quest: no such quest: t-nope"))
        self.assertEqual(self.run_cli("move", a, "--before", "t-nope")[0], 2)
        code, out, err = self.run_cli("move", a, "--before", loose)
        self.assertEqual(code, 1)
        self.assertIn("different main quest", out + err)
        self.assertEqual(self.run_cli("move", a)[0], 1)  # a position flag is required
        self.assertEqual(self.run_cli("move", a, "--top", "--bottom")[0], 1)
        code, out, _ = self.run_cli("main", "move", "g-nope", "--top")
        self.assertEqual((code, out.strip()), (2, "quest: no such main quest: g-nope"))

    def test_move_to_another_main_quest_takes_sub_quests_along(self):
        self.init_same()
        g1, g2 = (json.loads(self.run_cli("main", "add", t, "--json")[1])["id"] for t in ("Old box", "New box"))
        a, other = self.add_ids("Set up backups", "Stays put", main=g1)
        sub = json.loads(self.run_cli("add", "Pick a target", "--parent", a, "--json")[1])["id"]
        grand = json.loads(self.run_cli("add", "Price disks", "--parent", sub, "--json")[1])["id"]
        code, out, err = self.run_cli("move", a, "--main", g2, "--json")
        self.assertEqual((code, json.loads(out)), (0, {"id": a, "main": g2, "moved": [a, sub, grand],
                                                      "synced": True}), err)
        goal_of = lambda tid: json.loads(self.run_cli("show", tid, "--json")[1])["goal"]
        self.assertEqual([goal_of(t) for t in (a, sub, grand, other)], [g2, g2, g2, g1])
        out = self.run_cli("move", sub, "--main", g1)[1]
        self.assertEqual(out.strip(), f"Moved {sub} and 1 sub-quest to Old box")
        out = self.run_cli("move", a, "--main", g2)[1]  # a is already there; only its sub-quests move
        self.assertEqual(out.strip(), f"Moved 2 sub-quests of {a} to New box")
        code, out, _ = self.run_cli("move", sub, "--main", g2, "--json")
        self.assertEqual(json.loads(out), {"id": sub, "main": g2, "moved": [], "synced": True})
        self.assertEqual(self.run_cli("move", grand, "--main", g2)[1].strip(), f"{grand} is already in New box")

    def test_move_to_another_main_quest_errors(self):
        self.init_same()
        gid = json.loads(self.run_cli("main", "add", "Goal", "--json")[1])["id"]
        (a,) = self.add_ids("Task a", main=gid)
        code, out, _ = self.run_cli("move", a, "--main", "g-nope")
        self.assertEqual((code, out.strip()), (2, "quest: no such main quest: g-nope"))
        code, out, _ = self.run_cli("move", "t-nope", "--main", gid)
        self.assertEqual((code, out.strip()), (2, "quest: no such quest: t-nope"))
        self.assertEqual(self.run_cli("move", a, "--main", gid, "--top")[0], 1)
        self.assertEqual(self.run_cli("main", "move", gid, "--main", gid)[0], 1)

    def test_main_move(self):
        self.init_same()
        g1, g2, g3 = (json.loads(self.run_cli("main", "add", t, "--json")[1])["id"]
                      for t in ("One", "Two", "Three"))
        (t1,) = self.add_ids("In one", main=g1)
        (t3,) = self.add_ids("In three", main=g3)
        code, out, _ = self.run_cli("main", "move", g3, "--top")
        self.assertEqual((code, out.strip()), (0, "Moved main quest Three to #1"))
        self.assertEqual(self.next_ids(), [t3, t1])
        goals = json.loads(self.run_cli("main", "list", "--json")[1])
        self.assertEqual([g["id"] for g in goals], [g3, g1, g2])
        code, out, _ = self.run_cli("main", "move", g3, "--after", g1, "--json")
        self.assertEqual(json.loads(out), {"id": g3, "position": 2, "synced": True})

    def reject_pushes(self):
        hook = self.origin / "hooks" / "pre-receive"
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o755)

    def test_move_survives_a_rejected_push_like_done(self):
        self.init_same()
        a, b, c = self.add_ids("Task a", "Task b", "Task c")
        for tid in (c, b):  # creation times can tie, so fix the order first
            self.assertEqual(self.run_cli("move", tid, "--top")[0], 0)
        self.reject_pushes()
        code, out, _ = self.run_cli("done", a)
        self.assertEqual(code, 0)
        code, out, _ = self.run_cli("move", c, "--top")
        self.assertEqual(code, 0, out)
        self.assertIn(f"Moved {c} to #1", out)
        self.assertIn("(unsynced: will push on next sync)", out)

    def test_move_rejection_with_json_emits_an_error_document(self):
        self.init_same()
        gid = json.loads(self.run_cli("main", "add", "Goal", "--json")[1])["id"]
        (a,) = self.add_ids("Task a", main=gid)
        (loose,) = self.add_ids("Loose task")
        code, out, err = self.run_cli("move", a, "--before", loose, "--json")
        self.assertEqual((code, err), (1, ""))  # the refusal is reported once, in the document
        doc = json.loads(out)
        self.assertEqual(doc["id"], a)
        self.assertIn("different main quest", doc["error"])

    def test_log_shows_the_too_new_line_instead_of_unsynced(self):
        self.init_same()
        self.add_ids("Task a")
        self.make_too_new(7)
        self.run_cli("add", "Pending", "--session", "s1")  # refused: stays journaled or is not queued
        msg = store.too_new_message(7)
        code, out, _ = self.run_cli("log")
        self.assertEqual(code, 0)
        self.assertIn(msg, out.splitlines())
        data = json.loads(self.run_cli("log", "--json")[1])
        self.assertEqual(data["format_error"], msg)

    def test_move_refused_on_too_new_log(self):
        self.init_same()
        (a,) = self.add_ids("Task a")
        self.make_too_new()
        code, out, _ = self.run_cli("move", a, "--top")
        self.assertEqual(code, 4)
        self.assertIn("needs a newer quests plugin", out)

    def make_too_new(self, n=store.FORMAT + 1):
        other = self.tmp / "newer"
        gf.git(self.tmp, "clone", "-q", "--branch", gf.BRANCH, str(self.origin), str(other))
        meta = json.loads((other / "board.json").read_text())
        meta["format"] = n
        store.write_meta(other, meta)
        gf.git(other, "add", "-A")
        gf.git(other, "commit", "-q", "-m", "bump format")
        gf.git(other, "push", "-q", "origin", f"HEAD:{gf.BRANCH}")

    def test_too_new_log_reads_but_refuses_writes(self):
        self.init_same()
        tid = json.loads(self.run_cli("add", "Existing task", "--session", "s1", "--json")[1])["id"]
        self.assertEqual(self.run_cli("ask", tid, "Ok?", "--info")[0], 0)
        self.make_too_new(7)
        msg = ("this quest log needs a newer quests plugin (log format 7, this plugin supports "
               f"{store.FORMAT}); update dot-claude")
        self.assertEqual(self.run_cli("log")[0], 0)
        self.assertEqual(self.run_cli("sync")[0], 0)
        for argv in (("add", "New task"), ("main", "add", "Goal"), ("note", tid, "hi"),
                     ("status", tid, "done"), ("ask", tid, "Again?", "--info"), ("answer", tid, "Yes")):
            code, out, err = self.run_cli(*argv, "--session", "s1")
            self.assertEqual(code, 4, (argv, out, err))
            self.assertIn(msg, out)
        self.assertEqual([p for p in (locate.state_dir() / "journal").glob("*.jsonl") if p.stat().st_size], [])
        code, out, _ = self.run_cli("init", "--mode", "same")
        self.assertEqual(code, 4)
        self.assertIn(msg, out)
        self.assertIn("Existing task", self.run_cli("show", tid)[1])

    def test_ask_exits_4_when_the_log_turns_newer_while_submitting(self):
        self.init_same()
        tid = self.quest(status="in_progress")
        newer = sync.SyncResult(False, [], too_new=7, fetched=True)
        with mock.patch.object(sync, "submit_built", return_value=(newer, [], True, True)):
            code, out, _ = self.run_cli("ask", tid, "Ok?", "--info")
        self.assertEqual(code, 4)
        self.assertIn(store.too_new_message(7), out)

    def test_wrapper_is_executable_and_valid(self):
        self.assertTrue(BIN.stat().st_mode & stat.S_IXUSR)
        self.assertIn('quests_cli.py', BIN.read_text())

    def quest(self, title="Set up backups", status=None):
        tid = json.loads(self.run_cli("add", title, "--session", "s1", "--json")[1])["id"]
        if status:
            self.assertEqual(self.run_cli("status", tid, status)[0], 0)
        return tid

    def owned_quest(self):
        tid = self.quest()
        self.assertEqual(self.run_cli("take", tid, "--session", "s1")[0], 0)
        return tid

    def shown(self, tid):
        return json.loads(self.run_cli("show", tid, "--json")[1])

    def test_ask_blocks_and_answer_restores(self):
        self.init_same()
        tid = self.owned_quest()
        code, out, err = self.run_cli("ask", tid, "Push the branch?", "--consent")
        self.assertEqual((code, out.strip()), (0, f"Asked {tid}"), err)
        t = self.shown(tid)
        self.assertEqual(t["status"], "blocked")
        self.assertIn("[ask] from=coordinator prior=in_progress consent=yes :: Push the branch?",
                      [e["text"] for e in t["log"]])
        code, out, _ = self.run_cli("answer", tid, "Yes, push it", "--json")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["restored"], "in_progress")
        t = self.shown(tid)
        self.assertEqual(t["status"], "in_progress")
        self.assertTrue([e for e in t["log"] if e["text"].startswith("[answer] ask=")
                         and e["text"].endswith(" by=coordinator :: Yes, push it")])

    def test_second_ask_replaces_and_answer_restores_first_prior(self):
        self.init_same()
        tid = self.owned_quest()
        self.assertFalse(json.loads(self.run_cli("ask", tid, "First?", "--info", "--json")[1])["replaced"])
        out = self.run_cli("ask", tid, "Second?", "--consent", "--from", "t-ab12c", "--json")[1]
        self.assertTrue(json.loads(out)["replaced"])
        self.assertEqual(self.shown(tid)["status"], "blocked")
        self.run_cli("answer", tid, "Done")
        self.assertEqual(self.shown(tid)["status"], "in_progress")

    def test_answer_without_ask_changes_nothing(self):
        self.init_same()
        tid = self.quest()
        before = self.shown(tid)
        code, out, _ = self.run_cli("answer", tid, "Anything")
        self.assertEqual(code, 3)
        self.assertIn("quest inbox --sync", out)
        self.assertEqual(self.shown(tid), before)
        journal = locate.state_dir() / "journal"
        self.assertEqual([p for p in journal.glob("*.jsonl") if p.stat().st_size], [])

    def test_ask_unknown_id_exits_2(self):
        self.init_same()
        self.quest()
        code, out, _ = self.run_cli("ask", "t-zzzzz", "Ok?", "--info")
        self.assertEqual((code, out.strip()), (2, "quest: no such quest: t-zzzzz"))

    def test_ask_with_empty_question_is_a_usage_error(self):
        self.init_same()
        tid = self.quest()
        code, _, err = self.run_cli("ask", tid, "  ", "--info")
        self.assertEqual((code, err), (1, "quest: question is empty\n"))

    def test_ask_before_first_fetch_exits_1(self):
        self.init_same()
        tid = self.quest()
        shutil.rmtree(sync.checkout_dir(locate.configured_refs()[0]))
        self.origin.rename(self.tmp / "gone.git")
        code, out, _ = self.run_cli("ask", tid, "Ok?", "--info")
        self.assertEqual(code, 1)
        self.assertIn("quest log not fetched yet (remote unreachable); try again when online", out)

    def inbox(self, *flags, cwd=None):
        code, out, err = self.run_cli("inbox", "--json", *flags, cwd=cwd)
        self.assertEqual(code, 0, out + err)
        return json.loads(out), err

    def test_inbox_sees_a_spooled_ask(self):
        self.init_same()
        tid = self.quest(status="in_progress")
        ref = locate.configured_refs()[0]
        t = sync.read_local(ref).tickets[tid]
        sync.spool_append(ref, asks.ask_ops(t, "coordinator", "yes", "Push the branch?",
                                            store.now_iso(), "hook"))
        box, _ = self.inbox()
        self.assertEqual([(a["id"], a["question"], a["consent"]) for a in box["asks"]],
                         [(tid, "Push the branch?", "yes")])

    def age_marker(self, hours=2):
        ref = locate.configured_refs()[0]
        marker = locate.state_dir() / "journal" / f"{locate.slug(ref.key)}.synced"
        old = marker.stat().st_mtime - hours * 3600
        os.utime(marker, (old, old))

    def test_inbox_makes_no_network_call(self):
        self.init_same()
        tid = self.quest(status="blocked")
        self.age_marker()
        real = sync.run_git

        def no_network(args, cwd, timeout=None):
            if args[0] in ("fetch", "push", "ls-remote", "clone"):
                raise AssertionError(f"network call: {args}")
            return real(args, cwd, timeout)

        with mock.patch.object(sync, "sync", side_effect=AssertionError("sync called")), \
                mock.patch.object(sync, "run_git", no_network):
            box, err = self.inbox()
        self.assertEqual([b["id"] for b in box["blocked"]], [tid])
        self.assertEqual(err, "")
        self.assertEqual([(x["readable"], x["stale"]) for x in box["logs"]], [(True, True)])

    def test_inbox_sync_failure_warns_and_exits_0(self):
        self.init_same()
        self.quest()
        self.age_marker()
        self.origin.rename(self.tmp / "gone.git")
        box, err = self.inbox("--sync")
        self.assertIn(f"warning: {box['logs'][0]['alias']}: not synced", err)
        self.assertTrue(box["logs"][0]["stale"])

    def test_inbox_sync_warns_and_carries_on_when_the_log_is_busy(self):
        self.init_same()
        self.quest()
        ref = locate.configured_refs()[0]
        with sync.lock_slug(sync.slug(ref.key)), mock.patch.object(sync, "LOCK_WAIT", 0.1):
            box, err = self.inbox("--sync")
        self.assertIn(f"warning: {box['logs'][0]['alias']}: not synced", err)
        self.assertTrue(box["logs"][0]["readable"])

    def test_inbox_sync_refreshes_what_the_inbox_shows(self):
        self.init_same()
        tid = self.quest()
        self.remote_edit(tid, lambda t: setattr(t, "status", "blocked"))
        self.age_marker()
        box, err = self.inbox()
        self.assertEqual(box["blocked"], [])
        self.assertTrue(box["logs"][0]["stale"])
        box, err = self.inbox("--sync")
        self.assertEqual([b["id"] for b in box["blocked"]], [tid])
        self.assertFalse(box["logs"][0]["stale"])
        self.assertEqual(err, "")

    def test_inbox_sync_reports_too_new(self):
        self.init_same()
        self.quest()
        self.make_too_new(7)
        self.run_cli("add", "Pending", "--session", "s1")
        _, err = self.inbox("--sync")
        self.assertIn(store.too_new_message(7), err)
        self.assertNotIn(": not synced\n", err)

    def remote_edit(self, tid, edit):
        other = self.tmp / f"other{len(list(self.tmp.glob('other*')))}"
        gf.git(self.tmp, "clone", "-q", "--branch", gf.BRANCH, str(self.origin), str(other))
        qlog = store.load_quests(other)
        edit(qlog.tickets[tid])
        store.write_ticket(other, qlog.tickets[tid])
        gf.git(other, "add", "-A")
        gf.git(other, "commit", "-q", "-m", "edit")
        gf.git(other, "push", "-q", "origin", f"HEAD:{gf.BRANCH}")

    def test_answer_after_a_spooled_ask_restores_the_quest(self):
        self.init_same()
        tid = self.owned_quest()
        ref = locate.configured_refs()[0]
        t = sync.read_local(ref).tickets[tid]
        sync.spool_append(ref, asks.ask_ops(t, "coordinator", "yes", "Push?", store.now_iso(), "hook"))
        code, out, err = self.run_cli("answer", tid, "Yes", "--json")
        self.assertEqual(code, 0, out + err)
        self.assertEqual((json.loads(out)["restored"], json.loads(out)["fetched"]), ("in_progress", True))
        self.assertEqual(self.shown(tid)["status"], "in_progress")
        box, _ = self.inbox()
        self.assertEqual(box["asks"], [])

    def test_ask_on_a_quest_done_remotely_changes_nothing(self):
        self.init_same()
        tid = self.quest(status="in_progress")
        self.remote_edit(tid, lambda t: setattr(t, "status", "done"))
        code, out, _ = self.run_cli("ask", tid, "Ok?", "--info")
        self.assertEqual(code, 2)
        self.assertIn(f"{tid} is done; nothing asked", out)
        self.assertEqual(self.shown(tid)["status"], "done")

    def test_answer_on_a_quest_done_remotely_leaves_it_done(self):
        self.init_same()
        tid = self.quest(status="in_progress")
        self.run_cli("ask", tid, "Ok?", "--info")
        self.remote_edit(tid, lambda t: setattr(t, "status", "done"))
        code, out, _ = self.run_cli("answer", tid, "Fine", "--json")
        self.assertEqual(code, 0)
        self.assertIsNone(json.loads(out)["restored"])
        self.assertEqual(self.shown(tid)["status"], "done")

    def test_answer_already_given_remotely_changes_nothing(self):
        self.init_same()
        tid = self.quest(status="in_progress")
        self.run_cli("ask", tid, "Ok?", "--info")

        seen = self.inbox()[0]["asks"][0]["ask_at"]

        def answer(t):
            t.log.append(store.LogEntry(store.now_iso(), "s9", asks.format_answer(seen, "coordinator", "Fine")))
            t.status = "in_progress"

        self.remote_edit(tid, answer)
        code, out, _ = self.run_cli("answer", tid, "Again", "--json")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out), {"id": tid, "restored": None, "answered": False, "fetched": True})
        texts = [e["text"] for e in self.shown(tid)["log"]]
        self.assertEqual(sum(x.startswith("[answer]") for x in texts), 1)

    def test_answer_with_ask_at_refuses_a_replaced_ask(self):
        self.init_same()
        tid = self.quest(status="in_progress")
        self.run_cli("ask", tid, "First?", "--info")
        seen = self.inbox()[0]["asks"][0]["ask_at"]

        def replace(t):
            t.log.append(store.LogEntry("2030-01-01T00:00:00Z", "s9", asks.format_ask(
                "coordinator", "in_progress", "yes", "Push the branch?", [seen])))

        self.remote_edit(tid, replace)
        code, out, _ = self.run_cli("answer", tid, "Fine", "--ask-at", seen)
        self.assertEqual(code, 3)
        self.assertIn(f"quest: {tid}: that ask is no longer open", out)
        self.assertIn('"Push the branch?"', out)
        t = self.shown(tid)
        self.assertEqual(t["status"], "blocked")
        self.assertFalse([e for e in t["log"] if e["text"].startswith("[answer]")])
        now = self.inbox()[0]["asks"][0]["ask_at"]
        code, out, _ = self.run_cli("answer", tid, "Fine", "--ask-at", now)
        self.assertEqual(code, 0)
        self.assertIn(f'Answered {tid}: "Push the branch?" (consent)', out)
        code, out, _ = self.run_cli("answer", tid, "Again", "--ask-at", now)
        self.assertEqual(code, 3)
        self.assertIn("(open: none); nothing answered", out)

    def test_offline_ask_and_answer_survive_an_ask_pushed_ahead_of_them(self):
        self.init_same()
        tid = self.owned_quest()
        gone = self.tmp / "gone.git"
        self.origin.rename(gone)
        code, out, _ = self.run_cli("ask", tid, "Which colour?", "--info", "--session", "s1")
        self.assertEqual((code, out.splitlines()[0]), (0, f"Asked {tid} (offline)"))
        seen = self.inbox()[0]["asks"][0]["ask_at"]
        code, out, _ = self.run_cli("answer", tid, "blue", "--ask-at", seen, "--json")
        self.assertEqual(code, 0)
        self.assertFalse(json.loads(out)["fetched"])
        gone.rename(self.origin)

        def earlier_cycle(t):
            at = store.now_iso()
            t.log.append(store.LogEntry(at, "s9", asks.format_ask("coordinator", "in_progress", "no", "Which size?")))
            t.log.append(store.LogEntry(at, "s9", asks.format_answer(
                asks.ask_id(at, "s9", "Which size?"), "coordinator", "large")))

        self.remote_edit(tid, earlier_cycle)
        code, _, err = self.run_cli("sync")
        self.assertEqual((code, err), (0, ""))
        texts = [e["text"] for e in self.shown(tid)["log"]]
        self.assertTrue([t for t in texts if t.startswith("[answer] ask=") and t.endswith(":: blue")], texts)
        self.assertEqual(self.inbox()[0]["asks"], [])

    def test_answer_ask_at_must_be_an_ask_id_not_a_timestamp(self):
        self.init_same()
        tid = self.quest(status="in_progress")
        self.run_cli("ask", tid, "Ok?", "--info")
        code, _, err = self.run_cli("answer", tid, "Fine", "--ask-at", "2026-10-18T10:00:00Z")
        self.assertEqual(code, 1)
        self.assertIn("ask id", err)
        code, _, err = self.run_cli("answer", tid, "Fine", "--ask-at", "")
        self.assertEqual(code, 1)
        self.assertIn("ask id", err)
        self.assertEqual(len(self.inbox()[0]["asks"]), 1)

    def test_answer_needs_ask_at_when_several_asks_are_open(self):
        tid = self.two_machines()
        back = self.go_offline()
        self.run_cli("ask", tid, "Use the blue theme?", "--info")
        back()
        with self.machine_b():
            self.run_cli("ask", tid, "May I force-push main?", "--consent")
        self.run_cli("sync")
        code, out, _ = self.run_cli("answer", tid, "yes")
        self.assertEqual(code, 2)
        self.assertIn("several open asks", out)
        self.assertIn("Use the blue theme?", out)
        self.assertEqual(len(self.inbox()[0]["asks"]), 2)

    def test_take_says_when_the_quest_is_still_blocked_on_asks(self):
        self.init_same()
        tid = self.owned_quest()
        self.run_cli("ask", tid, "Ok?", "--info", "--session", "s1")
        code, out, _ = self.run_cli("take", tid, "--session", "s1", "--json")
        self.assertEqual((code, json.loads(out)["blocked_on_asks"]), (0, 1))
        self.assertIn("still blocked on 1 open ask(s)", self.run_cli("take", tid, "--session", "s1")[1])
        self.run_cli("answer", tid, "Fine")
        self.assertNotIn("blocked", self.run_cli("take", tid, "--session", "s1")[1])

    def test_ask_prints_push_trouble_as_a_warning(self):
        self.init_same()
        tid = self.quest(status="in_progress")
        real = sync.run_git

        def failing(args, cwd, timeout=None):
            if args[0] == "push":
                return subprocess.CompletedProcess(args, 1, "", "remote hung up")
            return real(args, cwd, timeout)

        with mock.patch.object(sync, "run_git", failing):
            code, _, err = self.run_cli("ask", tid, "Ok?", "--info")
        self.assertEqual(code, 0)
        self.assertIn("warning: quests push failed; changes kept locally", err)
        with mock.patch.object(sync, "run_git", failing):
            _, err = self.inbox("--sync")
        self.assertIn("quests push failed", err)
        self.assertNotIn(": not synced", err)

    @contextlib.contextmanager
    def machine_b(self):
        """Run commands as a second machine: its own state directory, the same code repo and remote."""
        old = os.environ["QUESTS_STATE_DIR"]
        os.environ["QUESTS_STATE_DIR"] = str(self.tmp / "machine-b")
        try:
            yield
        finally:
            os.environ["QUESTS_STATE_DIR"] = old

    def two_machines(self):
        self.init_same()
        tid = self.owned_quest()
        with self.machine_b():
            code, out, err = self.run_cli("init", "--mode", "same")
            self.assertEqual(code, 0, out + err)
        return tid

    def go_offline(self):
        gone = self.tmp / "gone.git"
        self.origin.rename(gone)
        self.addCleanup(lambda: gone.rename(self.origin) if gone.exists() else None)
        return lambda: gone.rename(self.origin)

    def test_concurrent_unseen_ask_stays_open_after_an_offline_answer(self):
        tid = self.two_machines()
        back = self.go_offline()
        self.assertEqual(self.run_cli("ask", tid, "Use the blue theme?", "--info")[0], 0)
        self.assertEqual(self.run_cli("answer", tid, "yes")[0], 0)
        back()
        with self.machine_b():
            self.assertEqual(self.run_cli("ask", tid, "May I force-push main?", "--consent")[0], 0)
        code, _, err = self.run_cli("sync")
        self.assertEqual(code, 0, err)
        self.assertEqual([a["question"] for a in self.inbox()[0]["asks"]], ["May I force-push main?"])
        self.assertEqual(self.shown(tid)["status"], "blocked")

    def lost_answer_scenario(self):
        """A answers offline; B answers the same ask online first. A has not synced yet."""
        tid = self.two_machines()
        self.assertEqual(self.run_cli("ask", tid, "Which colour?", "--info")[0], 0)
        with self.machine_b():
            self.assertEqual(self.run_cli("sync")[0], 0)
        back = self.go_offline()
        code, out, _ = self.run_cli("answer", tid, "no")
        self.assertEqual((code, out.splitlines()[0].endswith("(offline)")), (0, True))
        back()
        with self.machine_b():
            self.assertEqual(self.run_cli("answer", tid, "yes")[0], 0)
        return tid

    def origin_log(self, tid):
        """The ticket as the origin holds it, read from a fresh clone that never syncs."""
        clone = self.tmp / f"verify-{len(list(self.tmp.glob('verify-*')))}"
        gf.git(self.tmp, "clone", "-q", "-b", gf.BRANCH, str(self.origin), str(clone))
        return store.load_quests(clone).tickets[tid]

    def assert_replay_keeps_the_lost_answer(self, *argv):
        tid = self.lost_answer_scenario()
        code, out, err = self.run_cli(*(x.format(tid=tid) for x in argv))
        self.assertEqual(code, 0, out + err)
        self.assertIn("kept as a skipped note", err)
        texts = [e.text for e in self.origin_log(tid).log]
        self.assertTrue([t for t in texts if t.startswith("[answer-skipped]") and t.endswith(":: no")], texts)

    def test_log_replays_an_offline_answer_that_lost_and_warns(self):
        self.assert_replay_keeps_the_lost_answer("log")

    def test_show_replays_an_offline_answer_that_lost_and_warns(self):
        self.assert_replay_keeps_the_lost_answer("show", "{tid}")

    def test_next_replays_an_offline_answer_that_lost_and_warns(self):
        self.assert_replay_keeps_the_lost_answer("next")

    def test_take_replays_an_offline_answer_that_lost_and_warns(self):
        self.assert_replay_keeps_the_lost_answer("take", "{tid}", "--session", "s1")

    def test_inbox_sync_replays_an_offline_answer_that_lost_and_warns(self):
        self.assert_replay_keeps_the_lost_answer("inbox", "--sync")

    def test_a_lost_answer_stays_visible_with_no_ask_open(self):
        tid = self.lost_answer_scenario()
        self.assertEqual(self.run_cli("sync")[0], 0)
        box, _ = self.inbox()
        self.assertEqual(([a["question"] for a in box["asks"]], [x["answer"] for x in box["skipped"]]), ([], ["no"]))
        self.assertIn("skipped answer (by coordinator", self.run_cli("show", tid)[1])
        self.assertEqual([x["answer"] for x in self.shown(tid)["skipped"]], ["no"])

    def test_a_bare_answer_targets_the_ask_the_answerer_saw(self):
        tid = self.two_machines()
        self.assertEqual(self.run_cli("ask", tid, "May I rebase my branch?", "--consent")[0], 0)
        with self.machine_b():
            self.assertEqual(self.run_cli("sync")[0], 0)
        self.assertEqual(self.run_cli("ask", tid, "May I force-push main?", "--consent")[0], 0)
        with self.machine_b():
            code, out, _ = self.run_cli("answer", tid, "yes")
        self.assertEqual(code, 3)
        self.assertIn("no longer open", out)
        t = self.origin_log(tid)
        self.assertEqual(([e.text for e in t.log if e.text.startswith("[answer")], [a.question for a in asks.open_asks(t)]),
                         ([], ["May I force-push main?"]))

    def test_a_bare_answer_with_nothing_in_the_local_view_never_answers_what_the_fetch_reveals(self):
        tid = self.two_machines()
        self.assertEqual(self.run_cli("ask", tid, "May I force-push main?", "--consent")[0], 0)
        with self.machine_b():  # B never fetched the ask
            code, out, _ = self.run_cli("answer", tid, "yes")
        self.assertEqual(code, 3)
        self.assertIn("quest inbox --sync", out)
        t = self.origin_log(tid)
        self.assertEqual(([e.text for e in t.log if e.text.startswith("[answer")], len(asks.open_asks(t))), ([], 1))

    def test_a_refused_offline_done_does_not_apply_once_the_ask_is_answered_elsewhere(self):
        tid = self.two_machines()
        self.assertEqual(self.run_cli("ask", tid, "Keep going?", "--info")[0], 0)
        with self.machine_b():
            self.assertEqual(self.run_cli("sync")[0], 0)
        back = self.go_offline()
        self.assertEqual(self.run_cli("done", tid)[0], 3)
        back()
        with self.machine_b():
            self.assertEqual(self.run_cli("answer", tid, "no, keep working")[0], 0)
        code, _, err = self.run_cli("sync")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.shown(tid)["status"], "in_progress")
        journal = locate.state_dir() / "journal"
        self.assertEqual([p.read_text() for p in journal.glob("*.jsonl") if p.stat().st_size], [])
        self.assertEqual(self.origin_log(tid).status, "in_progress")

    def test_a_forced_status_change_built_offline_does_not_close_an_ask_it_never_saw(self):
        tid = self.two_machines()
        self.assertEqual(self.run_cli("ask", tid, "Keep going?", "--info")[0], 0)
        with self.machine_b():
            self.assertEqual(self.run_cli("sync")[0], 0)
        back = self.go_offline()
        self.assertEqual(self.run_cli("status", tid, "in_progress", "--force")[0], 0)
        back()
        with self.machine_b():
            self.assertEqual(self.run_cli("ask", tid, "May I force-push main?", "--consent")[0], 0)
        code, _, err = self.run_cli("sync")
        self.assertEqual(code, 0, err)
        self.assertIn("refused", err)
        self.assertEqual(self.shown(tid)["status"], "blocked")
        self.assertEqual([a["question"] for a in self.inbox()[0]["asks"]], ["May I force-push main?"])

    def test_an_online_forced_done_closes_only_the_asks_the_local_view_showed(self):
        self.assert_forced_change_refused_online("done", "{tid}", "--force")

    def test_an_online_forced_status_closes_only_the_asks_the_local_view_showed(self):
        self.assert_forced_change_refused_online("status", "{tid}", "in_progress", "--force")

    def assert_forced_change_refused_online(self, *argv):
        tid = self.two_machines()
        self.assertEqual(self.run_cli("ask", tid, "Keep going?", "--info")[0], 0)
        with self.machine_b():
            self.assertEqual(self.run_cli("ask", tid, "May I force-push main?", "--consent")[0], 0)
        code, out, err = self.run_cli(*(x.format(tid=tid) for x in argv))  # A has not fetched B's ask
        self.assertEqual(code, 3, out + err)
        t = self.origin_log(tid)
        self.assertEqual((t.status, sorted(a.question for a in asks.open_asks(t))),
                         ("blocked", ["Keep going?", "May I force-push main?"]))
        self.assertEqual([e.text for e in t.log if "refused" in e.text], [])  # exit 3 is the whole signal

    def test_an_ask_supersedes_only_the_asks_the_local_view_showed(self):
        tid = self.two_machines()
        self.assertEqual(self.run_cli("ask", tid, "Keep going?", "--info")[0], 0)
        with self.machine_b():
            self.assertEqual(self.run_cli("ask", tid, "May I force-push main?", "--consent")[0], 0)
        self.assertEqual(self.run_cli("ask", tid, "Which colour?", "--info")[0], 0)
        t = self.origin_log(tid)
        self.assertEqual(sorted(a.question for a in asks.open_asks(t)), ["May I force-push main?", "Which colour?"])

    def test_ask_reports_replaced_only_when_it_superseded_something(self):
        tid = self.two_machines()
        with self.machine_b():
            self.assertEqual(self.run_cli("ask", tid, "Elsewhere?", "--info")[0], 0)
        doc = json.loads(self.run_cli("ask", tid, "Mine?", "--info", "--json")[1])  # A never saw Elsewhere?
        self.assertFalse(doc["replaced"])
        self.assertEqual(len(asks.open_asks(self.origin_log(tid))), 2)
        doc = json.loads(self.run_cli("ask", tid, "Again?", "--info", "--json")[1])
        self.assertTrue(doc["replaced"])

    def test_a_refusal_replayed_before_a_failing_command_is_still_shown(self):
        tid = self.two_machines()
        self.assertEqual(self.run_cli("ask", tid, "Keep going?", "--info")[0], 0)
        with self.machine_b():
            self.assertEqual(self.run_cli("sync")[0], 0)
        back = self.go_offline()
        self.assertEqual(self.run_cli("status", tid, "in_progress", "--force")[0], 0)
        back()
        with self.machine_b():
            self.assertEqual(self.run_cli("ask", tid, "May I force-push main?", "--consent")[0], 0)
        code, _, err = self.run_cli("answer", tid, "x", "--ask-at", "2026-01-01T00:00:00Z#abcd")
        self.assertEqual((code, err.count("refused")), (3, 1), err)
        self.assertEqual(self.run_cli("sync")[2], "")

    def test_done_and_status_queue_when_nothing_was_ever_fetched(self):
        tid = self.two_machines()
        back = self.go_offline()
        unfetched = (None, sync.SyncResult(False))
        with mock.patch.object(cli._Ctx, "load", return_value=unfetched), \
                mock.patch.object(sync, "read_local", return_value=None):
            for argv in (("done", tid), ("status", tid, "todo")):
                code, out, err = self.run_cli(*argv)
                self.assertEqual(code, 0, out + err)
        journal = locate.state_dir() / "journal"
        lines = "".join(p.read_text() for p in journal.glob("*.jsonl")).splitlines()
        self.assertEqual([json.loads(x)["op"] for x in lines], ["set_status", "set_status"])
        back()

    def test_a_replayed_refusal_prints_once_and_the_next_sync_is_silent(self):
        tid = self.two_machines()
        self.assertEqual(self.run_cli("ask", tid, "Keep going?", "--info")[0], 0)
        with self.machine_b():
            self.assertEqual(self.run_cli("sync")[0], 0)
        back = self.go_offline()
        self.assertEqual(self.run_cli("status", tid, "in_progress", "--force")[0], 0)
        back()
        with self.machine_b():
            self.assertEqual(self.run_cli("ask", tid, "May I force-push main?", "--consent")[0], 0)
        code, _, err = self.run_cli("ask", tid, "One more?", "--info")
        self.assertEqual((code, err.count("refused")), (0, 1), err)
        code, _, err = self.run_cli("sync")
        self.assertEqual((code, err), (0, ""))

    def test_answer_exits_3_when_its_own_submit_lands_a_skip(self):
        tid = self.two_machines()
        self.assertEqual(self.run_cli("ask", tid, "Which colour?", "--info")[0], 0)
        with self.machine_b():
            self.assertEqual(self.run_cli("sync")[0], 0)
        real = sync._append_journal

        def replaced_meanwhile(ref, items):
            real(ref, items)
            with self.machine_b(), mock.patch.object(sync, "_append_journal", real):
                self.assertEqual(self.run_cli("ask", tid, "May I force-push main?", "--consent")[0], 0)

        with mock.patch.object(sync, "_append_journal", replaced_meanwhile):
            code, out, _ = self.run_cli("answer", tid, "blue", "--json")
        self.assertEqual(code, 3)
        self.assertFalse(json.loads(out)["answered"])

    def test_done_and_status_refuse_while_an_ask_is_open_unless_forced(self):
        self.init_same()
        tid = self.owned_quest()
        self.assertEqual(self.run_cli("ask", tid, "Ok?", "--info")[0], 0)
        for argv in (("done", tid), ("status", tid, "todo"), ("status", tid, "dropped")):
            with self.subTest(argv):
                code, out, err = self.run_cli(*argv, "--json")
                self.assertEqual((code, json.loads(out)["refused"], err), (3, True, ""))
                self.assertEqual(self.shown(tid)["status"], "blocked")
        self.assertEqual(self.run_cli("status", tid, "todo", "--force")[0], 0)
        t = self.shown(tid)
        self.assertEqual((t["status"], self.inbox()[0]["asks"]), ("todo", []))
        self.assertTrue([e for e in t["log"] if e["text"].startswith("[answer] ask=") and " by=status :: " in e["text"]])
        self.assertEqual(self.run_cli("done", tid)[0], 0)

    def test_done_force_closes_the_open_ask(self):
        self.init_same()
        tid = self.owned_quest()
        self.assertEqual(self.run_cli("ask", tid, "Ok?", "--info")[0], 0)
        self.assertEqual(self.run_cli("done", tid, "--force")[0], 0)
        self.assertEqual((self.shown(tid)["status"], self.inbox()[0]["asks"]), ("done", []))

    def test_answer_reports_the_status_that_applied_not_the_one_predicted(self):
        tid = self.two_machines()
        with self.machine_b():
            self.assertEqual(self.run_cli("sync")[0], 0)
        self.assertEqual(self.run_cli("ask", tid, "Which colour?", "--info")[0], 0)
        back = self.go_offline()
        with self.machine_b():  # B never saw the ask, so its own ask supersedes nothing
            self.assertEqual(self.run_cli("ask", tid, "May I force-push main?", "--consent")[0], 0)
        back()
        real = sync._append_journal

        def unseen_ask_arrives(ref, items):
            real(ref, items)
            with self.machine_b(), mock.patch.object(sync, "_append_journal", real):
                self.assertEqual(self.run_cli("sync")[0], 0)

        with mock.patch.object(sync, "_append_journal", unseen_ask_arrives):
            code, out, _ = self.run_cli("answer", tid, "blue", "--json")
        doc = json.loads(out)
        self.assertEqual((code, doc["answered"], doc["restored"]), (0, True, None))
        self.assertEqual((self.shown(tid)["status"], [a["question"] for a in self.inbox()[0]["asks"]]),
                         ("blocked", ["May I force-push main?"]))

    def test_ask_says_when_the_quest_was_finished_elsewhere_first(self):
        self.init_same()
        tid = self.quest(status="in_progress")
        real = sync._append_journal

        def finished_meanwhile(ref, items):
            real(ref, items)
            self.remote_edit(tid, lambda t: setattr(t, "status", "done"))

        with mock.patch.object(sync, "_append_journal", finished_meanwhile):
            code, out, _ = self.run_cli("ask", tid, "Ok?", "--info", "--json")
        self.assertEqual((code, json.loads(out)["blocked"]), (0, False))
        with mock.patch.object(sync, "_append_journal", finished_meanwhile):
            self.assertEqual(self.run_cli("ask", tid, "Fine?", "--info")[0], 2)
        self.assertEqual(self.shown(tid)["status"], "done")

    def test_a_lost_answer_exits_3_when_the_local_view_is_unavailable(self):
        tid = self.two_machines()
        self.assertEqual(self.run_cli("ask", tid, "Which colour?", "--info")[0], 0)
        seen = self.inbox()[0]["asks"][0]["ask_at"]
        with self.machine_b():
            self.assertEqual(self.run_cli("sync")[0], 0)
        real, real_read = sync._append_journal, sync.read_local

        def replaced_meanwhile(ref, items):
            real(ref, items)
            with self.machine_b(), mock.patch.object(sync, "_append_journal", real), \
                    mock.patch.object(sync, "read_local", real_read):
                self.assertEqual(self.run_cli("ask", tid, "May I force-push main?", "--consent")[0], 0)

        with mock.patch.object(sync, "read_local", return_value=None), \
                mock.patch.object(sync, "_append_journal", replaced_meanwhile):
            code, out, _ = self.run_cli("answer", tid, "blue", "--ask-at", seen, "--json")
        self.assertEqual((code, json.loads(out)["skipped"]), (3, True))

    def test_answer_after_drop_returns_the_quest_to_todo(self):
        self.init_same()
        tid = self.owned_quest()
        self.run_cli("ask", tid, "Ok?", "--info", "--session", "s1")
        self.run_cli("drop", tid, "--session", "s1")
        code, out, _ = self.run_cli("answer", tid, "Yes", "--json")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["restored"], "todo")
        self.assertEqual(self.shown(tid)["status"], "todo")
        self.assertEqual(json.loads(self.run_cli("next", "--json")[1])["id"], tid)

    def test_inbox_survives_an_unparseable_ticket(self):
        self.init_same()
        good = self.quest(status="blocked")
        origin_b = gf.make_remote(self.tmp, "repob.git", branch=None)
        repo_b = gf.make_code_repo(self.tmp, origin_b, "codeb")
        self.assertEqual(self.run_cli("init", "--mode", "same", cwd=repo_b)[0], 0)
        self.run_cli("add", "Other quest", "--session", "s1", cwd=repo_b)
        bad, = [r for r in locate.configured_refs() if r.url == str(origin_b)]
        other = self.tmp / "corrupt"
        gf.git(self.tmp, "clone", "-q", "--branch", gf.BRANCH, str(origin_b), str(other))
        (other / "tickets" / "t-bad00.md").write_text("---\nid: t-bad00\n---\n", encoding="utf-8")
        gf.git(other, "add", "-A")
        gf.git(other, "commit", "-q", "-m", "corrupt ticket")
        gf.git(other, "push", "-q", "origin", f"HEAD:{gf.BRANCH}")
        self.assertEqual(self.run_cli("sync", cwd=repo_b)[0], 0)
        box, _ = self.inbox()
        by_key = {x["key"]: x for x in box["logs"]}
        self.assertEqual((by_key[bad.key]["broken"], by_key[bad.key]["readable"]), (True, False))
        self.assertEqual(sorted(x["readable"] for x in box["logs"]), [False, True])
        self.assertEqual([b["id"] for b in box["blocked"]], [good])
        text = self.run_cli("inbox")[1]
        self.assertIn(f"log {by_key[bad.key]['alias']}: unreadable", text)

    def test_inbox_runs_outside_a_git_repo(self):
        self.init_same()
        tid = self.quest(status="blocked")
        plain = self.tmp / "plain"
        plain.mkdir()
        box, _ = self.inbox(cwd=plain)
        self.assertEqual([b["id"] for b in box["blocked"]], [tid])

    def test_inbox_rejects_repo(self):
        self.init_same()
        code, _, err = self.run_cli("inbox", "--repo", "code")
        self.assertEqual(code, 1)
        self.assertIn("--repo does not apply to inbox", err)

    def encumbrance(self, *args, cwd=None):
        return self.run_cli("encumbrance", *args, cwd=cwd or self.tmp)

    def test_encumbrance_enable_status_disable(self):
        code, out, _ = self.encumbrance("status")
        self.assertEqual((code, out.strip()), (0, "Encumbrance: off, 0/3 open, default log -"))
        self.assertEqual(self.encumbrance("enable", "--cap", "5")[0], 0)
        self.assertTrue((self.state / "encumbrance.alive").exists())
        self.assertIn("Encumbrance: on, 0/5 open", self.encumbrance("status")[1])
        self.assertEqual(self.encumbrance("disable")[0], 0)
        self.assertIn("Encumbrance: off, 0/5 open", self.encumbrance("status")[1])

    def test_encumbrance_toggling_keeps_cap_and_default_log(self):
        self.init_same()
        alias = locate.alias(locate.repo_key(self.repo))
        self.encumbrance("enable", "--cap", "5", "--default-log", alias)
        for cmd in ("disable", "enable"):
            self.encumbrance(cmd)
            state = json.loads(self.encumbrance("status", "--json")[1])
            self.assertEqual((state["cap"], state["default_log"]), (5, alias), cmd)

    def test_encumbrance_rejects_repo(self):
        code, _, err = self.encumbrance("enable", "--repo", "code")
        self.assertEqual(code, 1)
        self.assertIn("--repo does not apply to encumbrance", err)
        self.assertFalse((self.state / "settings.json").exists())

    def test_status_json_shape(self):
        self.init_same()
        key = locate.repo_key(self.repo)
        self.encumbrance("enable", "--default-log", locate.alias(key))
        code, out, _ = self.encumbrance("status", "--json")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out), {"enabled": True, "cap": 3, "open": 0, "sessions": [],
                                           "default_log": locate.alias(key), "default_key": key})
        (self.state / "sessions").mkdir(parents=True)
        (self.state / "sessions" / "s1.json").write_text(json.dumps(
            {"session": "s1", "state": "active", "last_seen": store.now_iso()}), encoding="utf-8")
        state = json.loads(self.encumbrance("status", "--json")[1])
        self.assertEqual((state["open"], state["sessions"]), (1, ["s1"]))

    def test_enable_rejects_unknown_default_log(self):
        self.init_same()
        code, out, _ = self.encumbrance("enable", "--default-log", "nope")
        self.assertEqual(code, 2)
        self.assertIn(locate.repo_key(self.repo), out)
        self.assertFalse((self.state / "settings.json").exists())

    def test_enable_rejects_a_cap_below_one(self):
        self.assertEqual(self.encumbrance("enable", "--cap", "0")[0], 1)


if __name__ == "__main__":
    unittest.main()
