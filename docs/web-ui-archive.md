# Building the web UI archive for a riscv64 opencode payload

> Done since 2026-12-23: the bundle is **embedded at build time** and fetched from the registry
> - see `.dsh/opencode迁移评估与计划草案-2026-12-18.md` §12. `scripts/build_webui.sh` is the
> driver (same steps as below, plus the stamping); the result ships as the package
> `opencode-web-archive` and `packages/opencode/2.6.3/commands/fetch` pins its sha512, so the
> riscv64 build no longer waits for an x64 job. `.github/workflows/webui-publish.yml` builds
> and publishes a new version's bundle (or re-publishes one a previous run built). This page
> stays as the by-hand procedure - what the driver automates, and how to get a bundle when no
> registry is reachable.

opencode's CLI embeds a browser application ("Rune", a Rust/WebGPU app compiled to
WebAssembly) and serves it from `opencode serve` at `/`. The bundle is **architecture
independent** - every platform's payload carries the same bytes - but building it needs a
toolchain that has nothing to do with riscv64:

| Needs | Why | Note |
| --- | --- | --- |
| `rustup` + `wasm32-unknown-unknown` | `cargo build -p opencode-web --lib --target wasm32-unknown-unknown` | the target must be installed, not just rustc; `packages/desktop/rust-toolchain.toml` pins **1.99.1**, which rustup installs on first use |
| `wasm-bindgen-cli` at **Cargo.lock's** version (2.6.3 → 0.2.129) | generates `app.js`/`app_bg.wasm` | a version mismatch is rejected by `web.ps1` before it builds anything; must be on `PATH` (39 s to install on 16 cores) |
| Binaryen `wasm-opt` (optional) | the `-Oz` size pass | downloaded automatically into `~/.cache/binaryen` on Linux x86_64; in the measured build it ran on every chunk (`-Oz --converge`, 21.27 MB saved on the main module alone) |
| Node.js 18+ or Bun | drives `scripts/web-*.mjs` (i18n, icons, page assembly, warm workers) | |
| `pwsh` 7 | `scripts/web.ps1` orchestrates the stages | the self-contained `powershell-<v>-linux-x64.tar.gz` works; it wants a writable `$HOME` on first run |
| the desktop workspace's `rune-cli` | splits the wasm into a main module plus lazy chunks | built from the `rune` **git dependency** (`cargo build --locked --release -p rune-cli`, 46 s) |
| **Zig 0.17.x** | the bundle embeds a terminal emulator; `crates/terminal/build.rs` runs `zig build -Demit-lib-vt=true` (Ghostty) | resolved as `ZIG` → `PATH` → its own download of 0.17.0. Only `0.17.*` is accepted. Handing it `ZIG=<path>` also avoids the download, which extracts with ownership preserved and therefore needs `CAP_CHOWN` |

Because of `pwsh`, this step is done on the x64 side (plan §4 OC4, the hybrid: install and
build the UI where the tooling is, compile the riscv64 binary where the runtime is).

## Steps

```bash
# what CI runs (an x64 job in .github/workflows/build.yml)
scripts/build_webui.sh --out dist/ --install-tools   # -> dist/webui/ + dist/web-bundle.json

# publish it as the package fetch prefers (opencode-web-archive), then pin the digest
scripts/build_webui.sh --from-dir dist/ --publish --dry-run   # prints WEBUI_INTEGRITY
scripts/build_webui.sh --from-dir dist/ --publish             # needs NODE_AUTH_TOKEN
```

Publishing is the one step that talks to a registry, so it is also the one step whose failures
have to be legible:

- the credential reaches npm three ways - the userconfig, the publish directory's own `.npmrc`,
  and an explicit `--//host/repository/name/:_auth=<base64>` on the command line - because npm's
  "need auth" is the *same message* for "the registry refused this credential" and "npm never
  read the config", printed with no HTTP line at all;
- `npm whoami` runs first: a username back means npm found the credential, so a later refusal is
  about the credential;
- if npm still fails, the same tarball is uploaded with `curl`, which prints **the registry's own
  answer** ("authentication required", "not allowed", "version already exists") instead of npm's
  two-way ambiguity. The document it PUTs is the one `npm publish` sends (CouchDB style, the
  tarball base64 inside `_attachments`);
- whichever path succeeds, the digest that gets pinned is the one `npm view
  <name>@<version> dist.integrity` reports afterwards - not the one packed locally. A pin is only
  worth writing if the registry serves it.

To publish a bundle **a CI run already built** (no 15-30 minute rebuild), dispatch
`.github/workflows/webui-publish.yml` with `reuse_run_id` set to that run's id: it downloads the
run's `opencode-webui-*` artifact and publishes it with `--from-dir`, which re-verifies the
version, the asset list and every asset digest first.

```bash
# (continued) the by-hand path, if you want the stages separately

# the by-hand path, if you want the stages separately
# once, on an x64 Linux host
curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y --profile minimal
rustup target add wasm32-unknown-unknown
cargo install wasm-bindgen-cli --version 0.2.129 --locked     # 0.2.129 = Cargo.lock's pin
# pwsh 7: any distribution package, or the tarball from https://github.com/PowerShell/PowerShell/releases

# per version
cd packages/desktop
pwsh scripts/web.ps1 -NoServe          # writes packages/desktop/target/web
```

The result is a directory holding at least `index.html`, `boot.js`, `app.js` and
`app_bg.wasm` (`packages/cli/script/app-assets.ts` refuses an incomplete bundle and names
the missing files).

Measured on 16 cores / 30 GB (2026-12-22, opencode 2.6.3): **30–35 minutes** for a cold build,
3.4 GB peak RSS, ~2 GB of `target/`, and an **82 MB bundle of 330 files**. Of those, 132 are
`.br` sidecars (15.0 MB) that `app-assets.ts` skips when it builds the archive - as it also
skips `.map` and `SHA256SUMS`, so the archive carries 198 files / 65.5 MB, including 2.25 MB
of `.d.ts` declarations and the bundle's own `THIRD_PARTY_NOTICES.md`.

**The bundle carries no digest file.** `SHA256SUMS` is in that skip list, which reads like
upstream writes one; it does not. Whatever pins these bytes has to be produced by whoever
builds the bundle, and it has to live *outside* the directory, because every file inside it
is embedded in the binary (and then served from `/`).

## Feeding it to the riscv64 build

The opencode recipe's build step embeds the archive when `OPENCODE_WEB_DIR` points at it:

```bash
OPENCODE_WEB_DIR=/path/to/packages/desktop/target/web \
  # commands/build reads this and drops --skip-web-ui
```

Output: `opencode serve` answers `GET /` with the app instead of a bare 404. Measured on the
riscv64 payload: the binary goes 191 → 209.4 MB (the archive compresses to 18.4 MB) and the
payload tarball 98 → **114.3 MB**. The wrapper is unchanged; the UI lives inside the binary,
not beside it.

```
GET /            -> 200  text/html        14,506 B
GET /boot.js     -> 200  text/javascript  70,833 B
GET /app.js      -> 200  text/javascript 198,287 B
GET /app_bg.wasm -> 200  application/wasm 28,006,155 B   (8,581,428 B with Accept-Encoding: br)
```

## What is lost without it

Only the browser page. `serve` still exposes the API (and the OpenAPI document), `run`
still drives sessions non-interactively, and `acp` still speaks the agent protocol to an
editor. The TUI is a separate matter and is unavailable on riscv64 for a different reason
(the runtime has no JIT; see `.dsh/change-logs/opencode-riscv64-S1-阻塞-TUI需要JIT-2026-12-18.md`).
