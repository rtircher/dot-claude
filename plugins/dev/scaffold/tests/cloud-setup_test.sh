#!/usr/bin/env bash
# The generic cloud-setup.sh runs the OPTIONAL repo-defined root hook
# (.claude/cloud/cloud-setup-local.sh) when a consumer repo ships one, and is a clean
# no-op when it doesn't. This is the setup-time, root, once-cached counterpart to
# the in-session ensure-tools.sh toolchain convention: it's where a repo puts work that
# needs root at container build (apt system packages, a native build toolchain).
# Also covers which dot-claude plugins the seed installs for every repo, and that a
# failed plugin step never fails the container build.
set -uo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=lib.sh
. "$here/lib.sh"
seed="$here/../cloud-parity/cloud-setup.sh"

# Shadow the side-effecting commands the generic seed touches so the test never hits
# the network, real apt (including its source files, which the seed removes), or the
# real ~/.claude. On PATH only for the seed, so the test's own rm still works.
# timeout passes through: macOS has none, and the seed calls it bare.
fakebin="$(mktemp -d)"; trap 'rm -rf "$fakebin"' EXIT
for cmd in apt-get rm; do
  printf '#!/usr/bin/env bash\nexit 0\n' > "$fakebin/$cmd"; chmod +x "$fakebin/$cmd"
done
printf '#!/usr/bin/env bash\nshift\nexec "$@"\n' > "$fakebin/timeout"; chmod +x "$fakebin/timeout"

# run_seed <dir> [claude-exit-code]: run the seed in <dir> with a fake claude that logs
# its argv to <dir>/log. Sets out and rc.
run_seed() {
  make_fake_claude "$1/bin" "$1/log" "${2:-0}"
  out="$( cd "$1" && PATH="$1/bin:$fakebin:$PATH" bash "$seed" 2>&1 )"; rc=$?
}
plugin_commands="plugin marketplace add rtircher/dot-claude
plugin install conventions@dot-claude
plugin install dev@dot-claude"

echo "case: repo-defined cloud-setup-local.sh is executed when present"
repo="$(mktemp -d)"; mkdir -p "$repo/.claude/cloud"
sentinel="$repo/ran"
printf '#!/usr/bin/env bash\n: > %q\n' "$sentinel" > "$repo/.claude/cloud/cloud-setup-local.sh"
chmod +x "$repo/.claude/cloud/cloud-setup-local.sh"
run_seed "$repo"
[ -f "$sentinel" ] && printf "  ok: local hook executed\n" \
  || { printf "  FAIL: local hook not executed\n"; failures=$((failures+1)); }
rm -rf "$repo"

echo "case: a failing local hook fails the whole setup (loud, not swallowed)"
repo="$(mktemp -d)"; mkdir -p "$repo/.claude/cloud"
printf '#!/usr/bin/env bash\nexit 7\n' > "$repo/.claude/cloud/cloud-setup-local.sh"
chmod +x "$repo/.claude/cloud/cloud-setup-local.sh"
run_seed "$repo"
[ "$rc" -ne 0 ] && printf "  ok: setup exits non-zero when the local hook fails\n" \
  || { printf "  FAIL: local hook failure was swallowed\n"; failures=$((failures+1)); }
rm -rf "$repo"

echo "case: no local hook; conventions and dev are installed after the marketplace, quests is not"
repo="$(mktemp -d)"
run_seed "$repo"
assert_eq "$rc" "0" "setup exits 0"
assert_eq "$(cat "$repo/log")" "$plugin_commands" "exact plugin commands, in order"
rm -rf "$repo"

echo "case: failing plugin steps warn, don't stop later steps, and don't fail setup"
repo="$(mktemp -d)"
run_seed "$repo" 1
assert_eq "$rc" "0" "setup exits 0"
assert_eq "$(cat "$repo/log")" "$plugin_commands" "every plugin command is still attempted"
for step in "marketplace add rtircher/dot-claude" "plugin install conventions@dot-claude" "plugin install dev@dot-claude"; do
  assert_contains "$out" "WARN: '$step' failed" "warned: $step"
done
rm -rf "$repo"

echo "case: claude missing from PATH skips the plugin step without failing setup"
repo="$(mktemp -d)"
no_claude_path="$fakebin"
IFS=: read -ra path_dirs <<< "$PATH"
for dir in "${path_dirs[@]}"; do
  [ -x "$dir/claude" ] || no_claude_path="$no_claude_path:$dir"
done
out="$( cd "$repo" && PATH="$no_claude_path" bash "$seed" 2>&1 )"; rc=$?
assert_eq "$rc" "0" "setup exits 0 without claude"
assert_contains "$out" "'claude' not on PATH" "skip is reported"
rm -rf "$repo"

finish "cloud-setup"
