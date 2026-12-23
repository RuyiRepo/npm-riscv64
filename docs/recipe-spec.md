# Recipe specification

A **recipe** describes how to build one version of one npm package for riscv64:
where the source comes from, which patches to apply, how to build and test it, and
which npm packages the result becomes. Everything else - the composite action, the
container invocation, the workflow matrix - is generated from the recipe.

## 1. Layout

```
packages/
  <pkg>/                      # unscoped:  packages/bufferutil
    <version>/                # scoped:    packages/@scope/name/<version>
      .stat                   # required, see §2
      commands/               # optional
        fetch  patch  build  test  publish
      patches/                # optional
        0001-*.patch
        .disable              # optional, see §4
      upstream/               # optional: the same increment, written for upstream
        riscv64-*.patch       # see §8 - never applied here
      templates/              # optional: originals for files the publish step writes
        package.json  README.md
      tests/                  # optional: what the test step runs, if it needs files
        riscv64-skip.txt  vitest.config.mjs  package.json
        extra-<step>.sh       # optional: release-specific checks, see §4
      fetch.env               # optional: KEY=VALUE pins a shared snippet sources
    common/                   # optional baseline layer, never built on its own
      commands/  patches/
```

Rules:

* A directory under `packages/` is a **package**, named after the package as it is
  *published upstream*: `packages/bufferutil/4.2.0` for the unscoped `bufferutil`,
  `packages/@scope/name/1.2.3` for a scoped one (two path segments). The path is the
  identity of the recipe, so it never carries a registry or a re-brand - that is what
  `npm_publish[].name` is for.
* One version directory is one **release**, not necessarily one binary: a recipe
  that declares `variants: [glibc, musl]` builds and tests the same release twice,
  once per C library, and publishes one package that carries both files (§13 of
  D43). The directory still holds one `.stat`, one `commands/` and one `patches/`.
* Every directory inside a package - except `common` - is a **version** and must
  contain `.stat`. The set of version directories *is* the set of buildable
  recipes; a version directory without `.stat` is an error, not a draft.
* `common` is a shared baseline layer. It has no `.stat`, is never built, and is
  merged into every version of that package.

## 2. `.stat`

YAML. All keys are optional unless a rule below says otherwise.

```yaml
# Where the source comes from. Routes are tried in this priority order:
# upstream > source > npm. Each one may be omitted; at least one is required.
upstream:
  repo: https://github.com/websockets/bufferutil
  ref: v4.2.0            # must be immutable: tag name or commit sha
  subdir: ""             # optional, source root inside the checkout
source:
  url: https://example.com/pkg-1.0.0.tar.gz
  sha256: "…"            # required whenever `source` is present
npm:
  name: some-package     # tarball route; the registry metadata API is used to
  version: 1.0.0         # resolve dist.tarball and dist.integrity
  registry: https://registry.npmjs.org

# How the recipe is built. Omitted = native.
#   native - fetch/patch/build/test run inside a riscv64 container (qemu)
#   cross  - fetch/patch/build run in an amd64 container holding the riscv64 cross
#            toolchain (rustc + riscv64-linux-gnu gcc); only the test step runs
#            inside the riscv64 container, so the artifact is still executed on
#            the target CPU
toolchain: native        # native | cross

# How many C libraries this version builds, in fixed order (D43). Omitted = [glibc].
# Declaring two ABIs means two matrix jobs, two CI artifacts, two test images - and
# one published package that carries both files.
variants: [glibc]        # glibc | musl

# Which riscv64 userspaces the built artifact runs on (CX9). Omitted = the same as
# `variants`, which is what every native extension wants: a .node is linked against
# one libc and only that libc can load it. It exists for payloads that are not linked
# against a libc at all - a statically linked musl binary runs on a glibc userspace
# too, so one build legitimately carries both platform labels, and the homepage's
# `arch` list reports what a consumer can install rather than what we happen to build.
# `covers` must include every declared variant, and anything beyond it has to be
# proven: scripts/assert_coverage.py refuses a dynamically linked artifact, and the
# test step runs the snippet once per covered ABI.
#   variants: [musl]
#   covers: [glibc, musl]
covers: [glibc]

# The built artifact(s), relative to the source root. Two shapes:
#   path: <glob>            - one ABI (the old form, still valid)
#   glibc: / musl: <glob>   - one glob per declared variant
# node-gyp-build expresses libc as a *file name* tag inside one directory
# (pkg.glibc.node / pkg.musl.node); napi-rs uses one directory per target. A
# `prebuilds/linux-riscv64-musl/` directory is ignored by node-gyp-build (measured).
artifacts:
  path: prebuilds/linux-riscv64/*.node
# ...and the two-ABI form, which is what all three recipes here use. The globs must
# tell the ABIs apart, or a variant job would claim the other one's artifact:
#   variants: [glibc, musl]
#   artifacts:
#     glibc: prebuilds/linux-riscv64/*.glibc.node
#     musl: prebuilds/linux-riscv64/*.musl.node
#
# rolldown publishes two platform packages instead, so each ABI has its own directory
# (`out/binding-glibc`, `out/binding-musl`) - a publish packs its directory wholesale,
# and after the publish job merges both trees a shared directory would ship both
# binaries inside both packages.

npm_publish:
  - role: main           # main | binary | binding
    # The name to publish under, i.e. what a consumer types. Keeping the upstream
    # name (and scope) makes `npm i <pkg>` transparent; a fork that must re-brand
    # says so here, or passes --publish-scope at render time.
    name: example
    version: 1.0.0
    dir: .               # directory to publish, relative to the source root
    registry: https://npm.example.com/repository/npm-local   # the registry this recipe publishes to
    token_env: NODE_AUTH_TOKEN   # env var holding the credential (see §6)
    auth: basic          # token | basic
    # Which package the published tarball starts from (see §6):
    #   omitted / source-tree    - the built tree under `dir`
    #   upstream-tarball         - upstream's published tarball plus our overlay
    base:
      kind: upstream-tarball
      url: https://registry.npmjs.org/example/-/example-1.0.0.tgz
      integrity: sha512-…      # required: the tarball is verified before it is used
    overlay:                   # copied in, same relative paths as in the tarball
      - prebuilds/linux-riscv64
    allow_overwrite: false      # overlay may replace upstream files (deliberate)
    # The manifest of the published package (see §6):
    #   upstream  - take upstream's manifest, touch only what the recipe says
    #   generated - create/update it from these fields
    #   template  - render templates/package.json (placeholders substituted)
    manifest_shape: upstream
    manifest_template: templates/package.json
    readme: templates/README.md
    optional_dependencies:      # main only: platform packages it references by name
      - "@scope/binding-linux-riscv64-gnu"
    #   ... and, when the published name is not what npm should resolve, by spec:
    optional_dependency_specs:  # main only: aliases ("npm:<name>@<version>")
      - name: "@scope/binding-linux-riscv64-gnu"
        spec: "npm:<published name>@<that version>"
    # platform fields, written for generated/template shapes and for role=binding
    os: linux
    cpu: riscv64
    libc: glibc
    main: example.node
    engines:
      node: ^20.19.0 || >=22.12.0

# Where the published package is verified on real riscv64 silicon (§12). Optional: a
# recipe without this section is verified only inside the emulated container.
physical:
  registry: https://forgestash.artifact.yuantu.ac.cn/repository/npm-riscv-group
  # which ABIs the hardware run verifies; default = every declared variant. A subset
  # is allowed (one runner provides one C library) and the rest is reported as *not
  # verified* - never folded into a pass (§12.3b).
  variants: [glibc]
  # none (default, an open group) | token | basic - independent of npm_publish auth:
  # publishing uses a credential, reading a group repository need not.
  auth: none
  # the environment variable holding the credential, required for token/basic
  token_env: NPM_READ_TOKEN
  # registry (default) or tarball (install the build's fallback tarball instead)
  source: registry

# What this recipe publishes on top of upstream's release (see §11). Recorded here, and
# applied by the build only through `applies_as` (§11.1).
upstream_increments:
  - patch: upstream/riscv64-prebuild.patch
    touches: [.github/workflows/ci.yml]       # must equal the files in the diff
    pr: build a linux-riscv64 prebuild and ship it in the release tarballs
    # pr_state: none (default) | filed | merged | declined - what happened to that PR
    # applies_as: {<upstream path>: <path in this build's tree>} - only when the build
    #              needs the increment too; a touched file with no mapping is an error
```

Validation (the renderer refuses to build otherwise):

| Rule | Why |
| --- | --- |
| `upstream.ref` must not be a moving ref (`main`, `master`, `develop`, `HEAD`, `latest`, `v1`, `v1.2`, or a branch-looking name) | a rebuild must produce the same bytes |
| `source.sha256` is mandatory when `source` is present | a mirror without a checksum is not reproducible |
| `npm_publish[].version` must equal the recipe's version directory | one version directory describes exactly one release |
| every `npm_publish` entry needs `name` and `dir` | publishing an unnamed or unrooted package is meaningless |
| `role: binary` / `role: binding` entries need `os` and `cpu` | that is what makes npm pick the right optional dependency |
| `base` needs `url` ending in `<name>-<version>.tgz` and a `sha512` `integrity` | that tarball must be the release being republished, and it is verified before use |
| `base`/`overlay` require `kind: upstream-tarball` | a source tree has nothing to overlay |
| `overlay` paths must be relative and whitespace-free | they are copied, and a path with spaces is a shell trap |
| `allow_overwrite` only applies to `upstream-tarball` | an overlay that replaces upstream files must be an explicit decision |
| `manifest_shape: template` needs `manifest_template`, and it must name and version the package as the recipe does | a template that disagrees with `.stat` publishes something nobody declared |
| `manifest_append` needs `manifest_shape: upstream` and only takes `cpu`/`os`/`libc`, each a non-empty list of distinct non-empty strings | a generated or template manifest writes those fields explicitly; the other fields have one right value, which is a template's job |
| `manifest_shape` and `generate_manifest` are exclusive | two spellings of one decision |
| `optional_dependencies` belongs on `role: main` and must name platform packages of this recipe at this version | npm resolves those by name, so a typo downloads the wrong package or nothing |
| `upstream_increments[].patch` must live under `upstream/` and declare `touches` and `pr` | see §11 - those files are the increment this recipe publishes, not build inputs |
| `applies_as` maps every `touches` file to a path, and only a mapped increment is applied | the build must apply exactly the mapped part of an increment, never half of it (§11.1) |
| `patches/*.patch` must start with `Build-Patch: build-only` or `Build-Patch: increment upstream/<name>.patch` | the header is how build-only fixes stay out of the published increment list (§11.1) |
| an increment with no base to check it against is refused: a `upstream/` patch names a git ref (`Upstream-Base:`) or a release tarball (`Upstream-Base-Tarball:` + `Upstream-Base-Integrity:`), and an entry with no patch at all is a `fork-build` whose artifact the recipe pins in `source:` | a patch nobody can check is a claim, not a record (§11.1) |
| `platform_naming` must be `napi` or `upstream-tag` | it decides how a published platform package's name is derived and checked (§11) |
| a `requires` entry must name another `npm_publish` entry of the same recipe, at the same version | a renamed dependency must not be silently accepted |
| `toolchain` must be `native` or `cross` | the action only knows how to run those two build models |
| `variants` must be a non-empty list of `glibc`/`musl`, in that fixed order, without duplicates | the list drives the matrix, the artifact names and the test image; a flip in order would rewrite every downstream name |
| `artifacts` must use exactly one of the two shapes, and every declared variant needs its own glob | a job without a glob runs green and uploads nothing |
| a variant's glob must not select another variant's files | the musl job would upload the glibc binary and look successful |
| `npm_publish[].libc` is one ABI and must be declared in `variants` | a platform package is one ABI; two ABIs are two packages |
| `overlay` paths must not carry an ABI tag | overlays are directories, and node-gyp-build tells ABIs apart by file name inside one directory |
| `optional_dependencies` must name a platform package this recipe publishes | a wrapper pointing at a package that does not exist looks broken to a consumer |
| `optional_dependencies_replace` must be `true`/`false` | it decides whether upstream's other platform packages survive in the published manifest (§6.6) |
| `optional_dependency_specs` must be `npm:<name>@<version>` naming a platform entry this recipe publishes | an alias is resolved by the spec, not by the key: a spec pointing anywhere else installs a foreign or nonexistent package, and npm reports success |
| `covers` must be a non-empty list of `glibc`/`musl`, in fixed order, containing every declared variant | it is what the homepage reports a consumer can install, so dropping a built ABI understates the package while inventing one overstates it |
| `covers` beyond `variants` must be backed by a static artifact (`assert_coverage.py`) | a dynamically linked binary would need a loader a covered host does not have - the claim would fail exactly where it was advertised |
| `physical.variants` must be a subset of `covers` | a hardware run verifies an ABI the artifact can run on, which covers names; a covered-but-emulated ABI is reported as unverified rather than as a pass |
| `physical.registry` is required and must be an http(s) URL | a hardware run installs from a registry a consumer can read, which need not be the one the recipe publishes to |
| `physical.auth` must be `none`, `token` or `basic`, and `token`/`basic` need `physical.token_env` | the credential is read from an environment variable, never written into a recipe |
| `physical.source` must be `registry` or `tarball` | two ways to get the bytes, nothing else |
| `commands/verify` is required exactly when `physical:` is present | a hardware step with nothing to assert would report a green light it did not earn |
| package directories must not be empty | an empty directory is a half-finished recipe, not a recipe |

## 3. `commands/` snippets

Seven fixed names: `fetch`, `patch`, `build`, `test`, `publish`, `install`, `verify`.

* `build` and `test` are **required** (from the version layer or `common`).
* `fetch`, `patch`, `publish` are **generated** when absent (see §5, §6).
* `install` and `verify` are used by the hardware template only (§12). `install` is
  **generated** and may be overridden by a `commands/install` of your own; `verify` is
  **required** exactly when `.stat` has a `physical:` section, because only the recipe
  can say what makes its package usable on hardware.
* The two sets are not alternatives: a recipe may carry all seven, and each template
  renders the ones it needs (the pipeline action uses the first five, the hardware
  action uses `install` and `verify`).
* Any other file name in `commands/` is an error - a typo like `biuld` must not
  silently do nothing.
* A snippet is plain shell, run with `bash` (`set -euo pipefail` is yours to add).
  It runs either inside the riscv64 container (fetch/patch/build/test), on the
  runner (publish), or on the hardware runner (install/verify), with the working
  directory as described in §7.
* A snippet that has to name the ABI reads `RISCV_VARIANT` / `RISCV_LIBC` from the
  environment - both are set for every container run. It must **not** derive the libc
  from a path: node-gyp-build and napi-rs disagree about where that spelling lives,
  and a guess that is wrong is silent (§2 `artifacts`, D43/V9).
* The test snippet runs once per covered ABI (§2 `covers`). The run that happens in a
  userspace other than the one it builds for has `RISCV_TEST_LIBC` set to that ABI
  (`glibc` or `musl`), so the snippet can say which claim it is proving; `RISCV_VARIANT`
  still answers "what was built". Both runs run the *same* snippet, so a coverage check
  is a real check rather than a second smoke test.
* The coverage run happens in a different *image* as well, because it has to be a
  different userspace: the generated step derives it from the runtime image the job was
  handed (`RISCV_TEST_IMAGE`, same repository, one tag over - `:riscv64` for a glibc
  claim, `:musl` for a musl one), and refuses to run at all when the image it got is not
  the userspace under claim. `RISCV_TEST_IMAGE_COVERED` overrides the derivation, and a
  pinned image digest is taken as given rather than retagged.
* `scripts/assert_coverage.py` is the gate behind that claim, and it inspects the trees
  the recipe declares. It judges **ELF files only**: a published payload legitimately
  carries metadata next to its binaries (`codex-package.json`), and data files say
  nothing about a loader. An artifact set with no ELF file at all cannot support the
  claim and fails.

### 3.1 What a snippet's environment holds

The container is given a short, fixed list. Nothing from `.stat` is exported - a snippet
that needs `upstream.ref` writes it down (that is what `codex`, `swc`, `lightningcss` and
`tlon-skill` do), and one that needs a registry reads the name the renderer exports.

| step | directories | registries | notes |
| --- | --- | --- | --- |
| `fetch` | `SRC_DIR`, `RECIPE_DIR`, `TMP_DIR` | `RUYI_NPM_DEPENDENCIES` (the group), `RUYI_NPM_BASELINE` (npmjs) | the only step that gets `RECIPE_DIR`, which is how a recipe stages its own patch files for later steps |
| `patch` | `SRC_DIR` | both | `RECIPE_DIR` is **not** set: read staged inputs from `OUT_DIR/work` |
| `build` | `SRC_DIR` | both | `RECIPE_DIR` is not set either |
| `test` | `SRC_DIR`, `RECIPE_DIR` | both, plus `RUYI_NPM_PUBLISH` | |
| `publish` | — | `RUYI_NPM_PUBLISH` | runs on the runner, not in a container |
| `install` / `verify` | `RECIPE_DIR`, `PHYSICAL_*` | — | see §12 |

Every step also gets `RISCV_VARIANT` / `RISCV_LIBC`, `HOME=/w/.container-home` and
`npm_config_*`, runs with the workspace as its working directory, and runs under whatever
`set -u` discipline the snippet chooses. Four consequences, each measured on a real run:

* **The working directory differs per step, and the artifact root is the source tree.**
  `fetch` and the patch step start at the workspace root, but `build` and `test` start
  *inside* the source tree (`-w /w/{{src.dir}}`). Meanwhile the publisher resolves every
  artifact under the tree (§6.1: `dir: out/x` is read as `src/out/x`), which is exactly
  `$PWD/out` for a build step. So there is one right answer, and it is the same from
  anywhere - source the shared resolver instead of deriving it:

  ```sh
  . "$WORKSPACE/scripts/step_dirs.sh"     # sets WORKSPACE, SRC_DIR, OUT_DIR (absolute)
  ```

  Reading the relative `src` as relative to `$PWD` gives `/w/src/src`: measured as
  `cd: /w/src/src: No such file or directory` in every native recipe and as
  `binding.gyp not found (cwd: /w/src/src)` in the watcher one. `scripts/step_dirs.sh`
  finds the workspace root by walking to the **outermost** directory that holds
  `packages/` and `scripts/` - the nearest match is not enough, because upstream
  monorepos (fff-bun) ship a `packages/` and a `scripts/` of their own.

* **The images do not carry every tool.** No `xxd` (use `od -An -v -tx1`), no `bun`
  (stage one with `scripts/riscv64_bun.sh`, which pins the digest), `node-gyp` is the
  image's 11.1.0 (`npx node-gyp` fetches a release that crashes on node 20.19.2), and
  `file`, `readelf`, `od`, `python3`, `git`, `curl`, `tar`, `node` are all present.
* **Rust repositories pin their own toolchain**, so `rustup` switches away from the
  image's 1.100.0 and the pinned one has no riscv64 std: call `rustup target add "$TARGET"`
  rather than assuming the image's `rustup target list` applies (§11.1's rolldown lesson).
* **A recipe-supplied `patch` step runs.** The template used to decide the step's
  existence from `patches/` and derived increments alone, so a recipe that brought its own
  `commands/patch` rendered the script into `steps/` and never ran it. `has.patches` now
  also asks whether the recipe supplies one.

Inputs a later step needs are staged by `fetch` into `out/work/`: it is the only step that
receives `RECIPE_DIR`, so it is where a recipe copies its own patch files (`out/work/upstream/`)
and where a generated record such as `lightningcss-lock.json` is written. A later step reads
`$OUT_DIR/work/...` and needs nothing else from the recipe.

A consumer recipe whose payloads are themselves published packages cannot fetch or install
before they exist, so the publish order is part of the recipe: `packages/opencode` names the
recipe that publishes each missing payload and stops, rather than failing inside `tar`.

The pipeline orders nothing **between** recipes: `build` and `publish` are matrices that run
the detected recipes concurrently, so there is no way for a PR that adds both a payload recipe
and the consumer to satisfy that dependency in one run. The lever is the manual run: once the
payloads are published, `workflow_dispatch` with

```
packages = opencode
```

builds, tests and publishes the named recipes even though nothing in them changed
(`BUILD_PACKAGES`; `pkg` or `pkg@ver`, comma-separated, scopes included). That run is also
allowed to publish - naming recipes is as explicit a delivery request as `republish=true` -
which is why the same lever drives both halves (§8.1).

`tests/test_step_env.py` reads the contract out of the templates (not out of this table)
and fails on a snippet that requires a variable the step does not export, that writes
`$OUT_DIR` after a `cd` without resolving it, or that calls `xxd`.

## 4. Merging `common` and `patches`

For every file name, the version layer wins:

* **same name in both** -> the version's file replaces the `common` one entirely
  (file-level replace, not a line-level merge);
* **only in `common`** -> inherited;
* **patches** -> the `common` patches are collected first, then the version
  patches, each list sorted by file name;
* **`patches/.disable`** -> one patch file name per line (`#` comments allowed);
  listed patches are dropped. This is how a version turns off an inherited patch
  without copying the whole directory;
* **dotfiles** (`.disable`, `.keep`, …) are never treated as patches.

Sharing a snippet whose releases differ takes one of two shapes, both of which keep
the snippet itself version-free (§14 has the worked example):

* **the difference is a value** - a digest, a tag, an address. The version directory
  carries it as `fetch.env` (one `KEY=VALUE` per line, no shell), and the shared
  snippet sources it through `RECIPE_DIR` and fails if it is missing. The value stays
  next to the `.stat` it belongs to, and adding a release does not edit the shared
  code.
* **the difference is a check** - an extra test, an extra hardware assertion. The
  version directory carries it as `tests/extra-<step>.sh`, and the shared snippet
  *sources* it when it exists (sourcing, not running as its own script: the fragment
  uses the step's variables and its `fail` / `physical_check`). A release without the
  fragment runs exactly the shared checks.

Both rely on `RECIPE_DIR`, which is exported to every step (see §"Generated action").

## 5. Generated `fetch`

```bash
if fetch_upstream; then          # upstream > source > npm
  :
elif fetch_source; then
  :
elif fetch_npm; then
  :
else
  exit 1
fi
```

* `upstream` clones the repo at the pinned ref into `src/`, shallow first and with
  a full-clone + checkout fallback (a shallow clone cannot resolve a bare sha).
  `.git` is kept so `git apply --3way` stays available to the patch step.
* `source` downloads the URL, verifies `sha256` when set, and extracts with
  `--strip-components=1`.
* `npm` fetches the registry metadata for the package, reads
  `versions[<v>].dist.tarball` and `.integrity`, verifies the sha512 checksum when
  present, and extracts with `--strip-components=1`. Scoped names are
  percent-encoded (`@scope%2Fname`) - URLs are never assembled by hand.
* A route that is not configured is a stub that returns 1, so the chain has the
  same shape whether one or three routes exist.

## 6. Generated `publish`

A recipe publishes one or more npm packages, in the order `.stat` lists them, with
platform roles (`binary`, `binding`) first and then `main` following `requires` - a
platform package is always published before the package that references it. The
mapping of an npm release onto those packages is upstream's, not ours:

| upstream's release | packages a recipe publishes |
| --- | --- |
| one package that carries prebuilds for several platforms | the same package, with `prebuilds/linux-riscv64` added |
| one JS package plus one platform package per target (napi-rs) | the same two, the platform one for riscv64 |

So a published tarball is always **upstream's release plus the riscv64 increment**,
never a rebuilt tree: an x64 consumer that installs from a mirror carrying these
recipes gets exactly what npmjs.org would have served.

### 6.1 Where the tarball starts (`base.kind`)

* `source-tree` (default) - `dir/` in the build tree. Used when the build produced
  the package that gets published (a generated manifest, a platform package, or a
  wrapper that the fetch step staged from the upstream tarball).
* `upstream-tarball` - upstream's published tarball, downloaded **inside the publish
  step**, verified against `base.integrity`, unpacked, and then the `overlay` paths
  are copied into it. `allow_overwrite: false` (the default) makes the copy refuse to
  replace an existing file, so an overlay can only add. This is how a package whose
  release artifacts are built in upstream's CI (bufferutil, utf-8-validate) is
  republished without rebuilding the other platforms: the recipe never had them in
  the first place, and a source tree cannot reproduce them.

An `overlay` entry names the path **inside** the published package, and the build has
to leave the file at that path in the build tree (§3). When the two differ - the
artifact is staged under `out/` because that is where this recipe keeps its output,
while the package needs it at its root - the entry is `staged-path:published-path`:

```yaml
overlay:
  - out/bun/install.js:install.js    # the build staged it; upstream's tarball wants it
                                     # at install.js, next to upstream's own one
```

The publish step also looks for the plain form under the entry's own `dir`, because a
wrapper is usually staged as a package-shaped directory and a recipe names its files that
way (`dir: out/tlon-skill`, `overlay: [bin/tlon.js]` resolves to
`src/out/tlon-skill/bin/tlon.js`). The order is: the tree root (`src/<entry>`), then
`src/<dir>/<entry>`; the `staged:published` form skips both and is taken literally. A
file found in neither place fails the step, which names both candidates.

Downloading the base inside the publish step, rather than in `fetch`, is deliberate:
the publish side never influences the build key (§9), so a recipe can switch its
publish shape - or fix its integrity hash - without invalidating every cached build.

### 6.2 The manifest (`manifest_shape`)

| shape | behaviour |
| --- | --- |
| `upstream` | the manifest that came with the package is kept field for field; only `optionalDependencies` (merged, see below), the `manifest_append` fields and `publishConfig.registry` are written, and a `publishConfig.provenance` is dropped (see below) |
| `generated` | created when missing, updated when present: `name`/`version` come from `.stat`, and `os`/`cpu`/`libc`/`main`/`engines` are written when declared |
| `template` | `templates/package.json` with `{{name}} {{version}} {{registry}} {{os}} {{cpu}} {{libc}} {{main}}` substituted; a leftover placeholder is an error |

`manifest_shape: upstream` is what makes a republished package indistinguishable from
upstream's, and the recipes assert it after publishing (`tests/verify_published.py`,
§10). `template` is for platform packages, whose manifests upstream generates with
napi at release time: the template mirrors upstream's own platform manifest field for
field (`files`, `engines`, `repository.directory`, `bugs`, `publishConfig.access`,
`os`, `cpu`, `libc`), so the riscv64 package differs from the x64 one only where the
architecture differs.

`optionalDependencies` are merged additively and **idempotently**: every platform
upstream lists survives, nothing but the packages this recipe publishes is added, and
running the publish step twice produces the same manifest. "The count must grow" was
wrong - a recipe that publishes out of its own build tree writes the entry into that
manifest, so the second run would have refused a no-op.

`manifest_append` extends the platform-restriction arrays of an upstream manifest
(`cpu`, `os`, `libc`, and nothing else - a field with one right value belongs in a
template). It is the narrow answer to a specific failure: a wrapper that ships its
payload as an optional dependency but never declares the CPU it supports is rejected by
npm before the payload is even resolved. `@opencode/cli` carries no `cpu` field, so
`npm install` on riscv64 stops with `EBADPLATFORM: wanted x64, arm64` and the riscv64
payload is never considered; adding `cpu: [riscv64]` is the whole fix. The union is
additive (upstream's values survive), idempotent (a second run adds nothing), refused
on any shape but `upstream`, and read back after the write - a manifest that claims a
CPU it does not list is exactly the silent divergence this repository exists to prevent.

```yaml
npm_publish:
  - role: main
    name: "@opencode/cli"
    manifest_shape: upstream
    manifest_append:
      cpu: [riscv64]
```

`publishConfig.registry` in the manifest is realigned to the recipe's registry: npm
gives `publishConfig` precedence over `--registry`, so an upstream manifest pinning
npmjs.org would send the tarball somewhere the recipe never asked for. With
`upstream` the realignment is the only edit a republished package carries, and it is
recorded in the log.

`publishConfig.provenance` is removed, whatever the shape. A provenance statement says
that upstream's CI built this tarball from its repository, which a republish cannot
claim, and npm lets `publishConfig` win over `--provenance=false`: left in place (as
`@swc/core` ships it), npm tries to mint an attestation and the publish fails. The
removal is logged like the registry realignment.

### 6.3 Visibility, replacement and what green means

1. visibility: the publish runs with `--loglevel http` and its output is streamed
   (`| tee`) instead of captured, because a captured npm looks frozen in CI logs
   until it exits - a slow upload then reads as "publish hangs" with no evidence.
   The streamed text is still classified in (2).
2. `npm publish` runs with `--force`. npm >= 11 refuses client-side, before sending
   anything, to publish a version the registry already knows ("You cannot publish
   over the previously published versions"); a mirror carrying upstream's release
   always answers that way, and refusing to replace is the wrong rule here, because
   the tarball being published *is* that release plus the riscv64 increment. With
   `--force` the registry decides, which is the only party that can.
3. **the step is green only if the registry serves these exact bytes.** After the
   upload (accepted or refused) the step recomputes the digest of what npm would
   upload (`npm pack --dry-run --json`) and asks the registry what it serves
   (`npm view <name>@<version> --json`, which uses `preferOnline` so it cannot answer
   from a pre-publish cache). A match, plus a version that references the recipe's
   platform packages, is "already published: identical artifact, nothing to do" -
   the truth of a re-run. A different digest is a hard failure naming both.
   This is the check that was missing: a refusal used to be logged as
   "already published" and the step stayed green while the mirror went on serving
   upstream's `rolldown@1.3.3` without `@rolldown/binding-linux-riscv64-gnu` -
   a green build that delivered no riscv64 support (witnessed in the fork's L3 run).
   A registry lookup is still never used to *decide whether to publish*: a registry
   that proxies or groups another one serves upstream versions of the same name, so
   such a lookup reports our own package as published and the publish silently never
   happens (witnessed with verdaccio and `bufferutil@4.2.0`).

   What "serves these bytes" is established *from* matters, because registries
   answer in three different ways, and the check has to read all three:

   | what the served document carries | how the check answers |
   | --- | --- |
   | `dist.integrity` (npmjs, verdaccio, GitHub Packages) | compare the sha512 |
   | only `dist.shasum` (older hosted repositories) | compare the sha1 |
   | only `dist.tarball` (the private registry this repository rehearses against) | download it and compare the bytes |

   Two implementation notes, both paid for by a red run:

   * `npm view --json` prints an **object** up to npm 11 and a one-element **list**
     from npm 12. Reading the list as a manifest leaves every `dist` lookup empty,
     which once reported a delivered package as "the registry serves something else"
     - absence of a field must never be read as a mismatch.
   * the tarball download authenticates the way npm does: the credential is looked
     up in the generated `.npmrc` by longest matching nerf-dart (scheme dropped, last
     path segment dropped), because a registry that publishes no digest still
     requires auth to read the tarball.

   An unverifiable answer is its own state, not a verdict: after an accepted upload
   it is a **warning** (the package is there; the registry simply publishes no digest
   and/or the tarball cannot be read), while after a refusal it is a **failure**
   (nothing at all shows our bytes are what a consumer would get), which is the case
   the check exists for. `PUBLISH_VERIFY=digest` skips the download for a route too
   slow to read packages back (the answer then says so instead of pretending),
   and `PUBLISH_VERIFY_MAX_BYTES` (default 64 MB) caps what it will download.
4. credentials: `token_env` names an environment variable; when it is set, a line
   keyed by the **full registry URL** (path included, npm looks credentials up by the
   URL it talks to) is written to a throwaway `.npmrc`. The registry URL is
   normalized to end with `/` first: npm computes the credential key with
   `new URL(".", registryUrl)`, so a URL without the slash loses its last path
   segment (`.../repository/npm-local` → key `//host/repository/`) and the publish
   pre-flight refuses with `ENEEDAUTH` without sending a request:
   `//<host>/<path>/:_authToken=${TOKEN_ENV}` for `auth: token` (the default), or
   `//<host>/<path>/:_auth=${TOKEN_ENV}` for `auth: basic`, which is what a registry
   answering `WWW-Authenticate: Basic` expects (the value is base64 `user:password`).
5. `npm publish <absolute dir> --registry <registry> --access public --force --ignore-scripts`.

### 6.4 How long the upload may take

npm's `fetch-timeout` is not a per-read idle timeout: `minipass-fetch` starts one timer
when the socket is assigned, covering **the upload and the answer together**, and
npm 9, 11 and 12 behave identically here (verified by publishing the same 9.3 MB
binding to the same throttled registry with each: abort at the timeout, success above
it, same error text). The default is 300 s, so for a package carrying a native binding
the default is a *cap on the route's speed*: 9.3 MB becomes 12.2 MB of base64 JSON, and
anything slower than ~40 kB/s cannot fit inside 300 s.

What that looks like when it bites (witnessed in the fork's L3 run, npm 12, binding):

```
npm http fetch PUT ... attempt 1 failed with FETCH_ERROR     (aborted mid-body)
npm http fetch PUT ... attempt 2 failed with FETCH_ERROR
npm http fetch PUT ... attempt 3 failed with FETCH_ERROR
npm error network timeout at: https://<registry>/@rolldown%2fbinding-linux-riscv64-gnu
```

Three attempts, ~12 MB re-uploaded each time, and the registry logs nothing - a
buffering proxy in front of it never passes on a request that was never finished, which
is why the private registry's own log looked empty.

So the step derives the budget from the packed size before publishing
(`manifest.mjs --plan`, below) and passes it explicitly:

| packed size | fetch timeout | `--fetch-retries` |
| --- | --- | --- |
| < 4 MiB | 300 s + (size × 1.4 / 16 kB/s) | npm's default (2) |
| >= 4 MiB | same formula, capped at 1 h | 1 (a retry re-uploads megabytes) |

Both numbers are logged (`upload 9128369 bytes, fetch timeout 1099000ms`) so a slow
route is visible instead of invisible, and `PUBLISH_FETCH_TIMEOUT` (milliseconds)
overrides the formula for an operator who knows the route.

`scripts/publish_manifest.mjs` is the one helper the publish step calls, so the shell
never builds JSON by hand (one apostrophe in an embedded literal used to break the step
outright). Each mode prints shell assignments, JSON, or a verdict:

| mode | what it does |
| --- | --- |
| `--shell <spec>` | `P_*` assignments the step `eval`s: name, version, registry, kind, base, overlay, platform fields |
| `--verify-integrity <spec> <tarball>` | sha512 of the base tarball against `base.integrity` |
| `--prepare <spec> <dir>` | writes `<dir>/package.json` (and `README.md`) for the kind and manifest shape, merging rather than replacing |
| `--plan <spec> <dir>` | `P_PACKED_BYTES`, `P_FETCH_TIMEOUT`, `P_FETCH_RETRIES`: what the upload will cost |
| `--assert-served <spec> <dir> [--accepted]` | the verdict about what the registry serves (3 above) |

`name` is identity: publishing a package whose manifest is named differently is refused
rather than published under a second name - a rename ships "another package", not an
update, and the original name's consumers get no riscv64 support.

Large packages need a registry that accepts them: verdaccio's default
`max_body_size` is 10 MB, so an L2 rehearsal of a package carrying a native binding
needs a raised limit. `tests/l2_publish.py` sets `max_body_size: 256mb`, the same limit the
real registry runs with, so the rehearsal and production agree about what is too big. For
scale: the largest package this repository publishes is the opencode riscv64 payload at
99.9 MB, and a 100 MB limit would have left it 50 KB of headroom.

### 6.5 The dry run: a pull request assembles, only a merge uploads

The publish step has two halves - assembling the package (base tarball and its
integrity, overlay sources, manifest, packed size) and handing it to a registry. The
first half is what a recipe can get wrong, and it used to be exercised only by the one
run that is allowed to publish: after the merge. Every other run now runs the step with
`PUBLISH_DRY_RUN=1` (§8, the action's `publish (dry run)` step), which stops after the
assembly and logs `dry run: <name>@<version> assembled (N bytes), nothing uploaded`. A
missing overlay source, a stale `base.integrity` or a manifest the recipe cannot shape
therefore fails in review. Nothing is uploaded and no publish report is written - the
report states what a registry serves, and a dry run has asked none anything.

A recipe that builds two ABIs publishes one package per ABI from that one step, while a
build job holds only the artifacts of the ABI it built (the merged tree exists only in
the publish job, §7). The rendered step therefore records which ABI it is running for,
and a dry run skips the package that belongs to the *other* ABI, saying so
(`skip: … is the musl package, this job built glibc`). Every ABI's package is still
assembled - and checked - by the job that built it, and a real publish never skips:
there the tree holds both halves, and a missing directory is a failure.

### 6.6 One platform, one wrapper: `optional_dependencies_replace`

A wrapper's `optionalDependencies` is how npm pulls the platform package for the host it
is installing on. By default the publish step **merges**: the entry named in `.stat` is
added to upstream's list, so a package that keeps servers for other platforms keeps
working (rolldown's wrapper still lists every target upstream builds). With

```yaml
optional_dependencies_replace: true
optional_dependencies:
  - "@tloncorp/tlon-skill-linux-riscv64"
```

the published manifest lists **only** what this recipe publishes. Use it when the
package's purpose here is exactly that one platform, which is the case for
`@tloncorp/tlon-skill`: upstream lists five platform packages, four of which can never
install on riscv64.

The reason is not tidiness. npm records every optional dependency it cannot install as a
*failed optional dependency*, and npm 9 then creates **no** `node_modules/.bin` links for
the consumer at all - the installed `@tloncorp/tlon-skill` came up without `.bin/tlon`,
which is the entry point the hardware check runs. npm 10 fixed the link loss; publishing
only the package this registry serves avoids the failure on every npm.

### 6.7 Republishing an upstream wrapper, and the lockfiles of its consumers

Most packages in this repository are republished upstream wrappers: same name, same
version, with riscv64 platform packages added to `optionalDependencies` and
`publishConfig.registry` pointed here (`lightningcss`, `rolldown`, `@ff-labs/fff-bun`,
`@number0/iroh`, `@parcel/watcher`, `@opencode/pty`, `bun-pty`). That is deliberate and not
up for replacement: asking users to assemble a riscv64 dependency tree themselves is the
opposite of what this registry exists for.

The consequence is that the registry serves **the same name and version with different
bytes**, which every consumer lockfile contradicts. A lockfile records both a tarball URL
and an integrity digest; when the digest describes upstream's bytes, installing through a
group that answers with ours fails before anything is written:

```
error: Integrity check failed for tarball: lightningcss
error: failed to download lightningcss@1.33.0: IntegrityCheckFailed
```

Changing the URL alone is not a fix - the digest still describes the other tarball. A
consumer recipe that pins such a package must reshape the lockfile entry so **both fields
describe the same tarball**, which is what `packages/opencode/2.6.3/commands/patch` does
for `lightningcss`: it downloads this registry's tarball, records its sha512, and writes
url + integrity together.

And adding a platform package is not enough either, which is the part that is easy to miss:

| what changed | what installing gets you |
| --- | --- |
| the wrapper's manifest lists `lightningcss-linux-riscv64-gnu` | **nothing.** An optional dependency with no resolution in the lockfile is not installed; measured: the tree came out without any riscv64 binding |
| the lockfile gains a resolution for the platform package | installed when `os`/`cpu` match the host |

So the same consumer step also inserts the platform packages' resolutions: url, integrity,
and the host triple. `libc` **is** recorded here even though upstream's own entries omit it,
because without it the installer cannot tell `-gnu` from `-musl` and installs both (measured:
4 MB of dead weight per architecture, and a musl `.node` next to a glibc one).

The whole reshape is one shared step, `scripts/lock_patch.py`:

| subcommand | what it does |
| --- | --- |
| `record` | downloads the wrapper and its platform packages, records each one's sha512, and checks the specs before downloading (a version mismatch fails in milliseconds) |
| `apply` | rewrites the lockfile: url + integrity as a pair, `optionalDependencies` on the wrapper, a resolution per platform package. Idempotent |
| `verify` | the gate: every recorded entry present, every digest matching, every platform package listed and tagged. Non-zero exit on any disagreement |

A recipe writes the record in its fetch step and runs `apply` then `verify` in its patch
step (`packages/opencode/2.6.3/commands/{fetch,patch}`). `tests/test_lock_patch.py` pins the
three rules and also fails when a recipe rewrites `bun.lock` by hand instead of calling the
tool, so a contributor who has not met these failures cannot reintroduce them.

Three things only a real install teaches, each paid for once:

* **Record every republished package the consumer tree installs, not just the one that
  failed first.** opencode's build reported three integrity failures (`@opencode/pty`,
  `@parcel/watcher`, `bun-pty`) out of one `bun install`; if the recipe had recorded only
  the first, the next run would have failed on the second.
* **A scoped package's tarball keeps the scope out of the file name**
  (`<registry>/@opencode/pty-linux-riscv64-gnu/-/pty-linux-riscv64-gnu-0.6.1.tgz`), so a
  record built from the full name 404s.
* **bun does not fail on a lockfile it cannot parse.** It prints `Ignoring lockfile`,
  resolves from scratch, installs, and every integrity check silently passes - a run that
  proves nothing while looking green. So the build step greps the install log for
  `Ignoring lockfile`/`InvalidLockfile` and re-runs `verify` after the install, which is the
  only statement that the pinned resolutions survived (bun legitimately rewrites the file
  when the patch step adds a workspace dependency).

The mirror image of that rule applies to the recipe's **own** fetch of an upstream wrapper: a
digest pinned against upstream's bytes can only be checked against the registry that serves
those bytes. Fetching through the group works until the recipe publishes, and then fails -
the group answers with this project's republish:

```
ERROR: @opencode/cli@2.6.3 tarball digest mismatch
  expected 1cf3c0605b4059ea...
  actual   541aa0c9353fe7d0...
```

`lightningcss` and `rolldown` fetch their wrapper from `RUYI_NPM_BASELINE` for exactly this
reason; `tests/test_fetch_digests.py` makes it a rule for any recipe that verifies a digest,
and states the exception on the other side: a *payload* this project builds
(`@opencode/pty-linux-riscv64-gnu` and friends) must come from the group, since the baseline
registry never has it.

A resolution inserted anywhere but the lockfile's top-level `"packages"` map has the same
effect: a workspace `dependencies` map that merely looks like a sibling entry is not where
arrays are allowed.

Two rules follow, and they are what a new consumer recipe has to honour:

1. **never** edit only one field of a pinned entry - url and integrity are a pair;
2. when a republished wrapper gains a platform package that the consuming tree must
   actually load on riscv64, the lockfile needs that package's resolution as well as the
   wrapper's dependency list.

### 6.8 A payload binary has to survive being copied

Upstream launchers do not run the platform package's binary in place. `@opencode/cli`'s
`postinstall.mjs` resolves `@opencode/cli-linux-<arch>` by name suffix, **copies** (hardlinks,
falling back to a copy) its `bin/opencode` to the wrapper's `bin/opencode.exe`, and then runs
that copy with `--version`. If the copy fails to start, it falls back to installing the
platform package from the registry and finally throws `Failed to install OpenCode`.

That makes self-containment part of the payload contract, and it is easy to lose without
noticing locally, because running the binary *in its own package* exercises a different
`$ORIGIN`:

| build | `NEEDED` | payload | runs in place | runs after the wrapper copies it |
| --- | --- | --- | --- | --- |
| upstream `@opencode/cli-linux-x64@2.6.3` | libc, libm | `bin/` only, ICU linked statically | yes | yes |
| this repository's riscv64 build | + `libicui18n.so.74`, `libicuuc.so.74` | `bin/` + `lib/` | yes | **fails**: `$ORIGIN/../lib` became `<wrapper>/lib`, which does not exist |

The riscv64 bun port links ICU dynamically, so the fix cannot be in the binary's rpath alone:
the wrapper has to carry the libraries as well (`out/wrapper/lib`, staged by
`commands/build`), or its own `postinstall.mjs` would have to be patched - and the recipe's
invariant is that the published JavaScript is byte-for-byte upstream's.

Two gates keep this from recurring:

* `commands/build` stages `lib/` into both the payload and the wrapper;
* `commands/test` replays the install offline: a scratch `node_modules/@opencode/{cli,
  cli-linux-riscv64}`, the two manifest edits the publish step applies, `node
  postinstall.mjs`, then `bin/opencode.exe --version`. The physical check found this failure
  first (exit 13) while every local step was green, because nothing ran the binary from the
  path a user runs it from.

### 6.9 What a rebuilt package owes its user: attribution

A recipe that *republishes* upstream's bytes wholesale needs no notice - the tarball is
upstream's, and upstream's own LICENSE files are in it. A recipe that **rebuilds** does: the
user installs a name and version they recognise, and gets a binary compiled here, against a
different runtime and a different set of native libraries. Nothing inside the tarball says so.

opencode is the reference implementation (`packages/opencode/2.6.3/`):

| where | what | why there |
| --- | --- | --- |
| `NOTICE-riscv64.md` | prose: what each package is, how it was built, every component with version/license/source, what is deliberately **not** shipped, and where the sources are | the user sees it after `npm install`, next to the files it describes |
| `.stat` → `licenses:` | the same list as data (`name`, `version`, `license`, `source`, `build`) | answers "what is in this tarball, under what license" without reading prose, and `build` says which file each license attaches to |
| `commands/build` | copies the notice into the payload **and** the wrapper | npm packs only what is in the tree it is handed, so a notice that exists in the recipe directory and not in the artifact is not shipped at all |
| `tests/test_notices.py` | inventory ⇄ notice ⇄ manifest ⇄ build | the four cannot drift: a component added to the inventory must reach the notice, and the notice must be listed in the payload's `files` and copied by the build |

Two details are worth copying rather than reinventing:

* **state the gap explicitly.** The notice says the TUI is not shipped and why; that single
  sentence is what makes "this tarball carries no FFmpeg, Ghostty or Zig code" checkable
  instead of a claim.
* **say which parts are not reproducible here.** opencode's riscv64 bun is laid out from a
  pinned release archive of a third-party port (`packages/bun/1.4.5/.stat`), so the notice
  points at that release rather than implying this repository could rebuild that runtime.

### 6.10 An input that is not built here

Some inputs cannot be built by a recipe at all. opencode's browser app is one: it is a wasm32
crate orchestrated by a PowerShell script, so it needs an x64 host and no docker - the exact
inverse of every recipe in this repository. The riscv64 bun port (`packages/bun`) is another,
produced out of band and consumed by name and digest.

Such an input enters a recipe by a **file convention**, never an environment variable:

```
/w/webui/            the artifact itself
/w/web-bundle.json   its identity: the recipe version it belongs to, its source revision,
                     the tool versions that built it, and a digest per file
```

`commands/fetch` stages it into `out/work/`, verifying it first; `commands/build` verifies it
again before spending its compile time. Four rules make this work, and each of them exists
because the alternative fails silently:

| rule | why |
| --- | --- |
| the identity file lives **beside** the artifact, not inside it | a build input that is packed into the product (as this one is) would otherwise ship its own provenance to users, and be served from `/` |
| the digest list covers exactly what the product carries | a list that includes files the packer skips (`*.br`, `*.map`) fails on a rebuild that touched only a sidecar |
| the artifact's version is compared with the recipe's, and a mismatch **fails** | a bundle from another tag embeds cleanly and calls an API the binary does not have |
| the digest appears in the step's **own text** (a pinned constant), not in a run-time variable | `scripts/build_key.py` hashes the rendered step bodies, so the cache follows the pin without an extra `--extra` argument to forget |

The tool that produces such artifacts belongs in `scripts/` (here `build_webui.sh`), not in a
recipe, and it should read its pins from the tree rather than repeat them: the Rust channel
comes from `rust-toolchain.toml`, `wasm-bindgen`'s version from `Cargo.lock` - the same pair
the upstream build script itself rejects a mismatch on.

"From the tree" means from the **upstream source tree, which is not in this repository**. The
consequence is worth stating because it cost a CI round: a workflow step cannot read those
pins - they do not exist until the clone - so the pins *and the toolchain installation that
depends on them* have to live inside the driver, behind a flag (`--install-tools`). A step in
YAML that hard-codes an upstream path is a step that will fail on its first run.

When the artifact may legitimately be absent, that is a **switch in the recipe** with a
comment saying when it flips, plus a log line that states what the product cannot do without
it. "No artifact, no page, and nobody said so" is the state this pattern exists to prevent.

## 7. What the renderer generates

```bash
python3 scripts/render.py --pkg bufferutil --ver 4.2.0 --out-dir .rendered/action
python3 scripts/render.py --check-all          # every recipe, YAML validated
python3 scripts/render.py --pkg … --ver … --out .rendered/action/action.yml
```

`--out-dir` writes `action.yml` plus `steps/{fetch,patch,build,test,publish}.sh`.
Wrapping shell in YAML by hand is where quoting bugs live, so the scripts stay
separate files and the action only calls them.

Generated variables available in the template: `pkg.name`, `pkg.dirname`,
`pkg.full`, `pkg.version`, `pkg.ident`, `pkg.slug`, `pkg.artifact`,
`pkg.target`, `recipe.dir`, `src.dir`, `steps.dir`, `has.patches`, plus every
scalar from `.stat` flattened with dots (`upstream.repo`, `upstream.subdir`,
`npm_publish.0.registry`, …).

The action also exports `RECIPE_DIR` (`/w/<recipe.dir>` inside the build container)
to the steps. It is how recipe-local data reaches a step - `tests/riscv64-skip.txt`,
`tests/vitest.config.mjs`, `templates/package.json` - so a test step never has to
hard-code a path that only exists in this repository. The `fetch` and `test` steps get
it inside their containers, and the physical action gets it as an absolute path on the
runner; the publish step reads what it needs from the environment.

Two recipe-local files are conventions of this repository rather than upstream
artifacts, and both exist so one snippet can serve a whole package:
`tests/extra-<step>.sh` and `fetch.env` (§4, worked example in §14).

The toolchain adds its own variables, so a recipe never has to spell out where
the steps run:

The image pair is chosen by **(toolchain, ABI)**, not by toolchain alone: a glibc
toolchain cannot produce a musl binary, and the images are different images.

| Variable | native glibc | native musl | cross glibc | cross musl |
| --- | --- | --- | --- | --- |
| `job.toolchain`, `job.cross` | `native`, false | `native`, false | `cross`, true | `cross`, true |
| `target.variant`, `target.libc` | `glibc` | `musl` | `glibc` | `musl` |
| `build.platform` | `linux/riscv64` | `linux/riscv64` | `linux/amd64` | `linux/amd64` |
| `build.image` | `toolchain:riscv64` | `toolchain:musl` | `toolchain:cross` | `toolchain:cross-musl` |
| `build.dockerfile` | `docker/riscv64-toolchain.Dockerfile` | `docker/riscv64-musl.Dockerfile` | `docker/riscv64-cross.Dockerfile` | `docker/riscv64-cross.Dockerfile` |
| `test.platform`, `test.image` | `linux/riscv64`, `toolchain:riscv64` | `linux/riscv64`, `toolchain:musl` | `linux/riscv64`, `toolchain:riscv64` | `linux/riscv64`, `toolchain:musl` |
| `riscv.triple` | `riscv64gc-unknown-linux-gnu` | `riscv64gc-unknown-linux-gnu` | `…-gnu` (build step) | `…-musl` |

(`npm-riscv64/` is the image prefix; `RISCV_IMAGE` / `RISCV_TEST_IMAGE` override the
build and test image at run time, and `RISCV_MUSL_IMAGE` / `RISCV_MUSL_CROSS_IMAGE`
name the musl pair in `build.yml`.)

The **test image is the runtime of the ABI being built**, and the action asserts it
on the host before anything is built: it runs
`test -e /lib/ld-musl-riscv64.so.1 || test -e /etc/alpine-release` in the test image
and fails the job when the answer is not the variant. A musl binary tested in a glibc
container does not fail with a clear message - it fails inside the recipe, or passes
by accident. There is no "best effort" here (D43/V5).

Two images can therefore be involved in one job: `RISCV_IMAGE` is the build image
and `RISCV_TEST_IMAGE` the test image (unset ⇒ the same image). The cross image is
pulled only by the cross recipes that need it.

Every published image is single-platform, so pulls name the platform
(`docker pull --platform linux/riscv64`); without it the daemon asks for the host
platform and fails with `no matching manifest for linux/amd64`. The action does that
in its prepare step and `build.yml` before it, so a recipe never has to care.

Template features:

* `{{key}}` substitution, indentation aware: a multi-line value gets the current
  indentation prefixed to every continuation line, so block scalars stay valid;
* `{{#if key}} … {{/if}}` and `{{#unless key}} … {{/unless}}` blocks (nestable) so
  optional steps disappear instead of becoming empty `run:` blocks;
* an unresolved placeholder is an error, not an empty string.

`--steps-dir` overrides the workspace-relative directory written into the action,
so the same render can be written anywhere (that is how the golden fixtures stay
stable).

`--override key=value` (repeatable, dotted paths, list indices as numbers) patches
`.stat` at render time. It exists for local runs, e.g.
`--override npm_publish.0.registry=http://127.0.0.1:4873`; promoting a recipe to a
different registry never requires editing it.

Two dedicated flags cover the common fork cases:

* `--publish-scope cannedfish` rewrites the npm scope of every publish target (and
  of the `requires` references between them) to `@cannedfish/...`. GitHub Packages
  only accepts packages whose scope equals the repository owner.
* `--publish-registry URL` points every publish target at one registry.

The rendered action is validated before it is written: YAML must parse,
`runs.using` must be `composite`, every step must have `shell` and a non-empty
`run`, and the fetch/build/test/publish steps must all be present.

### Container user

Every step that touches the workspace runs its container as **the calling user**:

```bash
docker run --rm --platform linux/riscv64 \
  --user "${RISCV_DOCKER_USER:-$(id -u):$(id -g)}" \
  -e HOME=/w/.container-home -e npm_config_cache=/w/.container-home/.npm \
  ... -v "$GITHUB_WORKSPACE:/w" ...
```

Running as root leaves root-owned files in the workspace, and the publish step - which
runs on the host, outside emulation - then has to write a manifest it does not own. On
a GitHub runner the step user is `runner`, so the mismatch surfaced as
`EACCES: permission denied, open 'src/package.json'`.

HOME and the npm cache point inside the workspace because the container user has no
writable home of its own. `RISCV_DOCKER_USER` overrides the mapping.

### Quoting

`@` is a YAML reserved indicator character. Any template scalar that *starts*
with a variable must be quoted:

```yaml
name: "build {{pkg.ident}} (riscv64)"     # correct
name: build {{pkg.ident}}                 # parses as a tag, fails
```

The renderer catches this by parsing its own output.

## 8. Change detection

`scripts/detect_targets.py` decides what to build, from environment variables so
the same script serves both triggers:

| change | selection |
| --- | --- |
| `packages/<pkg>/<ver>/**` | that version, always built |
| `packages/<pkg>/common/**` | every version of that package |
| a **global build input** (`.github/templates/**`, `scripts/**`) | every recipe is a *candidate*, then narrowed by comparing build cache keys with the base commit |
| `docker/**` | every recipe (the image digest is only known after the image is rebuilt) |
| anything else | nothing |

Pull requests use a three-dot diff against the merge base, pushes a two-dot diff;
an all-zero `before` (new branch, force push) rebuilds everything. A selected
version directory without `.stat` fails the run before any build starts.

The narrowing matters because a global input can change the *action* without changing
a single executed command - adding an input, an `if:` guard or a comment. The artifact
cannot differ then, so the recipe is not rebuilt. Narrowing reuses the cache key
(`narrow_by_build_inputs`), so "changed" means exactly what the cache means by it. It
compares the base commit's own `scripts/build_key.py` when that revision shipped one
(a renderer change then shows up as changed commands); if it did not, the current tool
renders the base tree instead. Whenever the comparison is impossible - no base commit,
unreadable recipe, unusable checkout - every candidate is kept.

`scripts/**` also keeps the renderer self-check (`--check-all`) running, plus the
`check_mirrors` lint (§13).

Detection works per **recipe**; the matrix then expands to one entry per declared ABI
(§2 `variants`). A recipe is kept when any of its ABIs drifted, and then every variant is
rebuilt - the build steps are shared, so the narrowing is not split per ABI (D43/V8).

### 8.1 Publishing is its own job

A published package is one package: `bufferutil@4.2.0` carries the glibc prebuild and the
musl prebuild in one tarball, and rolldown's wrapper lists both platform packages. Two
variant jobs each hold half of that, so delivery happens in a separate job that runs
after every variant of a recipe, collects each variant's build tree, and publishes once
(D43/A1):

```
detect → build (pkg@ver [glibc])  ↘
       → build (pkg@ver [musl])   → publish (pkg@ver)  → one action run, one registry write
```

Both of those are matrices, so recipes are independent of each other within a run. Where a
recipe cannot be - `packages/opencode` needs the six payload recipes published first (§3.1) -
the dependency is satisfied by a second run: `workflow_dispatch` with `packages=` naming the
consumer. Change detection legitimately sees nothing to do on that run (the commit is the
same one), and refusing to build is the right answer for every other recipe, so the operator
names what to build rather than asking the pipeline to guess an order it does not model.

* the build job never publishes; it uploads its artifact *and* its tree, cache hit or not
  (the publish job needs this run's copy);
* the publish job matches the trees by prefix (`<pkg>-<ver>-riscv64-<variant>-tree-*`),
  because the full names carry a build key that includes the image id, which the publish
  job does not have. The ABI segment is part of every tree name (§9.1), so a pattern
  without it matches nothing at all - the shape of a publish job that fails right after
  six green build jobs;
* before publishing it runs `scripts/assert_variants.py`, which checks that the assembled
  tree matches what `.stat` declares - one glob per variant, each matching at least one
  file. A job that arrived with an empty glob is green everywhere else, and the package
  it would publish is silently missing half its support;
* the publish-only action skips resolving and pulling images: nothing runs in a container.

A `publish`-mode target (§9.1) is restored and re-packed in the build job and delivered
from there; it is not built or tested again.

## 9. Build cache

Rebuilding the same recipe with the same inputs produces the same bytes, so a
finished workspace tree is cached as an artifact and restored instead of rebuilt.

Key (`scripts/build_key.py`) - the *rendered* commands that produce the artifact:

* the rendered `run:` blocks of the fetch, patch and build steps (image, mounts,
  working directory, environment, flags),
* the rendered `steps/{fetch,patch,build}.sh` bodies (fetch and patch are generated
  from the template and the `.stat`; build is the recipe snippet),
* the patch files, which the patch step reads from the repository at run time,
* the resolved container image id,
* anything passed with `--extra`.

Hashing the rendered commands rather than the source files makes the key precise in
both directions: a renderer or template change that alters the generated commands
changes the key (no separate input needed), while an edit that only touches an input,
an `if:` guard, a comment, the `test` snippet, the `publish` snippet or a publish-only
`.stat` field leaves it alone - the artifact cannot differ.

Nothing else can influence the output, so a hit cannot be stale: no diff against the
source branch is needed, and the same key is produced by a pull request and by the
merge commit that follows it.

Cache unit is the **tree**, not just the artifact: publish needs the source tree and
the test needs `node_modules` to resolve the prebuild like a consumer would. `.git` is
excluded. Artifact name: `<slug>-<ver>-riscv64-<variant>-tree-<key>` - the ABI is in the
name because one build job produces one ABI, so the set of trees *is* the set of
variants (e.g. `bufferutil-4.2.0-riscv64-glibc-tree-77f1d80d3571` and its musl twin),
retention 90 days.

On a hit the action receives `reuse: true`, which skips fetch, patch and build. The
**test step still runs** - a restored artifact is validated like a fresh one - and
publish runs normally. Any failed lookup (no artifact, expired, API error) falls back
to a full build.

### 9.1 The publish key, and targets that only deliver

The build key deliberately ignores the publish side, which leaves a hole: fixing the
publish step changed nothing, so nothing ran, and the fix stayed undelivered (witnessed:
a fork run reported "build inputs unchanged" for every recipe while the package the
registry served was still the wrong one). A second key answers the other question -
**does this tree have to be delivered again?**

`scripts/build_key.py --publish-key` hashes:

* the rendered `run:` block of the `publish` step,
* the rendered `steps/publish.sh` body (which embeds the resolved publish specs, so the
  registry, the platform packages and the manifest template are all covered),
* `scripts/publish_manifest.mjs`, copied into the steps verbatim.

The detector compares both keys against the base commit and labels each target:

| build key | publish key | mode | what the run does |
| --- | --- | --- | --- |
| changed | either | `build` | fetch, patch, build, test, publish |
| unchanged | changed | `publish` | restore the cached tree, publish only |
| unchanged | unchanged | - | skip |

`publish` targets exist only where publishing is allowed (a push to `main`, or an
explicit `workflow_dispatch` with `republish: true`); a pull request that only touches
the publish side has nothing to deliver and builds nothing. `workflow_dispatch` with
`republish: true` makes *every* recipe a `publish` target - the lever for rolling out a
delivery fix without touching a recipe.

The publish job runs the action with `publish_only: true` for those targets: fetch,
patch, build and test are skipped, and a guard step fails before publishing when `reuse`
is not `true`, because delivering a tree that was never restored would ship an empty or
stale package. The
local runner reproduces both paths:

```bash
python3 tests/run_action_locally.py --pkg bufferutil --ver 4.2.0 \
  --publish --publish-only --reuse          # skips fetch/build/test, publishes
python3 tests/run_action_locally.py --pkg bufferutil --ver 4.2.0 \
  --publish --publish-only                  # fails in the guard, as it should
```

## 10. Verifying locally

| level | command | what it proves |
| --- | --- | --- |
| L0 | `python3 -m unittest discover -s tests` | renderer, layering, detection, generated YAML validity, golden snapshot (`tests/golden/`, refresh with `python3 tests/regen_golden.py`) |
| L1 | `python3 tests/run_action_locally.py --pkg bufferutil --ver 4.2.0` | the rendered action really fetches, builds and tests under riscv64 emulation |
| L0 | `python3 -m unittest tests.test_publish_plan` | the upload budget: size-derived timeout, retry reduction, cap and override |
| L2 | `python3 tests/l2_publish.py` | publish order, idempotency, manifest merge, identity, partial-failure re-entry against verdaccio (`DSH_L2_PORT=4874` when a leftover container holds the default port); the first publish is a real 201, so this also rehearses the served-bytes assertion |
| L2 (delivered) | `python3 tests/verify_published.py <pkg> <ver> [--shape …]` | the bytes a registry serves compared with upstream's: file by file, manifest field by field |
| L2 (hardware) | `python3 tests/rehearse_physical.py --pkg <pkg> --ver <ver> --registry <url> [--token-env-file <file>]` | the hardware path end to end: publish, install from a registry, digest check, execute - everything except the silicon (§12.6) |
| patches | `python3 scripts/check_patches.py [--network]` | `upstream/*.patch` are real diffs, declared, free of this repository's traces, and still apply |
| registry | `python3 scripts/check_registry_holes.py --package <name> [--verify]` | versions the registry serves without a `dist.integrity` (its fingerprint for a repacked tarball), the `dist-tags` that point at one (npm takes `latest` before it sorts versions, so this decides what a range install gets), and with `--verify` the files those copies are missing. Needs network; run it against the group when an install breaks on a missing file rather than a missing package. Exit status 1 means "something to repair in the registry" |

L1 and L2 need docker. L1 uses the toolchain images: `--image` (or `RISCV_IMAGE`)
is the build image and `--test-image` (or `RISCV_TEST_IMAGE`) the test image, so a
cross recipe is reproduced the way CI runs it - e.g.

```bash
RISCV_IMAGE=npm-riscv64/toolchain:cross \
RISCV_TEST_IMAGE=npm-riscv64/toolchain:riscv64 \
python3 tests/run_action_locally.py --pkg rolldown --ver 1.3.3
```

For the musl ABI: `--image npm-riscv64/toolchain:cross-musl` (or `:musl` for a native
recipe) with `--test-image npm-riscv64/toolchain:musl`, plus `--variant musl` so the
action is rendered for that ABI - it refuses a pair whose libc does not match.

Building `:cross-musl` is the only image build that reaches outside Debian and Rust: it
downloads the riscv64 musl cross toolchain from `musl.cc`, verifies its sha256 and
refuses to finish if the toolchain links glibc. `MUSL_CROSS_URL` / `MUSL_CROSS_SHA256`
are build args, so a runner that cannot reach that host needs

```bash
docker buildx build --platform linux/amd64 -f docker/riscv64-cross.Dockerfile \
    --build-arg MUSL_CROSS=1 \
    --build-arg MUSL_CROSS_URL=<a mirror of riscv64-linux-musl-cross.tgz> \
    --build-arg MUSL_CROSS_SHA256=<its sha256> \
    --tag <image>:cross-musl --push .
```

rather than an edit to the Dockerfile. curl's exit code 28 is "could not connect",
which is about the network path, not about a missing file.

It takes a local image when one exists and otherwise pulls it. In CI the image is published once
by the `toolchain-image` workflow and pulled per run - building it per run costs
minutes of emulated package installs and can silently succeed without producing a
local image. Set `RISCV_IMAGE` to override the image and `NPM_REGISTRY` to point
publishing at a local registry. L3 (real GitHub Actions) runs in a fork; there the
registry and its credential are the ones the `.stat` names, and `--override` (or the
`PUBLISH_REGISTRY` / `PUBLISH_SCOPE` variables) moves a build elsewhere without
touching the recipes.

## 11. Upstream increments

An **increment** is what publishing this recipe changes for a consumer, compared with
the release upstream published at the same version. Two questions that are often
mistaken for one are kept apart:

| question | answered by |
| --- | --- |
| what did we change? | `upstream/` patches (and, for artifacts that are not diffs, their provenance) |
| have we offered it upstream? | `pr_state` on each increment: `none`, `filed`, `merged`, `declined` |

Whether upstream would accept the change is not part of the definition. A recipe
records the change, and filing the PR is a separate, later decision - a change that is
never submitted upstream is still an increment, and the published support list says so.

There are three shapes, and only the first two are patches:

| shape | what changed | example | how it is recorded |
| --- | --- | --- | --- |
| `upstream-patch` | a file in upstream's **git repository** | bufferutil / utf-8-validate add a prebuild row to CI, rolldown adds a `napi.targets` entry and a release row, codex teaches its npm launcher and release script about riscv64, tlon-skill adds a platform entry to its loader and postinstall | `upstream/*.patch` against upstream paths |
| `wrapper-shim` | a file in upstream's **published tarball** that need not exist in the repository | bun's `install.js` would stop with "Unsupported platform"; the wrapper manifests gain the riscv64 platform package | `upstream/*.patch` against the tarball, based on `Upstream-Base-Tarball` |
| `fork-build` | nothing - the artifact comes from outside upstream | bun's binary is built by a fork's release (pinned by `sha256` in `source:`) | no patch; the provenance goes in the published `increments[].source` |

`upstream/<name>.patch` carries a short header, then a real unified diff generated
against a checkout of the pinned ref:

```
Upstream-PR: build a linux-riscv64 prebuild and ship it in the release tarballs
Upstream-Repo: https://github.com/websockets/bufferutil
Upstream-Base: v4.2.0 (d8aa572)
Upstream-Files: .github/workflows/ci.yml

Why: …
What: …
How: …
Note: …

diff --git a/.github/workflows/ci.yml b/.github/workflows/ci.yml
```

The patch is declared in `.stat: upstream_increments[]` with the files it touches and
the PR description, and `scripts/check_patches.py` (run by `--check-all`, and
`--check-patches` for the summary) enforces the boundary:

* a genuine diff: no `/dev/null` sides (no file deletions or creations), `a/` and `b/`
  prefixes intact, a real `diff --git` header per file;
* `touches` and the diff's file list are equal in both directions;
* nothing about this repository: no registry host, mirror, container file, `dsh`
  path or `render.py` mention - a patch that mentions those cannot be submitted;
* platform package names match the triple the recipe's naming convention derives
  (`riscv64gc-unknown-linux-gnu` → `-riscv64-gnu` for `platform_naming: napi`, the
  `-<tag>` version suffix for `upstream-tag`), and the increment actually adds that
  target;
* `--check-patches-network` runs `git apply --check` against the pinned ref, so a
  patch that no longer applies is caught before a pull request is opened. An increment
  based on `Upstream-Base-Tarball` is checked against the unpacked tarball instead
  (`-p2`, the archive's `package/` prefix); an increment with neither base is an error,
  never a silent skip.

`wrapper-shim` increments take a tarball base, because the file they change is produced
at upstream's release time:

```
Upstream-PR: install the riscv64 platform package instead of failing on it
Upstream-Repo: https://github.com/oven-sh/bun
Upstream-Base-Tarball: https://registry.npmjs.org/bun/-/bun-1.4.5.tgz
Upstream-Base-Integrity: sha512-SWOAncfh…
Upstream-Files: package/install.js, package/package.json
```

### 11.1 Build-time patches are derived, not duplicated

A change that alters what a consumer can do must be recorded as an increment, and if
the build also needs it, the `patch` step derives it from `upstream/` through
`.stat: applies_as` instead of keeping a second copy of the same change in `patches/`:

```yaml
upstream_increments:
  - patch: upstream/0001-riscv64-launcher.patch
    touches: [codex-cli/bin/codex.js, codex-cli/scripts/build_npm_package.py]
    applies_as:                       # upstream path -> where the build finds it
      codex-cli/bin/codex.js: out/wrapper/bin/codex.js
    pr: add a riscv64gc-unknown-linux-musl target to the npm platform table
    pr_state: none
```

The rendered `patch` step rewrites the `a/`/`b/` prefixes of a mapped increment and
applies it; a touched file with no mapping is a recipe error (the increment would
otherwise be half applied). `scripts/build_key.py` hashes the derived text, so editing
an increment still changes the build key.

`patches/` keeps one job: fixes this repository needs to build, which a consumer never
observes (`Build-Patch: build-only`). The two directories cannot drift into each other
because the split is now stated in the files themselves:

| header | meaning |
| --- | --- |
| `Build-Patch: build-only` | a build fix; it changes no behaviour a consumer sees |
| `Build-Patch: increment upstream/<name>.patch` | the build applies this increment; the named `upstream/` patch must exist and `applies_as` must cover every file the build patch touches |

`check_patches.py` refuses a `patches/` file without one, and refuses a build patch
that applies an increment the increment does not map (`applies_as`), because that copy
could drift from the one a reviewer reads.

An increment is applied *or not*: `applies_as` is what ties the build to it, and an
increment with no mapping is still an increment - the published support list is built
from these entries, so a recipe whose riscv64 support lives entirely in the published
package (`bufferutil`, `lightningcss`) records it without applying it. What is refused
is an increment with nothing to check it against: no git base, no tarball base, and not
a `fork-build` with a pinned `source:`.

What the rule cannot see is a build step that writes upstream files directly
(`commands/build` appending to a `Cargo.toml`, a `sed` over a fetched loader); those
belong in `patches/` or in `upstream/`, and the review checklist asks about them.

### 11.2 What the published support list shows

The list is built from `upstream_increments[]` and nothing else, one `increments` entry
per increment, in `npm.json` (`supportedSoftware.riscv64[]`) and as the same JSON in
`npm.md`'s `increments` column:

```json
"increments": [
  {"increment": "upstream-patch",
   "patch": "https://raw.githubusercontent.com/RuyiRepo/npm-riscv64/main/packages/@openai/codex/0.174.0/upstream/0001-riscv64-payload.patch",
   "files": ["codex-cli/bin/codex.js", "codex-cli/scripts/build_npm_package.py"],
   "pr": "none"},
  {"increment": "fork-build", "patch": null, "files": [], "pr": "none",
   "source": {"kind": "fork-release", "url": "https://github.com/fork/tool/releases/download/v1.0.0/tool.tar.gz", "sha256": "1b6c…"}}
]
```

* `patch` is always an **absolute** URL on the source repository's branch - never a
  path relative to the recipe, which would 404 for a page reader;
* an increment with no patch (`fork-build`) carries `source` (kind, url, sha256) and
  `"patch": null` with `"files": []`;
* a recipe with no increment publishes `"increments": []`, and the `-` a markdown cell
  may show is the renderer's, not a stored sentinel;
* the `npm.md` cell holds this same JSON as text (the array, not a hand-rendered list of
  links), so a parser reads either file into the same shape;
* `pr` is the state of the pull request that would carry the increment
  (`none`/`filed`/`merged`/`declined`), not the description: the support list answers
  "does upstream have it yet?", and the description lives in the patch header.

## 12. Hardware verification (`physical:`)

A package that builds and passes its tests inside a riscv64 container has still not
been installed by a real user on real silicon. The emulated container answers
"the recipe works"; this layer answers "the published package works where it is
going to be used": install what a consumer installs, from the registry a consumer
reads, and run the recipe's assertions on the machine it targets.

It is deliberately a **second, separate action**, not a sixth step of the build:

| | build action (`action.template.yml`) | hardware action (`physical.template.yml`) |
| --- | --- | --- |
| where | a riscv64 container (qemu) | a `riscv64` self-hosted runner, no container |
| what | fetch, patch, build, test, publish | install + verify, nothing else |
| when | on every push / pull request | after a successful build that published |
| question | does the recipe build? | does the *delivered* package work? |

Why it is not part of the build pipeline: the hardware runner is scarce, its results
must never gate a delivery, and the container already proves everything the build
can prove. Why it installs instead of reusing the build tree: a hardware run that
reads `src/` verifies bytes nobody can download.

### 12.1 What the renderer produces

`python3 scripts/render.py --pkg <name> --ver <version> --template .github/templates/physical.template.yml
--out-dir <dir>` writes one composite action with exactly one step, which runs
`steps/physical.sh`. That wrapper is generated (`scripts/physical_template.sh`) and
is where the environment work happens:

* the four scripts: `steps/install.sh` (generated, overridable by
  `commands/install`), `steps/verify.sh` (the recipe's `commands/verify`), plus the
  wrapper. There is no `fetch`, `patch`, `build`, `test` or `publish` script here,
  and a rendered action that grows one is a bug;
* `--check-all` checks both templates for every recipe that has one: the pipeline
  action always, the hardware action when `.stat` has `physical:`, and says
  `[SKIP]` for the rest instead of failing them. `--physical-registry <url>` rewrites
  `physical.registry`, so a fork verifies against its own group repository without
  editing a recipe.
* A recipe that declares `physical:` and has no `commands/verify` is a **failure**, not
  a skip, and it fails in the pull request: the recipe promised a hardware check, so
  quietly dropping it would deliver a package nobody verified. `physical.template.yml`
  cannot be rendered for such a recipe by construction, which is why the check does not
  wait for the publish job to say so.
* The publish job renders the hardware action only when the recipe claims it -
  `scripts/physical_claim.py` answers once, with three exit codes: `0` claim the
  template can honour (render), `1` no `physical:` section (render nothing, schedule
  nothing), `2` a claim with a hole in it (fail).

### 12.2 The install step

Installing is the assertion here: npm's own resolution has to succeed, so a broken
`optionalDependencies` entry (how a platform package is picked) fails the run even
when the postinstall happens to pass. The step:

1. reads the tarball npm would serve for `<name>@<version>` from `physical.registry`
   (`npm pack --json`), and reads that answer in **both** shapes - an array (npm <=
   10) and an object keyed by package name (npm >= 11). Reading one shape leaves
   `filename` empty, which reads as "the registry has nothing", which is the D39
   mistake in a new place;
2. hashes the tarball it got (sha512 SRI, no network, no extra tooling) and compares
   it with the digest the build's publish report recorded. Different bytes are a
   failure naming both digests - not a retry, and not a fallback;
3. writes the digest it installed into the report, so the evidence is the report and
   not a log line;
4. installs into a temporary consumer project (`npm install <tgz> --no-audit
   --no-fund`), and refuses to continue when the installed manifest is not the
   version asked for.

The **fallback tarball** exists for exactly one situation: the publish report says
`served: unverified` - the registry accepted the upload and serves nothing
checkable - so the bytes cannot be confirmed by reading them back. Then the build
keeps the tarball it uploaded, and the hardware run installs that file, comparing it
against the same recorded digest. It is not a way around a network problem: with a
digest in hand and a registry that cannot be read, the run reports a **registry**
failure and stops, because a machine that cannot download is not evidence about the
artifact.

### 12.3 The verify step

`commands/verify` is a plain shell snippet, and the verdict it reaches is the only
thing that makes the run green. The contract it gets from the wrapper:

| variable | what it is |
| --- | --- |
| `PHYSICAL_WORK` | the run's temporary directory (the consumer project is `$PHYSICAL_WORK/consumer`) |
| `PHYSICAL_CONSUMER` | that consumer project |
| `PHYSICAL_REGISTRY` | the read registry |
| `PHYSICAL_SOURCE` | `registry` or `tarball` |
| `PHYSICAL_TARBALL` | the fallback tarball, when one was used |
| `PHYSICAL_EXPECTED_INTEGRITY` | the digest the pipeline published |
| `PHYSICAL_VARIANTS` | the ABIs this recipe asks a hardware run to verify (`physical.variants`, default: all declared) |
| `PHYSICAL_UNVERIFIED_VARIANTS` | the declared ABIs that this run will **not** verify, because no runner for their C library is involved |

and the collectors it writes with, which are exported functions:

* `physical_fact <key> <value>` - one machine-readable fact (`binding`, `tarball`, …);
  repeated keys keep the last value;
* `physical_check <name> <result> <detail>` - one assertion, `ok`/`error`/`unknown`;
* `physical_elf <path>` - asserts the file is a RISC-V ELF object. `file` answers
  precisely; when `file` is not installed the ELF header is read instead (`e_machine
  243`) and the report carries `elf_check: elf-header(degraded)` plus a note, because
  a weaker check must not look like the same check.

### 12.3c When the runner's own node is the problem

Some failures are the machine's, not the artifact's, and the report has to say which.
The wrapper classifies a signalled npm as `environment` (§12.3a) but it cannot make a
broken runtime disappear - so a runner may declare node options for the whole
verification:

```bash
export PHYSICAL_NPM_NODE_OPTIONS=--jitless     # in the runner's environment
```

What that does, and why it is a knob rather than a retry: the value is exported as
`NODE_OPTIONS` before the install and verify steps run (every node and npm process
inherits it), recorded as the fact `npm_node_options`, written into the report, and
named on the verdict line (`verdict=ok … [node options: --jitless]`). Nothing is
retried, so a green line still means "this artifact was installed and executed once" -
it just does not claim the runner's JIT was involved.

Measured on the reference runner (2026-12-17) while chasing random crashes in npm:

| Run | With the JIT | With `--jitless` |
| --- | --- | --- |
| `npm pack`, 30 runs of two packages | 5 × SIGILL, 1 × SIGSEGV | 15/15 clean |
| plain-JS stress (JSON 200× on a 23 MB document, regex, string, zlib, crypto, workers) | all clean | all clean |

That shape - only a large JS program crashes, only with the JIT on, as SIGILL *and*
SIGSEGV - says the runtime, not a package. Use the knob to keep verifying artifacts
while the runtime is being fixed or replaced, and keep the crash evidence in the
runner's own issue rather than in these records.

### 12.3b One runner, one runtime

A hardware runner provides exactly one C library, so it can execute the ABI whose libc
it has and no other. With `variants: [glibc, musl]` in one package, a glibc box verifies
the glibc half; the musl half is **not verified there**, and the run says so:

* the wrapper reads the host's libc (`/lib/ld-musl-riscv64.so.1` presence) and fails as
  **`environment`** (10) when `physical.variants` asks for an ABI this machine cannot
  run. That is the runner's problem, not the artifact's, and the exit code says so;
* the report carries `variants.verified` and `variants.unverified`, and the log line
  reads `verdict=ok … for glibc (not verified: musl)`;
* what a run **can** assert about the other ABI without executing it - the file is
  present in the installed package and is a RISC-V object - belongs in
  `commands/verify` (`physical_elf`), and all three recipes here do exactly that.

Adding a musl hardware runner later is then a one-line change
(`physical.variants: [glibc, musl]`), not a redesign.

Exit codes are verdicts, and the report keeps them apart because they are different
news for different people:

| code | verdict | who has to act |
| --- | --- | --- |
| 0 | `ok` | nobody |
| 10 | `environment` | the runner: wrong architecture, node < 20, no disk, another run holding the lock |
| 11 | `registry` | the network or the credential, not the package |
| 12 | `digest` | the artifact: the bytes here are not the bytes published |
| 13 | `install` | the artifact: npm could not install it |
| 14 | `execute` | the artifact: it installed and does not work here |

### 12.3a The snippet contract

A `commands/install` or `commands/verify` runs under `bash` in its own shell, and the
wrapper hands it four helpers - the snippet never has to build JSON itself:

| helper | what it does |
| --- | --- |
| `physical_fact <key> <value>` | records a machine/artifact fact (`uname_m`, `model`, `isa`, `glibc`, `elf`, `binding`, `installed_integrity`, ...) |
| `physical_check <name> <result> <detail...>` | records one check: `ok`, `fail`, or `unknown` when this machine cannot decide |
| `physical_elf <path>` | asserts the file is a RISC-V object - `file` when installed, the ELF header (`e_machine` 243) otherwise, marked `elf-header(degraded)` |
| `log <message...>` | one `[physical]`-prefixed line, for a note the log should carry |

All four are exported (`export -f`), because the snippets run in their own shells: a
helper that calls another helper only works when both are exported, which is exactly
how an unexported `log` became `log: command not found` on the first hardware run.

### 12.4 Runner hygiene

The hardware runner is a long-lived container that other jobs use, and it is
configured by hand (no sudo in the step). So:

* every run works inside one `mktemp -d` directory with its own `HOME`,
  `npm_config_cache` and `npm_config_userconfig`, removed by a trap on every exit
  path - including failure. Nothing is installed globally, ever;
* a `flock` on `${PHYSICAL_LOCK:-$RUNNER_TEMP/physical-verify.lock}` plus
  `concurrency: physical-riscv` (with `cancel-in-progress: false`) keep two runs
  apart, and the workflow sweeps temporary directories older than six hours so a
  killed run cannot poison the next one;
* node >= 20 is a hard gate: verifying under a runtime a user does not run would
  produce a green light nobody can reproduce. The failure names the one-time install
  commands for the host instead of attempting them;
* `PHYSICAL_KEEP_WORK=true` keeps the directory for inspection (a deliberate
  debugging lever, never set by a workflow).

What the machine itself needs, and what a missing tool does to the report, is a
property of the wrapper, not of a recipe:

* `node` >= 20, `npm`, `bash` >= 4 and the usual coreutils are **hard requirements** -
  without them the wrapper reports the verdict `environment` and produces no
  verification; the run still writes a report, so "the machine is not ready" is
  distinguishable from "the artifact failed";
* `file` is **optional**: the ELF check falls back to the header (`elf-header(degraded)`)
  and the job summary names the packages checked that way;
* `flock` is **optional**: the workflow's `concurrency` group is the real lock.

`scripts/physical_preflight.sh` prints all of this for the machine in front of it, with
the install command for the distribution it detects; the workflow runs it as its first
step and adds its table to the run summary. It exits zero whatever it finds.

### 12.5 The report

`physical-report-<slug>.json` is written on **every** exit path, including
`environment`, and holds the verdict, the digests (expected and installed), the
binding the recipe found, what `file` said, the collected facts and checks, the
host (architecture, its C library, cpu model, ISA string, glibc version, node, npm),
and `variants.verified` / `variants.unverified` - which ABIs this run could execute and
which it could not (§12.3b). The workflow renders it
as a table in the job summary, uploads it as an artifact, and exits non-zero on
anything but `ok`/`skipped`. Nothing is written back into the repository: the report
is evidence, not state.

### 12.6 Rehearsing without hardware

Everything except the silicon can be rehearsed locally, and the rehearsal runs the
same wrapper the hardware runner runs:

```bash
python3 tests/rehearse_physical.py --pkg bufferutil --ver 4.2.0 \
    --registry http://127.0.0.1:4890 --token-env-file .dsh/tmp/token
```

It renders the publish action and publishes into the given registry, renders the
physical action, merges the publish report into a plan, and runs `steps/physical.sh`
inside the riscv64 image (`--network host`, workspace mounted at `/w`), then prints
the verdict and the checks. The image's npm 9.2.0 exercises the array-shaped
`npm pack --json`; npm 11/12 exercise the object shape.

What the rehearsal cannot show is what a first real run reports as `environment`:
node >= 20 availability, `file` and `flock` presence, the cpu model and ISA string,
and whether that box can reach the registry. `PHYSICAL_ALLOW_FOREIGN_ARCH=true` is
the only way to run the wrapper outside a riscv64 environment; it exists so the
rehearsal is possible, and a workflow never sets it.

## 13. npm registry wiring

A build touches npm for two different reasons, and they must not share an address
(`.dsh/plan.md` D43). `mirrors.yml` at the repository root says where each one points;
everything else - the templates, the recipes, the generated snippets - reads it from
there.

| Role | What it is | Where the value comes from |
| --- | --- | --- |
| **dependencies** | anything `npm install` resolves while fetching, building or testing | the generated `.npmrc` and the `RUYI_NPM_*` variables on every `docker run` |
| **baseline** | upstream's own published release our tarball is built on (`.stat base.url`, the generated `npm` route, rolldown's wrapper tarball) | `RUYI_NPM_BASELINE`, from `mirrors.yml`; never overridable by an environment variable |
| **publish** | where these packages are published | `.stat npm_publish[].registry`, which `check_mirrors.py` requires to equal `mirrors.yml` |

### 13.1 Why the baseline is not the group

This project publishes under upstream's own name and version (`bufferutil@4.2.0` is
upstream's `bufferutil@4.2.0` plus a riscv64 prebuild). A group repository aggregates
upstream *and* our repository, so in a group that name@version resolves to **our**
modified tarball - 174kB against upstream's 166kB for bufferutil, measured - and the
group answers `dist.integrity` with nothing at all. The generated npm route checks the
integrity the registry reports, so it would not fail: it would skip the check and
extract the wrong tree (measured 2026-11-25 and 2026-12-02; see
`.dsh/change-logs/组仓库依赖与多C库-2026-12-02.md`).

The escape hatch is one variable, for dependencies only:
`RUYI_MIRROR_NPM=https://registry.npmjs.org python3 scripts/render.py …`. It exists so a
rehearsal or a broken mirror can be worked around **visibly**; there is no automatic
fallback, because a fallback turns "the mirror is down" into "this build quietly used
the public registry".

### 13.2 What the rendered action carries

The `prepare toolchain` step writes `$GITHUB_WORKSPACE/.container-home/.npmrc` with the
dependency registry, and every container run gets:

| Variable | Value |
| --- | --- |
| `npm_config_registry` | the dependency registry (npm's own knob, so tools that read no file still follow) |
| `npm_config_userconfig` | `/w/.container-home/.npmrc` (the file above, in the container) |
| `RUYI_NPM_DEPENDENCIES` | the dependency registry |
| `RUYI_NPM_BASELINE` | the baseline registry |
| `RUYI_NPM_PUBLISH` | the publish registry - **test step only** |

`RUYI_NPM_PUBLISH` is deliberately absent from fetch, patch and build: where a package
is published cannot change the artifact, and the cache key hashes those three steps'
command text (`§9`). The test step has it because a recipe may render the manifest it
asserts on, and that manifest has to name the same registry the publish step will write.

When `mirrors.yml` declares `auth:` `token` or `basic` for the dependency registry, the
prepare step appends `<dart>:_authToken=${VAR}` (or `:_auth`) to the same `.npmrc`, with
npm expanding the variable itself - the shape `scripts/auth_function.sh` writes for
publishing, and a test keeps the two in agreement.

### 13.3 What a recipe may and may not do

* A snippet that installs a dependency uses `npm install` **without** `--registry`: the
  address is in the environment. A literal registry URL in `commands/{build,test,patch,
  install,verify}` is a lint failure.
* A snippet that fetches upstream's own tarball (a baseline) reads `RUYI_NPM_BASELINE`
  and refuses to run without it (`${VAR:?...}`), and **keeps a pinned
  `sha256sum`/`sha512sum` check**: the digest is the actual guarantee, and it is what
  makes a wrong registry loud instead of silent:

  ```bash
  BASELINE="${RUYI_NPM_BASELINE:?RUYI_NPM_BASELINE is not set}"
  curl -fsSLO "${BASELINE%/}/pkg/-/pkg-1.0.0.tgz"
  echo "<pinned sha512>  pkg-1.0.0.tgz" | sha512sum -c -
  ```

* A recipe that pins its own registry is allowed to name it in `.stat` (`npm.registry`),
  which is the one case where the generated route renders a literal address.
* Exceptions go in `.stat` with a reason, and a reason is mandatory:

  ```yaml
  mirrors:
    allow:
      - host: registry.npmjs.org
        reason: pins an upstream release the group does not carry
  ```

### 13.4 The two-sided check

`python3 scripts/check_mirrors.py` (run with the render self-check on every pull
request) judges a URL by its context, not by its host:

| Where | Rule |
| --- | --- |
| `commands/{build,test,patch,install,verify}` | no registry URL at all - use the injected address |
| `commands/fetch` | a baseline URL is allowed, must match the baseline registry, and must come with a `sha256sum`/`sha512sum` |
| `.stat` `npm.registry`, `npm_publish[].base.url` | must be the baseline registry |
| `.stat` `npm_publish[].registry` | must equal `mirrors.yml` `npm.publish` |
| `.github/templates/*.yml`, `scripts/*_template.sh` | placeholders (`{{mirror.npm.*}}`) only |
| hosts in `mirrors.yml out_of_scope` | ignored - cargo, rustup, apt, images and git stay on their upstreams |

Comments are not code: a snapshot whose registry mention is prose explaining this policy
passes. Only live lines are judged.

### 13.5 Rehearsing it without breaking anything

Two drills, because one run cannot show both halves (`workflow_dispatch` →
`mirror_drill`):

| Drill | Blocks | Expected result | What it proves |
| --- | --- | --- | --- |
| `dependencies` | the baseline host | green (run against a cached tree, so no fetch) | installs never needed the public registry |
| `baseline` | the dependency host | **red, loudly** | the baseline really comes from upstream |

`scripts/mirror_drill.py` turns the choice into `--add-host <host>:127.0.0.1` for every
container run, reading the host from `mirrors.yml`. A run without a drill passes no
extra flags at all.

## 14. Sharing one recipe across releases

`packages/rolldown` is the worked example: 1.3.3 and 1.4.0 build the same Rust
workspace, publish the same two packages, and differ in their pins and in what
1.4.0 additionally checks (vite). Copying the steps meant every fix landing twice, so
one copy lives in the common layer and the releases keep only their own data:

```
packages/rolldown/
  common/commands/{fetch,build,test,verify}    # the steps, version-free
  1.3.3/{.stat, fetch.env, upstream/, templates/, tests/}
  1.4.0/{.stat, fetch.env, upstream/, templates/, tests/, tests/extra-test.sh,
         tests/extra-verify.sh, tests/vite/}
```

What each mechanism carries, and why the split is where it is:

| The release differs in | Where it goes | How the shared step gets it |
| --- | --- | --- |
| a pinned value (wrapper digest) | `fetch.env` | sources it from `RECIPE_DIR`, fails if unset |
| a tag, an address, a filename | nowhere - derived | `version="$(basename "$RECIPE_DIR")"` |
| an extra test | `tests/extra-test.sh` | sourced when present |
| an extra hardware assertion | `tests/extra-verify.sh` | sourced when present |
| a compiler pin | nowhere - it is upstream's `rust-toolchain.toml` | the shared build reads it from the checkout and makes sure that channel has this target's std, installing the pin with `--target` when rustup says the target is missing (asking for the *version* is not enough: `rustup show active-toolchain` honours the pin file, so it always answers "already selected") |

Two consequences worth stating out loud, because they are the point:

* **A release cannot silently lose a check.** `tests/extra-test.sh` is sourced by name;
  if it is absent the shared step runs the shared checks, and the hardware report then
  says what was actually asserted - it does not inherit a green from a neighbouring
  release. `scripts/assert_coverage.py` (§7) still judges each version's tree.
* **The pins are part of the build key.** `fetch.env` is data, so the rendered fetch
  text does not show it; `scripts/build_key.py` hashes it (both layers) anyway, because a
  changed digest means different bytes are fetched (§9).
* **A shared snippet must stay version-free.** `tests/test_render.py::SharedLayerTests`
  pins that: the four snippets resolve from `common` for both releases, no release
  string appears in their *code* (comments may cite a measurement), every release has
  its own digest, and the 1.4.0 render calls the fragment rather than inlining it.

The alternative - one snippet per version with a diff - was rejected: the file-level
replace rule (§4) would make every shared fix a two-file edit, and the two copies
would drift exactly where a bug is easiest to miss.
