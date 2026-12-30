"""What a session did that its quests should reflect: git work, quest updates, and reminders given.

Kept per session in state_dir()/activity/<session>.jsonl, append-only, so hooks and the CLI can write
without a lock.
"""
from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from quests import locate

KEEP = 7 * 86400.0
# The quest commands that say something about work done. Filing or reordering quests does not.
UPDATE_COMMANDS = frozenset({"take", "drop", "done", "status", "note", "link", "check", "ask", "answer", "landed"})
UPDATE = "update"


def _dir() -> Path:
    return locate.state_dir() / "activity"


def _path(session: str) -> Path:
    return _dir() / f"{locate.session_stem(session)}.jsonl"


def record(session: str, event: str, repo: str, kind: str | None = None) -> None:
    """Append one event: "work" (with its kind), "wrote" or "asked". Raises OSError when unwritable."""
    path = _path(session)
    path.parent.mkdir(parents=True, exist_ok=True)
    line = {"event": event, **({"kind": kind} if kind else {}), "repo": repo, "at": time.time()}
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(line) + "\n")


def due(session: str) -> dict[str, set[str]]:
    """Per repo, the kinds of git work done since the session's last quest update or reminder there."""
    try:
        text = _path(session).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {}
    out: dict[str, set[str]] = {}
    for line in text.splitlines():
        try:
            e = json.loads(line)
            event, repo = e["event"], e["repo"]
            if event == "work":
                out.setdefault(repo, set()).add(e["kind"])
            else:
                out.pop(repo, None)
        except (ValueError, KeyError, TypeError):
            continue
    return out


def prune() -> None:
    """Drop the files of sessions that recorded nothing for a week."""
    if not _dir().is_dir():
        return
    for path in _dir().glob("*.jsonl"):
        try:
            if time.time() - path.stat().st_mtime > KEEP:
                path.unlink()
        except FileNotFoundError:
            continue


@dataclass(frozen=True)
class Work:
    kind: str  # commit | merge | push, or UPDATE for a quest command that reports work
    dir: Path
    merged: tuple[str, ...] = ()  # what `git merge` was given


_HEREDOC = re.compile(r"(?<!<)(<<-?[ \t]*(['\"]?)([A-Za-z_]\w*)\2[^\n]*)\n(?:.*?\n)??[ \t]*\3(?=[ \t]*(?:\n|\)|\Z))",
                      re.DOTALL)
_ASSIGNMENT = re.compile(r"[A-Za-z_]\w*=")
_REDIRECT = re.compile(r"\d*[<>]")
_PREFIXES = frozenset({"!", "{", "if", "then", "elif", "else", "while", "until", "do", "time", "command", "exec",
                       "nohup", "sudo", "env"})
_GIT_VALUE_OPTIONS = frozenset({"-c", "--git-dir", "--work-tree", "--namespace", "--config-env"})
_MERGE_VALUE_OPTIONS = frozenset({"-m", "-F", "--file", "-s", "--strategy", "-X", "--strategy-option",
                                  "--into-name", "--cleanup"})
_HARMLESS = frozenset({"--dry-run", "--abort", "--quit", "--help", "-h"})
_KINDS = {"commit": "commit", "cherry-pick": "commit", "merge": "merge", "push": "push"}


def _simple_commands(command: str) -> Iterator[list[str]]:
    """The simple commands of a shell command line, as word lists, quotes removed. Nested command
    substitutions are split like the rest. Nothing is yielded for a part whose quote never closes."""
    text = _HEREDOC.sub(r"\1", command)
    words: list[str] = []
    word: str | None = None
    quote = ""
    i = 0
    while i < len(text):
        c = text[i]
        if quote:
            if c == quote:
                quote = ""
            elif c == "\\" and quote == '"':
                i += 1
                word += text[i:i + 1]
            else:
                word += c
        elif c in "'\"":
            quote = c
            word = word or ""
        elif c == "\\":
            i += 1
            if text[i:i + 1] != "\n":
                word = (word or "") + text[i:i + 1]
        elif c == "#" and word is None:
            end = text.find("\n", i)
            i = len(text) if end < 0 else end
            continue
        elif c in " \t;&|()`\n":
            if word is not None:
                words.append(word)
                word = None
            if c not in " \t" and words:
                yield words
                words = []
        else:
            word = (word or "") + c
        i += 1
    if quote:
        return
    if word is not None:
        words.append(word)
    if words:
        yield words


def _bare(words: list[str]) -> list[str]:
    """The command without redirections, leading keywords, wrappers and assignments."""
    out: list[str] = []
    skip = False
    for w in words:
        if skip:
            skip = False
        elif _REDIRECT.match(w):
            skip = w[-1] in "<>"
        else:
            out.append(w)
    while out:
        if out[0] in _PREFIXES or _ASSIGNMENT.match(out[0]):
            out = out[1:]
        elif out[0] == "timeout":
            out = out[1:]
            while out and out[0].startswith("-"):
                out = out[1:]
            out = out[1:]  # the duration
        else:
            break
    return out


def _positionals(args: list[str], value_options: frozenset = frozenset()) -> list[str]:
    out = []
    it = iter(args)
    for a in it:
        if a in value_options:
            next(it, None)
        elif not a.startswith("-"):
            out.append(a)
    return out


def _git(args: list[str], cwd: Path) -> Work | None:
    while args and args[0].startswith("-"):
        if args[0] == "-C" and len(args) > 1:
            cwd = cwd / os.path.expanduser(args[1])
        args = args[2 if args[0] == "-C" or args[0] in _GIT_VALUE_OPTIONS else 1:]
    if not args or args[0] not in _KINDS or _HARMLESS.intersection(args):
        return None
    name, args = args[0], args[1:]
    if name == "push":
        refspecs = _positionals(args)[1:]
        if {"-n", "-d", "--delete"}.intersection(args) or (refspecs and all(r.startswith(":") for r in refspecs)):
            return None
    merged = tuple(_positionals(args, _MERGE_VALUE_OPTIONS)) if name == "merge" else ()
    if name == "merge" and not merged:
        return None  # `--continue`, or the upstream: it can be the default branch, which is not news
    return Work(_KINDS[name], cwd, merged)


def _gh(args: list[str], cwd: Path) -> Work | None:
    if _positionals(args, frozenset({"-R", "--repo"}))[:2] != ["pr", "merge"]:
        return None
    return None if _HARMLESS.union({"--disable-auto"}).intersection(args) else Work("merge", cwd)


def git_work(command: str, cwd: Path) -> list[Work]:
    """The commits, merges, pushes and quest updates in a Bash command, in order.

    An update with `--repo` is left out: the repo it is about is not the directory's.
    """
    out: list[Work] = []
    for words in map(_bare, _simple_commands(command)):
        if not words:
            continue
        name, args = os.path.basename(words[0]), words[1:]
        if name == "cd":
            cwd = cwd / os.path.expanduser((_positionals(args) or ["~"])[0])
        elif name == "quest" and args and args[0] in UPDATE_COMMANDS:
            if not any(a.split("=")[0] == "--repo" for a in args):
                out.append(Work(UPDATE, cwd))
        elif name in ("git", "gh"):
            work = (_git if name == "git" else _gh)(args, cwd)
            if work is not None:
                out.append(work)
    return out
