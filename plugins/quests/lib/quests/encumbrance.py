"""Encumbrance: the opt-in cap on how many sessions a person keeps open at once."""
from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from pathlib import Path

from quests import locate, settings, views

OPEN_WINDOW = timedelta(hours=12)
# `claude -p` reports entrypoint `sdk-cli`; an interactive session reports `cli`.
PRINT_ENTRYPOINTS = frozenset({"sdk-cli"})
# The desktop app does not show hook stdout to the user, so the model relays the gate text.
RELAY_VIA_MODEL = True
ALIVE_FILE = "encumbrance.alive"  # its mtime says a plugin with Encumbrance ran here
_KEY = "encumbrance"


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


def is_exempt(env: Mapping[str, str]) -> bool:
    return env.get("WIP_EXEMPT") == "1" or env.get("CLAUDE_CODE_ENTRYPOINT") in PRINT_ENTRYPOINTS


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
