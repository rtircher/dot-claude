#!/usr/bin/env bash
# vendored from dot-claude @ 77e6d0fcc8c474dba63ef81bc140361e93e967a3. Re-sync with /dev:init-cloud-parity; do not edit here
#
# Claude Code on the web: environment setup script (generic, repo-agnostic).
#
# WHERE THIS RUNS: paste the contents into the "Setup script" field of the cloud
# environment at https://claude.ai/code. It is NOT auto-run from the repo; it lives
# here only so the script is versioned and reviewable. It runs ONCE as root on a
# fresh Ubuntu sandbox before Claude Code launches, and the result is cached.
#
# Byte-identical across every repo that uses the cloud-parity seed. Two repo-agnostic
# steps, each with its own rationale below: fix apt, then install the default
# dot-claude plugins. Userspace and repo-specific work happen elsewhere (in-session via
# the committed seed; root-at-build-time work in the optional cloud-setup-local.sh,
# step 3).

set -euo pipefail

echo "==> cloud-parity setup starting"

# 1. System deps the toolchain needs on a minimal Ubuntu image. The base image
#    pre-adds third-party PPAs (deadsnakes, ondrej/php) whose host is off the
#    Trusted network tier and returns HTTP 403, so apt-get update reports a partial
#    failure (exit 100). Disable those PPAs first, and keep update/install non-fatal
#    so a flaky repo can't abort the script (under set -e). A genuinely missing
#    package surfaces at its real use, not here.
rm -f /etc/apt/sources.list.d/*deadsnakes* \
      /etc/apt/sources.list.d/*ondrej* 2>/dev/null || true
apt-get update -y || echo "WARN: apt-get update had partial failures (unreachable pre-baked PPAs); continuing"
apt-get install -y --no-install-recommends git curl unzip xz-utils ca-certificates \
  || echo "WARN: apt-get install had failures; continuing (a real miss surfaces in a later step)"

# 2. Install the dot-claude plugins that every repo gets, before the session's
#    skill/hook registration snapshot. install writes a user-scope enable into
#    ~/.claude/settings.json, so they load in every session on this environment, even
#    in a repo with no .claude/. A repo that enables them too still loads each once,
#    and a repo opts out with `"<plugin>@dot-claude": false` in its enabledPlugins.
#    quests is left to each repo's enabledPlugins: without a quest log it still adds
#    a line to every session and prompts Claude to file into a log that isn't there.
#    Repo-specific plugins (e.g. external superpowers) are fetched in-session by
#    ensure-plugins.sh from the repo's recipe list, never here.
claude_bin="$(command -v claude || true)"
echo "==> plugin pre-warm: whoami=$(whoami) HOME=${HOME:-?} claude=${claude_bin:-MISSING}"
if [ -n "${claude_bin}" ]; then
  # </dev/null: fail closed instead of hanging on a future interactive trust prompt
  # (there is no --yes flag). timeout: bound a slow cold github clone.
  timeout 180 claude plugin marketplace add rtircher/dot-claude </dev/null \
    || echo "WARN: 'marketplace add rtircher/dot-claude' failed; only a repo with the cloud-parity seed retries in-session"
  for plugin in conventions dev; do
    timeout 60 claude plugin install "${plugin}@dot-claude" </dev/null \
      || echo "WARN: 'plugin install ${plugin}@dot-claude' failed; only repos that enable it themselves will load it"
  done
  echo "==> marketplaces on disk after pre-warm:"
  ls -1 "${HOME:-}/.claude/plugins/marketplaces" 2>/dev/null | sed 's/^/  marketplace: /' || echo "  (no marketplaces dir)"
else
  echo "==> 'claude' not on PATH at setup time; skipping plugins (only a repo with the cloud-parity seed clones in-session)"
fi

# 3. Repo-specific root setup. Work that needs root at container-build time (apt
#    system packages, a native build toolchain, frozen installs) CAN'T run in the
#    non-root in-session hooks, so a repo puts it in an OPTIONAL committed script.
#    This is the setup-time, root, once-cached counterpart to the in-session
#    ensure-tools.sh toolchain convention. The repo is already checked out at $PWD here (the
#    setup phase runs in the repo root), so a present hook is run by path. A repo
#    that needs nothing ships none. Not guarded with `|| true`: a real failure in
#    repo setup (e.g. a missing apt package) should fail loudly, not cache a broken
#    image; the hook marks its own best-effort steps.
repo_setup="${PWD}/.claude/cloud/cloud-setup-local.sh"
if [ -f "${repo_setup}" ]; then
  echo "==> running repo-specific setup: .claude/cloud/cloud-setup-local.sh"
  bash "${repo_setup}"
else
  echo "==> no .claude/cloud/cloud-setup-local.sh; nothing repo-specific to install"
fi

echo "==> cloud-parity setup complete"
