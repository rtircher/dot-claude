"""Journaled quest log operations. Replayable onto any tip; no git, no network."""
from __future__ import annotations

import copy
from pathlib import Path

from quests import asks, checks, store, views
from quests.store import Goal, LogEntry, Owner, Ticket


def entry_for(op: dict, text: str) -> LogEntry:
    """The log entry an op writes for text; the session is as stored, so replays compare equal."""
    return LogEntry(op["at"], store.clean_session(op["session"]), text)


def _log(t: Ticket, op: dict, text: str) -> None:
    """Append the note unless an identical entry exists."""
    entry = entry_for(op, text)
    if entry not in t.log:
        t.log.append(entry)


_STATUSES = ("todo", "in_progress", "blocked", "done", "dropped")
_REQUIRED = {
    "create_goal": ("id", "title"),
    "create_ticket": ("id", "title"),
    "claim": ("id", "owner"),
    "release": ("id",),
    "set_status": ("id", "status"),
    "note": ("id", "text"),
    "check": ("id", "text"),
    "ask": ("id", "text"),
    "answer": ("id", "ask", "by", "text"),
    "add_link": ("id", "link"),
    "set_goal": ("id", "goal"),
    "retitle_ticket": ("id", "title"),
    "retitle_goal": ("id", "title"),
    "move_goal": ("id", "to"),
    "move_ticket": ("id", "to"),
    "landed": ("commit", "commit_at", "prev"),
}
RANK_STEP = 1000
# The first rank written needs log format 2; older clients would drop the key on rewrite.
RANK_FORMAT = 2
# The first ask written needs log format 3; older clients replay without the ask rules.
ASK_FORMAT = 3
_OWNER_KEYS = ("session", "label", "claimed_at")


def _owner(d: dict) -> Owner:
    return Owner(d["session"], d["label"], d.get("where", "local"), d["claimed_at"])


class Rejected(str):
    """A warning that says the op itself was refused, with the op for the caller to match.

    `ask` marks an AskRefusal: the op leaves the journal."""

    def __new__(cls, text: str, op: dict, ask: bool = False):
        self = super().__new__(cls, text)
        self.op = op
        self.ask = ask
        return self


class AskRefusal(str):
    """A handler's refusal of an op that must never apply later: asks on the quest, a check on a closed one, or
    the confirmation of a check that is gone."""


def from_newer_version(op: dict) -> bool:
    """Whether op names an operation this version does not have."""
    name = op.get("op")
    return isinstance(name, str) and name not in _HANDLERS


def apply_op(root: Path, op: dict) -> list[str]:
    res = _apply(Path(root), op)
    if str(op.get("op", "")).startswith("move_") or op.get("op") in ("set_status", "check"):
        res = [Rejected(w, op, isinstance(w, AskRefusal)) for w in res]  # these ops have no warnings but refusals
    return res


def _apply(root: Path, op: dict) -> list[str]:
    name = op.get("op")
    if from_newer_version(op):
        return [f"unknown op: {name} (kept until the quests plugin here is updated)"]
    handler = _HANDLERS.get(name)
    if handler is None:
        return [f"unknown op: {name}"]
    missing = [k for k in ("at", "session") + _REQUIRED[name] if k not in op]
    if name == "claim" and not missing:
        if not isinstance(op["owner"], dict):
            missing = ["owner"]
        else:
            missing = [f"owner.{k}" for k in _OWNER_KEYS if k not in op["owner"]]
    if missing:
        return [f"{name}: missing field(s) {', '.join(missing)}"]
    if name == "set_status" and op["status"] not in _STATUSES:
        return [f"set_status: invalid status {op['status']!r}"]
    qlog = store.load_quests(root)
    return handler(root, qlog, op)


def _create_goal(root, qlog, op):
    if op["id"] in qlog.goals:
        return []
    store.write_goal(root, Goal(op["id"], op["title"], op.get("order", 0), list(op.get("links") or [])))
    return []


def _bottom_rank(qlog, goal, exclude=None):
    """Rank that puts a ticket last in its group, or None while the group has no ranks."""
    ranks = [t.rank for t in qlog.tickets.values()
             if t.goal == goal and t.id != exclude and t.rank is not None]
    return max(ranks) + RANK_STEP if ranks else None


def _create_ticket(root, qlog, op):
    if op["id"] in qlog.tickets:
        return []
    t = Ticket(
        id=op["id"], title=op["title"], status="todo", goal=op.get("goal"),
        parent=op.get("parent"), blocked_by=[], owner=None,
        links=list(op.get("links") or []), created=op["at"], updated=op["at"],
        log=[LogEntry(op["at"], op["session"], "created")],
        rank=_bottom_rank(qlog, op.get("goal")),
    )
    store.write_ticket(root, t)
    return []


def _with_ticket(fn):
    def handler(root, qlog, op):
        t = qlog.tickets.get(op["id"])
        if t is None:
            return [f"{op['op']}: unknown ticket {op['id']}"]
        before = copy.deepcopy(t)
        warnings = fn(t, op)
        if warnings and t == before:
            return warnings  # rejected without any change
        store.write_ticket(root, t)
        return warnings
    return handler


def _claim(t, op, seq):
    if t.status in ("done", "dropped"):
        return [f"claim on {t.id} ignored: ticket is {t.status}"]
    behind = _superseded_by_check(t, op)
    if behind is not None:
        return behind
    new =_owner(op["owner"])
    cur = t.owner
    if cur is not None and cur.session != new.session:
        if op.get("takeover_from") == cur.session:
            _log(t, op, f"claim taken over from {cur.label}")
        else:
            _log(t, op, f"claim by {op['session']} lost to {cur.label}")
            t.updated = op["at"]
            return [f"claim on {t.id} by {op['session']} lost to {cur.label}"]
    if cur is not None and cur.session == new.session and cur.claimed_at == new.claimed_at:
        new.seq = cur.seq  # the same claim replayed
    else:
        new.seq = seq
    t.owner = new
    if t.status == "todo" or (t.status == "blocked" and not asks.open_asks(t)):
        t.status = "in_progress"  # a quest with an open ask stays blocked until it is answered
    _close_check(t, op, t.status)
    t.updated = op["at"]
    return []


def _superseded_by_check(t: Ticket, op: dict) -> list[str] | None:
    """The warnings for an op made before the quest's check, which must not apply; None when it may.

    A replay of an op that already landed must not undo that check, which would not be re-applied: its
    note is already in the log. Such a replay is silent when the op left a note of its own, and otherwise
    looks the same as an op that never landed.
    """
    check = checks.pending(t)
    if check is None or check.at <= op["at"]:
        return None
    session = store.clean_session(op["session"])
    if any((e.at, e.session) == (op["at"], session) and e.text.startswith(asks.CHECK_CLOSED_TAG) for e in t.log):
        return []
    what = "claim" if op["op"] == "claim" else "status change"
    return [Rejected(f"{what} on {t.id} ignored: it has been to check since {check.at}, "
                     f"after this change was made: {check.confirm}", op)]


def _close_check(t: Ticket, op: dict, status: str) -> None:
    # Appended even if an identical close exists: only the newest check note counts.
    if checks.pending(t):
        t.log.append(entry_for(op, checks.closed_note(status)))


def _claim_handler(root, qlog, op):
    seq = 1 + max((x.owner.seq for x in qlog.tickets.values() if x.owner is not None), default=0)
    return _with_ticket(lambda t, o: _claim(t, o, seq))(root, qlog, op)


@_with_ticket
def _release(t, op):
    t.owner = None
    if t.status == "in_progress":
        t.status = "todo"
    t.updated = op["at"]
    return []


@_with_ticket
def _set_status(t, op):
    """Move the quest. An open ask keeps it blocked, as for a claim. A forced change closes only the
    asks its author saw (`seen_asks`) and is refused whole when another ask is open. done and dropped
    apply even behind a newer check, so a confirmation made offline is not lost. A change marked
    `confirm` answers a check, so it is refused once the quest is no longer to check."""
    if op.get("confirm") and t.status != op["status"] and not checks.open_check(t):
        return [AskRefusal(f"confirmation of {t.id} refused: it is no longer to check (it is {t.status})")]
    behind = None if op["status"] in ("done", "dropped") else _superseded_by_check(t, op)
    if behind is not None:
        return behind
    open_now = asks.open_asks(t) if op["status"] != "blocked" else []
    if open_now and not op.get("force"):
        return [AskRefusal(f"status change on {t.id} refused: it has {len(open_now)} open ask(s); "
                           f"answer them (quest answer) or pass --force")]
    unseen = [a for a in open_now if a.id not in op.get("seen_asks", [])]
    if unseen:
        listed = "; ".join(f'{a.id} "{a.question}"' for a in unseen)
        return [AskRefusal(f"forced status change on {t.id} refused: it would close ask(s) not seen when it was "
                           f"made: {listed}; read them in quest inbox, then retry")]
    for a in open_now:
        _log(t, op, asks.format_answer(a.id, "status", f"closed by status {op['status']}"))
    _close_check(t, op, op["status"])
    t.status = op["status"]
    if t.status in ("done", "dropped"):
        t.owner = None
    t.updated = op["at"]
    return []


@_with_ticket
def _note(t, op):
    _log(t, op, asks.plain_note(op["text"]))
    t.updated = op["at"]
    return []


@_with_ticket
def _check(t, op):
    """Block the quest, unowned, until the user confirms the work."""
    entry = entry_for(op, checks.format_check(op["text"]))
    if entry in t.log:
        return []  # a replay, possibly behind the note that closed this check
    refused = checks.refusal(t)
    if refused:
        return [AskRefusal(refused)]
    t.log.append(entry)
    t.status = "blocked"
    t.owner = None
    t.updated = op["at"]
    return []


def _ask_handler(root, qlog, op):
    res = _with_ticket(_ask)(root, qlog, op)
    if not res and store.log_format(qlog.meta) < ASK_FORMAT:
        store.write_meta(root, {**qlog.meta, "format": ASK_FORMAT})
    return res


def _ask(t, op):
    """File the ask; the quest blocks while it is open, so a replay behind its answer blocks nothing."""
    _log(t, op, op["text"])
    if t.status in asks.ASKABLE and entry_for(op, op["text"]) in [a.entry for a in asks.open_asks(t)]:
        t.status = "blocked"
    t.updated = op["at"]
    return []


def refusal_note(refused: "Rejected") -> dict:
    """The note op that replaces a refused op in the journal, so the refusal stays in the quest log."""
    op = refused.op
    return {"op": "note", "id": op.get("id", ""), "at": op.get("at") or store.now_iso(),
            "session": op.get("session") or "cli", "text": str(refused)}


def _answer_notes(op: dict) -> tuple[str, str]:
    """The notes an answer op writes: as an answer, and as a skipped answer."""
    return (asks.format_answer(op["ask"], op["by"], op["text"]),
            asks.format_answer(op["ask"], op["by"], op["text"], asks.SKIPPED_TAG))


def answer_outcome(t: Ticket, op: dict) -> str | None:
    """How an answer op landed on t: "answered", "skipped", or None when it has not."""
    answered, skipped = _answer_notes(op)
    if entry_for(op, answered) in t.log:
        return "answered"
    return "skipped" if entry_for(op, skipped) in t.log else None


@_with_ticket
def _answer(t, op):
    """Close the ask the answer names. Naming an ask that has closed keeps the answer as a skipped note.

    The quest leaves `blocked` only when this answer closes the last open ask.
    """
    if answer_outcome(t, op):
        return []  # a replay of an answer that already landed
    answered, skipped = _answer_notes(op)
    target = next((a for a in asks.open_asks(t) if a.id == op["ask"]), None)
    t.updated = op["at"]
    if target is None:
        _log(t, op, skipped)
        return [f"answer on {t.id} for {op['ask']} was kept as a skipped note: that ask had already closed"]
    _log(t, op, answered)
    if t.status == "blocked" and not asks.open_asks(t):
        t.status = asks.restore_target(target.prior, t.owner)
    return []


@_with_ticket
def _add_link(t, op):
    if op["link"] not in t.links:
        t.links.append(op["link"])
    t.updated = op["at"]
    return []


def _retitle_ticket(root, qlog, op):
    def apply(t, op):
        _log(t, op, f'retitled from "{t.title}"')
        t.title = op["title"]
        t.updated = op["at"]
        return []

    t = qlog.tickets.get(op["id"])
    if t is not None and t.title == op["title"]:
        return []  # same title: nothing to write, nothing to log
    return _with_ticket(apply)(root, qlog, op)


def _retitle_goal(root, qlog, op):
    g = qlog.goals.get(op["id"])
    if g is None:
        return [f"retitle_goal: unknown main quest {op['id']}"]
    if g.title != op["title"]:
        g.title = op["title"]
        store.write_goal(root, g)
    return []


def _set_goal(root, qlog, op):
    t = qlog.tickets.get(op["id"])
    if t is None:
        return [f"set_goal: unknown ticket {op['id']}"]
    if t.goal != op["goal"]:
        t.rank = _bottom_rank(qlog, op["goal"], exclude=t.id)
    t.goal = op["goal"]
    t.updated = op["at"]
    store.write_ticket(root, t)
    return []


def _target(op):
    """(kind, other id or None) from a move op's `to`, or an error string."""
    to = op["to"]
    if to in ("top", "bottom", "up", "down"):
        return to, None
    if isinstance(to, dict) and len(to) == 1:
        (kind, other), = to.items()
        if kind in ("before", "after") and isinstance(other, str):
            return kind, other
    return f"{op['op']}: invalid target {to!r}"


def _place(order, tid, kind, other, active):
    """`order` with tid moved per kind; up and down step past the nearest id in `active`."""
    rest = [x for x in order if x != tid]
    here = order.index(tid)
    if kind == "top":
        i = 0
    elif kind == "bottom":
        i = len(rest)
    elif kind in ("before", "after"):
        if other == tid:
            return order
        i = rest.index(other) + (kind == "after")
    elif kind == "up":
        prev = [x for x in order[:here] if x in active]
        if not prev:
            return order
        i = rest.index(prev[-1])
    else:
        nxt = [x for x in order[here + 1:] if x in active]
        if not nxt:
            return order
        i = rest.index(nxt[0]) + 1
    return rest[:i] + [tid] + rest[i:]


def _move_goal(root, qlog, op):
    tgt = _target(op)
    if isinstance(tgt, str):
        return [tgt]
    kind, other = tgt
    if op["id"] not in qlog.goals:
        return [f"move_goal: unknown main quest {op['id']}"]
    if other is not None and other not in qlog.goals:
        return [f"move_goal: unknown main quest {other}"]
    ids = [g.id for g in sorted(qlog.goals.values(), key=lambda g: (g.order, g.id))]
    new = _place(ids, op["id"], kind, other, set(ids))
    if new == ids:
        return []
    for n, gid in enumerate(new, 1):
        if qlog.goals[gid].order != n:
            qlog.goals[gid].order = n
            store.write_goal(root, qlog.goals[gid])
    return []


def _move_ticket(root, qlog, op):
    """Reorder within the ticket's main quest. Ranks are written for the whole group, in its
    current effective order, then the ticket is placed. done and dropped tickets keep a place
    in the group; up and down step past the nearest ready sibling so the move shows in next up."""
    tgt = _target(op)
    if isinstance(tgt, str):
        return [tgt]
    kind, other = tgt
    t = qlog.tickets.get(op["id"])
    if t is None:
        return [f"move_ticket: unknown ticket {op['id']}"]
    if other is not None:
        o = qlog.tickets.get(other)
        if o is None:
            return [f"move_ticket: unknown ticket {other}"]
        if o.goal != t.goal:
            return [f"move_ticket: {other} is in a different main quest than {t.id}"]
    group = sorted((x for x in qlog.tickets.values() if x.goal == t.goal), key=store.ticket_key)
    ids = [x.id for x in group]
    # Step past what "next up" shows (ready quests), so a move is always visible there.
    active = {x.id for x in group if views.is_ready(qlog, x)}
    new = _place(ids, t.id, kind, other, active)
    if new == ids:
        return []
    for n, tid in enumerate(new, 1):
        x = qlog.tickets[tid]
        if x.rank != n * RANK_STEP:
            x.rank = n * RANK_STEP
            store.write_ticket(root, x)
    if store.log_format(qlog.meta) < RANK_FORMAT:
        store.write_meta(root, {**qlog.meta, "format": RANK_FORMAT})
    return []


def _landed(root, qlog, op):
    """Move the landed marker from `prev` to `commit`. Any other current marker means another session
    moved it first, or this is a replay: nothing changes and nobody needs to hear about it."""
    new = {"commit": op["commit"], "at": op["commit_at"]}
    if store.landed_marker({"landed": new}) is None:
        return [f"landed: invalid commit {op['commit']!r}"]
    cur = store.landed_marker(qlog.meta)
    if (cur["commit"] if cur else None) == op["prev"]:
        store.write_meta(root, {**qlog.meta, "landed": new})
    return []


# An older version keeps an op it lacks in the journal and pushes the later ones, so a handler added here
# must tolerate replay after newer changes to the same quest.
_HANDLERS = {
    "landed": _landed,
    "create_goal": _create_goal,
    "create_ticket": _create_ticket,
    "claim": _claim_handler,
    "release": _release,
    "set_status": _set_status,
    "note": _note,
    "check": _check,
    "ask": _ask_handler,
    "answer": _answer,
    "add_link": _add_link,
    "set_goal": _set_goal,
    "retitle_ticket": _retitle_ticket,
    "retitle_goal": _retitle_goal,
    "move_goal": _move_goal,
    "move_ticket": _move_ticket,
}
