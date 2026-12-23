# -*- coding: utf-8 -*-
"""cdp_generic_driver.py —— 通用 CDP 执行体驱动(插排机制 v1,2026-11-26)。

由 manifest(scripts/plugins/<name>.plugin.json)驱动,把各家验证过的接入技术
收拢为一份实现,新执行体不再复制粘贴驱动代码:

  发送链(源自 cdp/doubao 驱动实测): 找输入框 → 聚焦 → execCommand insertText
    → 兜底 DOM 注入 → Enter/按钮发送 → 发送校验(编辑器清空) → 回复轮询
    (长度稳定 + busy 标记防"排队中"误判 + 最短等待)。
  选档链(两类,manifest.cdp.real_mouse 选择):
    js 模式   = 芯片 JS 点击 + 选项 JS 点击 + 读回验证(多数 Electron 应用够用);
    真鼠标模式 = 窗口前台 + 视口→物理坐标换算 + mouse_event 真点击(React
    校验 isTrusted 的应用,如豆包) + Escape 清场 + 面板探测重试 + 订阅墙检测。

manifest.cdp 必填: port / page_url_pattern / input_selector
manifest.cdp 可选: process_name / exe_candidates / send_mode(enter|button) /
    button_selector / busy_marks / real_mouse / subscribe_wall_text /
    chip.text_pattern / chip.max_text_len / panel.row_width / panel.row_height /
    panel.multiplier_pattern
"""
from __future__ import annotations

import asyncio
import http.client
import json
import re
import subprocess
import threading
import time
from pathlib import Path

from cdp_driver import _dbg

_glock = threading.Lock()  # 每个 manifest 单并发;不同插件互不阻塞
_locks: dict[str, threading.Lock] = {}


def _lock_for(name: str) -> threading.Lock:
    with _glock:
        return _locks.setdefault(name, threading.Lock())


def _dbg_g(name: str, msg: str) -> None:
    _dbg("[%s] %s" % (name, msg))


def _alive(port: int, timeout: float = 4.0) -> bool:
    try:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
        conn.request("GET", "/json/version")
        conn.getresponse().read()
        conn.close()
        return True
    except Exception:
        return False


def _proc_running(image: str) -> bool:
    # 用 Toolhelp 快照,不拉起 tasklist: 后者会弹 conhost 黑框(实测)。
    try:
        from winproc import proc_running
        return bool(proc_running(image))
    except Exception:
        return False


def _find_hwnd(process_keyword: str):
    """最大可见窗口(EnumWindows,按进程映像名关键字过滤);找不到返回 None。"""
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    enumproc = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
    result = []

    def cb(hwnd, _lp):
        if not user32.IsWindowVisible(hwnd):
            return True
        pid = ctypes.c_ulong()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        h = kernel32.OpenProcess(0x1000, False, pid.value)
        if not h:
            return True
        try:
            buf = ctypes.create_unicode_buffer(512)
            sz = ctypes.c_ulong(512)
            if not kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(sz)):
                return True
            if process_keyword.lower() not in buf.value.lower():
                return True
        finally:
            kernel32.CloseHandle(h)
        r = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(r))
        if (r.right - r.left) > 200 and (r.bottom - r.top) > 200:
            result.append((hwnd, (r.right - r.left) * (r.bottom - r.top)))
        return True

    user32.EnumWindows(enumproc(cb), 0)
    if not result:
        return None
    result.sort(key=lambda t: t[1], reverse=True)
    return result[0][0]


class GenericCdp:
    def __init__(self, manifest: dict):
        self.m = manifest
        self.name = manifest["name"]
        self.cd = manifest.get("cdp") or {}
        self.port = int(self.cd.get("port") or 0)
        if not self.port:
            raise ValueError("manifest.cdp.port 必填")
        self.page_pat = self.cd.get("page_url_pattern") or ""
        self.input_sel = self.cd.get("input_selector") or \
            ".tiptap.ProseMirror, div[contenteditable='true'], textarea"
        self.send_mode = self.cd.get("send_mode") or "enter"
        self.busy_marks = tuple(self.cd.get("busy_marks") or
                                ("正在调度资源", "思考中", "正在思考", "生成中"))
        self.real_mouse = bool(self.cd.get("real_mouse"))
        chip = self.cd.get("chip") or {}
        self.chip_pat = chip.get("text_pattern") or ""
        self.chip_maxlen = int(chip.get("max_text_len") or 40)
        panel = self.cd.get("panel") or {}
        w = panel.get("row_width") or [150, 600]
        h = panel.get("row_height") or [20, 90]
        self.row_w = (int(w[0]), int(w[1]))
        self.row_h = (int(h[0]), int(h[1]))
        self.mult_pat = panel.get("multiplier_pattern") or r"\d\.\d{1,2}x"
        self.sub_wall = self.cd.get("subscribe_wall_text") or ""

    # ---------------- 连接 ----------------
    def _chat_url(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=6)
        conn.request("GET", "/json/list")
        pages = json.loads(conn.getresponse().read().decode("utf-8", "replace"))
        conn.close()
        for p in pages:
            if p.get("type") == "page" and self.page_pat in (p.get("url") or ""):
                return p.get("webSocketDebuggerUrl")
        for p in pages:
            if p.get("type") == "page":
                return p.get("webSocketDebuggerUrl")
        raise RuntimeError("无可驱动页面(%s)" % self.name)

    def ensure(self) -> str:
        # 僵尸态防护(豆包实测教训):窗口被关但 Electron 未退时 CDP 仍存活,
        # 真鼠标模式必须连窗口一起校验,否则点击全部落空。
        hwnd_ok = True
        if self.real_mouse:
            hwnd_ok = _find_hwnd(self.cd.get("process_name") or self.name) is not None
        if _alive(self.port) and hwnd_ok:
            return "cdp-ready"
        exe = self._find_exe()
        if not exe:
            raise RuntimeError("%s 未运行且找不到可执行文件" % self.name)
        if self.cd.get("process_name") and _proc_running(self.cd["process_name"]):
            subprocess.run(["taskkill", "/IM", self.cd["process_name"], "/F"],
                           capture_output=True, timeout=20,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            time.sleep(4)
        args = (self.cd.get("launch_args") or "--remote-debugging-port={port}"
                ).replace("{port}", str(self.port))
        r = ctypes_launch(str(exe), args)
        if r <= 32:
            raise RuntimeError("启动失败 rc=%s" % r)
        deadline = time.time() + 60
        while time.time() < deadline:
            time.sleep(2)
            ok = _alive(self.port)
            if self.real_mouse:
                ok = ok and _find_hwnd(self.cd.get("process_name") or self.name)
            if ok:
                time.sleep(3)  # 等页面渲染
                return "cdp-ready"
        raise RuntimeError("%s 调试口未能启动" % self.name)

    def _find_exe(self):
        for c in self.cd.get("exe_candidates") or []:
            if Path(c).exists():
                return c
        return None

    def visibility(self) -> dict:
        running = bool(self.cd.get("process_name")) and _proc_running(self.cd["process_name"])
        alive = _alive(self.port, timeout=0.8)
        hwnd = _find_hwnd(self.cd.get("process_name") or self.name) if alive else None
        return {"running": running or alive, "cdp": alive, "visible": bool(hwnd)}

    # ---------------- JS 小工具 ----------------
    async def _sess(self):
        import websockets
        url = self._chat_url()

        class S:
            pass

        s = S()
        s.ws = await websockets.connect(url, open_timeout=10, max_size=20 * 1024 * 1024)
        s.eid = [0]

        async def call(method, params=None):
            s.eid[0] += 1
            await s.ws.send(json.dumps({"id": s.eid[0], "method": method,
                                        "params": params or {}}))
            dl = asyncio.get_event_loop().time() + 15
            while asyncio.get_event_loop().time() < dl:
                try:
                    msg = json.loads(await asyncio.wait_for(s.ws.recv(), timeout=10))
                except asyncio.TimeoutError:
                    return None
                if msg.get("id") == s.eid[0]:
                    return (msg.get("result") or {}).get("result", {}).get("value")

        async def ev(expr):
            return await call("Runtime.evaluate", {"expression": expr,
                                                   "returnByValue": True})

        s.call, s.ev = call, ev
        return s

    # ---------------- 发送/回收 ----------------
    async def _send_async(self, text: str, timeout: float) -> str:
        s = await self._sess()
        try:
            sel = json.dumps(self.input_sel)
            box = None
            for _ in range(12):
                box = await s.ev("(() => { const eds=[...document.querySelectorAll(%s)]"
                                 ".filter(e=>e.offsetParent!==null);"
                                 "eds.sort((a,b)=>b.getBoundingClientRect().width"
                                 "-a.getBoundingClientRect().width);"
                                 "const e=eds[0]; if(!e)return null;"
                                 "const r=e.getBoundingClientRect();"
                                 "if(r.width<50||r.height<10)return null;"
                                 "return JSON.stringify({x:Math.round(r.x+r.width/2),"
                                 "y:Math.round(r.y+r.height/2)});})()" % sel)
                if box:
                    break
                await asyncio.sleep(2)
            if not box:
                raise RuntimeError("输入框未就绪")
            pt = json.loads(box)
            for t in ("mousePressed", "mouseReleased"):
                await s.call("Input.dispatchMouseEvent",
                             {"type": t, "x": pt["x"], "y": pt["y"],
                              "button": "left", "clickCount": 1})
            await asyncio.sleep(0.6)
            inj = await s.ev("(()=>{const e=[...document.querySelectorAll(%s)]"
                             ".filter(v=>v.offsetParent!==null)[0];"
                             "if(!e)return 'no-editor'; e.focus();"
                             "return document.execCommand('insertText',false,%s)"
                             "? 'exec-ok':'exec-fail';})()"
                             % (sel, json.dumps(text)))
            _dbg_g(self.name, "inject: %s" % inj)
            await asyncio.sleep(0.8)
            got = await s.ev("(()=>{const e=[...document.querySelectorAll(%s)]"
                             ".filter(v=>v.offsetParent!==null)[0];"
                             "return e?(e.innerText||'').trim().length:-1;})()" % sel)
            if not got or int(got) < 3:
                await s.ev("(()=>{const e=[...document.querySelectorAll(%s)]"
                           ".filter(v=>v.offsetParent!==null)[0]; if(!e)return;"
                           "e.focus(); const p=e.querySelector('p')||e;"
                           "p.textContent=%s;"
                           "e.dispatchEvent(new InputEvent('input',{bubbles:true}));})()"
                           % (sel, json.dumps(text)))
                await asyncio.sleep(0.8)

            # 发送
            if self.send_mode == "button":
                bsel = json.dumps(self.cd.get("button_selector") or "button")
                await s.ev("(()=>{const b=[...document.querySelectorAll(%s)]"
                           ".filter(v=>v.offsetParent!==null);"
                           "const x=b.find(v=>/send|\\u53d1\\u9001/i.test("
                           "(v.getAttribute('aria-label')||'')+(v.title||'')))||b[b.length-1];"
                           "if(x)x.click();})()" % bsel)
            else:
                for typ in ("keyDown", "keyUp"):
                    await s.call("Input.dispatchKeyEvent",
                                 {"type": typ, "key": "Enter", "code": "Enter",
                                  "windowsVirtualKeyCode": 13, "nativeVirtualKeyCode": 13})

            # 发送校验(编辑器清空)
            pre = str(await s.call("Runtime.evaluate", {
                "expression": "document.body.innerText", "returnByValue": True}) or "")
            sent = False
            for _stage in range(3):
                await asyncio.sleep(3)
                st = await s.ev("(()=>{const e=[...document.querySelectorAll(%s)]"
                                ".filter(v=>v.offsetParent!==null)[0];"
                                "return JSON.stringify({len:e?(e.innerText||'').trim().length:0,"
                                "changed:(document.body.innerText)!=%s});})()"
                                % (sel, json.dumps(pre)))
                try:
                    d = json.loads(st or "{}")
                except Exception:
                    d = {}
                if d.get("len", 1) == 0 and d.get("changed"):
                    sent = True
                    break
            if not sent:
                raise RuntimeError("发送未生效(编辑器未清空)")

            # 回复轮询(长度稳定 + busy 防误判 + 最短 15s)
            pre_tail = pre[-600:]
            sent_at = time.time()
            deadline = time.time() + timeout
            best, last_len, stable = "", -1, 0
            while time.time() < deadline:
                await asyncio.sleep(4)
                tail = str(await s.call("Runtime.evaluate", {
                    "expression": "document.body.innerText.slice(-800)",
                    "returnByValue": True}) or "")
                if len(tail) > len(best):
                    best = tail
                if len(tail) == last_len and any(b in tail for b in self.busy_marks):
                    stable = 0
                elif len(tail) == last_len:
                    stable += 1
                else:
                    stable = 0
                last_len = len(tail)
                if stable >= 3 and best and best != pre_tail \
                        and time.time() - sent_at > 15:
                    break
            low = best.lower()
            for mark in ("out of credits", "额度不足", "余额不足"):
                if mark in low:
                    raise RuntimeError("额度不足(%s)" % mark)
            return best
        finally:
            try:
                await s.ws.close()
            except Exception:
                pass

    def send_and_collect(self, text: str, timeout: float = 180) -> str:
        with _lock_for(self.name):
            self.ensure()
            return asyncio.run(self._send_async(text, timeout))

    # ---------------- 模型选择 ----------------
    def _verify_key(self, name: str) -> str:
        parts = name.split()
        for p in parts:
            if p.lower() in ("lite", "pro", "flash", "max", "高速"):
                return p
        return parts[0] if parts else name

    async def _switch_async(self, full_name: str) -> str:
        if self.real_mouse:
            return await self._switch_real_mouse(full_name)
        return await self._switch_js(full_name)

    async def _switch_js(self, full_name: str) -> str:
        """JS 点击模式(WB 实测有效;面板不校验 isTrusted 的应用)。

        注意:Runtime.evaluate(returnByValue)拿不到活 DOM 元素,所以
        "找行+点击"必须在同一段 JS 里完成;且 React 事件委托下要对选中行
        及其全部子孙同步 dispatch click(WB 实测教训)。"""
        if not self.chip_pat:
            raise RuntimeError("js 模式需要 manifest.cdp.chip.text_pattern")
        s = await self._sess()
        try:
            chip_el = ("((()=>{const vis=e=>e.offsetParent!==null;"
                       "const pat=new RegExp(%s);"
                       "const hits=[...document.querySelectorAll('button,div,span')]"
                       ".filter(e=>{if(!vis(e))return false;"
                       "const t=(e.innerText||'').trim();"
                       "const r=e.getBoundingClientRect();"
                       "return pat.test(t)&&t.length<%d&&r.width>40&&r.width<400"
                       "&&r.height>14&&r.height<80;});"
                       "if(!hits.length)return null;"
                       "hits.sort((a,b)=>a.getBoundingClientRect().width"
                       "-b.getBoundingClientRect().width);"
                       "return hits[0];})())"
                       ) % (json.dumps(self.chip_pat), self.chip_maxlen)
            cur = await s.ev("var c=%s; c?(c.innerText||'').trim():''" % chip_el)
            if cur and self._verify_key(full_name) in str(cur):
                return "already:%s" % cur
            clicked = await s.ev("var c=%s; c?(c.click(),'clicked'):'no-chip'" % chip_el)
            if clicked != "clicked":
                raise RuntimeError("未找到模型选择器芯片")
            await asyncio.sleep(1.6)
            label = await s.ev(
                "(()=>{const vis=e=>e.offsetParent!==null;const NAME=%s;"
                "const rows=[...document.querySelectorAll('div,li,[role=option],button')]"
                ".filter(e=>{if(!vis(e))return false;"
                "const t=(e.innerText||'').trim().replace(/\\s+/g,' ');"
                "const r=e.getBoundingClientRect();"
                "return r.width>80&&r.height>16&&t.startsWith(NAME);});"
                "if(!rows.length)return null;"
                "rows.sort((a,b)=>a.getBoundingClientRect().height"
                "-b.getBoundingClientRect().height);"
                "const e=rows[0];"
                "[e,...e.querySelectorAll('*')].forEach(function(x){x.click();});"
                "return (e.innerText||'').trim().slice(0,45);})()"
                % json.dumps(full_name))
            if not label:
                raise RuntimeError("模型列表里没有 %s" % full_name)
            await asyncio.sleep(1.2)
            key = self._verify_key(full_name)
            for _ in range(4):
                txt = str(await s.ev("var c=%s; c?(c.innerText||'').trim():''"
                                     % chip_el) or "")
                if key in txt:
                    _dbg_g(self.name, "model VERIFIED(js): %s (clicked %s)"
                           % (txt, label))
                    return "verified:" + txt
                await asyncio.sleep(1)
            raise RuntimeError("模型切换未生效(js 模式)")
        finally:
            try:
                await s.ws.close()
            except Exception:
                pass

    # ---- 真鼠标模式(豆包实测方案;React 校验 isTrusted 的应用必需) ----
    async def _switch_real_mouse(self, full_name: str) -> str:
        import ctypes
        user32 = ctypes.windll.user32
        hwnd = _find_hwnd(self.cd.get("process_name") or self.name)
        if not hwnd:
            raise RuntimeError("窗口未找到(无法真实点击)")

        def ensure_fg():
            if user32.IsIconic(hwnd):
                user32.ShowWindow(hwnd, 9)
                time.sleep(1)
            user32.SetForegroundWindow(hwnd)
            time.sleep(1.2)

        def phys(mm, vx, vy):
            border = (mm["ow"] - mm["iw"]) / 2.0
            return (int((mm["sx"] + border + vx) * mm["dpr"]),
                    int((mm["sy"] + (mm["oh"] - mm["ih"] - border) + vy) * mm["dpr"]))

        def real_click(px, py):
            user32.SetCursorPos(int(px), int(py))
            time.sleep(0.4)
            ctypes.windll.user32.mouse_event(0x0002, 0, 0, 0, 0)
            time.sleep(0.12)
            ctypes.windll.user32.mouse_event(0x0004, 0, 0, 0, 0)

        if not self.chip_pat:
            raise RuntimeError("真鼠标模式需要 manifest.cdp.chip.text_pattern")
        s = await self._sess()
        try:
            async def esc_panel():
                for typ in ("keyDown", "keyUp"):
                    await s.call("Input.dispatchKeyEvent",
                                 {"type": typ, "key": "Escape", "code": "Escape",
                                  "windowsVirtualKeyCode": 27})
                await asyncio.sleep(0.8)

            chip_js = ("(()=>{const vis=e=>e.offsetParent!==null;"
                       "const pat=new RegExp(%s);"
                       "const hits=[...document.querySelectorAll('button,div,span')]"
                       ".filter(e=>{if(!vis(e))return false;"
                       "const t=(e.innerText||'').trim();"
                       "const r=e.getBoundingClientRect();"
                       "return pat.test(t)&&t.length<%d&&r.width>40&&r.width<400"
                       "&&r.height>14&&r.height<80;});"
                       "if(!hits.length)return null;"
                       "hits.sort((a,b)=>a.getBoundingClientRect().width"
                       "-b.getBoundingClientRect().width);"
                       "const e=hits[0];const r=e.getBoundingClientRect();"
                       "return JSON.stringify({text:(e.innerText||'').trim(),"
                       "x:Math.round(r.x+r.width/2),y:Math.round(r.y+r.height/2)});})()"
                       ) % (json.dumps(self.chip_pat), self.chip_maxlen)

            cur = None
            for _ in range(8):  # 刚重启/渲染中芯片可能未就绪,轮询等它出现
                raw = await s.call("Runtime.evaluate", {"expression": chip_js,
                                                        "returnByValue": True})
                if raw:
                    try:
                        cur = json.loads(raw)
                    except Exception:
                        cur = None
                if cur:
                    break
                await asyncio.sleep(2)
            if not cur:
                raise RuntimeError("未找到模型选择器芯片(页面未就绪)")
            if self._verify_key(full_name) in str(cur.get("text") or ""):
                return "already:%s" % cur.get("text")

            mm = json.loads(await s.ev("JSON.stringify({sx: window.screenX,"
                                       "sy: window.screenY,ow: window.outerWidth,"
                                       "oh: window.outerHeight,iw: window.innerWidth,"
                                       "ih: window.innerHeight,"
                                       "dpr: window.devicePixelRatio})") or "{}")
            if not mm.get("ow"):
                raise RuntimeError("窗口度量读取失败")

            px, py = phys(mm, cur["x"], cur["y"])
            opened = False
            for attempt in range(3):
                ensure_fg()
                await esc_panel()
                real_click(px, py)
                await asyncio.sleep(2.2)
                probe = await s.ev(
                    "(()=>{const vis=e=>e.offsetParent!==null;"
                    "const pat=new RegExp(%s);"
                    "const rows=[...document.querySelectorAll('div')].filter(e=>{"
                    "if(!vis(e))return false;const r=e.getBoundingClientRect();"
                    "if(r.width<%d||r.width>%d||r.height<%d||r.height>%d)return false;"
                    "return pat.test((e.innerText||'').trim());});"
                    "return rows.length>0;})()"
                    % (json.dumps(self.mult_pat), self.row_w[0], self.row_w[1],
                       self.row_h[0], self.row_h[1]))
                if probe is True:
                    opened = True
                    _dbg_g(self.name, "panel open (attempt %d)" % (attempt + 1))
                    break
                await asyncio.sleep(2.0)
            if not opened:
                raise RuntimeError("模型面板未能打开(重试 3 次)")

            row = await s.ev(
                "(()=>{const vis=e=>e.offsetParent!==null;const NAME=%s;"
                "const rows=[...document.querySelectorAll('div')].filter(e=>{"
                "if(!vis(e))return false;const r=e.getBoundingClientRect();"
                "if(r.width<%d||r.width>%d||r.height<%d||r.height>%d)return false;"
                "const t=(e.innerText||'').trim().replace(/\\s+/g,' ');"
                "return t.startsWith(NAME)&&/%s/.test(t);});"
                "if(!rows.length)return null;"
                "rows.sort((a,b)=>a.getBoundingClientRect().height"
                "-b.getBoundingClientRect().height);"
                "const e=rows[0];const r=e.getBoundingClientRect();"
                "return JSON.stringify({vp_x:Math.round(r.x+r.width/2),"
                "vp_y:Math.round(r.y+r.height/2),"
                "text:(e.innerText||'').trim().replace(/\\s+/g,' ').slice(0,45)});})()"
                % (json.dumps(full_name), self.row_w[0], self.row_w[1],
                   self.row_h[0], self.row_h[1], self.mult_pat))
            if not row:
                await esc_panel()
                raise RuntimeError("模型列表里没有 %s" % full_name)
            rd = json.loads(row)
            rpx, rpy = phys(mm, rd["vp_x"], rd["vp_y"])
            real_click(rpx, rpy)
            await asyncio.sleep(2.5)

            if self.sub_wall:
                hit = await s.call("Runtime.evaluate", {
                    "expression": "(document.body.innerText||'').includes(%s)"
                                  % json.dumps(self.sub_wall), "returnByValue": True})
                if hit == "True":
                    await esc_panel()
                    raise RuntimeError("%s 需订阅(当前账号不可用)" % full_name)

            key = self._verify_key(full_name)
            txt = ""
            for _ in range(4):
                raw = await s.call("Runtime.evaluate", {"expression": chip_js,
                                                        "returnByValue": True})
                if raw:
                    try:
                        txt = str(json.loads(raw).get("text") or "")
                    except Exception:
                        txt = ""
                if key in txt:
                    _dbg_g(self.name, "model VERIFIED: %s (clicked %s)" % (txt, rd["text"]))
                    return "verified:" + txt
                await asyncio.sleep(1)
            await esc_panel()
            raise RuntimeError("模型切换未生效(仍为 %s)" % (txt or "未知"))
        finally:
            try:
                await s.ws.close()
            except Exception:
                pass

    def select_model(self, name: str) -> str:
        with _lock_for(self.name):
            self.ensure()
            return asyncio.run(self._switch_async(name))


def ctypes_launch(exe: str, params: str) -> int:
    import ctypes
    return ctypes.windll.shell32.ShellExecuteW(None, "open", exe, params, None, 1)


_drivers: dict[str, GenericCdp] = {}


def get_driver(manifest: dict) -> GenericCdp:
    key = manifest["name"]
    drv = _drivers.get(key)
    if drv is None or drv.m != manifest:
        drv = GenericCdp(manifest)
        _drivers[key] = drv
    return drv
