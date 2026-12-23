# S6 收尾：Web UI 交付完成（2026-12-23）

`opencode serve` 在 riscv64 上不再返回空白页。用户在实机确认界面可用之后收尾。

## 1. 交付了什么

安装 `@opencode/cli@2.6.3` 之后：

* `GET /` 返回浏览器应用本体（`index.html` + `boot.js` + `app.js` + `app_bg.wasm`），
  由 `opencode serve` 直接提供，用户零操作；
* `/api/info` 等 API 不变；`run`、`acp`、TUI 出局的决定都不变；
* 上游的 `OPENCODE_WEB_DIR` 运行期旁路仍然有效（优先级是上游行为，没有改）。

**实机交付件的数字**（直接量发布件，不是本地估算）：

| 项 | 数值 |
| --- | --- |
| payload tarball `@opencode/cli-linux-riscv64@2.6.3` | 121,826,928 B（116.2 MiB） |
| 其中的 bin/opencode | 219,625,212 B（209.4 MiB）——未嵌界面时约 191 MiB |
| tarball 里的文件数 | 6（binary + 3 个 ICU 库 + package.json + NOTICE） |

## 2. 三处与最初草案的偏差（都是实测把估计推翻）

| 草案 | 实际 | 影响 |
| --- | --- | --- |
| bundle 里有 `SHA256SUMS` 可校验 | 没有；那个 filter 是防御性历史代码 | 来源证明必须自己写 → `scripts/webui_bundle.py` |
| 界面代价 ≈ +67 MB | +18 MiB | 那个 67 MB 是 x64 有 JIT、riscv64 没有造成的 JSC 体积差 |
| 工具链 = rust + wasm-bindgen + node + pwsh | 还要 **zig 0.17.x** | bundle 内含终端模拟器，`crates/terminal/build.rs` 要求 |

## 3. 两次"绿着出错"，以及它们改掉了什么

这两次都不是测量误差，是**门禁设计**的问题，收尾时值得记住：

1. **CI 里 `sed` 读上游路径**：workflow 步骤去读 `packages/desktop/rust-toolchain.toml`——那是
   上游源码树，只在 clone 之后存在。改成 `--install-tools`，让驱动在 clone 之后自己装。
2. **全绿的发版是 404 包**：工件下到 `path: src`（action 把**工作区**挂成 `/w`，`SRC_DIR=src`），
   而 `WEBUI_REQUIRED=0` 把"没有界面"降级成一条 NOTE。

第 2 条的教训不是"路径写错"，而是：**拿"CI 绿"当作"机制工作"的证据是错的**——那个绿恰恰是
开关没翻才绿的。所以收尾状态是：

* `WEBUI_REQUIRED=1`（`commands/{fetch,build}` 各一处，测试断言两者一致且为 1）；
* `build` 作业 `needs: [detect, webui]`（作业级依赖，全部配方等 ≈20 分钟）；
* `commands/test` 在"暂存了 bundle 却 404"时**失败**，真机 `commands/verify` 断言 shell + 三个资产；
* `tests/test_webui_wiring.py`（13 条）把这些开关、路径、顺序、探针都钉住。

## 4. 现在的机制一句话

x64 作业用 `scripts/build_webui.sh` 产出 bundle（18m53s 冷构建，与手工构建字节一致）→ 工件落到
工作区根 → fetch 用 `scripts/webui_bundle.py check` 校验版本与每资产摘要后暂存
`out/work/webui` → build 再校验一次并嵌入 → test 证明服务出来的页面是三件套齐全的。

## 5. 唯一剩下的可选事项

**W4 的 bundle 包没发**（`opencode-web-archive@2.6.3`）。发布它并在 `commands/fetch` 固定
`WEBUI_INTEGRITY` 之后：

* `webui` 作业可以退场，`build` 不必再等它（省 20~35 分钟墙钟）；
* 没有 x64 机器也能构建（bundle 变成和其他配方一样的"从组里取、按摘要校验"的输入）。

不影响"装上有界面"，所以不阻塞收尾。做法：
`scripts/build_webui.sh --out dist/ --publish`（需要注册表令牌，只能在 CI 里跑）。

## 6. 复跑方式

```bash
# 单独构建 bundle（x64）
scripts/build_webui.sh --out dist/ --install-tools

# 本机整链（bundle 放在工作区根作为 drop-in）
.dsh/tmp/verify/oc-chain.sh
```

门禁：719 单测 OK、render 16 配方 0 失败、mirrors 0、patches 0、actionlint 干净。
