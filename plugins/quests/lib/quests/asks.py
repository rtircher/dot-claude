"""Ask and answer notes on a quest. Pure; the grammar lives in ordinary log notes.

    [ask] from=<asker> prior=<status> consent=<yes|no|unknown> [supersedes=<id>,...] :: <question>
    [answer] ask=<id> by=<who> :: <answer>
    [answer-skipped] ask=<id> by=<who> :: <answer>

An ask's id is derived from its own entry (see ask_id). An ask is open until an answer naming its id
or a later ask superseding it exists, so an ask nobody has seen stays open.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

from quests import store
from quests.store import LogEntry, Ticket

ASK_TAG, ANSWER_TAG, SKIPPED_TAG = "[ask]", "[answer]", "[answer-skipped]"
CHECK_TAG, CHECK_CLOSED_TAG = "[check]", "[check-closed]"
CONSENT = ("yes", "no", "unknown")
ASKABLE = ("todo", "in_progress", "blocked")

_WHO = r"[A-Za-z0-9._-]+"
_ID = r"[0-9TZ:-]+#[0-9a-f]{4}"
_ASK_RE = re.compile(
    rf"{re.escape(ASK_TAG)} from=({_WHO}) prior=({'|'.join(ASKABLE)}) consent=({'|'.join(CONSENT)})"
    rf"(?: supersedes=({_ID}(?:,{_ID})*))? :: (.*)")


def _answer_re(tag: str) -> re.Pattern:
    return re.compile(rf"{re.escape(tag)} ask=({_ID}) by=({_WHO}) :: (.*)")


_ANSWER_RE, _SKIPPED_RE = _answer_re(ANSWER_TAG), _answer_re(SKIPPED_TAG)


class NotAskable(ValueError):
    """The quest is done or dropped, so there is nobody to wait for."""


@dataclass(frozen=True)
class Ask:
    id: str
    at: str
    first_at: str  # the oldest ask this one superseded while it was open, else its own time; the inbox age
    session: str
    asker: str  # a quest id or "coordinator"
    prior: str  # status to restore
    consent: str
    question: str
    supersedes: tuple[str, ...]
    text: str  # the note as written

    @property
    def entry(self) -> LogEntry:
        return LogEntry(self.at, self.session, self.text)


@dataclass(frozen=True)
class Skipped:
    ask: str
    by: str
    answer: str


def ask_id(at: str, session: str, question: str) -> str:
    """The timestamp and a short hash of the persisted session and the question.

    Built from the ask's own entry (timestamp, session, question), so it survives a replay behind newer notes.
    """
    digest = hashlib.sha1(f"{store.clean_session(session)}\n{question}".encode()).hexdigest()
    return f"{at}#{digest[:4]}"


def is_ask_id(text: str) -> bool:
    return re.fullmatch(_ID, text) is not None


def kind(consent: str) -> str:
    """How an ask reads to the user: `info` needs a fact, anything else needs a decision."""
    return "info" if consent == "no" else "consent"


def _one_line(text: str, what: str) -> str:
    line = " / ".join(p for p in (s.strip() for s in text.splitlines()) if p)
    if not line:
        raise ValueError(f"{what} is empty")
    return line


def _check_who(who: str, what: str) -> None:
    if not re.fullmatch(_WHO, who):
        raise ValueError(f"invalid {what} {who!r}")


def format_ask(asker: str, prior: str, consent: str, question: str, supersedes=()) -> str:
    _check_who(asker, "asker")
    if prior not in ASKABLE:
        raise ValueError(f"invalid prior {prior!r}")
    if consent not in CONSENT:
        raise ValueError(f"invalid consent {consent!r}")
    sup = f" supersedes={','.join(supersedes)}" if supersedes else ""
    return f"{ASK_TAG} from={asker} prior={prior} consent={consent}{sup} :: {_one_line(question, 'question')}"


def format_answer(ask: str, by: str, answer: str, tag: str = ANSWER_TAG) -> str:
    _check_who(by, "answerer")
    return f"{tag} ask={ask} by={by} :: {_one_line(answer, 'answer')}"


def plain_note(text: str) -> str:
    """The text of a free note, prefixed when it would otherwise parse as an ask, an answer or a check."""
    tags = (ASK_TAG, ANSWER_TAG, SKIPPED_TAG, CHECK_TAG, CHECK_CLOSED_TAG)
    return f"note: {text}" if text.startswith(tags) else text


def _scan(t: Ticket) -> tuple[list[Ask], set[str]]:
    """Every ask in log order, and the ids closed by an answer or superseded by a later ask."""
    found: list[Ask] = []
    closed: set[str] = set()
    first: dict[str, str] = {}
    for e in t.log:
        m = _ASK_RE.fullmatch(e.text)
        if m:
            asker, prior, consent, sup, question = m.groups()
            sups = tuple(sup.split(",")) if sup else ()
            aid = ask_id(e.at, e.session, question)
            live = [s for s in sups if s not in closed]  # an answered ask no longer lends its age
            first[aid] = min([first.get(s, e.at) for s in live] + [e.at])
            found.append(Ask(aid, e.at, first[aid], e.session, asker, prior, consent, question, sups, e.text))
            closed.update(sups)
            continue
        m = _ANSWER_RE.fullmatch(e.text)
        if m:
            closed.add(m.group(1))
    return found, closed


def open_asks(t: Ticket) -> list[Ask]:
    """Asks no answer has closed and no later ask has superseded, oldest first."""
    found, closed = _scan(t)
    return [a for a in found if a.id not in closed]


def skipped_answers(t: Ticket) -> list[Skipped]:
    """Answers that arrived after their ask had closed, until a later answer lands on the quest."""
    out: list[Skipped] = []
    for e in t.log:
        if m := _SKIPPED_RE.fullmatch(e.text):
            out.append(Skipped(*m.groups()))
        elif _ANSWER_RE.fullmatch(e.text):
            out.clear()
    return out


def restore_target(prior: str, owner) -> str:
    """The status an answer restores; follows who holds the quest now, not who did when it was asked."""
    if owner is None and prior == "in_progress":
        return "todo"
    if owner is not None and prior == "todo":
        return "in_progress"
    return prior


def _op(name: str, t: Ticket, at: str, session: str, **fields) -> dict:
    return {"op": name, "id": t.id, "at": at, "session": session, **fields}


def ask_ops(t: Ticket, asker: str, consent: str, question: str, at: str, session: str,
            seen: list[str] | None = None) -> list[dict]:
    """One `ask` op superseding the open asks the author saw (all of them when seen is None). NotAskable
    for a finished quest; ValueError for bad input or when the same ask is already filed."""
    if t.status not in ASKABLE:
        raise NotAskable(f"{t.id} is {t.status}; nothing asked")
    question = _one_line(question, "question")
    found, closed = _scan(t)
    open_now = [a for a in found if a.id not in closed]
    prior = open_now[0].prior if open_now and t.status == "blocked" else t.status
    text = format_ask(asker, prior, consent, question, [a.id for a in open_now if seen is None or a.id in seen])
    if ask_id(at, session, question) in {a.id for a in found}:
        raise ValueError("the same question was just asked; wait a second")
    return [_op("ask", t, at, session, text=text)]


def answer_ops(t: Ticket, ask: str, by: str, answer: str, at: str, session: str) -> list[dict]:
    """One `answer` op for the ask with this id; it lands as a skipped note if that ask has closed."""
    format_answer(ask, by, answer)  # validates by and answer before anything is journaled
    return [_op("answer", t, at, session, ask=ask, by=by, text=answer)]
