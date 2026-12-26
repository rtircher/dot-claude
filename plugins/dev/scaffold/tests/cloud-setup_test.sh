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

# Shadow the few side-effecting commands the generic seed touches so the test never
# hits the network, real apt, or the real ~/.claude. The seed already guards each
# with `|| echo WARN`, but a real `claude` on PATH would do a live marketplace add.
fakebin="$(mktemp -d)"; trap 'rm -rf "$fakebin"' EXIT
for cmd in claude apt-get; do
  printf '#!/usr/bin/env bash\nexit 0\n' > "$fakebin/$cmd"; chmod +x "$fakebin/$cmd"
done
export PATH="$fakebin:$PATH"

echo "case: repo-defined cloud-setup-local.sh is executed when present"
repo="$(mktemp -d)"; mkdir -p "$repo/.claude/cloud"
sentinel="$repo/ran"
printf '#!/usr/bin/env bash\n: > %q\n' "$sentinel" > "$repo/.claude/cloud/cloud-setup-local.sh"
chmod +x "$repo/.claude/cloud/cloud-setup-local.sh"
( cd "$repo" && bash "$seed" >/dev/null 2>&1 )
[ -f "$sentinel" ] && printf "  ok: local hook executed\n" \
  || { printf "  FAIL: local hook not executed\n"; failures=$((failures+1)); }
rm -rf "$repo"

echo "case: a failing local hook fails the whole setup (loud, not swallowed)"
repo="$(mktemp -d)"; mkdir -p "$repo/.claude/cloud"
printf '#!/usr/bin/env bash\nexit 7\n' > "$repo/.claude/cloud/cloud-setup-local.sh"
chmod +x "$repo/.claude/cloud/cloud-setup-local.sh"
( cd "$repo" && bash "$seed" >/dev/null 2>&1 ); rc=$?
[ "$rc" -ne 0 ] && printf "  ok: setup exits non-zero when the local hook fails\n" \
  || { printf "  FAIL: local hook failure was swallowed\n"; failures=$((failures+1)); }
rm -rf "$repo"

echo "case: absent cloud-setup-local.sh is skipped without error"
repo="$(mktemp -d)"
( cd "$repo" && bash "$seed" >/dev/null 2>&1 ); rc=$?
assert_eq "$rc" "0" "seed exits 0 when no local hook is present"
rm -rf "$repo"

echo "case: conventions and dev are installed after the marketplace; quests stays opt-in"
work="$(mktemp -d)"
make_fake_claude "$work/bin" "$work/log"
( cd "$work" && PATH="$work/bin:$PATH" bash "$seed" >/dev/null 2>&1 )
assert_eq "$(cat "$work/log")" "plugin marketplace add rtircher/dot-claude
plugin install conventions@dot-claude
plugin install dev@dot-claude" "exact plugin commands, in order"
rm -rf "$work"

echo "case: failing plugin steps warn, don't stop later steps, and don't fail setup"
work="$(mktemp -d)"
mkdir "$work/bin"
printf '#!/usr/bin/env bash\nexit 1\n' > "$work/bin/claude"; chmod +x "$work/bin/claude"
out="$( cd "$work" && PATH="$work/bin:$PATH" bash "$seed" 2>&1 )"; rc=$?
assert_eq "$rc" "0" "setup exits 0"
assert_contains "$out" "WARN: 'marketplace add rtircher/dot-claude' failed" "marketplace failure warned"
assert_contains "$out" "WARN: 'plugin install conventions@dot-claude' failed" "conventions failure warned"
assert_contains "$out" "WARN: 'plugin install dev@dot-claude' failed" "dev still attempted and warned"
rm -rf "$work"

echo "case: claude missing from PATH skips the plugin step without failing setup"
work="$(mktemp -d)"; mkdir "$work/bin"
for cmd in bash rm whoami; do ln -s "$(command -v "$cmd")" "$work/bin/$cmd"; done
cp "$fakebin/apt-get" "$work/bin/apt-get"; ln -s "$(command -v env)" "$work/bin/env"
out="$( cd "$work" && PATH="$work/bin" bash "$seed" 2>&1 )"; rc=$?
assert_eq "$rc" "0" "setup exits 0 without claude"
assert_contains "$out" "'claude' not on PATH at setup time; skipping plugins" "skip is reported"
rm -rf "$work"

finish "cloud-setup"
