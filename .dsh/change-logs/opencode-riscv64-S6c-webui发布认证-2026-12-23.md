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

## 5. 现在还没验证的那一格

**没有一次成功的真发布**，因此 `WEBUI_INTEGRITY` 仍是空串，`build.yml` 的 `webui` 作业也还没删。
两条路都指向同一次运行：若 curl 路径成功 → pin 它的回读值、删掉 20~35 分钟的等待；若 curl 也被拒 →
注册表的响应体会写明是认证、权限还是版本冲突，那是**最后一层**还需要人（在 Nexus 侧核对账号对
`npm-riscv-local` 的发布权限）的地方，而不是继续在脚本里猜。

门禁：729 单测 OK、actionlint 干净。
