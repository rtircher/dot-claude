"""Git work a session did, and the reminder to update a quest before it stops."""
import contextlib
import io
import json
import os
import shlex
import subprocess
import time
import unittest
from pathlib import Path
from unittest import mock

from quests import activity, hooks, landed, setup, sync

from tests import gitfixture as gf
from tests import test_landed


class GitWorkTest(unittest.TestCase):
    """The command parser: which git work a Bash command did, and where."""

    def kinds(self, command):
        return [w.kind for w in activity.git_work(command, Path("/w"))]

    def test_recognised_work(self):
        for command, kinds in (
            ("git commit -m 'x'", ["commit"]),
            ("git cherry-pick abc123", ["commit"]),
            ("git merge feat/x", ["merge"]),
            ("git push -u origin HEAD 2>&1 | tail -5", ["push"]),
            ("gh pr merge 12 --squash", ["merge"]),
            ("gh -R o/r pr merge 12", ["merge"]),
            ("npm test && git commit -am x && git push", ["commit", "push"]),
            ("GIT_EDITOR=true git -c user.name='A B' --no-pager commit --amend", ["commit"]),
            ("if true; then git push; fi", ["push"]),
            ("timeout 60 git push", ["push"]),
            ("# don't stop here\ngit push", ["push"]),
            ("git add -A \\\n  && git commit -m x", ["commit"]),
            ("git commit -F - <<'EOF'\nIt's done\ngit push\nEOF\ngit status", ["commit"]),
            ("git commit -m \"$(cat <<'EOF'\nSay \"hi\"; git push\nEOF\n)\"", ["commit"]),
        ):
            with self.subTest(command):
                self.assertEqual(self.kinds(command), kinds)

    def test_not_work(self):
        for command in (
            "git status", "git log --grep commit", "git commit --dry-run", "git push -n", "git push --dry-run",
            "git merge --abort", "git cherry-pick --abort", "git cherry-pick --quit", "git push origin --delete x",
            "git push -d origin x", "git push origin :x", "echo 'git push'", 'echo "run; git push"',
            "grep -rn 'x && git commit' .", "echo git push", "# git push", "gh pr view 3", "gh pr merge --help",
            "git stash push", "git commit 'unterminated", "", "git", "git merge", "git merge --continue",
            "quest --repo x note t-abcde done", "quest note t-abcde done --repo x", "quest add later",
        ):
            with self.subTest(command):
                self.assertEqual(self.kinds(command), [])

    def test_merge_keeps_the_merged_names(self):
        (w,) = activity.git_work("git merge --no-edit -m msg origin/main 2>/dev/null", Path("/w"))
        self.assertEqual(w.merged, ("origin/main",))

    def test_directory_is_the_last_cd_or_dash_c(self):
        for command, where in (
            ("git push", "/w"), ("cd sub && git push", "/w/sub"), ("cd /a; cd b; git push", "/a/b"),
            ("git -C /z push", "/z"), ("cd /a && git -C b push", "/a/b"), ("git push && cd /a", "/w"),
            ("cd /a && quest note t-abcde done", "/a"),
        ):
            with self.subTest(command):
                self.assertEqual([str(w.dir) for w in activity.git_work(command, Path("/w"))], [where])


class ActivityLogTest(unittest.TestCase):
    def setUp(self):
        tmp = gf.temp_dir()
        self.addCleanup(tmp.cleanup)
        ctx = gf.isolated(Path(tmp.name))
        self.state = ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)

    def test_due_is_the_work_after_the_last_write_or_reminder_in_that_repo(self):
        self.assertEqual(activity.due("s/1"), {})
        activity.record("s/1", "work", "a", "commit")
        activity.record("s/1", "work", "b", "push")
        activity.record("s/1", "wrote", "a")
        self.assertEqual(activity.due("s/1"), {"b": {"push"}})
        activity.record("s/1", "asked", "b")
        with open(self.state / "activity" / "s_1.jsonl", "a", encoding="utf-8") as fh:
            fh.write('{"torn\n')
        activity.record("s/1", "work", "a", "merge")
        self.assertEqual(activity.due("s/1"), {"a": {"merge"}})
        self.assertEqual(activity.due("s2"), {})

    def test_prune_drops_files_older_than_a_week(self):
        activity.record("old", "work", "a", "commit")
        activity.record("new", "work", "a", "commit")
        os.utime(self.state / "activity" / "old.jsonl", (time.time() - 8 * 86400,) * 2)
        activity.prune()
        self.assertEqual([p.name for p in (self.state / "activity").iterdir()], ["new.jsonl"])


class ReminderTest(test_landed.LogCase):
    def bash(self, command, sid="s1", response=None, cwd=None):
        hooks.post_tool({"session_id": sid, "cwd": str(cwd or self.repo), "tool_name": "Bash",
                         "tool_input": {"command": command},
                         "tool_response": {"stdout": ""} if response is None else response})

    def second_repo(self):
        """Another repo with a quest log of its own; its path and key."""
        repo = gf.make_code_repo(self.tmp, gf.make_remote(self.tmp, "second.git", branch=None), "second")
        return repo, setup.init(repo, "same", None).key

    def test_work_after_a_relative_cd_counts_wherever_the_payload_says_the_session_is(self):
        self.baselined()
        sub = self.repo / "sub"
        sub.mkdir()
        for cwd in (self.repo, sub):  # before the `cd`, and after it
            with self.subTest(cwd.name):
                self.bash("cd sub && git push", cwd=cwd)
                self.assertIn("This session pushed", self.stop())

    def test_work_in_a_repo_without_a_quest_log_is_not_put_on_the_current_one(self):
        self.baselined()
        plain = gf.make_code_repo(self.tmp, None, "plain")
        self.bash(f"cd {plain} && git commit -m x")
        self.assertEqual(activity.due("s1"), {})

    def test_a_quest_update_covers_the_earlier_work_of_the_same_command_in_its_own_repo(self):
        self.baselined()
        second, key = self.second_repo()
        here = self.ref.key
        for command, due in (
            ("git commit -m x && quest note t-abcde done", {}),
            ("quest note t-abcde done && git push", {here: {"push"}}),
            ("git push && quest add later", {here: {"push"}}),
            (f"git push; cd {second} && quest done t-abcde", {here: {"push"}}),
            (f"git push; cd {second} && git push && quest done t-abcde", {here: {"push"}}),
            (f"git push; cd {second} && git push; quest done t-abcde --repo second",
             {here: {"push"}, key: {"push"}}),
        ):
            with self.subTest(command):
                self.bash(command, sid=command)
                self.assertEqual(activity.due(command), due)

    def test_a_push_is_reminded_once_per_batch(self):
        self.baselined()
        self.assertEqual(self.stop(), "")
        self.bash("git commit -m x && git push origin HEAD:refs/heads/x")
        self.assertEqual(self.stop("s2"), "")
        text = self.stop()
        self.assertIn("This session committed and pushed", text)
        self.assertIn("Do not repeat", text)
        self.silent(text)
        self.assertEqual(self.stop(), "")
        self.bash("git push")
        self.assertIn("This session pushed", self.stop())

    def test_a_quest_update_silences_the_reminder_but_a_new_quest_does_not(self):
        self.baselined()
        for command in ("note", "check"):
            with self.subTest(command):
                self.bash("git push")
                self.quest(command, self.tid, "restore one file", "--session", "s1")
                self.assertEqual(self.stop(), "")
        self.bash("git push")
        self.quest("add", "Later", "--session", "s1")
        self.quest("done", "t-zzzzz", "--session", "s1", code=2)
        self.assertIn("pushed", self.stop())

    def test_the_users_confirmation_in_the_pane_is_not_the_sessions_update(self):
        self.baselined()
        self.quest("check", self.tid, "restore one file")
        self.bash("git push")
        self.quest("done", self.tid, "--confirm", "--session", "s1")
        self.assertIn("This session pushed", self.stop())

    def test_an_unwritable_activity_log_never_fails_the_command(self):
        self.log()
        (self.state / "activity").write_text("a file, not a directory", encoding="utf-8")
        self.quest("note", self.tid, "x", "--session", "s1")

    def test_a_commit_is_reminded_only_without_a_quest_in_hand(self):
        self.baselined()
        self.quest("take", self.tid, "--session", "s1")
        self.bash("git commit -m x")
        self.assertEqual(self.stop(), "")
        self.bash("git push")
        self.assertIn("committed and pushed", self.stop())
        self.bash("git commit -m x", sid="s2")
        self.assertIn("This session committed", self.stop("s2"))

    def test_an_ask_filed_by_the_stop_hook_counts_as_an_update(self):
        self.baselined()
        (self.state / "settings.json").write_text(json.dumps({"asks": {"stop_hook": True}}), encoding="utf-8")
        self.quest("take", self.tid, "--session", "s1")
        self.bash("git push")
        hooks.stop({"session_id": "s1", "last_assistant_message": "QUESTION: Merge it?"})
        self.assertEqual(self.stop(), "")

    def test_work_that_does_not_count(self):
        self.baselined()
        self.bash("git push", response="Error: Exit code 1")
        self.bash("git merge origin/main")
        self.bash("git merge main")
        self.assertEqual(self.stop(), "")
        self.assertFalse((self.state / "activity").exists())

    def test_both_due_is_one_message(self):
        self.baselined()
        gf.git(self.repo, "commit", "-q", "--allow-empty", "-m", "a: Mine")
        gf.git(self.repo, "push", "-q", "origin", "main")
        self.bash("git push origin main")
        text = self.stop()
        self.raised(text)
        self.assertIn("This session pushed", text)
        self.assertEqual(text.count("Do not repeat"), 1)
        self.assertEqual(self.stop(), "")

    def test_one_failing_half_keeps_the_other_and_what_cannot_be_recorded_is_not_asked(self):
        self.baselined()
        self.land("a: One")
        self.fetch()
        self.bash("git push")
        with mock.patch.object(activity, "record", side_effect=OSError("disk full")), \
                mock.patch.object(landed, "claim", side_effect=OSError("disk full")):
            self.assertEqual(self.run_stop_event(), "")
        with mock.patch.object(landed, "check", side_effect=subprocess.TimeoutExpired("git", 1)):
            text = self.stop()
        self.assertIn("This session pushed", text)
        self.silent(text)
        self.bash("git push")
        with mock.patch.object(activity, "record", side_effect=OSError("disk full")):
            text = self.stop()
        self.raised(text)
        self.assertNotIn("This session", text)

    def test_an_unreadable_log_does_not_hide_the_reminder_for_another_repo(self):
        self.baselined()
        second, _ = self.second_repo()
        self.bash("git commit -m x")
        self.bash("git push", cwd=second)
        with mock.patch.object(sync, "read_local", side_effect=ValueError("bad quest")):
            self.assertIn("This session pushed in second", self.stop())

    def test_the_declared_hooks_record_silently(self):
        self.baselined()
        declared = json.loads((test_landed.ROOT / "hooks" / "hooks.json").read_text())["hooks"]["PostToolUse"]
        commands = [h["command"] for g in declared for h in g["hooks"]]
        self.assertEqual(len(set(commands)), len(commands), "identical commands may run as one hook")
        payload = {"session_id": "s1", "cwd": str(self.repo), "tool_input": {"command": "git push"},
                   "tool_response": {"stdout": ""}}
        for command in commands:
            out = io.StringIO()
            with mock.patch("sys.stdin", io.StringIO(json.dumps(payload))), contextlib.redirect_stdout(out):
                self.assertEqual(hooks.main(shlex.split(command)[2:]), 0)
            self.assertEqual(out.getvalue(), "")
            self.assertIn("This session pushed", self.stop())

    def test_repo_without_a_quest_log_stays_untouched(self):
        self.bash("git push")
        self.assertEqual(self.stop(), "")
        self.assertFalse(self.state.exists())


if __name__ == "__main__":
    unittest.main()
