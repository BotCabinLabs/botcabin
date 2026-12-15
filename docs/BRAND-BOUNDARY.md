# 品牌边界与「小智」保留范围(BRAND-BOUNDARY v1.0)

> 2026-12-06 · 品牌 **BotCabin**（中文品牌名暂不启用）· 技术标识 `botcabin`
> 本文回答: 改名后哪些地方还允许出现“小智 / xiaozhi”, 哪些必须清除。

## 1. 原则

- **产品品牌只有一个: BotCabin**。
- “小智”只允许作为**入口/接口名称**存在，不允许作为产品名、安装器名、通知标题、
  控制台标题、桌面快捷方式名。
- “xiaozhi”只允许作为**接口标识/协议标识/旧版兼容标识**存在，不允许作为产品
  技术标识（安装目录/包名/自启键/仓库名已统一为 `botcabin`）。

## 2. 允许保留的范围（白名单）

| 类别 | 允许内容 | 位置/示例 |
|---|---|---|
| 入口标识 | 入口 key `xiaozhi`、任务来源 `source=xiaozhi` | `entry_registry.json`、`agent_router`、任务 meta |
| 入口称谓 | 小智语音、小智设备、小智云端、小智 MCP 接入点、小智后台、小智音箱 | 控制台设置向导、安装器配对指引 |
| 外部协议 | `wss://api.xiaozhi.me/mcp/?token=…`、`xiaozhi-esp32-server`、`ws://…` 对接协议 | 接入点配置、远程接入文档 |
| 旧版兼容 | `xiaozhi-bridge` 旧目录/旧自启键/旧包前缀、`XIAOZHI_BRIDGE_ROOT` 环境变量回退、`xiaozhi-ring` 旧连接器名 | 安装迁移、卸载、自升级兼容校验 |
| 旧版残留清理 | “小智桥守候巡检 / 小智巡检”等**历史自动化任务名** | 仅 `uninstall.py`、`wb_watch.py`、`retire_watch.py`（必须匹配旧数据） |
| 历史资料 | 明确标注为历史/研究的 roadmap、复盘文档 | `docs/roadmap/*`、`docs/ARCH-DATA-JOURNEY-REVIEW-v1.0.md` |

## 3. 禁止范围（黑名单）

- 产品名/副标题：`小智桥`、`小智助手`、`小智桥管理台`、`小智 × WorkBuddy`；
- 安装器/卸载器/通知/桌面快捷方式里把“小智”当产品名；
- 安装目录、包名、自启键、UA、MCP serverInfo 里的 `xiaozhi`（已全部改为 `botcabin`）；
- 新文档/新 UI 中使用“小智桥”作为产品称呼。

## 4. 自动化检查

`python scripts/verify_brand.py` 扫描产品运行文件、控制台源码与关键文档：
- 命中黑名单 → FAIL；
- 出现“小智”但不在白名单语境 → FAIL；
- 出现 `xiaozhi` 但不属于接口/协议/旧版兼容 → FAIL。
该脚本已纳入发布回归；新增文案时先跑一遍。

## 5. 当前决定

- **不改** `entry_registry` 的 `xiaozhi` key 与 `source=xiaozhi`：它们是入口协议标识，
  改了会破坏历史任务归因与外部对接。
- **不改** `api.xiaozhi.me` / `xiaozhi-esp32-server` / `xiaozhi-ring`：外部接口/历史
  协议名，不属于本产品品牌。
- **不改** 旧版清理任务名：必须与用户机器上的历史数据精确匹配，否则卸载/清理失效。
- 其余用户可见文案统一 BotCabin；旧名只出现在迁移/兼容代码与历史文档中。
