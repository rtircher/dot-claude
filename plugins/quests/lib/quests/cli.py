"""The `quest` command line. Claude sessions call this; it never prints a traceback."""
from __future__ import annotations

import argparse
import dataclasses
import json
import os
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

from quests import (activity, asks, checks, encumbrance, inbox, landed, locate, migrate, ops, render_html, setup,
                    store, sync, views)
from quests.locate import QuestsRef

NO_QUESTS = "No quest log for this repo. Run: quest init --mode same|external [--url URL]"
UNSYNCED = "(unsynced: will push on next sync)"
STATUSES = ("todo", "in_progress", "blocked", "done", "dropped")


class _Usage(Exception):
    pass


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise _Usage(message)


def _report_sync(res, prefix: str = "", skip=None) -> list[str]:
    """Print the sync warnings not matched by skip, each behind prefix; returns the ones printed."""
    shown = [w for w in res.warnings if not (skip and skip(w))]
    for w in shown:
        print(f"warning: {prefix}{w}", file=sys.stderr)
    return shown


def _refuse_too_new(meta: dict) -> None:
    if store.log_format(meta) > store.FORMAT:
        raise _Fail(store.too_new_message(store.log_format(meta)), 4)


def _common() -> argparse.ArgumentParser:
    """Flags accepted on every command. SUPPRESS keeps a nested parser from overwriting a value
    parsed one level up (`main --repo KEY add`); _parser sets the real defaults once."""
    p = argparse.ArgumentParser(add_help=False)
    p.add_argument("--json", action="store_true", dest="as_json", default=argparse.SUPPRESS)
    p.add_argument("--session", default=argparse.SUPPRESS)
    p.add_argument("--repo", metavar="KEY", default=argparse.SUPPRESS)
    return p


def _move_flags(p: argparse.ArgumentParser, to_main: bool = False) -> None:
    p.add_argument("id")
    g = p.add_mutually_exclusive_group(required=True)
    for name in ("top", "bottom", "up", "down"):
        g.add_argument(f"--{name}", action="store_const", const=name, dest="to")
    for name in ("before", "after"):
        g.add_argument(f"--{name}", metavar="ID", dest=name)
    if to_main:
        g.add_argument("--main", metavar="G-ID", dest="main")


def _retitle_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("id")
    p.add_argument("title")


def _force_flag(p: argparse.ArgumentParser) -> None:
    p.add_argument("--force", action="store_true",
                   help="change the status although the quest has an open ask, closing the ask")


def _parser() -> argparse.ArgumentParser:
    c = _common()
    p = _Parser(prog="quest", description="Shared per-repo quest log.")
    p.set_defaults(as_json=False, session=None, repo=None)
    sub = p.add_subparsers(dest="cmd", required=True, parser_class=_Parser)
    s = sub.add_parser("init", parents=[c])
    s.add_argument("--mode", choices=("same", "external"), required=True)
    s.add_argument("--url")
    for name in ("next", "sync"):
        sub.add_parser(name, parents=[c])
    sub.add_parser("log", parents=[c]).add_argument("--next-limit", type=int, default=5)
    for name in ("show", "take", "drop", "done"):
        s = sub.add_parser(name, parents=[c])
        s.add_argument("id")
        if name == "done":
            _force_flag(s)
            s.add_argument("--confirm", action="store_true", dest="confirming",
                           help="only if the quest is still to check: the user confirmed the work")
    s = sub.add_parser("add", parents=[c])
    s.add_argument("title")
    s.add_argument("--main", dest="goal")
    s.add_argument("--parent")
    s.add_argument("--link", action="append", default=[])
    s = sub.add_parser("side", parents=[c])
    s.add_argument("title")
    s.add_argument("--link", action="append", default=[])
    s = sub.add_parser("status", parents=[c])
    s.add_argument("id")
    s.add_argument("status", choices=STATUSES)
    _force_flag(s)
    s = sub.add_parser("note", parents=[c])
    s.add_argument("id")
    s.add_argument("text")
    s = sub.add_parser("check", parents=[c])
    s.add_argument("id")
    s.add_argument("confirm", help="what the user is to confirm")
    s = sub.add_parser("link", parents=[c])
    s.add_argument("id")
    s.add_argument("link")
    g = sub.add_parser("main", parents=[c])
    gs = g.add_subparsers(dest="main_cmd", required=True, parser_class=_Parser)
    a = gs.add_parser("add", parents=[c])
    a.add_argument("title")
    a.add_argument("--link", action="append", default=[])
    gs.add_parser("list", parents=[c])
    _move_flags(gs.add_parser("move", parents=[c]))
    _retitle_args(gs.add_parser("retitle", parents=[c]))
    _retitle_args(sub.add_parser("retitle", parents=[c]))
    _move_flags(sub.add_parser("move", parents=[c]), to_main=True)
    s = sub.add_parser("ask", parents=[c])
    s.add_argument("id")
    s.add_argument("question")
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("--consent", action="store_const", const="yes", dest="consent")
    g.add_argument("--info", action="store_const", const="no", dest="consent")
    s.add_argument("--from", dest="asker", default="coordinator")
    s = sub.add_parser("answer", parents=[c])
    s.add_argument("id")
    s.add_argument("answer")
    s.add_argument("--by", default="coordinator")
    s.add_argument("--ask-at", metavar="ASK",
                   help="the open ask to answer: its id, the `at` value from `quest inbox` "
                        "(default: the one ask open in your local view; refused when that view shows none)")
    sub.add_parser("landed", parents=[c]).add_argument("commit")
    s = sub.add_parser("inbox", parents=[c])
    s.add_argument("--sync", action="store_true", dest="sync_first")
    e = sub.add_parser("encumbrance", parents=[c]).add_subparsers(dest="enc_cmd", required=True, parser_class=_Parser)
    e.add_parser("status", parents=[c])
    s = e.add_parser("enable", parents=[c])
    s.add_argument("--cap", type=int)
    s.add_argument("--default-log", metavar="KEY")
    e.add_parser("disable", parents=[c])
    sub.add_parser("html", parents=[c]).add_argument("--out")
    sub.add_parser("migrate", parents=[c])
    return p


class _Ctx:
    def __init__(self, args, cwd: Path):
        self.args = args
        self.cwd = cwd
        self.session = args.session or os.environ.get("QUESTS_SESSION_ID") \
            or os.environ.get("CLAUDE_CODE_SESSION_ID") or ""
        self.label = os.environ.get("QUESTS_SESSION_LABEL") or self.session[:8] or "cli"
        remote = os.environ.get("CLAUDE_CODE_REMOTE") == "true"
        self.where = os.environ.get("QUESTS_WHERE") or ("cloud" if remote else "local")
        self.ref: QuestsRef | None = None
        self.synced = True
        self.warnings: list[str] = []

    def out(self, text: str = "") -> None:
        print(text)

    def emit(self, obj, text: str) -> None:
        self.out(json.dumps(obj, indent=2, ensure_ascii=False) if self.args.as_json else text)

    def load(self):
        """Sync (reads) and load the checkout; None when nothing has been fetched yet."""
        res = sync.sync(self.ref)
        self.synced = res.synced
        _report_sync(res)
        return self.load_local(), res

    def load_local(self):
        d = sync.checkout_dir(self.ref)
        if not (d / "board.json").exists():
            return None
        return store.load_quests(d)

    def summary(self, qlog, limit=5) -> dict:
        sessions = views.load_sessions(locate.state_dir())
        return views.summary(qlog, sessions, datetime.now(timezone.utc), self.session,
                             self.synced, next_limit=limit)

    def op(self, name: str, **fields) -> dict:
        return {"op": name, "at": store.now_iso(), "session": self.session or "cli", **fields}

    def _record(self, res, skip=None) -> list[str]:
        """Keep the sync state, refuse a newer format, and print the warnings not matched by skip."""
        self.synced = res.synced
        self.warnings = res.warnings
        if res.too_new:  # the remote moved to a newer format; the ops stay in the journal
            raise _Fail(store.too_new_message(res.too_new), 4)
        return _report_sync(res, skip=skip)

    def submit(self, op: dict) -> int:
        local = self.load_local()
        if local is not None:
            _refuse_too_new(local.meta)
        res = sync.submit(self.ref, op)
        # a refused move is reported by its caller
        shown = self._record(res, skip=lambda w: isinstance(w, ops.Rejected) and w.op == op)
        needle = (f"claim on {op['id']} by {op['session']} lost to"
                  if op.get("op") == "claim" else None)
        return 3 if needle and any(needle in w for w in shown) else 0

    def refusal(self, op: dict) -> str | None:
        """Why applying op refused it, if it did."""
        return next((str(w) for w in self.warnings if isinstance(w, ops.Rejected) and w.op == op), None)

    def submit_built(self, build, skip=None):
        """submit_log for a command on one quest: build gets that quest."""
        def on_quest(qlog):
            _need_quest(qlog, self.args.id)
            return build(qlog.tickets[self.args.id])

        return self.submit_log(on_quest, skip)

    def submit_log(self, build, skip=None):
        """Run build(quest log) under the log lock on the freshest state; returns (info, fetched, sent).
        The warnings matched by skip are the caller's to report."""
        def decide(qlog, fetched):
            if qlog is None:
                raise _Fail("quest log not fetched yet (remote unreachable); try again when online")
            _refuse_too_new(qlog.meta)
            try:
                return build(qlog)
            except ValueError as e:
                raise _Usage(str(e)) from e

        try:
            res, info, fetched, sent = sync.submit_built(self.ref, decide)
        except Exception as e:
            _report_sync(sync.SyncResult(False, getattr(e, "first_warnings", [])))  # what the first pass replayed
            raise
        if sent:
            self._record(res, skip)
        else:
            _report_sync(res)  # the first pass can still have replayed something worth saying
        return info, fetched, sent

    def tail(self) -> None:
        if not self.synced and not self.args.as_json:
            self.out(UNSYNCED)


def _not_fetched(ctx: _Ctx) -> int:
    ctx.emit({"repo": ctx.ref.key, "synced": False, "fetched": False},
             f"Quests: {ctx.ref.key} (unsynced, not fetched yet)")
    return 0


def _find(qlog, tid: str):
    t = qlog.tickets.get(tid)
    if t is None:
        raise _Fail(f"no such quest: {tid}")
    return t


class _Fail(Exception):
    def __init__(self, msg: str, code: int = 1):
        super().__init__(msg)
        self.code = code


def _cmd_init(ctx: _Ctx) -> int:
    ref = setup.init(ctx.cwd, ctx.args.mode, ctx.args.url)
    ctx.emit(dataclasses.asdict(ref), f"Quests ready: {ref.branch} on {ref.url}")
    return 0


def _cmd_migrate(ctx: _Ctx) -> int:
    res = migrate.migrate(ctx.cwd)
    ctx.emit({"created": res.created, "found": res.found, "messages": res.lines},
             "\n".join(res.lines))
    return 0


def _cmd_log(ctx: _Ctx) -> int:
    qlog, _ = ctx.load()
    if qlog is None:
        return _not_fetched(ctx)
    s = ctx.summary(qlog, limit=max(0, ctx.args.next_limit))
    ctx.emit(s, views.render_text(s))
    return 0


def _cmd_show(ctx: _Ctx) -> int:
    qlog, _ = ctx.load()
    if qlog is None:
        return _not_fetched(ctx)
    t = _find(qlog, ctx.args.id)
    status, check = checks.display_status(t), checks.open_check(t)
    confirm = check.confirm if check else None
    lines = [f"{t.id}  {t.title}", f"status: {status}", f"main quest: {t.goal or '-'}",
             f"parent: {t.parent or '-'}",
             "owner: " + (f"{t.owner.label} ({t.owner.where})" if t.owner else "-")]
    if confirm:
        lines.append(f"check: {confirm}")
    if t.links:
        lines.append("links: " + ", ".join(t.links))
    lines += [f"  {e.at} ({e.session}) {e.text}" for e in t.log]
    skipped = asks.skipped_answers(t)
    lines += [f"skipped answer (by {x.by}, for {x.ask}, which had closed): {x.answer}" for x in skipped]
    ctx.emit({**dataclasses.asdict(t), "status": status, "check": confirm, "ready": views.is_ready(qlog, t), "skipped": [dataclasses.asdict(x) for x in skipped]}, "\n".join(lines))
    return 0


def _cmd_next(ctx: _Ctx) -> int:
    qlog, _ = ctx.load()
    if qlog is None:
        return _not_fetched(ctx)
    nxt = ctx.summary(qlog, limit=1)["next"]
    ctx.emit(nxt[0] if nxt else None, f"{nxt[0]['id']}  {nxt[0]['title']}" if nxt else "Nothing ready.")
    return 0


def _cmd_html(ctx: _Ctx) -> int:
    qlog, _ = ctx.load()
    if qlog is None:
        return _not_fetched(ctx)
    page = render_html.render_html(qlog, ctx.summary(qlog))
    if ctx.args.out:
        path = Path(ctx.args.out)
    else:
        path = locate.state_dir() / "html" / f"{locate.slug(ctx.ref.key)}.html"
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".quests-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(page)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    ctx.emit({"path": str(path)}, str(path))
    return 0


def _cmd_sync(ctx: _Ctx) -> int:
    locate.clear_negative(ctx.ref.key)
    res = sync.sync(ctx.ref)
    ctx.synced = res.synced
    if res.too_new:
        raise _Fail(store.too_new_message(res.too_new), 4)
    for w in res.warnings:
        print(f"warning: {w}", file=sys.stderr)
    ctx.emit({"synced": res.synced}, "Synced." if res.synced else UNSYNCED)
    return 0


def _cmd_add(ctx: _Ctx) -> int:
    a = ctx.args
    qlog = ctx.load_local()
    existing = set(qlog.tickets) if qlog else set()
    goal = a.goal
    if a.parent and qlog and a.parent in qlog.tickets and not goal:
        goal = qlog.tickets[a.parent].goal
    tid = store.new_id("t", existing)
    code = ctx.submit(ctx.op("create_ticket", id=tid, title=a.title, goal=goal,
                             parent=a.parent, links=list(a.link)))
    ctx.emit({"id": tid, "synced": ctx.synced}, tid)
    ctx.tail()
    return code


def _cmd_take(ctx: _Ctx) -> int:
    if not ctx.session:
        raise _Fail("take needs a session id: pass --session or set QUESTS_SESSION_ID")
    qlog, _ = ctx.load()
    if qlog is None:
        raise _Fail("quest log not fetched yet (remote unreachable); try again when online")
    t = _find(qlog, ctx.args.id)
    extra = {}
    if t.owner is not None and t.owner.session != ctx.session:
        stale = {x["id"] for x in ctx.summary(qlog)["stale"]}
        if t.id not in stale:
            ctx.emit({"id": t.id, "refused": True, "owner": t.owner.label},
                     f"Take refused: {t.id} is owned by {t.owner.label}")
            return 3
        extra["takeover_from"] = t.owner.session
    owner = {"session": ctx.session, "label": ctx.label, "where": ctx.where,
             "claimed_at": store.now_iso()}
    op = ctx.op("claim", id=t.id, owner=owner, **extra)
    code = ctx.submit(op)
    if code == 3:
        ctx.out(f"Take refused: {t.id} was taken by another session first")
        return 3
    own = ctx.refusal(op)
    if own:
        return _refused(ctx, own)
    now = _applied(ctx, t.id)
    waiting = len(asks.open_asks(now)) if now is not None and now.status == "blocked" else 0
    ctx.emit({"id": t.id, "synced": ctx.synced, **({"blocked_on_asks": waiting} if waiting else {})},
             f"Took {t.id}" + (f" (still blocked on {waiting} open ask(s); answer them to continue)" if waiting else ""))
    ctx.tail()
    return code


def _cmd_side(ctx: _Ctx) -> int:
    """File a quest under the quest this session is on, so it cannot be lost."""
    a = ctx.args
    qlog, _ = ctx.load()
    if qlog is None:
        raise _Fail("quest log not fetched yet (remote unreachable); try again when online")
    cur = views.current_ticket(qlog, ctx.session) if ctx.session else None
    if cur is None:
        print("quest: this session has no current quest to hang a side quest on; "
              "use `quest add` instead")
        return 2
    tid = store.new_id("t", set(qlog.tickets))
    code = ctx.submit(ctx.op("create_ticket", id=tid, title=a.title, goal=cur.goal,
                             parent=cur.id, links=list(a.link)))
    ctx.emit({"id": tid, "parent": cur.id, "synced": ctx.synced}, tid)
    ctx.tail()
    return code


def _need_quest(qlog, tid: str) -> None:
    if qlog is not None and tid not in qlog.tickets:
        raise _Fail(f"no such quest: {tid}", 2)


def _is_goal_cmd(ctx: _Ctx, qlog, *ids) -> bool:
    """Whether move/retitle targets a main quest; fails on a missing log or an unknown id."""
    if qlog is None:
        raise _Fail("quest log not fetched yet (remote unreachable); try again when online")
    goal = ctx.args.cmd == "main"
    items, what = (qlog.goals, "main quest") if goal else (qlog.tickets, "quest")
    for tid in ids:
        if tid is not None and tid not in items:
            raise _Fail(f"no such {what}: {tid}", 2)
    return goal


def _local_asks(ctx: _Ctx) -> list:
    """The asks open on the addressed quest in the caller's own view, read before any fetch."""
    local = sync.read_local(ctx.ref)
    t = local.tickets.get(ctx.args.id) if local else None
    return asks.open_asks(t) if t else []


def _refused(ctx: _Ctx, why: str) -> int:
    ctx.emit({"id": ctx.args.id, "refused": True, "error": why}, f"quest: {why}")
    return 3


def _set_status(ctx: _Ctx, seen: list[str], status: str, **fields) -> int | None:
    """Submit the status change, carrying the asks open in the view it was made from; the exit
    code 3 when it is refused (reported here), else None."""
    if ctx.args.force:
        fields["force"] = True
    op = ctx.op("set_status", id=ctx.args.id, status=status, seen_asks=seen, **fields)
    ctx.submit(op)
    own = ctx.refusal(op)
    return None if own is None else _refused(ctx, own)


def _cmd_status(ctx: _Ctx) -> int:
    seen = [a.id for a in _local_asks(ctx)]
    qlog, _ = ctx.load()
    _need_quest(qlog, ctx.args.id)
    refused = _set_status(ctx, seen, ctx.args.status)
    if refused:
        return refused
    ctx.emit({"id": ctx.args.id, "synced": ctx.synced}, f"Updated {ctx.args.id}")
    ctx.tail()
    return 0


def _cmd_done(ctx: _Ctx) -> int:
    seen = [a.id for a in _local_asks(ctx)]
    qlog, _ = ctx.load()
    _need_quest(qlog, ctx.args.id)
    t = qlog.tickets.get(ctx.args.id) if qlog else None
    confirming = ctx.args.confirming
    if confirming and (t is None or not checks.open_check(t)):
        now = checks.display_status(t) if t is not None else "not fetched yet"
        return _refused(ctx, f"{ctx.args.id} is no longer to check (it is {now}); nothing changed")
    refused = _set_status(ctx, seen, "done", **({"confirm": True} if confirming else {}))
    if refused:
        return refused
    parent = qlog.tickets.get(t.parent) if t is not None and t.parent else None
    back = parent if parent is not None and parent.status != "done" else None
    obj = {"id": ctx.args.id, "synced": ctx.synced}
    text = f"Done {ctx.args.id}"
    if back is not None:
        obj["back_to"] = {"id": back.id, "title": back.title}
        text += f"\nBack to: {back.id} {back.title}  (run: quest take {back.id})"
    ctx.emit(obj, text)
    ctx.tail()
    return 0


def _simple_write(name: str, msg: str, **fields_from_args):
    def run(ctx: _Ctx) -> int:
        fields = {k: getattr(ctx.args, v) for k, v in fields_from_args.items()}
        code = ctx.submit(ctx.op(name, id=ctx.args.id, **fields))
        ctx.emit({"id": ctx.args.id, "synced": ctx.synced}, msg.format(id=ctx.args.id))
        ctx.tail()
        return code
    return run


def _cmd_note(ctx: _Ctx) -> int:
    text = " / ".join(ctx.args.text.splitlines()) or ctx.args.text
    code = ctx.submit(ctx.op("note", id=ctx.args.id, text=text))
    ctx.emit({"id": ctx.args.id, "synced": ctx.synced}, f"Noted {ctx.args.id}")
    ctx.tail()
    return code


def _move_to(a) -> str | dict:
    return a.to or ({"before": a.before} if a.before else {"after": a.after})


def _applied(ctx: _Ctx, tid: str):
    """The ticket as the submit left it: the checkout holds the tip with the journal applied."""
    qlog = ctx.load_local()
    return qlog.tickets.get(tid) if qlog else None


def _cmd_ask(ctx: _Ctx) -> int:
    a = ctx.args
    seen = [x.id for x in _local_asks(ctx)]  # only these are superseded; an ask that arrived since stays open

    def build(t):
        try:
            batch = asks.ask_ops(t, a.asker, a.consent, a.question, store.now_iso(), ctx.session or "cli", seen)
        except asks.NotAskable as e:
            raise _Fail(str(e), 2) from e
        return batch, any(x.id in seen for x in asks.open_asks(t))

    replaced, fetched, _ = ctx.submit_built(build)
    t = _applied(ctx, a.id)
    blocked = t is not None and t.status == "blocked"
    note = "" if fetched else " (offline)"
    if not blocked:  # the quest was finished elsewhere first; the ask is only a note
        note += f" (not blocked: quest is {t.status if t else 'unknown'})"
    ctx.emit({"id": a.id, "replaced": replaced, "blocked": blocked, "synced": ctx.synced}, f"Asked {a.id}{note}")
    ctx.tail()
    return 0


def _cmd_check(ctx: _Ctx) -> int:
    a = ctx.args
    try:
        checks.format_check(a.confirm)
    except ValueError as e:
        raise _Usage(str(e)) from e

    def code(t):
        return 2 if t is not None and t.status in ("done", "dropped") else 3

    def build(t):
        refused = checks.refusal(t)
        if refused:
            raise _Fail(refused, code(t))
        op = ctx.op("check", id=t.id, text=a.confirm)
        return [op], op

    op, _, _ = ctx.submit_built(build, skip=lambda w: isinstance(w, ops.Rejected) and w.op.get("op") == "check")
    own = ctx.refusal(op)
    if own:  # the log changed between the decision and the push
        _refused(ctx, own)
        return code(_applied(ctx, a.id))
    ctx.emit({"id": a.id, "synced": ctx.synced}, f"To check: {a.id}")
    ctx.tail()
    return 0


def _describe(open_now) -> str:
    return "; ".join(f'{x.id} "{x.question}"' for x in open_now) or "none"


def _cmd_answer(ctx: _Ctx) -> int:
    a = ctx.args
    if a.ask_at is not None and not asks.is_ask_id(a.ask_at):
        raise _Usage("--ask-at takes an ask id from `quest inbox` (<timestamp>#<hash>)")

    named = a.ask_at if a.ask_at is not None else _seen_ask(ctx)
    if named is None:
        raise _Fail(f"{a.id}: no open ask in your local view; run `quest inbox --sync` to refresh it, "
                    f"or pass --ask-at", 3)

    def build(t):
        open_now = asks.open_asks(t)
        target = next((x for x in open_now if x.id == named), None)
        if target is None and a.ask_at is None and not open_now:
            return [], None  # the ask the answerer saw was answered elsewhere: nothing left to do
        if target is None:
            raise _Fail(f"{t.id}: that ask is no longer open (open: {_describe(open_now)}); nothing answered", 3)
        batch = asks.answer_ops(t, target.id, a.by, a.answer, store.now_iso(), ctx.session or "cli")
        return batch, (target, batch[0], t.status)

    info, fetched, sent = ctx.submit_built(build)
    note = "" if fetched else " (offline)"
    if not sent:
        ctx.emit({"id": a.id, "restored": None, "answered": False, "fetched": fetched},
                 f"No open ask on {a.id}; nothing changed{note}")
        return 0
    target, op, before = info
    t = _applied(ctx, a.id)
    outcome = ops.answer_outcome(t, op) if t else None
    if outcome != "answered":
        why = (f"{target.id} closed before the answer landed; it is kept as a skipped answer on {a.id} "
               f"(see quest inbox)" if outcome == "skipped" else "the answer did not land")
        ctx.emit({"id": a.id, "restored": None, "answered": False, "skipped": outcome == "skipped",
                  "fetched": fetched}, f"Not applied: {why}")
        return 3
    restored = t.status if before == "blocked" and t.status != "blocked" else None
    ctx.emit({"id": a.id, "restored": restored, "answered": True, "question": target.question,
              "consent": target.consent, "fetched": fetched, "synced": ctx.synced},
             f'Answered {a.id}: "{target.question}" ({asks.kind(target.consent)}){note}')
    ctx.tail()
    return 0


def _seen_ask(ctx: _Ctx) -> str | None:
    """The id of the one open ask the answerer's own view shows, read before any fetch.

    A bare answer carries it, so an ask that replaced it since is refused, not answered by mistake.
    """
    seen = _local_asks(ctx)
    if len(seen) > 1:
        raise _Fail(f"{ctx.args.id} has several open asks; pass --ask-at with one of: {_describe(seen)}", 2)
    return seen[0].id if seen else None


def _read_log(ref, broken: set[str]):
    try:
        return sync.read_local(ref)
    except Exception:  # one unreadable log must not hide the others
        broken.add(ref.key)
        return None


def _sync_for_inbox(ref) -> None:
    name = locate.alias(ref.key)
    try:
        res = sync.sync(ref)
    except Exception:  # busy, unreachable or broken: the log stays flagged by its age
        print(f"warning: {name}: not synced", file=sys.stderr)
        return
    _report_sync(res, f"{name}: ")
    if res.too_new:
        print(f"warning: {name}: {store.too_new_message(res.too_new)}", file=sys.stderr)
    if not res.fetched:
        print(f"warning: {name}: not synced", file=sys.stderr)


def _cmd_inbox(ctx: _Ctx) -> int:
    refs = locate.configured_refs()
    if ctx.args.sync_first:
        for ref in refs:
            _sync_for_inbox(ref)
    broken: set[str] = set()
    logs = [(ref, _read_log(ref, broken), sync.last_sync(ref)) for ref in refs]
    sessions = views.load_sessions(locate.state_dir())
    now = datetime.now(timezone.utc)
    box = inbox.collect(logs, sessions, now, frozenset(broken))
    ctx.emit(box, inbox.render_text(box, now))
    return 0


def _unknown_key(e: locate.UnknownKey) -> int:
    if e.matches:
        print(f"quest: ambiguous repo key: {e.name}; matches: {', '.join(e.matches)}")
    else:
        print(f"quest: unknown repo key: {e.name}; configured: {', '.join(e.keys) or 'none'}")
    return 2


def _cmd_encumbrance(ctx: _Ctx) -> int:
    cur = encumbrance.load_settings()
    if ctx.args.enc_cmd == "enable":
        cap, log = ctx.args.cap, ctx.args.default_log
        if cap is not None and cap < 1:
            raise _Usage("--cap must be at least 1")
        if log is not None:
            try:
                locate.resolve_key(log)
            except locate.UnknownKey as e:
                return _unknown_key(e)
        cur = encumbrance.Settings(True, cap if cap is not None else cur.cap, log if log is not None else cur.default_log)
        encumbrance.save_settings(cur)
        encumbrance.touch_alive()
    elif ctx.args.enc_cmd == "disable":
        cur.enabled = False
        encumbrance.save_settings(cur)
    sessions = encumbrance.open_sessions(datetime.now(timezone.utc))
    try:
        default_key = locate.resolve_key(cur.default_log).key if cur.default_log else None
    except locate.UnknownKey:
        default_key = None
    state = {"enabled": cur.enabled, "cap": cur.cap, "open": len(sessions), "sessions": sessions,
             "default_log": cur.default_log, "default_key": default_key}
    ctx.emit(state, f"Encumbrance: {'on' if cur.enabled else 'off'}, {len(sessions)}/{cur.cap} open, "
                    f"default log {default_key or cur.default_log or '-'}")
    return 0


def _cmd_move(ctx: _Ctx) -> int:
    """Reorder a quest within its main quest, or (with `main move`) a main quest; --main hands off."""
    a = ctx.args
    if getattr(a, "main", None):
        return _cmd_move_to_main(ctx)
    qlog, _ = ctx.load()
    goal = _is_goal_cmd(ctx, qlog, a.id, a.before or a.after)
    op = ctx.op("move_goal" if goal else "move_ticket", id=a.id, to=_move_to(a))
    code = ctx.submit(op)
    own = ctx.refusal(op)
    if own:  # refused when applied; other warnings (push trouble) are not this move failing
        ctx.emit({"id": a.id, "error": own, "synced": ctx.synced}, f"quest: {own}")
        return 1
    after = ctx.load_local() or qlog

    def place(q):
        if goal:
            gs = sorted(q.goals.values(), key=lambda g: (g.order, g.id))
            return [g.id for g in gs].index(a.id) + 1
        return views.position(q, q.tickets[a.id])

    pos = place(after)
    same = pos == place(qlog)  # e.g. --up with no ready quest above it
    if goal:
        title = after.goals[a.id].title
        text = f"Main quest {title} is already #{pos}" if same else f"Moved main quest {title} to #{pos}"
    else:
        t = after.tickets[a.id]
        where = f"in {after.goals[t.goal].title}" if t.goal in after.goals else "in quests with no main quest"
        text = f"{a.id} is already #{pos} {where}" if same else f"Moved {a.id} to #{pos} {where}"
    ctx.emit({"id": a.id, "position": pos, "synced": ctx.synced}, text)
    ctx.tail()
    return code


def _subtree(qlog, tid: str) -> list[str]:
    """tid and every quest below it through parent links, parents first, siblings in rank order."""
    out, seen = [tid], {tid}
    for cur in out:
        for t in sorted(qlog.tickets.values(), key=store.ticket_key):
            if t.parent == cur and t.id not in seen:
                seen.add(t.id)
                out.append(t.id)
    return out


def _cmd_move_to_main(ctx: _Ctx) -> int:
    """Move a quest and its sub-quests to another main quest; re-running finishes a partial move."""
    a = ctx.args
    qlog, _ = ctx.load()
    _is_goal_cmd(ctx, qlog, a.id)
    if a.main not in qlog.goals:
        raise _Fail(f"no such main quest: {a.main}", 2)
    moved = [tid for tid in _subtree(qlog, a.id) if qlog.tickets[tid].goal != a.main]
    for tid in moved:
        ctx.submit(ctx.op("set_goal", id=tid, goal=a.main))
    title = qlog.goals[a.main].title
    subs = len(moved) - (a.id in moved)
    subs_text = f"{subs} sub-quest{'s' if subs != 1 else ''}"
    if not moved:
        text = f"{a.id} is already in {title}"
    elif a.id not in moved:
        text = f"Moved {subs_text} of {a.id} to {title}"
    else:
        text = f"Moved {a.id}{' and ' + subs_text if subs else ''} to {title}"
    ctx.emit({"id": a.id, "main": a.main, "moved": moved, "synced": ctx.synced}, text)
    ctx.tail()
    return 0


def _cmd_retitle(ctx: _Ctx) -> int:
    """Rename a quest, or (with `main retitle`) a main quest."""
    a = ctx.args
    title = " ".join(a.title.split())
    if not title:
        raise _Fail("title is empty")
    qlog, _ = ctx.load()
    goal = _is_goal_cmd(ctx, qlog, a.id)
    code = ctx.submit(ctx.op("retitle_goal" if goal else "retitle_ticket", id=a.id, title=title))
    ctx.emit({"id": a.id, "title": title, "synced": ctx.synced}, f"Retitled {a.id}: {title}")
    ctx.tail()
    return code


def _cmd_main(ctx: _Ctx) -> int:
    a = ctx.args
    if a.main_cmd == "retitle":
        return _cmd_retitle(ctx)
    if a.main_cmd == "move":
        return _cmd_move(ctx)
    if a.main_cmd == "list":
        qlog, _ = ctx.load()
        if qlog is None:
            return _not_fetched(ctx)
        goals = ctx.summary(qlog)["goals"]
        ctx.emit(goals, "\n".join(f"{g['id']}  {g['title']}: {g['done']}/{g['total']}"
                                  + (" (retired)" if g["retired"] else
                                     " (finished)" if g["finished"] else "")
                                  for g in goals) or "No main quests.")
        return 0
    qlog = ctx.load_local()
    existing = set(qlog.goals) if qlog else set()
    order = max((g.order for g in qlog.goals.values()), default=0) + 1 if qlog else 1
    gid = store.new_id("g", existing)
    code = ctx.submit(ctx.op("create_goal", id=gid, title=a.title, order=order, links=list(a.link)))
    ctx.emit({"id": gid, "synced": ctx.synced}, gid)
    ctx.tail()
    return code


def _cmd_landed(ctx: _Ctx) -> int:
    """Record that the commits up to the named one have been compared with the quests."""
    if locate.repo_key(ctx.cwd) != ctx.ref.key:
        raise _Fail(f"{ctx.cwd} is not a checkout of {ctx.ref.key}; run `quest landed` from one")
    deadline = time.monotonic() + 5
    tip = landed.default_tip(ctx.cwd, deadline)
    if tip is None:
        raise _Fail("the remote default branch is not known here; run `git fetch origin` first")
    commit = landed.resolve(ctx.cwd, ctx.args.commit, deadline)
    if commit is None:
        raise _Fail(f"no such commit here: {ctx.args.commit}; run `git fetch origin` if it just landed")
    if landed.merge_base(ctx.cwd, commit.sha, tip.commit.sha, deadline) != commit.sha:
        raise _Fail(f"{commit.sha[:9]} is not on origin/{tip.branch} as last fetched; "
                    "run `git fetch origin` if it just landed")

    def build(qlog):
        marker = store.landed_marker(qlog.meta)
        if marker and landed.covers(ctx.cwd, marker, commit, time.monotonic() + 5):
            return [], marker
        return [ctx.op("landed", commit=commit.sha, commit_at=commit.at,
                       prev=marker["commit"] if marker else None)], marker

    before, _, sent = ctx.submit_log(build)
    if not sent:
        ctx.emit({"commit": commit.sha, "marker": before["commit"], "moved": False, "synced": ctx.synced},
                 f"Already compared up to {before['commit'][:9]}; nothing changed")
        return 0
    now = store.landed_marker(ctx.load_local().meta)
    if now is None or now["commit"] != commit.sha:
        raise _Fail("another session moved the landed marker at the same time; run the command again")
    ctx.emit({"commit": commit.sha, "marker": commit.sha, "moved": True, "synced": ctx.synced},
             f"Compared up to {commit.sha[:9]} on origin/{tip.branch}")
    ctx.tail()
    return 0


_COMMANDS = {
    "landed": _cmd_landed,
    "log": _cmd_log, "html": _cmd_html, "show": _cmd_show, "next": _cmd_next, "sync": _cmd_sync,
    "add": _cmd_add, "take": _cmd_take, "note": _cmd_note, "main": _cmd_main, "move": _cmd_move, "retitle": _cmd_retitle, "side": _cmd_side, "done": _cmd_done,
    "ask": _cmd_ask, "answer": _cmd_answer, "check": _cmd_check,
    "drop": _simple_write("release", "Dropped {id}"),
    "status": _cmd_status,
    "link": _simple_write("add_link", "Linked {id}", link="link"),
}


def _on_log(ctx: _Ctx) -> int:
    code = _COMMANDS[ctx.args.cmd](ctx)
    by_user = getattr(ctx.args, "confirming", False)  # `done --confirm` says nothing about the session's own work
    if code == 0 and ctx.session and ctx.args.cmd in activity.UPDATE_COMMANDS and not by_user:
        try:
            activity.record(ctx.session, "wrote", ctx.ref.key)
        except Exception:  # noqa: BLE001 the update landed; losing this only risks one needless reminder
            pass
    return code


def _run(argv: list[str], cwd: Path) -> int:
    args = _parser().parse_args(argv)
    ctx = _Ctx(args, cwd)
    if args.repo is not None and args.cmd in ("init", "migrate"):
        raise _Usage("--repo does not apply to init or migrate; run it from the repo itself")
    if args.repo is not None and args.cmd == "inbox":
        raise _Usage("--repo does not apply to inbox; it lists every configured repo")
    if args.repo is not None and args.cmd == "encumbrance":
        raise _Usage("--repo does not apply to encumbrance; use --default-log for the log it files into")
    if args.cmd == "init":
        return _cmd_init(ctx)
    if args.cmd == "migrate":
        return _cmd_migrate(ctx)
    if args.cmd == "inbox":
        return _cmd_inbox(ctx)
    if args.cmd == "encumbrance":
        return _cmd_encumbrance(ctx)
    if args.repo is not None:
        try:
            ctx.ref = locate.resolve_key(args.repo)
        except locate.UnknownKey as e:
            return _unknown_key(e)
        return _on_log(ctx)
    if args.cmd == "sync":
        key = locate.repo_key(cwd)
        if key is not None:
            locate.clear_negative(key)
    ctx.ref = locate.resolve(cwd)
    if ctx.ref is None:
        print(NO_QUESTS)
        return 2
    return _on_log(ctx)


def main(argv: list[str], cwd: Path | None = None) -> int:
    cwd = Path(cwd) if cwd is not None else Path.cwd()
    try:
        return _run(argv, cwd)
    except SystemExit as e:  # --help
        return e.code if isinstance(e.code, int) else 0
    except _Usage as e:
        print(f"quest: {e}", file=sys.stderr)
        return 1
    except (setup.SetupRefused, migrate.MigrateError) as e:
        print(f"quest: {e}")
        return 4
    except sync.QuestsBusy:
        print("quest: busy, another quest command is running; try again shortly")
        return 5
    except _Fail as e:
        print(f"quest: {e}")
        return e.code
    except Exception as e:  # never a traceback for users
        print(f"quest: {type(e).__name__}: {e}", file=sys.stderr)
        return 1
