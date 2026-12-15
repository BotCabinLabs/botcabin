# Governance / 协作与加入机制

BotCabin 是一个本地优先、非官方的开源项目。目标是让新协作者**有明确路径加入**，
让权限与责任匹配，而不是靠私聊或口头授权。

## 1. 角色

| 角色 | 权限 | 如何获得 |
|---|---|---|
| **User / 用户** | 使用、提 Issue、参与 Discussions | 无需申请 |
| **Contributor / 贡献者** | 提交 PR、认领 `good first issue` | 提交被合并的 PR |
| **Triager / 协作者** | 打标签、分配/关闭 Issue、复现问题；**不能直接推 main** | 申请 + 维护者确认 |
| **Maintainer / 维护者** | 合并 PR、管理 Release/安全/仓库设置 | 长期贡献 + 维护者投票 |

## 2. 申请成为协作者（Triager）

满足任一条件即可申请：

- 至少 **2 个被合并的 PR**（代码/文档/测试均可）；或
- 1 个实质性贡献（新执行体驱动、入口、重要修复），并经维护者确认；或
- 长期复现/分类 Issue、帮助用户，经 2 位维护者推荐。

申请方式：

1. 阅读 `CODE_OF_CONDUCT.md`、`CONTRIBUTING.md`、`docs/DEVELOPMENT.md`；
2. 打开 **Join request** Issue 模板，填写 GitHub 用户名、贡献链接、可投入时间、
   想参与的方向；
3. 维护者在 **7 天内**回复；默认采用 lazy consensus，超过半数维护者无异议即通过；
4. 通过后由维护者发送仓库 collaborator 邀请（Triage 权限），并加入
   `@botcabin/triagers` 团队（如使用组织）。

## 3. 权限边界

- `main` 受分支保护：**禁止直接 push**，必须 PR + 至少 1 个维护者 approval +
  CI 全绿 + 对话解决。
- Triager 不能修改仓库设置、不能发 Release、不能改安全策略。
- Maintainer 必须开启 2FA；Release/安全相关变更需至少 2 位维护者同意。
- 所有协作者必须遵守 `CODE_OF_CONDUCT.md`；安全漏洞走私密报告，不走公开 Issue。

## 4. 评审与响应

- PR 尽量在 **3 个工作日内**给出首次反馈；
- 安全报告：3 个工作日内确认，7 天内给出评估；
- 长期不活跃（>90 天）的 Triager 权限可转为 Emeritus，保留贡献记录；
- 严重违反 CoC 或安全边界：暂停/移除权限，并记录原因。

## 5. 仓库设置清单（维护者）

GitHub 仓库创建后，维护者需要完成：

- [ ] 开启 Issues、Discussions、Private vulnerability reporting；
- [ ] 关闭 Wiki（文档统一放 `docs/`）；
- [ ] `main` 分支保护：Require PR、1 approval、CI `checks`、对话解决、
      禁止 force push、管理员同样适用；
- [ ] 开启 Dependabot alerts / security updates；
- [ ] 创建标签：`bug`、`enhancement`、`good first issue`、`join-request`、
      `security`、`needs-repro`；
- [ ] 创建团队/权限：`triagers`（Triage）、`maintainers`（Maintain）；
- [ ] 在 `README`/Release 中公开本文件与申请入口。

## 6. 维护者

当前维护者列表在仓库创建后补充（GitHub 用户名 + 负责方向）。在列表建立前，
由仓库所有者代为履行维护者职责。
