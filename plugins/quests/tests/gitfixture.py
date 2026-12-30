"""Hermetic git helpers: temp dirs, bare local remotes, isolated identity and state."""
from __future__ import annotations

import atexit
import contextlib
import functools
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

BRANCH = "claude/quests"


def git(cwd, *args, check=True):
    p = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True)
    if check and p.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {p.stderr}")
    return p


@contextlib.contextmanager
def isolated(tmp: Path, state_name: str = "state"):
    """Set QUESTS_STATE_DIR and a git identity that never touches the real HOME config."""
    tmp = Path(tmp)
    cfg = tmp / "gitconfig"
    if not cfg.exists():
        # Repos this small never need maintenance, but git starts a process to find that out.
        cfg.write_text(
            "[user]\n\tname = Example User\n\temail = user@example.invalid\n"
            "[init]\n\tdefaultBranch = main\n[protocol \"file\"]\n\tallow = always\n"
            "[maintenance]\n\tauto = false\n[receive]\n\tautogc = false\n",
            encoding="utf-8",
        )
    state = tmp / state_name
    saved = dict(os.environ)
    os.environ["QUESTS_STATE_DIR"] = str(state)
    os.environ["GIT_CONFIG_GLOBAL"] = str(cfg)
    os.environ["GIT_CONFIG_NOSYSTEM"] = "1"
    os.environ["HOME"] = str(tmp / "home")
    for k in ("CLAUDE_QUESTS_REPO", "CLAUDE_BOARD_REPO", "BOARD_STATE_DIR", "GIT_SSH_COMMAND",
              "WIP_EXEMPT", "CLAUDE_CODE_ENTRYPOINT"):
        os.environ.pop(k, None)
    try:
        yield state
    finally:
        os.environ.clear()
        os.environ.update(saved)


@contextlib.contextmanager
def _template_dir():
    """A directory kept until the process exits, for a repo that tests only ever copy."""
    tmp = tempfile.TemporaryDirectory()
    atexit.register(tmp.cleanup)
    with isolated(Path(tmp.name)):
        yield Path(tmp.name)


@functools.cache
def _remote_template(branch: str | None) -> Path:
    with _template_dir() as tmp:
        remote = tmp / "remote.git"
        git(tmp, "init", "--bare", "-q", str(remote))
        if branch:
            seed = tmp / "seed"
            git(tmp, "init", "-q", str(seed))
            git(seed, "checkout", "-q", "--orphan", branch)
            (seed / "board.json").write_text('{"code_repo": "example/repo"}\n', encoding="utf-8")
            git(seed, "add", "-A")
            git(seed, "commit", "-q", "-m", "quests: init")
            git(seed, "push", "-q", str(remote), f"{branch}:refs/heads/{branch}")
        return remote


@functools.cache
def _code_template() -> Path:
    with _template_dir() as tmp:
        repo = tmp / "code"
        git(tmp, "init", "-q", str(repo))
        (repo / "README.md").write_text("Example project\n", encoding="utf-8")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "init")
        return repo


def make_remote(tmp: Path, name: str = "remote.git", branch: str | None = BRANCH) -> Path:
    """Bare repo; with a branch, seeded with an orphan commit holding board.json."""
    return Path(shutil.copytree(_remote_template(branch), Path(tmp) / name))


def make_code_repo(tmp: Path, origin: Path | str | None, name: str = "code") -> Path:
    repo = Path(shutil.copytree(_code_template(), Path(tmp) / name))
    if origin is not None:
        git(repo, "remote", "add", "origin", str(origin))
    return repo


def temp_dir():
    return tempfile.TemporaryDirectory()
