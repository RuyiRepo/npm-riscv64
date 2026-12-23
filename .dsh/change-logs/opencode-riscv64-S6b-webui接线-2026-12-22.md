# S6b：把 Web UI bundle 接进管线（2026-12-22）

S6a 量完代价之后接线。目标只有三条（计划 §12.5 S6b 的门禁）：有 bundle 时构建成功、没有
bundle 时**说出来**而不是静默 headless、以及 bundle 变了缓存必须失效。

## 1. 传输方式：一条文件约定，不是环境变量

bundle 从 x64 作业到 riscv64 payload，走的是**约定目录**而不是变量：

```
工作区（容器里 = /w）          内容
  /w/webui/                    bundle 本体
  /w/web-bundle.json           它的身份：opencode 版本、tag、commit、工具链版本、每资产 sha256
```

`commands/fetch` 发现 `/w/src/../webui` 就把它拷进 `out/work/webui`（`web-bundle.json` 拷到
`out/work/`），然后用 `scripts/webui_bundle.py check --expect-version 2.6.3` 校验；`commands/build`
再校验一次才嵌入。

为什么不给环境变量：`tests/test_step_env.py` 那条门禁是对的——框架的 env 契约（fetch 有
`SRC_DIR`/`RECIPE_DIR`/`TMP_DIR`，build 只有 `SRC_DIR`）之外的变量，任何一个都可以「半传」：
本地设了、CI 忘了，而后果是发一个没有界面的 payload。文件约定没有这个问题，没放下就是没有，
而且不需要动 action 模板。

## 2. 校验点：版本 + 每资产摘要，在 11 分钟编译之前

`scripts/webui_bundle.py` 三个子命令：

| 子命令 | 谁用 | 拒绝什么 |
| --- | --- | --- |
| `stamp` | `scripts/build_webui.sh`（x64） | bundle 不完整；**把 manifest 写进 bundle 目录**（那会被嵌进二进制并从 `/` 提供） |
| `check` | fetch、build | 缺 manifest；版本不符（页面调的是这个二进制的 API）；资产摘要与 manifest 不符 |
| `describe` | 人 | —— |

摘要清单覆盖的是**归档真正会带走的文件**（跳过 `.br`/`.map`/`SHA256SUMS`，与
`app-assets.ts` 一致），否则重建时只动了一个 sidecar 也会报不符。

## 3. x64 侧：`scripts/build_webui.sh`

不是配方，因为这里没有任何 riscv64 的东西：wasm32 构建 + pwsh 编排，跑在 x64 上、不用 docker、
不用 qemu。它做的事：

1. 从 `.stat` 推出 opencode 版本与 tag（`--version` 可覆盖），clone（`--source-dir`/`--skip-clone` 可跳过）；
2. 工具链**从树里读版本**，不重复写：`packages/desktop/rust-toolchain.toml` 的 channel、
   `packages/desktop/Cargo.lock` 的 wasm-bindgen 版本；node/pwsh 只做存在性检查；
3. Zig 0.17.x 自己取（`ZIG` → PATH → 下载 0.17.0），解包带 `--no-same-owner`
   —— S6a 那条 `Cannot change ownership to uid 1000` 就是没有它；
4. 跑 `pwsh -NoProfile -File scripts/web.ps1 -NoServe`；
5. `webui_bundle.py stamp` 并输出 `--out/webui` + `--out/web-bundle.json`；
6. `--publish` 时按 W4 形态打包发布（`webui/` + `web-bundle.json` + 生成的 `package.json`），
   并打印要塞回 `commands/fetch` 的 `WEBUI_INTEGRITY`。

实测（本机 16 核）：`--skip-clone`、cargo 注册表缓存已热、wasm 目标目录为空 → **18 分 53 秒**
（`elapsed=1133s`），产物与 S6a 那次手工 `web.ps1` 的 bundle **指纹完全相同**
（`sha256:ef5118ee…`）——同一棵树 + 同一套工具链版本，两次独立构建字节一致。

## 4. 工作流：一个新的 x64 作业

`.github/workflows/build.yml` 增加 `webui` 作业：

* `needs: [detect]`，`if: contains(fromJSON(needs.detect.outputs.targets).*.pkg, 'opencode')`
  —— 只有真的要编 opencode 才付这 20 分钟；
* `runs-on: ${{ vars.WEBUI_RUNNER || 'ubuntu-latest' }}`，**故意不用 `RISCV_RUNNER`**：
  配方跑在 riscv64 容器里，宿主机是 x64/arm64/riscv64 都行，而这个作业需要能原生跑 wasm 工具链的
  x64；
* 装 rustup/目标/wasm-bindgen（版本都从树里读）、跑 `scripts/build_webui.sh`、上传
  `opencode-webui` 工件；
* `build` 作业在 `pkg == 'opencode'` 且非 publish 模式时，用 `download-artifact` 放进 `src/`
  —— 那就是容器里的 `/w/webui`。

## 5. 现在的状态：开关还是 0

`WEBUI_REQUIRED=0`（`commands/fetch` 与 `commands/build` 各一个常量，`tests/test_webui_wiring.py`
断言两者必须一致）。含义：没有 bundle 时**大声说明**这个 payload 的 `/` 会是 404，而不是失败。

为什么不是 1：这条链路还没在 CI 上跑过一次（本机全绿不等于托管 runner 上 pwsh/zig/cargo 都齐），
把它设成 1 等于让 opencode 的构建依赖一个没人见过工作的机制。**翻成 1 是 S6b 的退出条件**，
也是 S6c（把 `commands/test`、`commands/verify` 的探针收紧）之前必须做的一步。

## 6. 本机验证

```
.dsh/tmp/verify/oc-chain.sh        # fetch → patch → build → test，bundle 放在 .dsh/tmp/verify/opencode/webui
```

```
[fetch] web UI: /w/src/../webui (handed over)
  [fetch] web UI bundle: opencode 2.6.3, 198 asset(s), sha256:ef5118ee… (source local)
[build] web UI bundle: opencode 2.6.3, 198 asset(s), sha256:ef5118ee…
[build] embedding the web UI from /w/src/out/work/webui
  GET / -> 200 (web UI embedded)
```

## 6.1 第一次 CI 就失败的地方（已修）

第一次推上去，`webui` 作业的 "Install the wasm toolchain" 死在
`sed: can't read packages/desktop/rust-toolchain.toml`。

根因不是 sed 写错，是**把上游的目录结构当成了本仓库的**：`packages/desktop/ram...` 只在
clone 下来的 opencode 源码里存在，本仓库的 `packages/` 下是 `opencode/2.6.3/` 这类配方目录。
我因为在本地一直是在 clone 出来的树里跑，就先入为主了。

修法是把安装交给驱动本身：

* 作业步骤只剩一句 `bash scripts/build_webui.sh --out … --install-tools`；
* 驱动先 clone、**再**从 clone 出来的树读 pin（`rust-toolchain.toml` 的 channel、
  `Cargo.lock` 的 wasm-bindgen 版本），然后才安装——版本读到之前不可能安装对；
* `wasm32` 目标必须 `--toolchain "$rust_channel"`，否则加在默认 toolchain 上，被 pin 的那个
  编 core 时会报 "can't find crate for `core`"；
* `wasm-bindgen-cli` 装进 `$OUT/.toolchain/`，不污染 runner 的 cargo 根目录；
* pwsh、node 只检查并给出安装提示，不在这里 apt-get——托管镜像自带，自托管 runner 应该由
  runner 自己负责。

本机按 CI 的形状复验过（无 `wasm-bindgen` 在 PATH、`--install-tools`）：安装 rust 1.99.1 +
wasm32、装 wasm-bindgen-cli 0.2.129 到 `$OUT/.toolchain/wasm-bindgen`（`wasm-bindgen 0.2.129`
自报版本）、下载 zig 0.17.0，然后进入构建。`tests/test_webui_wiring.py` 新增两条：workflow 的
`run:` 里不许出现 `packages/desktop`，且 `--install-tools` 必须在驱动里真被处理。

## 6.2 第一次真机安装：`/` 仍然 404（已修）

流水线全绿，实机 `npm install -g @opencode/cli@2.6.3` 成功后 `curl http://…:4096/` 返回
**404**，而 `/api/info` 正常——payload 是 headless 的。

根因：下载工件的 `path: src`。

* action 的挂载是 `-v "$GITHUB_WORKSPACE:/w"`、`SRC_DIR=src` —— 所以容器里的 `/w` 是**整个
  工作区**，`/w/src` 是源码树。我把注释写成"src 就是 /w"，于是工件落到了
  `$GITHUB_WORKSPACE/src/webui/`；
* 更糟的是即使位置对了也活不下来：fetch 的第一句是 `rm -rf "$SRC_DIR"`，放在 src/ 里的东西
  会被自己的 clone 删掉；
* 而 `WEBUI_REQUIRED=0` 把这一切降级成一条 NOTE，于是"每个作业都绿"和"发出去的是 404 包"
  同时成立。

修法与教训：

1. `path: .`（工作区根），并在编译前加一步**显式检查**工件是否到位
   （`webui/index.html`、`webui/app_bg.wasm`、`web-bundle.json` + `--expect-version`），
   让报错指向工件而不是约定；
2. **开关翻成 1**：`commands/{fetch,build}` 里 `WEBUI_REQUIRED=1`。这不是"CI 绿了就翻"那么简单
   —— 那一次绿恰恰是 headless 的绿，翻 1 的意义正是让这类错误**红**，而不是发一个坏包。
   本机复验：把 drop-in 拿走后 fetch 立刻
   `ERROR: no web UI bundle for opencode-web-archive@2.6.3 … exit=1`；
3. `tests/test_webui_wiring.py` 新增两条：下载路径必须是工作区根（且不许含 `src`）、开关必须是 1。

**待办（需要你）**：修好后必须**重新发布** `@opencode/cli-linux-riscv64@2.6.3`
（同名同版本覆盖已证实可行），否则实机上装的还是旧的 headless 包。

## 6.3 顺序：`build` 依赖 `webui`（2026-12-23）

开关翻成 1 之后，`webui` 与 `build` 并行就成了确定的失败：opencode 那条腿会在工件出现之前
去取它。

GitHub Actions 的 `needs` 是**作业级**的，没有"只让某个矩阵腿等"的写法。三条路：

| 方案 | 结果 | 取舍 |
| --- | --- | --- |
| `build.needs` 加上 `webui` | ✅ 采用 | 所有配方都等这 20+ 分钟；正确、可读、无魔法 |
| 在步骤里轮询 `gh api …/artifacts` | ❌ | workflow 里塞忙等，且要 token 与超时策略 |
| 把 bundle 构建塞进 opencode 的构建作业 | ❌ | 那条腿在 riscv64 容器里跑（qemu 下 wasm 构建慢一个量级），且两个变体各建一遍 |

实现细节：

* `needs: [detect, webui]` + `if: always() && needs.detect.outputs.has_targets == 'true' &&
  needs.webui.result != 'cancelled'` —— `always()` 是必须的：否则 `webui` 失败会让**所有**配方
  被跳过，看起来像"没人要构建"；
* 新增 `Require the web UI bundle` 步骤（在下载**之前**）：`webui` 失败时把话说清楚
  （"opencode 依赖那个工件，去修 webui 作业"），否则只会看到 download-artifact 的
  "no artifacts found"；
* 三个 bundle 相关步骤都加了 `steps.reuse.outputs.hit != 'true'`：缓存命中的腿树里已经有
  `out/work/webui`，fetch 也不会再跑，那里要工件是拿不到也不需要的东西；
* `webui` 作业没有 opencode 目标时本来就会 skip，`skipped != cancelled` 让 build 照常进行。

代价是墙钟时间 +20~35 分钟（只在改动 opencode 的运行里）。等 W4 的 bundle 包发布并固定摘要之后，
这个等待就会消失——那时 fetch 从组里秒取，`webui` 作业无事可做。

## 7. 状态的收尾

S6c（探针收紧）已随同批完成：

* `commands/test`：`GET /` 为 200 时断言页面引用 `boot.js`/`app.js`、三个资产都有内容；
  **暂存了 bundle 却拿到 404 就失败**——这是唯一能同时看见"暂存了什么"和"服务了什么"的地方；
* `commands/verify`（真机）：200 时同样断言 shell + 三个资产；404 时明确写"这一版是 headless"。

还没有做的两件，都要等 CI 一次真跑：

1. **`WEBUI_REQUIRED=1`**：`commands/{fetch,build}` 里各一个常量（`tests/test_webui_wiring.py`
   断言两者必须一致且当前为 0）。CI 上 `webui` 作业绿了之后翻成 1 —— 那之后没有 bundle 的
   payload 就是构建失败，而不是一条 NOTE。
2. **W4 包首发**：`scripts/build_webui.sh --publish` 需要一个注册表令牌，只能在 CI 里跑；
   发布后把它打印的 `WEBUI_INTEGRITY` 填进 `commands/fetch`，从此 W4 优先、不再依赖 x64 作业。
