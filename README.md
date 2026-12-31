# dot-claude

My personal [Claude Code](https://code.claude.com) plugin marketplace — the single
source of truth for cross-cutting conventions and workflow skills I want in **every**
project, local and cloud, without re-embedding them per repo.

Project-*specific* facts stay in each repo's `AGENTS.md` / `CLAUDE.md`. This repo
holds only what generalizes.

## Plugins

| Plugin        | What it does                                                                                  |
| ------------- | -------------------------------------------------------------------------------------------- |
| `conventions` | Always-on working-style rules (TDD, git hygiene, review gates, no-heredoc, model selection), injected into every session via a `SessionStart` hook and, minus the orchestration sections, into code-writing and code-judging subagents (the `dev` plugin's `coder`/`researcher`/`reviewer` and the built-in `general-purpose`) via a `SubagentStart` hook whose `matcher` in [`hooks.json`](plugins/conventions/hooks/hooks.json) selects those agent types; Explore, Plan, and lens reviewers get nothing. Edit [`conventions.md`](plugins/conventions/conventions.md). Task-specific rules load on demand as **skills** instead: `testing` (test-writing and test-review discipline) and `toolchain` (mise pinning). |
| `dev`         | On-demand software-development tooling: the `approach-brief` (a one-screen brief of a change to approve before it is built, then a recap against it), `design-doc`, `adversarial-review`, `post-review-comments`, `pr-comments` (works through unresolved review threads on your open PRs, any repo), and `autonomous-feature` **skills**, the `/dev:babysit` (loops by default) PR-loop **command**, the `/dev:done` close-out (checks the session's work is committed, pushed and delivered, updates its quests, then archives it) plus the `/dev:handover` + `/dev:takeover` + `/dev:respawn` session-continuity ones (respawn works from cloud sessions too, handing over via a pushed `handover/<slug>` branch and a copy-paste resume prompt) and the `/dev:init-cloud-parity` **cloud-parity scaffold**, and the `coder` (worktree-isolated) + `researcher` (read-only) **agents** for parallel subagent work. |
| `quests`      | A shared, repo-local quest log (main quests and quests stored as plain markdown files on a git branch) that every local and cloud session can read and update, so parallel sessions see the same work. Side quests get filed instead of lost. Logs created under the plugin's earlier name are migrated automatically. |

## Adversarial review: which entry point

| You want | Use | Where it runs |
| -------- | --- | ------------- |
| Full review of a spec, plan, PR, or diff (the default) | Ask for a review, paste a PR URL, or say "adversarial review" / "deep review". The `adversarial-review` skill runs its full tier: the `dev:review-workflow` engine when the Workflow tool exists, else its manual path. | Local and cloud |
| Quick PR review (1 to 4 agents, unverified) | Say "quick pass" or "quick review". Same skill, quick tier. | Local and cloud |
| Review and fix until clean | Ask for a gated review: the `dev:gated-review` workflow loops review, fix, re-review for up to 3 rounds and returns clean or the contested findings. | Local only (needs the Workflow tool) |
| A whole feature end to end | `/dev:autonomous-feature`, which reviews the spec, the plan, and the diff itself: gated review locally; in cloud, one manual-path review per phase (no fix loop, no skeptic verify). | Local and cloud |

Don't pick `dev:review-workflow` from the skill list directly: it needs the args
(artifact digest, reviewer names) that the skill assembles.
In cloud sessions neither workflow can run (there is no Workflow tool), even though
both appear in the skill list.

## Enable it

Register the marketplace and turn on the plugins in a `settings.json` —
`~/.claude/settings.json` for **all local projects at once**, or a repo's committed
`.claude/settings.json` so **cloud sessions** of that repo pick it up too:

```json
{
  "extraKnownMarketplaces": {
    "dot-claude": { "source": { "source": "github", "repo": "rtircher/dot-claude" } }
  },
  "enabledPlugins": {
    "conventions@dot-claude": true,
    "dev@dot-claude": true
  }
}
```

Cloud sessions fetch this from GitHub, which is on the default Trusted network
allowlist — no setup script or auth needed while this repo stays public.

To get `conventions` and `dev` in **every session on a cloud environment**, including
repos with no `.claude/`, save [`cloud-setup.sh`](plugins/dev/scaffold/cloud-parity/cloud-setup.sh)
as that environment's Setup script. It installs both at user scope when the
container is built, so sessions get the version from that build. If `claude` is not on
PATH at that point or GitHub is unreachable, the script logs it and carries on, and
only repos with the seed below recover in-session. A repo that enables
them too loads each once; `"dev@dot-claude": false` in a repo's `enabledPlugins` turns
one off there. `quests` stays opt-in per repo, because without a quest log it only adds
noise.

## Cloud-parity scaffold

The `dev` plugin carries the canonical **cloud-session-parity seed** (under
`plugins/dev/scaffold/cloud-parity/`) plus a `/dev:init-cloud-parity` scaffold that
vendors it into a consumer repo, so cloud (web) sessions behave like local ones:
apt fixes, a lazy toolchain hook, an in-session plugin rescue, a conventions
backstop, a git-identity warning, and a doctor. Every vendored artifact lives under
`.claude/cloud/`. The generic `cloud-setup.sh` also calls an OPTIONAL repo-authored
`.claude/cloud/cloud-setup-local.sh` for work that needs root at
container-build time (apt system packages, a native build toolchain), so the
vendored setup script stays byte-identical while repo-specific root setup lives in
a file the scaffold never overwrites. dot-claude is the scaffold *source*, never a
runtime dependency: everything on the cold-start path is committed into the
consumer's clone.

- Run `/dev:init-cloud-parity` **locally** in a consumer repo to vendor or refresh
  the seed. It merges `.claude/settings.json` conservatively (owns only
  `extraKnownMarketplaces` plus a touch-if-absent SessionStart hook) and writes a
  starter recipe file.
- Set all four of `GIT_AUTHOR_NAME`/`GIT_AUTHOR_EMAIL` and `GIT_COMMITTER_NAME`/
  `GIT_COMMITTER_EMAIL` in each cloud environment's env vars — cloud containers
  boot with the harness git identity, and git honors these vars natively, so
  commits are authored as the human with no scaffolding involved (author vars
  alone leave the committer field as the harness). The seed's SessionStart hook
  only warns in the repo pulse when the vars are missing. The identity
  deliberately lives in the environment settings, never in a repo.
- `init-cloud-parity.sh --check` is the network-free drift gate: it flags a vendored
  copy that differs from the canonical seed and warns when `enabledPlugins` names a
  plugin with no clone recipe.
- `bash plugins/dev/scaffold/tests/run-tests.sh` is the manual test gate for changes
  to the seed or scaffold (bash -n, shellcheck, and the fake-harness suites).
- `python3 -m unittest discover -s plugins/conventions/tests` covers the
  delegation gate (which Read/Grep calls count as bulk, and who is exempt).

## Versioning

Neither `plugin.json` declares a `version`, so on a git-hosted marketplace **every
commit is a new version** — edits propagate to all consuming projects automatically.
If you ever pin a `version`, you must bump it on every release or consumers stop
seeing updates.

## Develop / validate locally

```sh
# Add this checkout as a local marketplace and install from it
claude plugin marketplace add ./
claude plugin install conventions@dot-claude
claude plugin install dev@dot-claude

# Validate before pushing
claude plugin validate .                      # marketplace.json
claude plugin validate ./plugins/conventions  # plugin.json + hook syntax
claude plugin validate ./plugins/dev          # plugin.json + skill frontmatter
```

## Updating an installed copy

An *installed* plugin is pinned to a marketplace commit (see `claude plugin list`),
so new commits are **not** picked up automatically — not even from a local
`directory` source. On the owner's Mac, run `scripts/update-plugins.sh`: it
fast-forwards the marketplace checkout (`directory` source only), refreshes the marketplace index, bumps
each installed `@dot-claude` plugin at user scope, and prunes stale
project-scope entries. Repos that commit `enabledPlugins` for `@dot-claude` get
a project-scope entry pinned to the version current when it was created, and
`claude plugin update --scope user` never touches it; pruning lets Claude Code
recreate it at the new version on that repo's next session.

The equivalent manual commands, useful as a fallback or on another machine:

```sh
claude plugin marketplace update dot-claude     # re-read the marketplace from its source
claude plugin update conventions@dot-claude     # bump each plugin (the <plugin> arg is required)
claude plugin update dev@dot-claude
# then restart Claude Code to apply
```

`hooks/` changes likewise only take effect after the restart (or `/reload-plugins`).
Cloud sessions and the GitHub-source consumer pull from `main` on GitHub, so a change
must be merged + pushed there before `claude plugin update` can fetch it.
