# BotCabin

<p align="center">
  <img src="assets/mark-128.png" width="132" alt="BotCabin">
</p>

<p align="center"><strong>Your local AI fleet, one cabin.</strong><br>
Turn the AI apps and CLI agents already on your device into one local fleet you control.</p>

<p align="center">
  <a href="README.zh-CN.md">中文说明</a> ·
  <a href="https://botcabin.si/">Website</a> ·
  <a href="https://botcabin.si/#agents">Supported AI apps</a> ·
  <a href="SECURITY.md">Security</a> ·
  <a href="LICENSE">MIT</a>
</p>

> **Status: public beta.** See [Releases](https://github.com/BotCabinLabs/botcabin/releases)
> or [botcabin.si](https://botcabin.si/) for the latest build. Not a stable release yet.
> BotCabin is an unofficial community project.

## Download

**BotCabin v1.0.0-beta.5** — Windows 10/11 · about 24 MB · public beta

- [Download BotCabin-1.0.0-beta.5.exe](https://github.com/BotCabinLabs/botcabin/releases/download/v1.0.0-beta.5/BotCabin-1.0.0-beta.5.exe)
- [SHA256SUMS.txt](https://github.com/BotCabinLabs/botcabin/releases/download/v1.0.0-beta.5/SHA256SUMS.txt)
- [Release notes](https://github.com/BotCabinLabs/botcabin/releases/tag/v1.0.0-beta.5) · [Website](https://botcabin.si/)

The build is unsigned; verify the SHA-256 before running. The website provides the primary download and automatic updates; GitHub Releases keeps a mirror of the same file.

## What BotCabin is

BotCabin is a **local-first, open-source AI agent fleet control desk for Windows**.
It connects the AI apps and CLI agents already installed and signed in on your
device — WorkBuddy, WorkBuddy AI, CodeBuddy, Trae CN, QwenWork, Doubao,
DoubaoWork, DeepSeek Harness, OpenCode and others — into one local fleet you
can direct from voice, a web console, MCP, or a schedule.

It is not another chat app, not a hosted SaaS, and not a hardware product.
Your task content, files and accounts stay on your machine: BotCabin does not
log in for you or upload chat content to its servers.

Windows 10/11 is available today; macOS, Linux, Android and iOS are on the roadmap.

## Why a plugboard

- **Entries are plural.** A voice device is optional. A web page, an MCP client,
  a schedule, or a webhook can start a task.
- **Executors are plural.** BotCabin does not assume one vendor. Desktop AI
  apps, CLIs, OpenAI-compatible endpoints and plugins can sit on the same board.
- **One task chain.** Every entry passes the same safety gate, router, queue and
  local record. No entry talks to an executor around the gate.
- **Local-first.** Task text, results, files and account sessions stay on your
  device. BotCabin only sends aggregate usage and error summaries.

## Entry points

| Entry | Status |
|---|---|
| Voice device (optional; ESP32 is one hardware option) | Available |
| Local web console | Available |
| MCP client (Claude Desktop, IDEs, other agents) | Available |
| Schedules and recurring tasks | Available |
| Webhook, Android / iOS apps, hotkey | Planned |

No voice hardware is required. The web console and MCP are full entries on
their own.

## Executors

Desktop apps: WorkBuddy, WorkBuddy AI, CodeBuddy, Trae CN, QwenWork, Doubao, DoubaoWork (豆包工作).  
CLI agents: DeepSeek Harness, OpenCode.  
Plugins and OpenAI-compatible endpoints are extension options.

The exact list available on a machine is shown in the local console after
installation. BotCabin does not bundle or redistribute third-party apps; you
install and sign in to them yourself.

## How a task moves

1. An entry sends a request and its source is recorded.
2. The safety gate accepts, rejects, or asks for confirmation.
3. The router picks an available executor; busy executors queue.
4. The executor receives the task; the result is collected.
5. The result returns to the task center and the original entry.

The core stays small: safety, routing, queueing, state and local evidence are
shared, so adding an entry or executor does not require a rewrite.

## Quick start (Windows)

1. Download the Windows app from
   **[botcabin.si/#download](https://botcabin.si/#download)** (about 24 MB,
   one file). No Python, no installer and no administrator rights are needed.
2. Double-click the downloaded file. The local console opens automatically and
   a tray icon stays available for updates and notifications.
3. Sign in to the desktop AI app you want to use, then send a first task such
   as `Use WorkBuddy to calculate 7+5`. You can start from the web console,
   optionally pair a voice device, or use MCP / a schedule.

Downloads and automatic updates are served by **botcabin.si**. GitHub Releases
keeps a mirror of the same file (`BotCabin.exe`).

## Run from source (developers)

```bash
pip install -r requirements.txt
cd console && npm ci && npm run build && cd ..
python scripts/configure_token.py     # local console + scheduler
python scripts/mcp_server.py          # optional MCP entry
```

This repository is source-only and intentionally minimal: it contains the
runtime source needed to run and build the program, without internal docs,
tests, audit tooling, CI configs or generated build artifacts. Packaging and
release tooling are private and not included; build/package the program
yourself if you need a distributable.

Official website: **[botcabin.si](https://botcabin.si/)** (the website source is
not part of this open-source repository; only parts of the program are open
source).

## Security and privacy

- Contact: hi@botcabin.si · Security: security@botcabin.si

- BotCabin runs locally by default; tasks, results, files and account sessions
  stay on your device.
- Dangerous operations are rejected or require confirmation before dispatch.
- Pairing tokens, task queues and logs stay local.
- Telemetry contains version, counts and aggregate usage — never task text.
- BotCabin uses the accounts you already signed in to; it does not take over
  accounts, store third-party passwords, or inject plugins into third-party
  apps.

## Known limitations

- **Doubao check-in** depends on the vendor server; failures are reported honestly.
- **Trae CN / QwenWork / Doubao** may be unavailable when account quota or model access changes.
- **Unsigned beta build:** Windows SmartScreen may warn; verify SHA-256 first.
- **Store address is private to the deployer:** the public repo ships only
  `store.url.example`; self-hosted pairing needs your own store endpoint.
- **Windows 10/11 is available today.** macOS, Linux, Android and iOS are on the roadmap.

## Repository layout

- `scripts/` — core runtime (routing, queue/state, adapters, local console API)
- `console/` — web console source (`console/src`); run `npm run build` before launching from source
- `assets/` — minimal brand assets referenced by the runtime
- `README.md`, `README.zh-CN.md`, `LICENSE`, `SECURITY.md`, `THIRD-PARTY-NOTICES.md` — project entry points

Internal docs, tests, audit tools and generated build output are kept out of this repository.

## Contributing

Focused issues and pull requests are welcome. Security reports: [SECURITY.md](SECURITY.md).

## License

MIT. Third-party notices: [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md).
BotCabin is not affiliated with the vendors named above; their trademarks belong
to their owners.
