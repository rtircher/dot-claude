"""The "to check" state: work that landed and waits only for the user's confirmation. Pure.

On disk the quest is `blocked` with a `[check] <what to confirm>` note, so a plugin that knows nothing of
checks shows a blocked quest and its note. A `[check-closed] <status>` note ends the check, so a later
`blocked` does not bring it back.
"""
from __future__ import annotations

from dataclasses import dataclass

from quests import asks
from quests.store import Ticket

TO_CHECK = "to_check"


@dataclass(frozen=True)
class Check:
    at: str
    confirm: str


def format_check(text: str) -> str:
    """The note for what the user is to confirm; ValueError when there is nothing to confirm."""
    return f"{asks.CHECK_TAG} {asks._one_line(text, 'check')}"


def pending(t: Ticket) -> Check | None:
    """The newest check no later note has closed, whatever the status is now."""
    for e in reversed(t.log):
        if e.text.startswith(asks.CHECK_CLOSED_TAG):
            return None
        if e.text.startswith(f"{asks.CHECK_TAG} "):
            return Check(e.at, e.text[len(asks.CHECK_TAG) + 1:])
    return None


def open_check(t: Ticket) -> Check | None:
    """The check the quest is waiting on; an open ask comes first."""
    if t.status != "blocked" or asks.open_asks(t):
        return None
    return pending(t)


def display_status(t: Ticket) -> str:
    return TO_CHECK if open_check(t) else t.status


def refusal(t: Ticket) -> str | None:
    """Why the quest cannot be marked to check, if it cannot."""
    if t.status in ("done", "dropped"):
        return f"check on {t.id} refused: it is {t.status}"
    n = len(asks.open_asks(t))
    return f"check on {t.id} refused: it has {n} open ask(s); answer them (quest answer) first" if n else None


def closed_note(status: str) -> str:
    return f"{asks.CHECK_CLOSED_TAG} {'confirmed' if status == 'done' else status}"
