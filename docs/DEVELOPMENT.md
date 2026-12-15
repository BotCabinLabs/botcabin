# 开发与协作指南（DEVELOPMENT）

> 面向第一次参与 BotCabin 的开发者。目标：**30 分钟内能改代码、跑测试、从源码运行**。
> 本仓库只包含程序源码；打包、发布与官网工具由维护者私有维护，不在仓库内。

## 1. 环境

| 组件 | 版本 | 用途 |
|---|---|---|
| Windows | 10/11 | 产品只支持 Windows |
| Python | 3.10+（开发机建议 3.12） | 守护/控制台/驱动 |
| Node.js | 20+ | 构建 Vue 控制台 |
| Git | 2.40+ | 协作 |

核心 Python 依赖只有 `websockets==12.0`（见 `requirements.txt`）。

## 2. 首次从源码运行

```bat
git clone <repo> botcabin
cd botcabin
python -m pip install -r requirements.txt
cd console
npm ci
npm run build
cd ..
python scripts/configure_token.py
```

打开 `http://127.0.0.1:8877/console/`。
没有小智设备也可以直接用「新建任务」或 MCP 入口。

> 不要提交 `config.json`、真实令牌、`data/`、`dist/`、`build/`、`vendor/`、
> `bench/`；`.gitignore` 已覆盖。

## 3. 测试与自检

```bat
python -m compileall scripts
python -m unittest discover -s tests -v
python scripts/verify_brand.py
python scripts/verify_install.py
```

- `tests/` 是 GUI-free 契约测试（版本/品牌/入口/安全闸/清单/MCP）。
- `verify_claims.py run-all` 需要本机执行体已登录并在运行；不属于 CI。
- 改 `console/src` 后必须重新 `npm run build`，否则源码运行会带旧界面。

## 4. 代码地图

```text
scripts/
  configure_token.py   控制台/API/签到调度/静态资源服务
  relay.py             语音隧道守护 + 周期任务 worker
  agent_router.py      入口 → 执行体路由（统一安全闸）
  task_executor.py     安全闸/意图分类/本机动作
  task_queue.py        语音任务队列（落盘/确认/完成）
  task_state.py        任务状态机（控制台/MCP 共用）
  mcp_server.py        MCP 控制面（9 tools）
  recurring.py         定时任务/签到窗口调度（桥启动时自动补齐签到预设）
  console_commands.py  控制台斜杠命令注册表（本地只读命令，不发任务）
  xiaozhi_entry.py     语音入口适配器（配对/守护/状态；可选，未配对即休眠）
  ui_checkin.py        签到专用通道分发
  settings_page.py     旧版 HTML 设置页（仅 /legacy 排障；主界面是 console/）
  <name>_driver.py     各执行体接入（桌面/CLI/HTTP）
  entry_registry.json  入口注册表（可插拔；语音设备是其中一个入口）
  agent_registry.json  执行体注册表
console/               Vue 3 控制台（主界面）
  src/components/MenuPicker.vue  统一弹层选择器（可搜/上下键/自动翻方向）
tests/                 契约测试
docs/                  公开开发/品牌/部署文档
```

**入口的默认心智**（2026-12-13 归位）：控制台 / MCP 是默认入口，语音设备是
**可选入口**。设置页默认落在「控制台 / MCP」分支；未配对话音入口时诊断不报错；
自启项只写 `botcabin-console`（`botcabin` → relay 仅在已配对时注册）。
`configure_token.py` 里语音入口的端点集中在「小智入口（可选适配器）」区块，
与核心板逻辑分开。

## 5. 新增执行体

1. 新增一个执行体接入，至少实现：
   - `visibility() -> dict`
   - `ensure() -> str`
   - `send_and_collect(text, timeout) -> str`
   - 可选：`select_model(name)` / `select_effort(level)` / `checkin()`
2. 在 `scripts/agent_registry.json` 注册（或写 `scripts/plugins/*.plugin.json`）。
3. 在 `model_catalog.py` 如实登记模型/档位；没有档位就写空数组。
4. 加一条契约测试或真机证据，说明服务端终态（不是“按钮点了”）。

完整流程、采集清单和验收门禁见 `docs/AGENT-ONBOARDING-SOP.md`；
新增后至少跑：

```bat
python tools/agent_capability_audit.py --agents <name> --strict
python tools/agent_probe.py --agents <name> --stages status,text
```

## 6. 新增入口

入口注册表：`scripts/entry_registry.json`。入口统一走
`task_executor.entry_gate(text, entry)`，策略分 `core`（本机交互）与 `all`
（无人值守）。新增入口必须：

- 记录任务 `source`；
- 有明确鉴权（本机回环或令牌）；
- 不绕过安全闸；
- 在 `docs/` 下补公开数据流说明；服务端/运维拓扑写维护者内部文档，不入公开仓库。

## 7. 提交规范

- 分支：`feat/<topic>` / `fix/<topic>` / `docs/<topic>`
- 提交：首行 ≤ 50 字，说明“做了什么 + 为什么”
- PR：填 `.github/PULL_REQUEST_TEMPLATE.md` 的检查项
- 安全边界改动（闸门/入口/自更新/安装）必须附回归输出
- 不提交真实令牌、任务正文、用户数据
