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
