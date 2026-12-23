#!/bin/bash
# Builds the Rune Web bundle that opencode's payload embeds, and stamps it for the riscv64 build.
#
# Why this is a script rather than a recipe: nothing here is riscv64. The bundle is a Rust
# crate compiled to wasm32 plus a pwsh orchestrator (`packages/desktop/scripts/web.ps1`), so it
# runs on an x86_64 host with no docker and no qemu - the opposite of every recipe in this
# repository. It is one input of the opencode recipe, produced out of band exactly like the
# riscv64 bun port (`packages/bun`), and it is pinned the same way: by digest.
#
# What it produces, in --out:
#
#   webui/             the bundle (index.html, boot.js, app.js, app_bg.wasm, chunks, assets)
#   web-bundle.json    its identity: opencode version, tag, commit, toolchain versions, and a
#                      sha256 per asset - see scripts/webui_bundle.py for why that file has to
#                      live *beside* the directory
#
# Measured (S6a, 16 cores / 30 GB): a cold run takes 30-35 minutes, peaks at 3.4 GB RSS, and
# leaves ~2 GB of cargo target behind. Everything it needs is version-pinned; nothing is
# installed system-wide.
#
# Usage:
#   scripts/build_webui.sh --out dist/                       # version and tag from .stat
#   scripts/build_webui.sh --out dist/ --source-dir /src/opencode --skip-clone
#   scripts/build_webui.sh --out dist/ --install-tools       # CI: install what is missing
#   scripts/build_webui.sh --out dist/ --publish             # also publish the W4 package
#
# Without --install-tools the script only *checks* the toolchain and fails with the command to
# run. With it, the pins come from the cloned source tree (rust-toolchain.toml, Cargo.lock) -
# which is why the install happens here and not in the workflow: this repository does not
# contain packages/desktop, so a workflow step that reads it is reading a path that only exists
# after the clone. (Measured: the first CI attempt did exactly that and died in `sed`.)
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT=""
VERSION=""
SOURCE_DIR=""
SKIP_CLONE=0
PUBLISH=0
INSTALL_TOOLS=0
ZIG_BIN="${ZIG:-}"
PACKAGE_NAME="opencode-web-archive"

usage() { sed -n '2,30p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; }

while [ $# -gt 0 ]; do
  case "$1" in
    --out) OUT="${2:?--out needs a directory}"; shift 2 ;;
    --version) VERSION="${2:?--version needs a value}"; shift 2 ;;
    --source-dir) SOURCE_DIR="${2:?--source-dir needs a directory}"; shift 2 ;;
    --zig) ZIG_BIN="${2:?--zig needs a path}"; shift 2 ;;
    --skip-clone) SKIP_CLONE=1; shift ;;
    --install-tools) INSTALL_TOOLS=1; shift ;;
    --publish) PUBLISH=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "ERROR: unknown argument: $1" >&2; usage >&2; exit 2 ;;
  esac
done

die() { echo "ERROR: $*" >&2; exit 1; }

# The version is the opencode version the bundle belongs to: the page calls that binary's API,
# so a bundle from another tag is not "close enough" - the recipe refuses it (S6b, D-W4).
if [ -z "$VERSION" ]; then
  shopt -s nullglob
  candidates=("$ROOT"/packages/opencode/*/)
  shopt -u nullglob
  [ "${#candidates[@]}" -eq 1 ] || die "found ${#candidates[@]} opencode recipes; pass --version"
  VERSION="$(basename "${candidates[0]}")"
fi
REF="v$VERSION"
[ -n "$OUT" ] || die "--out is required (where webui/ and web-bundle.json land)"
mkdir -p "$OUT"
OUT="$(cd "$OUT" && pwd)"

# ---------------------------------------------------------------- the source it is built from
if [ -z "$SOURCE_DIR" ]; then
  SOURCE_DIR="${TMPDIR:-/tmp}/opencode-webui-src-$VERSION"
  if [ "$SKIP_CLONE" -eq 0 ]; then
    ref="${UPSTREAM_REF:-$REF}"
    echo "[webui] cloning ${UPSTREAM_REPO:-https://github.com/anomalyco/opencode} at $ref"
    rm -rf "$SOURCE_DIR"
    git clone --depth 1 --branch "$ref" \
      "${UPSTREAM_REPO:-https://github.com/anomalyco/opencode}" "$SOURCE_DIR" >/dev/null
  fi
fi
DESKTOP="$SOURCE_DIR/packages/desktop"
[ -d "$DESKTOP" ] || die "$DESKTOP does not exist - wrong source tree for opencode $VERSION"
COMMIT="$(git -C "$SOURCE_DIR" rev-parse HEAD 2>/dev/null || echo unknown)"

# ---------------------------------------------------------------- toolchain, pinned
# Every pin below is read from the *cloned* tree - this repository has no packages/desktop, so
# only after the clone do these files exist. That is also why the install lives here and not in
# the workflow.
rust_channel="$(sed -n 's/^channel = "\(.*\)"$/\1/p' "$DESKTOP/rust-toolchain.toml" 2>/dev/null | head -1)"
# The version sits on the line after the name; `n` advances to it (the same shape as
# web.ps1's Select-String -Context, which is what rejects a mismatch upstream-side).
want_bindgen="$(sed -n '/^name = "wasm-bindgen"$/{n;s/^version = "\(.*\)"$/\1/p;}' "$DESKTOP/Cargo.lock" | head -1)"
[ -n "$want_bindgen" ] || die "$DESKTOP/Cargo.lock names no wasm-bindgen version"

if [ "$INSTALL_TOOLS" = "1" ] && ! command -v cargo >/dev/null; then
  echo "[webui] installing rustup (no cargo on PATH)"
  curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs |
    sh -s -- -y --profile minimal --default-toolchain none || die "rustup install failed"
  export PATH="$HOME/.cargo/bin:$PATH"
  if [ -n "${GITHUB_PATH:-}" ]; then echo "$HOME/.cargo/bin" >> "$GITHUB_PATH"; fi
fi
command -v cargo >/dev/null || die "no cargo; install rustup or pass --install-tools"
command -v node >/dev/null || die "no node; web.ps1 runs its build steps with Node 18+ or Bun"
node_major="$(node --version | sed 's/^v\([0-9]*\).*/\1/')"
[ "$node_major" -ge 18 ] || die "node $(node --version) is too old; web.ps1 needs 18 or newer"
command -v pwsh >/dev/null || die "no pwsh; the bundle is assembled by a PowerShell script (packages/desktop/scripts/web.ps1)"

if [ "$INSTALL_TOOLS" = "1" ]; then
  # The workspace pins its channel, so the wasm32 target has to be added to *that* toolchain -
  # `rustup target add` without --toolchain would land on the default one and cargo would then
  # report "can't find crate for `core`" for the pinned one.
  if [ -n "$rust_channel" ]; then
    echo "[webui] installing rust $rust_channel + wasm32-unknown-unknown"
    rustup toolchain install "$rust_channel" --profile minimal || die "rustup toolchain install $rust_channel failed"
    rustup target add wasm32-unknown-unknown --toolchain "$rust_channel" || die "wasm32 target install failed"
  else
    rustup target add wasm32-unknown-unknown || die "wasm32 target install failed"
  fi
  if ! command -v wasm-bindgen >/dev/null; then
    # Installed into $OUT, not the user's cargo root: nothing this script needs should outlive
    # the run, and CI may be reusing a runner.
    echo "[webui] installing wasm-bindgen-cli $want_bindgen (a few minutes)"
    cargo install wasm-bindgen-cli --locked --root "$OUT/.toolchain/wasm-bindgen" \
      --version "$want_bindgen" || die "cargo install wasm-bindgen-cli failed"
    export PATH="$OUT/.toolchain/wasm-bindgen/bin:$PATH"
  fi
fi
command -v wasm-bindgen >/dev/null || die "no wasm-bindgen on PATH; cargo install wasm-bindgen-cli --version $want_bindgen --locked, or pass --install-tools"
have_bindgen="$(wasm-bindgen --version | awk '{print $2}')"
[ "$want_bindgen" = "$have_bindgen" ] || die "wasm-bindgen $have_bindgen, but $DESKTOP/Cargo.lock pins $want_bindgen"

# Zig: the bundle embeds a terminal emulator (`crates/terminal`) that Ghostty builds through
# `zig build`. 0.17.x is what that build script accepts, and it resolves ZIG -> PATH -> its own
# download; doing the download here keeps the tool on this side of the fence and versioned.
if [ -z "$ZIG_BIN" ] && command -v zig >/dev/null && zig version | grep -q '^0\.17\.'; then
  ZIG_BIN="$(command -v zig)"
fi
if [ -z "$ZIG_BIN" ]; then
  zig_version=0.17.0
  zig_dir="$OUT/.toolchain/zig-x86_64-linux-$zig_version"
  if [ ! -x "$zig_dir/zig" ]; then
    echo "[webui] fetching zig $zig_version (the terminal emulator's build tool)"
    mkdir -p "$OUT/.toolchain"
    curl -sSfL "https://ziglang.org/download/$zig_version/zig-x86_64-linux-$zig_version.tar.xz" \
      -o "$OUT/.toolchain/zig.tar.xz" || die "could not download zig $zig_version"
    mkdir -p "$zig_dir"
    # --no-same-owner: the archive carries uid 1000, and a runner without CAP_CHOWN cannot
    # apply it (measured); ownership never matters for a compiler we invoke by path.
    tar -xJf "$OUT/.toolchain/zig.tar.xz" -C "$zig_dir" --strip-components=1 --no-same-owner
    rm -f "$OUT/.toolchain/zig.tar.xz"
  fi
  ZIG_BIN="$zig_dir/zig"
fi
ZIG_BIN="$(cd "$(dirname "$ZIG_BIN")" && pwd)/$(basename "$ZIG_BIN")"
export ZIG="$ZIG_BIN"
zig_resolved="$("$ZIG_BIN" version)"
echo "[webui] zig $zig_resolved, wasm-bindgen $have_bindgen, rust ${rust_channel:-default}, node $(node --version)"

# ---------------------------------------------------------------- build
echo "[webui] building (this is the slow part: 30-35 minutes cold)"
started=$(date +%s)
( cd "$DESKTOP" && pwsh -NoProfile -File scripts/web.ps1 -NoServe ) || die "web.ps1 failed"
elapsed=$(( $(date +%s) - started ))

BUNDLE="$DESKTOP/target/web"
[ -f "$BUNDLE/index.html" ] || die "web.ps1 finished but $BUNDLE/index.html is missing"

# ---------------------------------------------------------------- stamp and publish
rm -rf "$OUT/webui"
cp -a "$BUNDLE" "$OUT/webui"
python3 "$ROOT/scripts/webui_bundle.py" stamp \
  --dir "$OUT/webui" \
  --version "$VERSION" \
  --source ci \
  --tag "$REF" \
  --commit "$COMMIT" \
  --tool "rust=${rust_channel:-unknown}" \
  --tool "wasm-bindgen=$have_bindgen" \
  --tool "zig=$zig_resolved" \
  --tool "node=$(node --version)"
echo "[webui] built in ${elapsed}s: $OUT/webui + $OUT/web-bundle.json"

if [ "$PUBLISH" = "1" ]; then
  registry="${RUYI_NPM_PUBLISH:?--publish needs RUYI_NPM_PUBLISH (mirrors.yml publish registry)}"
  stage="$OUT/.publish"
  rm -rf "$stage"
  mkdir -p "$stage"
  cp -a "$OUT/webui" "$stage/webui"
  cp "$OUT/web-bundle.json" "$stage/web-bundle.json"
  # The layout matters: unpacking this tarball next to the workspace has to produce exactly
  # what a hand-built bundle produces - `webui/` with `web-bundle.json` beside it.
  cat > "$stage/package.json" <<JSON
{
  "name": "$PACKAGE_NAME",
  "version": "$VERSION",
  "description": "Rune Web bundle embedded by the riscv64 opencode payload (architecture independent)",
  "license": "MIT",
  "repository": { "type": "git", "url": "https://github.com/RuyiRepo/npm-riscv64" },
  "files": ["webui", "web-bundle.json"]
}
JSON
  echo "[webui] publishing $PACKAGE_NAME@$VERSION to $registry"
  ( cd "$stage" && npm publish --registry "$registry" --ignore-scripts --no-audit --no-fund --loglevel http )
  tgz="$stage/$PACKAGE_NAME-$VERSION.tgz"
  ( cd "$stage" && npm pack --ignore-scripts >/dev/null )
  integrity="sha512-$(openssl dgst -sha512 -binary "$tgz" | base64 -w0)"
  echo "[webui] pin this in packages/opencode/$VERSION/commands/fetch: WEBUI_INTEGRITY=$integrity"
fi
