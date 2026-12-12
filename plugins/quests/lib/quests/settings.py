"""Machine-local plugin settings, kept in state_dir()/settings.json."""
from __future__ import annotations

import json
from pathlib import Path

from quests import locate


def _path() -> Path:
    return locate.state_dir() / "settings.json"


def load() -> dict:
    try:
        data = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}
