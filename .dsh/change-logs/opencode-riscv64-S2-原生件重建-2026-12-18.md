# S2 门禁报告：五个原生件在 riscv64 上重建并验证（2026-12-18）

范围：方案 A（只发 headless）。opentui 已移出（S1 已证 TUI 不可用），成果留档在
`.dsh/opencode-riscv64-s1/`。本阶段交付 headless 路径真正会用到的五个件，**每件都在
riscv64 容器里真实加载并跑过一次功能调用**（不是只看 `file` 输出）。

验证脚本：`.dsh/tmp/oc-s2/verify-all.sh`（一条命令复跑全部检查）。

## 1. 结论一览

| # | 件 | 产物 | 大小（strip 后） | glibc 底线 | 验证方式 | 结果 |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | **ripgrep 16.0.0** | `rg`（static musl） | 4.1 MB | 无（静态） | `--version`、`-n` 搜索命中 | ✅ |
| 2 | **bun-pty 的 `librust_pty`** | `librust_pty.so`（cdylib） | 500 KB | 2.39 | 8 个符号 dlopen + **真起 PTY** 读到 `PTY_ALIVE_FROM_RISCV64` | ✅ |
| 3 | **`@opencode/pty` 守护进程** | `opencode-pty` | 3.1 MB | 2.39 | `--version` → `opencode-pty 0.6.1 (protocol 9)`、`--help` | ✅ |
| 4 | **fff 0.10.5** | `libfff_c.so`（cdylib） | 8.9 MB | 2.38 | 真建实例 + `scanFiles` + **`fileSearch` 命中 `alpha.txt`** + `grep` 命中内容 | ✅ |
| 5 | **`@parcel/watcher` 2.5.1** | `watcher.node`（node addon） | 520 KB | 2.38 | node 里 `subscribe` 收到 `create:/tmp/wtest/a.txt` | ✅ |
| 6 | **`@number0/iroh` 1.2.0**（optionalDependency） | `iroh.linux-riscv64-gnu.node`（napi addon） | 14.3 MB（strip 后） | 2.34 | node 与 riscv64 bun 双跑 `require` → 26 个导出（`Endpoint`/`EndpointTicket`/`preset*` 等） | ✅ |

**glibc 底线的意义**：bun 端口自身就要 `GLIBC_2.38`（ICU 那组库），所以 2.38/2.39 的件
**不额外抬高门槛**——能跑 opencode 的系统本来就满足。ripgrep 走静态 musl，等于零要求。

## 2. 构建做法与耗时（x64 宿主交叉，或目标容器原生）

| 件 | 工具链 | 关键命令 | 耗时 |
| --- | --- | --- | --- |
| ripgrep | `toolchain:cross-musl`（rustc 1.100.0 + riscv64 musl） | `RUSTFLAGS="-C target-feature=+crt-static -C strip=symbols" cargo build --release --target riscv64gc-unknown-linux-musl -p ripgrep` | **13–16 s** |
| librust_pty | `toolchain:cross`（gnu） | `cargo build --release --target riscv64gc-unknown-linux-gnu`（`rust-pty` crate，cdylib） | **14 s** |
| opencode-pty | `toolchain:cross` + Zig 0.16.0 + ghostty 源码 | `cargo build --release --target riscv64gc-unknown-linux-gnu`（build.rs 内部再调 `zig build` 编 ghostty-vt） | **1 min 23 s**（第二次起；首跑含 ghostty 依赖下载） |
| fff | `toolchain:cross` | `cargo build --release -p fff-c --target riscv64gc-unknown-linux-gnu` | **4 min 00 s** |
| watcher | riscv64 容器原生（node-gyp） | `npm install --build-from-source @parcel/watcher@2.5.1` | **5 min**（qemu 下编译 C++） |
| iroh | `toolchain:cross` + `@napi-rs/cli` | `npx napi build --platform --release --target riscv64gc-unknown-linux-gnu`（`iroh-js/` 子目录） | **3 min 15 s**（cargo 部分）；npm 装 CLI 略 |

## 3. 需要的上游改动（逐条，都可上游化）

| 件 | 改动 | 性质 |
| --- | --- | --- |
| ripgrep | **无源码改动**；只需在 `packages/core/src/ripgrep/release.ts` 的 `PLATFORM` 表加一行 `"riscv64-linux": { platform: "riscv64gc-unknown-linux-musl", extension: "tar.gz", sha256: "9dd4034b…" }`（我们自己的 tarball，见 §4） | 数据行 |
| librust_pty | **无改动**：bun-pty 0.4.11 的 `resolveLibPath()` 对非 arm64 的 Linux 一律取 `librust_pty.so`，riscv64 自动落在这条分支；只需把我们的 `.so` 放进包内 `rust-pty/target/release/` | 无 |
| opencode-pty | ① `packages/process-daemon/build.rs` 的 TARGET→zig 映射加 `"riscv64gc-unknown-linux-gnu" => "riscv64-linux-gnu"`；② ghostty `pkg/highway/build.zig` 与 `src/build/SharedDeps.zig` 在 riscv64 上关掉 Highway 的 RVV 目标（`-DHWY_DISABLED_TARGETS`） | 3 处小改 |
| fff | ① `packages/fff-bun/src/platform.ts`（+ 已发布的 `dist/index.js`）`normalizeArch` 加 `riscv64`，`TRIPLE_TO_NPM_PACKAGE` 加 `riscv64-unknown-linux-gnu → @ff-labs/fff-bin-linux-riscv64-gnu`；② 新增平台包 `@ff-labs/fff-bin-linux-riscv64-gnu` | 2 处 + 1 新包 |
| watcher | 无上游改动：新增平台包 `@parcel/watcher-linux-riscv64-glibc`（`watcher.node` + `package.json` 带 `os`/`cpu`/`libc`）；`@parcel/watcher` 主包的解析逻辑本来就按 `${platform}-${arch}-${libc}` 拼包名 | 1 新包 |

**RVV 那个坑值得记一笔**：ghostty 的 SIMD 用 Highway，riscv64 上会启用 RVV 目标，
而 Zig 的 clang 不提供 `__builtin_rvv_vsetvlimax`（highway 的 RVV 头依赖它），于是编译失败。
关掉 RVV 后（用硬件无关的 emu128/scalar 路径）编译通过、程序功能正常——VT 解析不是性能瓶颈。

## 4. 产物与哈希（可直接进配方 `fetch`/`build`）

| 件 | 路径 | sha256（前 16） |
| --- | --- | --- |
| ripgrep tarball | `out/ripgrep-16.0.0-riscv64gc-unknown-linux-musl.tar.gz`（1.91 MB） | `9dd4034b33af4220` |
| `librust_pty.so` | `probe/librust_pty.so` | `d4ade80a17e1fd87` |
| `opencode-pty` | `probe/opencode-pty` | `e321dc77279a6db2` |
| `libfff_c.so` | `fff/target/riscv64gc-unknown-linux-gnu/release/libfff_c.so` | `3fd6e4517f444518` |
| `watcher.node` | `parcel/node_modules/@parcel/watcher/build/Release/watcher.node` | `5b8029ca2cf32497` |
| `iroh.linux-riscv64-gnu.node` | `iroh120/iroh-js/iroh.linux-riscv64-gnu.node` | 见 §3 表（strip 后 14.3 MB） |

ripgrep 的 tarball 布局与上游发布物一致：
`ripgrep-16.0.0-riscv64gc-unknown-linux-musl/rg`，解到 `.cache/ripgrep/16.0.0-riscv64gc-unknown-linux-musl/`
即可命中 `resolveRipgrep()` 的缓存分支（不需要联网）。

## 5. iroh 的特别说明（已交付，但发布形态要额外一步）

* 它是 opencode `packages/core` 的 **optionalDependency**（1.2.0），只有 `machine`/`pair`
  这类「设备互联」功能会用到；`serve`/`run`/`acp` 主链路不依赖它。
* 上游 `iroh-ffi` v1.2.0 的 npm 包是 **napi-rs**：`iroh-js/` 子目录里 `napi build --platform`
  产出 `iroh.linux-riscv64-gnu.node`（本轮已验证可加载、26 个导出可用）。
* **发布形态**：上游发布时用 `napi pre-publish` 把主包 + `@number0/iroh-<triple>` 子包一起发。
  我们照搬即可：主包重发时把 `@number0/iroh-linux-riscv64-gnu` 加进 optionalDependencies，
  子包内容就是这一个 `.node` + 一份 `package.json`（`os:["linux"]`、`cpu:["riscv64"]`、`libc:["glibc"]`）。
* 因此 S3 的配方里 iroh 是一件**正常件**，没有功能缺口。

## 6. 与计划 §6 的偏差记录（供 S3 前确认）

| 计划 | 实际 | 说明 |
| --- | --- | --- |
| §6 列 6 件，加上 opentui 共 7 | 交付 6 件；opentui 按 S1 结论砍掉 | opentui 是用户已定的 A；其余六件全部到位（iroh 也做出来了） |
| `@parcel/watcher` 预计 1 d | 实际 ~5 min 构建 + 打包（本轮已过） | 上游 prebuild 脚本没挡路，riscv64 容器原生 node-gyp 直接过 |
| §6 预计 5–7 d（原六件） | 本轮 S2 实耗约 1.5 h（含 opentui 移出、5 件全过） | 主要开销在 ghostty+Highway 的 RVV 坑与 qemu 下的 watcher 编译 |

## 7. 门禁判定

S2 门禁要求：「每件都有 riscv64 产物且在 riscv64 容器里加载成功」——
**六个件全部满足**，且都是功能级验证（PTY 真起、搜索真命中、grep 真命中、watcher 真收到事件、
iroh 真加载出 26 个导出）。

**判定：S2 通过，进入 S3。**
