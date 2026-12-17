#!/bin/bash
# Two sources are needed, which is why this recipe hand-writes fetch instead of
# using the generated one:
#
#   1. the Rust workspace at an immutable tag - this is what gets rebuilt;
#   2. the published npm wrapper - its JavaScript glue is architecture
#      independent, and it cannot be rebuilt on riscv64: the bundle is produced by
#      @oxc-node/core (no riscv64 build) running rolldown itself, so bootstrapping
#      it would need a working binding before the glue exists.
#
# The wrapper tarball is pinned by digest and republished unchanged except for the
# manifest name, so the JavaScript that ships here is byte-for-byte what upstream
# published.
#
# It is a *baseline* fetch: it comes from the upstream registry the build is wired to
# (RUYI_NPM_BASELINE, from mirrors.yml), never from the group. In a group this project's
# own rolldown@<the version under build> would answer instead - a different tarball -
# and the only thing standing between that and a silently wrong build is the digest
# below, so the address is not a free choice.
#
# Shared by every version of rolldown (packages/rolldown/common, docs/recipe-spec.md §4):
# the release tag follows from the version directory's name, and the one value that
# cannot - the digest of upstream's wrapper tarball - is read from that directory's
# fetch.env. A release without it fails here instead of fetching unpinned bytes.
set -euo pipefail

SRC_DIR="${SRC_DIR:-src}"
TMP_DIR="${TMP_DIR:-.fetch-tmp}"
UPSTREAM_REPO="https://github.com/rolldown/rolldown"
BASELINE="${RUYI_NPM_BASELINE:?RUYI_NPM_BASELINE is not set; the wrapper is fetched from upstream}"

recipe_dir="${RECIPE_DIR:?RECIPE_DIR is not set; this step reads its pins from the recipe}"
version="$(basename "$recipe_dir")"
pin_file="$recipe_dir/fetch.env"
[ -f "$pin_file" ] || {
  echo "ERROR: $pin_file is missing: the wrapper digest for $version is not pinned" >&2
  exit 1
}
# shellcheck disable=SC1090
. "$pin_file"
GLUE_SHA512="${GLUE_SHA512:?$pin_file does not set GLUE_SHA512}"

UPSTREAM_REF="v$version"
GLUE_URL="${BASELINE%/}/rolldown/-/rolldown-$version.tgz"

echo "[fetch] route upstream: $UPSTREAM_REPO@$UPSTREAM_REF"
rm -rf "$SRC_DIR"
if ! git clone --quiet --depth 1 --branch "$UPSTREAM_REF" "$UPSTREAM_REPO" "$SRC_DIR" 2>/dev/null; then
  echo "  [fetch] shallow clone of '$UPSTREAM_REF' failed, retrying with a full clone" >&2
  rm -rf "$SRC_DIR"
  git clone --quiet "$UPSTREAM_REPO" "$SRC_DIR" || exit 1
  git -C "$SRC_DIR" checkout --quiet "$UPSTREAM_REF" || exit 1
fi

echo "[fetch] route npm: $GLUE_URL"
mkdir -p "$TMP_DIR"
curl -sSfL -o "$TMP_DIR/rolldown-$version.tgz" "$GLUE_URL"
echo "${GLUE_SHA512}  ${TMP_DIR}/rolldown-$version.tgz" | sha512sum -c - >/dev/null

# The wrapper goes inside the source tree so the build, artifact paths and the
# publish directory all stay relative to one root.
rm -rf "$SRC_DIR/out/rolldown"
mkdir -p "$SRC_DIR/out/rolldown"
tar xzf "$TMP_DIR/rolldown-$version.tgz" -C "$SRC_DIR/out/rolldown" --strip-components=1
test -f "$SRC_DIR/out/rolldown/dist/index.mjs" || {
  echo "ERROR: the npm tarball has no dist/index.mjs" >&2
  exit 1
}
test -f "$SRC_DIR/out/rolldown/package.json" || {
  echo "ERROR: the npm tarball has no package.json" >&2
  exit 1
}

echo "[fetch] rust sources at $SRC_DIR ($(ls -A "$SRC_DIR" | wc -l) entries), js wrapper at $SRC_DIR/out/rolldown"
