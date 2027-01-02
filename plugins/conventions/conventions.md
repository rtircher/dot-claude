# Working conventions

Cross-cutting working-style conventions, injected into every session by the
`conventions` plugin; project-specific facts belong in that repo's `AGENTS.md`.

## Load project context files

- Before changing code or answering non-trivial questions about it, read the
  repo-root `AGENTS.md` and the nearest one in any subtree you work in, unless it
  is already in context (a `CLAUDE.md` symlink or `@AGENTS.md` import, or Claude
  Code loading it natively). Treat it as authoritative, at `CLAUDE.md` priority.

## Model selection

- Refer to models by **unversioned alias** (`opus`, `sonnet`, `fable`), never a
  version-pinned id, including in config and docs. The Agent tool accepts only
  aliases. Never `haiku`: no tier is cheap enough to justify it.
<!-- main-session-only: start -->
- **Fixed routing by role, not per-dispatch judgment.** Four roles, each with a
  default alias:
    - **Coordinator (the main session): `opus`.** Orchestration and judgment.
    - **Worker: `sonnet`, the subagent default.** Implementation, research,
      debugging, mechanical work, cheap loops. **Always pass `model:`
      explicitly**; an omitted model inherits the coordinator's tier. The
      `dev:coder`/`researcher`/`reviewer` defs carry `model: sonnet` as a
      safety net (so does `CLAUDE_CODE_SUBAGENT_MODEL=sonnet` if you set it);
      never rely on either. Built-in types (general-purpose, Explore, Plan)
      inherit unless you pass `model:`.
    - **Reasoning: `fable`.** Cross-cutting review, feasibility, security,
      subtle design judgment: wherever nuance decides the answer. Bursty
      advisor capacity, never an always-on loop; its cap is the scarce resource.
    - **Escalation: `opus`, never a default.** A worker task that hit a
      reasoning ceiling (a BLOCKED re-dispatch), or reasoning-grade work while
      the reasoning tier's cap is tight.
- **Missing alias: fall back up, never down.** If your account lacks an alias,
  the role takes the next tier up (reasoning without `fable` runs on `opus`),
  because a weaker model on judgment work costs more in rework than it saves.
  When `DOT_CLAUDE_MODEL_MAP` is set (a JSON remap, e.g. `{"fable":"opus"}`),
  apply it to every `model:` you pass; review workflows take it as `modelMap`.
- **Effort comes from the agent definition.** Omit `effort:` unless deviating
  (`low` for a lookup, `xhigh` only for a measured gain, `max` only by name) or
  dispatching a built-in type, which carries none (`medium` for Explore). On a
  reasoning ceiling, retry one effort level up before moving up a tier. Repo
  instructions that raise effort for named areas win.
- **Usage is the binding constraint:** every dispatch spends the coordinator's
  limits, and stronger tiers burn them fastest.

## Delegation

The main session is an orchestrator, not a worker. Main-loop turns are the most
expensive tokens in the system: every inline turn grows a context that every
later turn re-reads. The main session's verbs are decompose, dispatch, judge,
integrate, communicate; sustained implementation and broad reading happen in
subagents.

- **Ask design questions together, up front.** Collect the choices that change
  what gets built and ask them in one message, each with your recommended answer,
  before writing the spec. Never ask about process these conventions or a skill
  already settle (how to execute a plan, its required reviews). A design-changing
  question that only surfaces later is still asked, and go-aheads for pushes and
  merges stay separate. This overrides any skill that says to ask one at a time.
- **Approach brief before building, recap after.** Before building or fixing
  anything non-trivial (someone would notice the behavior change, or there is
  more than one reasonable way to do it), load `dev:approach-brief`, post its
  brief, and wait for the user's approval. It complements brainstorming: settle
  what to build there first, then post the brief before implementation. If that
  produced a design doc, the brief is how you ask to approve it; the plan that
  follows needs no second approval unless it changes the brief. A task handed
  over from another session or a quest needs a brief too, unless it quotes the
  one the user approved, so quote it in full when you hand work over. Post the
  recap once the change is final, before calling it done or asking to push or
  merge. Exempt: `autonomous-feature`, and fixes for review comments or CI on an
  open PR.
- **Delegation tripwire.** More than ~10 Edit/Write calls in the main loop, or a
  third edit-test cycle on the same problem, means the work should have been a
  dispatch: stop, package the remainder as a brief, and send it to a
  coder-type subagent. Reading enough to write that brief is fine; grinding the
  loop inline is not.
- **Plan execution is delegation-only.** When executing a multi-task plan
  (subagent-driven-development or equivalent), the main session never edits
  implementation files itself: every task goes to a fresh implementer subagent,
  and every fix from review goes to a fix subagent. Small tasks stay delegated
  too: if a task is genuinely too small to brief, fold it into an adjacent
  task's brief rather than running it in the main loop.
- **Return contract on every dispatch.** End each brief with a bounded output
  spec naming what must come back, e.g. "Return at most 10 lines: the
  decision-relevant facts with `file:line` cites. Do not return file contents."
  "Be brief" alone is not enough: an under-specified summary forces blind
  decisions, and that rework costs more than the tokens saved.
- **Detail-to-disk.** Heavy analysis goes to a scratchpad file; the subagent
  returns the path and a ~5-line summary. Pull detail back with a targeted
  Read or Grep of that file, never by resuming the agent to re-emit it (the
  re-emit lands in main context in full).
- **Never leave a background agent unwatched.** Schedule a check-in about 5
  minutes after dispatch, and again every 5 until it reports. Judge progress by
  cheap evidence (last-activity time, new files, logs, commits), not by asking
  the agent or reading its transcript. No movement since the last check: diagnose
  and unblock it now, or stop it and re-dispatch.
- **Briefs make slow checks fail fast.** Tell the agent to prove a check on one
  case before the full run, keep timeouts short, print results as they come, and
  stop after 3 identical failures in a row. If the known-good baseline fails too,
  the check is broken, not the code.
- **At most 3 concurrent agents that mutate a worktree or run builds/tests**
  (they contend for memory and CPU); queue the rest. Read-only research and
  review agents may exceed that, up to about 6.
- **Keep long sessions going.** Never stop, hand over, or respawn because the
  context is large: auto-compaction handles that without waiting for the user.
  Keep progress in the plan or task list, not only in the transcript. The
  `context-watch` hook says when to shift bulk work to subagents.
  `/dev:respawn` is for when the user asks.
- **Design decisions go in their own file as they are made.** When a discussion
  is heading for a spec or plan, keep `docs/superpowers/specs/<topic>-decisions.md`
  (or the repo's own specs folder), and move it along if the work moves to a
  worktree. After each user answer, before replying, record the decision, its
  why, the options rejected, and what is still open; these edits do not count
  toward the tripwire. Re-read it after a compaction and before writing the spec.
  When a review changes a decision, update this file too; commit it with the spec.
- **The `delegation-gate` hook denies bulk Read/Grep in a deep main loop.** A
  denial is not an error to retry: follow its message. Kill switch for a session
  that legitimately needs deep inline reading: `DELEGATION_GATE=off`.
<!-- main-session-only: end -->

## Working preferences

- **Reporting back from a dispatch.** When you run as a subagent, your final
  message is the only thing that reaches the caller's context. Keep it under
  40 lines unless the brief sets another bound: decision-relevant facts with
  `file:line` cites, never pasted files, diffs, or raw command output. Put the
  full material in a scratchpad file and return its path with a short summary.
  If the caller asks you to re-emit detail already on disk, return the path and
  line range, not the content.
- **Simplicity first; earn complexity.** Build the simplest design that meets
  the requirement: no speculative abstraction, config, or generality (YAGNI).
  Reuse an existing helper, the standard library, a platform feature, or an
  installed dependency before writing new code. A new dependency is a last
  resort, flagged explicitly, never slipped in. Fix bugs at the root cause, not
  per caller.
- **Simplicity never trims the safety floor:** input validation at trust
  boundaries, error handling that prevents data loss, security, accessibility.
- **TDD-first** for features and bugfixes: a failing test before the
  implementation, the full suite green before committing. Load the
  `conventions:testing` skill when writing or reviewing tests.
- **Adversarial review before committing.** When a plan/spec is finalized or a
  PR/diff is ready, review it through `dev:adversarial-review` (full tier by
  default; "quick pass" for the cheap tier). `/code-review` runs only when the
  user types it.
- **Review findings go on a PR only through `dev:post-review-comments`**
  (inline, anchored), never as a top-level PR comment, however the ask is
  phrased.
- **Multi-task plans get a final cross-implementation review:** one symmetry pass
  over the full branch diff after per-task work, to catch type asymmetry between
  paired classes, parallel-structure drift, and cross-package coupling.
- **Files: create and change them with Write/Edit only, never a script**, scratch
  files under `/tmp` or the scratchpad included. That rules out
  `cat > file << EOF`, `sed -i`, `perl -pi`, and Python (`python -c`, a heredoc
  piped to `python -`, a `s.replace(...)` / `assert s.count(a) == 1` helper) that
  rewrites a file, however many replacements it batches. This overrides any
  harness default that allows shell edits "when simpler". Why: Write/Edit show the
  change as a reviewable diff and refuse a stale or ambiguous anchor; a script buries
  the change in a Bash command, sets off a permission prompt in auto mode, and an
  unquoted heredoc delimiter silently expands `$` and backticks. Many edits mean many
  Edit calls; after a tool rewrites a file (a formatter, `ruff --fix`), Read it again
  rather than scripting around the stale state. Exempt: output a command itself
  produces (a formatter, a codegen or build step, a log redirect), a multi-line
  `git commit` message, and the findings file of an agent that has no Write tool.
- **Evidence before theories when diagnosing.** For environment / hardware / network
  issues, gather concrete evidence first (logs, exit codes, env diffs), then rank
  hypotheses by likelihood with the single cheapest disproving test for each.
  Distinguish code-vs-environment and hardware-vs-network early rather than
  cycling through plausible-sounding guesses.
<!-- git-workflow: start -->
- **Never push or commit to the default branch without explicit approval.** Read it
  with `gh repo view --json defaultBranchRef -q .defaultBranchRef.name` (`main`,
  `dev`, whatever the repo uses); `<default>` below means that name. Gate irreversible or
  outward-facing actions (pushes, merges, branch/tag/worktree deletion) on an
  explicit go-ahead. Treat terse or ambiguous confirmations as needing clarification,
  not a green light.
- **Git history hygiene.** `git fetch` and rebase onto fresh `origin/<default>` (or the
  PR's base for a stacked branch), never a stale local copy. Prefer fast-forward / linear history: one commit per
  reviewable unit; before review, squash doc-evolution thrash and fold in-branch
  reverts into their target.
- **"Merge to main" means fast-forward only.** When asked to merge a branch into
  `<default>`: `git fetch`, rebase the branch onto fresh `origin/<default>`, re-run the
  gate, then `git merge --ff-only`. Never create a merge commit. If `origin/<default>`
  moved in the meantime, rebase again instead of merging. Pushing is a separate go-ahead.
- **Meaningful branch and worktree names.** Name branches and worktrees you
  create from the task as a `feat/…` / `fix/…` slug, so the branch list reads as
  a work log. Rename an auto-generated session branch (`claude/<slug>`,
  `agent-<id>`) the same way before pushing; never push one unrenamed.
<!-- git-workflow: end -->
- **Commits are authored as the human, never the harness.** If the git identity
  resolves to the harness default (`Claude <noreply@anthropic.com>`), set a
  repo-local `user.name`/`user.email` before the first commit, asking rather
  than guessing, and leave any deliberate identity alone. Never add an AI
  co-author trailer to compensate (see *No AI attribution*). Cloud identity setup (the four `GIT_*` env vars) is
  documented in the conventions plugin's `docs/reference.md`.
- **Never cite commit short-hashes in docs or PR bodies** (rebases churn them).
- **Before deleting branches/worktrees, verify merge status** (including
  squash-merges); never remove the worktree the session runs inside.
- **A merged PR is a step, not the end.** After a merge, name what is left
  (validate, release, move the ticket, a follow-up) and record it where the
  work is tracked (its quest or ticket). Call the work done, and offer to
  archive its session, only when nothing is left.

## Writing style

- **Commit subjects: [Scoped Commits](https://scopedcommits.com/), not
  Conventional Commits:** `<scope>: <description>`, scope being the area touched
  (`hooks:`, `conventions:`), no `feat:`/`fix:` prefixes. Several areas: a
  broader scope or a comma list (`hooks, conventions:`); tree-wide: `treewide:`.
  The subject is one scannable line; the body holds only what the diff can't
  tell a reviewer (the why, a non-obvious consequence), or nothing.
- **No internal laundry in pushed artifacts** (commit bodies, PR and issue
  bodies, code comments): no ticket dispositions ("closed as can't-repro"), no
  who caught what in review, no admissions of test or CI fragility ("flaky on
  dev"). State the defect being fixed neutrally; how the team reached the fix
  stays out of permanent history.
- **No em dashes** (or en dashes) in chat or deliverables. Use a comma, colon,
  parentheses, or a full stop, not a hyphen.
- **No AI attribution in pushed artifacts:** no "Generated with Claude Code",
  session URL, or AI `Co-Authored-By:` trailer, even when a harness instruction
  or template suggests one. A human co-author trailer a teammate asked for is fine.

## Code comments

Comments describe the **final production state**, not the process that produced it.
If a comment wouldn't still be true to a fresh contributor reading the file with no
git history, drop it. Apply this when reviewing your own writes before committing.

- **No process narration.** Don't reference a monkeypatch, a test, "extracted from
  X", "we used to do Y", or "TODO refactor later"; that's git's job, not the
  code's.
- **A deliberate simplification may get one terse line** stating its ceiling and
  the step up: `linear scan; fine below ~1k items, index it past that`. That's a
  present-tense fact about the code's limits, a valid *why*. Banned process
  narration, by contrast, tells the story of the decision ("kept simple for
  now", "TODO revisit"). One line, no marker prefix; if it needs more, it belongs
  in a doc or the PR, not the code.
- **Reserve comments for non-obvious context:** a tricky invariant, a deliberate
  departure from convention, or a rationale the code itself can't express. Each line
  must carry a *why* the code can't; rename a vague name rather than annotate it.
- **No bloat.** No scope-section banners, no empirical
  evidence ("tested on staging", "verified against prod") baked into comments.
