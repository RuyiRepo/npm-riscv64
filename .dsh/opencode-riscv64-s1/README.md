# S1 产物留档：riscv64 的 opentui 交叉构建与平台包约定（2026-12-18）

> 为什么留档而不是直接落配方：S1 门禁被运行时阻塞——bun 的 riscv64 端口没有 JIT，
> `bun:ffi` 的 native→JS 回调不可用，opentui 初始化即失败，**TUI 在可预见范围内跑不了**
> （详见 `.dsh/change-logs/opencode-riscv64-S1-阻塞-TUI需要JIT-2026-12-18.md`）。
> 用户决定走方案 A（只发 headless），因此这些产物**暂不进配方**，但一旦端口有 JIT
> 或上游 `cli-rs`（Rust TUI）进 npm 分发，下面的东西可以直接用，不必重做。

## 这里有什么

| 文件 | 用途 |
| --- | --- |
| `opentui-riscv64.patch` | 对 `anomalyco/opentui` **v0.9.18** 的三处改动，`git apply -p1` 直接可用 |
| `patch-core-dist.mjs` | 对**已发布** `@opentui/core@0.9.18` 分发的两处 JS 改动（平台识别 + riscv64 平台包 import） |
| `platform-package/` | riscv64 平台包的最终形状（`index.bun.js` 用 `with { type: "file" }` 让编译产物内嵌 .so） |
| `smoke.ts` | 最小 TUI 冒烟（x64 上实测通过：画屏 + `SMOKE_OK {"frames":24}`） |

## patch 的三处实质

1. `packages/native/build.zig`：`SUPPORTED_TARGETS` 增加 `riscv64-linux-gnu.2.27`；`ffmpegTargetName` 增加 `.riscv64 => "riscv64"`。
2. `packages/native/scripts/build-ffmpeg.ts`：`arch` 联合加 `riscv64`、target 表加 `riscv64-linux`、`--arch=` 传 FFmpeg 的规范名 `riscv`（它会自己 `check_64bit`）。
3. **glibc 必须 ≥ 2.27**：上游给 x86_64/aarch64 pin 的是 2.17，riscv64 用 2.17 时 zig 直接报 `sys/types.h not found`。2.27 是 riscv64 支持 glibc 的起点；实际运行底线由 bun 端口决定（要到 `GLIBC_2.38`）。

## 实测数字（2026-12-18，x64 宿主交叉）

| 步骤 | 命令 | 结果 |
| --- | --- | --- |
| Zig | `zig-x86_64-linux-0.17.1.tar.xz`，sha256 `3581863e…`（与上游 `setup-zig` 的 pin 一致） | 0.17.1 |
| 静态 FFmpeg | `bun packages/native/scripts/build-ffmpeg.ts --target=riscv64-linux` | **47.7 s**，333 个 RISC-V 目标文件（`UCB RISC-V, RVC, double-float`） |
| libopentui.so | `zig build -Dlibrary-target=riscv64-linux-gnu.2.27 -Drequire-video -Doptimize=ReleaseFast` | **3 min 02 s**；未 strip 38 MB → strip 后 **6.72 MB**；`NEEDED` 仅 libc/libm/pthread/dl |
| 加载 | riscv64 容器内 `ldd` + `dlopen` 取 `ot_context_create`/`ot_context_destroy` | `DLOPEN_OK function function` |
| 宿主 FFmpeg | 还需 `--target=x86_64-linux` 与 `--target=x86_64-linux-musl` 两个 prefix（`-Drequire-video` 会连 host test 目标一起要求） | 2 min 47 s（两个） |

## 环境坑（落配方时会再遇到）

* 容器里以 root 解包上游 tarball：需要 `TAR_OPTIONS=--no-same-owner`，否则 `tar` 因 `Cannot change ownership to uid 1000` 整步失败；
* zig 需要可写缓存：`ZIG_GLOBAL_CACHE_DIR` / `ZIG_LOCAL_CACHE_DIR` 指向工作区（默认 `/root/.cache/zig` 在只读挂载上）；
* 宿主 `strip` 不认识 RISC-V，strip 要在 riscv64 容器里做（或 `zig objcopy`）；
* FFmpeg 的 `--disable-everything` 最小集（mov demuxer + h264/aac）在 riscv64 上无 asm 问题，未开 RVV。

## H 两段链路的约束（与 TUI 无关，headless 同样适用）

1. **打包期要能解析 12 个平台 import**：opentui 的分发里是 12 条字面量 `await import("@opentui/core-<os>-<arch>")`；只装本平台包会直接 `Could not resolve`。做法：`bun install --os='*' --cpu='*' --libc='*'`（实测装出 9 个平台包，打包通过）。
2. **编译期必须外部化非本平台的 8 个包**：否则它们的 `.so`（每个 7–9.4 MB）会被 `with {type:"file"}` 一起内嵌，产物凭空多 ~68 MB。做法：`--external @opentui/core-<其他平台>`（对应到上游 `Bun.build({external})` 的补丁）。
3. 组仓库 `bun@1.4.5` 与 `@oven/bun-linux-x64@1.4.5` 可直接装（x64 段）；riscv64 段用端口二进制（`LD_LIBRARY_PATH` 指到它的 `lib/`）。

## 恢复使用的前提

* bun 的 riscv64 端口带 JIT（`new JSCallback` 可用）；**或**
* 上游 `cli-rs` 的 Rust TUI 进 npm 分发（那时 TUI 不走 bun:ffi，这一整套 opentui 交叉反而可能用不上，但 `opentui-riscv64.patch` 对 cli-rs 的 Zig 构建仍可能有用）；
* 届时验证顺序：`dlopen` 探针 → `smoke.ts` 解释执行（qemu）→ H 两段编译产物运行。
