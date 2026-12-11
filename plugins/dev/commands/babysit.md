---
description: Shepherd my open PRs until merge-ready (address review comments, rebase, chase CI); loops by default, `once` for a single pass
disable-model-invocation: true
allowed-tools: Bash(gh search prs:*), Bash(gh repo view:*), Bash(printenv DOT_CLAUDE_BABYSIT_REPOS), Bash(gh pr view:*), Bash(gh pr diff:*), Bash(gh pr checks:*), Bash(gh pr review:*), Bash(gh api:*), Bash(git fetch:*), Bash(git rev-parse:*), Bash(git status:*), Bash(git log:*), Bash(git diff:*), Bash(git push:*), Bash(jj root:*), Bash(bash ${CLAUDE_PLUGIN_ROOT}/skills/pr-comments/scripts/unresolved-threads.sh:*), Skill, Read, Edit, Write, Grep, Glob
---

Keep my open PRs moving toward merge: address new review comments, rebase what has
fallen behind, and chase down red CI. Each pass runs unattended on a timer, so the
overriding design rule is that a pass with nothing to do is a harmless no-op.

Arguments, in any order, all optional:

- a **PR number or URL** scopes every pass to that PR (a bare number means the current
  directory's repo); without one, a pass sweeps every open PR you authored in the
  configured repos (below).
- an **interval** (`10m`, `1h`) overrides the default of `15m` between passes.
- **`once`** runs a single pass and stops.

## Repos to watch

The repo list is yours, not this plugin's: set `DOT_CLAUDE_BABYSIT_REPOS` in the `env`
block of your Claude Code `settings.json` to a JSON object mapping each repo to its
local clone, or to `null` for a repo you want watched but not edited:

```json
"DOT_CLAUDE_BABYSIT_REPOS": "{\"acme/app\": \"~/src/app\", \"acme/infra\": null}"
```

Read it with `printenv DOT_CLAUDE_BABYSIT_REPOS`. Unset, the list is the current
checkout's repo alone (`gh repo view --json nameWithOwner -q .nameWithOwner`), with
the checkout as its clone. If that also fails (not in a GitHub repo), stop: say that
`DOT_CLAUDE_BABYSIT_REPOS` is unset and the current directory is not a GitHub repo,
and do not start the loop.

## Looping (default)

Without `once`, run one pass now (below), then keep it going: invoke the `loop` skill
with `<interval> /dev:babysit once [<PR>]`. The inner `once` is what stops each pass
from scheduling another loop. Say in one line that the loop is running and how to stop
it. If the host cannot loop (no `loop` skill), say so and suggest re-running on demand.

If the host offers an event-driven monitor for a PR (for example a desktop app that
wakes the session on CI failures, conflicts and review comments), that beats polling:
for a scoped PR, offer to enable it instead of looping. Never loop on a PR that
monitor already watches.

## The loop contract — read before acting

This runs unattended on a timer. Those three properties are what keep that safe:

- **Idempotent.** Every action is keyed to a self-clearing signal (an *unresolved*
  review thread, a *behind* branch, a *red* check). Resolve / fix the signal and the
  next pass skips it. Never invent work that re-fires every pass.
- **Quiet.** Report only when you *acted* or you *need a decision*. If a full pass
  found nothing actionable, end with a single terse line (or silence) — do not
  re-summarise PRs that did not change.
- **Bounded blast radius.** You operate only on open PRs **you authored**. You push
  only to a PR's *own* branch, never to its base or the repo's default branch. You never force-push (beyond the
  guarded form a repo allows for a rebase, below), rewrite shared history, merge, or
  close a PR on your own. Those are pings, not actions.

### When to stop and ping (same contract as `autonomous-feature`)

Surface to the human and wait, rather than guessing, on any of:

- **Ambiguous review comment** — different reasonable readings imply different fixes.
  Address the clear ones; ping on the rest with the comment quoted and your options.
- **Destructive or irreversible action** — force-push, history rewrite, merge, close,
  a data/schema migration, anything spending money or touching production.
- **Scope expansion** — a comment or fix is growing the PR beyond what it set out to
  do. Flag it; do not silently broaden the change.
- **Security-sensitive change** — auth, secrets, crypto, access control, PII.
- **Non-converging CI** — a check still red after you have pushed a fix for it twice,
  or a failure you cannot diagnose. Report the diagnosis and where you are stuck.

## One pass

Track progress with TodoWrite when a PR needs more than a trivial touch.

### 1. Enumerate candidates

`gh fetch` is not needed first; start from the PR list. Use
`gh search prs --author=@me --state=open --limit=100 --json repository,number,title,url`,
with one `--repo=<owner>/<repo>` per repo in the list (or just the PR from the
argument), not `gh pr list`, which sees only the current directory's repo. Key every PR by `<owner>/<repo>#<n>` from `repository.nameWithOwner`
and pass `-R <owner>/<repo>` to every `gh pr` call on it, even one in the current
repo. Pull state with the read-only views you need: `gh pr view <n> -R <owner>/<repo>
--json number,title,headRefName,baseRefName,mergeable,mergeStateStatus,reviewDecision,statusCheckRollup`,
`gh pr checks <n> -R <owner>/<repo>`, `gh pr diff <n> -R <owner>/<repo>`. Do not
guess a PR's state; observe it.

Unresolved review threads are not a `gh pr view` field. Read them with
`bash "${CLAUDE_PLUGIN_ROOT}/skills/pr-comments/scripts/unresolved-threads.sh" [<n>|<url>]`
(the `pr-comments` skill's script, in this plugin): one row per thread with the
thread `id` that resolving needs. With no argument it covers your open PRs in
every repo, so call it once per enumerated PR with its `url` instead.

Detect the current checkout once per pass. Its repo is
`gh repo view --json nameWithOwner -q .nameWithOwner`; a PR whose repo differs is
**remote** (below). It is a jj repo when `jj root` succeeds and `git rev-parse --show-toplevel` fails or prints the same path; a git worktree nested in a jj repo prints its own path, so it is plain git. That changes how threads and
rebases are handled below, for PRs in this repo only.

A **remote** PR still gets every read, and thread replies and resolves (they go
through the API). Anything that edits its code (a thread fix, a CI fix, a rebase)
needs that repo's own checkout: work there only when `DOT_CLAUDE_BABYSIT_REPOS` maps
the repo to a clone, and follow that clone's instructions (its `AGENTS.md` /
`CLAUDE.md`), not this one's. With no clone, report the PR with its signal and what
it needs instead of acting.

In a cloud session where `gh` is absent, use the GitHub MCP tools for the same reads
and writes (`pull_request_read`, `get_job_logs`, `add_reply_to_pull_request_comment`,
`resolve_review_thread`, `push_files`, and so on). Same behaviour, different transport.

### 2. Triage each PR by signal, act on the clear ones

Work a PR only when it shows one of these. Otherwise leave it untouched.

- **Unresolved review threads.** For each actionable thread: make the change on the
  PR's branch, verify it (below), push, then resolve the thread so it does not
  re-fire next pass. If you decline a suggestion, reply on the thread with the
  one-line reason and resolve it — do not leave it dangling. Ambiguous threads are a
  ping, not a guess. In a jj repo, hand the fixing to the `pr-comments` skill (jj repos block `git switch`, so branch handling belongs to it).
- **Behind base / merge conflict.** Act only on a conflict, or when the base's
  branch protection requires an up-to-date branch (merge state `BEHIND`); merely
  trailing the base is not a signal. For a PR in the current jj repo, delegate the
  rebase to the `restack` skill when it exists, which rebases, resolves, tests and
  pushes; `restack` acts only on the repo it runs from, so never hand it a remote PR.
  A remote PR follows its own repo's rebase instructions in its known clone, or is
  reported as needing a rebase. In a plain git repo this command holds no `git rebase` permission: report the PR as
  needing a rebase onto `origin/<baseRefName>` (from `gh pr view --json baseRefName`;
  a stacked PR targets its parent branch, not the trunk) and let the user run it.
  Resolve only *mechanical* conflicts; a semantic conflict is a ping. Pushing a rebase
  rewrites the branch, so it is a ping unless the repo's instructions allow a guarded
  force form (such as a lease pinned to the remote tip you just read); use only that.
- **Red CI.** Read the failing job's logs and diagnose (the repo's instructions may
  name a log-fetch tool for its CI; use it). Fix only clear, in-scope
  failures (lint, formatting, an obvious bug, an import). Re-run a failure that is
  infra, not the PR, without asking: a stage or pipeline timeout, a node or cluster
  hiccup, or a known flake, with no failing test and nothing in the diff tied to it.
  Trigger the re-run through the CI's own API or UI (the repo's instructions name
  how), once per failure, and report each one in the delta. A second red build on the
  same PR is investigated, not re-run. Never skip, override or mark a check passed.
  A real design failure, or one still red after two fix attempts, is a ping per the
  contract.
- **Approved, green, mergeable.** Do **not** merge — merges are gated on explicit
  approval. Report the PR as ready to merge and stop there.

### 3. Verify before every push

Never push a fix you have not checked. Run the project's own verification (its tests
/ lint / build, per `AGENTS.md` and the TDD convention) and confirm it is green
before pushing. A fix that breaks the build is worse than the comment it answered.
One tidy commit per addressed unit.

### 4. Report the delta only

Close the pass with a tight summary of what *changed* this pass — per PR, what you
addressed and pushed, and any PR now flagged for a human decision (ready-to-merge, or
a ping). If nothing was actionable across the sweep, say so in one line, or end
silently. Do not restate unchanged PRs.
