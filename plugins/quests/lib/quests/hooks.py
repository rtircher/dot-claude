"""Claude Code hook handlers: heartbeats, the startup summary, and cue capture.

Every entry point swallows exceptions (logged to state_dir()/hook-errors.log) and
exits 0, so a qlog problem can never fail a session.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import sys
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path

from quests import asks, cues, encumbrance, locate, migrate, settings, store, sync, views

NO_QUESTS = 'Quests: none for this repo (say "set up quests" to create it).'
CLAIM_LINE = "Take a quest before starting work; file side quests with `quest side`."
PARK_CONTEXT = ("Quests cue: the user is parking something. File it with "
                "`quest side \"<title>\"` and confirm in one line.")
BTW_CONTEXT = "Quests cue: answer the btw first; if it turns into work, offer a ticket in one line."
SESSION_NET_BUDGET = 5.0
HOOK_LOCK_WAIT = 2.0
# Lock wait + fetch + push floor must stay under the SessionStart hook's 15 s timeout.
HOOK_SYNC_TIMEOUT = 4.0
HOOK_PUSH_MIN = 6.0
MAX_LINES = 25
_STICKY_KEYS = ("transcript_path", "exempt", "gate")
_QUESTION_RE = re.compile(r"^QUESTION:[ \t]*(\S.*)$", re.MULTILINE)
_GIT_LOCK_MARKERS = (".lock': File exists", "Another git process seems to be running")


def plugin_root() -> Path:
    env = os.environ.get("CLAUDE_PLUGIN_ROOT")
    return Path(env) if env else Path(__file__).resolve().parents[2]


def _git_out(cwd: Path, *args: str) -> str:
    try:
        p = locate.run_git(list(args), cwd, 5)
    except Exception:
        return ""
    return p.stdout.strip() if p.returncode == 0 else ""


def session_label(cwd: Path) -> str:
    cwd = Path(cwd)
    branch = _git_out(cwd, "symbolic-ref", "--short", "-q", "HEAD")
    if branch:
        name = branch.rsplit("/", 1)[-1]
        name = re.sub(r"-[0-9a-f]{6}$", "", name)
        if name:
            return name
    top = _git_out(cwd, "rev-parse", "--show-toplevel")
    return Path(top or cwd).name or "session"


def where() -> str:
    return "cloud" if os.environ.get("CLAUDE_CODE_REMOTE") == "true" else "local"


def _heartbeat_path(session: str) -> Path:
    return locate.state_dir() / "sessions" / f"{re.sub(r'[^A-Za-z0-9._-]', '_', session)}.json"


def read_heartbeat(session: str) -> dict:
    try:
        data = json.loads(_heartbeat_path(session).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def write_heartbeat(session: str, cwd: Path, state: str, **fields) -> None:
    """Later writes keep the sticky keys (transcript_path, exempt, gate) unless fields sets them."""
    if not session:
        return
    path = _heartbeat_path(session)
    path.parent.mkdir(parents=True, exist_ok=True)
    old = read_heartbeat(session)
    sticky = {k: old[k] for k in _STICKY_KEYS if k in old}
    data = {"session": session, "label": session_label(cwd), "where": where(),
            "repo_key": locate.repo_key(cwd), "state": state, "last_seen": store.now_iso(),
            **sticky, **fields}
    tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def _write_env_file(session: str, cwd: Path) -> bool:
    env_file = os.environ.get("CLAUDE_ENV_FILE")
    if not env_file:
        return False
    q = shlex.quote
    bindir = q(str(plugin_root() / "bin"))
    lines = [f"export QUESTS_SESSION_ID={q(session)}",
             f"export QUESTS_SESSION_LABEL={q(session_label(cwd))}",
             f"export QUESTS_WHERE={q(where())}",
             f'export PATH={bindir}":$PATH"']
    with open(env_file, "a", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    return True


def _summary_text(ref, session: str, push: bool = True) -> str:
    res = None
    locked = False
    try:
        res = sync.sync(ref, timeout=HOOK_SYNC_TIMEOUT, lock_wait=HOOK_LOCK_WAIT, push_min=HOOK_PUSH_MIN, push=push)
    except sync.QuestsBusy:
        pass
    except RuntimeError as e:
        # A stale git lock in the checkout: read it as is. A network retry could overrun the
        # hook timeout, and a hook killed mid-git is how stale locks appear.
        if not any(m in str(e) for m in _GIT_LOCK_MARKERS):
            raise
        _log_error("session-start sync lock")
        locked = True
    synced = bool(res and res.synced)
    d = sync.checkout_dir(ref)
    if not (d / "board.json").exists():
        return f"Quests: {ref.key} (unsynced, not fetched yet)"
    qlog = store.load_quests(d)
    sessions = views.load_sessions(locate.state_dir())
    s = views.summary(qlog, sessions, datetime.now(timezone.utc), session, synced)
    text = views.render_text(s)
    if locked:
        text = text.replace(" (unsynced)", " (unsynced: quest checkout locked by another git process)", 1)
    if res is not None and res.warnings:
        text += "".join(f"\nwarning: {w}" for w in res.warnings)
    return text


def session_start(data: dict) -> list[str]:
    session = data.get("session_id") or ""
    cwd = Path(data.get("cwd") or os.getcwd())
    try:
        fields = {"transcript_path": data.get("transcript_path"), "exempt": encumbrance.is_exempt(os.environ)}
        if data.get("source") == "startup" and "gate" not in read_heartbeat(session):
            fields["gate"] = "armed"
        write_heartbeat(session, cwd, "active", **fields)
    except Exception:
        _log_error("session-start heartbeat")
    try:
        if encumbrance.load_settings().enabled:
            encumbrance.touch_alive()
    except Exception:  # noqa: BLE001 hooks fail open on any error
        _log_error("session-start alive marker")
    wrote_env = False
    if session:
        try:
            wrote_env = _write_env_file(session, cwd)
        except Exception:
            _log_error("session-start env file")
    # One 5 s network budget for resolve and the old-board migration together.
    net_end = time.monotonic() + SESSION_NET_BUDGET
    probe = locate.Probe()
    ref = locate.resolve(cwd, deadline=net_end, probe=probe)
    note = None
    migrated = False
    # Skipped when resolve's listing already saw no old branch: a second round trip can overrun the budget.
    if ref is None and migrate.ruled_out(cwd, probe):
        migrate.mark_ruled_out(cwd)  # so the next session, which skips resolve's network, skips this too
    elif ref is None:
        # An old `board` branch is carried over once. A journal it moves is not pushed from here.
        ref, note = migrate.auto(cwd, deadline=net_end)
        migrated = ref is not None
    if ref is None:
        return [note or NO_QUESTS]
    extra = [CLAIM_LINE]
    if not wrote_env or where() == "cloud":
        extra.append(f"Quests CLI: {plugin_root() / 'bin' / 'quest'}; session: {session}")
    try:
        body = _summary_text(ref, session, push=not migrated).splitlines()
    except Exception:
        _log_error("session-start summary")
        body = [f"Quests: {ref.key} (unreadable; see hook-errors.log)"]
    if note:
        extra.insert(0, note)
    return body[:MAX_LINES - len(extra)] + extra


def prompt(data: dict) -> dict | None:
    session = data.get("session_id") or ""
    cwd = Path(data.get("cwd") or os.getcwd())
    text = data.get("prompt") or ""
    stored = read_heartbeat(session).get("gate") if session else None
    armed = stored == "armed"
    # The flag only moves armed to done, so a late session-start cannot re-arm a session that has prompted.
    write_heartbeat(session, cwd, "active", **({} if stored == "done" else {"gate": "done"}))
    gated = None
    if armed:  # marked done before gating so an error or early return cannot re-run the gate on the next prompt
        try:
            gated = encumbrance.gate(text, session, cwd, session_label(cwd), os.environ)
        except Exception:  # noqa: BLE001 hooks fail open on any error
            _log_error("prompt gate")
    cue = {"park": PARK_CONTEXT, "btw": BTW_CONTEXT}.get(cues.match(text))
    if gated is None and cue is None:
        return None
    if gated is None:
        return {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": cue}}
    if cue is not None:
        gated["hookSpecificOutput"]["additionalContext"] += "\n" + cue
    return gated


def stop(data: dict) -> None:
    """Opt-in: file a worker's final `QUESTION:` line as an ask on its one in-progress quest."""
    asks_cfg = settings.load().get("asks")
    if not isinstance(asks_cfg, dict) or asks_cfg.get("stop_hook") is not True:
        return
    session = data.get("session_id") or ""
    message = data.get("last_assistant_message")
    if not session or not isinstance(message, str):
        return
    questions = _QUESTION_RE.findall(message)
    if not questions:
        return
    owned = []
    # One read_local per log inside the 5 s Stop timeout; fine for a few logs, index the ask quest by session past ~20.
    for ref in locate.configured_refs():
        try:
            qlog = sync.read_local(ref)
        except Exception:  # one unreadable log must not hide a question owed on another
            _log_error(f"stop ask: reading {ref.key}")
            continue
        if qlog is None:
            continue
        owned += [(ref, t) for t in views.held_by(qlog, session)]
    if len(owned) != 1:
        return
    ref, t = owned[0]
    sync.spool_append(ref, asks.ask_ops(t, asker=t.id, consent="unknown", question=questions[-1].strip(),
                                        at=store.now_iso(), session=session))


def _log_error(event: str) -> None:
    try:
        path = locate.state_dir() / "hook-errors.log"
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(f"{store.now_iso()} {event}\n{traceback.format_exc()}\n")
    except Exception:
        pass


def main(argv: list[str]) -> int:
    event = argv[0] if argv else ""
    try:
        try:
            data = json.load(sys.stdin)
        except ValueError:
            data = {}
        if not isinstance(data, dict):
            data = {}
        cwd = Path(data.get("cwd") or os.getcwd())
        if event == "session-start":
            print("\n".join(session_start(data)))
        elif event == "prompt":
            out = prompt(data)
            if out is not None:
                print(json.dumps(out))
        elif event in ("stop", "end"):
            write_heartbeat(data.get("session_id") or "", cwd,
                            "waiting" if event == "stop" else "ended")
            if event == "stop":
                try:
                    stop(data)
                except Exception:  # noqa: BLE001 hooks fail open on any error
                    _log_error("stop ask")
    except Exception:
        _log_error(event)
    return 0
