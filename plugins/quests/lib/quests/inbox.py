"""What needs the user across every quest log: open asks, quests to check, blocked quests, stale claims. Pure."""
from __future__ import annotations

from datetime import datetime, timedelta

from quests import asks, checks, locate, views
from quests.locate import QuestsRef
from quests.store import FORMAT, QuestLog, log_format

LOG_STALE_AFTER = timedelta(hours=1)


def _age(ts: str, now: datetime) -> str:
    """Whole minutes, hours or days since ts; "?" when ts does not parse."""
    then = views.parse_ts(ts)
    if then is None:
        return "?"
    secs = max(0, (now - then).total_seconds())
    if secs < 3600:
        return f"{int(secs // 60)}m"
    if secs < 86400:
        return f"{int(secs // 3600)}h"
    return f"{int(secs // 86400)}d"


def collect(logs: list[tuple[QuestsRef, QuestLog | None, datetime | None]],
            sessions: dict[str, views.SessionState], now: datetime,
            broken: frozenset[str] = frozenset()) -> dict:
    """broken holds the keys of logs that exist but failed to load."""
    box: dict = {"logs": [], "asks": [], "skipped": [], "check": [], "blocked": [], "stale": []}
    for ref, qlog, synced_at in logs:
        al = locate.alias(ref.key)
        too_new = log_format(qlog.meta) if qlog is not None and log_format(qlog.meta) > FORMAT else None
        box["logs"].append({
            "key": ref.key, "alias": al,
            "last_sync": views.format_ts(synced_at) if synced_at else None,
            "stale": synced_at is None or now - synced_at > LOG_STALE_AFTER,
            "readable": too_new is None and qlog is not None,
            "too_new": too_new is not None, "broken": ref.key in broken})
        if too_new is not None or qlog is None:
            continue
        listed: set[str] = set()  # a quest shows once, as an ask, else to check, else blocked, else stale
        for t in qlog.tickets.values():
            if t.status in ("done", "dropped"):
                continue
            open_now = asks.open_asks(t)
            if open_now or t.status == "blocked":
                listed.add(t.id)
            for ask in open_now:
                box["asks"].append({
                    "repo": ref.key, "alias": al, "id": t.id, "title": t.title,
                    "asker": ask.asker, "consent": ask.consent, "question": ask.question,
                    "asked_at": ask.first_at, "ask_at": ask.id, "status": t.status,
                    "owner_label": t.owner.label if t.owner else None})
            for sk in asks.skipped_answers(t):
                box["skipped"].append({"repo": ref.key, "alias": al, "id": t.id, "title": t.title,
                                       "ask": sk.ask, "by": sk.by, "answer": sk.answer})
            if check := checks.open_check(t):
                box["check"].append({"repo": ref.key, "alias": al, "id": t.id, "title": t.title,
                                     "confirm": check.confirm, "at": check.at})
            elif not open_now and t.status == "blocked":
                box["blocked"].append({"repo": ref.key, "alias": al, "id": t.id, "title": t.title})
        for x in views.summary(qlog, sessions, now, "", True)["stale"]:
            if x["id"] not in listed:
                box["stale"].append({"repo": ref.key, "alias": al, **x})
    box["asks"].sort(key=lambda a: (asks.kind(a["consent"]) == "info", a["asked_at"], a["repo"], a["id"]))
    box["check"].sort(key=lambda c: (c["at"], c["repo"], c["id"]))
    return box


def render_text(box: dict, now: datetime) -> str:
    a, c, b, s = box["asks"], box["check"], box["blocked"], box["stale"]
    lines = [f"Needs you: {len(a)} asks, {len(c)} to check, {len(b)} blocked, {len(s)} stale"]
    for x in a:
        lines.append(f"ask [{asks.kind(x['consent'])}] {x['alias']} {x['id']} {x['title']}: {x['question']} "
                     f"(from {x['asker']}, {_age(x['asked_at'], now)}, at {x['ask_at']})")
    lines += [f"skipped {x['alias']} {x['id']} {x['title']}: {x['answer']} (by {x['by']}, for {x['ask']}, "
              f"which had closed; ask again if it still matters)" for x in box["skipped"]]
    lines += [f"check {x['alias']} {x['id']} {x['title']}: {x['confirm']} ({_age(x['at'], now)})" for x in c]
    lines += [f"blocked {x['alias']} {x['id']} {x['title']}" for x in b]
    lines += [f"stale {x['alias']} {x['id']} {x['title']} (owner: {x['owner_label']})" for x in s]
    for lg in box["logs"]:
        if lg["too_new"]:
            lines.append(f"log {lg['alias']}: needs a newer plugin")
        elif lg["broken"]:
            lines.append(f"log {lg['alias']}: unreadable")
        elif not lg["readable"]:
            lines.append(f"log {lg['alias']}: not fetched yet")
        elif lg["stale"]:
            when = f"{_age(lg['last_sync'], now)} ago" if lg["last_sync"] else "never"
            lines.append(f"log {lg['alias']}: last sync {when}")
    return "\n".join(lines)
