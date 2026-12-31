# -*- coding: utf-8 -*-
"""doubao_ui_checkin.py —— 豆包 UI 点击签到兜底通道(2026-12-03 实证)。

头像(124,843 视口) → 菜单「立即签到」→ 点击 → 验证按钮消失/已签到。
点击用 win32 真鼠标(豆包 React 认 isTrusted); 坐标经 phys 换算。
入口: run(chat_url_fn) —— chat_url_fn 由调用方注入(doubao_driver._chat_url)。
"""
from __future__ import annotations

import asyncio
import ctypes
import json
import time
from ctypes import wintypes


def _find_hwnd(process_image: str = "Doubao.exe"):
    """按进程映像名找主窗口；豆包与豆包工作同时运行时必须精确匹配。"""
    u = ctypes.windll.user32
    k = ctypes.windll.kernel32
    u.SetProcessDPIAware()
    enumproc = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
    best = [None, 0]
    want = str(process_image or "Doubao.exe").replace("\\", "/").rsplit("/", 1)[-1].lower()

    def cb(hwnd, _lp):
        if not u.IsWindowVisible(hwnd):
            return True
        pid = ctypes.c_ulong()
        u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        h = k.OpenProcess(0x1000, False, pid.value)
        if not h:
            return True
        try:
            buf = ctypes.create_unicode_buffer(512)
            sz = ctypes.c_ulong(512)
            if not k.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(sz)):
                return True
            base = buf.value.replace("\\", "/").rsplit("/", 1)[-1].lower()
            if base != want:
                return True
        finally:
            k.CloseHandle(h)
        r = wintypes.RECT()
        u.GetWindowRect(hwnd, ctypes.byref(r))
        area = (r.right - r.left) * (r.bottom - r.top)
        if area > best[1]:
            best[0], best[1] = hwnd, area
        return True

    u.EnumWindows(enumproc(cb), 0)
    return best[0]


def _phys(m, vx, vy):
    border = (m["ow"] - m["iw"]) / 2.0
    return (int((m["sx"] + border + vx) * m["dpr"]),
            int((m["sy"] + (m["oh"] - m["ih"] - border) + vy) * m["dpr"]))


def _win_click(px, py):
    u = ctypes.windll.user32
    u.SetCursorPos(int(px), int(py))
    time.sleep(0.35)
    u.mouse_event(2, 0, 0, 0, 0)
    time.sleep(0.1)
    u.mouse_event(4, 0, 0, 0, 0)
    time.sleep(0.3)


def _to_front(hwnd) -> bool:
    """把豆包窗口置前, 返回它是否真的到了前台。

    SetForegroundWindow 会被系统的前台锁**静默拒绝**(调用方不是前台进程时
    只闪任务栏)。2026-12-13 实测: 刚做完别的执行体的签到, 豆包不在前台,
    兜底点击落到了上层窗口 —— requests=0, 被报成「点击无效」。被拒时把本
    线程挂到当前前台线程的输入队列再置前一次, 最后以 GetForegroundWindow
    为准, 不凭调用返回值下结论。
    """
    u = ctypes.windll.user32
    k = ctypes.windll.kernel32
    if u.GetForegroundWindow() == hwnd:
        return True
    if u.IsIconic(hwnd):
        u.ShowWindow(hwnd, 9)
        time.sleep(1)
    u.SetForegroundWindow(hwnd)
    time.sleep(0.8)
    if u.GetForegroundWindow() == hwnd:
        return True
    fg = u.GetForegroundWindow()
    if fg:
        me = k.GetCurrentThreadId()
        fg_tid = u.GetWindowThreadProcessId(fg, None)
        u.AttachThreadInput(me, fg_tid, True)
        try:
            u.SetForegroundWindow(hwnd)
            u.BringWindowToTop(hwnd)
        finally:
            u.AttachThreadInput(me, fg_tid, False)
        time.sleep(0.8)
    return u.GetForegroundWindow() == hwnd


def _fg_ready(hwnd, px, py) -> tuple:
    """真实鼠标点击的两个前提: 豆包在前台, 且点击点最上层窗口属于豆包。

    返回 (可点, 原因)。原因 fg_failed / point_occluded 会原样进签到结果,
    控制台能看到「为什么没点成」, 而不是笼统的点击无效。
    """
    u = ctypes.windll.user32
    if u.GetForegroundWindow() != hwnd:
        return False, "fg_failed"
    hit = u.WindowFromPoint(wintypes.POINT(px, py))
    if (u.GetAncestor(hit, 2) or hit) != hwnd:
        return False, "point_occluded"
    return True, ""


# 应用自己弹出的结果提示(顶部 toast)。只作证据带进结果: 服务端 code 仍是
# 唯一结论依据, 但「签到失败，请稍后重试」这类文案能直接告诉用户发生了什么。
_JS_TOAST = ("JSON.stringify([...document.querySelectorAll('div,span,p')]"
             ".filter(e => {const r = e.getBoundingClientRect();"
             " const t = (e.innerText || '').trim();"
             " return r.width > 10 && r.y >= 0 && r.y < 140 && r.x > 300"
             " && t.length > 1 && t.length < 40"
             " && /\\u7b7e\\u5230|\\u5931\\u8d25|\\u6210\\u529f|\\u7a0d\\u540e|\\u9891\\u7e41/"
             ".test(t);})"
             ".map(e => (e.innerText || '').trim()).slice(0, 3))")


_JS_PROFILE = ("JSON.stringify((() => {"
               "const vis = e => {const r = e.getBoundingClientRect();"
               " return r.width > 5 && r.height > 5 && r.y >= 0"
               " && r.y < innerHeight;};"
               "const cands = [...document.querySelectorAll('img')]"
               ".filter(vis).map(img => ({img, r: img.getBoundingClientRect()}))"
               ".filter(o => /rounded-full/.test(String(o.img.className))"
               " && o.r.x < 320 && o.r.y > innerHeight - 240"
               " && o.r.width >= 24)"
               ".sort((a, b) => b.r.y - a.r.y);"
               "if (!cands.length) return {found: false};"
               "const img = cands[0].img;"
               "const btn = img.closest('button') || img;"
               "const r = btn.getBoundingClientRect();"
               "return {found: true, x: r.x + r.width / 2,"
               " y: r.y + r.height / 2};})())")

_JS_BTN = ("JSON.stringify((() => {"
           "const vis = e => {const r = e.getBoundingClientRect();"
           " return r.width > 5 && r.height > 5 && r.x >= 0 && r.y >= 0;};"
           "const area = e => {const r = e.getBoundingClientRect();"
           " return r.width * r.height;};"
           "const b = [...document.querySelectorAll("
           "'button,[role=button],a,div')]"
           ".filter(e => vis(e) && e.getBoundingClientRect().x < 420"
           " && e.getBoundingClientRect().y > innerHeight - 520"
           " && (e.innerText || '').trim() ==="
           "'\\u7acb\\u5373\\u7b7e\\u5230' && area(e) > 20"
           " && area(e) < 60000)"
           ".sort((a, b) => area(a) - area(b))[0];"
           "if (!b) return {found:false};"
           "const r = b.getBoundingClientRect();"
           "return {found:true, x: r.x + r.width/2,"
           "y: r.y + r.height/2};})())")

_JS_STATE = ("JSON.stringify((() => {"
             "const t = document.body.innerText || '';"
             "const vis = e => {const r = e.getBoundingClientRect();"
             " return r.width > 5 && r.height > 5 && r.x >= 0 && r.y >= 0;};"
             "const area = e => {const r = e.getBoundingClientRect();"
             " return r.width * r.height;};"
             "const left = [...document.querySelectorAll("
             "'button,[role=button],a,div')]"
             ".filter(e => vis(e) && e.getBoundingClientRect().x < 420"
             " && e.getBoundingClientRect().y > innerHeight - 520"
             " && (e.innerText || '').trim() ==="
             "'\\u7acb\\u5373\\u7b7e\\u5230' && area(e) > 20"
             " && area(e) < 60000).length;"
             "return {btn_gone: left === 0,"
             "has_already: t.includes('\\u5df2\\u7b7e\\u5230')};})())")


_JS_REACT_CLICK = (
    "(() => {"
    "const vis = e => {const r = e.getBoundingClientRect();"
    " return r.width > 5 && r.height > 5 && r.x >= 0 && r.y >= 0;};"
    "const area = e => {const r = e.getBoundingClientRect();"
    " return r.width * r.height;};"
    "const cands = [...document.querySelectorAll('button,[role=button],a,div')]"
    ".filter(e => vis(e) && e.getBoundingClientRect().x < 420"
    " && e.getBoundingClientRect().y > innerHeight - 520"
    " && (e.innerText || '').trim() === '\\u7acb\\u5373\\u7b7e\\u5230'"
    " && area(e) > 20 && area(e) < 60000)"
    ".sort((a, b) => area(a) - area(b));"
    "if (!cands.length) return JSON.stringify({clicked: false, err: 'not_found'});"
    "for (const cand of cands) {"
    "  let node = cand;"
    "  for (let i = 0; i < 6 && node; i++, node = node.parentElement) {"
    "    const k = Object.keys(node).find(k => k.startsWith('__reactProps'));"
    "    if (k && node[k] && typeof node[k].onClick === 'function') {"
    "      node[k].onClick({preventDefault(){}, stopPropagation(){},"
    "        target: node, currentTarget: node, nativeEvent: new MouseEvent('click')});"
    "      return JSON.stringify({clicked: true, via: 'react-onclick', tag: node.tagName});"
    "    }"
    "  }"
    "}"
    "return JSON.stringify({clicked: false, err: 'no_react_onclick'});"
    "})()"
)


def _verdict(server_code, server_msg, has_already, btn_gone):
    """根据服务端响应体与页面状态给结论(纯函数, 便于单测)。

    服务端 code 是唯一权威: code!=0(如 710010702)一律判失败, 绝不因为
    "按钮消失了"就当成签到成功。
    """
    if server_code is not None and server_code != 0:
        return {"ok": False,
                "err": "server_code_%s:%s" % (server_code, server_msg or ""),
                "code": server_code}
    if server_code == 0:
        return {"ok": True, "already": bool(has_already), "code": 0}
    if has_already:
        return {"ok": True, "already": True}
    if btn_gone:
        # 按钮消失但没有服务端证据: 不下成功结论, 交给调用方复核
        return {"ok": False, "err": "btn_gone_no_server_proof"}
    return {"ok": False, "err": "ui_click_no_effect"}


async def run_async(chat_url: str, process_image: str = "Doubao.exe",
                    allow_foreground: bool = True) -> dict:
    import websockets
    hwnd = _find_hwnd(process_image)
    # 需要置前的路径必须有可见主窗口；后台模式（allow_foreground=False）
    # 走纯 CDP，窗口最小化/隐藏到托盘也可以继续（2026-12-28）。
    if not hwnd and allow_foreground:
        return {"ok": False, "err": "no_window"}
    ctypes.windll.user32.SetProcessDPIAware()
    # 2026-12-27: 置前失败不再直接放弃——继续用 CDP 可信鼠标事件在后台点击
    # （不抢前台/不移动系统光标；窗口被遮挡或被前台锁拒绝时仍能完成签到）。
    # allow_foreground=False（定时/后台签到）：不调 SetForegroundWindow，纯 CDP 点击。
    fg_ok = bool(_to_front(hwnd)) if (allow_foreground and hwnd) else False

    async with websockets.connect(chat_url, open_timeout=10,
                                  max_size=20 * 1024 * 1024) as ws:
        eid = [0]
        checkin_reqs = []
        checkin_sent = []

        async def call_raw(method, params=None):
            eid[0] += 1
            cid = eid[0]
            await ws.send(json.dumps({"id": cid, "method": method,
                                      "params": params or {}}))
            while True:
                m = json.loads(await asyncio.wait_for(ws.recv(), timeout=45))
                if m.get("method") == "Network.requestWillBeSent":
                    if "landing/checkin" in (m["params"].get("request", {})
                                             .get("url", "")):
                        checkin_sent.append(m["params"].get("requestId"))
                if m.get("method") == "Network.responseReceived":
                    resp = m["params"]["response"]
                    if "landing/checkin" in resp.get("url", ""):
                        checkin_reqs.append((m["params"]["requestId"],
                                             resp.get("status")))
                if m.get("id") == cid:
                    return m.get("result") or {}

        async def call(method, params=None):
            return (await call_raw(method, params)).get("result", {})

        async def ev(js):
            r = await call("Runtime.evaluate",
                           {"expression": js, "returnByValue": True})
            return json.loads(r.get("value") or "{}")

        async def cdp_click(vx, vy):
            """CDP 可信鼠标事件（坐标用视口 CSS 像素，不依赖 OS 前台）。"""
            await call("Input.dispatchMouseEvent",
                       {"type": "mouseMoved", "x": vx, "y": vy})
            await call("Input.dispatchMouseEvent",
                       {"type": "mousePressed", "x": vx, "y": vy,
                        "button": "left", "clickCount": 1})
            await call("Input.dispatchMouseEvent",
                       {"type": "mouseReleased", "x": vx, "y": vy,
                        "button": "left", "clickCount": 1})

        if not fg_ok:
            try:
                await call("Emulation.setFocusEmulationEnabled", {"enabled": True})
            except Exception:
                pass

        async def metrics():
            r = await call("Runtime.evaluate",
                           {"expression":
                            "JSON.stringify({sx: window.screenX,"
                            " sy: window.screenY,"
                            " ow: window.outerWidth, oh: window.outerHeight,"
                            " iw: window.innerWidth, ih: window.innerHeight,"
                            " dpr: window.devicePixelRatio})",
                            "returnByValue": True})
            v = r.get("value") if isinstance(r, dict) else r
            return json.loads(v or "{}")

        async def esc_close():
            """菜单卡住时按 Esc 收起, 避免影响后续任务输入。"""
            for typ in ("keyDown", "keyUp"):
                try:
                    await call("Input.dispatchKeyEvent", {
                        "type": typ, "key": "Escape", "code": "Escape",
                        "windowsVirtualKeyCode": 27,
                        "nativeVirtualKeyCode": 27})
                except Exception:
                    pass

        await call("Network.enable")

        # 1) 先查页面是否已有「立即签到」按钮; 没有再点头像展开菜单
        btn = await ev(_JS_BTN)
        if not btn.get("found"):
            m = await metrics()
            prof = await ev(_JS_PROFILE)
            px_css, py_css = ((prof["x"], prof["y"]) if prof.get("found")
                              else (124, 843))
            if fg_ok:
                _win_click(*_phys(m, px_css, py_css))
            else:
                await cdp_click(px_css, py_css)
            await asyncio.sleep(2)
            btn = await ev(_JS_BTN)
        if not btn.get("found"):
            chk0 = await ev(_JS_STATE)
            if chk0.get("has_already"):
                await esc_close()
                return {"ok": True, "already": True, "via": "ui_already"}
            await esc_close()
            return {"ok": False, "err": "btn_absent(可能已签)"}

        toast = []

        async def drain(seconds: float = 3.5):
            """等一会儿, 把这段时间里的签到请求/响应记下来(0.3s 内无消息即收尾);
            顺路采一次应用的结果提示(点击后约 0.8s 出现, 几秒后消失)。"""
            await asyncio.sleep(1.4)
            try:
                for t in (await ev(_JS_TOAST)) or []:
                    if t not in toast:
                        toast.append(str(t))
            except Exception:
                pass
            await asyncio.sleep(max(0.0, seconds - 1.4))
            try:
                while True:
                    m2 = json.loads(await asyncio.wait_for(ws.recv(), timeout=0.3))
                    if m2.get("method") == "Network.requestWillBeSent":
                        if "landing/checkin" in (m2["params"].get("request", {})
                                                 .get("url", "")):
                            checkin_sent.append(m2["params"].get("requestId"))
                    if m2.get("method") == "Network.responseReceived":
                        resp = m2["params"]["response"]
                        if "landing/checkin" in resp.get("url", ""):
                            checkin_reqs.append((m2["params"]["requestId"],
                                                 resp.get("status")))
            except asyncio.TimeoutError:
                pass

        # 2) 点击顺序(2026-12-12 修正): **先用真实鼠标点击** —— 与用户手动点击
        #    同一条事件链, App 会用自己的新 a_bogus 发请求。此前优先调 React
        #    onClick(合成事件), 服务端仍按旧签名 710010702 拒绝; 而同一时刻用户
        #    手动点击可以成功。只有真点击没发出 checkin 请求时, 才退回合成点击。
        #    2026-12-13: 每次点击前校验前台与遮挡; 没发出请求且按钮还在, 就
        #    重新量坐标再点, 最多 3 次(首次点击偶尔被窗口激活吞掉)。
        click_via = "win32_click" if fg_ok else "cdp_click"
        attempts = 0
        for attempts in range(1, 4):
            btn = await ev(_JS_BTN)
            if not btn.get("found"):
                break
            m = await metrics()
            px, py = _phys(m, btn["x"], btn["y"])
            ok, why = _fg_ready(hwnd, px, py)
            if ok:
                _win_click(*_phys(m, btn["x"], btn["y"]))
                click_via = "win32_click"
            else:
                # 不抢前台/被遮挡：CDP 可信点击（App 自己的事件链会生成新签名）
                await cdp_click(btn["x"], btn["y"])
                click_via = ("cdp_click_fg_failed" if why == "fg_failed"
                             else "cdp_click_occluded")
            await drain()
            if checkin_sent or checkin_reqs:
                break
            chk = await ev(_JS_STATE)
            if chk.get("btn_gone") or chk.get("has_already"):
                break

        if not checkin_sent and not checkin_reqs:
            # 真点击没触发请求: 按钮可能被遮住/坐标偏移, 退回合成点击(有总比没有好)
            clk = await ev(_JS_REACT_CLICK)
            click_via = "react_onclick_after_win32" if clk.get("clicked") else \
                "win32_only"
            if clk.get("clicked"):
                await drain()

        chk = await ev(_JS_STATE)
        # 解析服务端真实响应体, 绝不把 code!=0 (如 710010702 系统错误) 当成成功
        server_code = None
        server_msg = ""
        server_data = None
        if checkin_reqs:
            rid, _st = checkin_reqs[-1]
            try:
                body_res = await call_raw("Network.getResponseBody", {"requestId": rid})
                raw_body = body_res.get("body") or ""
                j = json.loads(raw_body) if raw_body else {}
                server_code = j.get("code")
                server_msg = str(j.get("msg") or j.get("message") or "")
                server_data = j.get("data") if isinstance(j.get("data"), dict) else None
            except Exception:
                pass

        verdict = _verdict(server_code, server_msg, chk.get("has_already"),
                           chk.get("btn_gone"))
        # 2026-12-29: 带出 App 自己的签到响应字段（reward/streak/idempotent），
        # 不再只凭 has_already 推断；code=0 但 checked_in=false 仍判失败。
        if verdict.get("ok") and isinstance(server_data, dict):
            if server_data.get("checked_in") is False:
                verdict = {"ok": False, "err": "not_checked", "code": 0}
            else:
                if server_data.get("idempotent") is True:
                    verdict["already"] = True
                if server_data.get("checkin_date"):
                    verdict["date"] = server_data.get("checkin_date")
                for key in ("continuous_days", "reward_amount"):
                    try:
                        val = int(float(server_data.get(key) or 0))
                    except (TypeError, ValueError):
                        val = 0
                    if val > 0:
                        out_key = "streak" if key == "continuous_days" else "reward"
                        verdict[out_key] = val
                        if out_key == "reward":
                            verdict["credit"] = val
                if int(server_data.get("reward_status") or 0) == 4:
                    verdict["note"] = "已签到，但豆包这次没有发放签到奖励"
                    verdict["reward_failed"] = True
                if verdict.get("already") and not verdict.get("note"):
                    verdict["note"] = "今日已签到"
        verdict["via"] = "ui_click"
        verdict["click_via"] = click_via
        verdict["requests"] = len(checkin_sent)
        verdict["attempts"] = attempts
        if toast:
            verdict["toast"] = " / ".join(toast)[:80]
        if verdict.get("ok"):
            verdict["already"] = bool(verdict.get("already")
                                      or chk.get("has_already"))
        await esc_close()
        return verdict


def run(chat_url: str, process_image: str = "Doubao.exe",
        allow_foreground: bool = True) -> dict:
    import asyncio
    return asyncio.run(run_async(chat_url, process_image,
                                 allow_foreground=allow_foreground))
