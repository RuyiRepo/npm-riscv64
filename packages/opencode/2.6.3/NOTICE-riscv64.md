# NOTICE — `@opencode/cli-linux-riscv64` 2.6.3 and `@opencode/cli` 2.6.3 (riscv64, glibc)

These two packages are built and published by [RuyiRepo/npm-riscv64], a registry that
rebuilds npm packages for riscv64. They are **not** upstream's releases: they carry the same
names and versions so that `npm install @opencode/cli` resolves to a riscv64-capable build,
and everything in them comes from the upstream sources listed below.

## What was built and how

| package | what it contains | how it came to be |
| --- | --- | --- |
| `@opencode/cli-linux-riscv64` | `bin/opencode` (the CLI), `lib/` (ICU 74 shared libraries) | `bun build --compile` of upstream `anomalyco/opencode` at tag `v2.6.3`, run by this project's riscv64 bun build (`packages/bun/1.4.5`) |
| `@opencode/cli` | upstream's wrapper JavaScript, unchanged | upstream's published tarball, plus two manifest fields (`cpu` gains `riscv64`, `optionalDependencies` gains the payload above) and `lib/`, because the wrapper's postinstall copies the binary next to it |

The wrapper's JavaScript is byte-for-byte upstream's: no file in it was edited.

## Components and their licenses

| component | version | license | source |
| --- | --- | --- | --- |
| opencode | 2.6.3 | MIT | https://github.com/anomalyco/opencode (tag `v2.6.3`) |
| bun runtime, riscv64 port (JIT-less JavaScriptCore) | 1.4.5 | MIT | https://github.com/HNO3Miracle/bun-riscv64 (release `v1.4.5`), packaged here as `packages/bun/1.4.5` |
| JavaScriptCore, as redistributed by that bun build | — | LGPL-2.1 | https://github.com/oven-sh/bun (bun's JavaScriptCore fork) |
| ICU (`libicui18n.so.74`, `libicuuc.so.74`, `libicudata.so.74`, shipped in `lib/`) | 74 | Unicode License v3 | https://github.com/unicode-org/icu |
| ripgrep (`rg`, embedded into the binary) | 16.0.0 | MIT OR Unlicense | https://github.com/BurntSushi/ripgrep |
| `@parcel/watcher` | 2.5.1 | MIT | https://github.com/parcel-bundler/watcher |
| `bun-pty` (`librust_pty.so`) | 0.4.11 | MIT | https://github.com/sursaone/bun-pty |
| `@opencode/pty` (pty daemon) | 0.6.1 | MIT | https://github.com/anomalyco/opencode |
| `@ff-labs/fff-bun` | 0.10.5 | MIT | https://github.com/dmtrKovalenko/fff |
| `@number0/iroh` | 1.2.0 | MIT OR Apache-2.0 | https://github.com/n0-computer/iroh-ffi |
| rune-web | 2.6.3 | MIT | https://github.com/anomalyco/opencode (`packages/desktop/apps/web`) |
| libghostty-vt | as built by that project | MIT | https://github.com/ghostty-org/ghostty |
| wasm-bindgen (with Binaryen and Zig) | 0.2.129, auto-downloaded, 0.17.x | MIT OR Apache-2.0, Apache-2.0, MIT | build tools, not shipped |

Each of those is built by its own recipe in this repository (`packages/<name>/<version>/`),
and any source change this project makes is a patch in that recipe's `upstream/` directory.
The riscv64 bun build is the one component that is **not** reproducible from source here: it
is laid out from a pinned release archive of the port (see `packages/bun/1.4.5/.stat`), and
the provenance of the JavaScriptCore copy inside it follows that release.

## Not shipped

* **The TUI.** It cannot run on this platform: the riscv64 bun port has no JIT, and
  `@opentui/core` installs a native callback as it loads, which the interpreter-only
  JavaScriptCore refuses. `serve`, `run` and `acp` are shipped; the TUI is not built at all,
  so no FFmpeg, Ghostty or Zig code from that path is in these packages.
* **The web UI, in payloads built without it.** The browser app is architecture independent,
  so one bundle built on x64 (`scripts/build_webui.sh`) is embedded into every platform's
  payload; while a build is allowed to go without one, such a payload answers `GET /` with
  404 and says so in its build log. When it *is* embedded, the app and its own third-party
  notices travel inside the binary: `GET /THIRD_PARTY_NOTICES.md` from a running
  `opencode serve` serves the list this project did not write, for the crates that app is
  built from.

## Getting the sources

Everything needed to rebuild these packages is public: upstream repositories by tag (table
above), the port's release archive, and this repository's recipes, patches and notices:
<https://github.com/RuyiRepo/npm-riscv64>. The install, verification and upgrade procedure is
`docs/opencode-riscv64.md`.

[RuyiRepo/npm-riscv64]: https://github.com/RuyiRepo/npm-riscv64
