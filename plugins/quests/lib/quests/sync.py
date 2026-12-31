"""Journaled sync: every change is an op replayed onto the remote tip."""
from __future__ import annotations

import fcntl
import json
import os
import subprocess
import tarfile
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from quests import gitutil, locate, ops, store
from quests.locate import QuestsRef, slug, state_dir

MAX_ATTEMPTS = 5
# An interrupted push can still land, so a push gets at least this long by default.
PUSH_MIN = 10.0
# Outlasts the longest default hold: 5 s fetch, PUSH_MIN push, local git.
LOCK_WAIT = 20.0
# Git runs in the checkout only under the per-repo lock, so an older index.lock is a killed git's;
# the age guard spares a git someone runs by hand there.
STALE_INDEX_LOCK = 60.0
_NO_HOOKS = ["-c", "core.hooksPath=/dev/null"]
_FALLBACK_IDENTITY = ["-c", "user.name=quests", "-c", "user.email=quests@users.noreply.invalid"]
# Hooks spool these without the log lock. A replayed ask is skipped, a replayed create_ticket is a no-op,
# a replayed note repeats one line at worst, and a landed op applies only on the marker it was made from.
SPOOLABLE = ("ask", "create_ticket", "note", "landed")
_REJECTED = ("rejected", "non-fast-forward", "fetch first")


class QuestsBusy(Exception):
    """Another process held the quests lock for too long."""


@dataclass
class SyncResult:
    synced: bool
    warnings: list[str] = field(default_factory=list)
    # Set when pending ops were left unapplied because the log format is newer than ours.
    too_new: int | None = None
    fetched: bool = False  # the fetch succeeded, whatever happened to the push


def run_git(args, cwd, timeout=None):
    return gitutil.run_git(args, cwd, timeout)


def checkout_dir(ref: QuestsRef) -> Path:
    return state_dir() / "checkouts" / slug(ref.key)


def _synced_path(ref: QuestsRef) -> Path:
    return state_dir() / "journal" / f"{slug(ref.key)}.synced"


def _journal_path(ref: QuestsRef) -> Path:
    return state_dir() / "journal" / f"{slug(ref.key)}.jsonl"


def _spool_path(ref: QuestsRef) -> Path:
    return state_dir() / "journal" / f"{slug(ref.key)}.hooks.jsonl"


def _lock(ref: QuestsRef, wait: float | None = None):
    return lock_slug(slug(ref.key), wait)


@contextmanager
def lock_slug(name: str, wait: float | None = None):
    """The per-repo lock, by slug (the journal file stem), for callers without a ref."""
    path = state_dir() / "locks" / f"{name}.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+") as fh:
        end = time.monotonic() + (LOCK_WAIT if wait is None else wait)
        while True:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= end:
                    raise QuestsBusy(f"quests lock busy: {path}")
                time.sleep(0.05)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def _read_journal(ref: QuestsRef) -> tuple[list[dict], list[str]]:
    return _read_ops(_journal_path(ref))


def _read_ops(path: Path) -> tuple[list[dict], list[str]]:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return [], []
    return _parse_ops(text)


def _parse_ops(text: str) -> tuple[list[dict], list[str]]:
    items: list[dict] = []
    warnings: list[str] = []
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            op = json.loads(line)
        except ValueError:
            warnings.append("skipped unreadable journal line")
            continue
        if isinstance(op, dict):
            items.append(op)
        else:
            warnings.append("skipped malformed journal entry")
    return items, warnings


class _Deadline:
    """Budget for the network calls of one sync/submit (R11); a push may run past it to its floor."""

    def __init__(self, timeout: float):
        self.end = time.monotonic() + timeout

    def net(self, args, cwd, floor: float = 0.0):
        """Run a network git call with the remaining budget (at least `floor`); None on timeout or OS failure."""
        left = max(self.end - time.monotonic(), floor)
        if left <= 0:
            return None
        try:
            return run_git(args, cwd, left)
        except (subprocess.TimeoutExpired, OSError):
            return None


def _local(args, cwd, check=True):
    p = run_git(args, cwd, None)
    if check and p.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {p.stderr.strip()}")
    return p


def _commit_ops(cwd: Path, journal: list[dict], warnings: list[str], commit: bool,
                own: tuple = ()) -> list[ops.Rejected]:
    """Apply the journal to the checkout. A status change the log refuses because of its asks leaves the
    journal so it can never apply later: an op in `own` (its caller reports the refusal) just goes, any
    other is replaced by a note recording the refusal. Those refusals are returned."""
    refused: list[ops.Rejected] = []
    kept: list[dict] = []
    ident: list[str] = []
    if commit:
        email = _local(["config", "user.email"], cwd, check=False).stdout.strip()
        if not email:
            ident = _FALLBACK_IDENTITY
    for op in journal:
        res = ops.apply_op(cwd, op)
        warnings += res
        mine = [w for w in res if isinstance(w, ops.Rejected) and w.op is op and w.ask]
        if mine:
            refused.append(mine[0])
            if op in own:
                continue
            op = ops.refusal_note(mine[0])
            warnings += ops.apply_op(cwd, op)
        kept.append(op)
        if not commit:
            continue
        if not _local(["status", "--porcelain"], cwd).stdout.strip():
            continue
        _local(["add", "-A"], cwd)
        msg = f"quests: {op.get('op', 'op')} {op.get('id', '')}".rstrip()
        _local([*_NO_HOOKS, *ident, "-c", "commit.gpgsign=false", "commit", "-q", "--no-verify", "-m", msg], cwd)
    journal[:] = kept
    return refused


def _too_new(cwd: Path, journal: list[dict]) -> int | None:
    """The log's format when pending ops must not be applied to it, else None."""
    if not journal:
        return None
    n = store.read_format(cwd)
    return n if n > store.FORMAT else None


def _reset_to_remote(cwd: Path, branch: str) -> bool:
    ref = f"refs/remotes/origin/{branch}"
    if _local(["show-ref", "--verify", "--quiet", ref], cwd, check=False).returncode != 0:
        return False
    _local([*_NO_HOOKS, "checkout", "-q", "-f", "-B", branch, ref], cwd)
    _local(["clean", "-fdq"], cwd)
    return True


def _at_remote_tip(cwd: Path, branch: str) -> bool:
    head = _local(["rev-parse", "HEAD"], cwd).stdout.strip()
    tip = _local(["rev-parse", f"refs/remotes/origin/{branch}"], cwd).stdout.strip()
    return head == tip


def _ensure_checkout(ref: QuestsRef, dl: _Deadline) -> tuple[Path, bool]:
    cwd = checkout_dir(ref)
    if (cwd / ".git").exists():
        cur = _local(["config", "--get", "remote.origin.url"], cwd, check=False).stdout.strip()
        if cur != ref.url:
            _local(["remote", "set-url", "origin", ref.url], cwd)
        return cwd, True
    existed = cwd.exists()
    cwd.parent.mkdir(parents=True, exist_ok=True)
    p = dl.net([*_NO_HOOKS, "clone", "-q", "--single-branch", "--branch", ref.branch, ref.url, str(cwd)], None)
    if p is None or p.returncode != 0:
        if not existed and cwd.exists():
            import shutil

            shutil.rmtree(cwd, ignore_errors=True)
        return cwd, False
    return cwd, True


def _clear_journal(ref: QuestsRef, journal: list[dict]) -> None:
    """Empty the journal once its ops are on the remote, keeping those only a newer version can apply."""
    _rewrite_journal(ref, [op for op in journal if ops.from_newer_version(op)])


def _rewrite_journal(ref: QuestsRef, journal: list[dict]) -> None:
    """Replace the journal whole; a reader never sees a partial file and a kill keeps the old one."""
    path = _journal_path(ref)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text("".join(json.dumps(op, ensure_ascii=False) + "\n" for op in journal), encoding="utf-8")
    os.replace(tmp, path)


def _drop_stale_index_lock(cwd: Path) -> None:
    lock = cwd / ".git" / "index.lock"
    try:
        if time.time() - lock.stat().st_mtime > STALE_INDEX_LOCK:
            lock.unlink()
    except FileNotFoundError:
        pass


@contextmanager
def _spool_flock(ref: QuestsRef):
    """A short exclusive flock on the spool file itself, never the per-log lock."""
    path = _spool_path(ref)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+", encoding="utf-8", errors="replace") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield fh
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def spool_append(ref: QuestsRef, ops: list[dict]) -> None:
    """Queue ops for the next sync without the per-log lock; raises OSError when the spool is unwritable."""
    bad = [op.get("op") for op in ops if op.get("op") not in SPOOLABLE]
    if bad:
        raise ValueError(f"ops not replayable from the spool: {bad}")
    data = "".join(json.dumps(op, ensure_ascii=False) + "\n" for op in ops)
    with _spool_flock(ref) as fh:
        fh.seek(0, 2)
        size = fh.tell()
        if size:
            fh.seek(size - 1)
            if fh.read(1) != "\n":
                data = "\n" + data  # a torn last line must not swallow the new ops
        fh.write(data)
        fh.flush()


def _drain_spool(ref: QuestsRef) -> None:
    """Move the spool into the journal; the caller holds the per-log lock.

    A crash between the append and the truncate replays the ops once more, which the ops tolerate.
    """
    if not _spool_path(ref).exists():
        return
    with _spool_flock(ref) as fh:
        fh.seek(0)
        data = fh.read()
        if not data.strip():
            return
        if not data.endswith("\n"):
            data += "\n"
        journal = _journal_path(ref)
        journal.parent.mkdir(parents=True, exist_ok=True)
        with open(journal, "a", encoding="utf-8") as out:
            out.write(data)
            out.flush()
        fh.truncate(0)


def last_sync(ref: QuestsRef) -> datetime | None:
    """When a fetch last succeeded, or None when none has (a failed fetch still rewrites FETCH_HEAD)."""
    try:
        mtime = _synced_path(ref).stat().st_mtime
    except OSError:
        return None
    return datetime.fromtimestamp(mtime, timezone.utc)


def read_local(ref: QuestsRef, timeout: float | None = None) -> store.QuestLog | None:
    """The fetched remote tip with the journal and spool replayed; never reads the checkout's working tree.
    Raises TimeoutExpired when git takes longer than timeout."""
    cwd = checkout_dir(ref)
    branch = f"refs/remotes/origin/{ref.branch}"
    if not (cwd / ".git").exists():
        return None
    # Spool, then journal, then the tip: a sync in between repeats ops instead of dropping them.
    spooled = _parse_ops(_read_spool_shared(ref))[0]
    journaled = _read_journal(ref)[0]
    with tempfile.TemporaryDirectory() as tmp:
        tar = Path(tmp) / "tip.tar"
        if run_git(["archive", "--format=tar", "-o", str(tar), branch], cwd, timeout).returncode != 0:
            return None
        root = Path(tmp) / "tree"
        root.mkdir()
        try:
            with tarfile.open(tar) as tf:
                tf.extractall(root, filter="data")
        except (tarfile.TarError, TypeError):
            return None
        if store.read_format(root) <= store.FORMAT:
            for op in journaled + spooled:
                ops.apply_op(root, op)
        return store.load_quests(root)


def _read_spool_shared(ref: QuestsRef) -> str:
    try:
        with open(_spool_path(ref), encoding="utf-8", errors="replace") as fh:
            fcntl.flock(fh, fcntl.LOCK_SH)
            try:
                return fh.read()
            finally:
                fcntl.flock(fh, fcntl.LOCK_UN)
    except FileNotFoundError:
        return ""


def _sync(ref: QuestsRef, timeout: float, push_min: float, push: bool = True,
          dl: _Deadline | None = None, own: tuple = (), at_tip: bool = False) -> SyncResult:
    """at_tip: the caller fetched under this same lock, so the first attempt builds on that fetch."""
    dl = dl or _Deadline(timeout)
    _drain_spool(ref)
    journal, jwarn = _read_journal(ref)
    cloning = not (checkout_dir(ref) / ".git").exists()
    cwd, ok = _ensure_checkout(ref, dl)
    if not ok:
        return SyncResult(False, ["quests remote unreachable"])
    at_tip = at_tip or cloning
    _drop_stale_index_lock(cwd)
    last_warnings: list[str] = []
    refused: list[ops.Rejected] = []  # refusals recorded by an earlier attempt still belong in the result
    for attempt in range(MAX_ATTEMPTS):
        warnings = list(jwarn) + refused
        if attempt or not at_tip:
            fetched = dl.net(["fetch", "-q", "origin", f"+refs/heads/{ref.branch}:refs/remotes/origin/{ref.branch}"],
                             cwd)
            if fetched is None or fetched.returncode != 0:
                return _offline(cwd, ref, journal, warnings, own)
        _synced_path(ref).parent.mkdir(parents=True, exist_ok=True)
        _synced_path(ref).touch()
        if not _reset_to_remote(cwd, ref.branch):
            return SyncResult(False, warnings + ["quests branch missing on remote"], fetched=True)
        newer = _too_new(cwd, journal)
        if newer:
            return SyncResult(False, warnings, too_new=newer, fetched=True)
        fresh = _commit_ops(cwd, journal, warnings, commit=True, own=own)
        if fresh:
            refused += fresh
            _rewrite_journal(ref, journal)
        last_warnings = warnings
        if all(ops.from_newer_version(op) for op in journal):
            return SyncResult(True, warnings, fetched=True)  # nothing this version can push
        if not push:
            # Read-only caller: show the pending ops, leave the push to the next normal sync.
            _reset_to_remote(cwd, ref.branch)
            _commit_ops(cwd, journal, [], commit=False)  # the same warnings as above
            return SyncResult(False, warnings, fetched=True)
        if _at_remote_tip(cwd, ref.branch):
            # Every op is already on the remote, e.g. an earlier push landed but timed out.
            _clear_journal(ref, journal)
            return SyncResult(True, warnings, fetched=True)
        pushed = dl.net(["push", "-q", "origin", f"HEAD:refs/heads/{ref.branch}"], cwd, floor=push_min)
        if pushed is not None and pushed.returncode == 0:
            _clear_journal(ref, journal)
            return SyncResult(True, warnings, fetched=True)
        if pushed is None or not any(w in pushed.stderr for w in _REJECTED):
            return SyncResult(False, last_warnings + ["quests push failed; changes kept locally"], fetched=True)
    return SyncResult(False, last_warnings + ["quests push kept being rejected; changes kept locally"], fetched=True)


def _offline(cwd: Path, ref: QuestsRef, journal: list[dict], warnings: list[str], own: tuple = ()) -> SyncResult:
    if _reset_to_remote(cwd, ref.branch):
        newer = _too_new(cwd, journal)
        if newer:
            return SyncResult(False, warnings, too_new=newer)
        fresh = _commit_ops(cwd, journal, warnings, commit=False, own=own)
        if fresh:
            _rewrite_journal(ref, journal)
    return SyncResult(False, warnings)


def submit(ref: QuestsRef, op: dict | list[dict], timeout: float = 5, lock_wait: float | None = None,
           push_min: float = PUSH_MIN) -> SyncResult:
    with _lock(ref, lock_wait):
        items = [op] if isinstance(op, dict) else op
        _append_journal(ref, items)
        return _sync(ref, timeout, push_min, own=tuple(items))


def _append_journal(ref: QuestsRef, items: list[dict]) -> None:
    """Append behind anything already spooled, so a hook's earlier op never replays after this one."""
    _drain_spool(ref)
    path = _journal_path(ref)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        for item in items:
            fh.write(json.dumps(item, ensure_ascii=False) + "\n")


def submit_built(ref: QuestsRef, build, timeout: float = 5, lock_wait: float | None = None,
                 push_min: float = PUSH_MIN):
    """Decide ops from the freshest state, then journal and push them, all under the per-log lock.

    build(qlog, fetched) gets the fetched tip with the spool and journal applied (None when nothing
    has been fetched); fetched is False when the fetch failed and qlog is the last known state. It
    returns (ops, info). Returns (SyncResult, info, fetched, sent): the result of the push pass, with the
    first pass's warnings merged in, or of the first pass alone when build chose no ops (sent False).
    """
    with _lock(ref, lock_wait):
        dl = _Deadline(timeout)  # one budget for both passes keeps the lock hold bounded
        first = _sync(ref, timeout, push_min, push=False, dl=dl)
        fetched = first.fetched
        d = checkout_dir(ref)
        qlog = store.load_quests(d) if (d / "board.json").exists() else None
        try:
            items, info = build(qlog, fetched)
        except Exception as e:
            e.first_warnings = first.warnings
            raise
        if not items:
            return first, info, fetched, False
        _append_journal(ref, items)
        last = _sync(ref, timeout, push_min, dl=dl, own=tuple(items), at_tip=fetched)
        last.warnings = [w for w in first.warnings if w not in last.warnings] + last.warnings
        return last, info, fetched, True


def sync(ref: QuestsRef, timeout: float = 5, lock_wait: float | None = None,
         push_min: float = PUSH_MIN, push: bool = True) -> SyncResult:
    with _lock(ref, lock_wait):
        return _sync(ref, timeout, push_min, push)
