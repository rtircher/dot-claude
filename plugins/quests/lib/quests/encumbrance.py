"""Encumbrance: the opt-in cap on how many sessions a person keeps open at once."""
from __future__ import annotations

import json
import re
import shlex
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from quests import locate, settings, store, sync, views
from quests.locate import QuestsRef
from quests.store import QuestLog

OPEN_WINDOW = timedelta(hours=12)
# `claude -p` reports entrypoint `sdk-cli`; an interactive session reports `cli`.
PRINT_ENTRYPOINTS = frozenset({"sdk-cli"})
# The desktop app does not show hook stdout to the user, so the model relays the gate text.
RELAY_VIA_MODEL = True
ALIVE_FILE = "encumbrance.alive"  # touched on each Encumbrance-enabled hook run; its mtime shows the feature is live here
_KEY = "encumbrance"
OVER_MSG = "Over-encumbered ({n}/{cap}). Filed as {id}: start anyway, or archive this session to leave it queued."
UNFILED_MSG = "Over-encumbered ({n}/{cap}). Nothing could be filed: archive this session, or start anyway."
TITLE_MAX = 80
FALLBACK_TITLE = "Queued request from session {label}"
_RELAY = " Tell the user verbatim: {msg}"
_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:xox[a-z]-\S+|xapp-\S+|gh[pousr]_\S+|sk-\S+|AKIA[0-9A-Z]{16})"
    r"|[A-Za-z0-9_-]{32,}"
    r"|(?<=://)[^\s/@:]+:[^\s/@]+(?=@)"  # URL userinfo
    r"|(?i:(?<![a-z])(?:password|token|secret|key)=\S+)"
)


@dataclass
class Settings:
    enabled: bool = False
    cap: int = 3
    default_log: str | None = None  # a repo key, slug or alias


def load_settings() -> Settings:
    raw = settings.load().get(_KEY)
    if not isinstance(raw, dict):
        return Settings()
    enabled, cap, default_log = raw.get("enabled", False), raw.get("cap", 3), raw.get("default_log")
    if not (isinstance(enabled, bool) and type(cap) is int and cap >= 1
            and (default_log is None or isinstance(default_log, str))):
        return Settings()
    return Settings(enabled, cap, default_log)


def save_settings(s: Settings) -> None:
    data = settings.load()
    data[_KEY] = asdict(s)
    settings.save(data)


def is_print_mode(env: Mapping[str, str]) -> bool:
    return env.get("CLAUDE_CODE_ENTRYPOINT") in PRINT_ENTRYPOINTS


def is_exempt(env: Mapping[str, str]) -> bool:
    return env.get("WIP_EXEMPT") == "1" or is_print_mode(env)


def _fresh(hb: dict, now: datetime) -> bool:
    path = hb.get("transcript_path")
    if isinstance(path, str):
        try:
            return now - datetime.fromtimestamp(Path(path).stat().st_mtime, now.tzinfo) <= OPEN_WINDOW
        except OSError:
            pass  # a gone transcript falls back to the heartbeat's own clock
    seen = views.parse_ts(hb.get("last_seen"))
    return seen is not None and now - seen <= OPEN_WINDOW


def open_sessions(now: datetime) -> list[str]:
    """Session ids counted against the cap, any repo included."""
    out = []
    for p in sorted((locate.state_dir() / "sessions").glob("*.json")):
        try:
            hb = json.loads(p.read_text(encoding="utf-8"))
            if hb["state"] != "ended" and hb.get("exempt") is not True and _fresh(hb, now):
                out.append(hb["session"])
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return out


def touch_alive() -> None:
    path = locate.state_dir() / ALIVE_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()


def quest_passes(prompt: str, session: str, logs: list[QuestLog]) -> bool:
    """The prompt's first usable line names a live quest that nobody else owns."""
    for tid in store.ticket_ids(store.first_usable_line(prompt)):
        for qlog in logs:
            t = qlog.tickets.get(tid)
            if t is not None and t.status not in ("done", "dropped") and (t.owner is None or t.owner.session == session):
                return True
    return False


def title_from(prompt: str, label: str) -> str:
    """A quest title from the prompt's first usable line, with token-like runs redacted."""
    line = store.first_usable_line(prompt)
    return _TOKEN_RE.sub("[redacted]", line)[:TITLE_MAX] if line else FALLBACK_TITLE.format(label=label)


def file_quest(ref: QuestsRef, qlog: QuestLog | None, title: str, session: str) -> str:
    """Queue a new quest and its filing note in the hook spool, no lock; raises OSError when unwritable."""
    tid = store.new_id("t", set(qlog.tickets) if qlog else set())
    at = store.now_iso()
    sync.spool_append(ref, [
        {"op": "create_ticket", "at": at, "session": session, "id": tid, "title": title},
        {"op": "note", "at": at, "session": session, "id": tid,
         "text": f"filed by Encumbrance from session {session}"},
    ])
    return tid


def _reply(msg: str, context: str) -> dict:
    if RELAY_VIA_MODEL:
        context += _RELAY.format(msg=msg)
    return {"systemMessage": msg,
            "hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": context}}


def _read(ref: QuestsRef) -> QuestLog | None:
    try:
        return sync.read_local(ref)
    except Exception:  # noqa: BLE001 an unreadable log must not decide the gate
        return None


def _target(cwd: Path, default_log: str | None) -> QuestsRef | None:
    ref = locate.cached_ref(cwd)
    if ref is None and default_log:
        try:
            ref = locate.resolve_key(default_log)
        except locate.UnknownKey:
            return None
    return ref


def gate(prompt: str, session: str, cwd: Path, label: str, env: Mapping[str, str]) -> dict | None:
    """The hook JSON for a session's armed first prompt, or None to let it through."""
    cfg = load_settings()
    if not cfg.enabled or is_exempt(env):
        return None
    if store.ticket_ids(store.first_usable_line(prompt)):
        logs = [q for q in map(_read, locate.configured_refs()) if q is not None]
        if quest_passes(prompt, session, logs):
            return None
    n = len(open_sessions(datetime.now(timezone.utc)))
    if n <= cfg.cap:
        return None
    ref = _target(cwd, cfg.default_log)
    if ref is not None:
        try:
            tid = file_quest(ref, _read(ref), title_from(prompt, label), session)
        except OSError:
            tid = None
        if tid is not None:
            where = locate.alias(ref.key)
            return _reply(OVER_MSG.format(n=n, cap=cfg.cap, id=tid),
                          f"Encumbrance: this box is over its session cap ({n}/{cfg.cap}). The request was filed "
                          f"as {tid} in {where}. Do not begin the work until the user picks. If they say start "
                          f"anyway, run `quest take {tid} --repo {shlex.quote(ref.key)}` first.")
    return _reply(UNFILED_MSG.format(n=n, cap=cfg.cap),
                  f"Encumbrance: over the session cap ({n}/{cfg.cap}) and nothing could be filed. "
                  "Do not begin the work until the user picks.")
