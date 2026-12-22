# S6a：Web UI bundle 在 x64 侧构建，以及它在 riscv64 payload 里的代价（2026-12-22）

计划 §12 拍定"A 构建期嵌入 + W1/W4 来源"之后的第一阶段：**只测量，不接线**。
本文记的是实测数字，以及三条推翻了我原先估计的事实。

环境：本机 x86_64 / 16 核 / 30 GB，Ubuntu 26.04，node v22.22.1，docker；源码是
`opencode` 的 `v2.6.3`（`af61279c release: v2.6.3`），从 `.dsh/tmp/verify/opencode/src` 构建。
所有工具都装在 `.dsh/tmp/webui-toolchain/` 里（rustup / cargo / wasm-bindgen / pwsh），不污染系统。

---

## 1. 计划里那条"四个环境问题"的答案

| 问题 | 答案 | 依据 |
| --- | --- | --- |
| `vars.RISCV_RUNNER` 现在指什么 | **从这里读不到**：没有 `gh`/`glab`，也没有 token。README 说它未设时走 `ubuntu-latest`，设了则指向自托管（可能是 x64、arm64 甚至 riscv64 主机） | `git remote -v`、`command -v gh`；README §"Requirements on the runner host" |
| x64 侧有没有 `pwsh 7` | 本机没有；PowerShell **7.7.1** 用官方 tarball 装好（74 MB，1 分钟），能跑，前提是 `$HOME` 可写 | `pwsh --version` → 7.7.1 |
| `cargo install wasm-bindgen-cli --version 0.2.129 --locked` | **39 秒**（16 核）；crates.io 可达 | `cargo install` 的 `real 0m39.5s` |
| `wasm-opt` 能否取到 | **能**：Binaryen 自动下载进 `~/.cache/binaryen`，日志里每个 chunk 都有 `wasm-opt -Oz --converge` | `s6a-build-2.log` |

顺带把"出网"这条彻底钉死（W-R1 的原措辞错了）：crates.io、`static.rust-lang.org`、github
（`anomalyco/rune@3e3d6b32`、`anomalyco/psychoscript@4afd35dc` 两个 git 依赖）、Binaryen 全部可达。
真正没答的是"W1 用哪台机器"，那是仓库配置，不是网络。

## 2. 工具链：比计划里写的多了两样

| 需要 | 版本 | 怎么发现的 |
| --- | --- | --- |
| rustup toolchain | **1.99.1**（`packages/desktop/rust-toolchain.toml`） | 构建前读文件 |
| `wasm32-unknown-unknown` | 同上 | 脚本要求 |
| `wasm-bindgen` | **0.2.129**，必须在 PATH 上 | `web.ps1` 自己比对 `Cargo.lock`，不一致直接 throw |
| node ≥18 或 bun | node v22 | `web.ps1` 的 JS 阶段（i18n/icons/page/warm） |
| `pwsh` 7 | 7.7.1 | `web.ps1` 本体 |
| **zig 0.17.x** | 0.17.1 | **计划里没有**：bundle 里带一个终端模拟器，`crates/terminal/build.rs` 用 Ghostty 的 `zig build -Demit-lib-vt=true` 编它；解析顺序是 `ZIG` → PATH → 自己下载 0.17.0 |
| `wasm-opt`（Binaryen） | 自动下载 | 每个 chunk 都会 `-Oz --converge` |
| `rune-cli` | 从 `rune` git 依赖现编 | `cargo build --locked --release -p rune-cli`，然后把 `opencode_web.wasm` 切成 6 个 lazy chunk + 1 shared |

两个只在**本沙箱**出现的坑（CI 上不会有）：

* pwsh 首次运行要写 `$HOME/.cache/powershell`，沙箱把它挡成只读 → 用 `HOME=$TC/home` 跑过去；
* zig 自动下载的 tar 解包带 `--same-owner`，本沙箱没有 `CAP_CHOWN`
  （`tar: Cannot change ownership to uid 1000, gid 1000: Operation not permitted`）→ 改用现成的
  `ZIG=/…/zig-x86_64-linux-0.17.1/zig`（脚本只要求 `0.17.x`）。以 root 正常跑的 CI 不会遇到这条。

## 3. 产物：bundle 长什么样

| 项 | 值 |
| --- | --- |
| 目录总大小 | **82 MB**，330 个文件 |
| 去掉 `.br` 旁路文件后 | 198 个文件 / 65.5 MB（这才是进归档的东西） |
| `index.html` | 14,506 B |
| `boot.js` | 70,833 B |
| `app.js` | 198,287 B |
| `app_bg.wasm` | 28,006,155 B（Brotli-11 后 8,581,428 B） |
| 其余 wasm chunk | `shared`/`connect`/`devtools`/`psychoscript`/`mermaid`/`spell`/`terminal`/`workspace_code`/`settings`/`highlights` 等，split 后 6 个 lazy chunk + shared |
| `SHA256SUMS` | **不存在**（见 §5 第一条） |
| `.br` 旁路文件 | 132 个 / 15.0 MB，`app-assets.ts` 会跳过它们 |
| 附带被嵌进归档的 | `app.d.ts` + `app_bg.wasm.d.ts` 共 2.25 MB、`THIRD_PARTY_NOTICES.md` 83 KB——归档只跳过 `.br`/`.map`/`SHA256SUMS` |

耗时（16 核，峰值 RSS 3.4 GB，`target/` 涨到约 2 GB）：

* 第一次：**17 分 58 秒**，死在 `terminal-wasm`（上面那条 zig/chown 的沙箱问题）；
* 补上 `ZIG` 后第二次：**16 分 35 秒**跑完，其中 `rune-cli` 46 秒、wasm 主模块 `-Oz` 压缩省掉 21.27 MB；
* 两次相加才是"一次完整冷构建"的量级：**约 30–35 分钟**，依赖编译占大头。

## 4. 嵌进 riscv64 payload 之后

用本机的 riscv64 链跑了一遍（`.dsh/tmp/verify/oc-chain-webui.sh`：fetch → patch → build → test，
`OPENCODE_WEB_DIR=/w/webui`）：

| 项 | 无界面（S5 交付） | 有界面 | 差 |
| --- | --- | --- | --- |
| `bin/opencode` | 191 MB | **209.4 MB** | +18.4 MB |
| payload 目录 | 226 MB | 244 MB | +18 MB |
| payload tarball（按发布形态打包） | 98 MB | **114.3 MB** | **+16.3 MB** |
| wrapper tarball | 13.7 MB | 13.7 MB | 0（不随包） |
| 构建耗时 | ~11 分钟（qemu） | 未单独计量，编译的仍是同一个 bun 产物 | — |

`serve` 实测（容器内，riscv64 二进制，qemu）：

```
GET /            -> 200  text/html        14,506 B   （页面里 3 处引用 boot.js）
GET /boot.js     -> 200  text/javascript  70,833 B
GET /app.js      -> 200  text/javascript 198,287 B
GET /app_bg.wasm -> 200  application/wasm 28,006,155 B （Accept-Encoding: br 时 8,581,428 B）
```

`commands/test` 那条既有探针自己就报了 `GET / -> 200 (web UI embedded)`——它本来就区分 200 与 404，
所以 S6c 要做的是**收紧**它（验内容、并且在没有界面时必须失败），不是从零加一条。

## 5. 三条推翻了原估计的事实

1. **bundle 里没有 `SHA256SUMS`。** 计划 §12.1 写"上游 web 构建写 `SHA256SUMS`、且 `app-assets.ts`
   会把它排除在归档外，所以可以在嵌入前校验"——前半句是错的：实测产物里没有这个文件（那个 filter
   是上游的防御性代码）。所以来源证明只能是我们自己的：由产出方写一份**目录之外**的
   `web-bundle.json`（每资产 sha256 + 总摘要 + 版本 + 工具链版本）。
2. **体积代价是 +16.3 MB，不是我算的 +67 MB。** 我原来拿"上游 x64 二进制 258 MB − 本项目 riscv64
   二进制 191 MB = 67 MB"当界面的代价，那个差值主要是 **JavaScriptCore：x64 版带 JIT，riscv64
   版没有 JIT**，跟界面无关。实测：bundle 82 MB → 归档 18.4 MB → payload tarball 98 → **114.3 MB**。
   D-W3 的"接受 98 → 150–165 MB"因此是**基于错误数字的接受**，实际只有它的四分之一。
3. **工具链里少写了 zig。** bundle 内含终端模拟器，其构建脚本要求 Zig 0.17.x（`ZIG`/PATH/自下载）。

## 6. 对 S6b 的影响（实现时的清单，不再是猜测）

* 来源证明：`web-bundle.json` 放 bundle **同级**（归档会把目录内所有文件打进二进制）；
* 缓存键：`build_key.py --extra webui=<摘要>`，否则 bundle 换了而缓存命中 → 静默发旧界面；
* `commands/build` 现在是有 `index.html` 才嵌入、没有就 `--skip-web-ui` 且**只打一行字**——
  接线后必须让"该有而没有"变成失败；
* CI 侧要装的东西：rustup 1.99.1 + wasm32 + wasm-bindgen 0.2.129 + pwsh 7 + node + **zig 0.17.x**；
  峰值 3.4 GB / 16 核约 30–35 分钟，是 x64 作业的主要成本，值得缓存（cargo 的 `target/`、
  `~/.cache/binaryen`、以及 W4 那个成品包）。

## 7. 复跑方式

```bash
# 一次性环境（都在 .dsh/tmp/webui-toolchain，不碰系统）
bash -c '. .dsh/tmp/webui-toolchain/env.sh && cd .dsh/tmp/verify/opencode/src/packages/desktop \
  && pwsh -NoProfile -File scripts/web.ps1 -NoServe'
# 嵌进 riscv64 并验证
.dsh/tmp/verify/oc-chain-webui.sh      # 需要先把这个 bundle 拷到 .dsh/tmp/verify/opencode/webui
```
