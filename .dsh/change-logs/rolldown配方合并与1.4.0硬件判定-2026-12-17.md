# rolldown 两版共用一份脚本；1.4.0 硬件失败仍是环境的 SIGILL

两件事一起记：用户新增的 `rolldown@1.4.0` 真机判定，以及把 1.3.3 / 1.4.0 的配方并成一份。

## 1. `rolldown@1.4.0` 的硬件判定：environment，不是配方问题

```
[install] ... steps/install.sh: line 179: 18126 Illegal instruction \
  ( cd "$CONSUMER" && npm install "$tgz_path" ... )
[physical] verdict=environment rolldown@1.4.0
```

- 崩的是 **npm 进程**（SIGILL，status 132），而且这次崩在 `npm install <本地 tgz>`：
  连 tarball 都已经 pack 好了，只是把它装进 consumer。
- 同一批硬件任务里 `rolldown@1.3.3` 是 ok，1.4.0 死 —— **同一台机器、同一个 job 内**也
  不稳定，与前几轮 `bun`/`codex` 的结论合并起来看，仍是"这台 runner 的 node/npm 会随机
  被 SIGILL 打断"，与包无关（`addon链接与运行器回归` §4、`硬件复验-addon已执行与SIGILL仍随机` §4）。
- 分类是对的：`npm_crashed()` 记 `environment`（exit 10）并明说"机器上的 node/npm 崩了，
  跟这个包无关"，没有把环境故障记成 install 失败。
- 缺的现场还是那三条：循环 20 次看概率、`--jitless` 对照、`dmesg` 里的 `sepc`。

## 2. 把两版配方并为一份（`packages/rolldown/common`）

两版构建同一个 Rust workspace、发同样两个包，差别只有：**per-release 的固定值**、**1.4.0
多出来的 vite 检查**、以及**编译器 pin**（1.3.3 钉 1.100.0 = 镜像默认，1.4.0 钉 1.100.1）。
原来四个脚本各存一份，任何修复都要改两处。现在：

```
packages/rolldown/
  common/commands/{fetch,build,test,verify}       # 唯一一份，不含任何版本号
  1.3.3/{.stat, fetch.env, upstream/, templates/, tests/{package.json,vitest.config.mjs}}
  1.4.0/{.stat, fetch.env, upstream/, templates/, tests/{package.json,vitest.config.mjs,
         extra-test.sh, extra-verify.sh, vite/}}
```

三个机制（`docs/recipe-spec.md` §4 新增规则，§14 是这份的说明书）：

| 差别是 | 放在哪 | 共享脚本怎么拿到 |
| --- | --- | --- |
| 一个固定值（wrapper 的 sha512） | `<ver>/fetch.env` | 从 `RECIPE_DIR` source 进来；缺文件或缺键就报错 |
| tag / URL / 文件名 | 不放 | `version="$(basename "$RECIPE_DIR")"` |
| 多一段测试 | `<ver>/tests/extra-test.sh` | 存在就 **source**（不是另起进程，这样才能用 `$work`/`$fail`） |
| 多一段硬件断言 | `<ver>/tests/extra-verify.sh` | 同上，能用 `physical_check` |
| 编译器 pin | 不放 | 共享 build 直接读检出里的 `rust-toolchain.toml`，只有与镜像默认不同才装 |

为什么用 source 而不是当独立脚本跑：那两段要用上一步的变量（`$work`、`$version`、
`$BINDING_PKG`、`$pkg_dir`）和 `fail` / `physical_check`，独立进程会全部丢掉。

配套的两处框架改动：

1. `RECIPE_DIR` 现在**也**传给 fetch 步（容器内 `/w/<recipe.dir>`）与物理验证步（runner 上
   `${{ github.workspace }}/<recipe.dir>`）。理由相同：共享脚本要能找到版本目录里的数据。
2. `scripts/build_key.py` 把 `fetch.env`（两个层都扫）算进构建键。渲染出来的 fetch 文本对每
   个版本都一样（pin 是它 source 的数据，不在文本里），若不断言，换了 digest 却命中旧缓存。

## 3. 等价性怎么核的

改前改后各渲染一遍，逐文件 diff：

| 渲染产物 | 变化 |
| --- | --- |
| 1.3.3 `steps/build.sh` | 只多出通用 toolchain 块（对 1.100.0 的 pin 是空操作） |
| 1.3.3 `steps/test.sh` | 只多出 6 行 fragment 钩子（1.3.3 无 fragment，等于原样） |
| 1.3.3 `steps/fetch.sh` | 常量改为由目录名/env 推导，字节、URL、校验顺序不变 |
| 1.4.0 `steps/test.sh` | 100 行 vite 段移出成 `tests/extra-test.sh`，原位换成钩子 |
| 1.4.0 `verify.sh`（物理） | 69 行 vite/CSS 段移出成 `tests/extra-verify.sh`，原位换成钩子 |
| 1.4.0 `steps/build.sh` | 与原来一致（toolchain 块现在来自共享版） |

## 4. 钉住的测试与门禁

- `tests/test_render.py::SharedLayerTests`：四步都解析自 `common`（版本目录不得再有
  `commands/`）；共享脚本的**代码行**里不许出现版本号（注释里可以引用实测）；每版各有自己
  的 sha512 pin 且互不相同；共享 test/verify 必须 source fragment；1.4.0 的渲染必须是"调
  fragment"而不是把 vite 块内联；两个 fragment 都过 `bash -n`。
- `tests/test_build_key.py`：改 `fetch.env`（版本层或 common 层）必须换键。
- `tests/test_mirror_usage.py`：共享 fetch 在缺 `RECIPE_DIR` / 缺 `fetch.env` 时**先失败**，
  不做任何网络动作；digest 断言改为"每版有 128 位十六进制 pin"。
- `tests/test_physical.py`：真配方测试改为读**合并后**的 snippet（`rl.resolve_layers`），
  否则读版本目录的旧写法会静默检查不到东西。
- 门禁：**633 tests OK**；`render --check-all` 9 配方 / 2 模板 0 失败；`check_patches.py`
  9 配方 0 问题；golden 已重生成（`bufferutil`/`rolldown` 的 `action.yml` 只差 fetch 步多
  一个 `-e RECIPE_DIR`）。

## 5. 用户侧要做的

1. `rolldown@1.4.0` 的配方改动改变渲染文本 → 下一次 build 会重算构建键并重建（产物不变，
   所以不需要为了这次合并重发 1.4.0；但要不要重发由你按版本策略定）。
2. SIGILL 的现场（§1 三条命令）仍然是这轮硬件验证能变绿的唯一前提：`rolldown@1.4.0` 的
   安装本身没毛病，`npm pack` 都成功了。

## 6. 合并引入的回归：拿 pin 跟"active toolchain"比较（已修，`7a597f5` 之后）

**现象**：13 个包正常，`rolldown@1.4.0` 的两个变体都在 `cargo build`
第一步死在 `error[E0463]: can't find crate for 'core' / 'std'`，并提示
`the riscv64gc-unknown-linux-musl target may not be installed`；日志里**没有**
`[build] installing the pinned toolchain ...` 那一行。

**根因**：`rustup show active-toolchain` **会读工作区的 `rust-toolchain.toml`**：

```
info: syncing channel updates for 1.100.1-x86_64-unknown-linux-gnu
warn: the missing active toolchain `1.100.1-x86_64-unknown-linux-gnu` has been auto-installed
warn: auto-installation is deprecated for most `rustup` commands
1.100.1-x86_64-unknown-linux-gnu (overridden by '/tmp/ws/rust-toolchain.toml')
```

我把它当成"镜像默认工具链"去比，`pin == active` 就判定"不用装"，于是**那次带
`--target` 的安装被跳过**；而 rustup 自己的惰性自动安装只带 **host std**。镜像实测：
`npm-riscv64/toolchain:cross-musl` 默认 1.100.0，pin 1.100.1 自动装好后只有
`x86_64-unknown-linux-gnu` 一个 target —— 两个变体因此同样失败（差异只在 libc，不在版本）。
1.3.3 恰好没暴露，因为它的 pin 就等于镜像默认（本来也不需要装）。

**修复**（`packages/rolldown/common/commands/build`）：不再问"版本对不对"，问 rustup
**这个工具链有没有这个 target 的 std**：

```bash
export RUSTUP_TOOLCHAIN="$toolchain"
if rustup target list --installed --toolchain "$toolchain" 2>/dev/null | grep -qx "$TARGET"; then
  echo "[build] toolchain $toolchain already provides $TARGET"
else
  echo "[build] installing toolchain $toolchain with $TARGET (rustup's lazy install brings only the host std)"
  rustup toolchain install "$toolchain" --profile minimal --target "$TARGET" --no-self-update
fi
```

**镜像内实测**（`docker run npm-riscv64/toolchain:cross-musl`，翻出一个临时 crate 编译到两个 target）：

| 状态 | 结果 |
| --- | --- |
| pin 1.100.1、rustup 只有 host std（= 这次失败的现场） | 装上 `rust-std`，`cargo build --release --target riscv64gc-unknown-linux-{musl,gnu}` 都 `Finished` |
| pin 1.100.0（= 镜像默认，镜像自带 gnu+musl std） | 打印 `already provides`，不安装、不多花时间 |

**回归守卫**：`tests/test_render.py::SharedLayerTests::test_the_shared_build_asks_rustup_for_the_target_not_the_version`
—— 活行里必须有 `rustup target list --installed --toolchain`，且**不许**出现
`rustup show active-toolchain`（注释里讲这个坑可以）。

门禁：**635 tests OK**；`render --check-all` 9 配方 0 失败；golden 只有
`rolldown-1.3.3/steps/build.sh` 变化（1.3.3 也因此从"无 toolchain 块"变成"有，但每次
都打印 already provides"）。
