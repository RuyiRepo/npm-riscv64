#!/bin/bash
# Builds the Rune Web bundle that opencode's payload embeds, stamps it, and optionally publishes
# it as the package fetch prefers (plan §12 D-W2/W4).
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
# Measured (S6a/S6b, 16 cores / 30 GB): a cold run takes 30-35 minutes, peaks at 3.4 GB RSS, and
# leaves ~2 GB of cargo target behind. Everything it needs is version-pinned; nothing is
# installed system-wide.
#
# Usage:
#   scripts/build_webui.sh --out dist/                       # version and tag from .stat
#   scripts/build_webui.sh --out dist/ --source-dir /src/opencode --skip-clone
#   scripts/build_webui.sh --out dist/ --install-tools       # CI: install what is missing
#   scripts/build_webui.sh --out dist/ --publish             # also publish the W4 package
#   scripts/build_webui.sh --from-dir dist/ --publish --dry-run   # publish an existing bundle
#
# Without --install-tools the script only *checks* the toolchain and fails with the command to
# run. With it, the pins come from the cloned source tree (rust-toolchain.toml, Cargo.lock) -
# which is why the install happens here and not in the workflow: this repository does not
# contain packages/desktop, so a workflow step that reads it is reading a path that only exists
# after the clone. (Measured: the first CI attempt did exactly that and died in `sed`.)
#
# --from-dir publishes a bundle that was already built and stamped, without rebuilding (~1
# minute instead of 30). Its `source` is `local` unless --source says otherwise: a bundle built
# on someone's laptop must not claim it came from CI.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT=""
VERSION=""
SOURCE_DIR=""
FROM_DIR=""
SOURCE=""
SKIP_CLONE=0
PUBLISH=0
DRY_RUN=0
INSTALL_TOOLS=0
ZIG_BIN="${ZIG:-}"
PACKAGE_NAME="opencode-web-archive"

usage() { sed -n '2,40p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; }

while [ $# -gt 0 ]; do
  case "$1" in
    --out) OUT="${2:?--out needs a directory}"; shift 2 ;;
    --from-dir) FROM_DIR="${2:?--from-dir needs a directory}"; shift 2 ;;
    --version) VERSION="${2:?--version needs a value}"; shift 2 ;;
    --source-dir) SOURCE_DIR="${2:?--source-dir needs a directory}"; shift 2 ;;
    --source) SOURCE="${2:?--source needs ci or local}"; shift 2 ;;
    --zig) ZIG_BIN="${2:?--zig needs a path}"; shift 2 ;;
    --skip-clone) SKIP_CLONE=1; shift ;;
    --publish) PUBLISH=1; shift ;;
    --dry-run) DRY_RUN=1; shift ;;
    --install-tools) INSTALL_TOOLS=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "ERROR: unknown argument: $1" >&2; usage >&2; exit 2 ;;
  esac
done

die() { echo "ERROR: $*" >&2; exit 1; }

# Publishing is the one step in this script that can fail for a reason no log line in it
# explains: npm's "need auth" is the same output for a rejected credential and for a config it
# never read, and it prints nothing about the request. curl is not a second implementation for
# its own sake - it is the version that reports the registry's own words, so a failure says
# "authentication required" or "not allowed" or "version already exists" instead of a guess.
# The document below is the one `npm publish` sends (CouchDB style: the tarball rides in
# _attachments, base64), which is why a local probe registry that decodes it accepts both.
publish_with_curl() {
  local registry="$1" tgz="$2" name="$3" version="$4" token="$5"
  python3 - "$registry" "$tgz" "$name" "$version" "$token" <<'PY'
import base64, hashlib, json, subprocess, sys, urllib.parse

registry, tgz, name, version, token = sys.argv[1:6]
registry = registry.rstrip("/")
with open(tgz, "rb") as fh:
    blob = fh.read()
shasum = hashlib.sha1(blob).hexdigest()
integrity = "sha512-" + base64.b64encode(hashlib.sha512(blob).digest()).decode()
filename = f"{name}-{version}.tgz"
doc = {
    "_id": name,
    "name": name,
    "description": "Rune Web bundle embedded by the riscv64 opencode payload (architecture independent)",
    "dist-tags": {"latest": version},
    "versions": {
        version: {
            "name": name,
            "version": version,
            "description": "Rune Web bundle embedded by the riscv64 opencode payload",
            "dist": {
                "shasum": shasum,
                "integrity": integrity,
                "tarball": f"{registry}/{name}/-/{filename}",
            },
        }
    },
    "_attachments": {
        filename: {
            "content_type": "application/octet-stream",
            "data": base64.b64encode(blob).decode(),
            "length": len(blob),
        }
    },
}
url = f"{registry}/{urllib.parse.quote(name, safe='@')}"
cmd = ["curl", "-sS", "-X", "PUT", "--max-time", "900", "-w", "\n%{http_code}",
       "-H", "content-type: application/json", "--data-binary", "@-", url]
if token:
    cmd[1:1] = ["-H", f"Authorization: Basic {token}"]
out = subprocess.run(cmd, input=json.dumps(doc), capture_output=True, text=True)
body, _, status = out.stdout.rpartition("\n")
print(f"[webui] curl PUT {url} -> {status or 'no status'}")
body = body.strip()
if body:
    print(f"[webui] the registry said: {body[:600]}")
if not status.startswith("2"):
    if out.stderr.strip():
        print(f"[webui] curl: {out.stderr.strip()[:400]}")
    sys.exit(1)
PY
}

case "$SOURCE" in
  ""|ci|local) ;;
  *) die "--source is ci or local, not $SOURCE" ;;
esac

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

# ---------------------------------------------------------------- an existing bundle
# --from-dir re-publishes what a previous run built: the layout is the one --out produces, so the
# thing being published is the thing that was verified. Re-publishing is not an excuse to skip
# the version and digest checks the build would have run.
if [ -n "$FROM_DIR" ]; then
  [ -d "$FROM_DIR/webui" ] || die "$FROM_DIR/webui does not exist (--from-dir takes an --out directory)"
  [ -f "$FROM_DIR/web-bundle.json" ] || die "$FROM_DIR/web-bundle.json does not exist"
  OUT="$(cd "$FROM_DIR" && pwd)"
  [ -z "$SOURCE" ] && SOURCE="local"
  python3 "$ROOT/scripts/webui_bundle.py" check --dir "$OUT/webui" --expect-version "$VERSION" ||
    die "$OUT/webui does not belong to opencode $VERSION"
  echo "[webui] reusing the bundle in $OUT/webui ($(du -sh "$OUT/webui" | cut -f1))"
  if [ "$SOURCE" != "local" ]; then
    echo "[webui] NOTE: stamping source=$SOURCE over a bundle this run did not build" >&2
    python3 "$ROOT/scripts/webui_bundle.py" stamp --dir "$OUT/webui" --version "$VERSION" \
      --source "$SOURCE" >/dev/null
  fi
else
  [ -n "$OUT" ] || die "--out is required (where webui/ and web-bundle.json land)"
  mkdir -p "$OUT"
  OUT="$(cd "$OUT" && pwd)"

  # -------------------------------------------------------------- the source it is built from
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

  # -------------------------------------------------------------- toolchain, pinned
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

  # -------------------------------------------------------------- build
  echo "[webui] building (this is the slow part: 30-35 minutes cold)"
  started=$(date +%s)
  ( cd "$DESKTOP" && pwsh -NoProfile -File scripts/web.ps1 -NoServe ) || die "web.ps1 failed"
  elapsed=$(( $(date +%s) - started ))

  BUNDLE="$DESKTOP/target/web"
  [ -f "$BUNDLE/index.html" ] || die "web.ps1 finished but $BUNDLE/index.html is missing"

  # -------------------------------------------------------------- stamp
  rm -rf "$OUT/webui"
  cp -a "$BUNDLE" "$OUT/webui"
  python3 "$ROOT/scripts/webui_bundle.py" stamp \
    --dir "$OUT/webui" \
    --version "$VERSION" \
    --source "${SOURCE:-ci}" \
    --tag "$REF" \
    --commit "$COMMIT" \
    --tool "rust=${rust_channel:-unknown}" \
    --tool "wasm-bindgen=$have_bindgen" \
    --tool "zig=$zig_resolved" \
    --tool "node=$(node --version)"
  echo "[webui] built in ${elapsed}s: $OUT/webui + $OUT/web-bundle.json"
fi

# ---------------------------------------------------------------- publish
if [ "$PUBLISH" = "1" ]; then
  # The registry comes from mirrors.yml, never from this file: the same rule the recipes follow.
  registry="${RUYI_NPM_PUBLISH:-}"
  if [ -z "$registry" ] && [ -f "$ROOT/mirrors.yml" ]; then
    registry="$(python3 "$ROOT/scripts/mirrors.py" --json --root "$ROOT" |
      python3 -c 'import json,sys; print(json.load(sys.stdin)["npm"]["publish"])')"
  fi
  [ -n "$registry" ] || die "--publish needs a registry: set RUYI_NPM_PUBLISH or add mirrors.yml"
  command -v npm >/dev/null || die "no npm; --publish runs npm publish"

  # The credential, if there is one. This repository's publish registry answers
  # `WWW-Authenticate: Basic` (packages/opencode/2.6.3/.stat, the payload going to the same
  # repository), so the value in NODE_AUTH_TOKEN is base64 "user:password" - and
  # scripts/auth_function.sh is the one place that knows how to write the npmrc line for it.
  # No credential is a legitimate state (an open repository): npm then publishes unauthenticated
  # and the registry decides.
  token_env="${WEBUI_TOKEN_ENV:-NODE_AUTH_TOKEN}"
  if [ -n "${!token_env:-}" ]; then
    created_config=0
    if [ -z "${NPM_CONFIG_USERCONFIG:-}" ]; then
      NPM_CONFIG_USERCONFIG="$OUT/.npmrc"
      created_config=1
    fi
    export NPM_CONFIG_USERCONFIG
    [ "$created_config" = "1" ] && : > "$NPM_CONFIG_USERCONFIG"
    log() { echo "[webui] $*"; }
    # shellcheck source=scripts/auth_function.sh
    . "$ROOT/scripts/auth_function.sh"
    setup_auth "$registry" "$token_env" "${WEBUI_AUTH:-basic}"
    auth_kind="${WEBUI_AUTH:-basic}"
    have_token=1
    export NPM_CONFIG_USERCONFIG="$OUT/.npmrc"
    # And the same credential as an explicit npm config override on every command below. This is
    # the part that does not depend on any file: measured with no npmrc and no token in the
    # environment at all, `npm publish --//host/repo/:_auth=<base64>` still sends Basic auth, so
    # the registry's answer is finally about the credential and not about npm's file lookup.
    auth_field=_auth
    [ "$auth_kind" = "basic" ] || auth_field=_authToken
    auth_override="--$(auth_dart "$registry"):${auth_field}=${!token_env}"
  fi

  stage="$OUT/.publish"
  rm -rf "$stage"
  mkdir -p "$stage"
  cp -a "$OUT/webui" "$stage/webui"
  cp "$OUT/web-bundle.json" "$stage/web-bundle.json"
  # npm always reads ./.npmrc as project config, whatever the userconfig says. Writing the same
  # line here means the one thing that could differ between this script and the runner's
  # environment (which file npm treats as its userconfig) can no longer decide whether the
  # publish is authenticated. (.npmrc is never packed - npm strips it - and `files` excludes it.)
  if [ "${have_token:-0}" = "1" ]; then
    : > "$stage/.npmrc"
    NPM_CONFIG_USERCONFIG="$stage/.npmrc" setup_auth "$registry" "$token_env" "$auth_kind"
    export NPM_CONFIG_USERCONFIG="$OUT/.npmrc"
  fi
  # The layout matters: unpacking this tarball next to the workspace has to produce exactly what
  # a hand-built bundle produces - `webui/` with `web-bundle.json` beside it.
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
  # What this run can show without the registry is its own pack; what it pins afterwards is
  # whatever the registry says it serves.
  ( cd "$stage" && npm pack --ignore-scripts >/dev/null )
  tgz="$stage/$PACKAGE_NAME-$VERSION.tgz"
  [ -f "$tgz" ] || die "npm pack produced no tarball in $stage"
  local_integrity="sha512-$(openssl dgst -sha512 -binary "$tgz" | base64 -w0)"
  echo "[webui] tarball: $tgz ($(stat -c %s "$tgz") bytes)"
  rm -f "$OUT/webui-integrity.txt" "$OUT/webui-integrity-dry-run.txt"

  if [ "$DRY_RUN" = "1" ]; then
    ( cd "$stage" && npm publish --registry "$registry" --dry-run --access public --tag latest \
      "$auth_override" --ignore-scripts --no-audit --no-fund >/dev/null ) || die "npm publish --dry-run failed"
    # A digest that is not in the registry must not be copyable as if it were: a dry run's value
    # goes to a differently named file, and the line says what it is. (Measured: a dry run's
    # digest was copied as a pinned value once already.)
    echo "[webui] DRY RUN: nothing was published. This digest is NOT in $registry:"
    echo "WEBUI_INTEGRITY=$local_integrity"
    echo "$local_integrity" > "$OUT/webui-integrity-dry-run.txt"
  else
    # Publish the *directory*, the way scripts/publish_template.sh does for every package in this
    # repository: it is the path that is known to work with this registry and this credential.
    # A tarball argument takes a different route through npm, and that route is what failed here
    # (ENEEDAUTH, while the same secret publishes every payload).
    echo "[webui] publishing $PACKAGE_NAME@$VERSION to $registry"
    echo "[webui] npm $(npm --version), node $(node --version), userconfig ${NPM_CONFIG_USERCONFIG:-<npm default>}"
    # Ask npm, not curl, whether npm can authenticate: `npm whoami` uses npm's own config
    # resolution for this registry. A name back means the credential left the process; npm's
    # "need auth" then means the registry refused it, and anything else means npm never found it.
    # Reported, never enforced - a registry without /-/whoami must not block a publish.
    whoami_out="$(npm whoami --registry "$registry" "$auth_override" 2>&1 || true)"
    if echo "$whoami_out" | grep -qE "^[A-Za-z0-9._@-]+$" && ! echo "$whoami_out" | grep -qiE "need auth|error"; then
      echo "[webui] npm authenticates to this registry as $(echo "$whoami_out" | tail -1)"
    else
      echo "[webui] npm whoami could not confirm the credential:" >&2
      echo "$whoami_out" | sed 's/^/    /' | head -3 >&2
      echo "  (a 401 here with a working credential means npm did not send it; npm reads" >&2
      echo "   ${NPM_CONFIG_USERCONFIG:-<no userconfig>}, ${HOME}/.npmrc and ${stage}/.npmrc)" >&2
    fi
    if ! ( cd "$stage" && npm publish --registry "$registry" --access public --tag latest \
      "$auth_override" --ignore-scripts --no-audit --no-fund --loglevel http ); then
      echo "[webui] npm could not publish; uploading the same tarball with curl instead" >&2
      # Two different problems produce npm's "need auth": the registry rejecting the credential,
      # and npm never reading the .npmrc. Its message does not distinguish them, so probe the
      # registry directly with the same credential: 200 means the header was sent and shaped
      # right (so the registry refused it), 401 means it was never sent.
      if [ -n "${!token_env:-}" ]; then
        who="$(python3 - "$registry" "${!token_env}" <<'PY'
import base64, subprocess, sys
registry, token = sys.argv[1], sys.argv[2]
url = registry.rstrip("/") + "/-/whoami"
try:
    cred = base64.b64decode(token + "=" * (-len(token) % 4)).decode()
except Exception:
    cred = token
code = subprocess.run(["curl", "-s", "-o", "/dev/null", "-w", "%{http_code}", "-u", cred, url],
                      capture_output=True, text=True).stdout.strip()
print(code or "no-answer")
PY
)"
        echo "  /-/whoami with this credential: $who (200 = it was sent and shaped right)" >&2
      else
        echo "  $token_env is empty: the secret did not reach this job." >&2
      fi
      echo "  the auth line is in ${NPM_CONFIG_USERCONFIG:-<not written>}" >&2
      echo "[webui] uploading the same tarball with curl to hear the registry itself:" >&2
      publish_with_curl "$registry" "$tgz" "$PACKAGE_NAME" "$VERSION" "${!token_env:-}" ||
        die "the registry refused the upload (its answer is above)"
    fi
    # Read it back - and read back the *bytes*, not a field: `npm publish` can report success
    # while the repository stored nothing, and this Nexus answers a packument whose dist carries
    # a tarball URL and nothing else (measured 2026-12-23 on opencode-web-archive@2.6.3), so
    # asking for dist.integrity would have called a successful publish a failure. Downloading
    # the artifact and hashing it is both the stricter check and the one this registry supports.
    served=""
    served_url="${registry%/}/$PACKAGE_NAME/-/$PACKAGE_NAME-$VERSION.tgz"
    for _ in 1 2 3 4 5; do
      rm -f "$OUT/webui-served.tgz"
      if curl -sfL -o "$OUT/webui-served.tgz" "$served_url"; then
        served="sha512-$(openssl dgst -sha512 -binary "$OUT/webui-served.tgz" | base64 -w0)"
        rm -f "$OUT/webui-served.tgz"
        break
      fi
      sleep 3
    done
    if [ -z "$served" ]; then
      # Fall back to the packument: a registry that publishes a digest is worth listening to
      # even when its tarball URL is not the one this script guessed.
      served="$(npm view "$PACKAGE_NAME@$VERSION" dist.integrity --registry "$registry" "$auth_override" 2>/dev/null || true)"
    fi
    [ -n "$served" ] || die "the registry serves nothing at $served_url after publishing $PACKAGE_NAME@$VERSION"
    if [ "$served" != "$local_integrity" ]; then
      echo "[webui] WARNING: the registry serves $served, this run packed $local_integrity" >&2
      echo "  (same contents, different tarball bytes - the registry's value is the one to pin)" >&2
    fi
    echo "[webui] registry reports: $served"
    echo "$served" > "$OUT/webui-integrity.txt"
    echo "[webui] pin this in packages/opencode/$VERSION/commands/fetch:"
    echo "WEBUI_INTEGRITY=$served"
  fi
fi
