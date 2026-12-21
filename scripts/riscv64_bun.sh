#!/bin/bash
# Stages a riscv64 bun runtime into a build workspace: riscv64_bun.sh <out-dir>
#
# Three recipes need one. opencode compiles with it (the only riscv64 bun that exists is
# this project's JIT-less port, and `bun build --compile` has to run on the target
# architecture); bun-pty and @ff-labs/fff-bun only need it to *run* their test probe,
# because neither image carries a bun and the probe is the point of the test.
#
# The digest is pinned for the same reason every other input here is: the group registry
# aggregates this project's own publishes, so a name+version can answer with bytes this
# build did not choose.
set -euo pipefail

DEST="${1:?riscv64_bun.sh <out-dir>}"
REGISTRY="${RUYI_NPM_DEPENDENCIES:?RUYI_NPM_DEPENDENCIES is not set (mirrors.yml group registry)}"
BUN_VERSION=1.4.5
BUN_PACKAGE="@oven/bun-linux-riscv64"
# The published bytes of packages/bun/1.4.5 (the JIT-less port), not upstream's: npmjs
# has no riscv64 bun at all. Rebuilding that recipe changes this digest, which is why
# the value is here and not derived at run time.
INTEGRITY="sha512-vjp7NZAEO9THUnG08aP+3hFlUxsO3Qt5SqkryEmr52XB/UEDP1uzV8d+p7ISK7TW1yhl4IGWTqj7pJjuzKMz3g=="

tgz="$(mktemp)"
trap 'rm -f "$tgz"' EXIT
url="${REGISTRY%/}/$BUN_PACKAGE/-/bun-linux-riscv64-$BUN_VERSION.tgz"
if ! curl -sfL -o "$tgz" "$url"; then
  echo "ERROR: $BUN_PACKAGE@$BUN_VERSION is not in $REGISTRY" >&2
  echo "  $url" >&2
  exit 1
fi

# SRI -> the sha512 hex sha512sum checks. od, not xxd: the riscv64 image has no xxd.
expected="$(printf '%s' "$INTEGRITY" | sed 's/^sha512-//' | base64 -d | od -An -v -tx1 | tr -d ' \n')"
actual="$(sha512sum "$tgz" | cut -d' ' -f1)"
if [ "$expected" != "$actual" ]; then
  echo "ERROR: $BUN_PACKAGE@$BUN_VERSION digest mismatch" >&2
  echo "  expected $expected" >&2
  echo "  actual   $actual" >&2
  exit 1
fi

rm -rf "$DEST/bun"
mkdir -p "$DEST/bun"
tar xzf "$tgz" -C "$DEST/bun" --strip-components=1
test -x "$DEST/bun/bin/bun" || { echo "ERROR: the tarball has no bin/bun" >&2; exit 1; }
echo "[bun] $BUN_PACKAGE@$BUN_VERSION -> $DEST/bun/bin/bun"
