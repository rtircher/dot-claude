# quests

A shared, per-repo quest log for Claude Code. Every session in a repo sees the same main quests and quests, takes the one it works on, and files side quests instead of losing them. The data lives on a git branch, not in the working tree, so it never dirties your code.

Wording: a goal is a "main quest", a ticket is a "quest". A side quest is a quest filed under the one you are on.

## Install

This repo is a plugin marketplace and `quests` has an entry in `.claude-plugin/marketplace.json`:

```
/plugin marketplace add <this-repo>
/plugin install quests@dot-claude
```

Requires `python3` (standard library only) and `git`. `read_local` extracts with the tar `data` filter: Python 3.12+, or 3.8.17, 3.9.17, 3.10.12, 3.11.4 and later patch releases; older ones return no local view.

## Setup

In a repo, tell Claude "set up quests" (the `log` skill, `/quests:log`, walks through it), or run `quest init --mode same|external [--url URL]`.

- Same repo: the log lives on branch `claude/quests` of the code repo's own remote.
- External: the log lives on branch `quests/<slug>` of a separate repo you name with `--url`.

Cloud sessions find an external log through the environment variable `CLAUDE_QUESTS_REPO=<url>`. Same-repo logs need nothing extra.

Note: pushed quest content (titles, notes, links) is visible to anyone with access to that remote. Do not put secrets in the log, and use a private external repo if the code repo is public.

## Commands

- `/quests` opens the Quest log pane (desktop app): one list grouped by main quest, each group holding its sessions in progress and its ready quests (todo, unclaimed, unblocked), with work outside an open main quest under **Other quests**. Quests to check come first in their group, which is then open by default: each shows what to confirm and a **Confirmed** button that runs `quest done <id>` (also in the quest's detail view), and the band above the prompt says `N to check`. Press **►** on a ready quest to open a new session on it, or open the quest and press **Start session**; that session claims the quest. The app either starts it at once or leaves a card in the chat to start it from. **Reorder main quests** hides the quest rows and shows move arrows under each main quest until you press **Done reordering**.
- `/quests:log` is the skill Claude uses to read and update the log. It also triggers on its own when you ask "what's next" or park a side quest.

The skill must not be named `quests`: a skill named after its plugin takes the bare `/quests`, and the engine then refuses to register the pane command. `hooks/commands.test.mjs` guards this.

## Migrating from the old name

This plugin used to be called `board`. Nothing is lost and nothing is deleted:

- `quest migrate` creates `claude/quests` at the same commit as the old `claude/board` branch (the same remote, no rewrite) and says what it did. If `claude/quests` already exists it says so and does nothing. External logs get `quests/<slug>` from `board/<slug>` the same way, and their config entry is carried over. The old branches are never modified or deleted.
- It also copies the old state directory's config entries into the new one, and moves any non-empty pending journal across so it replays on the next sync.
- At session start, when no quest log is found but a marked old one is, the same migration runs once automatically within a 5 second network budget. If it fails, the session start prints a one-line hint and carries on.

- A config entry that still names an old-style branch is never used as is: it is rewritten to the new branch once that branch is migrated, otherwise skipped. `quest init` refuses while a marked old branch exists, and tells you to run `quest migrate`.
- If the remote cannot be reached, session start says so and retries next session. A journal moved by the session-start migration is pushed by the next normal sync, not by the hook.

After switching:

- Change `"board@dot-claude"` to `"quests@dot-claude"` under `enabledPlugins` in any `settings.json` that lists it.
- Sessions or machines still running the old plugin keep writing to the old branch, and those later writes are not carried over. Update every machine, then run `quest migrate` again if needed (it only acts when the new branch is missing).

The on-disk format inside the branch is unchanged (including the `goal` frontmatter key and the `board.json` marker file), so existing data reads as is.

## State

Per-machine state (session heartbeats, checkouts, hook error log) is kept under `${QUESTS_STATE_DIR:-$HOME/.claude/state/quests}`. Nothing is written inside the plugin directory or the code repo's working tree.

- `landed/<slug>.json`: which session was last asked to compare the landed commits, and the last tip with nothing left to compare. Deleting it only means a session can be asked again.
- `activity/<session>.jsonl`: the git work a session did, its quest updates and the reminders it got, without command text. Removed a week after the last entry.

## CLI reference

All commands accept `--json` and `--session <id>`. Every command except `init`, `migrate` and `inbox` also accepts `--repo <key>` (see below). Session id falls back to `$QUESTS_SESSION_ID`, then `$CLAUDE_CODE_SESSION_ID`. Other environment variables: `QUESTS_SESSION_LABEL`, `QUESTS_WHERE`, `CLAUDE_QUESTS_REPO`, `QUESTS_STATE_DIR`.

| Command | Purpose |
| --- | --- |
| `quest init --mode same\|external [--url URL]` | Create or adopt the quest log |
| `quest migrate` | Carry a log made under the plugin's earlier name over to the quests branch |
| `quest log [--next-limit N]` | Main quests, in-progress work, next up, stale claims. Hides finished main quests: ones with quests, all done or dropped (`quest main list` marks them `(finished)`, or `(retired)` when all dropped) |
| `quest next` | The next ready quest |
| `quest show <id>` | One quest with its log |
| `quest add <title> [--main G] [--parent ID] [--link L]` | Create a quest |
| `quest side <title> [--link L]` | Create a quest under the quest this session is on |
| `quest take <id>` | Take a quest (takes over only a stale claim) |
| `quest drop <id>` | Give a quest back |
| `quest done <id> [--force] [--confirm]` | Mark done; if the parent is not done, prints how to go back to it. `--confirm` does it only while the quest is still to check (see To check) |
| `quest status <id> <status> [--force]` | `todo`, `in_progress`, `blocked`, `done`, `dropped` |
| `quest note <id> <text>` | Append a note |
| `quest link <id> <link>` | Attach a doc or URL |
| `quest check <id> <what to confirm>` | Mark landed work that only waits for your confirmation (see To check) |
| `quest main add <title> [--link L]` / `quest main list` | Manage main quests |
| `quest move <id> --top\|--bottom\|--up\|--down\|--before ID\|--after ID` | Reorder a quest within its main quest |
| `quest move <id> --main <g-id>` | Move a quest and its sub-quests to another main quest |
| `quest main move <id> (same flags)` | Reorder a main quest |
| `quest retitle <id> <title>` / `quest main retitle <id> <title>` | Rename a quest or a main quest |
| `quest ask <id> <question> (--consent\|--info) [--from WHO]` | Block a quest on a question (see Asks and the inbox) |
| `quest answer <id> <answer> [--by WHO] [--ask-at ASK]` | Answer an open ask; the quest unblocks when none is left |
| `quest inbox [--sync]` | Open asks, quests to check, blocked quests and stale claims across every configured log |
| `quest landed <commit>` | Record that the commits up to this one have been compared with the quests (see Keeping quests current) |
| `quest sync` | Fetch and push now |
| `quest html [--out PATH]` | Write the whole log as one HTML page |

`quest side` needs a current quest (one this session has taken and not finished); without one it exits 2 and says to use `quest add`.

Exit codes: 0 ok, 1 error, 2 no quest log (or no current quest for `side`, an unknown id for `done`, `status` and `check`, an unknown or ambiguous `--repo` key, `ask` or `check` on a quest that is done or dropped, or `answer` on a quest with several open asks and no `--ask-at`), 3 take refused (`done`, `status` or `check` refused by an open ask; `take` or `status` on a quest marked to check after the change was made; `done --confirm` on a quest no longer to check; `answer` with no ask open in the local view, when its ask is no longer open, or when it landed as a skipped answer), 4 setup or migration refused, 5 busy.

## To check

A quest is "to check" when its work has landed and only your confirmation is left. `quest check <id> "<what to confirm>"` appends `[check] <what to confirm>` (one line), sets the status to `blocked` and clears the owner. It exits 2 on an unknown, done or dropped quest and 3 while an ask is open. A second check replaces the text. It is not a value of `quest status`.

- Say it works: `quest done <id>`, or **Confirmed** in the pane. The button runs `quest done <id> --confirm`, which changes nothing and exits 3 when the quest is no longer to check, because the pane can be out of date. Say it does not work: `quest take <id>` or `quest status <id> <status>`. Each of these adds `[check-closed] <status>` (`confirmed` for done), so a later `blocked` does not bring the check back.
- A `take` or `status` made before the check but synced after it (offline, or from a machine whose clock runs behind) does not undo the check: the command exits 3, or the sync that replays it prints a warning, both with the time of the check. `done` and `dropped` still apply.
- An ask on a to-check quest does not close the check: once answered, the quest is to check again.
- `quest show` reports status `to_check` and a `check` field. `quest log` has a "To check" section (`to_check` in `--json`), the inbox lists it, and the HTML page gives it its own badge. It does not count as done, is never next up and is never stale.
- Older plugin versions show a blocked quest with the `[check]` note and can still take or close it. The log format does not change. A close made by an older version adds no `[check-closed]` note, so a newer one shows the quest as to check again if it goes back to `blocked` without passing through a newer `done`, `status` or `take`.

A free `quest note` starting with `[check]` or `[check-closed]` is stored with a `note: ` prefix.

## Keeping quests current

Hooks point Claude at quests that may be out of date. They never change a quest's status: Claude judges, and you confirm. They do nothing in a repo without a quest log, and never prompt in print mode (`claude -p`).

### Landed commits

The log's `board.json` holds a marker, `"landed": {"commit", "at"}`: every commit up to it has been compared with the quests. At session start and at the end of a turn, a session is shown the commits that reached the remote default branch after the marker (the newest 20, without merge commits) and the open quests. It updates the quests they affect and runs `quest landed <commit>`, which moves the marker for every machine.

- The default branch is what `origin/HEAD` points to, else `origin/main`, else `origin/master`. With none of them, nothing happens.
- Session start fetches that branch in the background for up to 4 seconds, next to the log sync. The end of a turn uses what is already fetched.
- A log without a marker gets one at the current tip, silently: older commits are not raised, the ones this first fetch brings in included. With no open quest, the marker moves on silently too.
- When the marker is not in the branch's history (rewritten history, shallow clone), the commits dated after it are shown instead.
- One session per machine is asked at a time. Others stay silent for 30 minutes after it was asked, or until it ends. No session is asked twice about the same tip. Commits nobody dealt with come up again in a later session.
- The end of turn check waits while a subagent, workflow or teammate is still running.

`quest landed` runs from a checkout of the repo (with `--repo` too) and takes any name git understands. The commit must be on the remote default branch as last fetched, else it exits 1. A marker that is already at or past the commit stays put (`moved: false` in `--json`), and so does a newer marker this clone has not fetched yet.

### Reminder before stopping

When a session committed, merged or pushed and updated no quest in that repo's log since, it is reminded once at the end of the turn to update the quest, or to say that none applies. More work after the reminder can bring another one.

- Counted: `git commit`, `git cherry-pick`, `git merge`, `git push` and `gh pr merge` run through the Bash tool, by the session or its subagents. Not counted: failed calls, dry runs, aborts, branch deletions, merging the default branch into another one, and `git merge` without a branch name (`--continue` included).
- A commit alone does not count while the session holds an in-progress quest in that log. A merge or a push always does.
- An update is a successful `take`, `drop`, `done`, `status`, `note`, `link`, `check`, `ask`, `answer` or `landed`. Filing or reordering quests is not: it says nothing about the work done. Neither is `done --confirm`, which is your answer from the pane.
- It waits for running subagents, workflows and teammates like the landed check does, and the two share one message when both are due.

The git commands are read from the command text, so one hidden in a script or an alias is missed.

## Asks and the inbox

An ask parks a question on a quest so a person can find it from any session. It is a few ordinary log notes plus a status change. The first ask written raises the log format to 3, so an older plugin refuses the log (`update dot-claude`) instead of replaying ops without these rules.

`quest ask` appends this note and blocks the quest:

```
[ask] from=<asker> prior=<status> consent=<yes|no|unknown> [supersedes=<id>,<id>] :: <question>
```

`from` is a quest id or `coordinator` (the default). `prior` is the status the quest had when asked (`todo`, `in_progress` or `blocked`); the answer restores it, adjusted to the current owner (see below). `--consent` records `consent=yes` (a decision or approval is needed), `--info` records `consent=no` (an answer to a fact, no approval); `unknown` is what the Stop hook records. The question is folded to one line. A quest that is `done` or `dropped` cannot be asked (exit 2). If the quest is finished elsewhere before the ask lands, the ask stays a note and `ask` says `not blocked: quest is <status>` (`blocked: false` in `--json`). Asking the same question from the same session in the same second is refused.

Every ask has an id, `<timestamp>#<4 hex>`: the hash covers the asking session as stored in the log and the question, so replaying an offline ask behind newer notes does not change it. The inbox shows it as `at <ask>` (`ask_at` in `--json`). A new ask lists the ids of the asks open when it was written in `supersedes=`; those are closed. An ask that landed from another machine in the meantime and was not seen stays open.

`quest answer` appends this note, naming the ask it answers:

```
[answer] ask=<id> by=<who> :: <answer>
```

An ask is open until an answer naming it or a later ask superseding it exists, and the quest stays `blocked` while any ask is open. The answer that closes the last open ask restores `prior`, adjusted to who holds the quest now: `todo` when it was `in_progress` and nobody holds it, `in_progress` when it was `todo` and someone does. Without `--ask-at` the answer goes to the one ask open in the answerer's own local view, read before any fetch, and is carried in the op: if a different ask is open after the fetch, nothing is answered and it exits 3. With no ask open in that view it exits 3 too and says to run `quest inbox --sync`; it never answers an ask the fetch reveals. With several open it exits 2 and lists them, and `--ask-at <ask>` picks one (an empty or malformed value is a usage error). `--ask-at` naming an ask that is no longer open exits 3.

`quest answer` prints `Answered <id>: "<question>" (consent|info)`; its JSON has `question`, `consent`, `fetched` and `restored` (the status the quest now has when the answer unblocked it, read back after the submit; null while another ask is still open). Without `--ask-at`, when the seen ask was answered elsewhere and none is left open, it changes nothing and exits 0.

An answer replayed onto a tip where its ask has closed (an offline answer synced after the ask was replaced or answered elsewhere) is not lost and not applied. It lands in the log as a note:

```
[answer-skipped] ask=<id> by=<who> :: <answer>
```

A skipped answer stays listed by `quest inbox` and `quest show` (`skipped` in `--json`) until a later answer lands on the quest, whether or not an ask is open. The replay that lands one prints `warning: answer on <id> for <ask> was kept as a skipped note` from every command that syncs (`log`, `show`, `next`, `take`, `inbox --sync`, `sync`) and from the SessionStart summary, and `quest answer` exits 3 with `answered: false, skipped: true` when its own submit landed one. `quest take` on a quest with an open ask records the owner and leaves it blocked (it says `still blocked on N open ask(s)`; `blocked_on_asks` in `--json`).

While a quest has an open ask, `quest done` and `quest status` (to anything but `blocked`) are refused with exit 3 and a message naming `quest answer`. `--force` makes the change and closes the asks that were open in the view it was made from (each op carries them as `seen_asks`) with `[answer] ask=<id> by=status :: closed by status <status>`; if another ask is open when it applies, the whole change is refused. A refused change never applies later: the journaled op is replaced by a note in the quest log recording the refusal, and the replay that refuses it prints a warning. A free `quest note` whose text starts with `[ask]`, `[answer]` or `[answer-skipped]` is stored with a `note: ` prefix so it never parses as one.

`quest inbox` reads every configured log from the local checkouts (`--sync` fetches them first) and prints a `Needs you: N asks, N to check, N blocked, N stale` header, then one line per open ask:

```
ask [consent|info] <repo> <id> <title>: <question> (from <asker>, <age>, at <ask>)
```

Asks sort consent first, oldest first; skipped answers follow, then quests to check, oldest first, as `check <repo> <id> <title>: <what to confirm> (<age>)` (`check` in `--json`). Blocked quests with neither an ask nor a check and stale claims follow, then a line for any log that is unfetched, unreadable, needs a newer plugin, or was last synced over an hour ago. In `--json`, each ask has `ask_at` (the current ask's id, what `--ask-at` takes) and `asked_at` (the oldest ask it superseded, else its own time: the age shown). Last sync is the mtime of the per-log `journal/<slug>.synced` marker in the state directory, touched on each successful fetch.

### Repo keys

`--repo <key>` addresses a log from any directory. The key is the repo key as listed in `config.json`, its slug (lowercased, non-alphanumerics as `-`), or its alias (the last path component, lowercased). It must match exactly one configured log: an unknown or ambiguous key exits 2 and lists the candidates. `--repo` is rejected (exit 1) for `init` and `migrate`, which run from the repo itself, and for `inbox`, which always spans every configured log.

### Hook spool

Apart from session start, which fetches the code repo and syncs the log under the per-log lock, hooks never take that lock, write the journal or touch the network. A hook that records ops appends them to `journal/<slug>.hooks.jsonl` in the state directory; the next `quest` command that syncs moves them into the journal, and reads see them applied on top of the fetched log. Only `ask`, `create_ticket`, `note` and `landed` ops are spooled. A spooled op (an ask, a quest filed by Encumbrance, or a landed marker) reaches other machines only after a quest command or a session start syncs on this machine.

Sessions on different plugin versions share the journal. A sync that finds an op its version does not have pushes the others, keeps that one queued for a newer version, and warns `unknown op: <name>`. Versions without this rule drop such an op, so restart sessions opened before an update.

### Stop hook (opt-in)

Off by default. With `{"asks": {"stop_hook": true}}` in `settings.json` under the state directory, a session that ends with a line starting `QUESTION: <text>` in its last message files that text as an ask (`consent=unknown`, `from=<quest id>`) on the one quest it has in progress, through the spool. It does nothing when the session owns zero or several in-progress quests (a quest already waiting on an ask is blocked, so it does not count). The hook fails open and logs errors to `hook-errors.log`.

## Encumbrance (opt-in)

Off by default. `quest encumbrance enable [--cap N] [--default-log KEY]` turns it on (cap 3 unless set; `disable` turns it off; `status [--json]` shows the count). It caps how many sessions you keep open on one machine: a session counts while it has not ended, is not exempt, and its transcript (or, failing that, its heartbeat) was touched within 12 hours, in any repo. Print-mode runs (`claude -p`) and sessions started with `WIP_EXEMPT=1` are never counted or gated.

The gate runs once per session, on its first prompt after a fresh start (not on resume, compact or clear). When the count, this session included, is above the cap, the prompt is filed as a todo quest in the repo's log (or in `--default-log` when the session is outside a repo) through the hook spool, and the session is told not to start until you choose. A first line that names an open, unclaimed (or self-claimed) quest id passes without filing. The user sees one of:

- `Over-encumbered (<n>/<cap>). Filed as <id>: start anyway, or archive this session to leave it queued.`
- `Over-encumbered (<n>/<cap>). Nothing could be filed: archive this session, or start anyway.`

The desktop app does not show hook output, so the model is told to repeat the line word for word. The hook never takes the log lock, writes the journal or touches the network, fails open, and logs errors to `hook-errors.log`.

Privacy: a filed title is the prompt's first non-empty line that is not a slash command, cut to 80 characters, with token-like strings replaced by `[redacted]`. With a `same`-mode log, the next sync pushes that title to the code repo's remote. The full prompt is never stored.

## Known limits

- The pane cannot jump to another session.
- Stop hook firing, `CLAUDE_ENV_FILE` export visibility, and `additionalContext` delivery were verified from documentation only, not against a live platform. See `docs/platform-notes.md`.

## Development

Run the Python tests with `python3 plugins/quests/tests/run.py` from the repo root (`-j N` sets how many processes run at once).
