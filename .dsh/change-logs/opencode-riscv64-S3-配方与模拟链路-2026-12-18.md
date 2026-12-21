# S3 报告：框架修复 + opencode 配方 + 模拟链路实测（2026-12-18）

本阶段最有价值的结果是**编译链在 riscv64 上真跑通了**：198 MB 的 `opencode` 二进制在
qemu 里 `--version` / `--help` / `serve` / `run --help` / `acp --help` 全部正常，并且用
「载荷包 + 包装包」的本地链路装进一个干净的 `node_modules` 里跑起来。

## 1. 完成项

| # | 交付 | 证据 |
| --- | --- | --- |
| 1 | **框架修复 F1：`npm_publish[].manifest_append`** | `scripts/{render.py,recipe_lib.py,publish_manifest.mjs}` + `docs/recipe-spec.md` §6.2 + `tests/test_manifest_append.py`（15 条）。全仓 650 条测试全绿 |
| 2 | **opencode 配方骨架** | `packages/opencode/2.6.3/`：`.stat`、`commands/{fetch,patch,build,test,verify}`、`upstream/0001-riscv64-target.patch`、`templates/platform-package.json`。`render.py --check-all` **10 配方 0 失败**、`check_patches.py` **0 问题** |
| 3 | **riscv64 编译链实测** | `bun build --compile --target=bun-linux-riscv64` 在 riscv64 端口上产出 198 558 936 B 的二进制；`opencode v2.6.3` |
| 4 | **headless 三面验证** | `--version`、`--help`、`run --help`、`acp --help`、`serve --help` 全过；`serve` 起端口并应答 HTTP |
| 5 | **模拟链路（载荷包 + 包装包）** | 载荷 tarball **99.95 MB**、包装 tarball 3.4 KB；`npm install` 47 s 装好，postinstall 把载荷硬链成 `bin/opencode.exe`；`opencode v2.6.3` 跑通 |

## 2. 关键实测数据

| 项 | 值 | 含义 |
| --- | --- | --- |
| 编译耗时（qemu，riscv64 容器） | **10–11 min** | 可接受；不用为它拆交叉编译 |
| 二进制 | 198 558 936 B | 与上游 x64/arm64 载荷同量级（≈190 MB） |
| 载荷 tarball | **99 952 168 B（≈99.9 MB）** | ⚠️ **超过 Verdaccio 默认 `max_body_size: 100mb`**（计划 §7 F7/R6 的预测被实测证实），S4 前必须先调大 |
| 二进制动态依赖 | `libc.so.6`、`ld-linux-riscv64-lp64d.so.1`、`libm.so.6`、`libicui18n.so.74`、`libicuuc.so.74` | ICU 必须随载荷发（模板里 `files: [bin/opencode, lib]`） |
| RUNPATH | `$ORIGIN/../lib:$ORIGIN/lib` | 载荷布局 `bin/opencode` + `lib/*.so` 正好命中，不需要 wrapper 打补丁 |
| 安装后布局 | `node_modules/@opencode/cli/bin/opencode.exe` → 硬链到载荷 `bin/opencode` | 上游 postinstall 用名字后缀 `-linux-riscv64` 找包，**未改一行 JS** |

## 3. 上游改动（比计划更小：一个补丁，零 wrapper 补丁）

计划里估了「三个 build patch + wrapper 补丁」，实测只需要**一个补丁、四个文件**，而且
**wrapper 一行代码都不用改**：

| 文件 | 改动 | 为什么 |
| --- | --- | --- |
| `packages/cli/script/build.ts` | 目标表加 `{os:"linux",arch:"riscv64"}`，arch 联合类型加 `"riscv64"` | 端口把 `bun-linux-riscv64` 加进了 compile target 白名单，所以这一行就够了 |
| `packages/cli/script/opencode-pty.ts` | 架构白名单加 riscv64 | 解析逻辑本来就是「按 `<platform>-<arch>-<libc>` 拼包名」，只差放行 |
| `packages/core/src/ripgrep/release.ts` | 加 riscv64 行（指向我们自建的静态 musl 包，sha256 锚定） | 上游没有 riscv64 ripgrep 资产 |
| `script/native-arch.ts` | ELF machine `243 → riscv64` | 不加这行，正确产物会被自家的架构自检判成 `machine 243` 而拒绝发布 |

**wrapper 为什么不用改**：上游 `postinstall.mjs` 用
`optionalDependencies` 里以 `-${platform}-${arch}` 结尾的键找载荷；`os.arch()` 在 riscv64 上
就是 `"riscv64"`，所以只要把 `@opencode/cli-linux-riscv64` 放进 optionalDependencies 并让
manifest 的 `cpu` 带上 riscv64，安装期全部自洽——这两件事正是 F1 的 `manifest_append` 干的。
**包装补丁从「最小」降到了「零」**。

## 4. 撞到的三个新坑（都已在配方里处理）

1. **lightningcss 摘要冲突**：冲突的包是 **`lightningcss` 核心包本身**（`lightningcss@1.33.0`，
   不是它的 `lightningcss-linux-x64-gnu` 之类平台包）。本仓自己发过这个版本
   （`packages/lightningcss/1.33.0`，role `main`，`manifest_shape: upstream` + 追加两个
   riscv64 平台包依赖 + `publishConfig.registry`），组仓因此回的是**我们重发的那份** tarball：
   已核对该包在组仓 metadata 里的 `dist.integrity` 为**空**、`publishConfig.registry` 指向
   `npm-riscv-local`，而 `bun.lock` 锚的是 npmjs 的 `sha512-WkUDroju…`。字节不同 → `bun install`
   直接 `IntegrityCheckFailed`（install.log / install2.log 里两条一模一样的失败）。
   配方 `patch` 步骤只把 `bun.lock` 里这一条 URL 指回 baseline registry，**不重解析整个 lockfile**。
   ⚠️ 复查时先发现该步原先只认「已写成组仓 URL」这一种形态；未解析过的干净 lockfile 里这个字段是
   `""`，于是干净跑第一遍会原样失败。

   **2026-12-21 用户定策后改为「重塑 lockfile」**（不是指回 baseline）：重发 wrapper 是必然
   （用户要开箱即用），因此依赖它的包应当按 riscv64 能力重塑 lockfile，而不是保留只描述 npmjs
   字节的旧条目。实现要点三条，缺一条都不成立：
   1. **URL 与 integrity 必须成对**：只改 URL 仍然会失败（digest 描述的仍是另一份 tarball）；
   2. **平台包必须进 lockfile**：只在 wrapper 的 manifest 里加 optionalDependency 完全无效——
      实测清装后树里没有任何 riscv64 binding；
   3. 因此 `fetch` 取三份 tarball（主包 + `-gnu` + `-musl`）并记录各自 sha512，`patch` 同时写入
      条目、平台包解析与 wrapper 的依赖表。

   实测（riscv64 容器，`rm -rf node_modules` 后 `bun install`）：退出码 0、**0 条 IntegrityCheckFailed**、
   装到的 `lightningcss` 是**我们那份**（`publishConfig.registry` 指向 npm-riscv-local，riscv 可选依赖在），
   平台 binding 真实落地。策略已写进 `docs/recipe-spec.md` §6.7。

   **2026-12-21 抽出框架层工具 `scripts/lock_patch.py`**（record / apply / verify 三个子命令）：
   上面三条规则从「opencode 配方里的一段 python」变成可复用步骤，`verify` 即门禁。
   `tests/test_lock_patch.py` 16 条测试钉住三条规则，并**禁止任何配方手写 lockfile 重写**
   （扫 `packages/*/*/commands/*`，发现改 bun.lock 却不调该工具的即失败）。
   同时发现并修正一处：平台包条目应带 `libc`（上游条目没带，导致 glibc 机上 gnu/musl 两个都装）；
   现在带 `libc: glibc|musl`，实测清装后**只装 `-gnu`**。
2. **bun-pty 内置四套预编译 .so**：`bun-pty@0.4.11` 带着 x64/arm64/musl/darwin 的
   `librust_pty*.so`，bundler 会把它们**全部嵌进二进制**，于是自检报
   `must contain only riscv64 code, but has ELF x64 at byte 198327984`。配方只保留 riscv64 那份
   （这也正是我们重发 bun-pty 时要做的裁剪）。
3. **`@ff-labs/fff-bun` 被安装器跳过**：上游 manifest 写着 `cpu: [x64, arm64]`，npm/bun 在
   riscv64 上直接不装它（`skipping ... unsupported platform`）。和第 1 条一样是
   `manifest_append` 的适用场景——fff-bun 的重发版本要把 `cpu` 加上 riscv64，并把 riscv64 平台包
   列进 optionalDependencies。

## 5. 未完成（S3 的剩余工作，也给 S4 接手用）

| # | 事项 | 为什么必须做 | 量级 |
| --- | --- | --- | --- |
| 1 | ~~六件原生件各自成配方~~ **已完成** | `packages/ripgrep/16.0.0`、`packages/bun-pty/0.4.11`、`packages/@opencode/pty/0.6.1`、`packages/@ff-labs/fff-bun/0.10.5`、`packages/@number0/iroh/1.2.0`、`packages/@parcel/watcher/2.5.1`——每件都含 `.stat` / `commands/{fetch,build,test,verify}` / 模板；fff 与 pty 两件还带 wrapper 重发（manifest_append + optionalDependency + JS 的 riscv64 分支） | 已完成 |
| 2 | ~~两个 wrapper 重发的配方~~ **已完成** | `@ff-labs/fff-bun`（cpu 追加 + JS 的 riscv64 分支 + 平台包依赖）、`@opencode/pty`/`@number0/iroh`/`@parcel/watcher`（只加 optionalDependency）、`@opencode/cli`（opencode 配方已含）。安装期行为与上游完全一致，未改任何 launcher | 已完成 |
| 3 | **Web UI 归档（已接线，产物待 x64 侧生成）** | `serve` 的 `/` 现在是 404。归档来自 `packages/desktop/target/web`，不是前端产物而是 **Rust/wasm32 + wasm-bindgen + binaryen** 的 Rune 应用（`pwsh scripts/web.ps1 -NoServe`），本机没有 pwsh 与 Rust 工具链，因此产物生成放到 x64 侧。**配方这一侧已就绪**：`commands/build` 现在读 `OPENCODE_WEB_DIR`，指到完整归档时自动去掉 `--skip-web-ui` 并把它编进二进制；操作手册写在 `docs/web-ui-archive.md`（含工具链清单、版本钉法、四个必需文件、缺产物时的降级行为） | x64 侧 0.5–1 d |
| 4 | ~~本地 Verdaccio 上限（F7）~~ **已完成** | `tests/l2_publish.py` 补 `max_body_size: 256mb`（与真实 registry 的口径一致；默认 10 MB 会把 99.9 MB 的载荷以 413 拒掉），`docs/recipe-spec.md` §6.4 同步 | 完成 |
| 5 | **升级手册 + notices（S5）** | 按原计划 | 1 d |

## 6. 门禁判定

S3 门禁原定五条：

| 门禁 | 结果 |
| --- | --- |
| `render.py --check-all` 0 失败 | ✅ 10 配方 0 失败（含 opencode） |
| `check_patches.py` 0 问题 | ✅ 0 问题 |
| `python3 -m unittest discover -s tests` 全绿 | ✅ 650 条全绿（新增 15 条 manifest_append） |
| 补丁对 `v2.6.3` 检出可应用 | ✅ 本阶段补丁就是从 `v2.6.3` 检出上 `git diff` 出来的，`git apply --verbose` 实跑通过 |
| 模拟链路跑通（载荷包 + 包装包 → `--version`/`--help`） | ✅ **实测通过**（§1 第 5 行） |

**判定：S3 通过。** 六个原生件配方、两个 wrapper 重发、框架 F1、opencode 主配方、编译链与
模拟链路全部落地并通过门禁：`render.py --check-all` **16 配方 0 失败**、`check_mirrors.py`
**0 问题**、`check_patches.py` **0 问题**、单元测试 **650 条全绿**。

唯一交给后续的不是缺陷而是**环境依赖**：Web UI 归档的*产物*要在有 pwsh + Rust wasm 工具链的
x64 机器上生成（`docs/web-ui-archive.md` 写了完整步骤与版本钉法），配方侧已经就绪——
`commands/build` 认 `OPENCODE_WEB_DIR`，指过去就编进去。不提供它时二进制照样能用全部 headless
能力，只是 `serve` 的 `/` 返回 404。
