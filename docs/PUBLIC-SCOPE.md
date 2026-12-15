# 公开发布范围与许可证（PUBLIC-SCOPE v1.0）

> 结论：**部分程序源码公开；官网、打包/发布工具、商店/服务端与内部资料不公开。**
> 公开仓库是纯源码，使用户能审计程序行为并按需自行编译。
> 首个公开版本：**v1.0.0-beta.1（测试版，不按正式稳定版发布）**。

## 1. 公开什么

公开的目的：让用户能审计“它在你电脑上做什么”，让贡献者能本地复现和扩展。

- `scripts/` 运行时源码：入口路由、任务状态机、安全闸、执行体驱动、MCP、
  签到、额度、安装/卸载、自升级护栏。
- `console/src/` + `console/dist/`：本地控制台源码与构建产物。
- `tests/`、`tools/`：契约测试与源码级检查工具。
- 根文件：README、README.zh-CN、LICENSE、SECURITY、CONTRIBUTING、CODE_OF_CONDUCT、
  GOVERNANCE、SKILL、CHANGELOG、THIRD-PARTY-NOTICES、安装/卸载脚本、
  `config.template.json`、`store.url.example`。
- 公开文档：
  - `docs/PLUGBOARD.md`
  - `docs/DEPLOYMENT.md`
  - `docs/DEVELOPMENT.md`
  - `docs/BRAND-GUIDE.md`
  - `docs/BRAND-BOUNDARY.md`
  - `docs/PUBLIC-SCOPE.md`
  - `docs/RELEASE-NOTES-v1.0.0-beta.1.md`

## 2. 不公开什么

| 内容 | 原因 |
|---|---|
| 官网源码、页面、样式、脚本与 Cloudflare 部署配置 | 官网不开放源码 |
| EXE/安装包打包设计、发布脚本、构建清单与运行时构建方案 | 发布工具由维护者私有维护；公开仓库是纯源码供二次编译 |
| 商店/配对/隧道服务端代码与部署 | 商业服务面；不在本仓库 |
| 真实商店域名、备用域名、配对/隧道令牌 | 运营安全 |
| `config.json`、`store.url`、`store.backup`、`data/` | 本机凭据与用户数据 |
| `dist/`、`build/`、`vendor/`、`bench/` | 构建产物/三方源码/内部基准 |
| `docs/ops/` 部署手册 | 服务器拓扑、主机路径、运维细节 |
| `docs/roadmap/`、竞品分析、市场策略 | 内部产品与商业策略 |
| `docs/SRS-*`、`docs/TESTPLAN-*`、`docs/TEST-MATRIX-*` | 内部规格与测试证据 |
| `docs/ARCH-DATA-JOURNEY-REVIEW-*`、`docs/EXECUTION-PLAN-*`、`docs/RELEASE-READINESS-*`、`docs/FIRST-RELEASE-GATE-*`、`docs/REMOTE-ACCESS-PLAN-*`、`docs/DOC-INDEX.md` | 内部审计、发布策略、远程方案 |
| `scripts/_*.py`、探针/一次性校准脚本 | 开发件，不属于公开运行面 |

**注意**：隐藏服务端/运营资料与发布工具，不隐藏客户端安全闸、驱动和核心逻辑。
客户端是本机自动化，公开这些源码是信任基础。

## 3. 许可证

当前 `LICENSE` 为 **MIT**：

- 允许个人/商业使用、修改、分发；
- 客户端源码开源，官网/发布工具/服务端闭源（open-core）；
- 三方组件许可见 `THIRD-PARTY-NOTICES.md`。

## 4. 首个版本定位

- 版本号：`1.0.0-beta.1`（SemVer pre-release，不是正式稳定版）。
- GitHub Release 标记为 **Pre-release**。
- 发布说明写明已知限制：豆包签到上游故障、账号额度限制、未签名提示等。
- 稳定版 `1.0.0` 需等 beta 反馈闭环。

## 5. 公开树生成

公开仓库由维护者从内部工作树生成脱敏快照，只包含本文件 §1 允许的源码；
本地完整历史、官网源码、打包/发布脚本和私有文档不进入公开仓库。
