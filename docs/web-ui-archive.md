# Building the web UI archive for a riscv64 opencode payload

> Decided 2026-12-22: the bundle is **embedded at build time** and produced in CI (with a
> published bundle package as the pinned input) - see
> `.dsh/opencode迁移评估与计划草案-2026-12-18.md` §12. Nothing of that is implemented yet, so
> this page is still the manual procedure, and it is the one S6a measures.

opencode's CLI embeds a browser application ("Rune", a Rust/WebGPU app compiled to
WebAssembly) and serves it from `opencode serve` at `/`. The bundle is **architecture
independent** - every platform's payload carries the same bytes - but building it needs a
toolchain that has nothing to do with riscv64:

| Needs | Why | Note |
| --- | --- | --- |
| `rustup` + `wasm32-unknown-unknown` | `cargo build -p opencode-web --lib --target wasm32-unknown-unknown` | the target must be installed, not just rustc |
| `wasm-bindgen-cli` at **Cargo.lock's** version (2.6.3 → 0.2.129) | generates `app.js`/`app_bg.wasm` | a version mismatch is rejected by `web.ps1` before it builds anything |
| Binaryen `wasm-opt` (optional) | the `-Oz` size pass | downloaded automatically into `~/.cache/binaryen` on Linux x86_64 |
| Node.js 18+ or Bun | drives `scripts/web-*.mjs` (i18n, icons, page assembly, warm workers) | |
| `pwsh` 7 | `scripts/web.ps1` orchestrates the stages | not on this machine |
| the desktop workspace's `rune-cli` | splits the wasm into a main module plus lazy chunks | built from `packages/desktop` |

Because of `pwsh`, this step is done on the x64 side (plan §4 OC4, the hybrid: install and
build the UI where the tooling is, compile the riscv64 binary where the runtime is).

## Steps

```bash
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

## Feeding it to the riscv64 build

The opencode recipe's build step embeds the archive when `OPENCODE_WEB_DIR` points at it:

```bash
OPENCODE_WEB_DIR=/path/to/packages/desktop/target/web \
  # commands/build reads this and drops --skip-web-ui
```

Output: `opencode serve` answers `GET /` with the app instead of a bare 404. Nothing else
in the payload changes - the binary's size grows by the compressed archive (upstream's
riscv64 payload would be in the same range as the x64 one, ≈190 MB before compression).

## What is lost without it

Only the browser page. `serve` still exposes the API (and the OpenAPI document), `run`
still drives sessions non-interactively, and `acp` still speaks the agent protocol to an
editor. The TUI is a separate matter and is unavailable on riscv64 for a different reason
(the runtime has no JIT; see `.dsh/change-logs/opencode-riscv64-S1-阻塞-TUI需要JIT-2026-12-18.md`).
