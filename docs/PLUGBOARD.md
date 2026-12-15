# The plugboard model (PLUGBOARD v1.0)

> BotCabin is a **local AI plugboard**, not an agent and not a hardware product.  
> It gives every input a socket and every executor a socket, with one local board
> in between.

## 1. Why a plugboard

Most AI tools assume one entry (their chat box) and one model. BotCabin assumes:

- **Entries are plural.** A voice device is one entry. A web console, an MCP
  client, a schedule, a webhook, a phone, a hotkey — each can be another socket.
- **Executors are plural.** A desktop AI app, a CLI, an HTTP endpoint,
  an OpenAI-compatible gateway, a plugin — each can be another socket.
- **The board is the product.** Routing, safety, queueing, state, memory,
  follow-up, quota/check-in, and local evidence are shared by every socket.

The `xiaozhi` voice entry (ESP32 hardware) is **one adapter**. WorkBuddy, Trae,
CodeBuddy, Qoder and Doubao are **current executor adapters**. None of them
defines the architecture.

## 2. Three layers

```text
Entry adapters                 Core board                    Agent adapters
──────────────                 ──────────                    ──────────────
voice hardware  ┐                                            ┌ desktop AI app
web console     │   entry gate → router → queue → state      │ CLI
MCP client      ├─────────────── local control plane ────────────┤ HTTP / OpenAI-compatible
schedule        │   memory · follow-up · quota · check-in    │ plugin manifest
webhook/mobile  ┘   config.json · data/ · audit ledger        └ ...
```

### 2.1 Entry adapters (input sockets)

An entry adapter only has to:

1. normalize its input into a task (`text`, `source`, auth context);
2. pass the local **entry gate** (`task_executor.entry_gate`);
3. enqueue or reject; the core does the rest.

Current adapters (examples, not limits):

| Entry | Status | Notes |
|---|---|---|
| `xiaozhi` voice | implemented | optional hardware; tunnel or manual endpoint |
| `console` web | implemented | `local console` |
| `mcp` | implemented | 9 control-plane tools |
| `recurring` schedules | implemented | daily check-in, interval/window jobs |
| `hotkey`, `mobile`, `webhook` | extension points | declared in `entry_registry.json`; no core rewrite needed |

### 2.2 Core board

The core is deliberately source- and vendor-neutral:

- **Entry gate** — dangerous intents rejected in code before dispatch.
- **Router** — agent selection by name, keywords, availability, model, effort.
- **Task queue / state machine** — pending → dispatching → running → done/failed,
  stop, follow-up, same-session handoff, stale-task cleanup.
- **Local evidence** — `config.json`, `data/`, task/check-in/health ledgers.
- **Quota and check-in** — native adapters where available; honest failure when not.

### 2.3 Agent adapters (output sockets)

An executor adapter is a small contract, not a fork of the core:

```python
visibility() -> dict
ensure() -> str
send_and_collect(text, timeout) -> str
# optional:
select_model(name) / select_effort(level) / checkin() / stop()
```

Or a plugin manifest (`scripts/plugins/*.plugin.json`) for a generic endpoint
executor. Adding one should not change the gate, queue, state machine, console,
or other integrations.

## 3. What is *not* the core

- Any specific hardware vendor, voice cloud, or device protocol.
- Any specific desktop AI vendor, model, subscription, or UI selector.
- Any prompt text, store endpoint, or private deployment topology.
- Any one agent's session format.

Those belong to adapters or deployment configuration. If a change requires
touching many unrelated integrations, the adapter boundary is probably wrong.

## 4. Adding a new socket

### New entry

1. Add an entry record to `scripts/entry_registry.json` (id, kind, auth, policy).
2. Normalize input to a task and call `task_executor.entry_gate`.
3. Record `source`; never bypass the gate.
4. Add a contract test or evidence for the new path.

### New executor

1. Add `scripts/<name>_driver.py` with the contract above.
2. Register it in `agent_registry.json` or a plugin manifest.
3. Register models/effort honestly in `model_catalog.py` (empty list if none).
4. Add one real evidence case.

## 5. Invariants

- One entry gate for every source; no side doors.
- `source` is always recorded; console/MCP/voice/schedule are attributions, not
  separate code paths.
- Local API binds to `127.0.0.1`; tokens and queues stay local.
- BotCabin types into apps the user is already signed in to; it does not take
  over accounts or inject plugins into third-party apps.
- Failures are reported as failures; no fake check-in or fake task success.

## 6. Implementation status (2026-12-13)

The boundaries above are already in place in code; one caveat before touching
entry code:

- `scripts/configure_token.py` is the **core board's HTTP facade** (local API +
  Vue console). It also holds the voice entry's endpoints (pairing, tunnel
  config, daemon start, `/legacy` troubleshooting page), grouped in a
  `小智入口（可选适配器）` block. They are inert until paired and gate no core
  feature.
- `scripts/relay.py` is the voice **entry adapter process**. The installer
  registers its autostart entry only when the machine is already paired; the
  console autostart entry is always registered because scheduling and check-in
  live there.
- The settings page defaults to the **console / MCP** entry; the voice device is
  a second, optional tab. The board is the product, the device is one socket.
- Diagnostics no longer flags a missing voice daemon when the machine is not
  paired; it shows "not enabled (not needed for console/MCP)".

When adding an entry, follow section 4 and keep its endpoints and its runtime
process out of the core's default path.

## 7. Console slash commands (2026-12-13)

The console's new-task box accepts `/name args` for **local, read-only**
commands. This is a core-board affordance, not an entry adapter: nothing is
queued, no agent is called, no credits are spent.

Reference points from other products:

- Slack / Discord: a client-side registry parses `/command args`, the server
  executes it, and unknown commands answer with a pointer to `/help`.
- VS Code command palette: filter-as-you-type, arrow keys, Enter to run.
- Claude Code / ChatGPT: local commands and "skills forwarded to the model"
  share one input box; the prefix decides which path runs.

How BotCabin arranges it:

- **One registry**: `scripts/console_commands.py` declares
  name/aliases/args/desc/handler. `list_commands()` exposes metadata only;
  `parse()` / `run()` execute.
- **Two endpoints**: `GET /api/console/commands` (table) and
  `POST /api/console/command` (`{"line": "/tiers workbuddy GLM-5.3"}`). The POST
  sits behind `_local_guard_ok()` (Origin + `X-Requested-With`), like every
  other write.
- **Frontend**: the composer merges the local table with the selected agent's
  skill catalog into one panel. Enter routes by first token: local command →
  run; skill name → fill the skill chip and keep the rest as task text; anything
  else → dispatch as a task. Panel open/close is derived from the input
  (`computed`), never from an `@input` side effect.
- **Safety boundary**: only help/status/agents/tiers/checkin/diag are
  registered. Stop, delete, config and other high-risk actions stay on page
  buttons with confirmation. `/checkin` is idempotent and reports 今天已签.

Adding a command: append to `COMMANDS`, keep it read-only or explicitly
reversible, return `{ok, title, lines}`, and add a test in
`tests/test_model_params_gate.py` (`ConsoleSlashCommands`).

See `docs/DEVELOPMENT.md` for the code map and `scripts/entry_registry.json` /
`scripts/agent_registry.json` for the live registries.
