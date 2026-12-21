# opencode riscv64 S1 阻塞：TUI 需要 JIT，而 bun 端口没有 JIT（2026-12-18，待决策）

> 状态：**阻塞，等用户决策**。S1 的门禁要求"最小 TUI 在 qemu 里能画屏、能退出"，
> 实测**达不到**，且原因不在我们的构建，而在**运行时**：riscv64 的 bun 端口没有 JIT，
> 而 `bun:ffi` 的**回调**（native → JS）必须有 JIT。opentui 初始化时就会注册回调（日志回调是硬编码的）。
>
> 这不是"再试一次就行"的问题：环境变量、编译产物、官方 ff 调用形式都试过了，结论稳定。

## 1. 实测证据（都可复跑）

### 1.1 端口能力分界线：普通 FFI 调用可以，回调不行

```console
$ docker run --rm --platform linux/riscv64 -w /work ... 'export LD_LIBRARY_PATH=/bunport/lib; /bunport/bun run cb-probe.ts'
plain_ffi_call_ok 1                                   # dlopen libc + getpid → 1   ← 可以
jscallback_failed: bun:ffi requires the JIT           # new JSCallback(...)        ← 不行
```

同一份探针在 x64 官方 bun 1.4.5 上两项都是 OK。

### 1.2 不是环境变量能救的

| 尝试 | 结果 |
| --- | --- |
| `BUN_JSC_useJIT=1` | `bun:ffi requires the JIT` |
| `JSC_useJIT=1` | 同上 |
| `BUN_JSC_useBaselineJIT=1` / `BUN_JSC_useDFGJIT=1` | 同上 |
| 编译产物（`bun build --compile --target=bun-linux-riscv64` 后运行） | 同上（普通 FFI 调用仍然成功） |

说明 JIT 是**编译期关闭**（端口 README 也写明 JSC LLInt/IPInt，无 JIT），不是运行期开关。

### 1.3 opentui 无法回避回调

`@opentui/core@0.9.18` 的 bun 分发里共有 8 处 `createCallback(...)`，其中**初始化即注册**的有：

* `setLogCallback`（日志回传，`if (isWorkerRuntime) return` 之外无条件执行）；
* 输入事件分发（键/鼠标/粘贴）、`ot_scene_set_hooks`；
* Yoga 的 measure / dirtied 回调（布局每帧都要）；
* native span feed 回调。

因此不是"某个可选特性用不到就不用"，而是**库一初始化就失败**：

```console
$ ... /bunport/bun run smoke.ts
error: Failed to initialize OpenTUI render library: bun:ffi requires the JIT
    at resolveRenderLib2 (@opentui/src/zig.ts:10504:3)
    at new NativeSession2 ... at createCliRenderer2 ...
```

### 1.4 对照实验：我们的产物与补丁本身是对的

同一份 `smoke.ts` + 同一套 JS 补丁 + 我们交叉出的 `libopentui.so`（x64 版替身）在 qemu 之外（x64）跑：

```console
╭──────────────────riscv64───────────────────╮
│ opencode/riscv64 smoke                     │
│ libopentui.so is native riscv64            │
╰────────────────────────────────────────────╯
SMOKE_OK {"frames":24}
```

即：**渲染管线、平台包约定、JS 补丁都没问题**，唯一的拦路虎是 JIT。

## 2. S1 已经拿到的、不受此阻塞影响的结果（可复用，不白干）

| 项 | 结果 | 证据 |
| --- | --- | --- |
| riscv64 静态 FFmpeg | **成功**：FFmpeg 9.0.2 最小化构建，333 个 RISC-V 目标文件（`UCB RISC-V, RVC, double-float`），耗时 **47.7 s** | `.cache/ffmpeg/prefix/riscv64-linux/` |
| riscv64 `libopentui.so` | **成功**：`zig build -Dlibrary-target=riscv64-linux-gnu.2.27 -Drequire-video`，耗时 **3 min 02 s**；未 strip 38 MB，strip 后 **6.72 MB**；`NEEDED` 只有 libc/libm/pthread/dl（FFmpeg 静态进库） | `packages/native/lib/riscv64-linux/` |
| 加载验证 | 在 riscv64 容器里 `ldd` 全绿、`dlopen` + 取到 `ot_context_create`/`ot_context_destroy` 符号 | `DLOPEN_OK function function` |
| 上游需要改的三处 + glibc pin | `build-ffmpeg.ts`（arch 联合 + target 表 + `--arch=riscv`）；`build.zig`（`SUPPORTED_TARGETS` + `ffmpegTargetName` 的 `.riscv64`）；**glibc 必须 ≥2.27**（2.17 在 riscv64 上 zig 直接缺 `sys/types.h`） | diff 在 `oc-s1/opentui` |
| 端口侧有效 glibc 底线 | bun 端口本身要到 **GLIBC_2.38**（`libicu*.so.74` 到 2.38），opentui 的 2.27 不构成瓶颈 | `objdump -T bun` |
| H 两段链路约束 | ① 需要 `bun install --os='*' --cpu='*' --libc='*'` 才能让 opentui 的 12 个平台 import 在打包期解析成功；② 编译期必须把 8 个非本平台包 `external`，否则产物会多带 ~68 MB 的别家 `.so`（实测每个 7–9.4 MB） | `sm3` 实验 |
| bun 从组仓库装 | x64 `@oven/bun-linux-x64@1.4.5` 与 riscv64 端口都实测可用（`bun --version → 1.4.5`） | 附录 A10 |
| 环境坑（对配方有用） | 容器内以 root 解包上游 tarball 需 `TAR_OPTIONS=--no-same-owner`；`zig` 需要可写的 `ZIG_GLOBAL_CACHE_DIR`（默认 `/root/.cache` 只读） | 本轮踩到 |

## 3. 影响面：哪些还能用，哪些不能

| 能力 | 需要 bun:ffi 回调？ | 在这些端口上 |
| --- | --- | --- |
| **TUI（`opencode` 默认前端，opentui）** | **是**（初始化即注册） | **不可用** |
| `opencode serve`（HTTP API + 浏览器 Web UI） | 否（`serve.ts` 不 import `@opencode/tui`） | 可期（待跑通验证） |
| `opencode run <prompt>`（无头） | 否（只 import `@opencode/tui/mini/tool` 这类纯 TS 辅助） | 可期 |
| `opencode acp`（编辑器集成） | 否（同上） | 可期 |
| 内置终端（bun-pty） | **否**：只用普通 FFI 调用 + 轮询 `bun_pty_read`，没有 JSCallback | 可期 |
| `@opencode/pty` 守护进程 | 否（本来就是独立进程 + stdio） | 可期 |

结论：**TUI 死了，headless/服务端活着**。

## 4. 选项

| 选项 | 做什么 | 工作量变化 | 代价 |
| --- | --- | --- | --- |
| **A 缩范围：只发 headless** | 交付 `opencode serve` / `run` / `acp` 的 riscv64 支持，TUI 明确写进"不支持"；S2 里 opentui 一件整体砍掉 | 8–12 人日 → **约 4–6 人日**；每次里程碑少 2–3 人日（不用再重建 Zig/FFmpeg） | 没有交互式 TUI；用户得用浏览器或编辑器接入 |
| B 换一个带 JIT 的 riscv64 bun | 本仓不可控（端口是单维护者的 JSC 移植，JIT 是编译期关闭） | 不可估 | 不在我们能做的范围内 |
| C 等上游 `cli-rs`（Rust TUI） | 一旦它进 npm 分发，riscv64 变成"cargo 交叉 + 原生 TUI"，反而最简单 | 未知（现在只有 GitHub prerelease） | 时间不可控；但本轮 S2 的 Rust 交叉经验可直接复用 |
| D 按原计划硬上 TUI | — | — | **已证伪，不可行** |

## 5. 我的建议

**A**（并把 C 记为观察项、把已完成的 opentui/FFmpeg 成果保留在案，等 B/C 有变化时可直接复用）。
理由：A 能交付真正可用的东西（服务端 + 浏览器 Web UI + 编辑器集成 + 无头 agent），
不引入不可控依赖；而 opentui 那一半工作量虽已完成大半，但**只要端口没 JIT，怎么修都没用**。

需要你决定：**A / A+观察 C / C 等待 / 其他**。在你答复前我不继续 S1 之后的任何阶段。
