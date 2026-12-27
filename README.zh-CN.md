# BotCabin

<p align="center">
  <img src="assets/mark-128.png" width="132" alt="BotCabin">
</p>

<p align="center"><strong>你的本地 AI 舰队，都在这一舱。</strong><br>
把设备上已有的 AI 应用，接成一支听你指挥的执行体舰队。</p>

<p align="center">
  <a href="README.md">English</a> ·
  <a href="https://botcabin.si/zh/">官网</a> ·
  <a href="https://botcabin.si/zh/#agents">支持的 AI 应用</a> ·
  <a href="SECURITY.md">安全</a> ·
  <a href="LICENSE">MIT</a>
</p>

> **当前状态：公开测试版。** 最新版本请查看 [Releases](https://github.com/BotCabinLabs/botcabin/releases) 或 [botcabin.si](https://botcabin.si/zh/)；还不是稳定版。
> 本项目为非官方社区项目。

## 下载

**BotCabin v1.0.0-beta.4** — Windows 10/11 · 约 24 MB · 公开测试版

- [下载 BotCabin-1.0.0-beta.4.exe](https://github.com/BotCabinLabs/botcabin/releases/download/v1.0.0-beta.4/BotCabin-1.0.0-beta.4.exe)
- [SHA256SUMS.txt](https://github.com/BotCabinLabs/botcabin/releases/download/v1.0.0-beta.4/SHA256SUMS.txt)
- [版本说明](https://github.com/BotCabinLabs/botcabin/releases/tag/v1.0.0-beta.4) · [官方网站](https://botcabin.si/zh/)

当前构建未做代码签名，运行前请核对 SHA-256。官网提供主下载与自动更新；GitHub Releases 保存同一文件的镜像。

## BotCabin 是什么

BotCabin 是一个**本地优先的开源 AI Agent 舰队调度台**。它把设备上已经安装并登录的
WorkBuddy、WorkBuddy AI、CodeBuddy、Trae CN、QwenWork、豆包、豆包工作、DeepSeek Harness、
OpenCode 等 AI 应用与 CLI 工具接成一支执行体舰队，用语音、网页控制台、MCP 或定时任务统一指挥。

它不是另一个聊天软件，也不是托管 SaaS 或硬件产品。任务内容、文件和账号
都留在本机：BotCabin 不代登录，也不把聊天内容上传到自己的服务器。

当前支持 Windows 10/11，macOS、Linux、Android 与 iOS 在规划中。

## 为什么是插排

- **入口是复数**：语音设备只是可选入口；网页、MCP、定时任务、Webhook 都能发起任务。
- **执行体是复数**：不绑定某一家 AI；桌面应用、CLI、OpenAI 兼容端点、插件都能接。
- **一条任务链**：所有入口经过同一套安全闸、路由、队列和本机记录，不能绕开。
- **本地优先**：任务正文、结果、文件、账号会话留在本机；只上报聚合用量和错误摘要。

## 入口

| 入口 | 状态 |
|---|---|
| 小智语音设备（可选，ESP32 只是其中一种） | 可用 |
| 本机 Web 控制台 | 可用 |
| MCP 客户端（Claude Desktop、IDE、其他 Agent） | 可用 |
| 定时任务与周期任务 | 可用 |
| Webhook、Android / iOS、热键 | 规划中 |

没有语音硬件也能用；Web 控制台和 MCP 本身就是完整入口。

## 执行体

桌面应用：WorkBuddy、WorkBuddy AI、CodeBuddy、Trae CN、QwenWork、豆包、豆包工作。  
命令行代理：DeepSeek Harness、OpenCode。  
插件与 OpenAI 兼容端点为扩展选项。

具体可用项以安装后控制台显示为准。BotCabin 不捆绑、不转售第三方应用；
这些应用由用户自己安装并登录。

## 一条任务怎么走

1. 入口提交任务，记录来源。
2. 安全闸决定受理、拒绝或要求确认。
3. 路由器选择可用执行体；忙碌时排队。
4. 执行体执行任务，结果被收集。
5. 结果回到任务中心，并按原入口返回。

核心保持小：安全、路由、排队、状态和本机记录共享；新增入口或执行体不需要重写核心。

## 快速开始（Windows）

1. 从 **[botcabin.si/zh/#download](https://botcabin.si/zh/#download)** 下载 Windows 版（约 24 MB，单文件）。
   不需要 Python、不需要安装器，也不需要管理员权限。
2. 双击下载的文件，本机控制台会自动打开，托盘图标常驻更新与通知。
3. 在要用的桌面 AI 应用里登录，发第一个任务，例如 `用 WorkBuddy 算一下 7+5`。
   可以直接用网页控制台，也可以按需连接语音设备、MCP 或定时任务。

下载和自动更新由官网 **botcabin.si** 提供；GitHub Releases 保留同一文件
（`BotCabin.exe`）的下载镜像。

## 从源码运行（开发者）

```bash
pip install -r requirements.txt
cd console && npm ci && npm run build && cd ..
python scripts/configure_token.py     # 本机控制台 + 调度
python scripts/mcp_server.py          # 可选 MCP 入口
```

本仓库只提供最小化的运行源码，不包含内部文档、测试、审计工具、CI 配置或生成产物；如需分发请自行编译打包。

官网：**[botcabin.si](https://botcabin.si/)**（官网源码不在本开源仓库中；我们开源的只是一部分程序）。

## 安全与隐私

- 联系：hi@botcabin.si · 安全报告：security@botcabin.si

- BotCabin 默认在本机运行；任务、结果、文件、账号会话留在本机。
- 危险操作会在执行前被拒绝或要求确认。
- 配对令牌、任务队列和日志留在本机。
- 遥测只含版本、计数、聚合用量，不含任务正文。
- 只使用用户已登录的账号；不接管账号、不保存第三方密码、不往第三方应用注入插件。

## 已知限制

- **豆包签到**依赖厂商服务端；失败会如实记录。
- **Trae CN / QwenWork / 豆包** 在账号额度或模型失效时不可执行。
- **未签名 beta 构建**：Windows SmartScreen 可能提示，请先校验 SHA-256。
- **商店地址是部署方私有配置**：公开仓库只带 `store.url.example`；自建配对需配置
  你自己的商店地址。
- **Windows 10/11 现已支持**；macOS、Linux、Android 与 iOS 在规划中。

## 仓库结构

- `scripts/` — 核心运行时代码（路由、队列/状态、适配器、本地控制台 API）
- `console/` — Web 控制台源码（`console/src`）；从源码启动前先执行 `npm run build`
- `assets/` — 运行时引用的最小品牌资源
- `README.md`、`README.zh-CN.md`、`LICENSE`、`SECURITY.md`、`THIRD-PARTY-NOTICES.md` — 项目入口文件

内部文档、测试、审计工具与生成产物不放入本仓库。

## 贡献

欢迎提交聚焦的 Issue 与 Pull Request。安全问题请走 [SECURITY.md](SECURITY.md)。

## 许可证

MIT。第三方组件见 [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md)。
本项目与上述厂商无隶属关系，相关商标归其所有者。
