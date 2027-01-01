# -*- coding: utf-8 -*-
"""BotCabin 本机服务:控制台 / MCP / 插件共用的本地 API 桥(只监听 127.0.0.1)。

架构位置(见 docs/PLUGBOARD.md):
  这个文件是**核心板的 HTTP 门面**, 不是"小智设备配套工具"。
  · 核心职责: /api/* 本地控制面(任务/执行体/用量/插件/诊断/档位…),
    以及把 Vue 控制台(console/dist)挂到 /console/。
  · 小智语音设备是**可选入口适配器**(entry_registry.json 里 id 为 "xiaozhi"):
    配对、隧道配置、守护启停、/legacy 排障页都在本文件里, 但都是"入口逻辑",
    未配对时这些端点不可用也不影响核心功能。搜索 "小智入口" 可定位这一段。
  · 真正跑语音隧道的是 scripts/relay.py(独立进程, 仅配对后由自启/设置页拉起)。

历史: 最初是"粘贴小智 MCP token"的配置页, 后来长成控制台 API 桥;
2026-12-13 架构归位: 默认入口改为控制台/MCP, 小智降为可选入口。

用法:
  python scripts/configure_token.py           # 默认 http://127.0.0.1:8877
  python scripts/configure_token.py --port 9000
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

sys.path.insert(0, str(Path(__file__).resolve().parent))
import task_queue  # noqa: E402

ROOT = task_queue.ROOT  # 与队列/配置同源:运行时归拢到固定安装目录
CONFIG_FILE = ROOT / "config.json"
STATUS_FILE = ROOT / "data" / "status.json"
# 2027-01-01: 桥启动时刻（/api/bridge-info 返回，桌面壳用来识别旧代码的桥）
_BRIDGE_STARTED_TS = time.time()

# 「语音设备」是可选入口适配器(2026-12-13 物理拆分): 解析接入点 / 握手探活 /
# 配对核销 / 商店地址 / 守护启停 全部搬到 scripts/xiaozhi_entry.py。
# 这里只保留旧名别名, 让本文件内部调用点零改动; 新代码请直接用 xiaozhi_entry。
import xiaozhi_entry as xz  # noqa: E402

normalize_endpoint = xz.normalize_endpoint
probe = xz.probe
_resolve_store = xz.resolve_store
_resolve_store_checked = xz.resolve_store_checked
_autostart_state = xz.autostart_state
_stop_running_relay = xz.stop_running_relay
_start_relay = xz.start_relay

# 控制台仪表盘(2026-11-30): 一页看全 onboard/健康/签到/用例/任务状态
DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="zh"><head><meta charset="utf-8">
<title>BotCabin · 运行状态</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
*{box-sizing:border-box;margin:0;padding:0}
body{font-family:system-ui,-apple-system,sans-serif;background:#0a0e17;color:#e2e8f0;padding:20px}
h1{font-size:1.4em;margin-bottom:16px;color:#38bdf8}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:16px;margin-bottom:24px}
.card{background:#141a2a;border:1px solid #1e293b;border-radius:12px;padding:16px}
.card h3{font-size:.9em;color:#94a3b8;margin-bottom:10px;text-transform:uppercase;letter-spacing:.05em}
.ok{color:#34d399}.fail{color:#f87171}.warn{color:#fbbf24}.dim{color:#64748b}
.badge{display:inline-block;padding:2px 8px;border-radius:4px;font-size:.8em;margin:2px}
.btn{display:inline-block;padding:6px 14px;border-radius:6px;border:none;cursor:pointer;font-size:.85em;margin:2px}
.btn-stop{background:#dc2626;color:#fff}.btn-pause{background:#d97706;color:#fff}
.btn-resume{background:#059669;color:#fff}.btn-onboard{background:#0ea5e9;color:#fff}
table{width:100%;border-collapse:collapse;margin-top:8px}
td,th{padding:6px 8px;border-bottom:1px solid #1e293b;font-size:.85em}
#log{font-family:monospace;font-size:.8em;white-space:pre-wrap;color:#94a3b8;margin-top:16px;max-height:200px;overflow-y:auto}
.refresh{color:#38bdf8;cursor:pointer}
</style></head><body>
<h1>🤖 BotCabin · 运行状态</h1>
<div id="content">加载中…</div>
<div id="log"></div>
<script>
const API = '';
async function refresh() {
  const c = document.getElementById('content');
  try {
    const [health, tasks, agents] = await Promise.all([
      fetch(API+'/api/agent_health').then(r=>r.json()),
      fetch(API+'/api/tasks/status', {method:'POST',headers:{'Content-Type':'application/json','X-Requested-With':'xiaozhi-local'},body:'{}'}).then(r=>r.json()),
      fetch(API+'/api/agents-overview').then(r=>r.json())
    ]);
    let html = '';
    // agents
    html += '<div class="card"><h3>执行体</h3><table>';
    for (const a of (agents.agents||[])) {
      html += '<tr><td>'+a.name+'</td><td>'+(a.enabled?'<span class="ok">✓</span>':'<span class="dim">停用</span>')+'</td></tr>';
    }
    html += '</table></div>';
    // tasks
    html += '<div class="card"><h3>最近任务</h3><table>';
    html += '<tr><th>ID</th><th>Agent</th><th>状态</th></tr>';
    const taskList = (tasks.tasks||[]).slice(-15).reverse();
    for (const t of taskList) {
      const cls = t.status==='done'?'ok':t.status==='failed'?'fail':'dim';
      html += '<tr><td>'+t.task_id+'</td><td>'+t.agent+'</td><td class="'+cls+'">'+t.status+'</td></tr>';
    }
    html += '</table></div>';
    // health
    html += '<div class="card"><h3>健康账本</h3>';
    for (const [name, h] of Object.entries(agents.health || {})) {
      const cls = h.ok ? 'ok' : 'fail';
      html += '<div><span class="'+cls+'">'+(h.ok?'✓':'✗')+'</span> '+name;
      if (h.error) html += ' — '+h.error.code;
      html += '</div>';
    }
    html += '</div>';
    c.innerHTML = html;
  } catch(e) { c.innerHTML = '加载失败: '+e; }
}
refresh(); setInterval(refresh, 30000);
</script></body></html>"""

ARCH_SVG = (ROOT / "assets" / "architecture.svg").read_text(encoding="utf-8") if (ROOT / "assets" / "architecture.svg").exists() else "<svg/>"

CALIB_STATE_FILE = ROOT / "data" / "calibration_state.json"
SCAN_CACHE_FILE = ROOT / "data" / "agent_scan_cache.json"


def _confirm_tasks() -> list:
    """待确认任务列表(confirm 状态;供配置页「任务确认」区渲染)。"""
    try:
        data = json.loads((task_queue.DATA_DIR / "inbox.json").read_text(encoding="utf-8"))
        return [{"id": t["id"], "text": (t.get("text") or "")[:120],
                 "source": t.get("source") or "", "ts": t.get("ts")}
                for t in (data.get("tasks") or []) if t.get("status") == "confirm"]
    except Exception:
        return []


def _calib_state() -> dict:
    """校准状态(从未校准={};done/skipped 由前端提交后写)。"""
    if CALIB_STATE_FILE.exists():
        try:
            return json.loads(CALIB_STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def _resolve_store_checked() -> str | None:
    """(已迁到 xiaozhi_entry.resolve_store_checked)"""
    return xz.resolve_store_checked()


def _calib_opener():
    """不走系统代理(宿主代理设置残留会导致商店请求全挂),直连。"""
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _calib_proxy_get(path_qs: str):
    """转发 GET 到商店校准接口(仅 https 公网域名,防 SSRF);失败返回 None(前端静默降级)。"""
    store = _resolve_store_checked()
    if not store:
        return None
    try:
        from netutil import USER_AGENT
        req = urllib.request.Request(f"{store}{path_qs}", headers={"User-Agent": USER_AGENT})
        with _calib_opener().open(req, timeout=8) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None


def _calib_proxy_post(path_qs: str, payload: dict):
    store = _resolve_store_checked()
    if not store:
        return None
    try:
        from netutil import USER_AGENT
        req = urllib.request.Request(f"{store}{path_qs}",
                                     data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                                     headers={"Content-Type": "application/json", "User-Agent": USER_AGENT},
                                     method="POST")
        with _calib_opener().open(req, timeout=10) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None


def normalize_endpoint(raw: str) -> tuple[str | None, str]:
    """(已迁到 xiaozhi_entry.normalize_endpoint; 保留函数体为空壳以外的兼容)"""
    return xz.normalize_endpoint(raw)


async def probe(endpoint: str, timeout: float = 12.0) -> tuple[bool, str]:
    """(已迁到 xiaozhi_entry.probe)"""
    return await xz.probe(endpoint, timeout)


PAGE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>BotCabin · 接入点配置</title>
<style>
  :root { --blue:#3370ff; --ink:#1f2329; --sub:#646a73; --bg:#f5f7fa; }
  * { box-sizing:border-box; margin:0; padding:0; }
  body { font-family:"Microsoft YaHei","PingFang SC",sans-serif; background:var(--bg); color:var(--ink); }
  .wrap { max-width:980px; margin:0 auto; padding:28px 20px 60px; }
  h1 { font-size:22px; margin-bottom:4px; }
  .desc { color:var(--sub); font-size:13px; margin-bottom:18px; }
  .card { background:#fff; border-radius:12px; padding:22px; box-shadow:0 1px 4px rgba(31,35,41,.08); margin-bottom:18px; }
  .card h2 { font-size:16px; margin-bottom:12px; }
  .arch { width:100%; height:auto; display:block; }
  label { display:block; font-size:13px; color:var(--sub); margin:10px 0 6px; }
  input[type=text] { width:100%; padding:11px 12px; border:1px solid #d0d3d9; border-radius:8px; font-size:14px; }
  input[type=text]:focus { outline:2px solid var(--blue); border-color:transparent; }
  .row { display:flex; gap:10px; align-items:center; margin-top:14px; }
  button { background:var(--blue); color:#fff; border:0; border-radius:8px; padding:11px 26px; font-size:14px; cursor:pointer; }
  button:disabled { opacity:.55; cursor:default; }
  button.ghost { background:#fff; color:var(--blue); border:1px solid var(--blue); }
  #msg { font-size:13px; }
  .ok { color:#0f8a3d; } .bad { color:#d83931; } .wait { color:#b26b00; }
  .steps { font-size:13px; color:var(--sub); line-height:2; }
  .steps b { color:var(--ink); }
  code { background:#f2f3f5; padding:2px 6px; border-radius:4px; font-size:12px; }
  .status-line { font-size:13px; margin-top:8px; color:var(--sub); }
  .dot { display:inline-block; width:9px; height:9px; border-radius:50%; margin-right:6px; }
  .dot.on { background:#0f8a3d; } .dot.off { background:#bbB; }
</style>
</head>
<body>
<div class="wrap">
  <h1>BotCabin · 小智语音接入点配置</h1>
  <div class="desc">token 等同账号钥匙,只保存在本机 config.json,不进任何聊天窗口。</div>

  <div class="card">
    <h2>这套桥是怎么跑的</h2>
    <div class="arch">__ARCH__</div>
  </div>

  <div class="card">
    <h2>⭐ 配对码快速通道(推荐:装完后只填这个)</h2>
    <div class="steps">
      对小智设备说「<b>配对</b>」→ 设备会念一个 6 位配对码(5 分钟内有效)。
      把 6 位数字填到下面点「配对」,系统自动向商店核销并连上你的小智——
      <b>不需要粘贴任何 token</b>。
    </div>
    <label for="pc">6 位配对码</label>
    <input type="text" id="pc" placeholder="如 843210" maxlength="6" inputmode="numeric" autocomplete="off">
    <div class="row">
      <button id="pair">配对并连接</button>
      <span id="pmsg"></span>
    </div>
  </div>

  <div class="card">
    <h2>① 粘贴 MCP 接入点</h2>
    <div class="steps">
      你的小智后台(自建或官方均可)→ 智能体/设备配置 → <b>MCP 接入点</b> → 复制以 <code>wss://</code> 开头的整串粘到下面。<br>
      手头只有纯 token 也可以直接粘,程序会自动拼成官方接入点地址。
    </div>
    <label for="ep">接入点地址(wss://… 或纯 token)</label>
    <input type="text" id="ep" placeholder="wss://api.xiaozhi.me/mcp/?token=…" autocomplete="off">
    <div class="row">
      <button id="save">保存并连接测试</button>
      <button class="ghost" id="refresh">刷新桥接状态</button>
      <span id="msg"></span>
    </div>
    <div class="status-line" id="relay">桥接状态:未加载</div>
  </div>

  <div class="card">
    <h2>② 让 WorkBuddy 干活</h2>
    <div class="steps">
      1. 保持本窗口旁的 <b>relay 常驻守护</b> 在运行(保存成功后它会自动连上小智)。<br>
      2. 语音下达任务:白名单任务当轮执行回话;复杂任务会出现在上方「任务确认」区,
         点「确认执行」后 WorkBuddy 开始处理。<br>
      3. 回到设备旁问:<b>「结果出来了吗」</b>,小智会把 WorkBuddy 的结论朗读出来。
    </div>
  </div>

  <div class="card">
    <h2>③ 商店上报(可选,方案三)</h2>
    <div class="steps">
      填了商店地址和令牌,relay 会每 5 分钟上报一次<b>在线状态与任务计数</b>(不含任何任务文本),
      商店后台就能看到设备在线、成功率,并下发开关;留空则纯本地运行,不上报任何数据。
    </div>
    <label for="ss">商店服务器地址</label>
    <input type="text" id="ss" placeholder="https://商店域名(或 http://127.0.0.1:8899)" autocomplete="off">
    <label for="st">商店令牌</label>
    <input type="text" id="st" placeholder="" autocomplete="off">
  </div>
</div>

<script>
const $ = s => document.querySelector(s);
function postJSON(url, body){
  return fetch(url, { method:'POST', headers:{'Content-Type':'application/json',
                                              'X-Requested-With':'xiaozhi-local'},
                      body: JSON.stringify(body || {}) }).then(r => r.json());
}
function setMsg(t, cls) { const m = $('#msg'); m.textContent = t; m.className = cls || ''; }
async function loadStatus() {
  try {
    const r = await fetch('/api/status'); const j = await r.json();
    if (j.has_config) $('#ep').value = j.endpoint || '';
    if (j.store_server) $('#ss').value = j.store_server;
    if (j.has_store_token) $('#st').placeholder = '已保存(留空保持不变)';
    const d = $('#relay');
    if (j.relay_connected) d.innerHTML = '<span class="dot on"></span>桥接已连接小智云端';
    else if (j.has_config) d.innerHTML = '<span class="dot off"></span>桥接未连接(relay 是否在运行?)';
    else d.innerHTML = '<span class="dot off"></span>尚未保存接入点';
  } catch (e) { $('#relay').textContent = '桥接状态:读取失败'; }
}
$('#save').onclick = async () => {
  const body = { endpoint: $('#ep').value.trim(), store_server: $('#ss').value.trim() };
  const st = $('#st').value.trim();
  if (st) body.store_token = st;   // 留空 = 保持旧令牌
  if (!body.endpoint && !body.store_server && !st) return setMsg('没有要保存的内容', 'bad');
  $('#save').disabled = true; setMsg('正在保存并测试连接…', 'wait');
  try {
    const j = await postJSON('/api/save', body);
    if (j.ok) setMsg('✅ ' + j.message + (j.relay_hint ? ' | ' + j.relay_hint : ''), 'ok');
    else setMsg('❌ ' + j.message, 'bad');
  } catch (e) { setMsg('请求失败:' + e, 'bad'); }
  $('#save').disabled = false;
  loadStatus();
};
$('#refresh').onclick = loadStatus;
$('#pair').onclick = async () => {
  const code = $('#pc').value.trim();
  if (!/^\\d{6}$/.test(code)) return setPmsg('请填 6 位数字配对码(对小智说「配对」可获得)', 'bad');
  $('#pair').disabled = true; setPmsg('正在向商店核销…', 'wait');
  try {
    const j = await postJSON('/api/pair', { code });
    if (j.ok) {
      setPmsg('✅ 配对成功!守护已按隧道模式连接小智,回到设备说话试试。', 'ok');
      loadStatus();
    } else setPmsg('❌ ' + (j.message || '核销失败'), 'bad');
  } catch (e) { setPmsg('请求失败:' + e, 'bad'); }
  $('#pair').disabled = false;
};
function setPmsg(t, cls) { const m = $('#pmsg'); m.textContent = t; m.className = cls || ''; }
loadStatus();
setInterval(loadStatus, 5000);
</script>
</body>
</html>"""


def _resolve_store() -> str:
    """(已迁到 xiaozhi_entry.resolve_store)"""
    return xz.resolve_store()


def _autostart_state() -> dict:
    """(已迁到 xiaozhi_entry.autostart_state)"""
    return xz.autostart_state()


def _autostart_run_commands(frozen: bool, exe, root, has_ep: bool) -> dict:
    """开机自启 HKCU Run 命令: 静默启动到托盘(+ 已配对时语音守护)。

    2027-01-01: 单文件 EXE 必须用 `--tray`/`--relay` 参数(旧写法把
    scripts/configure_token.py 路径传给 EXE, launcher 会当壳模式弹窗, relay
    也被当成壳模式起不来)。源码模式用 pythonw 跑 launcher.py --tray。
    返回 {"botcabin-console": cmd, "botcabin": cmd|None}。
    """
    root = Path(root)
    if frozen:
        exe_p = Path(exe)
        console_cmd = '"%s" --tray' % exe_p
        relay_cmd = '"%s" --relay' % exe_p
    else:
        pyw = Path(exe).with_name("pythonw.exe")
        runner = pyw if pyw.exists() else Path(exe)
        console_cmd = '"%s" "%s" --tray' % (runner, root / "launcher.py")
        relay_cmd = '"%s" "%s"' % (runner, root / "scripts" / "relay.py")
    return {"botcabin-console": console_cmd,
            "botcabin": relay_cmd if has_ep else None}


def _calib_token_safe() -> str:
    """校准鉴权令牌(方案 A):store_token = 配对时按设备签发,天然按设备隔离。
    管理令牌(--admin-token)是运营者密钥,不下发用户配置页。"""
    tok = ""
    if CONFIG_FILE.exists():
        try:
            tok = (json.loads(CONFIG_FILE.read_text(encoding="utf-8")).get("store_token") or "").strip()
        except Exception:
            pass
    return tok


def _calib_agent_id() -> str:
    """配对时登记的 agent_id(校准 submit 需要按设备归属)。"""
    aid = ""
    if CONFIG_FILE.exists():
        try:
            aid = (json.loads(CONFIG_FILE.read_text(encoding="utf-8")).get("agent_id") or "").strip()
        except Exception:
            pass
    if not aid and CALIB_STATE_FILE.exists():
        try:
            aid = str(_calib_state().get("agent_id") or "").strip()
        except Exception:
            pass
    return aid


def _stop_running_relay() -> int:
    """(已迁到 xiaozhi_entry.stop_running_relay)"""
    return xz.stop_running_relay()


def _start_relay() -> None:
    """(已迁到 xiaozhi_entry.start_relay)"""
    xz.start_relay()


# v0.8 仪表盘版页面(体检/待办/图文教程/一键修复);加载失败回退旧页面
try:
    from settings_page import HTML as _DASHBOARD
    PAGE = _DASHBOARD
except Exception:
    pass


class LocalHTTPServer(ThreadingHTTPServer):
    """本机桥监听：提高 backlog，避免控制台多请求并发时短暂拒绝连接。"""
    daemon_threads = True
    request_queue_size = 64
    allow_reuse_address = True


class Handler(BaseHTTPRequestHandler):
    def _send(self, code: int, body: bytes, ctype: str,
              headers: dict | None = None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (headers or {}).items():
            self.send_header(str(k), str(v))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        _a2a_path = urlparse(self.path).path
        if _a2a_path in ("/.well-known/agent-card.json", "/a2a/agent-card.json"):
            try:
                import a2a_server
                _host = self.headers.get("Host") or "127.0.0.1"
                _base = "http://%s/a2a" % _host
                _code, _body = a2a_server.handle_get_agent_card(dict(self.headers), _base)
            except Exception:
                _code, _body = 500, {"error": "agent card unavailable"}
            self._send(_code, json.dumps(_body, ensure_ascii=False).encode("utf-8"),
                       "application/json; charset=utf-8")
            return
        if _a2a_path == "/api/a2a-prefs":
            try:
                import a2a_server
                self._send(200, json.dumps({"ok": True, "prefs": a2a_server.get_prefs()},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception:
                self._send(500, json.dumps({"ok": False, "message": "读取失败"},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        # 2026-12-05 产品收口: 根路径/旧仪表盘统一跳转到 Vue 控制台,
        # 旧 HTML 页保留在 /legacy 供排障(其 API 仍可用)。
        if self.path in ("/", "/index.html"):
            self.send_response(302)
            self.send_header("Location", "/console/#/home")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if self.path == "/dashboard":
            self.send_response(302)
            self.send_header("Location", "/console/#/diag")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if self.path == "/legacy":
            page = PAGE.replace("__ARCH__", ARCH_SVG)
            self._send(200, page.encode("utf-8"), "text/html; charset=utf-8")
            return
        if self.path == "/legacy/dashboard":
            self._send(200, DASHBOARD_HTML.encode("utf-8"),
                       "text/html; charset=utf-8")
            return
        # ---- M2 控制台 API 补齐(gap audit 2026-12-03) ----
        _m2p = urlparse(self.path).path
        if _m2p in ("/api/sessions", "/api/onboard/report",
                    "/api/plugins", "/api/agent_health", "/api/brand",
                    "/api/install_verify"):
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import m2_api as _m2
                if _m2p == "/api/sessions":
                    q = parse_qs(urlparse(self.path).query)
                    lim = int((q.get("limit") or ["50"])[0])
                    self._send(200, _m2.sessions_list(lim).encode("utf-8"),
                               "application/json; charset=utf-8")
                elif _m2p == "/api/onboard/report":
                    self._send(200, _m2.onboard_report().encode("utf-8"),
                               "application/json; charset=utf-8")
                elif _m2p == "/api/agent_health":
                    # 2026-12-05 补: api.js/旧仪表盘早有调用, 服务端一直无路由
                    self._send(200, _m2.agent_health().encode("utf-8"),
                               "application/json; charset=utf-8")
                elif _m2p == "/api/brand":
                    # 品牌单一来源(scripts/brand.py): 控制台标题/侧栏/版本
                    import brand as _brand
                    self._send(200, json.dumps(
                        {"ok": True, **_brand.as_dict()},
                        ensure_ascii=False).encode("utf-8"),
                        "application/json; charset=utf-8")
                elif _m2p == "/api/install_verify":
                    # 安装自检(设置页按钮): 文件/依赖/自启/服务/扫描/快捷方式
                    self._send(200, _m2.install_verify().encode("utf-8"),
                               "application/json; charset=utf-8")
                else:
                    self._send(200, _m2.plugins_list().encode("utf-8"),
                               "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        # ---- M2 管理台静态托管(console/dist, hash 路由) ----
        if self.path == "/console" or self.path.startswith("/console/"):
            _rel = self.path[len("/console"):].lstrip("/")
            if not _rel:
                _rel = "index.html"
            _base = (Path(__file__).resolve().parent.parent
                     / "console" / "dist").resolve()
            _f = (_base / _rel).resolve()
            if not str(_f).startswith(str(_base)):
                self._send(403, b"forbidden", "text/plain")
                return
            if _f.is_file():
                ct = {"html": "text/html; charset=utf-8",
                      "js": "application/javascript",
                      "css": "text/css",
                      "png": "image/png", "svg": "image/svg+xml",
                      "ico": "image/x-icon", "json": "application/json"}.get(
                    _f.suffix.lstrip("."), "application/octet-stream")
                self._send(200, _f.read_bytes(), ct)
            else:
                # hash 路由: 未知路径回 index.html; 构建产物缺失时给人话
                # 而非抛异常(安装布局曾缺 console/dist → 控制台断链)
                idx = _base / "index.html"
                if idx.is_file():
                    self._send(200, idx.read_bytes(),
                               "text/html; charset=utf-8")
                else:
                    self._send(503, (
                        "控制台构建产物缺失(console/dist): 请重新运行安装, "
                        "或在 console/ 目录执行 npm run build").encode("utf-8"),
                        "text/plain; charset=utf-8")
            return
        # ---- M2 控制台 API(2026-12-01, 实现集中 m2_api.py) ----
        _p = urlparse(self.path).path
        if _p == "/api/a2a-remotes":
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import m2_api
                self._send(200, m2_api.a2a_remotes_list().encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)[:200]},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if _p == "/api/insights":
            try:
                q = parse_qs(urlparse(self.path).query)
                days = int((q.get("days") or ["7"])[0])
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import m2_api
                self._send(200, m2_api.insights_overview(days).encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if _p == "/api/workspaces":
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import m2_api
                self._send(200, m2_api.workspaces_list().encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)[:200]},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if _p == "/api/project-memory":
            try:
                q = parse_qs(urlparse(self.path).query)
                pk = (q.get("project_key") or [""])[0]
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import m2_api
                self._send(200, m2_api.project_memory_list(pk).encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if _p == "/api/insights/alerts":
            try:
                q = parse_qs(urlparse(self.path).query)
                days = int((q.get("days") or ["7"])[0])
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import m2_api
                self._send(200, m2_api.insights_alerts(days).encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if _p == "/api/usage":
            try:
                # parse_qs 已在模块级导入(第26行); 此处的局部 import 会把
                # parse_qs 变成本函数局部名, 导致同函数内更早的引用炸
                # UnboundLocalError(2026-12-04 agents-scan 实测), 故删。
                q = parse_qs(urlparse(self.path).query)
                days = int((q.get("days") or ["7"])[0])
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import m2_api
                self._send(200, m2_api.usage_overview(days).encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        _p = urlparse(self.path).path
        if _p == "/api/agents-scan":
            # 本机会话扫描(2026-12-04, 机制移植 magpie agent-office):
            # WB/CB/Qoder 本地 jsonl 会话 + Trae/豆包进程状态
            try:
                q = parse_qs(urlparse(self.path).query)
                n = int((q.get("n") or ["12"])[0])
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import agent_sessions
                self._send(200, json.dumps(
                    agent_sessions.scan(per_agent=n),
                    ensure_ascii=False).encode("utf-8"),
                    "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if _p == "/api/quota-windows":
            # 统一额度窗口(2026-12-04): 直接消费本机 magpie 标准化数据
            # (quotas/credits-daily/plugin-checkin), 字段对齐 magpie schema
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import quota_windows
                q = parse_qs(urlparse(self.path).query)
                if (q.get("usage") or [""])[0] == "1":
                    days = int((q.get("days") or ["7"])[0])
                    body = quota_windows.usage_by_agent(days)
                else:
                    body = quota_windows.quota_windows()
                self._send(200, json.dumps(body, ensure_ascii=False)
                           .encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if _p == "/api/agent-roster":
            # 统一 Agent 可用性快照: 安装/运行/启用/CLI/GUI 状态单一来源
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import agent_roster
                q = parse_qs(urlparse(self.path).query)
                fresh = (q.get("fresh") or [""])[0] in ("1", "true", "yes")
                if fresh:
                    agent_roster.invalidate_cache()
                self._send(200, json.dumps(
                    agent_roster.snapshot(use_cache=not fresh),
                    ensure_ascii=False).encode("utf-8"),
                    "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "agents": [],
                                            "message": str(e)[:160]},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if _p == "/api/agents-overview":
            # C4 操作员视图(2026-12-02): 运行状态+最近任务+健康+签到+模型
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import m2_api
                self._send(200, m2_api.agent_ops_overview().encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if _p == "/api/onboarding/summary":
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import onboarding
                self._send(200, onboarding.summary_json().encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if _p == "/api/checkin-prefs":
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import m2_api
                self._send(200, m2_api.checkin_prefs_json().encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "items": [],
                                            "message": str(e)},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if _p == "/api/recurring":
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import m2_api
                self._send(200, m2_api.recurring_list_json().encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "items": [],
                                            "message": str(e)},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if _p == "/api/whats-new":
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import whats_new
                self._send(200, whats_new.summary_json().encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "show": False,
                                            "message": str(e)},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if _p == "/api/failure-ledger":
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import failure_ledger
                summary = failure_ledger.summary()
                try:
                    import client_events
                    summary["semantic_pending_upload"] = client_events.pending_count()
                except Exception:
                    summary["semantic_pending_upload"] = 0
                payload = {"ok": True,
                           "summary": summary,
                           "recent": failure_ledger.read_recent(20)}
                self._send(200, json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if _p == "/api/feedback/diagnostics":
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import feedback
                self._send(200, feedback.diagnostics_json().encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if _p == "/api/tasks":
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import m2_api
                q = parse_qs(urlparse(self.path).query)
                summary = (q.get("summary") or [""])[0].lower() in ("1", "true", "yes")
                task_id = str((q.get("task_id") or [""])[0] or "").strip()[:128]
                self._send(200, m2_api.tasks_view(summary=summary,
                                                 task_id=task_id or None).encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if _p in ("/api/template-library", "/api/template-library/export"):
            # NF-07: 统一任务/计划/流水线模板库（本地只读列表/导出）
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import m2_api
                q = parse_qs(urlparse(self.path).query)
                if _p.endswith("/export"):
                    body = m2_api.template_library_export((q.get("id") or [""])[0])
                else:
                    body = m2_api.template_library_list()
                self._send(200, body.encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)[:200]},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if _p == "/api/templates":
            # beta.4 E5/B4-34: 常用任务模板（本地 CRUD）
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import templates as _tpl
                self._send(200, _tpl.list_templates_json().encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "items": [],
                                            "message": str(e)[:160]},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if _p == "/api/model_registry":
            # beta.4 E6/B4-28: 只读规范模型登记表（Phase 0）
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import model_registry
                self._send(200, model_registry.registry_json().encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "models": [],
                                            "message": str(e)[:160]},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if _p == "/api/model_first/status":
            # beta.4 E6/B4-29: 模型优先实验开关状态（默认关闭，只读）
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import model_router
                self._send(200, model_router.status_json().encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "enabled": False,
                                            "message": str(e)[:160]},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if _p == "/api/client_events/summary":
            # beta.4 E4: 本机事件汇总（只读，不含原始 payload/正文）
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import client_events
                q = parse_qs(urlparse(self.path).query)
                try:
                    days = int((q.get("days") or ["7"])[0] or 7)
                except (TypeError, ValueError):
                    days = 7
                self._send(200, client_events.summary(days=days).encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if _p in ("/api/local_insights", "/api/local_insights/export.csv"):
            # beta.4 E4/B4-22: 本地聚合统计/CSV 导出（只含计数，不含正文/路径/模型原值）
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import local_insights
                q = parse_qs(urlparse(self.path).query)
                try:
                    days = int((q.get("days") or ["7"])[0] or 7)
                except (TypeError, ValueError):
                    days = 7
                if _p.endswith("export.csv"):
                    body = ("\ufeff" + local_insights.export_csv(days=days)).encode("utf-8")
                    self._send(200, body, "text/csv; charset=utf-8",
                               {"Content-Disposition":
                                'attachment; filename="botcabin-local-insights.csv"'})
                else:
                    self._send(200, local_insights.build(days=days).encode("utf-8"),
                               "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)[:160]},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if _p in ("/api/worktrees", "/api/worktrees/inspect",
                  "/api/pipelines", "/api/pipelines/status"):
            # P0-4: Git Worktree 隔离与有界异构编排流水线（只读查询）
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                q = parse_qs(urlparse(self.path).query)
                if _p == "/api/worktrees":
                    import worktree_manager as _wm
                    body = json.dumps({"ok": True, "items": _wm.list_worktrees(active_only=False)},
                                      ensure_ascii=False)
                elif _p == "/api/worktrees/inspect":
                    import worktree_manager as _wm
                    tid = (q.get("task_id") or [""])[0]
                    body = json.dumps(_wm.inspect_worktree(tid), ensure_ascii=False)
                elif _p == "/api/pipelines":
                    import orchestrator_chains as _oc
                    lim = int((q.get("limit") or ["20"])[0] or 20)
                    body = json.dumps({
                        "ok": True,
                        "pipelines": _oc.list_pipelines(),
                        "runs": _oc.list_runs(limit=lim),
                    }, ensure_ascii=False)
                else:
                    import orchestrator_chains as _oc
                    rid = (q.get("run_id") or [""])[0]
                    body = json.dumps(_oc.get_run(rid), ensure_ascii=False)
                self._send(200, body.encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)[:160]},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if _p in ("/api/plans", "/api/plan"):
            # beta.5 核心 1：可接管任务计划（模板/草稿/运行列表/详情）
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import task_planner as _tp
                q = parse_qs(urlparse(self.path).query)
                if _p == "/api/plans":
                    body = json.dumps(_tp.dashboard(), ensure_ascii=False)
                else:
                    pid = str((q.get("plan_id") or q.get("id") or [""])[0] or "")
                    body = json.dumps(_tp.get_plan(pid), ensure_ascii=False)
                self._send(200, body.encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)[:160]},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if _p in ("/api/scheduler/rank", "/api/scheduler/plan", "/api/scheduler/prefs"):
            # P0-2 / P1-B: 动态多信号调度评分、推荐链规划与策略查询（只读，不触发 CDP/桌面）
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import smart_scheduler as _ss
                q = parse_qs(urlparse(self.path).query)
                if _p == "/api/scheduler/prefs":
                    body = json.dumps({"ok": True, **_ss.get_prefs(),
                                       "strategies": list(_ss.STRATEGIES.keys())},
                                      ensure_ascii=False)
                else:
                    _loc_q = str((q.get("local_only") or [""])[0]).lower() in ("1", "true", "yes")
                    if not _loc_q:
                        try:
                            import privacy_firewall as _pf_q
                            _loc_q = bool((_pf_q.get_prefs() or {}).get("local_only"))
                        except Exception:
                            _loc_q = False
                    _fn = _ss.plan_route if _p == "/api/scheduler/plan" else _ss.rank_agents
                    res = _fn(
                        text=(q.get("text") or [""])[0][:2000],
                        strategy=(q.get("strategy") or [""])[0] or None,
                        task_type=(q.get("task_type") or [""])[0] or None,
                        local_only=_loc_q,
                    )
                    body = json.dumps(res, ensure_ascii=False)
                self._send(200, body.encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)[:160]},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if _p == "/api/privacy/consent":
            # 首次启动明确同意：匿名产品改进统计（只读状态；写入走 POST）
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import failure_ledger
                self._send(200, json.dumps(failure_ledger.consent_state(),
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)[:160]},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if _p in ("/api/privacy/status", "/api/privacy/audit"):
            # beta.5 B5-P1/P7: 隐私防火墙状态/脱敏审计（只读，绝不含原文）
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import privacy_firewall as _pf
                if _p == "/api/privacy/status":
                    body = _pf.status_json()
                else:
                    q = parse_qs(urlparse(self.path).query)
                    try:
                        lim = int((q.get("limit") or ["50"])[0] or 50)
                    except (TypeError, ValueError):
                        lim = 50
                    body = _pf.audit_json(limit=lim)
                self._send(200, body.encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)[:160]},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if _p == "/api/stats/brief":
            # beta.4 M7: 首页三数字最小统计（只读、本地按需、不含正文/路径）
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import m2_api
                q = parse_qs(urlparse(self.path).query)
                try:
                    days = int((q.get("days") or ["1"])[0] or 1)
                except (TypeError, ValueError):
                    days = 1
                self._send(200, m2_api.stats_brief(days=days).encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if _p == "/api/tasks/artifact":
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import m2_api
                q = parse_qs(urlparse(self.path).query)
                tid = (q.get("task_id") or [""])[0]
                turn = (q.get("turn") or [""])[0]
                self._send(200, m2_api.task_artifact(tid, turn).encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if _p == "/api/tasks/report":
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import m2_api
                q = parse_qs(urlparse(self.path).query)
                tid = (q.get("task_id") or [""])[0]
                fmt = (q.get("format") or ["md"])[0]
                self._send(200, m2_api.task_report(tid, fmt).encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)},
                                           ensure_ascii=False).encode("utf-8"),
                                           "application/json; charset=utf-8")
            return
        if _p == "/api/bridge-info":
            # 2027-01-01: 本机桥身份/代码指纹（只读）。桌面壳启动时用来识别
            # 端口上是否趴着一份旧代码的桥（旧壳/源码桥），旧桥不能复用。
            try:
                import build_stamp
                _stamp = build_stamp.code_stamp()
            except Exception:
                _stamp = ""
            try:
                self._send(200, json.dumps({
                    "ok": True, "pid": os.getpid(),
                    "started_ts": _BRIDGE_STARTED_TS, "stamp": _stamp,
                    "root": str(ROOT),
                    "frozen": bool(getattr(sys, "frozen", False)),
                }, ensure_ascii=False).encode("utf-8"),
                    "application/json; charset=utf-8")
            except Exception:
                pass
            return
        if _p == "/api/shell-prefs":
            # 桌面壳偏好：关窗驻留托盘开关（纯本地文件；桌面壳点 × 时读取）
            try:
                import shell_prefs
                self._send(200, json.dumps({"ok": True, "prefs": shell_prefs.get_prefs()},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception:
                self._send(500, json.dumps({"ok": False, "message": "读取失败"},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if _p == "/api/tasks/diagnostic":
            # beta.4 M3: 本地失败诊断摘要（脱敏、GET 只读；前端先预览/复制）
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import task_state as _ts
                import task_diagnostic as _td
                q = parse_qs(urlparse(self.path).query)
                tid = (q.get("task_id") or [""])[0]
                task = _ts.get_task(tid) if tid else None
                if not task:
                    self._send(404, json.dumps(
                        {"ok": False, "message": "任务不存在"},
                        ensure_ascii=False).encode("utf-8"),
                        "application/json; charset=utf-8")
                    return
                self._send(200, json.dumps({
                    "ok": True, "diagnostic": _td.diagnostic_summary(task),
                    "text": _td.diagnostic_text(task),
                }, ensure_ascii=False).encode("utf-8"),
                    "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)},
                                           ensure_ascii=False).encode("utf-8"),
                    "application/json; charset=utf-8")
            return
        if _p in ("/api/programs", "/api/programs/get"):
            # 组织层 v1(2026-12-20): Program 概览 / 详情(只读)
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import m2_api
                q = parse_qs(urlparse(self.path).query)
                if _p == "/api/programs":
                    body = m2_api.programs_view((q.get("limit") or ["50"])[0])
                else:
                    body = m2_api.program_get((q.get("program_id") or [""])[0])
                self._send(200, body.encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if _p in ("/api/models", "/api/capabilities", "/api/netdiag", "/api/logs/tail",
                  "/api/sessions/export", "/api/sessions"):
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import m2_api
                if _p == "/api/models":
                    self._send(200, m2_api.models_overview().encode("utf-8"),
                               "application/json; charset=utf-8")
                elif _p == "/api/capabilities":
                    self._send(200, m2_api.capabilities_overview().encode("utf-8"),
                               "application/json; charset=utf-8")
                elif _p == "/api/netdiag":
                    self._send(200, m2_api.netdiag().encode("utf-8"),
                               "application/json; charset=utf-8")
                elif _p == "/api/logs/tail":
                    q = urlparse(self.path).query
                    n = 100
                    for kv in q.split("&"):
                        if kv.startswith("n="):
                            n = int(kv[2:] or 100)
                    self._send(200, m2_api.logs_tail(n).encode("utf-8"),
                               "application/json; charset=utf-8")
                elif _p == "/api/sessions":
                    self._send(200, m2_api.sessions_list(50).encode("utf-8"),
                               "application/json; charset=utf-8")
                else:  # /api/sessions/export
                    csv_text = m2_api.sessions_export()
                    self._send(200, csv_text.encode("utf-8-sig"),
                               "text/csv; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if self.path == "/api/console/commands":
            # 控制台斜杠命令的清单(给前端 / 补全面板用; 2026-12-13)
            try:
                import console_commands
                self._send(200, json.dumps(
                    {"ok": True, "commands": console_commands.list_commands()},
                    ensure_ascii=False).encode("utf-8"),
                    "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "commands": [],
                                            "message": str(e)[:120]},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if self.path == "/api/discovery":
            # 首次配置: 找已安装的 5 个执行体(只读, 不启动)
            try:
                import agent_discovery
                self._send(200, json.dumps(
                    {"ok": True, "agents": agent_discovery.discover()},
                    ensure_ascii=False).encode("utf-8"),
                    "application/json; charset=utf-8")
            except Exception as e:
                self._send(200, json.dumps(
                    {"ok": False, "agents": {}, "message": str(e)[:120]},
                    ensure_ascii=False).encode("utf-8"),
                    "application/json; charset=utf-8")
            return
        if self.path == "/api/agent-catalog":
            # 本机 Agent 自动发现 + 支持/适配目录(2026-12-17): 只读扫描
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import m2_api
                self._send(200, m2_api.agent_catalog_json().encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(200, json.dumps(
                    {"ok": False, "installed": [], "message": str(e)[:120]},
                    ensure_ascii=False).encode("utf-8"),
                    "application/json; charset=utf-8")
            return
        if self.path == "/api/update/check":
            # 客户端更新检查(2026-12-13): https + 域名白名单 + 拒绝内网/重定向
            try:
                import brand
                import updater
                r = updater.check(current=brand.version())
                self._send(200, json.dumps({"ok": True, **r},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(200, json.dumps(
                    {"ok": False, "has_update": False,
                     "message": str(e)[:160]},
                    ensure_ascii=False).encode("utf-8"),
                    "application/json; charset=utf-8")
            return
        if self.path == "/api/update/status":
            # 更新任务状态(下载进度/可安装), 2026-12-14 Phase 2
            try:
                import updater
                self._send(200, json.dumps({"ok": True, **updater.status()},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(200, json.dumps(
                    {"ok": False, "state": "idle", "message": str(e)[:160]},
                    ensure_ascii=False).encode("utf-8"),
                    "application/json; charset=utf-8")
            return
        if self.path == "/api/remote/status":
            # 远程接入状态(2026-12-14): 监听心跳/主体/限额/审计末尾。
            # 只读: 不含令牌明文, 也不含哈希。
            try:
                import remote_gateway
                self._send(200, json.dumps(remote_gateway.status(),
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(200, json.dumps({"ok": False, "listening": False,
                                            "message": str(e)[:160]},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if self.path.split("?")[0] == "/api/decisions":
            # 决策账本(2026-12-14): 待选择/待确认的处置记录 + 学到的偏好
            try:
                _q = parse_qs(urlparse(self.path).query)
                import decisions
                self._send(200, json.dumps(decisions.view(
                    limit=int((_q.get("limit") or ["50"])[0] or 50),
                    days=float((_q.get("days") or ["7"])[0] or 7)),
                    ensure_ascii=False).encode("utf-8"),
                    "application/json; charset=utf-8")
            except Exception as e:
                self._send(200, json.dumps(
                    {"ok": False, "stats": {}, "items": [], "prefs": [],
                     "message": str(e)[:160]},
                    ensure_ascii=False).encode("utf-8"),
                    "application/json; charset=utf-8")
            return
        if self.path == "/api/attention":
            # 需要用户处理的事项(2026-12-14): 分叉/确认/权限失败 + 执行体异常
            try:
                import m2_api
                self._send(200, m2_api.attention_view().encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(200, json.dumps(
                    {"ok": False, "count": 0, "tasks": [], "agents": [],
                     "message": str(e)[:160]},
                    ensure_ascii=False).encode("utf-8"),
                    "application/json; charset=utf-8")
            return
        if self.path == "/api/watchdog":
            # 执行体健康巡检(P4, 2026-12-13): 只读状态, 不触发任何启动
            try:
                import agent_watchdog
                st = agent_watchdog.status()
                self._send(200, json.dumps(
                    {"ok": True, "agents": st.get("agents") or {},
                     "attention": agent_watchdog.attention(),
                     "ts": st.get("ts") or 0},
                    ensure_ascii=False).encode("utf-8"),
                    "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "agents": {},
                                            "message": str(e)[:120]},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if self.path == "/api/selfcheck":
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import selfcheck
                items = selfcheck.run_checks()
                self._send(200, json.dumps({"items": items,
                                            "summary": selfcheck.summary(items)},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
        elif self.path in ("/", "/index.html"):
            # 已在上方 302 到 /console; 此分支保留为兜底(不可达)
            self.send_response(302)
            self.send_header("Location", "/console/#/home")
            self.send_header("Content-Length", "0")
            self.end_headers()
        elif self.path == "/api/status":
            # 入口侧字段(配对/隧道/商店)由入口适配器提供; 核心字段(安装路径/
            # MCP 命令/自启/待确认)留在这里 —— 2026-12-13 物理拆分
            ent = xz.status()
            cfg = {}
            if CONFIG_FILE.exists():
                try:
                    cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
                except Exception:
                    cfg = {}
            body = json.dumps({
                "has_config": ent["has_config"],
                "endpoint": ent["endpoint"],
                "relay_connected": ent["relay_connected"],
                "store_server": ent["store_server"],
                "has_store_token": ent["has_store_token"],
                "device_caps": cfg.get("device_caps") or {},
                "confirm_tasks": _confirm_tasks(),
                # 无设备入口(2026-12-05): 控制台可把 MCP 客户端接入命令直接给用户,
                # 路径由服务端提供(安装目录随机器不同, 不能写死在前端)
                "install_dir": str(Path(__file__).resolve().parent.parent),
                "mcp_server": str(Path(__file__).resolve().parent / "mcp_server.py"),
                # 开机自启真实状态(2026-12-05): 安装器默认已写, 设置页如实显示
                "autostart": _autostart_state(),
            }, ensure_ascii=False).encode("utf-8")
            self._send(200, body, "application/json; charset=utf-8")
        elif self.path in ("/api/agents", "/api/agents-overview"):
            # 执行体总览:注册信息 + 运行状态(配置页「执行体」卡数据源;
            # /api/agents-overview 为 console 命名别名, 2026-12-02 补——
            # 此前 console/dashboard 调 overview 一直 404)
            try:
                import agent_router
                body = json.dumps(agent_router.agents_overview(),
                                  ensure_ascii=False).encode("utf-8")
                self._send(200, body, "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)[:120]},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
        elif self.path == "/api/calib/state":
            # 校准状态 + 是否有商店令牌(布尔,不回传令牌原文)
            st = _calib_state()
            st["has_admin_token"] = bool(_calib_token_safe())
            self._send(200, json.dumps(st, ensure_ascii=False).encode("utf-8"),
                       "application/json; charset=utf-8")
        elif self.path.startswith("/api/calib/last"):
            qs = parse_qs(urlparse(self.path).query)
            since = (qs.get("since") or ["0"])[0]
            r = _calib_proxy_get(f"/api/calibration/last?token={_calib_token_safe()}&since={since}")
            if r is None:
                self._send(502, json.dumps({"ok": False, "text": ""}).encode("utf-8"),
                           "application/json; charset=utf-8")
            else:
                self._send(200, json.dumps(r, ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
        else:
            self._send(404, b"not found", "text/plain")

    def _local_guard_ok(self) -> bool:
        """本机来源守卫:所有写操作(POST)只接受本页自身发出的请求。
        校验两点:Origin 缺失或以 http://127.0.0.1:<port>/http://localhost:<port> 开头;
        自定义头 X-Requested-With = xiaozhi-local(浏览器跨站表单/JS 无法伪造该头)。
        外部网页对本端口的 POST 因此被拒(CSRF 防护);GET 只读端点不受影响。"""
        origin = (self.headers.get("Origin") or "").strip()
        if origin:
            ok_origin = origin.startswith("http://127.0.0.1:") or origin.startswith("http://localhost:")
            if not ok_origin:
                return False
        return (self.headers.get("X-Requested-With") or "") == "xiaozhi-local"

    def do_POST(self) -> None:
        if urlparse(self.path).path in ("/a2a", "/a2a/rpc", "/a2a/v1/message:send"):
            try:
                _len = int(self.headers.get("Content-Length") or 0)
            except Exception:
                _len = -1
            if _len < 0 or _len > 256 * 1024:
                self._send(413, json.dumps({"error": "payload too large"}).encode("utf-8"),
                           "application/json; charset=utf-8")
                return
            try:
                _raw = self.rfile.read(_len) if _len else b"{}"
                _payload = json.loads(_raw.decode("utf-8") or "{}")
                if not isinstance(_payload, dict):
                    raise ValueError("expected object")
            except Exception:
                self._send(400, json.dumps({"error": "invalid JSON body"}).encode("utf-8"),
                           "application/json; charset=utf-8")
                return
            try:
                import a2a_server
                _code, _body = a2a_server.handle_rpc(_payload, dict(self.headers))
            except Exception:
                _code, _body = 500, {"error": "internal A2A error"}
            self._send(_code, json.dumps(_body, ensure_ascii=False).encode("utf-8"),
                       "application/json; charset=utf-8")
            return
        if not self._local_guard_ok():
            self._send(403, json.dumps({"ok": False,
                                        "message": "仅允许本机配置页发起的写操作"}).encode("utf-8"),
                       "application/json; charset=utf-8")
            return
        if urlparse(self.path).path == "/api/bridge/shutdown":
            # 2027-01-01: 仅供桌面壳在确认空闲后重启旧桥（本机守卫+令牌头）。
            try:
                self._send(200, json.dumps({"ok": True, "pid": os.getpid()}).encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception:
                pass

            def _stop_bridge():
                time.sleep(0.2)
                try:
                    self.server.shutdown()
                except Exception:
                    pass
                time.sleep(1.0)
                os._exit(0)

            threading.Thread(target=_stop_bridge, daemon=True,
                             name="bridge-shutdown").start()
            return
        if urlparse(self.path).path == "/api/shell-prefs":
            # 桌面壳偏好：关窗驻留托盘开关（纯本地文件；桌面壳点 × 时读取）
            try:
                _len = int(self.headers.get("Content-Length") or 0)
                if _len < 0 or _len > 65536:
                    raise ValueError("invalid Content-Length")
                _payload = json.loads(self.rfile.read(_len).decode("utf-8")) if _len else {}
                import shell_prefs
                _prefs = shell_prefs.set_prefs(_payload if isinstance(_payload, dict) else {})
                self._send(200, json.dumps({"ok": True, "prefs": _prefs},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            except ValueError as e:
                self._send(400, json.dumps({"ok": False, "message": str(e)[:120]},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception:
                self._send(500, json.dumps({"ok": False, "message": "保存失败"},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if urlparse(self.path).path == "/api/a2a-prefs":
            try:
                _len = int(self.headers.get("Content-Length") or 0)
                if _len < 0 or _len > 65536:
                    raise ValueError("invalid Content-Length")
                _payload = json.loads(self.rfile.read(_len).decode("utf-8")) if _len else {}
                import a2a_server
                _prefs = a2a_server.save_prefs(_payload)
                self._send(200, json.dumps({"ok": True, "prefs": _prefs},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            except ValueError as e:
                self._send(400, json.dumps({"ok": False, "message": str(e)[:120]},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception:
                self._send(500, json.dumps({"ok": False, "message": "保存失败"},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if urlparse(self.path).path in ("/api/a2a-remotes/add", "/api/a2a-remotes/remove",
                                        "/api/a2a-remotes/toggle", "/api/a2a-remotes/send"):
            _a2a_route = urlparse(self.path).path
            try:
                _a2a_len = int(self.headers.get("Content-Length", 0))
                if _a2a_len < 0 or _a2a_len > 262144:
                    raise ValueError("invalid Content-Length")
                _a2a_payload = json.loads(self.rfile.read(_a2a_len).decode("utf-8")) \
                    if _a2a_len else {}
                if not isinstance(_a2a_payload, dict):
                    _a2a_payload = {}
            except Exception:
                _a2a_payload = {}
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import m2_api
                if _a2a_route == "/api/a2a-remotes/add":
                    body = m2_api.a2a_remote_add(_a2a_payload)
                elif _a2a_route == "/api/a2a-remotes/remove":
                    body = m2_api.a2a_remote_remove(_a2a_payload)
                elif _a2a_route == "/api/a2a-remotes/toggle":
                    body = m2_api.a2a_remote_toggle(_a2a_payload)
                else:
                    body = m2_api.a2a_remote_send(_a2a_payload)
                self._send(200, body.encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)[:200]},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        # ---- M2 控制台 API(2026-12-01, 实现集中 m2_api.py) ----
        if self.path == "/api/tasks/status":
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import m2_api
                self._send(200, m2_api.tasks_status().encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if self.path in ("/api/project-memory/save", "/api/project-memory/delete",
                         "/api/project-memory/context"):
            try:
                length = int(self.headers.get("Content-Length", 0))
                payload = json.loads(self.rfile.read(length).decode("utf-8")) \
                    if length else {}
            except Exception:
                payload = {}
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import m2_api
                if self.path == "/api/project-memory/save":
                    body = m2_api.project_memory_save(payload)
                elif self.path == "/api/project-memory/delete":
                    body = m2_api.project_memory_delete(payload)
                else:
                    body = m2_api.project_memory_context(payload)
                self._send(200, body.encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if self.path in ("/api/workspaces/save", "/api/workspaces/delete",
                         "/api/workspaces/link", "/api/workspaces/context"):
            if not self._local_guard_ok():
                self._send(403, json.dumps({"ok": False,
                                            "message": "仅允许本机配置页发起的写操作"}).encode("utf-8"),
                           "application/json; charset=utf-8")
                return
            try:
                length = int(self.headers.get("Content-Length", 0))
                payload = json.loads(self.rfile.read(length).decode("utf-8")) \
                    if length else {}
            except Exception:
                payload = {}
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import m2_api
                if self.path == "/api/workspaces/save":
                    body = m2_api.workspaces_save(payload)
                elif self.path == "/api/workspaces/delete":
                    body = m2_api.workspaces_delete(payload)
                elif self.path == "/api/workspaces/link":
                    body = m2_api.workspaces_link(payload)
                else:
                    body = m2_api.workspaces_context(payload)
                self._send(200, body.encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)[:200]},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if self.path == "/api/update/download":
            # 客户端更新下载(后台线程; 进行中重复点击幂等返回当前状态)。
            # 地址/校验值只认服务端自己读到的官方清单, 不采信请求体里的值。
            try:
                import brand
                import updater
                # POST 请求体按约定读掉(连接复用时不串包)
                _len = int(self.headers.get("Content-Length", 0))
                if _len:
                    self.rfile.read(_len)
                info = updater.check(current=brand.version())
                if not info.get("url") or not info.get("sha256"):
                    self._send(200, json.dumps(
                        {"ok": False, "state": "idle",
                         "message": "官方清单里还没有可下载的更新包"},
                        ensure_ascii=False).encode("utf-8"),
                        "application/json; charset=utf-8")
                    return
                r = updater.start_download(info)
                self._send(200, json.dumps({"ok": True, **r},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(200, json.dumps(
                    {"ok": False, "state": "idle", "message": str(e)[:160]},
                    ensure_ascii=False).encode("utf-8"),
                    "application/json; charset=utf-8")
            return
        if self.path == "/api/update/install":
            # 替换并重启(仅单文件版; 成功后本进程 ~1.5s 内退出, 响应先发出)
            try:
                import updater
                r = updater.install()
                self._send(200, json.dumps({"ok": True, **r},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(200, json.dumps(
                    {"ok": False, "message": str(e)[:160]},
                    ensure_ascii=False).encode("utf-8"),
                    "application/json; charset=utf-8")
            return
        if self.path == "/api/remote/rotate":
            # 远程令牌轮换(2026-12-14): {"name", "scopes"}。只存 SHA-256, 明文仅在
            # 本次响应里返回一次; 监听进程每个连接重读配置 → 即时生效。
            try:
                length = int(self.headers.get("Content-Length", 0))
                payload = json.loads(self.rfile.read(length).decode("utf-8")) \
                    if length else {}
            except Exception:
                payload = {}
            try:
                import remote_gateway
                name = str(payload.get("name") or "").strip()
                scopes = payload.get("scopes") or ["submit", "read"]
                if not isinstance(scopes, (list, tuple)):
                    scopes = [str(scopes)]
                token = remote_gateway.rotate_config_token(
                    CONFIG_FILE, name, tuple(str(s) for s in scopes))
                self._send(200, json.dumps(
                    {"ok": True, "name": name, "token": token,
                     "message": "只显示一次，请立即保存；远程客户端请替换为该新令牌"},
                    ensure_ascii=False).encode("utf-8"),
                    "application/json; charset=utf-8")
            except ValueError as e:
                self._send(200, json.dumps({"ok": False, "message": str(e)},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(200, json.dumps({"ok": False,
                                            "message": str(e)[:160]},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if self.path == "/api/remote/revoke":
            # 远程令牌撤销(2026-12-14): {"name"}, 即时生效
            try:
                length = int(self.headers.get("Content-Length", 0))
                payload = json.loads(self.rfile.read(length).decode("utf-8")) \
                    if length else {}
            except Exception:
                payload = {}
            try:
                import remote_gateway
                name = str(payload.get("name") or "").strip()
                removed = remote_gateway.revoke_config_token(CONFIG_FILE, name)
                self._send(200, json.dumps(
                    {"ok": True, "removed": bool(removed),
                     "message": "已撤销" if removed else "没有这个主体"},
                    ensure_ascii=False).encode("utf-8"),
                    "application/json; charset=utf-8")
            except ValueError as e:
                self._send(200, json.dumps({"ok": False, "message": str(e)},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(200, json.dumps({"ok": False,
                                            "message": str(e)[:160]},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if self.path == "/api/decisions/forget":
            # 忘记一条学到的选择偏好: {"key": "<pref key>"}
            try:
                length = int(self.headers.get("Content-Length", 0))
                payload = json.loads(self.rfile.read(length).decode("utf-8")) \
                    if length else {}
            except Exception:
                payload = {}
            try:
                import decisions
                ok = bool(payload.get("key")) and decisions.forget(
                    str(payload.get("key")))
                self._send(200, json.dumps(
                    {"ok": ok, "prefs": decisions.prefs(),
                     "message": "已忘记这条偏好" if ok else "没有这条偏好"},
                    ensure_ascii=False).encode("utf-8"),
                    "application/json; charset=utf-8")
            except Exception as e:
                self._send(200, json.dumps({"ok": False, "prefs": [],
                                            "message": str(e)[:160]},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if self.path == "/api/checkin/manual":
            # 用户确认已在应用内手动签到：只记状态，不伪造奖励
            try:
                length = int(self.headers.get("Content-Length", 0))
                payload = json.loads(self.rfile.read(length).decode("utf-8")) \
                    if length else {}
            except Exception:
                payload = {}
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import m2_api
                self._send(200, m2_api.checkin_manual_mark(payload).encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if self.path.startswith("/api/checkin/"):
            # 手动签到入口(magpie 模式: 用户可点, 2026-12-03)
            try:
                name = self.path.rstrip("/").rsplit("/", 1)[-1]
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import m2_api
                self._send(200, m2_api.checkin_run(name).encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if self.path.startswith("/api/agent-tiers/"):
            # 产品档位(上下文/思考强度/Max)的读与切, 2026-12-13。
            # POST /api/agent-tiers/<agent>  {"action":"read|context|thinking|max",
            #                                 "model":"...", "level":"...", "on":true}
            try:
                length = int(self.headers.get("Content-Length", 0))
                payload = json.loads(self.rfile.read(length).decode("utf-8")) \
                    if length else {}
            except Exception:
                payload = {}
            try:
                name = self.path.rstrip("/").rsplit("/", 1)[-1]
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import m2_api
                self._send(200, m2_api.agent_tier_run(
                    name, str(payload.get("action") or "read"),
                    model=payload.get("model"), level=payload.get("level"),
                    on=payload.get("on")).encode("utf-8"),
                    "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)[:300]},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if self.path == "/api/onboard/run":
            try:
                length = int(self.headers.get("Content-Length", 0))
                payload = json.loads(self.rfile.read(length).decode("utf-8")) \
                    if length else {}
            except Exception:
                payload = {}
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import onboard
                # v2.11: onboard 只有 run(), 此前调 run_checks() → 必 500
                r = onboard.run(bool(payload.get("full")), verbose=False)
                self._send(200, json.dumps(
                    {"ok": True, "report": r}, ensure_ascii=False).encode("utf-8"),
                    "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if self.path.startswith("/api/uploads"):
            # 控制台附件上传（本机文件落到 data/uploads，随后 dispatch 传路径）
            try:
                from urllib.parse import parse_qs
                q = parse_qs(urlparse(self.path).query)
                name = (q.get("name") or ["attachment.bin"])[0]
                length = int(self.headers.get("Content-Length", 0) or 0)
                if length <= 0:
                    raise ValueError("empty body")
                if length > 50 * 1024 * 1024:
                    raise ValueError("file too large (max 50MB)")
                data = self.rfile.read(length)
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import m2_api
                self._send(200, m2_api.upload_file(name, data).encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(400, json.dumps({"ok": False, "message": str(e)},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if self.path == "/api/failure-ledger/clear":
            try:
                length = int(self.headers.get("Content-Length", 0))
                if length:
                    self.rfile.read(length)
            except Exception:
                pass
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import failure_ledger
                ok = bool(failure_ledger.clear())
                self._send(200, json.dumps({"ok": ok}, ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if self.path == "/api/failure-ledger/flush":
            try:
                length = int(self.headers.get("Content-Length", 0))
                if length:
                    self.rfile.read(length)
            except Exception:
                pass
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import failure_ledger
                res = failure_ledger.upload_pending()
                sem = {"ok": True, "sent": 0, "remaining": 0}
                try:
                    import client_events
                    sem = client_events.upload_pending()
                except Exception as _ce:
                    sem = {"ok": False, "error": str(_ce)[:80], "sent": 0}
                combined = {
                    "ok": bool(res.get("ok")) and bool(sem.get("ok")),
                    "sent": int(res.get("sent") or 0) + int(sem.get("sent") or 0),
                    "remaining": int(res.get("remaining") or 0) + int(sem.get("remaining") or 0),
                    "failure": res,
                    "semantic": sem,
                }
                self._send(200, json.dumps({"ok": combined["ok"],
                                            "result": combined},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if self.path == "/api/failure-ledger/prefs":
            try:
                length = int(self.headers.get("Content-Length", 0))
                payload = json.loads(self.rfile.read(length).decode("utf-8")) \
                    if length else {}
            except Exception:
                payload = {}
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import failure_ledger
                want = bool(payload.get("anonymous_upload"))
                ok = bool(failure_ledger.set_upload_enabled(want))
                if not want:
                    try:
                        import client_events
                        client_events.clear_queue()
                    except Exception:
                        pass
                self._send(200, json.dumps({"ok": ok, "anonymous_upload": want},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if self.path == "/api/tasks/dispatch":
            # console「新建任务」投递入口(m2_api.dispatch, 走统一闸门)
            try:
                length = int(self.headers.get("Content-Length", 0))
                payload = json.loads(self.rfile.read(length).decode("utf-8")) \
                    if length else {}
            except Exception:
                payload = {}
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import m2_api
                self._send(200, m2_api.dispatch(payload).encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if self.path == "/api/checkin-prefs":
            try:
                length = int(self.headers.get("Content-Length", 0))
                payload = json.loads(self.rfile.read(length).decode("utf-8")) \
                    if length else {}
            except Exception:
                payload = {}
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import m2_api
                self._send(200, m2_api.checkin_prefs_set(payload).encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if self.path == "/api/recurring/toggle":
            try:
                length = int(self.headers.get("Content-Length", 0))
                payload = json.loads(self.rfile.read(length).decode("utf-8")) \
                    if length else {}
            except Exception:
                payload = {}
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import m2_api
                self._send(200, m2_api.recurring_toggle(payload).encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if self.path in ("/api/recurring/save", "/api/recurring/delete"):
            try:
                length = int(self.headers.get("Content-Length", 0))
                payload = json.loads(self.rfile.read(length).decode("utf-8")) \
                    if length else {}
            except Exception:
                payload = {}
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import m2_api
                fn = m2_api.recurring_save if self.path.endswith("/save") else m2_api.recurring_delete
                self._send(200, fn(payload).encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if self.path in ("/api/template-library/save", "/api/template-library/delete",
                         "/api/template-library/import", "/api/template-library/render"):
            # NF-07: 统一模板库写入，沿用本机来源守卫与 JSON 请求体边界
            try:
                length = int(self.headers.get("Content-Length", 0))
                if length > 4 * 1024 * 1024:
                    self._send(413, json.dumps({"ok": False, "message": "请求过大"},
                                               ensure_ascii=False).encode("utf-8"),
                               "application/json; charset=utf-8")
                    return
                payload = json.loads(self.rfile.read(length).decode("utf-8")) \
                    if length else {}
            except Exception:
                payload = {}
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import m2_api
                if self.path.endswith("/save"):
                    body = m2_api.template_library_save(payload)
                elif self.path.endswith("/delete"):
                    body = m2_api.template_library_delete(payload)
                elif self.path.endswith("/render"):
                    body = m2_api.template_library_render(payload)
                else:
                    body = m2_api.template_library_import(payload)
                self._send(200, body.encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)[:200]},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if self.path in ("/api/templates/save", "/api/templates/delete"):
            try:
                length = int(self.headers.get("Content-Length", 0))
                payload = json.loads(self.rfile.read(length).decode("utf-8")) \
                    if length else {}
            except Exception:
                payload = {}
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import templates as _tpl
                body = (_tpl.save_template(payload)
                        if self.path.endswith("/save")
                        else _tpl.delete_template(payload))
                self._send(200, body.encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if self.path in ("/api/worktrees/apply", "/api/worktrees/remove",
                         "/api/worktrees/compare", "/api/worktrees/arena-vote",
                         "/api/pipelines/run", "/api/pipelines/save",
                         "/api/pipelines/delete"):
            # P0-4 / P1-A: Worktree 审阅对比/Arena择优/应用/清理 & 有界编排流水线控制（仅本机）
            try:
                length = int(self.headers.get("Content-Length", 0))
                if length > 64 * 1024:
                    self._send(413, json.dumps({"ok": False, "message": "请求过大"},
                                               ensure_ascii=False).encode("utf-8"),
                               "application/json; charset=utf-8")
                    return
                payload = json.loads(self.rfile.read(length).decode("utf-8")) \
                    if length else {}
            except Exception:
                payload = {}
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                if self.path == "/api/worktrees/apply":
                    import worktree_manager as _wm
                    res = _wm.apply_worktree_patch(
                        str((payload or {}).get("task_id") or ""),
                        dry_run=bool((payload or {}).get("dry_run")),
                    )
                elif self.path == "/api/worktrees/remove":
                    import worktree_manager as _wm
                    res = _wm.remove_worktree(
                        str((payload or {}).get("task_id") or ""),
                        delete_branch=bool((payload or {}).get("delete_branch", True)),
                    )
                elif self.path == "/api/worktrees/compare":
                    import worktree_manager as _wm
                    res = _wm.compare_worktrees(
                        str((payload or {}).get("task_a") or ""),
                        str((payload or {}).get("task_b") or ""),
                        blind=bool((payload or {}).get("blind")),
                    )
                elif self.path == "/api/worktrees/arena-vote":
                    import smart_scheduler as _ss
                    import task_state as _ts
                    import worktree_manager as _wm
                    ta = str((payload or {}).get("task_a") or "").strip()
                    tb = str((payload or {}).get("task_b") or "").strip()
                    choice = str((payload or {}).get("winner") or "").strip().upper()
                    if choice not in ("A", "B", "TIE"):
                        res = {"ok": False, "code": "INVALID_WINNER", "message": "winner 必须是 A / B / TIE"}
                    else:
                        cmp_res = _wm.compare_worktrees(ta, tb, blind=False)
                        if not cmp_res.get("ok"):
                            res = cmp_res
                        else:
                            cands = {c["slot"]: c for c in cmp_res["candidates"]}
                            ag_a = str(cands["A"].get("agent") or "").strip().lower()
                            ag_b = str(cands["B"].get("agent") or "").strip().lower()
                            if not ag_a:
                                ta_obj = _ts.get_task(ta) or {}
                                ag_a = str(ta_obj.get("active_agent") or ta_obj.get("agent") or "").lower()
                            if not ag_b:
                                tb_obj = _ts.get_task(tb) or {}
                                ag_b = str(tb_obj.get("active_agent") or tb_obj.get("agent") or "").lower()
                            if choice == "A" and ag_a:
                                _ss.record_quality_signal(ag_a, outcome="win", source="arena")
                                if ag_b and ag_b != ag_a:
                                    _ss.record_quality_signal(ag_b, outcome="loss", source="arena")
                            elif choice == "B" and ag_b:
                                _ss.record_quality_signal(ag_b, outcome="win", source="arena")
                                if ag_a and ag_a != ag_b:
                                    _ss.record_quality_signal(ag_a, outcome="loss", source="arena")
                            elif choice == "TIE":
                                if ag_a:
                                    _ss.record_quality_signal(ag_a, outcome="tie", source="arena")
                                if ag_b and ag_b != ag_a:
                                    _ss.record_quality_signal(ag_b, outcome="tie", source="arena")
                            res = {
                                "ok": True,
                                "winner": choice,
                                "revealed": {"A": ag_a, "B": ag_b},
                                "overlap_risk": cmp_res.get("has_overlap_risk"),
                                "message": "已记录择优结果并反哺调度评分（未自动合并代码，可手动应用选定补丁）",
                            }
                elif self.path == "/api/pipelines/run":
                    import orchestrator_chains as _oc
                    res = _oc.start_run(payload if isinstance(payload, dict) else {})
                elif self.path == "/api/pipelines/save":
                    import orchestrator_chains as _oc
                    res = _oc.save_pipeline(payload if isinstance(payload, dict) else {})
                else:
                    import orchestrator_chains as _oc
                    res = _oc.delete_pipeline(str((payload or {}).get("id") or ""))
                self._send(200, json.dumps(res, ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)[:160]},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if self.path in ("/api/plans/draft", "/api/plans/confirm",
                         "/api/plans/approve", "/api/plans/stop",
                         "/api/plans/accept", "/api/plans/retry", "/api/plans/reassign",
                         "/api/plans/templates/save", "/api/plans/templates/delete"):
            # beta.5 核心 1：任务计划草稿/确认/审批/停止/验收/重跑/换执行体/模板（仅本机写操作）
            try:
                length = int(self.headers.get("Content-Length", 0))
                if length > 64 * 1024:
                    self._send(413, json.dumps({"ok": False, "message": "请求过大"},
                                               ensure_ascii=False).encode("utf-8"),
                               "application/json; charset=utf-8")
                    return
                payload = json.loads(self.rfile.read(length).decode("utf-8")) \
                    if length else {}
            except Exception:
                payload = {}
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                if self.path == "/api/plans/reassign":
                    import m2_api
                    body = m2_api.plan_reassign_step(payload if isinstance(payload, dict) else {})
                    self._send(200, body.encode("utf-8"),
                               "application/json; charset=utf-8")
                    return
                import task_planner as _tp
                if self.path == "/api/plans/draft":
                    res = _tp.draft_plan(payload if isinstance(payload, dict) else {})
                elif self.path == "/api/plans/confirm":
                    res = _tp.confirm_plan(payload if isinstance(payload, dict) else {})
                elif self.path == "/api/plans/approve":
                    res = _tp.approve_plan(payload if isinstance(payload, dict) else {})
                elif self.path == "/api/plans/stop":
                    res = _tp.stop_plan(str((payload or {}).get("plan_id") or ""))
                elif self.path == "/api/plans/accept":
                    res = _tp.accept_plan(str((payload or {}).get("plan_id") or ""))
                elif self.path == "/api/plans/retry":
                    res = _tp.retry_step(payload if isinstance(payload, dict) else {})
                elif self.path == "/api/plans/templates/save":
                    res = _tp.save_template(payload if isinstance(payload, dict) else {})
                else:
                    res = _tp.delete_template(str((payload or {}).get("id") or ""))
                self._send(200, json.dumps(res, ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)[:160]},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if self.path == "/api/scheduler/prefs":
            # P0-2: 保存默认调度策略与自动路由开关（仅本机）
            try:
                length = int(self.headers.get("Content-Length", 0))
                if length > 16 * 1024:
                    self._send(413, json.dumps({"ok": False, "message": "请求过大"},
                                               ensure_ascii=False).encode("utf-8"),
                               "application/json; charset=utf-8")
                    return
                payload = json.loads(self.rfile.read(length).decode("utf-8")) \
                    if length else {}
            except Exception:
                payload = {}
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import smart_scheduler as _ss
                body = json.dumps(_ss.set_prefs(payload), ensure_ascii=False)
                self._send(200, body.encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)[:160]},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if self.path in ("/api/scheduler/rank", "/api/scheduler/plan"):
            # P0-2 / P1-B: POST 方式提交较长待评估文本（避免 GET URL 长度限制与日志暴露）
            try:
                length = int(self.headers.get("Content-Length", 0))
                if length > 64 * 1024:
                    self._send(413, json.dumps({"ok": False, "message": "请求过大"},
                                               ensure_ascii=False).encode("utf-8"),
                               "application/json; charset=utf-8")
                    return
                payload = json.loads(self.rfile.read(length).decode("utf-8")) \
                    if length else {}
            except Exception:
                payload = {}
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import smart_scheduler as _ss
                _loc_p = bool((payload or {}).get("local_only"))
                if not _loc_p:
                    try:
                        import privacy_firewall as _pf_p
                        _loc_p = bool((_pf_p.get_prefs() or {}).get("local_only"))
                    except Exception:
                        _loc_p = False
                _fn = _ss.plan_route if self.path == "/api/scheduler/plan" else _ss.rank_agents
                res = _fn(
                    text=str((payload or {}).get("text") or "")[:20000],
                    strategy=(payload or {}).get("strategy") or None,
                    task_type=(payload or {}).get("task_type") or None,
                    local_only=_loc_p,
                )
                self._send(200, json.dumps(res, ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)[:160]},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if self.path == "/api/privacy/consent":
            # 首次启动明确同意：accept 开启匿名统计，decline 保持关闭且清空待发队列
            try:
                length = int(self.headers.get("Content-Length", 0))
                if length > 8 * 1024:
                    self._send(413, json.dumps(
                        {"ok": False, "message": "请求过大"},
                        ensure_ascii=False).encode("utf-8"),
                        "application/json; charset=utf-8")
                    return
                payload = json.loads(self.rfile.read(length).decode("utf-8")) \
                    if length else {}
            except Exception:
                payload = {}
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import failure_ledger
                choice = str((payload or {}).get("choice") or "").strip().lower()
                if choice not in ("accept", "decline"):
                    self._send(400, json.dumps(
                        {"ok": False, "message": "choice 必须是 accept 或 decline"},
                        ensure_ascii=False).encode("utf-8"),
                        "application/json; charset=utf-8")
                    return
                ok = bool(failure_ledger.set_consent(choice))
                if not ok:
                    self._send(500, json.dumps(
                        {"ok": False, "message": "保存隐私选择失败"},
                        ensure_ascii=False).encode("utf-8"),
                        "application/json; charset=utf-8")
                    return
                if choice == "decline":
                    try:
                        import client_events
                        client_events.clear_queue()
                    except Exception:
                        pass
                st = failure_ledger.consent_state()
                self._send(200, json.dumps({
                    "ok": True,
                    "choice": st.get("choice") or "",
                    "anonymous_upload": bool(st.get("upload_enabled")),
                    "required": bool(st.get("required")),
                }, ensure_ascii=False).encode("utf-8"),
                    "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)[:160]},
                                           ensure_ascii=False).encode("utf-8"),
                                           "application/json; charset=utf-8")
            return
        if self.path in ("/api/privacy/prefs", "/api/privacy/preview",
                         "/api/privacy/vault/terms"):
            # beta.5 B5-P1/P2/P7: 隐私防火墙配置/脱敏预览/自定义敏感词典（仅本机）
            try:
                length = int(self.headers.get("Content-Length", 0))
                if length > 64 * 1024:
                    self._send(413, json.dumps(
                        {"ok": False, "message": "请求过大"},
                        ensure_ascii=False).encode("utf-8"),
                        "application/json; charset=utf-8")
                    return
                payload = json.loads(self.rfile.read(length).decode("utf-8")) \
                    if length else {}
            except Exception:
                payload = {}
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import privacy_firewall as _pf
                if self.path == "/api/privacy/prefs":
                    body = _pf.prefs_set_json(payload)
                elif self.path == "/api/privacy/preview":
                    body = _pf.preview_json(payload)
                else:
                    body = _pf.vault_terms_json(payload)
                self._send(200, body.encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)[:160]},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if self.path == "/api/client_events":
            # beta.4 E4: 本机控制台事件（白名单校验/批量≤20/16KB；不上传）
            try:
                length = int(self.headers.get("Content-Length", 0))
                if length > 64 * 1024:
                    self._send(413, json.dumps(
                        {"ok": False, "message": "事件请求过大"},
                        ensure_ascii=False).encode("utf-8"),
                        "application/json; charset=utf-8")
                    return
                payload = json.loads(self.rfile.read(length).decode("utf-8")) \
                    if length else {}
            except Exception:
                payload = {}
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import client_events
                events = payload.get("events") if isinstance(payload, dict) else payload
                self._send(200, client_events.record_batch(events).encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if self.path == "/api/onboarding/update":
            try:
                length = int(self.headers.get("Content-Length", 0))
                payload = json.loads(self.rfile.read(length).decode("utf-8")) \
                    if length else {}
            except Exception:
                payload = {}
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import onboarding
                self._send(200, onboarding.update_state(payload).encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if self.path == "/api/whats-new/seen":
            try:
                length = int(self.headers.get("Content-Length", 0))
                if length:
                    self.rfile.read(length)
            except Exception:
                pass
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import whats_new
                self._send(200, whats_new.mark_seen_json().encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if self.path == "/api/tasks/control":
            try:
                length = int(self.headers.get("Content-Length", 0))
                payload = json.loads(self.rfile.read(length).decode("utf-8")) \
                    if length else {}
            except Exception:
                payload = {}
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import m2_api
                self._send(200, m2_api.tasks_control(payload).encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if self.path in ("/api/follow_up", "/api/tasks/redeliver",
                         "/api/tasks/handoff", "/api/tasks/close",
                         "/api/tasks/fork", "/api/tasks/budget",
                         "/api/tasks/schedule", "/api/tasks/uncertain",
                         "/api/tasks/compare", "/api/tasks/compare/choose",
                         "/api/tasks/review",
                         "/api/programs/decide") \
                or self.path.startswith("/api/agents/") \
                and self.path.rsplit("/", 1)[-1] in ("start", "stop"):
            try:
                length = int(self.headers.get("Content-Length", 0))
                payload = json.loads(self.rfile.read(length).decode("utf-8")) \
                    if length else {}
            except Exception:
                payload = {}
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import m2_api
                if self.path == "/api/follow_up":
                    body = m2_api.follow_up(payload)
                elif self.path == "/api/tasks/redeliver":
                    body = m2_api.redeliver(payload)
                elif self.path == "/api/tasks/handoff":
                    body = m2_api.handoff(payload)
                elif self.path == "/api/tasks/close":
                    body = m2_api.close_task(payload)
                elif self.path == "/api/tasks/fork":
                    body = m2_api.fork_task(payload)
                elif self.path == "/api/tasks/budget":
                    body = m2_api.set_task_budget(payload)
                elif self.path == "/api/tasks/schedule":
                    body = m2_api.set_task_schedule(payload)
                elif self.path == "/api/tasks/uncertain":
                    body = m2_api.task_uncertain(payload)
                elif self.path == "/api/tasks/compare":
                    body = m2_api.compare(payload)
                elif self.path == "/api/tasks/compare/choose":
                    body = m2_api.choose_compare(payload)
                elif self.path == "/api/tasks/review":
                    body = m2_api.review(payload)
                elif self.path == "/api/programs/decide":
                    # 组织层 v1: L0 人工裁决(accept/rework/retry/cancel)
                    body = m2_api.program_decide(payload)
                else:
                    name = self.path.rstrip("/").rsplit("/", 1)[0] \
                        .rsplit("/", 1)[-1]
                    act = self.path.rsplit("/", 1)[-1]
                    body = (m2_api.agent_start(name) if act == "start"
                            else m2_api.agent_stop(name))
                self._send(200, body.encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if self.path == "/api/agent-catalog/refresh":
            try:
                length = int(self.headers.get("Content-Length", 0))
                if length:
                    self.rfile.read(length)
            except Exception:
                pass
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import m2_api
                self._send(200, m2_api.agent_catalog_refresh({}).encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)[:160]},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if self.path in ("/api/plugins/toggle", "/api/plugins/scan",
                         "/api/plugins/import", "/api/plugins/import_batch"):
            # 插件写操作(2026-12-04 补: api.js 早有调用, 服务端漏实现)
            try:
                length = int(self.headers.get("Content-Length", 0))
                payload = json.loads(self.rfile.read(length).decode("utf-8")) \
                    if length else {}
            except Exception:
                payload = {}
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import m2_api
                if self.path == "/api/plugins/toggle":
                    body = m2_api.plugins_toggle(payload)
                elif self.path == "/api/plugins/scan":
                    body = m2_api.plugins_scan(payload)
                elif self.path == "/api/plugins/import_batch":
                    body = m2_api.plugins_import_batch(payload)
                else:
                    body = m2_api.plugins_import(payload)
                self._send(200, body.encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if self.path == "/api/tasks/confirm":
            # 任务确认区:用户对「confirm」状态任务做裁决。
            # 确认 → 转 pending 并立即经 agent_router 投递执行(后台线程,不阻塞本响应);
            # 拒绝 → 直接关闭留档。
            try:
                length = int(self.headers.get("Content-Length", 0))
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
            except Exception:
                self._send(400, json.dumps({"ok": False, "message": "请求格式错误"}).encode("utf-8"),
                           "application/json; charset=utf-8")
                return
            tid = str(payload.get("id") or "").strip()
            ok = bool(payload.get("ok"))
            if not tid:
                self._send(400, json.dumps({"ok": False, "message": "缺少任务 id"}).encode("utf-8"),
                           "application/json; charset=utf-8")
                return
            sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
            import task_queue
            r = task_queue.confirm_task(tid, ok)
            if r.get("ok") and ok:
                task = task_queue.get_task(tid)
                if task and task.get("text"):
                    import threading

                    def _run_task(text=task["text"]):
                        try:
                            import agent_router
                            result = agent_router.deliver(tid, text,
                                                          source="xiaozhi",
                                                          auto_continue=False)
                            task_queue.complete_task(tid, result.get("speak", ""))
                        except Exception as e:
                            task_queue.fail_task(tid, f"执行失败:{e}")

                    threading.Thread(target=_run_task, daemon=True).start()
                    r["message"] = "已确认,执行体开始处理,结果请对小智说「结果出来了吗」"
            self._send(200, json.dumps(r, ensure_ascii=False).encode("utf-8"),
                       "application/json; charset=utf-8")
            return
        if self.path == "/api/agents/default":
            # 设为默认执行体(首次引导/执行体页共用): 只允许内置注册表,
            # 插件条目返回明确错误; 同时会启用该执行体。
            try:
                length = int(self.headers.get("Content-Length", 0))
                payload = json.loads(self.rfile.read(length).decode("utf-8")) \
                    if length else {}
            except Exception:
                payload = {}
            name = str(payload.get("agent") or payload.get("name") or "").strip()
            try:
                import agent_router
                r = agent_router.set_default(name)
            except Exception as e:
                r = {"ok": False, "message": str(e)[:120]}
            self._send(200, json.dumps(r, ensure_ascii=False).encode("utf-8"),
                       "application/json; charset=utf-8")
            return
        if self.path == "/api/agents/enabled":
            # 执行体路由开关:enabled=false 时语音复杂任务不再路由给该执行体。
            # 只改路由注册,不管理执行体应用进程的启停。
            try:
                length = int(self.headers.get("Content-Length", 0))
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
            except Exception:
                self._send(400, json.dumps({"ok": False, "message": "请求格式错误"}).encode("utf-8"),
                           "application/json; charset=utf-8")
                return
            name = str(payload.get("name") or payload.get("agent") or "").strip()
            enabled = bool(payload.get("enabled"))
            try:
                import agent_router
                r = agent_router.set_enabled(name, enabled)
            except Exception as e:
                r = {"ok": False, "message": str(e)[:120]}
            self._send(200, json.dumps(r, ensure_ascii=False).encode("utf-8"),
                       "application/json; charset=utf-8")
            return
        if self.path == "/api/repair":
            # 体检分项修复:只做本地文件/配置类;平台项(信任)返回指引
            try:
                length = int(self.headers.get("Content-Length", 0))
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
            except Exception:
                self._send(400, json.dumps({"ok": False, "message": "请求格式错误"}).encode("utf-8"),
                           "application/json; charset=utf-8")
                return
            item = str(payload.get("item") or "").strip()
            sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
            try:
                import selfcheck
                r = selfcheck.repair(item)
            except Exception as e:
                r = {"ok": False, "detail": f"修复异常:{e}"}
            self._send(200, json.dumps({"ok": bool(r.get("ok")), "detail": r.get("detail", "")},
                                       ensure_ascii=False).encode("utf-8"),
                       "application/json; charset=utf-8")
            return
        if self.path == "/api/console/command":
            # 执行一条控制台斜杠命令(本机、不发任务、不进队列; 2026-12-13)
            try:
                length = int(self.headers.get("Content-Length", 0))
                payload = json.loads(self.rfile.read(length).decode("utf-8")) \
                    if length else {}
            except Exception:
                payload = {}
            try:
                import console_commands
                line = str(payload.get("line") or "").strip()
                name = str(payload.get("command") or "").strip()
                args = payload.get("args")
                if name:
                    r = console_commands.run(name, args if isinstance(args, list) else [])
                else:
                    r = console_commands.run(line)
                self._send(200, json.dumps(r, ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "title": "命令执行失败",
                                            "lines": [str(e)[:200]]},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        # ================= 小智入口(可选适配器) 开始 =================
        # 以下 /api/pair、/api/start、/api/autostart 与 /legacy 只服务于
        # "小智语音设备"这个**可选入口**(entry_registry.json 里 id 为 "xiaozhi")。
        # 未配对时它们不可用, 但不影响核心板的任何功能。
        # ================= 小智入口(可选适配器) 开始 =================
        if self.path == "/api/pair":
            # 配对码快速通道(实现已迁到 xiaozhi_entry.pair):
            # 向商店核销 → 写隧道配置 → 拉起守护
            try:
                length = int(self.headers.get("Content-Length", 0))
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
            except Exception:
                self._send(400, json.dumps({"ok": False, "message": "请求格式错误"}).encode("utf-8"),
                           "application/json; charset=utf-8")
                return
            res = xz.pair(str(payload.get("code") or ""))
            self._send(200, json.dumps(res, ensure_ascii=False).encode("utf-8"),
                       "application/json; charset=utf-8")
            return
        if self.path == "/api/start":
            # 启动入口守护(实现已迁到 xiaozhi_entry.start_daemon)
            # 未配对时明确拒绝, 不假装成功
            self._send(200, json.dumps(xz.start_daemon(), ensure_ascii=False).encode("utf-8"),
                       "application/json; charset=utf-8")
            return
        if self.path == "/api/autostart":
            # 开机自启开关:用户显式动作。写 HKCU Run 键;关闭则移除。
            try:
                length = int(self.headers.get("Content-Length", 0))
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
            except Exception:
                payload = {}
            want = bool(payload.get("enabled"))
            sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
            import winreg
            run_key = r"Software\Microsoft\Windows\CurrentVersion\Run"
            run_name = "botcabin"
            try:
                if want:
                    # v4(2027-01-01): 开机自启 = 静默启动到托盘(壳自己拉起本机桥),
                    # 不弹窗, 托盘/签到/周期任务照常跑; relay 仅当已配对或已配
                    # 接入点才注册 —— 没有语音入口时它无事可做。
                    has_ep = False
                    try:
                        _cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
                        has_ep = bool((_cfg.get("tunnel_url") or "").strip()
                                      or (_cfg.get("mcp_endpoint") or "").strip())
                    except Exception:
                        has_ep = False
                    _cmds = _autostart_run_commands(
                        bool(getattr(sys, "frozen", False)),
                        sys.executable, ROOT, has_ep)
                    key = winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, run_key,
                                             0, winreg.KEY_SET_VALUE)
                    with key:
                        winreg.SetValueEx(
                            key, "botcabin-console", 0, winreg.REG_SZ,
                            _cmds["botcabin-console"])
                        if _cmds.get("botcabin"):
                            winreg.SetValueEx(
                                key, "botcabin", 0, winreg.REG_SZ,
                                _cmds["botcabin"])
                        else:
                            try:
                                winreg.DeleteValue(key, "botcabin")
                            except FileNotFoundError:
                                pass
                        # 旧品牌键清理
                        for legacy in ("xiaozhi-bridge", "xiaozhi-bridge-console"):
                            try:
                                winreg.DeleteValue(key, legacy)
                            except FileNotFoundError:
                                pass
                    msg = ("已设为开机自启(随 Windows 静默启动到托盘, 签到与周期任务在后台跑"
                           + ("; 语音守护随行" if has_ep else "") + ", 随时可关)")
                else:
                    key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, run_key, 0,
                                         winreg.KEY_SET_VALUE)
                    with key:
                        for rn in ("botcabin", "botcabin-console",
                                   "xiaozhi-bridge", "xiaozhi-bridge-console"):
                            try:
                                winreg.DeleteValue(key, rn)
                            except FileNotFoundError:
                                pass
                    msg = "已关闭开机自启(重启后需手动启动 BotCabin)"
                self._send(200, json.dumps({"ok": True, "enabled": want, "message": msg},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            except FileNotFoundError:
                self._send(200, json.dumps({"ok": True, "enabled": False, "message": "本来就没有自启项"},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            except OSError as e:
                self._send(200, json.dumps({"ok": False, "message": f"操作失败:{e}"},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        # ================= 小智入口(可选适配器) 结束 =================
        if self.path == "/api/calib/state":
            # 校准状态 + 是否有商店令牌(有=真实链路,无=前端演示模式)
            st = _calib_state()
            st["has_admin_token"] = bool(_calib_token_safe())
            self._send(200, json.dumps(st, ensure_ascii=False).encode("utf-8"),
                       "application/json; charset=utf-8")
            return
        if self.path.startswith("/api/calib/last"):
            qs = parse_qs(urlparse(self.path).query)
            since = (qs.get("since") or ["0"])[0]
            tok = _calib_token_safe()
            aid = _calib_agent_id()
            if not tok or not aid:
                self._send(200, json.dumps({"ok": False, "text": "",
                                            "message": "未配对:请先完成设备配对再校准"}).encode("utf-8"),
                           "application/json; charset=utf-8")
                return
            r = _calib_proxy_get(f"/api/calibration/last?token={tok}&agent_id={aid}&since={since}")
            if r is None:
                self._send(502, json.dumps({"ok": False, "text": ""}).encode("utf-8"),
                           "application/json; charset=utf-8")
            else:
                self._send(200, json.dumps(r, ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if self.path == "/api/calib/submit":
            try:
                length = int(self.headers.get("Content-Length", 0))
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
            except Exception:
                self._send(400, json.dumps({"ok": False, "message": "请求格式错误"}).encode("utf-8"),
                           "application/json; charset=utf-8")
                return
            payload["token"] = _calib_token_safe()
            aid = _calib_agent_id()
            if aid:
                payload["agent_id"] = aid
            r = _calib_proxy_post("/api/calibration/submit", payload)
            if r is None:
                self._send(502, json.dumps({"ok": False, "message": "商店联系不上"}).encode("utf-8"),
                           "application/json; charset=utf-8")
            else:
                self._send(200, json.dumps(r, ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if self.path == "/api/calib/token":
            try:
                length = int(self.headers.get("Content-Length", 0))
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
            except Exception:
                self._send(400, json.dumps({"ok": False, "message": "请求格式错误"}).encode("utf-8"),
                           "application/json; charset=utf-8")
                return
            tok = str(payload.get("token") or "").strip()
            if not tok:
                self._send(200, json.dumps({"ok": False, "message": "令牌为空"}).encode("utf-8"),
                           "application/json; charset=utf-8")
                return
            cfg = {}
            if CONFIG_FILE.exists():
                try:
                    cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
                except Exception:
                    cfg = {}
            cfg["store_token"] = tok
            cfg["saved_ts"] = time.time()
            CONFIG_FILE.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
            self._send(200, json.dumps({"ok": True}).encode("utf-8"), "application/json; charset=utf-8")
            return
        if self.path != "/api/save":
            self._send(404, b"not found", "text/plain")
            return
        try:
            length = int(self.headers.get("Content-Length", 0))
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
        except Exception:
            self._send(400, json.dumps({"ok": False, "message": "请求格式错误"}).encode("utf-8"), "application/json; charset=utf-8")
            return
        # 合并式保存:接入点已存过时允许只更新商店字段,反之亦然
        cfg = {}
        if CONFIG_FILE.exists():
            try:
                cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            except Exception:
                cfg = {}
        ep_raw = (payload.get("endpoint") or "").strip()
        if ep_raw:
            ep, why = normalize_endpoint(ep_raw)
            if not ep:
                self._send(200, json.dumps({"ok": False, "message": why}, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
                return
            cfg["mcp_endpoint"] = ep
        if not (cfg.get("mcp_endpoint") or "").strip():
            self._send(200, json.dumps({"ok": False, "message": "接入点为空:请先粘贴 MCP 接入点(wss://… / ws://IP:端口 / 纯 token)"}, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            return
        if "store_server" in payload:
            cfg["store_server"] = (payload.get("store_server") or "").strip()
        if "store_token" in payload:
            cfg["store_token"] = (payload.get("store_token") or "").strip()
        cfg["saved_ts"] = time.time()
        CONFIG_FILE.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        ok, message = asyncio.run(probe(cfg["mcp_endpoint"]))
        if (cfg.get("store_server") or "").strip() and (cfg.get("store_token") or "").strip():
            message += ";商店上报已配置(relay 每 5 分钟心跳一次)"
        elif (cfg.get("store_server") or "").strip():
            message += ";商店令牌为空,暂不上报"
        relay_hint = "" if ok else "接入点已保存;连接测试未通过也会按此地址重试,请确认 relay 在运行。"
        self._send(200, json.dumps({"ok": ok, "message": message, "relay_hint": relay_hint, "endpoint": cfg["mcp_endpoint"]}, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def log_message(self, fmt, *args) -> None:  # 静默访问日志
        pass


def main() -> None:
    # 不经过桌面壳直接由 pythonw 启动源码桥时, 子进程默认隐藏控制台,
    # 避免 tasklist/taskkill 等短命令弹 conhost 黑框(用户反馈)。
    try:
        import winproc
        winproc.suppress_child_consoles()
    except Exception:
        pass
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    try:
        # 启动时清掉托盘队列里的过期旧通知，避免长期留存/误重放
        import tray_notify as _tn
        _tn.prune_stale()
    except Exception:
        pass
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8877)
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args()

    url = f"http://127.0.0.1:{args.port}"
    try:
        srv = LocalHTTPServer(("127.0.0.1", args.port), Handler)
    except OSError as e:
        # v0.9.27(2026-12-05): 端口被占此前无 try —— pythonw 静默死亡,
        # 小白只看到"无法访问此网站"。不做任何探测请求(避免对动态地址发包),
        # 直接换备用端口启动并如实告知两种可能:
        #   ① 已有本桥实例在跑 → 直接打开原地址即可(不是故障);
        #   ② 被别的程序占用 → 本次已用备用端口。
        alt = args.port + 1
        print(f"[config] 端口 {args.port} 被占用({e}); "
              f"若控制台已在运行请直接打开 {url}/console/ ; "
              f"否则本次改用备用端口 http://127.0.0.1:{alt}/console/")
        try:
            srv = LocalHTTPServer(("127.0.0.1", alt), Handler)
            url = f"http://127.0.0.1:{alt}"
        except OSError as e2:
            print(f"[config] 备用端口也不可用: {e2}; "
                  f"请关闭占用 {args.port} 的程序后重试")
            raise SystemExit(2)
    # 控制台自己派发的任务也走跟进队列 —— 此前只有守护(relay)启动
    # FollowUpWorker; 守护没跑时, 控制台下发的 awaiting 任务无人续发。
    # 这里启动(幂等单例), 控制台独立可用(2026-12-04 真实任务验证发现)。
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import agent_router as _ar
        _ar.start_follow_up_worker()
    except Exception as _e:
        print(f"[config] 跟进 worker 启动失败(不影响页面): {_e}")
    # 首次运行发现(2026-12-05): 无缓存/缓存超过 7 天 → 后台扫描本机已安装
    # 的 AI 应用(结果落 data/agent_scan_cache.json, 插件中心/设置页读取)。
    # 目的: 用户第一次打开就知道"这台机器上有哪些 AI 可以接入"。
    try:
        import json as _json
        import threading as _th
        _cache = SCAN_CACHE_FILE
        _stale = True
        if _cache.exists():
            try:
                _c = _json.loads(_cache.read_text(encoding="utf-8"))
                _stale = (time.time() - float(_c.get("ts") or 0)) > 7 * 86400
            except Exception:
                _stale = True
        if _stale:
            def _first_scan():
                try:
                    import m2_api as _m2s
                    r = _m2s.discovery_scan(save=True)
                    print("[config] 首次运行扫描: 发现 %s 个可接入应用"
                          % r.get("found", 0), flush=True)
                except Exception:
                    pass
            _th.Thread(target=_first_scan, daemon=True,
                       name="first-run-discovery").start()
    except Exception:
        pass
    # 执行体版本/安装/模型缓存同步(2026-12-22): 升级后启动取最新版本，
    # 版本变化自动失效模型目录/状态缓存；重启不沿用旧内存缓存。
    try:
        import bridge_instance as _bi
        _vs = _bi.sync_runtime()
        _vv = _vs.get("versions") or {}
        if _vv.get("changes"):
            _chg = ["%s %s→%s" % (c.get("agent"), c.get("old_version") or "?",
                                    c.get("new_version") or "?")
                    for c in _vv["changes"][:6]]
            print("[config] 执行体版本更新: " + ", ".join(_chg), flush=True)
        if _vv.get("untested"):
            _un = ["%s %s(基线 %s)" % (u.get("agent"), u.get("version"),
                                       u.get("tested_version") or "无")
                   for u in _vv["untested"][:6]]
            print("[config] 执行体版本待验证: " + ", ".join(_un), flush=True)
    except Exception as _e:
        print(f"[config] 执行体版本同步失败(不影响页面): {_e}")
    # 僵尸任务清理(2026-12-04): 服务重启后执行线程已死, running/dispatching
    # 永远停在那(会话卡"⏱51h26m"即此积压) → 启动时一次清扫 + awaiting 24h 过期
    try:
        # 2026-12-20: 归属进程已不存在的活跃任务不论新旧一律关闭(15 分钟规则漏掉
        # 重启前刚开跑的任务, 且之后没有任何清扫会再碰它)
        import bridge_instance as _bi
        _orc = _bi.startup_cleanup()
        if _orc.get("cancelled") or _orc.get("paused"):
            print(f"[config] 重启孤儿任务: {_orc.get('cancelled', 0)} 个已关闭 + "
                  f"{_orc.get('paused', 0)} 个状态未知已暂停等待核查"
                  f"(原执行进程已不存在)", flush=True)
    except Exception as _e:
        print(f"[config] 重启孤儿清理失败(不影响页面): {_e}")
    try:
        # 2026-12-20: 之后有成功投递、账本却仍停红叉的执行体按证据翻绿
        import bridge_instance as _bi
        _rec = _bi.reconcile_health()
        if _rec:
            print(f"[config] 健康账本自愈: {[x.get('agent') for x in _rec]}"
                  f"(之后已成功投递, 清除陈旧红叉)", flush=True)
        # 历史 UNKNOWN 报错按现行分类表回填(仍归不了的原样保留并提示)
        _rb = _bi.reclassify_unknown(apply=True)
        if _rb["tasks"] or _rb["health"]:
            print(f"[config] UNKNOWN 报错回填: 任务 {len(_rb['tasks'])} 条 + "
                  f"健康账本 {len(_rb['health'])} 条", flush=True)
        if _rb["still_unknown"]:
            print(f"[config] 仍有 {len(_rb['still_unknown'])} 条 UNKNOWN 报错"
                  f"未归类(需扩充分类表): "
                  f"{[x.get('raw') for x in _rb['still_unknown']][:3]}")
    except Exception as _e:
        print(f"[config] 健康账本自愈失败(不影响页面): {_e}")
    try:
        import task_state as _ts
        # 阈值 15 分钟: 各执行体 timeout 上限 600s, 服务重启后执行线程已死,
        # 超过 15 分钟还挂在 running/dispatching 的一定是残留。原来 12 小时
        # 会让控制台"进行中"数字虚假很久(2026-12-13 实测: probe-save 挂了一下午)。
        _n1 = _ts.expire_stale_active(hours=0.25)
        _n2 = _ts.expire_stale_awaiting(hours=24)
        _n3 = _ts.auto_archive_done(ttl_hours=24)
        _nq = 0
        try:
            import task_queue as _tq
            _nq = _tq.expire_stale_confirm(hours=24)
        except Exception:
            pass
        if _n1 or _n2 or _n3 or _nq:
            print(f"[config] 过期治理: 僵尸活跃 {_n1} + 超时等待 {_n2} "
                  f"+ 自动归档 {_n3} + 队列待确认 {_nq} 已关闭")
    except Exception as _e:
        print(f"[config] 过期治理失败(不影响页面): {_e}")
    # beta.4 M5: 正常完成任务 24h 无操作自动归档（成功零打扰；后台每小时检查一次）
    try:
        def _auto_archive_loop():
            import time as _at
            while True:
                _at.sleep(3600)
                try:
                    import task_state as _ts_aa
                    _ts_aa.auto_archive_done(ttl_hours=24)
                except Exception:
                    pass

        threading.Thread(target=_auto_archive_loop, daemon=True,
                         name="auto-archive-done").start()
    except Exception as _e:
        print(f"[config] 自动归档 worker 启动失败(不影响页面): {_e}")
    # 签到自动化(2026-12-05 用户实测发现: 此前只在 relay 里跑, 重启后 relay
    # 没开机自启 → 签到永不执行)。控制台服务同样拉起:
    #   recurring worker(每 30s 检查到期签到预设) + 开机补签首扫(延迟 90s)
    try:
        import recurring as _rc
        # 首次运行自动补齐签到预设(2026-12-13): VM 实测发现新装用户的
        # data 目录里没有 recurring.json, 于是「每日自动签到」永远不跑。
        # preset_checkin() 是幂等的: 已有就跳过。
        try:
            _n_new = _rc.preset_checkin()
            if _n_new:
                print("[config] 已写入 %d 个签到预设(每日 10:31 后错峰自动签到)"
                      % _n_new)
        except Exception as _pe:
            print(f"[config] 写入签到预设失败(不影响页面): {_pe}")
        _rc.start_worker(interval=30.0)
        print("[config] 签到调度 worker 已启动(每 30s 检查到期预设)")

        def _boot_checkin_catchup():
            import time as _bt
            _bt.sleep(90)
            try:
                sent = _rc.dispatch_due(allow_wake=True)
                ck = [s for s in sent if "checkin" in s]
                print(f"[config] 开机补签首扫: {len(sent)} 项派发"
                      f"(checkin {len(ck)})")
            except Exception as _be:
                print(f"[config] 开机补签首扫失败(忽略): {_be}")

        threading.Thread(target=_boot_checkin_catchup, daemon=True,
                         name="boot-checkin-catchup").start()
    except Exception as _e:
        print(f"[config] 签到调度启动失败(不影响页面): {_e}")
    # 匿名失败账本批量上报 worker(beta.3 B3-02 T3): 默认关闭时空转不联网
    try:
        import failure_ledger as _fl
        _fl.start_upload_worker(interval=300.0)
        import client_events as _ce
        _ce.start_upload_worker(interval=300.0)
        print("[config] 失败账本上报 worker 已启动(默认关闭; 开启后每 5 分钟批量发送)")
    except Exception as _e:
        print(f"[config] 失败账本上报 worker 启动失败(不影响页面): {_e}")
    # 执行体健康巡检(P4, 2026-12-13): 默认只提醒不拉起; 自动拉起要在
    # data/watchdog.json 里显式开 auto_launch(有每小时次数上限)。
    try:
        import agent_watchdog as _wd
        _wd.start_worker()
        print("[config] 执行体巡检已启动(默认只提醒; 自动拉起需显式开启)")
    except Exception as _e:
        print(f"[config] 执行体巡检启动失败(不影响页面): {_e}")
    # 更新残留清理(2026-12-14 Phase 2): 上次替换留下的 .old-* 在这里清
    try:
        import updater as _upd
        _n_old = _upd.cleanup_old()
        if _n_old:
            print(f"[config] 已清理更新残留 .old-* 文件 {_n_old} 个")
    except Exception as _e:
        print(f"[config] 更新残留清理失败(不影响页面): {_e}")
    print(f"[config] 配置页已就绪:{url}(仅监听本机,Ctrl+C 退出)")
    if not args.no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n[config] 已退出")


if __name__ == "__main__":
    main()
