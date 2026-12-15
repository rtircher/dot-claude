---
name: respawn
description: Respawn this Codex chat into a fresh named chat with a handover and an isolated checkout. Use when the user explicitly asks to respawn or start a clean replacement session.
---

# Codex respawn

Use Codex's `create_thread` tool to start a new top-level chat with a concise
handover. Preserve the Claude respawn contract: isolated checkout, committed
state, a title chosen at creation, and orientation before continuing the work.
This is the Codex adapter for `dev:respawn`; do not execute the bundled Claude
command or its session-management scripts.

Read `../../references/codex-runtime.md` relative to this skill directory for the plugin runtime rules. Read the bundled `commands/respawn.md` through the plugin root's `SOURCE.json` for the shared workflow.

## Gather and preserve state

1. Confirm that the user asked to respawn. A request to install or modify this
   skill does not request a new chat. Discover the available `create_thread`
   tool and inspect its current schema; on this host it is
   `mcp__codex_app__create_thread`. Discovering a tool is the capability check;
   calling it starts a real chat.
2. Resolve the main repo and current checkout. The bundled upstream
   `scripts/repo-key.sh` is read-only and handles Git and jj: resolve its path
   through this plugin's `SOURCE.json`. Inspect the current branch or jj
   bookmark, status, recent commits, diff summary, and worktree/workspace list.
   If no repo or resumable task exists, explain that and stop.
3. A fresh checkout sees committed work only. If there are uncommitted changes
   and no existing authorization to commit them, ask whether to commit named
   files, leave those changes behind, or cancel. Explain that this choice is
   needed because the replacement starts from a commit. Never stage everything
   indiscriminately. Record the user's choice and any excluded work.
   For jj, commit the intended working-copy changes and verify `@` is empty
   before capturing `@-`; after an explicit leave-behind choice, use `@-` and
   record that `@` was excluded. In Git, capture `HEAD` after the choice.
4. Choose a readable chat title and a free `codex/<task-slug>` branch/bookmark.
   Check names against existing branches/bookmarks and worktrees. Pin the full
   base commit ID. Warn that ignored files, dependencies, and environment files
   may need setup in the replacement checkout.

## Write a durable handover

Write a unique Markdown file under `$CODEX_HOME/state/handover/` (default
`~/.codex/state/handover/`). Include the repo key, task slug, UTC timestamp, and
a random suffix in its name. Do not overwrite or sweep other handovers.

Record the main repo, source checkout, destination branch/bookmark, base commit,
and actual timestamp. Use the shared handover sections: Task & goal, Current
state, Key decisions, Key files & pointers, Next steps, Open questions / blockers.
Keep concrete file:line pointers and observed validation results. Record
uncommitted or ignored work that will not travel, pending approvals, and any
active quest ownership. Do not release a quest until launch is confirmed, and
include its ID so the successor can reclaim it on the user's go-ahead.

## Launch the replacement

Select a target on the same host with access to the repo and handover:

- Discover `list_projects` (here `codex_app__list_projects`) and match the
  observed main repo path and host against its returned project metadata.
  Use the returned project ID, never one guessed from the folder's name.
- When a verified project ID is available and this is a plain Git repo, use
  `target.type: "project"`, that `projectId`, and
  `environment: {"type":"worktree","startingState":{"type":"branch","branchName":"<base-commit>","onMissing":"error"}}`.
  This pins the source revision rather than the project's default branch.
- Otherwise verify that the tool can target a specific directory on this
  executor/host before creating any checkout. A path alone does not select a
  remote host. If the destination cannot be established, use the manual fallback.
  Then prepare an isolated checkout using the host's managed worktree facility
  or its documented Git worktree path. In a jj repo, use
  `~/dot-files/hooks/setup-jj-workspace.sh` and the repo's jj instructions;
  never make an ordinary Git worktree of a jj repo. Use the freshly created
  checkout as the target directory, through the tool's supported target fields.
  The current schema accepts
  `target: {"type":"projectless","directoryName":"<absolute-checkout-path>"}`.

Pass `title` and `prompt` to `create_thread`. Omit model, thinking, and speed
unless the user explicitly selected them for the replacement. The prompt must
contain the absolute handover path and these instructions:

> You are a fresh replacement chat. Read your repository and personal
> instructions, then the handover at <exact path>. Confirm the main repo and
> base commit match and that you are in your own isolated checkout on the
> intended host. Stop on a mismatch. Create or rename only this new checkout's
> branch/bookmark to the destination recorded in the handover; never switch into
> another live checkout. Follow the repository's jj instructions when relevant.
> Read only the pointers needed for the first next step. Report the task, state,
> verified results, and immediate next action, then wait for the user's go-ahead.
> Do not repeat completed investigation or tests without a new reason.

The handover owns the base commit and destination branch; derive launch
arguments from it. Include a one-paragraph task summary in the prompt so a
missing handover can be reported meaningfully. Do not use `fork_thread`,
`create_side_chat`, `handoff_thread`, or a subagent as a substitute for a fresh
top-level chat.

## Finish or recover

On confirmed creation, report the returned chat link/ID and handover path, then
stop working here. The successor orients and waits, as Claude takeover does.
Leave this chat, its branch, and its checkout intact. Worktrees do not clean
themselves up; removal needs ownership, dirty-state, and merge-status checks
after the user confirms the old session is closed.

If the tool is absent, the target is unsupported, or creation fails, preserve
the handover and provide the same resume prompt for a manually opened chat.
An uncertain result may already have created a chat: inspect any returned
receipt or available chat lookup before retrying. Do not launch duplicates or
claim success from a missing/error response. Do not publish a carrier branch,
copy credentials, or archive/delete anything as a fallback.
