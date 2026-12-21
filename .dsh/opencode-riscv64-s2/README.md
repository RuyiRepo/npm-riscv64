# S2 产物留档：六件原生件的 riscv64 构建（2026-12-18）

对应报告：`.dsh/change-logs/opencode-riscv64-S2-原生件重建-2026-12-18.md`
验证脚本：`.dsh/tmp/oc-s2/verify-all.sh`（一条命令复跑全部六项检查）

## 这里的补丁

| 文件 | 作用对象 | 内容 |
| --- | --- | --- |
| `process-daemon-buildrs-riscv64.patch` | opencode `packages/process-daemon/build.rs` | TARGET→zig target 映射加 `riscv64gc-unknown-linux-gnu => riscv64-linux-gnu` |
| `ghostty-highway-riscv64.patch` | ghostty `pkg/highway/build.zig` + `src/build/SharedDeps.zig` | riscv64 上关掉 Highway 的 RVV 目标（Zig 的 clang 没有 `__builtin_rvv_vsetvlimax`） |
| （无补丁文件）fff | fff 发布物里的 `dist/index.js` | `normalizeArch` 加 `riscv64`；`TRIPLE_TO_NPM_PACKAGE` 加 `riscv64-unknown-linux-gnu → @ff-labs/fff-bin-linux-riscv64-gnu`；已随配方落到 `packages/@ff-labs/fff-bun/0.10.5/commands/build` |

> fff 的这处改动是从**已安装的 npm 包**里改出来的（`node_modules/@ff-labs/fff-bun/{src/platform.ts,dist/index.js}`），
> 所以这里没有 git diff，目录里也不再留一个空文件；改法就是上面那两处，S3 的配方会对发布物做同样两处替换并断言命中。

## 各件的构建要点（配方要照抄的）

| 件 | 镜像 | 命令 | 备注 |
| --- | --- | --- | --- |
| ripgrep 16.0.0 | `toolchain:cross-musl` | `RUSTFLAGS="-C target-feature=+crt-static -C strip=symbols" cargo build --release --target riscv64gc-unknown-linux-musl -p ripgrep` | 静态 musl；**必须**同时给 `+crt-static` 和 `strip=symbols`（GNU strip 会把静态 PIE 弄坏，实测 segfault） |
| `librust_pty` | `toolchain:cross` | `cargo build --release --target riscv64gc-unknown-linux-gnu`（bun-pty 的 `rust-pty/`） | cdylib，8 个符号；无源码改动 |
| `opencode-pty` | `toolchain:cross` + Zig 0.16.0 + ghostty 源码 | `GHOSTTY_SOURCE_DIR=… OPENCODE_ZIG_CPU=baseline cargo build --release --target riscv64gc-unknown-linux-gnu` | build.rs 会调 `zig build` 编 ghostty-vt；需 `ZIG_GLOBAL_CACHE_DIR` 可写、`RUSTUP_TOOLCHAIN=1.100.0` 覆盖仓库里 pin 的 1.90 |
| `libfff_c.so` | `toolchain:cross` | `cargo build --release -p fff-c --target riscv64gc-unknown-linux-gnu` | cdylib，90 个 `fff_*` 导出 |
| `watcher.node` | riscv64 容器原生 | `npm install --build-from-source @parcel/watcher@2.5.1` | node-gyp；qemu 下约 5 min |
| `iroh.linux-riscv64-gnu.node` | `toolchain:cross` | `npx napi build --platform --release --target riscv64gc-unknown-linux-gnu`（`iroh-ffi/iroh-js`） | napi-rs；发布时用 `napi pre-publish` 的子包形态 |

## 三条最容易踩的坑

1. **静态 PIE 不能用 GNU strip**：`strip --strip-unneeded` 会把 ripgrep 的静态 PIE 破坏成 segfault，
   用 `-C strip=symbols` 让 rustc 在链接期剥。
2. **musl 交叉工具链在 `toolchain:cross-musl` 里**，不在 `toolchain:cross`；后者的
   `CARGO_TARGET_RISCV64GC_UNKNOWN_LINUX_MUSL_LINKER` 指向一个不存在的路径，报错会是
   「linker not found」而不是缺库。
3. **ghostty 的 RVV**：`pkg/highway/build.zig` 和 `src/build/SharedDeps.zig` 两处都要关，
   只改一处会继续在 `src/simd/*.cpp` 上失败（那是 ghostty 自己的 C++ 在 include highway 头）。

## 产物哈希（前 16 位）

| 件 | sha256 |
| --- | --- |
| ripgrep tarball | `9dd4034b33af4220` |
| `librust_pty.so` | `d4ade80a17e1fd87` |
| `opencode-pty` | `e321dc77279a6db2` |
| `libfff_c.so` | `3fd6e4517f444518` |
| `watcher.node` | `5b8029ca2cf32497` |
| `iroh.linux-riscv64-gnu.node` | 生成于 `.dsh/tmp/oc-s2/iroh120/iroh-js/` |
