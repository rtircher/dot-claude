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

from quests import activity, asks, cues, encumbrance, landed, locate, migrate, settings, store, sync, views

NO_QUESTS = 'Quests: none for this repo (say "set up quests" to create it).'
CLAIM_LINE = "Take a quest before starting work; file side quests with `quest side`."
PARK_CONTEXT = ("Quests cue: the user is parking something. File it with "
                "`quest side \"<title>\"` and confirm in one line.")
BTW_CONTEXT = "Quests cue: answer the btw first; if it turns into work, offer a ticket in one line."
SESSION_NET_BUDGET = 5.0
HOOK_LOCK_WAIT = 2.0
# SessionStart worst case against its 15 s timeout, e being the seconds spent before the sync (up to
# SESSION_NET_BUDGET when the log has to be found first):
#   e + lock wait 2 + fetch 4 + push window min(6, 13 - 2 - 4 - e), or 0 below HOOK_PUSH_FLOOR = at most 13
# The fetch of the code repo runs inside that time (4 + 0.5 s from the same start). Comparing the commits
# adds landed.GIT_BUDGET (1 s) and one landed.STATE_LOCK_WAIT (0.5 s): 14.5 in all.
HOOK_SYNC_TIMEOUT = 4.0
HOOK_PUSH_MIN = 6.0
HOOK_SYNC_END = 13.0
# A push cut off sooner than this is likely to be killed midway; the next quest command sends it instead.
HOOK_PUSH_FLOOR = 3.0
# Each local git call of a 5 s hook that finds the repo; reading and comparing share landed.GIT_BUDGET.
HOOK_GIT_TIMEOUT = 0.5
MAX_LINES = 25
DO_NOT_REPEAT = "Do not repeat your previous answer to the user."
_VERBS = (("commit", "committed"), ("merge", "merged"), ("push", "pushed"))
# Tasks that keep a session's work going after its turn ends, until they reach one of these statuses. The hooks
# reference does not list the statuses, so an unknown one counts as still going.
_WORKERS = ("subagent", "workflow", "teammate")
_FINISHED = ("completed", "failed", "stopped", "killed", "cancelled")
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
    return locate.state_dir() / "sessions" / f"{locate.session_stem(session)}.json"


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


def push_window(used: float) -> float:
    """Seconds a push may take when the sync starts `used` seconds into the hook; 0 means do not push."""
    left = min(HOOK_PUSH_MIN, HOOK_SYNC_END - HOOK_LOCK_WAIT - HOOK_SYNC_TIMEOUT - used)
    return left if left >= HOOK_PUSH_FLOOR else 0.0


def _summary_text(ref, session: str, push: bool = True, used: float = 0.0) -> str:
    res = None
    locked = False
    window = push_window(used)
    try:
        res = sync.sync(ref, timeout=HOOK_SYNC_TIMEOUT, lock_wait=HOOK_LOCK_WAIT, push_min=window,
                        push=push and window > 0)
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


def _cli_line(session: str) -> str:
    return f"Quests CLI: {plugin_root() / 'bin' / 'quest'}; session: {session}"


def _ended(session: str) -> bool:
    return read_heartbeat(session).get("state") == "ended"


def _begin_landed(ref, session: str, cwd: Path) -> tuple[landed.Fetch | None, str | None]:
    """Before the log sync: start fetching the default branch, and queue a first marker for the sync to push.
    Returns the fetch and ensure_baseline's commit."""
    fetch = baseline = None
    try:
        deadline = landed.budget()
        tip = landed.default_tip(cwd, deadline)
        if tip is not None:
            fetch = landed.Fetch(cwd, tip)
            baseline = landed.ensure_baseline(ref, session, tip, deadline)
    except Exception:  # noqa: BLE001 hooks fail open on any error
        _log_error("session-start landed baseline")
    return fetch, baseline


def _landed_lines(ref, session: str, cwd: Path, **check) -> list[str]:
    """The landed commits session has to compare now, recorded as asked; [] when there is nothing to ask."""
    due = landed.check(ref, cwd, session, _ended, landed.budget(), **check)
    lines = landed.render(due, session) if due else []
    return lines if due and landed.claim(ref, session, due, _ended) else []


def session_start(data: dict) -> list[str]:
    started = time.monotonic()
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
    try:
        activity.prune()
    except Exception:  # noqa: BLE001 hooks fail open on any error
        _log_error("session-start activity prune")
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
        extra.append(_cli_line(session))
    compare = bool(session) and not encumbrance.is_print_mode(os.environ)
    fetch, baseline = _begin_landed(ref, session, cwd) if compare else (None, None)
    try:
        body = _summary_text(ref, session, push=not migrated, used=time.monotonic() - started).splitlines()
    except Exception:
        _log_error("session-start summary")
        body = [f"Quests: {ref.key} (unreadable; see hook-errors.log)"]
    if note:
        extra.insert(0, note)
    commits: list[str] = []
    try:
        if fetch is not None:
            fetch.finish()
        if compare:
            commits = _landed_lines(ref, session, cwd, trust_clean=False, baseline=baseline)
        if commits and data.get("source") in ("resume", "compact"):
            commits.append(DO_NOT_REPEAT)
    except Exception:  # noqa: BLE001 hooks fail open on any error
        _log_error("session-start landed")
    return body[:MAX_LINES - len(extra)] + extra + commits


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
    deadline = landed.budget()
    # One read_local per log inside that budget; fine for a few logs, index the ask quest by session past ~20.
    for ref in locate.configured_refs():
        try:
            qlog = sync.read_local(ref, landed.left(deadline))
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
    activity.record(session, "wrote", ref.key)


def post_tool(data: dict) -> None:
    """Record the git work of a Bash call that succeeded, in a repo that has a quest log."""
    session = data.get("session_id") or ""
    tool_input = data.get("tool_input")
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    if not session or not isinstance(command, str) or isinstance(data.get("tool_response"), str):
        return
    cwd = Path(data.get("cwd") or os.getcwd())
    deadline = landed.budget()
    done: list[tuple[str, str]] = []
    for work in activity.git_work(command, cwd):
        # cwd can already be where the command's own `cd` led, and then a relative one leads nowhere.
        where = work.dir if locate.repo_key(work.dir, landed.left(deadline)) else cwd
        ref = locate.cached_ref(where, landed.left(deadline))
        if ref is None:
            continue
        if work.kind == activity.UPDATE:
            # The command has already recorded its own "wrote"; the work before it must not land behind that.
            done = [d for d in done if d[0] != ref.key]
        elif not _updates_from_default(work, where, deadline):
            done.append((ref.key, work.kind))
    for key, kind in done:
        activity.record(session, "work", key, kind)


def _updates_from_default(work: activity.Work, repo: Path, deadline: float) -> bool:
    """Whether this merge only brings a branch up to date with the default branch."""
    if not work.merged:
        return False
    tip = landed.default_tip(repo, deadline)
    names = {"main", "master", *([tip.branch] if tip else [])}
    return all(m in names or (m.startswith("origin/") and m[len("origin/"):] in names) for m in work.merged)


def _work_goes_on(data: dict) -> bool:
    tasks = data.get("background_tasks")
    return isinstance(tasks, list) and any(
        isinstance(t, dict) and t.get("type") in _WORKERS and t.get("status") not in _FINISHED for t in tasks)


def _quest_in_hand(key: str, session: str, deadline: float) -> bool:
    """Whether the session holds an in-progress quest in that log; True when the log cannot tell."""
    ref = next((r for r in locate.configured_refs() if r.key == key), None)
    try:
        qlog = sync.read_local(ref, landed.left(deadline)) if ref is not None else None
    except Exception:  # noqa: BLE001 one unreadable log must not hide the work in another
        _log_error(f"stop reminder: reading {key}")
        return True
    return qlog is None or bool(views.held_by(qlog, session))


def _reminder_lines(session: str, here: str | None) -> list[str]:
    """The reminder, recorded as asked; [] when no work is waiting for a quest update.

    Commits alone are work in progress while the session holds a quest; a merge or a push is news either way.
    """
    kinds: set[str] = set()
    keys = []
    deadline = landed.budget()
    for key, done in activity.due(session).items():
        if done == {"commit"} and _quest_in_hand(key, session, deadline):
            continue
        kinds |= done
        keys.append(key)
    if not keys:
        return []
    did = [verb for kind, verb in _VERBS if kind in kinds]
    verbs = " and ".join(filter(None, (", ".join(did[:-1]), did[-1])))
    text = (f"This session {verbs} in {', '.join(map(locate.alias, keys))} and has not updated a quest there since. "
            "Update the quest the work belongs to (or take or add one), or say in one line that none applies.")
    if any(k != here for k in keys):
        text += " For a repo other than the current one, add `--repo <name>`."
    for key in keys:
        activity.record(session, "asked", key)
    return [text]


def stop_check(data: dict) -> dict | None:
    """What the session has to do about its quests before it stops, as hook JSON; None to let it stop.

    A skipped check leaves no trace, so the next turn's end asks. What is asked is recorded before it
    is returned: an ask that cannot be recorded is not made, so it cannot loop.
    """
    session = data.get("session_id") or ""
    if (not session or data.get("stop_hook_active") is True or encumbrance.is_print_mode(os.environ)
            or _work_goes_on(data)):
        return None
    cwd = Path(data.get("cwd") or os.getcwd())
    ref = locate.cached_ref(cwd, HOOK_GIT_TIMEOUT)
    lines: list[str] = []
    try:
        lines += _reminder_lines(session, ref.key if ref else None)
    except Exception:  # noqa: BLE001 the landed commits are still worth showing
        _log_error("stop reminder")
    try:
        lines += _landed_lines(ref, session, cwd) if ref is not None else []
    except Exception:  # noqa: BLE001 the reminder is still worth showing
        _log_error("stop landed")
    if not lines:
        return None
    lines += [DO_NOT_REPEAT, _cli_line(session)]
    return {"hookSpecificOutput": {"hookEventName": "Stop", "additionalContext": "\n".join(lines)}}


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
        elif event == "post-tool":
            post_tool(data)
        elif event in ("stop", "end"):
            write_heartbeat(data.get("session_id") or "", cwd,
                            "waiting" if event == "stop" else "ended")
            if event == "stop":
                try:
                    stop(data)
                except Exception:  # noqa: BLE001 hooks fail open on any error
                    _log_error("stop ask")
                out = stop_check(data)
                if out is not None:
                    print(json.dumps(out))
    except Exception:
        _log_error(event)
    return 0
