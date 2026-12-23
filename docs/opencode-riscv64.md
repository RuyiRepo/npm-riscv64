# opencode on riscv64

`@opencode/cli@2.6.3` installs and runs on riscv64 glibc. This page is the operator's and the
user's view: what works, what does not, how the two packages are put together, what to do when
upstream moves, and what each failure message means.

The recipe itself is `packages/opencode/2.6.3/`; the format it follows is
`docs/recipe-spec.md`; the license inventory and the attribution notice are in
`packages/opencode/2.6.3/{.stat,NOTICE-riscv64.md}`.

## Install

```sh
npm install @opencode/cli                       # from the group registry
opencode --version                              # opencode v2.6.3
opencode serve --port 4096 --hostname 127.0.0.1 # the HTTP server
opencode run --help                             # one-shot prompts
opencode acp --help                             # the agent protocol
```

Two packages land: `@opencode/cli` (upstream's wrapper plus the three ICU libraries — 13.7 MB
compressed) and `@opencode/cli-linux-riscv64` (98 MB compressed, 226 MB on disk). The wrapper's `postinstall` resolves the
payload by `os.arch()`, copies its binary to `bin/opencode` and runs `--version`; if that ever
fails, npm reports `Failed to install OpenCode` — see the table at the end.

## What works, and what does not

| surface | state |
| --- | --- |
| `serve` (HTTP API) | works; answers `GET /` with 404 unless the web UI is embedded |
| `run` (headless prompts) | works |
| `acp` (agent client protocol) | works |
| TUI | **not shipped.** The TUI imports `@opentui/core`, which installs a native callback on load; the riscv64 bun port runs JavaScriptCore without a JIT and refuses it (`bun:ffi requires the JIT`). Not a build defect — a capability the platform does not have. The cross-built `libopentui.so` and the patch that made it link are kept in `.dsh/opencode-riscv64-s1/` for the day a JIT-capable runtime exists. |
| web UI | **embedded, and verified on hardware.** `scripts/build_webui.sh` builds it (30–35 min cold, x64), the pipeline hands it over as `/w/webui` + `web-bundle.json`, and fetch/build verify its version and per-asset digests before embedding. `WEBUI_REQUIRED=1`: a build without one fails instead of shipping a payload whose only UI is a 404. It is architecture independent, so the same bytes go into every platform's payload. |

## How the two packages are built

Upstream ships one JavaScript wrapper plus one payload package per target, and the wrapper
lists every payload as an `optionalDependency`. This recipe keeps that layout instead of
inventing a shape: one more payload (`@opencode/cli-linux-riscv64`) and the wrapper republished
with it listed.

| step | what it does |
| --- | --- |
| fetch | clones `anomalyco/opencode` at `v2.6.3`; downloads **upstream's** wrapper tarball from the baseline registry (`RUYI_NPM_BASELINE`) and checks its pinned sha512; downloads the six native payloads this project publishes, from the group; stages the Rune Web bundle from `opencode-web-archive@2.6.3` (pinned sha512, 40.5 MB, ~1 s) - or from a bundle handed over at `/w/webui` - and verifies its version and per-asset digests; writes one lockfile record per republished package |
| patch | applies `upstream/0001-riscv64-target.patch` (target triple, ripgrep release lookup, PTY payload path) and reshapes `bun.lock` from those records (`scripts/lock_patch.py`) |
| build | `bun install`, stages the payloads, then `bun build --compile` with this project's riscv64 bun (≈11 min under qemu) into `out/cli-linux-riscv64`; copies the ICU libraries into the payload **and** the wrapper, and the notice into both |
| test | replays the install offline — a scratch `node_modules/@opencode/{cli,cli-linux-riscv64}`, the manifest edits the publish step applies, `node postinstall.mjs`, then the copied binary's `--version` — and then runs `--version`, `--help`, `run --help`, `acp --help` and a live `serve` probe |
| publish | publishes the payload, then the wrapper (`cpu` gains `riscv64` via `manifest_append`, `optionalDependencies` gains the payload) |

The browser app is the one input that is not built here (plan §12): it is a wasm32 crate
driven by a pwsh script, so `scripts/build_webui.sh` builds it on an x64 host in 30-35 minutes.
It is **not** part of this workflow any more. The bundle travels as the package
`opencode-web-archive@2.6.3` (published by `.github/workflows/webui-publish.yml`, or by the
driver directly), and `commands/fetch` pins its sha512 and re-checks a per-asset manifest inside
it (`scripts/webui_bundle.py`). A run that changes opencode therefore costs no extra wall clock:
fetch pulls 40.5 MB from the group in about a second.

Until 2026-12-23 that input arrived as an artifact from an x64 `webui` job, and because
`needs` is per job, **every** recipe waited 20-35 minutes for a bundle only opencode's leg
needed. The pin is what removed that wait - see
`.dsh/change-logs/opencode-riscv64-S6c-webui发布认证-2026-12-23.md` for why publishing it took
four attempts.

The bundle is architecture independent and lands as `/w/src/out/work/webui` + `web-bundle.json`;
embedding it costs **+18 MiB** in the published payload tarball (as delivered: 116.2 MiB, binary
209.4 MiB). `WEBUI_REQUIRED` in `commands/{fetch,build}` decides whether a build without one
fails or merely says so: it is `1`, and with the pin in place a missing bundle means a broken
registry path, not a merely smaller payload.

To build the bundle for a **new** opencode version: `scripts/build_webui.sh --out dist/
--install-tools --publish` (or the dispatch-only workflow, with `reuse_run_id` to re-publish a
bundle a previous run already built), then pin the `WEBUI_INTEGRITY=` line it prints.

Two consequences are worth knowing before touching this recipe:

* **The payloads must be published before opencode builds.** `bun install` resolves
  `@opencode/pty`'s `optionalDependencies`, and those riscv64 packages come from this
  registry. Run the six first, then opencode (`packages=opencode` on a `workflow_dispatch`).
* **The lockfile is reshaped, not patched.** Every package this project republishes is served
  with different bytes than upstream's, so `bun.lock`'s url+integrity for each of them is
  rewritten from a record written at fetch time. `docs/recipe-spec.md` §6.7 explains why the
  three parts (url, integrity, platform resolution) have to move together.

## Upgrading to a new upstream version (M2)

The cadence is **risk driven** (decision OC9): a new minor, a changelog entry that touches
something riscv64 loads, or a user report. Not every publish — upstream ships several a day.

1. **Read what moved.** `git diff` the upstream lockfile/manifests between the two tags. What
   matters is which *native* packages changed version: each of them is republished by its own
   recipe here, and a bump means that recipe needs the new version **before** opencode can
   build against it.
2. **Bump the native recipes first**, in dependency order (they are independent): `ripgrep`,
   `bun-pty`, `@opencode/pty`, `@ff-labs/fff-bun`, `@number0/iroh`, `@parcel/watcher`. Each is
   a `packages/<name>/<new-version>/` directory with its own `.stat`; the cost per component is
   in `.dsh/opencode迁移评估与计划草案-2026-12-18.md` §9.2 (a Rust piece ≈ +0.5 day, the C++
   watcher ≈ +1 day).
3. **Bump opencode**: copy the version directory, update `upstream.ref`, re-pin the wrapper
   integrity from the baseline registry, and check `upstream/0001-riscv64-target.patch` still
   applies (`scripts/check_patches.py`).
4. **Re-record what the lockfile needs**: the fetch step's `record_republish` list must name
   the new version of every republished package opencode installs. A missing record shows up as
   `Integrity check failed for tarball: <name>`.
5. **Gates, then hardware**: `render.py --check-all`, `check_mirrors.py`, `check_patches.py`,
   `unittest`, then the six payloads, then `packages=opencode`, then `verify-physical`.

## When it breaks: the messages and what they mean

Every row is a failure this recipe actually produced once.

| message | what happened | where it is fixed |
| --- | --- | --- |
| `Integrity check failed for tarball: X` | the lockfile still carries upstream's digest for a package this project republishes | fetch records it (`record_republish`), patch applies the record |
| `error: Expected a string / InvalidLockfile` then `Ignoring lockfile` | the lockfile was reshaped into the wrong map (a workspace `dependencies` instead of the top-level `packages`), so bun silently re-resolved everything | `scripts/lock_patch.py` inserts into the `packages` map; the build step fails if the install log says `Ignoring lockfile` |
| `Failed to install OpenCode. Try manually installing …` | the binary could not start where the wrapper copied it — its `$ORIGIN/../lib` ICU libraries were not next to `bin/` | `commands/build` stages `lib/` into the wrapper as well as the payload |
| `ERROR: @opencode/cli@2.6.3 tarball digest mismatch` | the wrapper base was fetched through the group, which now serves this project's own republish | fetch from `RUYI_NPM_BASELINE` |
| `TMP_DIR: unbound variable` | a step used a variable the action exports to fetch only | `mktemp -d` in the step; `tests/test_step_env.py` gates it |
| `ENOENT: …/out/bun/bin/bun` while compiling | `script/build.ts` was handed `$OUT_DIR` as `--outdir` and deleted it before compiling | compile into `$OUT_DIR/.stage`, then move the result into place |
| `bun:ffi requires the JIT` | the TUI on a JIT-less runtime | not fixable here; the TUI is not shipped |
| `ERROR: a bundle was staged in out/work/webui but GET / answers 404` | the x64 bundle arrived, the embed did not happen, and the server still answers - just blank | `commands/test` compares the served page with what was staged; check the build log for `--skip-web-ui` |
| `the bundle belongs to opencode X, this recipe builds Y` | a bundle from another tag: the page would call an API this binary does not have | `scripts/webui_bundle.py check --expect-version` refuses it before the compile (plan §12.4, D-W4) |

## Republishing

The recipe publishes two packages, both idempotently. If a manifest or a file inside a package
changes (as `lib/` and the notice did), that package has to be republished even though its
version is unchanged: `workflow_dispatch` with `packages=opencode` and `republish=true`.

That is a deliberate act because publishing the same name and version again replaces the
tarball's bytes: a consumer whose lockfile pinned the earlier digest stops installing with
`EINTEGRITY` until it refreshes that entry. The same-name-same-version policy is what makes
`npm install @opencode/cli` resolve here at all, so the cost is accepted — but a republish is
not something a normal run does.
