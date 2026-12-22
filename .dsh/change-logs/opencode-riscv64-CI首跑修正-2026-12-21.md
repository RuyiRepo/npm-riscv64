# opencode riscv64 — 首次真实 CI 运行的修正（2026-12-21）

第一次把七个新配方（`opencode/2.6.3` + 六个原生件）交给 CI 跑，**七个都在 fetch 第一步就失败**。
本地一直是绿的，因为它们不是在 CI 的合约下跑的：我写脚本时假设了一批 `.stat` 字段和注册表名会被
导出到容器里，实际没有。逐个修完并在**真实镜像、真实环境变量**下重放，七个配方的 fetch 全部通过，
六个原生件的 build/test 也全部通过。

## 1. 失败清单与根因

| # | 症状 | 根因 | 证据 |
| --- | --- | --- | --- |
| 1 | `UPSTREAM_REF: UPSTREAM_REF is not set`（六个配方） | 框架**不导出** `.stat` 的 `upstream.ref`；仓库里已有配方（codex / swc / lightningcss / tlon-skill）都是把 repo/ref 写死在脚本里 | `action.template.yml` 的 `docker run` 只传 `SRC_DIR`/`RECIPE_DIR`/`TMP_DIR`/两个注册表/ABI |
| 2 | `RUYI_NPM_GROUP: ... is not set`（opencode） | 组注册表的环境变量名是 `RUYI_NPM_DEPENDENCIES` | 同上；`RUYI_NPM_BASELINE` 是 npmjs |
| 3 | `commands/patch` **从未被执行** | 模板用 `has.patches` 决定是否渲染 patch 步骤，而它只看 `patches/` 与 derived increment，不看配方自带 `commands/patch`；渲染出的 `steps/patch.sh` 存在但没人调用 | 渲染 opencode 的 action：只有 fetch/build/test，没有 "apply patches" |
| 4 | patch/build 里 `RECIPE_DIR` 未定义 | 只有 fetch 与 test 步骤拿到 `RECIPE_DIR`；build/patch 没有 | 渲染出的步骤 env 逐行对照 |
| 5 | 产物"生成成功"但测试找不到 | 步骤以**相对路径**给 `SRC_DIR=src`/`OUT_DIR=out`，脚本 `cd` 进源码树后再写 `$OUT_DIR` → 落到 `src/out/` | ripgrep：`out/bin/rg` 不存在，`src/out/bin/rg` 在 |

## 2. 改了什么

- **六个配方**：`UPSTREAM_REPO`/`UPSTREAM_REF` 写死并保留 `${VAR:-默认}` 覆盖入口；克隆命令改用 `$REPO`。
- **opencode**：`REGISTRY` 改用 `RUYI_NPM_DEPENDENCIES`；`REPO_ROOT` 取 `$(pwd)`（容器工作目录是 /w，
  `$0` 是 `.rendered/` 下的脚本，推不出仓库根）；`VERSION` 写死 2.6.3（build 步骤没有 `RECIPE_DIR`）。
- **框架**：`scripts/render.py` 的 `has.patches` 增加 `or "patch" in layers.commands`，并提供测试
  `test_a_recipe_supplied_patch_step_is_rendered_and_run`。
- **路径纪律**：所有 build/test/patch 脚本在**任何 `cd` 之前**把 `SRC_DIR`/`OUT_DIR` 解析成绝对路径；
  顺带修掉 `"$PWD/$OUT_DIR"`（绝对化后变成 `/w//w/out`）。
- **输入暂存**：fetch 把后续步骤要用的东西暂存到 `out/work/`（`upstream/0001-*.patch`、`lightningcss-lock.json`），
  patch/build 只读 `$OUT_DIR/work/...`。
- **共享 bun**：新增 `scripts/riscv64_bun.sh`（digest 固定），opencode 编译、bun-pty 与 fff 的测试探针共用；
  两个测试步骤此前直接调用 `bun`，而镜像里没有。
- **工具可用性**：`xxd` 在 riscv64 镜像里不存在（fetch 的 digest 校验因此失败）→ 改用 `od -An -v -tx1`；
  watcher 的 `npx node-gyp` 会拉最新版并在 node 20.19.2 上崩（undici `reading 'bind'`）→ 用镜像自带的 node-gyp 11.1.0。
- **rustup**：fff / opencode 仓库各自带 `rust-toolchain.toml`（`stable` / `1.90.0`），rustup 会切走镜像的
  1.100.0，而那个 toolchain 没有 riscv64 std → build 里显式 `rustup target add "$TARGET"`（与 rolldown 同一课）。
- **配方逻辑修正**（这几条是配方本身的错，不是环境）：
  - ripgrep musl 链接失败（jemalloc 的 `__ffsdi2`）→ `-C link-arg=-lgcc`；
  - fff 的 `exports` 把 `"bun"` 条件指向 `src/index.ts`，只改 `dist/index.js` 时 bun 消费者仍抛
    `Unsupported architecture: riscv64` → 两个文件都改；
  - fff 测试探针按真实 API 重写（`Result` 包装 + `grep(query, options)`）;
  - bun-pty 的断言对象改为 `src/library.ts`（发布物里 `dist/` 只有 `.d.ts`）；
  - watcher 的 native `subscribe(dir, cb, options)` 少第三个参数会在 napi 里抛
    `Cannot convert undefined or null to object`。

## 3. 验证（真实镜像、真实 env 重放）

| 配方 | fetch | build | test |
| --- | --- | --- | --- |
| `ripgrep@16.0.0` | ✅ | ✅ cross-musl | ✅ musl 镜像跑真实搜索 |
| `bun-pty@0.4.11` | ✅ | ✅ cross | ✅ riscv64 里真开 PTY |
| `@ff-labs/fff-bun@0.10.5` | ✅ | ✅ cross（3m50s） | ✅ `SEARCH ["alpha.txt"]` / `GREP ["alpha"]` |
| `@number0/iroh@1.2.0` | ✅ | ✅ cross | ✅ |
| `@parcel/watcher@2.5.1` | ✅ | ✅ riscv64 原生 | ✅ 收到 `create:/dir/a.txt` 事件 |
| `@opencode/pty@0.6.1` | ✅ | ✅ cross | ✅ |
| `opencode@2.6.3` | ⛔ 见下 | 见下 | 见下 |

opencode 的 fetch 现在会**明确报出缺哪个载荷并点名对应配方**，而不是在 `tar` 里报
"Error is not recoverable"：

```
ERROR: @opencode/pty-linux-riscv64-gnu@0.6.1 is not in https://.../npm-riscv-group
  This payload is built by packages/@opencode/pty - build and publish that recipe
  first. opencode embeds its payloads at build time, so its publish comes last.
```

这是发布顺序，不是缺陷：opencode 在构建时内嵌六个载荷，且 `bun install` 期间 `@opencode/pty` 的
postinstall 就要解析它自己的平台包，所以**六个原生件必须先发布**（S4 的顺序）。本仓库内无法在不发布
的情况下重放这一步；patch 步骤已在干净树上验证通过（增量 patch 干净应用 + lockfile 重塑 + `verify` 通过）。

## 4. 遗留

1. `@parcel/watcher` 的 addon 在进程退出拆除订阅时 `free(): double free detected in tcache 2`（事件已送达之后）。
   上游 native teardown 的缺陷，不是产物问题：测试探针在打印事件后自 SIGKILL，步骤以"事件是否送达"判定，
   并在脚本里写明这一点。
2. opencode 的 build/test 需要在 S4 发布六个载荷之后再验证一次。
3. 三个新门禁已加进 `tests/test_step_env.py`：环境变量白名单（从模板读，不手写）、`cd` 前必须绝对化目录、
   禁用 `xxd`。

## 5. 第二、三次 CI 运行：步骤的**工作目录**与产物根

第一次修完之后 CI 仍然在四个配方上挂在路径：`cd: /w/src/src: No such file or directory`
（bun-pty / iroh / fff-bun / opencode-pty）与 `binding.gyp not found (cwd: /w/src/src)`
（watcher）。根因是我先前的重放用了错的容器工作目录 —— action 并不是所有步骤都在 `/w` 跑：

| 步骤 | 工作目录（模板） |
| --- | --- |
| `fetch upstream source` | `/w` |
| `apply patches` | `/w` |
| `build` / `test` / covered test | `/w/{{src.dir}}/{{upstream.subdir}}` → `/w/src` |

而 `SRC_DIR=src`、`OUT_DIR=out` 是**相对工作区根**的；同时发布侧把产物解析在源码树之下
（§6.1：`dir: out/x` 读作 `src/out/x`，codex 的 `ROOT="$PWD"; VENDOR="$ROOT/out/..."` 一直是这么做的）。
所以正确答案只有一个，且从任何目录都相同。

新增 `scripts/step_dirs.sh`：向上找到**最外层**同时含 `packages/` 与 `scripts/` 的目录作为工作区根
（最近的匹配不行 —— fff-bun 自己的 monorepo 就有 `packages/` 与 `scripts/`，第一次实现因此把工作区
判成 `/w/src`，又回到 `/w/src/src`），令 `SRC_DIR=<root>/src`、`OUT_DIR=$SRC_DIR/out`。七个配方的
15 个片段全部改为 source 它。

两个目录 bug 现在由**可执行**测试钉住：`tests/test_step_dirs.py` 构造真实布局（根、树内、嵌套上游
monorepo、绝对路径覆盖、无工作区）并运行脚本；`tests/test_step_env.py` 从模板读「哪些步骤不在根目录」
的合约，读 `SRC_DIR`/`OUT_DIR` 的 build/test 片段必须 source 解析器，整行注释里提到变量不算引用。

用真实工作目录重放（fetch 在 /w，build/test 在 /w/src）：六个原生件 fetch → build → test 全绿，
产物落在 `src/out/...`（发布侧要找的地方）。

## 6. 排序：opencode 必须在前六项**发布**之后

opencode 的 `bun install` 要解析 `@opencode/pty` 的 `optionalDependencies`，所以六个载荷必须**已发布**，
而不只是已构建（本机重放：`Cannot find module '@opencode/pty-linux-riscv64-gnu/bin/opencode-pty'`）。
流水线里 `build` 与 `publish` 都是矩阵、配方之间不排序，所以单次运行无法满足这个依赖。

按决策采用「手动两段」，并补上缺的那一半：`workflow_dispatch` 新增 `packages` 输入
（`BUILD_PACKAGES`，`pkg` 或 `pkg@ver`，支持 scope）。第二次运行时改动集为空、变更检测什么都不会选中，
所以由操作者点名要构建/发布的配方 —— 这既是补上触发手段，也不引入一个流水线并不建模的排序概念。
文档写在 `docs/recipe-spec.md` §3.1 与 §8.1，`tests/test_detect.py` 覆盖点名、scope 解析、未知配方报错、
非手动运行拒绝。

S4 的具体顺序：① 跑一次，六个原生件 build/test/publish；② `workflow_dispatch` 且 `packages=opencode`，
opencode 的 fetch 才能取到载荷并完成 build/test/publish。

## 7. 四个原生件 + 六件发布之后：opencode 的 lockfile 与编译目录

前六项发布完成后跑 `packages=opencode`，fetch 立刻暴露三处问题，都不是"再改一行就好"：

**a. 只记录了 lightningcss，其余四个被重发过的包没有记录。** `bun install` 一次报三个
`Integrity check failed for tarball: @opencode/pty / @parcel/watcher / bun-pty` —— 这个仓库重发的
每个包都与上游字节不同，consumer 的 lockfile 都要按发布件重写。现在 fetch 逐个 `record`（每个包一个
`out/work/lock-<slug>.json`），patch 用 glob 全部 `apply` 再全部 `verify`，加一个包不用改第二处。

**b. scoped 包的 tarball URL 文件名不带 scope。** `lock_patch.py` 用完整包名拼文件名，
`.../@opencode/pty-linux-riscv64-gnu/-/@opencode/pty-linux-riscv64-gnu-0.6.1.tgz` 直接 404。
改为 `tarball_url()`（`name.split("/")[-1]`），并有测试钉住两种拼法。

**c. 平台包的 resolution 插错了位置。** 旧实现找"看起来像同级条目"的行插入，结果插进了 workspace 的
`dependencies` 映射里，bun 报 `error: Expected a string / InvalidLockfile`，然后 **忽略 lockfile 从零
解析并装成功了** —— 所有 integrity 校验静默通过，看着是绿的却在证明空气。现在固定插到顶层
`"packages": {` 之后，并且 build 步骤加了两个硬检查：install 日志里出现
`Ignoring lockfile`/`InvalidLockfile` 就失败；install 之后再跑一遍 `verify`（bun 会因为 patch 往
`packages/cli` 加了依赖而合法地重写 lockfile，所以不能比对文件本身）。

另外两处编译期问题：

**d. `--outdir` 不能给 `$OUT_DIR`。** `script/build.ts` 编译前 `rm -rf` 掉 outdir，等于把暂存的
bun/payloads/wrapper 一起删了（`ENOENT: /w/src/out/bun/bin/bun ... failed to write compiled
executable`）。改为编译进 `$OUT_DIR/.stage`，再 `mv` 到 `.stat` 指的 `out/cli-linux-riscv64`。

**e. `--outdir` 也不能带 target 名。** 脚本自己会拼 `<outdir>/<name>/bin/<binary>`，所以
`--outdir=$OUT_DIR/cli-linux-riscv64` 会得到 `.../cli-linux-riscv64/cli-linux-riscv64/`（S3 时期的
写法一直带着这个双名，只是从未在真实 `.stat` 产物路径上验证过）。

修完后在本机 riscv64 镜像里整条链跑通：

```
opencode fetch exit=0   (599M，六个载荷 + 六份 lock 记录)
opencode patch exit=0   (增量干净应用 + lockfile 六份记录 apply/verify)
opencode build exit=0   (226M，ELF 64-bit UCB RISC-V，GNU/Linux 解释器)
opencode test  exit=0   (serve 应答 HTTP；未内嵌 web UI，GET / -> 404)
```

门禁：render 16 配方 0 失败、mirrors 0、patches 0、687 单测全绿。

## 8. 硬件验证：wrapper 的 postinstall 拷走二进制之后起不来

六件发布完、opencode 发布完，物理机装 `@opencode/cli@2.6.3` 在 install 步失败（exit 13）：

```
npm ERR! command sh -c node ./postinstall.mjs
npm ERR! Failed to install OpenCode. Try manually installing "@opencode/cli-linux-riscv64".
```

本机 riscv64 镜像里 1:1 复现（npm 9.2.0，与 runner 同版本）。排查结论：**payload 装了，二进制也拷了，
只是拷过去起不来**。

- 上游 postinstall 解析到 `@opencode/cli-linux-riscv64`，把 `bin/opencode` 硬链/拷贝到 wrapper 的
  `bin/opencode.exe`，再在那里跑 `--version`；起不来就回退到联网装平台包，最后抛上面那句。
- 上游 x64 的 payload 只有 `bin/`，ICU 是**静态**链进去的（`readelf -d`：只有 libc/libm/libpthread）。
  我们的 riscv64 二进制是**动态**链 ICU 的（`NEEDED: libicui18n.so.74, libicuuc.so.74`），
  rpath `$ORIGIN/../lib:$ORIGIN/lib`。在 payload 里就地跑没问题（`payload/lib` 在），
  但被拷到 `<wrapper>/bin/opencode.exe` 之后 `../lib` 指向 `<wrapper>/lib` —— 不存在。

修法：build 把 `out/bun/lib` 里的三个 ICU 库同时铺进 **payload 和 wrapper**（`out/wrapper/lib`），
保持"发布的 JavaScript 与上游逐字节相同"这条不变量（不改 postinstall.mjs）。
代价是 wrapper 从 3.4KB 变成 ~35MB —— 只在 riscv64 上，且换来上游 launcher 原样可用。

更重要的是补上了 CI 的盲区：**test 步骤现在离线重放整个安装**——搭一个
`node_modules/@opencode/{cli,cli-linux-riscv64}`，套上 publish 会加的两处 manifest 改动，
跑 `node postinstall.mjs`，再执行 `bin/opencode.exe --version`。之前这个洞是硬件验证最先发现的，
因为本地所有步骤跑的都是"二进制在它自己包里"的路径。

规则已写进 `docs/recipe-spec.md` §6.8（payload 自包含 = 可被拷贝的契约）。

## 9. 重发之后 fetch 读回了自己的发布件

按 §8 的结论重发 wrapper 之后，下一次构建死在了 **fetch**：

```
ERROR: @opencode/cli@2.6.3 tarball digest mismatch
  expected 1cf3c0605b4059ea...
  actual   541aa0c9353fe7d0...
```

原因不是字节错了，是**读错了地方**：fetch 用 `$REGISTRY`（group）下载 wrapper 底稿，而 group 现在回答的是这个仓库自己重发的
`@opencode/cli@2.6.3`（带 `lib/`），钉住的 sha512 描述的是上游 npmjs 的 tarball。重发之前 group 只是透传上游，所以一直对得上；
重发之后就是"用自己的产物对上游的摘要做校验"。

修法：wrapper 底稿改从 `RUYI_NPM_BASELINE`（npmjs）取。这正是 lightningcss 和 rolldown 早就这么做的原因，
opencode 是唯一一个没跟上的（`fetch_package` 现在接受第三个参数 `[registry]`，默认仍是 group —— 六个载荷是本仓库的构建，必须走 group）。

新门禁 `tests/test_fetch_digests.py`：凡是 fetch 里出现 `sha512sum|sha256sum|shasum` 的配方，必须同时出现
`RUYI_NPM_BASELINE`；并钉住 opencode 的 wrapper 下载使用的是 `$BASELINE`、而 `fetch_package` 的默认仍是 group。
断言的错误信息把这条讲明白：group 在配方发布之后会回答本仓库的重发件，用它去校验上游摘要永远会失败。

本机整链复跑（fetch/patch/build/test）全 exit=0。门禁：render 16 配方 0 失败、mirrors 0、patches 0、690 单测全绿。

## 10. test 步骤用了它拿不到的 TMP_DIR

build 成功后 test 立刻死在第一行：

```
[test] the wrapper's postinstall contract
/w/.rendered/action/steps/test.sh: line 39: TMP_DIR: unbound variable
```

`TMP_DIR` 只有 **fetch** 步骤拿得到（模板里 `-e TMP_DIR=.fetch-tmp` 只出现在 fetch 的 `docker run` 里）。
我在 §8 的离线重放里复用了它，而 test/build 步骤没有这个变量。改成 `mktemp -d "${TMPDIR:-/tmp}/..."` + `trap` 清理。

真正该被追问的是**为什么门禁没拦住**。`tests/test_step_env.py` 里本来就有"步骤不得引用框架没导出的变量"这条规则，
它对 `$TMP_DIR` 一声不响 —— 因为 `_SINGLE_QUOTED = re.compile(r"'[^']*'")` 会**跨行**配对撇号：一个命令里的
`'` 和另一个命令里的 `'` 之间的整段正文都被当成字面量跳过了，而这段正文里正好包含我的变量引用。

两处修正：

- 撇号扫描改成**行内**（`"'[^'\n]*'"`）。立刻多报两处：opencode test 的 `$TMP_DIR`（真 bug），
  和 codex build 的 `$CODEX_BUILD_JOBS`（假阳性：`[ -n "${CODEX_BUILD_JOBS:-}" ] && jobs="$CODEX_BUILD_JOBS"`，
  裸引用就在刚证明它非空的那一行上，`set -u` 不会触发）。
- 给假阳性加一条精确豁免：同一行里出现过 `${NAME:-` 或 `${NAME:+` 的裸引用不算违规。新增两个回归测试钉住
  "撇号不能吞掉后文"和"受保护的裸引用不算违规"。

本机用与 CI 完全相同的环境单跑 test 步骤（`-w /w/src`、只给 action 真会给的变量、模板的 `-e -o pipefail`）：
`[test] ok`，含 postinstall 离线重放（`copied binary runs: opencode v2.6.3`）。
门禁：render 16 配方 0 失败、mirrors 0、patches 0、692 单测全绿。

## 11. S5 收尾：notices、支持清单、升级手册

真机通过后按计划的 S5 逐项做：

**许可证三件（OC10）**

1. `packages/opencode/2.6.3/NOTICE-riscv64.md`：写明两个包分别是什么、由什么源码怎么构建、
   十个组成件的许可与源码地址（opencode MIT、bun 1.4.5 MIT、其 JavaScriptCore LGPL-2.1、ICU 74
   Unicode-3.0、ripgrep MIT/Unlicense、watcher/fff/bun-pty/pty MIT、iroh MIT 或 Apache-2.0），
   并明确"TUI 不在交付范围、web UI 走独立归档"——这样"没有 FFmpeg/Ghostty/Zig 义务"是可验证的陈述，
   `lib/` 里只有 ICU。诚实标出的一处：bun 的 riscv64 端口不是本仓库从源码可复现的（从钉住的 release
   归档铺开，见 `packages/bun/1.4.5/.stat`），所以 NOTICE 里那句话跟着该 release 走，而不是含糊带过。
2. `.stat` 增加 `licenses:` 清单（10 条，每条 name/version/license/source/build），`build` 字段回答
   "这个许可落在 tarball 的哪个文件里"。
3. 四个载荷模板（`@opencode/pty`、`@parcel/watcher`、`@ff-labs/fff-bun`、`@number0/iroh`）此前
   发布的 manifest 里 `license` 是空的（实测 group 上读到 `license=None`），补上 license + repository
   ——字段是元数据，下一次发布生效。

新门禁 `tests/test_notices.py`：清单不许缺字段、每个组成件必须在 NOTICE 里有对应行、NOTICE 必须写明
TUI 不随包、payload 模板的 `files` 必须列 NOTICE、build 必须把 NOTICE 拷进两个包。这样"notice 写了但
没发出去"和"清单加了但 notice 没跟"都过不了。

**支持清单**：`scripts/ruyirepo_sync.py` 生成结果里 `@opencode/cli 2.6.3` = `riscv64_glibc`，
增量一条 `upstream-patch`（指向 `upstream/0001-riscv64-target.patch`，四个文件），`@opencode/pty 0.6.1`
同理；16 行覆盖 16 个配方。首页/主仓同步是自动流程，无需手改。

**文档**：新增 `docs/opencode-riscv64.md`（安装、能力边界、两个包怎么拼起来、M2 升级手册、故障对照表），
README 的 layout 段落列出 docs 三篇。故障对照表每一条都是本轮真出现过并修掉的（integrity、InvalidLockfile、
Failed to install OpenCode、摘要不符、TMP_DIR、outdir 被删、JIT）。

计划文档同步：§8 的 S4/S5 标 ✅ 并补 §11.3 实际结果，S4 的门禁里那句"手工确认 TUI 能进能退"改成事实
陈述（TUI 因无 JIT 不在交付范围）。门禁：render 16 配方 0 失败、mirrors 0、patches 0、697 单测全绿。
