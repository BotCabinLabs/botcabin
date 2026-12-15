# Contributing / 贡献指南

感谢你对 BotCabin 的兴趣。项目处于 v1.0.0-beta.1 测试版阶段, 欢迎以下类型的贡献。
首次开发请先读 `docs/DEVELOPMENT.md`(环境/测试/打包); 参与社区即表示同意
`CODE_OF_CONDUCT.md`。

## 申请成为协作者

不要求先写代码才能参与。满足以下任一条件即可申请 **Triager**（打标签/复现/
分配 Issue，不能直接推 main）：

- 2 个被合并的 PR；或
- 1 个实质性贡献（新驱动/入口/重要修复）；或
- 长期复现/分类 Issue，经 2 位维护者推荐。

流程与权限边界见 `GOVERNANCE.md`；在 GitHub 打开 **Join request** Issue 模板，
填写贡献链接和可投入时间。维护者 7 天内回复，默认 lazy consensus，通过后发送
仓库 collaborator 邀请。

## 开始之前

- 先读 `docs/DEVELOPMENT.md`(环境/测试/打包)、`docs/PUBLIC-SCOPE.md`
  (公开范围与许可证)和 `GOVERNANCE.md`(加入/权限)。
- 本仓库有一条铁律: **"打通"必须以服务端终态为证据**(余额变化 /
  `checked_in=true` / 文件落盘读回), 代理信号(回复了/点了按钮/没抛异常)
  不算通过。提交新功能时请附同口径证据。

## 开发环境

- Windows 10/11 + Python 3.10+(核心仅依赖 `websockets`);
- 控制台: Node 18+, `cd console && npm install && npm run build`;
- 回归:

```bash
python -m compileall scripts
python scripts/verify_brand.py          # 品牌边界
python scripts/verify_install.py        # 安装自检
python scripts/verify_claims.py run-all # 签到五家(需各 App 在跑)
```

## 提交规范

- 分支: `feat/<主题>` / `fix/<主题>` / `docs/<主题>`;
- 提交信息: 中文或英文均可, 首行 ≤ 50 字, 说清"做了什么+为什么";
- PR 需包含: 变更说明、自测证据(回归输出/截图)、是否触及安全边界。

## 新增执行体

1. 驱动放在 `scripts/<name>_driver.py`, 契约: `visibility()` / `ensure()` /
   `send_and_collect(text, timeout)`(可选 `select_model(name)` / `select_effort(e)`);
2. 在 `agent_registry.json` 或 `plugins/*.plugin.json` 注册(driver 支持
   `cdp` / `generic_cdp` / `module:<driver>` 等);
3. 在 `model_catalog.py` 如实登记模型与推理档位——**没有档位就写空数组**,
   不要编造 low/medium/high;
4. 补一条真机用例并附服务端终态证据。

完整采集/验收流程见 `docs/AGENT-ONBOARDING-SOP.md`；新增后先跑
`python tools/agent_capability_audit.py --agents <name> --strict`，再跑
`python tools/agent_probe.py --agents <name> --stages status,text`。

## 行为准则

友善、就事论事、尊重不同背景; 不接受任何形式的骚扰。维护者有权删除/关闭
违规内容。
