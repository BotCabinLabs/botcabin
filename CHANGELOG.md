# Changelog

本文件记录对外可见的版本变化。版本号遵循语义化版本(公开版本起)。

## [v1.0.0-beta.3] - 2026-12-22(公开测试版)

### 这一版更新了什么
- 任务结果更可靠：不确定时提示确认，失败时说明原因并给出下一步。
- 任务内支持多执行体协作：可复核、接力或对比结果。
- 新增豆包工作（DoubaoWork），与豆包分开管理。
- 自动识别本机应用和模型配置，减少手动设置。
- 归档保护与界面体验优化。

### 已知限制
- 安装包仍未签名（SmartScreen 可能提示）；Windows 10/11 现已支持，macOS、Linux 与移动端规划中。
- 多执行体当前以复核、接力、对比为主，不提供自动循环。

## [v1.0.0-beta.2] - 2026-12-18(公开测试版)

### 这一版更新了什么
- **全新的新手引导**：首次打开用四步检查本机、查看已找到的 AI 应用、按指引登录、选一个默认执行体，然后直接发出第一个任务。可跳过，设置里也能重新运行。
- **执行体一次看清**：WorkBuddy、Trae CN、CodeBuddy、QwenWork、豆包、DeepSeek Harness、OpenCode 统一管理；在线、离线、未安装、已停用和今日签到状态一目了然，签到后显示奖励与连续天数。
- **像聊天一样跟进任务**：同一任务里继续追问；执行过程折叠成简洁的「正在思考」状态行，完成后自动收起；任务中心支持搜索、按轮次查看完整记录和一键复制回复。
- **更省心的任务控制**：任务预算与定时续跑、从任意一轮分叉、任务归档、换执行体接力、离开期间摘要，以及顶栏「停止全部」一键急停。
- **更新和启动由你决定**：在设置里自行开关「开机自启」；软件会在后台检查更新，遇到必须更新时会提醒先完成更新再继续。
- **更顺手的反馈与帮助**：控制台内可反馈问题、复制一份不含任务内容、路径或密钥的诊断摘要，常见问题也有直白说明。

### 新增支持
- **DeepSeek Harness（DSH）**：连接本机已安装的 DeepSeek Harness，支持发送任务、保留会话并继续追问。
- **OpenCode**：连接本机已安装的 OpenCode，支持排队、跟踪进度和继续会话。
- 官网新增各支持应用的介绍页，以及「Skydive 与 BotCabin 的区别」说明页。

### 已知限制
- 安装包仍未签名；部分 AI 应用的「附件 + 档位」组合还需要逐端真机验证。
- 在线支持表随官网一起提供；刷新失败时会继续使用随包内置的本地支持表。
- OpenCode 的免费模型额度由 OpenCode 及模型服务商决定，额度用尽时会提示更换模型服务或稍后再试。
- DeepSeek Harness 暂未验证从桌面端已有会话反向继续到命令行。

## [v1.0.0-beta.1] - 2026-12-15(首个公开测试版)

### 发布范围
- 品牌 **BotCabin**（中文品牌名暂不启用），技术标识 `botcabin`；小智仅作为语音入口名。
- 定位：Windows **本地 AI 插排**；入口与执行体都可扩展，不绑定某款硬件或 AI。
- 当前入口：小智语音 / Web 控制台 / MCP / 定时任务；Webhook / 手机 / 热键为扩展位。
- 当前执行体：WorkBuddy / Trae CN / CodeBuddy / 豆包桌面 + 插件/
  OpenAI 兼容扩展点等。
- 控制台：首页 / 任务中心 / 执行体 / 用量 / 插件 / 设置 / 诊断 / 决策记忆。
- 官网：`botcabin.si` 正式域名；中英文页面与 sitemap 就绪。

### 更新
- 设置页「软件更新」补齐完整链路: 检查 → 下载(流式进度) → SHA256 校验 →
  替换 → 自动重启; 替换失败自动回滚, 安装前再做一次 TOCTOU 校验。
- 更新地址只接受 `https://botcabin.si/update/`; 拒绝内网/回环 IP 与重定向。
- 采用滚动最新版通道: 一份清单永远指向当前最新包, 任何历史版本都直接升到最新,
  没有逐级升级和最低版本门槛。
- 官方未发布清单时明确提示「更新服务尚未开放」。
- 托盘「检查更新」改走本机桥同一接口。

### 任务
- `done` 不再等于任务关闭: 任务默认 open, 可继续; 新增归档接口。
- 历史任务「继续」: 同一任务/执行体/会话追加回合, 历史保留; 执行中提交则排队。
- 跨执行体「接力」: 确认上下文外发后异步执行; 记录每个执行体的回合归属。
- 首页「最近任务」改为真实任务列表, 新增「最近结果」; 完成/失败全局 toast。
- 桌面壳托盘通知完成/失败/需处理。

### 决策与执行体
- 新增决策记忆: 自动/学习/用户处理/转交四类账本与偏好学习。
- CodeBuddy 分步采集与提问卡片修复; QwenWork 检测/置前修复;
  WorkBuddy 创建意图与欢迎语误判修复; Trae 排队横幅不再当完成。
- 修复多执行体抢焦点: 全局桌面锁串行化 UI 操作; 定时签到走安静模式
  (不置前窗口、不点 UI、客户端没开时不主动拉起)。
- 自主签到: 支持 WorkBuddy、Trae、豆包等; 签到失败不再用聊天回复冒充成功。
- 统一安全闸: 危险操作在执行前被拒绝或要求确认; 默认本机运行。
- 安装/卸载可移植: 控制台/卸载优先内置运行时, 不依赖开发机路径。
- 执行体页性能: 本机状态并行探测 + 0.8s 可见性超时 + 10s 缓存。

## [v0.9.33] - 2026-12-06(内部)

### 品牌与技术标识统一: BotCabin / botcabin
- 品牌定名 **BotCabin**; Slogan「你的 AI 机组，都在这一舱」。
- 技术标识统一为 **botcabin**: 安装目录 `%USERPROFILE%\botcabin`、自启键
  `botcabin`/`botcabin-console`、包内前缀 `botcabin/`、控制台包名
  `botcabin-console`、UA `botcabin/...`、MCP serverInfo `botcabin`。
- **升级迁移**: 安装器自动检测旧版 `%USERPROFILE%\xiaozhi-bridge`, 迁移
  `config.json` 与 `data/`(配对/任务/签到台账保留), 旧目录改名
  `xiaozhi-bridge.backup-<时间>`; 旧自启键/快捷方式自动清理。
- 自升级只接受 `botcabin/` 新包, 并校验 SKILL `name: botcabin` / 版本 /
  `brand.py`; 旧 `xiaozhi-bridge/` 1.0.0 包一律拒绝(防覆盖回退)。
- 桌面守护入口改名「启动 BotCabin 守护」; 卸载器同时清理新旧两套目录/键/技能目录。
- 品牌单一来源 `scripts/brand.py`(含中文名 `name_zh`); 控制台标题/侧栏跟随
  `/api/brand`。
- **品牌边界回归**: 新增 `scripts/verify_brand.py` 与 `docs/BRAND-BOUNDARY.md`;
  「小智 / `xiaozhi`」只保留在入口标识、外部协议、旧版迁移兼容范围; 用户可见的
  启动按钮/桌面入口统一为「启动语音入口」「启动 BotCabin 守护」。

### 稳定性修复(2026-12-06)
- 豆包签到: 单请求 6s 超时 + 整体 20s 预算, 避免上游某 query 无响应时拖到
  CDP 30s 超时后只报空异常; 失败原因完整落盘, 上游 710010702 由回归判为
  BLOCKED(非本桥回归), UI 兜底可继续尝试。
- CodeBuddy 信任弹窗: 在已有事件循环中不再调用 `asyncio.run`, 消除
  `coroutine '_dismiss_trust_dialog' was never awaited` 警告。
- **自主签到链路**: `ui_checkin` 在 pythonw(无 stdout)下 import 不再崩溃;
  WorkBuddy billing +100 已签即算完成; Trae 等 workbench 页面注册后再签到;
  签到失败不再回落到聊天派发(避免"抱歉,我还在学习中"被记成签到成功)。
- **自更新护栏**: 商店下发 1.0.0 旧品牌包曾把 v0.9.33 覆盖回旧版(丢掉
  Trae/豆包签到驱动); 现仅接受 `botcabin/` 包 + 品牌/版本校验, 并缓存拒绝,
  同一坏版本不再重复下载。
- **控制台任务异步执行**: `/api/tasks/dispatch` 后台线程驱动本机执行体,
  实测 7+5 返回 12, 全程不依赖外部 AI 编排。
- **发布包可移植性**: `configure_token.bat` 去掉开发机绝对路径, 改为
  `%~dp0` + 优先内置运行时; `uninstall.bat` 同样优先内置运行时, 离线包
  无系统 Python 也能卸载; 插件示例 `doubaox` 默认关闭, 不再指向开发机路径。
- **发布文档同步**: LICENSE 定为 MIT; README/SECURITY/发布闸门/就绪度统一
  到 v0.9.33; 双包附 SHA-256; CI 增加控制台构建与品牌检查。

## [v0.9.32] - 2026-12-06(内部)

### 登录引导与验收支持
- 执行体页新增登录引导: 「启动/打开 → 在应用内登录你自己的账号(桥不代登录/
  不保存密码) → 刷新」; 未运行/无任务时给出对应提示。
- 任务失败显示人话标签与处理指引(`error_label/error_hint`): 登录墙、模型失效、
  额度不足不再只给英文错误码。
- 设置页第 3 步明确「首次使用需在应用内登录一次」。
- 安装器新增 `--no-shortcuts`(干净环境/CI 验收用, 不碰真实桌面)。

## [v0.9.31] - 2026-12-05(内部)

### 功能收口(发布前完整性)
- **Qoder 驱动 v1.2**: 新建任务改用 CDP 可信鼠标(旧 DOM click 不触发路由,
  会把任务插进用户正在跑的会话);输入改 execCommand(`Input.insertText` 对
  `.loop-rich-editor` 不生效);识别"模型已失效/积分不足"并给可操作错误、
  自动清空残留文本;新增错误码 `MODEL_UNAVAILABLE` / `QUOTA_EXHAUSTED`。
- **Qoder 模型目录更新**: 实测枚举 10 个模型(Auto/极致/快速/经济/Sonus/Cantus/
  Qwen4-Max/Qwen3.8-Max/Qwen3.8-Flash/DeepSeek-V4-Pro)与倍率。
- **统一入口**: `/` 与 `/dashboard` 302 到 Vue 控制台;旧 HTML 页保留在 `/legacy`
  供排障,安装后不再把用户带到旧页。
- **诊断页可修复**: 接入 `/api/selfcheck` 系统体检(9 项),可修复项提供「修复」
  按钮(复用 `/api/repair`),不再只显示。
- 安装自检、离线运行时、开机自启等沿用 v0.9.30。

## [v0.9.30] - 2026-12-05(内部)

### 安装方式: 免系统 Python 的离线完整包
- 离线完整包内置 Python 运行时与依赖，用户在干净机器上无需另装 Python。
- `install.bat` / `configure_token.bat` 优先使用包内 `runtime\pythonw.exe`;
  安装器把 runtime 复制到安装目录,快捷方式/自启/守护全部用内置运行时 ——
  用户机器**不需要装 Python,也不改 PATH**。
- 升级保护: 已安装 runtime 被占用时保留现有运行时,只更新应用脚本。
- 新增 **安装自检** `scripts/verify_install.py`(文件/依赖/自启/服务/扫描/快捷方式/
  内置运行时),安装器结束自动跑;控制台「设置 → 安装自检」可随时重跑(`/api/install_verify`)。
- 公开仓库不包含打包/发布脚本与安装器构建代码。

## [v0.9.29] - 2026-12-05(内部)

### 远程接入与安全
- **监听模式加令牌鉴权**: 非环回 `--listen` 无令牌直接拒绝启动;连接侧校验
  `?token=` / `Authorization: Bearer`(常量时间比较)。此前局域网/公网任何人连上
  即可给本机 AI 下指令。
- 新增 `docs/REMOTE-ACCESS-PLAN-v1.0.md`(R1 自建隧道 / R2 商店中转 / R3 局域网
  三方案、安全硬门槛、路线图)。

### 安装器"一次装好"
- **默认写开机自启**: 控制台/签到总是注册;已配对/已配接入点才注册 relay;
  `--no-autostart` 可关闭;设置页如实显示真实状态(此前永远显示"未开启")。
- 桌面快捷方式改名 **「打开控制台」**(旧名升级时自动清理)。
- 安装时只开一次浏览器(服务加 `--no-browser`, 修双标签)。
- `install.bat` 透传参数;`--listen` 安装支持 `--listen-token`。
- 新增 `docs/FIRST-RELEASE-GATE-v1.0.md`(首版发布闸门与时间表)。

### 首次运行发现
- 控制台启动后台扫描本机已安装 AI 应用(缓存 7 天, `data/agent_scan_cache.json`);
  插件中心展示"发现可接入应用 + 一键导入";设置页显示发现数。

## [v0.9.28] - 2026-12-05(内部)

- **产品全链路规范**: 新增 `docs/PRODUCT-FLOW-CANONICAL-v1.0.md`(无设备/小智/自建后台/
  MCP 四条路径、安装逐步、离线包配连接端、任务生命周期、验收清单)。
- **设置页双入口向导**: "用小智设备" / "不用设备(控制台/MCP)" 两个分支; 不用设备分支
  提供 MCP 启动命令一键复制、手动接入点填写并测试; 自动按现状推断默认分支。
- **纠正错误提示**: 安装器与设置页不再声称"没有小智设备就无法使用"; 无设备用户被告知
  直接使用控制台或 MCP 入口。
- **手动接入点协议校验**: 只接受 ws/wss 或纯 token, `http://…` 等显式拒绝(此前会被
  误当作 token 拼成官方接入点)。
- `/api/status` 增加 `install_dir`/`mcp_server` 路径, 供设置页生成 MCP 命令。
- README 快速开始改为按入口分支描述。

## [v0.9.27] - 2026-12-05(内部)

全面评审(品牌/入口架构/统计数据/小白链路, 见 `docs/ARCH-DATA-JOURNEY-REVIEW-v1.0.md`)
后的落地修复:

### 入口层(骨架版 IN 插排)
- 新增 `scripts/entry_registry.json`(入口注册表: xiaozhi/console/mcp/recurring + 预留
  hotkey/mobile/webhook, 各自声明 kind 与安全闸策略)。
- **统一安全闸** `task_executor.entry_gate`: 所有投递在 `agent_router.deliver` 必经。
  此前控制台 `/api/tasks/dispatch` 与 MCP stdio **绕过安全闸** —— 同一句话语音被拒、
  控制台直执行。策略分级: 无人值守入口(语音/定时)全量危险词; 本机交互入口(控制台/MCP)
  只拒系统级/资金级不可逆操作。
- `deliver(..., source=)`: 任务元数据记录来源入口; follow_up 沿用原任务入口策略。
- MCP `agent_deliver`: `task_id` 可省略(桥生成 `mcp-` 前缀), 指定且已存在则拒绝
  (此前外部 id 可覆盖既有任务记录)。
- 定时签到兜底: 以 `deliver` 返回的 ok 为准(此前只要不抛异常就记成功, 台账假阳性)。

### 安装链路(P0 断链)
- **安装布局补齐 `console/dist`** —— 此前只复制 scripts+assets, 真实安装后控制台
  `/console` 打不开。
- 安装后直达 Vue 控制台「设置」向导(启动/配对/自启), 不再落在旧 HTML 配置页;
  产物缺失时回退旧页。
- 中文用户名安装崩溃修复(快捷方式 bat 改系统 ANSI 代码页写入)。
- 配对码改为**核销成功才焚毁**(此前先删后核, 失败后只能重新对设备说「配对」)。
- 补齐死路由: `/api/agent_health`、`/api/plugins/import_batch`、`/api/onboard/run`。
- 端口被占不再静默死亡: 换备用端口启动并给人话指引。
- 卸载补删控制台自启键 `xiaozhi-bridge-console`; 守护 bat 加 `chcp 65001` 并用实际安装目录。
- `/console` 构建产物缺失时返回 503 人话提示而非异常。

### 统计口径
- 用量页默认剔除测试/校准流量(`fu-a6-*`/`a6-*` agent 与 `case-*` 任务), 并如实显示
  剔除量 —— 总成功率由 42% 还原为真实的 **89.6%**。
- 消耗列: 回复不含用量的执行体(Trae/Qoder/CB)显示「未计量」而非 0.00。
- 额度卡: 补「剩余/耗尽」语义与数据时间 —— "7300/7300" 满格实为耗尽, 现以红色标示。
- Trae 原生额度改走主进程 IPC 只读(旧顶栏积分芯片已被新版 Trae 隐藏)。
- ISO 时间戳尊重时区偏移(此前 UTC 时间在 UTC+8 机器上偏 8 小时)。
- 会话列表改为新→旧(首页/用量页首条此前是最旧)。
- **插件假开关修复**: `set_enabled` 不再把合并注册表回写内置文件(曾把 doubaox 固化进
  内置表并遮蔽插件 manifest); `builtin_conflict` 改用内置文件表计算。

### 品牌
- 新增 `scripts/brand.py`(品牌单一来源) + `/api/brand`: 技术标识 `xiaozhi-bridge`
  保持稳定, 显示名一处可改; 控制台标题/侧栏/版本号/服务状态灯改为读接口。
  当前显示名为临时名「个人 AI 调度台」, 品牌定名后只改 brand.py。
- 小智在代码中统一描述为「入口之一」(`entry_registry.json`)。

## [v0.9.26] - 2026-12-05(内部)

### 发布质量(审计改造)
- 发布流程改为白名单打包并自检，避免开发/探针/测试脚本混入发布物。
- 新增 `.gitignore`(凭据 config.json、data/、dist/、vendor/、bench/、构建产物)。
- 新增 `docs/RELEASE-READINESS-v1.0.md`(全项目审计、P0/P1/P2 清单、发布策略与时间表)。
- README 与 `使用说明.txt` 重写为多执行体 + 控制台口径。
- 新增 CHANGELOG / SECURITY / CONTRIBUTING / THIRD-PARTY-NOTICES / CI 工作流。
- `requirements.txt` 注释化 Pillow(可选依赖, 缺失自动降级)。

### 修复
- **Trae 每日签到改走原生 IPC**(`fetchCheckinCreditsStatus` / `claimCheckinCredits`):
  新版 Trae 隐藏顶栏积分芯片导致旧验证链失效; 实测 `checked_in=true`。
- **ui_checkin 假阳性**: 通用 UI 点击必须看到按钮变为「已签到/已领取/已完成」
  才判成功(此前"点到即成功", 曾把豆包服务端错误记成已签)。
- **Trae 模型链路诚实化**: catalog 中 Trae/CodeBuddy 的 efforts 置空(无独立档位);
  控制台不再对无档位执行体显示"低/中/高"假芯片; 切换失败时回读芯片如实记录;
  新增 `effort_applied` 元数据, 不支持档位的执行体记 False。
- 路由补线: `openai_compat` / `opencode` 模块驱动分支(实验性, 默认关闭)。
- 删除死代码: `_calib_token_safe` 重复定义、未引用的 `PlaceholderPanel.vue`。

### 回归(2026-12-05)
- verify_claims: PASS 4 + BLOCKED 1(豆包上游 710010702)
- verify_endpoints 15/15 · verify_wiring 12/12 · verify_no_magpie 12/12
- 真机 run_cases: 19/28(Trae 积分不足 / Qoder 发送未生效)

## [v0.9.25] - 2026-12-05

- 新增 `agent_sessions.py`(原生会话扫描) 与 `quota_windows.py`(额度窗口, 原生优先)。
- 控制台新面板构建产物; 修复 plugins_list / parse_qs / doubao_ui_checkin。
- 签到自动化三层修复(控制台 worker + 双进程自启 + fired 防重)。
- 全端推理档位矩阵梳理(M-10): WB 原生三档、豆包五档、Qoder 档位即强度。

## [v0.9.24 及更早]

- 见 `dist/` 历史包与 `docs/EXECUTION-PLAN-v1.2.md`(仓库初始化后补录 tag)。
