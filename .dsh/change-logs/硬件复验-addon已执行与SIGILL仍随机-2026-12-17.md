# 硬件复验（2026-12-17）：addon 修复在真机上生效；SIGILL 仍是运行器自身

接 `addon链接与运行器回归-2026-12-16.md`：用户在真机 runner 上跑了那份记录里的五条命令，
并把修好的内容推上去又跑了一次 `verify-physical`。下面是这一轮能确认什么、不能确认什么。

## 1. 五条命令读到的事实（与上一轮的猜测对照）

| 读到的 | 含义 |
| --- | --- |
| node 的 `Tag_RISCV_arch` = `rv64i2p1_m2p0_a2p1_f2p2_d2p2_c2p0_ziccamoa1p0_ziccif1p0_ziccrse1p0_zicntr2p0_zicsr2p0_zifencei2p0_zmmul1p0_zaamo1p0_zalrsc1p0_zca1p0_zcd1p0` | node 按 **baseline gc** 编的，**没有 `v`（向量）**，也没有 `zicond`/`zb*` |
| `/proc/cpuinfo` 的 `isa` = `rv64imafdc_zicntr_zicsr_zifencei_zihpm_zca_zcd_zve32f_zve32x_zve64d_zve64f_zve64x` | CPU **有**向量（`zve32f/32x/64d/64f/64x`）；node 声明的那套（`zmmul/zaamo/zalrsc/ziccamoa/ziccif/ziccrse`）都由 `m`/`a` 蕴含 |
| `node -e` 的 gzip/gunzip 压测 | `OK` |
| `npm install bun@1.4.5 --ignore-scripts --registry <group> -g --prefix /tmp/bunprobe` | **成功，`added 2 packages in 17s`** |
| `npm install typescript@5 --registry https://registry.npmjs.org -g` | 成功，7s |

**结论一：上一轮"node 用到了 CPU 没有的指令（向量/zicond）"的猜测被否证。** node 声明的
ISA 是 `/proc/cpuinfo` 的真子集，不存在"缺特性"。同时那台机器上同一类安装命令**手跑成功**，
说明 SIGILL 不是确定性失败。

**结论二：SIGILL 与工作量无关。** 这一轮 codex 死在 `npm pack @openai/codex@0.174.0`
——1 个 5 KB 的 wrapper tarball，几乎不干活——而上一轮 bun/codex 死在大依赖的 install。
崩溃点在同一套 npm 里随机漂移。

## 2. 这一轮 `verify-physical` 的判定

| 包 | 判定 | 说明 |
| --- | --- | --- |
| `bufferutil@4.2.0` | **ok（glibc；musl 未验）** | glibc prebuild 真的 `require()` 成功了 |
| `utf-8-validate@6.0.6` | **ok（glibc；musl 未验）** | 同上 |
| `rolldown@1.3.3` | **ok（glibc；musl 未验）** | 同上 |
| `@openai/codex@0.174.0` | **environment（code 10）** | `npm pack` 被 SIGILL 打断，报"npm 自己死了，与这个包无关" |

**addon 的修复在真机上被证实**：已重发的字节在 node 24 / riscv64 上**能装载并执行**了，
上一轮那条 `libnode.so.115: cannot open shared object file` 不再出现。SIGILL 的分类也按设计
生效了——之前这类会被记成 install 失败（读起来像包坏），现在记 environment 并明说是 npm 死了。
（`bun`、`@tloncorp/tlon-skill` 两段日志这次没贴过来，不看它们不推断。）

## 3. 这一轮暴露的产品缺陷：verify 步把"跑过了"报成"没跑"（已修）

真机日志里有两条自相矛盾的行：

```
[verify] glibc prebuild present; execution is out of scope on this runner
[verify] musl prebuild present; execution is out of scope on this runner
[physical] verdict=ok bufferutil@4.2.0 for glibc (not verified: musl)
```

glibc 那半**明明跑了**（`rc=0`，没有 `exit 14`），却被记成"out of scope"，还写了
`not_executed_glibc` 这个事实。根因是我在 verify 步里的 ABI 推导：

```bash
executed_abi="$(basename "$binding")"   # bufferutil.glibc.node
executed_abi="${executed_abi##*.}"      # node     ← 先把 .node 当成了 ABI
executed_abi="${executed_abi%%.*}"      # node
```

`##*.` 从**最长前缀**处剥，`bufferutil.glibc.node` 直接变成 `node`，于是两个 companion 都
被判成"不是本次执行的 ABI"。修法是把"这台机器能跑哪个 ABI"交给产生 unverified 清单的
**同一个探测器**：`scripts/physical_template.sh` 现在把 `host_libc` 导出为
`PHYSICAL_HOST_LIBC`（紧跟在 `physical_fact libc` 之后），两个 verify 步改为

```bash
executed_abi="${PHYSICAL_HOST_LIBC:-}"
if [ -z "$executed_abi" ]; then      # 手跑本步时的回退：先剥扩展名，再取最后一段
  executed_abi="$(basename "$binding")"
  executed_abi="${executed_abi%.node}"
  executed_abi="${executed_abi##*.}"
fi
```

旧写法 → 新写法的行为对照（`bash` 实测）：

| binding | 旧 | 新 |
| --- | --- | --- |
| `bufferutil.glibc.node` | `node` | `glibc` |
| `utf-8-validate.musl.node` | `node` | `musl` |
| `bufferutil.node`（不带 ABI 标记） | `node` | `bufferutil`（两个都报 out of scope，符合事实） |

钉住的地方：`tests/test_physical.py`（wrapper 导出 `PHYSICAL_HOST_LIBC`，且必须在
`physical_fact libc` 之后）与 `tests/test_render.py::AddonLinkageTests`（两个 verify 步都
用该变量，且回退必须先剥 `.node` 再取段）。门禁 624 tests OK。

## 4. SIGILL 还剩下什么（下一条命令该打哪）

到这里能排除的：CPU 缺特性（§1 第一行）、zlib 路径、大负载（§1 第二行）、包本身（出事的
都是 npm 进程，且手跑同类命令成功）。剩下的假设与对应的判别命令，按性价比排：

1. **JIT 生成坏码（随机性最像它）**——同一命令循环 20 次看概率，再用 `--jitless` 做对照：
   ```
   for i in $(seq 20); do
     npm pack @openai/codex@0.174.0 --registry <group> --loglevel error >/dev/null 2>&1 \
       || echo "fail at iteration $i (status $?)"
   done
   NODE_OPTIONS=--jitless npm pack @openai/codex@0.174.0 --registry <group> --loglevel error
   ```
   循环有失败而 `--jitless` 全过 → 指向 riscv64 的 JIT；两者都继续失败 → 与 JIT 无关。
2. **拿现场**（容器里多半要 root）：`dmesg -T | grep -iE 'illegal|sepc|trap' | tail`，
   内核会打出违例 PC，能直接看出落在 node 的哪个段、哪条指令。
3. **确认"看到的 CPU"是不是"真在跑的 CPU"**：容器里的 `/proc/cpuinfo` 是宿主的视图，
   而 `Tag_RISCV_arch` 声明的是 baseline；如果这台 runner 是 VM/模拟环境（例如宿主带向量、
   客户机被配置成不同 hart），SIGILL 就可能是模拟层的锅——`cat /sys/devices/system/cpu/...`
   或 VM 的控制台信息能确认。
4. 如果 1–3 都指向 node 自身，就把这一条交给 node 的 riscv64 侧（本仓库这边没有可改的东西：
   我们的产物不会在 npm 进程里引起 SIGILL）。

## 5. 顺带记下的一处表述（未改）

物理报告的 `ident` 对 codex 渲染成 `@openai/codex@0.174.0 [musl]`（`[musl]` 来自**构建**
变体），而同一份报告里 `variants.verified` 是 `glibc`。两条信息都对（一个说"这是 musl
构建的 payload"，一个说"这次在 glibc 上验过"），但并排放容易读混。改它要动 artifact 命名与
build key，收益太小，先记在这里。

## 6. 仍未闭环（用户侧）

1. SIGILL 的现场：§4 的四条命令（尤其是 dmesg 的 sepc 与 `--jitless` 对照）。
2. `bun`、`@tloncorp/tlon-skill` 这次的判定行（以及 tlon-skill 的 `$WORK/pack.json`）。
3. 上一轮遗留：`dev` 推送、两次彩排、musl 运行器、两次 musl 发布验收；跨镜像 OCI 标签可选，
   而 addon 那两个包的重发已经是闭环（本次判定为 ok）。
