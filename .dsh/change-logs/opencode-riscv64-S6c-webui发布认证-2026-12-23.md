# S6c：把 bundle 发进注册表 —— 认证这一段（2026-12-23）

S6b 交付的接线本身没有问题，卡住的是 W4 那一步：把 `opencode-web-archive@2.6.3` 推上
`npm-riscv-local`。前后四次尝试全部停在 npm 的 `ENEEDAUTH`，这份记录写的是那四次分别留下了什么、哪些
判断被证据推翻、以及最后选的通道为什么是它。

## 1. 四次尝试各留下了什么

| 次 | 改动 | 结果 | 留下的信息 |
| --- | --- | --- | --- |
| 1 | 默认 `dry_run: true` 的 dispatch job | 用户按默认值跑 → 打出 `WEBUI_INTEGRITY=sha512-dQcF…` | 注册表里 `opencode-web-archive` 三处全 404（元数据/组/tarball）→ 是 dry run，不是发布 |
| 2 | 去掉默认 dry run、加回读断言 | `npm error code ENEEDAUTH` + `need auth … npm-riscv-local` | dry run 不该打印可 pin 的行；pin 只能来自注册表 |
| 3 | 改为发布目录 + 认证写 userconfig 与 `.publish/.npmrc` + `/-/whoami` 探针 | 同样 `ENEEDAUTH`，`/-/whoami` 回 200 | 凭据能出去（curl 侧），npm 侧仍是那句话 |
| 4 | 命令行 `--//host/repo/:_auth=<base64>`，复用上次 artifact | 同样 `ENEEDAUTH` | 见下节：`need auth` 的两种含义无法从日志区分 |

## 2. 关键测量：`ENEEDAUTH` 不可判读

在本机对同一个注册表用**故意写错的密码**做一次真发布尝试，输出与 CI 里的**逐字相同**：

```
npm error code ENEEDAUTH
npm error need auth This command requires you to be logged in to https://forgestash…/npm-riscv-local
```

也就是说这条错误同时覆盖：

1. 注册表拒绝了凭据（密码错、账号无该仓库发布权限、令牌过期）；
2. npm 根本没有找到凭据配置。

两者都**不打印任何 `npm http fetch` 行**，`npm whoami` 对错误密码同样回 `ENEEDAUTH`，而该注册表的
`/-/whoami` 对**错误密码**也回 200（实测 `-u alice:wrong` → 200）。所以：探针 200 只能证明"头发出去
了、形状对"，不能证明凭据有效；`need auth` 也不能证明配置没被读到。

**教训**：连续三轮里，每一轮我都在用这个不可判读的信号做判断，等于在赌。真正该做的是换掉那个信号源。

## 3. 最后一次改动（选择一个会说话的音道）

- npm 仍走第一位，但**失败后**用 `curl` 把同一个 tarball 再发一次。curl 打印的是**注册表自己的话**
  （`authentication required` / `not allowed` / `version already exists` / 具体 error 字段），而不是
  npm 的两义性结论。它 PUT 的文档就是 `npm publish` 发的那份（CouchDB 风格，tarball base64 放在
  `_attachments` 里）——本地探针注册表能解码它，所以这条路径有测试。
- 无论谁成功，**pin 的值都取自注册表回读**（`npm view <name>@<ver> dist.integrity`）；与本地打包摘要
  不同只打警告，因为消费者被校验用的是注册表那份。
- 顺带：`auth_dart()` 收进 `scripts/auth_function.sh`，配方渲染出的发布步骤与本脚本共用同一处 key 拼法
  （golden 已重生成）。

## 4. 复用已构建 artifact（用户提的第二个问题）

`webui-publish.yml` 增加 `reuse_run_id` / `reuse_artifact`：填某次成功 run 的 id，就下载它的
`opencode-webui-*` 工件、走 `--from-dir` 发布，**不重建**（15~30 分钟 → 1~2 分钟）。三道保险：

- `--from-dir` 会校验版本、资产清单与逐文件摘要，不对的包不会发出去；
- 下载来的旧 `webui-integrity*.txt` 先删掉——summary 的 "Published / DRY RUN" 结论必须只反映这一次；
- `--source ci`：工件只由 CI 产出，manifest 里那句 `source: ci` 保持诚实（日志会注明"stamping
  source=ci over a bundle this run did not build"）。

## 5. 结果：curl 一发成功（201），npm 从头到尾是错的

第五次（复用上次 artifact、不重建）的日志：

```
[webui] npm 11.21.3, node v24.24.0, userconfig /home/runner/work/_temp/webui/.npmrc
[webui] npm whoami could not confirm the credential:  npm error code ENEEDAUTH …
npm error code ENEEDAUTH …                       ← npm publish
[webui] uploading the same tarball with curl to hear the registry itself:
[webui] curl PUT https://…/npm-riscv-local/opencode-web-archive -> 201
[webui] the registry said: {"ok": true}
```

**上传成功**。npm 11.21.3 / node 24 那条路是客户端侧的问题，与凭据、权限、仓库都无关；同一份凭据、
同一个 tarball、同一秒，curl 拿到 201。这也解释了前四次为什么"看起来像权限问题"：npm 的
`need auth` 从来不区分。

随后两点实测：

1. **回读那次是假失败**。`npm view … dist.integrity` 在这个 Nexus 上返回空——它给的 packument 里
   `dist` 只有 `tarball`，没有 `integrity`/`shasum`。我先前的读回断言把"注册表没这个字段"当成
   "发布没成功"。已改为**下载注册表提供的 tarball 再算 sha512**（更严格，也是这个仓库支持的形式），
   `dist.integrity` 只作兜底。
2. **落地的东西是真的**。从组仓下载 `opencode-web-archive-2.6.3.tgz`：40,555,719 B（与 CI 日志
   里 `npm notice integrity: sha512-DPo2UyJHYe5nL…` 完全一致），解包后
   `webui_bundle.py check --expect-version 2.6.3` 通过，指纹 `sha256:6454bde0…`（与 CI 构建日志一致）。

## 6. 收尾：pin 固定 + 交接作业退场

- `packages/opencode/2.6.3/commands/fetch`：`WEBUI_INTEGRITY="sha512-DPo2UyJHYe5nLX8jxJMSMi6/XLsh
  aeJafrm/3CM/NAs3Nd3MjDRGaPrZVb4dR3/wpvhl12DwKpn7hEDxGo0xWw=="`。
- **用配方自己的代码验证**（不是另写一份）：把 `fetch_package` 与 `stage_webui` 从 `commands/fetch`
  里原样取出，在 harness 里指向真实组仓跑了一遍 —— 下载 → sha512 比对 → 解包 →
  `webui_bundle.py check` 全过，`200` 与 `198 asset(s)`、指纹一致。pin 为空时它按设计报
  `no web UI bundle … WEBUI_REQUIRED=1` 并退出 1（两条分支都验过）。
- `build.yml`：删除 x64 `webui` 作业与三个交接步骤，`build.needs` 退回 `[detect]`。**20~35 分钟的
  等待消失**；`webui-publish.yml` 保留，供下一个版本首发或复用某次 run 的工件重发。
- 门禁：727 单测 OK、actionlint 干净。

## 7. 这条链上仍然靠人的地方

只有一个：`dist.integrity` 缺失时以"下载后自算"为准，这意味着 pin 的可信度等于**下载那一刻**的通道
（HTTPS + 组仓）。这在设计上是可接受的（fetch 自己也是这么下载的），但它意味着 pin 不是注册表签名的
证词，而是"我下到的东西就是它"。

门禁：729 单测 OK、actionlint 干净。

## 8. 我自己造成的一次回归（同一晚，已修）

删交接步骤时用的正则是"注释块 + `- name: <步骤>`"，其中 `Require the web UI bundle` 那段前面挂着
"本作业只构建一个 ABI、不交付"的整段说明，而 `(?:      #.*\n)*` 把那段说明连同**它后面的两个步骤**
一起吃掉了：`Run composite action` 和 `Upload build artifact` 也消失了。

后果的形状值得记住：**作业仍然报成功**。剩下的步骤（渲染 action、打 tree）都跑通了，而真正干活的步骤
根本不存在；唯一的症状是最后 `Pack build tree` 报 `tar: src: Cannot open: No such file or directory`
——一个看起来像"打包脚本有问题"的错误，实际是"什么都没构建"。

修法：从上一版按字节恢复这两个步骤与那段说明，并确认整份文件除三段交接步骤（46 行）外与上一版逐字一致。

**测试为什么没拦住**：我加的测试只断言"消失的东西消失了"，看不见"多余消失的东西"。补了一条反向的：
`test_removing_the_hand_off_did_not_remove_the_work` 命名**必须留下**的四个步骤及其顺序（渲染 →
跑 action → 传工件 → 打 tree → 传 tree），并检查 `Pack build tree` 打包的正是 action 产出的 `src/`。
把 action 步骤临时删掉验证过：这条测试会红。

门禁：728 单测 OK、actionlint 干净。
