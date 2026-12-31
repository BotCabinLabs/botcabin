# -*- coding: utf-8 -*-
"""qwenwork_gui_driver.py —— QwenWorkCN 已登录客户端的基础 GUI 驱动。

2026-12-11 实测可行路径：
  窗口坐标点击 composer → 剪贴板粘贴任务 → 点击发送
  → 轮询“任务已完成” → Ctrl+A/Ctrl+C 读聊天区文本 → 解析回复

不依赖 CDP / CLI 登录；使用已登录的客户端与 GUI 积分/模型。
只做基础文本任务；附件/技能/模型选择后续在同一窗口上扩展。
"""
from __future__ import annotations

import asyncio
import ctypes
import ctypes.wintypes as w
import functools
import http.client
import json
import re
import subprocess
import threading
import time
import urllib.parse
from pathlib import Path

# pywin32 是开发机上的便利库; 离线完整包只内置 websockets, 没有 pywin32。
# 打包运行时走 win32_compat(纯 ctypes, 覆盖本驱动用到的窗口/键鼠/剪贴板子集)。
try:
    import win32api
    import win32clipboard
    import win32con
    import win32gui
    import win32process
except ImportError:  # pragma: no cover - 取决于运行环境是否装了 pywin32
    from win32_compat import (win32api, win32clipboard, win32con, win32gui,
                              win32process)

try:
    from PIL import Image, ImageGrab
except Exception:  # Pillow 是可选依赖；无它时跳过芯片像素检测
    Image = None
    ImageGrab = None

import win_ocr
import result_judge

# Pillow 9.1+ 在 Image.Resampling 下, 旧版直接挂在 Image 上
_RESAMPLE = getattr(getattr(Image, "Resampling", Image), "LANCZOS", 1) if Image else 1

_u = ctypes.windll.user32
# 64 位下必须声明 HWND 参数类型: 不声明时 HWND_TOPMOST(-1) 按 32 位传递,
# SetWindowPos 直接失败(返回 0) —— 2026-12-14 实测, Trae 最大化挡住千问办公时
# 置前永远失败, 根因就在这里。
_u.SetWindowPos.argtypes = [w.HWND, w.HWND, ctypes.c_int, ctypes.c_int,
                            ctypes.c_int, ctypes.c_int, ctypes.c_uint]
_u.SetWindowPos.restype = w.BOOL


_GWL_EXSTYLE = -20
_WS_EX_TOPMOST = 0x00000008
_SWP_NOMOVE_NOSIZE_NOACTIVATE = 0x0001 | 0x0002 | 0x0010


def _clear_topmost(hwnd: int) -> None:
    """只撤销遗留的 TOPMOST；驱动自身不再把窗口设为置顶。"""
    try:
        ex = _u.GetWindowLongW(int(hwnd), _GWL_EXSTYLE)
        if ex & _WS_EX_TOPMOST:
            _u.SetWindowPos(int(hwnd), -2, 0, 0, 0, 0,
                            _SWP_NOMOVE_NOSIZE_NOACTIVATE)
    except Exception:
        pass


def _is_topmost(hwnd: int) -> bool:
    try:
        return bool(_u.GetWindowLongW(int(hwnd), _GWL_EXSTYLE) & _WS_EX_TOPMOST)
    except Exception:
        return False


# ---------------- Electron CDP 免焦点路径（端口固定 127.0.0.1:9228） ----------------
_QW_CDP_HOST = "127.0.0.1"
_QW_CDP_PORT = 9228


def _cdp_page_ws() -> str | None:
    """读取本机 QwenWork DevTools 页面 websocket；不可用返回 None。"""
    try:
        conn = http.client.HTTPConnection(_QW_CDP_HOST, _QW_CDP_PORT, timeout=2.0)
        try:
            conn.request("GET", "/json/list", headers={"Accept": "application/json"})
            resp = conn.getresponse()
            if resp.status != 200:
                return None
            raw = resp.read(2 * 1024 * 1024)
        finally:
            conn.close()
        pages = json.loads(raw.decode("utf-8", "replace"))
        if not isinstance(pages, list):
            return None
        for p in pages:
            if not isinstance(p, dict) or p.get("type") != "page":
                continue
            u = str(p.get("webSocketDebuggerUrl") or "")
            pr = urllib.parse.urlparse(u)
            if (pr.scheme == "ws" and pr.hostname == _QW_CDP_HOST
                    and pr.port == _QW_CDP_PORT):
                return u
    except Exception:
        return None
    return None


def cdp_available() -> bool:
    return _cdp_page_ws() is not None


async def _cdp_call_async(method: str, params: dict | None = None):
    import websockets
    url = _cdp_page_ws()
    if not url:
        raise QwenWorkGuiError("QwenWork CDP 不可用")
    async with websockets.connect(url, open_timeout=5,
                                  max_size=20 * 1024 * 1024) as ws:
        # 2026-12-20: 后台被遮挡时页面 visibilityState=hidden，首单发送后
        # 聊天区/编辑器不重绘 → 误报「聊天区未出现提示词」并落入 GUI 抢焦点。
        # 每条连接先做 CDP 焦点模拟隐藏页可见(不改 OS 前台/置顶)。
        try:
            await ws.send(json.dumps({
                "id": 0, "method": "Emulation.setFocusEmulationEnabled",
                "params": {"enabled": True}}))
            while True:
                _m0 = json.loads(await asyncio.wait_for(ws.recv(), timeout=5))
                if _m0.get("id") == 0:
                    break
        except Exception:
            pass
        await ws.send(json.dumps({"id": 1, "method": method,
                                  "params": params or {}}))
        while True:
            m = json.loads(await asyncio.wait_for(ws.recv(), timeout=15))
            if m.get("id") == 1:
                if m.get("error"):
                    raise QwenWorkGuiError(
                        "QwenWork CDP 调用失败: %s" % str(m["error"])[:160])
                return m.get("result") or {}


def _cdp_call(method: str, params: dict | None = None):
    return asyncio.run(_cdp_call_async(method, params))


def _cdp_eval(expr: str):
    res = _cdp_call("Runtime.evaluate", {
        "expression": expr, "returnByValue": True, "awaitPromise": True})
    r = res.get("result") or {}
    if r.get("subtype") == "error":
        raise QwenWorkGuiError(
            "QwenWork CDP JS 异常: %s" % str(r.get("description") or "")[:160])
    return r.get("value")


_CDP_CHAT_TEXT_JS = r"""
(() => {
  const surf = document.querySelector('.typography-chat-surface');
  if (!surf) return '';
  // 消息滚动容器即使在短对话不产生滚动条也带 overflow-y-auto；必须按类名选，
  // 不能按 scrollHeight>clientHeight，否则短对话会退到 surf 把输入框占位符也读进来。
  const divs = [...surf.querySelectorAll('div')].filter(e => {
    const r = e.getBoundingClientRect();
    const cls = (e.className || '').toString();
    return r.height > 100 && r.width > 200 && cls.includes('overflow-y-auto');
  });
  let box = surf;
  if (divs.length) {
    divs.sort((a, b) => {
      const ra = a.getBoundingClientRect(), rb = b.getBoundingClientRect();
      return rb.width * rb.height - ra.width * ra.height;
    });
    box = divs[0];
  }
  return box.innerText || '';
})()
"""

_CDP_EDITOR_JS = (
    "(() => { const e = document.querySelector("
    "'[contenteditable=\"true\"][role=\"textbox\"]') || "
    "document.querySelector('[contenteditable=\"true\"]'); "
    "return e ? 'yes' : ''; })()"
)

_CDP_EDITOR_TEXT_JS = r"""
(() => {
  const e = document.querySelector('[contenteditable="true"][role="textbox"]')
        || document.querySelector('[contenteditable="true"]');
  return e ? (e.innerText || '') : '';
})()
"""

_CDP_EDITOR_RECT_JS = r"""
(() => {
  const e = document.querySelector('[contenteditable="true"][role="textbox"]')
        || document.querySelector('[contenteditable="true"]');
  if (!e) return '';
  const r = e.getBoundingClientRect();
  return JSON.stringify({x: Math.round(r.x + r.width / 2),
                         y: Math.round(r.y + r.height / 2)});
})()
"""

_CDP_COMPOSER_TEXT_JS = r"""
(() => {
  const e = document.querySelector('[contenteditable="true"][role="textbox"]')
        || document.querySelector('[contenteditable="true"]');
  if (!e) return '';
  let p = e;
  while (p) {
    const cls = (p.className || '').toString();
    if (cls.includes('composer')) return p.innerText || '';
    p = p.parentElement;
  }
  return (e.parentElement && e.parentElement.innerText) || '';
})()
"""

_CDP_CLICK_NEW_TASK_JS = r"""
(() => {
  const vis = e => e.offsetParent !== null;
  // 2026-12-29 QwenWork 2.7.1: 页面同时有左上角 24px 图标(aria-label=新任务)
  // 与侧栏「新任务」按钮(约 262x36, y≈62)；旧实现选最小按钮且用 .click()，
  // 会点到图标并切回旧任务，_cdp_new_task 永远失败。这里只取侧栏主按钮，
  // 返回坐标由 Python 用 CDP 真鼠标事件点击。
  const cand = [...document.querySelectorAll('button,[role=button]')].filter(e => {
    if (!vis(e)) return false;
    const r = e.getBoundingClientRect();
    if (r.x > 350 || r.y > 200 || r.width < 100 || r.width > 400
        || r.height < 24 || r.height > 60) return false;
    const t = (e.innerText || '').trim();
    return (e.getAttribute('aria-label') || '') === '新任务' || t === '新任务';
  });
  if (!cand.length) return '';
  cand.sort((a, b) => a.getBoundingClientRect().y - b.getBoundingClientRect().y);
  const r = cand[0].getBoundingClientRect();
  return JSON.stringify({x: Math.round(r.x + r.width / 2),
                         y: Math.round(r.y + r.height / 2)});
})()
"""

_CDP_FOCUS_SELECT_JS = r"""
(() => {
  const e = document.querySelector('[contenteditable="true"][role="textbox"]')
        || document.querySelector('[contenteditable="true"]');
  if (!e) return 'none';
  e.focus();
  const r = document.createRange();
  r.selectNodeContents(e);
  const s = window.getSelection();
  s.removeAllRanges();
  s.addRange(r);
  return 'ok';
})()
"""

_CDP_CLICK_SEND_JS = r"""
(() => {
  const vis = e => e.offsetParent !== null;
  const b = [...document.querySelectorAll('button')].find(e => {
    if (!vis(e)) return false;
    const a = (e.getAttribute('aria-label') || '') + ' ' + (e.innerText || '');
    return /发送消息|发送/.test(a) && !e.disabled;
  });
  if (!b) return 'not-found';
  b.click();
  return 'clicked';
})()
"""

_CDP_BOTTOM_BTNS_JS = r"""
(() => {
  const vis = e => e.offsetParent !== null;
  return JSON.stringify([...document.querySelectorAll('button')].filter(e => {
    if (!vis(e)) return false;
    const r = e.getBoundingClientRect();
    // 排除侧栏任务列表（x<350）：新任务首页 composer 在垂直中部，不能只看 y
    return r.width > 0 && r.height > 0 && r.x > 350;
  }).map(e => ({t: (e.innerText || '').trim(),
                a: (e.getAttribute('aria-label') || '').trim()})));
})()
"""


def _cdp_read_chat() -> str:
    v = _cdp_eval(_CDP_CHAT_TEXT_JS)
    return v if isinstance(v, str) else ""


def _cdp_new_task() -> bool:
    raw = _cdp_eval(_CDP_CLICK_NEW_TASK_JS)
    try:
        pt = json.loads(raw) if raw else {}
    except Exception:
        pt = {}
    if not pt.get("x"):
        return False
    _cdp_mouse_click(pt["x"], pt["y"])
    for _ in range(10):
        time.sleep(0.6)
        try:
            txt = _cdp_read_chat().strip()
            ed = _cdp_eval(_CDP_EDITOR_JS)
        except Exception:
            continue
        if not txt and ed:
            return True
    return False


def _cdp_model_ok(model: str | None) -> bool:
    if not model:
        return True
    want = _normalize_model(model)
    try:
        raw = _cdp_eval(_CDP_BOTTOM_BTNS_JS)
        btns = json.loads(raw or "[]")
    except Exception:
        return False
    for b in btns if isinstance(btns, list) else []:
        for key in (str(b.get("a") or ""), str(b.get("t") or "")):
            if key and _chip_has(key, want):
                return True
    return False


_CDP_MODEL_CHIP_JS_TMPL = r"""
(() => {
  const names = __NAMES__;
  const norm = s => String(s || '').toLowerCase().replace(/[^a-z0-9\u4e00-\u9fff]+/g, '');
  const wanted = new Set(names.map(norm));
  const vis = e => e.offsetParent !== null;
  const b = [...document.querySelectorAll('button')].filter(e => {
    if (!vis(e)) return false;
    const r = e.getBoundingClientRect();
    return r.x > 350 && r.width > 0 && r.height > 0;
  }).find(e => {
    const t = (e.innerText || '').trim();
    const a = (e.getAttribute('aria-label') || '').trim();
    return wanted.has(norm(t)) || wanted.has(norm(a));
  });
  if (!b) return '';
  const r = b.getBoundingClientRect();
  return JSON.stringify({x: Math.round(r.x + r.width / 2),
                         y: Math.round(r.y + r.height / 2),
                         cur: (b.innerText || '').trim()});
})()
"""

_CDP_MENU_ITEMS_JS = r"""
(() => {
  const vis = e => e.offsetParent !== null;
  const out = [...document.querySelectorAll('[role=menuitem]')].filter(vis)
    .map(e => {
      const r = e.getBoundingClientRect();
      const x = Math.round(r.x + r.width / 2);
      const y = Math.round(r.y + r.height / 2);
      const at = document.elementFromPoint(x, y);
      return {t: (e.innerText || '').trim().replace(/\s+/g, ' '),
              x, y,
              ok: !!(at && (e === at || e.contains(at)))};
    }).filter(x => x.t);
  return JSON.stringify(out);
})()
"""

# 2026-12-23 实测: QwenWork 2.7.1 的模型菜单是滚动列表，顶部/底部只露出一半
# 的行 center 落在裁剪区外，按原坐标点会点到菜单容器甚至页面空白（模型一直
# 停在「标准」）。先 scrollIntoView 把目标行滚到可视区中间，再确认 hit-test
# 确实命中该行后才点击。
_CDP_SCROLL_MODEL_JS = r"""
((name) => {
  const norm = s => String(s || '').toLowerCase().replace(/[^a-z0-9\u4e00-\u9fff]+/g, '');
  const want = norm(name);
  const vis = e => e.offsetParent !== null;
  const el = [...document.querySelectorAll('[role=menuitem]')].filter(vis).find(e => {
    const t = (e.innerText || '').trim().replace(/\s+/g, ' ');
    return norm(t).startsWith(want);
  });
  if (!el) return '';
  el.scrollIntoView({block: 'center'});
  return 'scrolled';
})(__NAME__)
"""
_CDP_MODEL_ITEM_JS = r"""
((name) => {
  const norm = s => String(s || '').toLowerCase().replace(/[^a-z0-9\u4e00-\u9fff]+/g, '');
  const want = norm(name);
  const vis = e => e.offsetParent !== null;
  const el = [...document.querySelectorAll('[role=menuitem]')].filter(vis).find(e => {
    const t = (e.innerText || '').trim().replace(/\s+/g, ' ');
    return norm(t).startsWith(want);
  });
  if (!el) return '';
  const r = el.getBoundingClientRect();
  const x = Math.round(r.x + r.width / 2);
  const y = Math.round(r.y + r.height / 2);
  const at = document.elementFromPoint(x, y);
  return JSON.stringify({x, y,
    ok: !!(at && (el === at || el.contains(at))),
    t: (el.innerText || '').trim().replace(/\s+/g, ' ').slice(0, 80)});
})(__NAME__)
"""


def _cdp_mouse_click(x: int, y: int) -> None:
    for typ in ("mousePressed", "mouseReleased"):
        _cdp_call("Input.dispatchMouseEvent", {
            "type": typ, "x": int(x), "y": int(y),
            "button": "left", "clickCount": 1})
        time.sleep(0.08)


def _cdp_key(key: str, vk: int) -> None:
    for typ in ("keyDown", "keyUp"):
        _cdp_call("Input.dispatchKeyEvent", {
            "type": typ, "key": key, "code": key,
            "windowsVirtualKeyCode": int(vk), "nativeVirtualKeyCode": int(vk)})
        time.sleep(0.05)


def _cdp_select_model(name: str) -> str:
    """CDP 打开模型菜单并按名字点选（不抢 OS 焦点）。"""
    want = _normalize_model(name)
    if want not in _MODEL_INDEX:
        raise QwenWorkGuiError(
            "GUI 模型菜单无此模型(CDP): %s" % str(name)[:40])
    if _cdp_model_ok(want):
        return "already:" + want
    _cdp_escape_menu()
    time.sleep(0.2)
    raw = _cdp_eval(_CDP_MODEL_CHIP_JS_TMPL.replace(
        "__NAMES__", json.dumps(_GUI_MODELS, ensure_ascii=False)))
    if not raw:
        raise QwenWorkGuiError("找不到千问办公模型芯片(CDP)")
    p = json.loads(raw)
    _cdp_mouse_click(p["x"], p["y"])
    name_js = json.dumps(want, ensure_ascii=False)
    hit = None
    for attempt in range(8):
        time.sleep(0.45)
        if attempt in (0, 2, 4):
            try:
                _cdp_eval(_CDP_SCROLL_MODEL_JS.replace("__NAME__", name_js))
            except Exception:
                pass
            time.sleep(0.4)
        try:
            raw_hit = _cdp_eval(_CDP_MODEL_ITEM_JS.replace("__NAME__", name_js))
            it = json.loads(raw_hit) if raw_hit else None
        except Exception:
            it = None
        if it and it.get("ok"):
            hit = it
            break
        if not it:
            # 菜单可能被残留浮层/动画收掉，重新点芯片打开后再滚一次
            _cdp_escape_menu()
            time.sleep(0.2)
            _cdp_mouse_click(p["x"], p["y"])
    if not hit:
        _cdp_escape_menu()
        raise RuntimeError("模型下拉里没有匹配 %s(CDP)" % want)
    _cdp_mouse_click(hit["x"], hit["y"])
    time.sleep(0.6)
    try:
        _cdp_key("Escape", 27)  # 收起可能残留的菜单
    except Exception:
        pass
    for _ in range(8):
        time.sleep(0.3)
        if _cdp_model_ok(want):
            return "verified:" + want
    raise RuntimeError("模型切换未验证: 芯片仍不是 %s(CDP)" % want)


# QwenWork 2.7.1 起，指定模型行悬浮会展开「思考强度」子菜单（低/自动/高）。
# 芯片只显示模型名，档位要从子菜单的 aria-checked 回读。
_QWEN_EFFORT_ZH = {"low": "低", "auto": "自动", "high": "高"}
_QWEN_EFFORT_EN = {v: k for k, v in _QWEN_EFFORT_ZH.items()}
_QWEN_EFFORT_MODELS_NO_CTRL = ("标准", "高级", "Ling-3.1-Flash")

_CDP_SUBMENU_JS = r"""
(() => {
  const menus = [...document.querySelectorAll('[role=menu]')];
  const sub = menus.find(m => m.querySelector('[role=group][aria-label="思考强度"]'));
  if (!sub) return '';
  const g = sub.querySelector('[role=group][aria-label="思考强度"]');
  const opts = [...g.querySelectorAll('[role=menuitemradio]')].map(e => {
    const r = e.getBoundingClientRect();
    const x = Math.round(r.x + r.width / 2);
    const y = Math.round(r.y + r.height / 2);
    const at = document.elementFromPoint(x, y);
    return {t: (e.innerText || '').trim(),
            x, y,
            checked: e.getAttribute('aria-checked') === 'true',
            ok: !!(at && (e === at || e.contains(at)))};
  });
  return JSON.stringify({title: sub.getAttribute('aria-label') || '', opts});
})()
"""


def _cdp_current_model() -> str:
    try:
        btns = json.loads(_cdp_eval(_CDP_BOTTOM_BTNS_JS) or "[]")
    except Exception:
        return ""
    for b in btns if isinstance(btns, list) else []:
        for key in (str(b.get("t") or ""), str(b.get("a") or "")):
            if not key:
                continue
            for m in _GUI_MODELS:
                if _chip_has(key, m):
                    return m
    return ""


def _cdp_open_model_submenu(model: str) -> dict:
    """打开模型菜单并把 model 行 hover 出思考强度子菜单。"""
    want = _normalize_model(model)
    _cdp_escape_menu()
    time.sleep(0.2)
    raw = _cdp_eval(_CDP_MODEL_CHIP_JS_TMPL.replace(
        "__NAMES__", json.dumps(_GUI_MODELS, ensure_ascii=False)))
    if not raw:
        raise QwenWorkGuiError("找不到千问办公模型芯片(CDP)")
    chip = json.loads(raw)
    _cdp_mouse_click(chip["x"], chip["y"])
    name_js = json.dumps(want, ensure_ascii=False)
    it = None
    try:
        for attempt in range(6):
            time.sleep(0.45)
            if attempt in (0, 2, 4):
                try:
                    _cdp_eval(_CDP_SCROLL_MODEL_JS.replace("__NAME__", name_js))
                except Exception:
                    pass
                time.sleep(0.4)
            raw_hit = _cdp_eval(_CDP_MODEL_ITEM_JS.replace("__NAME__", name_js))
            cand = json.loads(raw_hit) if raw_hit else None
            if cand and cand.get("ok"):
                it = cand
                break
            if attempt == 3:
                _cdp_mouse_click(chip["x"], chip["y"])
        if not it:
            raise RuntimeError("模型菜单里没有可点击的 %s(CDP)" % want)
        _cdp_call("Input.dispatchMouseEvent", {
            "type": "mouseMoved", "x": int(it["x"]), "y": int(it["y"]),
            "button": "none"})
        for _ in range(8):
            time.sleep(0.35)
            raw_sub = _cdp_eval(_CDP_SUBMENU_JS)
            if raw_sub:
                sub = json.loads(raw_sub)
                if sub.get("opts"):
                    return sub
        raise RuntimeError("模型 %s 没有思考强度子菜单(CDP)" % want)
    except Exception:
        try:
            _cdp_key("Escape", 27)
        except Exception:
            pass
        try:
            _cdp_key("Escape", 27)
        except Exception:
            pass
        raise


def _cdp_escape_menu() -> None:
    try:
        _cdp_key("Escape", 27)
        time.sleep(0.18)
        _cdp_key("Escape", 27)
    except Exception:
        pass


def _cdp_pick_submenu_option(model: str, zh: str) -> dict:
    # 每次尝试都重新打开/回读；未命中就再点一次（动画中偶发首次点击未生效）
    for attempt in range(5):
        if attempt:
            time.sleep(0.35)
        sub = _cdp_open_model_submenu(model)
        opt = None
        for o in sub.get("opts") or []:
            if str(o.get("t") or "").strip() == zh:
                opt = o
                break
        if not opt:
            raise RuntimeError("模型 %s 的思考强度菜单没有「%s」" % (model, zh))
        if opt.get("checked"):
            _cdp_escape_menu()
            return {"already": attempt == 0, "t": zh}
        if not opt.get("ok"):
            _cdp_escape_menu()
            if attempt == 4:
                raise RuntimeError("模型 %s 的思考强度选项不可点击(CDP)" % model)
            continue
        _cdp_mouse_click(opt["x"], opt["y"])
        time.sleep(0.65)
        _cdp_escape_menu()
    raise RuntimeError("思考强度切换未验证: %s 仍不是 %s(CDP)" % (model, zh))


def select_thinking_level(level: str, model: str | None = None) -> dict:
    """切 QwenWork 2.7.1 模型的思考强度（low/auto/high 或 低/自动/高）。"""
    raw = str(level or "").strip()
    en = raw.lower() if raw.lower() in _QWEN_EFFORT_ZH else None
    if en is None:
        en = _QWEN_EFFORT_EN.get(raw)
    if en is None:
        raise RuntimeError("千问办公不认识的思考强度: %s" % level)
    zh = _QWEN_EFFORT_ZH[en]
    model = _normalize_model(model) if model else _cdp_current_model()
    if not model:
        raise QwenWorkGuiError("读不到千问办公当前模型芯片(CDP)")
    if model not in _MODEL_INDEX:
        raise QwenWorkGuiError("GUI 模型菜单无此模型(CDP): %s" % model)
    if model in _QWEN_EFFORT_MODELS_NO_CTRL:
        raise RuntimeError("模型 %s 没有思考强度控件" % model)
    if not _cdp_model_ok(model):
        _cdp_select_model(model)
        time.sleep(0.4)
    r = _cdp_pick_submenu_option(model, zh)
    return {"model": model,
            "thinking": {"current": zh, "level": en,
                         "changed": True, "verified": True,
                         "already": bool(r.get("already"))}}


def product_params(model: str | None = None) -> dict:
    """读 QwenWork 当前模型与思考强度（CDP；只读，不发送任务）。"""
    if not cdp_available():
        ensure_qwenwork()
    cur = _cdp_current_model() or ""
    target = _normalize_model(model) if model else cur
    levels = [] if (not target or target in _QWEN_EFFORT_MODELS_NO_CTRL) \
        else ["低", "自动", "高"]
    cur_level = None
    if levels and target in _MODEL_INDEX:
        try:
            sub = _cdp_open_model_submenu(target)
            for o in sub.get("opts") or []:
                if o.get("checked"):
                    cur_level = str(o.get("t") or "").strip() or None
        finally:
            try:
                _cdp_key("Escape", 27)
                time.sleep(0.15)
                _cdp_key("Escape", 27)
            except Exception:
                pass
    return {"model": target or cur, "chip": cur,
            "context": {"supported": False},
            "thinking": {"supported": bool(levels), "current": cur_level,
                         "levels": levels},
            "max": {"supported": False}}


def _cdp_attach_files(paths: list[str]) -> None:
    """用 CDP 拖拽把本机文件放进 composer（不打开原生对话框、不抢焦点）。"""
    import action_guard
    for p in paths:
        pth = Path(str(p)).resolve()
        if not pth.is_file():
            raise QwenWorkGuiError("附件不存在: %s" % str(pth)[:120])
        raw = _cdp_eval(_CDP_EDITOR_RECT_JS)
        if not raw:
            raise QwenWorkGuiError("附件没有出现在输入框(CDP 未找到输入区)")
        pt = json.loads(raw)
        data = {
            "items": [{"mimeType": "text/plain", "data": pth.name}],
            "files": [str(pth)],
            "dragOperationsMask": 1,
        }
        for typ in ("dragEnter", "dragOver", "drop"):
            _cdp_call("Input.dispatchDragEvent", {
                "type": typ, "x": int(pt["x"]), "y": int(pt["y"]),
                "data": data})
            time.sleep(0.12)
        needle = action_guard.attachment_needle(str(pth))
        seen = False
        for _ in range(12):
            time.sleep(0.35)
            txt = re.sub(r"\s+", "", str(_cdp_eval(_CDP_COMPOSER_TEXT_JS) or ""))
            if needle and needle in txt:
                seen = True
                break
        if not seen:
            raise QwenWorkGuiError("附件没有出现在输入框(CDP 回显校验失败)")
        time.sleep(0.35)
    time.sleep(1.0)


def _cdp_send_prompt(prompt: str, pre_chat: str = "") -> bool:
    """通过 CDP 向当前对话输入并发送（不抢 OS 焦点、不选中可见文本）。"""
    if not (prompt or "").strip():
        raise QwenWorkGuiError("prompt 不能为空")
    pre_norm = (pre_chat or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    focus = "none"
    for _ in range(12):
        focus = _cdp_eval(_CDP_FOCUS_SELECT_JS)
        if focus == "ok":
            break
        time.sleep(0.35)
    if focus != "ok":
        raise QwenWorkGuiError("发送未生效：未找到千问办公输入框(CDP)")
    # 优先用 CDP 原生插入（产生可信 input 事件），失败再退回 execCommand
    try:
        _cdp_call("Input.insertText", {"text": prompt})
    except Exception:
        pass
    time.sleep(0.18)
    ed_text = str(_cdp_eval(_CDP_EDITOR_TEXT_JS) or "")
    if not _prompt_in_input(ed_text, prompt):
        _cdp_eval(
            "(() => { const e = document.querySelector("
            "'[contenteditable=\"true\"][role=\"textbox\"]') || "
            "document.querySelector('[contenteditable=\"true\"]'); "
            "if (!e) return 'none'; e.focus(); "
            "document.execCommand('selectAll', false, null); "
            "document.execCommand('insertText', false, %s); "
            "return 'ok'; })()" % json.dumps(prompt, ensure_ascii=False))
        time.sleep(0.18)
        ed_text = str(_cdp_eval(_CDP_EDITOR_TEXT_JS) or "")
    if not _prompt_in_input(ed_text, prompt):
        raise QwenWorkGuiError(
            "输入框回显校验失败：提示词未落入输入框(CDP，读到 %d 字)" % len(ed_text))

    def _sent() -> bool:
        try:
            chat = _cdp_read_chat().replace("\r\n", "\n").replace("\r", "\n")
        except Exception:
            return False
        return _find_prompt_anchor(chat, prompt, pre_chat=pre_norm) >= 0

    _cdp_eval(_CDP_CLICK_SEND_JS)
    for _ in range(12):
        time.sleep(0.5)
        if _sent():
            return True
    # 兜底：向页面派发 Enter（CDP 输入事件不依赖前台窗口）
    try:
        for typ in ("keyDown", "keyUp"):
            _cdp_call("Input.dispatchKeyEvent", {
                "type": typ, "key": "Enter", "code": "Enter",
                "windowsVirtualKeyCode": 13, "nativeVirtualKeyCode": 13})
    except Exception:
        pass
    for _ in range(16):
        time.sleep(0.5)
        if _sent():
            return True
    raise QwenWorkGuiError("发送未生效：聊天区未出现本次提示词(CDP 发送后校验失败)")


def _set_topmost(hwnd: int, on: bool = False) -> bool:
    """兼容旧调用名：只允许撤销置顶，禁止再把 QwenWork 设成 TOPMOST。"""
    if on:
        _clear_topmost(hwnd)
        return False
    _clear_topmost(hwnd)
    return True


class QwenWorkGuiError(RuntimeError):
    pass


class QwenWorkGuiTimeout(QwenWorkGuiError):
    pass


def _pid_image(pid: int) -> str:
    try:
        h = win32api.OpenProcess(0x0400 | 0x0010, False, pid)
        try:
            return win32process.GetModuleFileNameEx(h, 0)
        finally:
            win32api.CloseHandle(h)
    except Exception:
        return ""


_MIN_W, _MIN_H = 800, 500


def _is_qwenwork_window(title: str, cls: str, size: tuple[int, int],
                        iconic: bool, image: str) -> bool:
    """纯判定(不碰 Win32, 可单测): 这个顶层窗口是不是 QwenWork 的主窗口。

    最小化的窗口 GetWindowRect 返回 160x28(位于 -32000,-32000), 按尺寸过滤会把它
    误当成小窗口丢掉, 于是客户端一最小化就报「未找到窗口」(2026-12-13 实测)。
    最小化时跳过尺寸判断 —— 后面 _focus() 本来就会把它恢复出来。
    """
    if cls != "Chrome_WidgetWin_1":
        return False
    w, h = size
    if not iconic and (w < _MIN_W or h < _MIN_H):
        return False
    by_title = bool(title) and ("QwenWork" in title or "千问" in title)
    return by_title or image.lower().endswith("qwenworkcn.exe")


def _find_window() -> int:
    found = []

    def cb(hwnd, _):
        if not win32gui.IsWindowVisible(hwnd):
            return True
        try:
            _tid, pid = win32process.GetWindowThreadProcessId(hwnd)
        except Exception:
            return True
        title = win32gui.GetWindowText(hwnd)
        cls = win32gui.GetClassName(hwnd)
        if cls != "Chrome_WidgetWin_1":
            return True
        iconic = bool(win32gui.IsIconic(hwnd))
        l, t, r, b = win32gui.GetWindowRect(hwnd)
        if _is_qwenwork_window(title, cls, (r - l, b - t), iconic, _pid_image(pid)):
            found.append(hwnd)
        return True

    win32gui.EnumWindows(cb, 0)
    if not found:
        raise QwenWorkGuiError("未找到 QwenWork 客户端窗口（是否已启动/登录？）")
    return found[-1]


def _rect(hwnd: int) -> tuple[int, int, int, int]:
    l, t, r, b = win32gui.GetWindowRect(hwnd)
    return l, t, r - l, b - t


def _focus(hwnd: int) -> None:
    """把窗口带到前台一次（仅显式操作开始时）；绝不置顶、不点标题栏硬抢。

    2026-12-19 用户反馈: 旧实现会在轮询/点击里反复 SetForegroundWindow，
    还通过 TOPMOST 抢到最上层且异常时不撤销，导致用户切到别的窗口后
    每 3 秒被抢回。现在仅温和激活一次；仍失败就安全让出交回调度器重试。
    """
    _clear_topmost(hwnd)
    if win32gui.GetForegroundWindow() == hwnd:
        return
    if win32gui.IsIconic(hwnd):
        try:
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
            time.sleep(0.35)
        except Exception:
            pass
    try:
        win32gui.BringWindowToTop(hwnd)
        win32gui.SetForegroundWindow(hwnd)
    except Exception:
        pass
    time.sleep(0.35)
    if win32gui.GetForegroundWindow() != hwnd:
        # 温和的线程输入挂接（不置顶/不按 Alt/不点标题栏）
        try:
            fg = win32gui.GetForegroundWindow()
            ft = win32process.GetWindowThreadProcessId(fg)[0] if fg else 0
            tt = win32process.GetWindowThreadProcessId(hwnd)[0]
            attached = bool(_u.AttachThreadInput(ft, tt, True)) \
                if ft and tt and ft != tt else False
            try:
                win32gui.SetForegroundWindow(hwnd)
                _u.SetFocus(hwnd)
            finally:
                if attached:
                    _u.AttachThreadInput(ft, tt, False)
        except Exception:
            pass
        time.sleep(0.35)
    if win32gui.GetForegroundWindow() != hwnd:
        raise QwenWorkGuiError(
            "检测到用户操作：QwenWork 不在前台；已安全让出，不抢焦点")
    _clear_topmost(hwnd)


def _window_pid(hwnd: int) -> int:
    return win32process.GetWindowThreadProcessId(hwnd)[1]


# 键鼠/剪贴板操作串行化(2026-12-12): 采集线程每 3 秒点一次聊天区做 Ctrl+A/Ctrl+C,
# 停止是从另一个线程发起的 —— 两个线程同时点界面、抢剪贴板时, 一方读到空文本
# 就会误判「任务没在生成」, 停止按钮永远点不下去。RLock: 操作之间会嵌套调用。
_gui_lock = threading.RLock()


def _gui(fn):
    @functools.wraps(fn)
    def _wrap(*a, **k):
        with _gui_lock:
            return fn(*a, **k)
    return _wrap


def _hit_test_is_qwenwork(hwnd: int) -> bool:
    """窗口中心上方实际命中的 root 窗口是否属于 QwenWork 进程。"""
    l, t, wd, ht = _rect(hwnd)
    return _point_is_qwenwork(hwnd, l + wd // 2, t + 16)


def _point_is_qwenwork(hwnd: int, x: int, y: int) -> bool:
    hit = _u.WindowFromPoint(w.POINT(int(x), int(y)))
    if not hit:
        return False
    root = _u.GetAncestor(hit, 2) or hit  # GA_ROOT
    return _window_pid(root) == _window_pid(hwnd)


def _assert_qwen_focus() -> int:
    """任何键盘/剪贴板输入前的硬检查；只校验前台归属，绝不主动抢焦点。"""
    hwnd = _find_window()
    _clear_topmost(hwnd)
    if win32gui.GetForegroundWindow() != hwnd:
        raise QwenWorkGuiError(
            "检测到用户操作：QwenWork 不在前台；已安全让出，不抢焦点")
    return hwnd


@_gui
def _click_point(hwnd: int, px: int, py: int) -> None:
    _clear_topmost(hwnd)
    if win32gui.GetForegroundWindow() != hwnd:
        raise QwenWorkGuiError(
            "检测到用户操作：QwenWork 不在前台；已中止鼠标操作，不抢焦点")
    if not _point_is_qwenwork(hwnd, px, py):
        raise QwenWorkGuiError(
            "检测到用户操作：QwenWork 点击点被其他窗口遮挡；已安全让出")
    win32api.SetCursorPos((int(px), int(py)))
    time.sleep(0.10)
    win32api.mouse_event(win32con.MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
    win32api.mouse_event(win32con.MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
    time.sleep(0.30)


def _click(hwnd: int, rx: float, ry: float) -> None:
    l, t, wd, ht = _rect(hwnd)
    _click_point(hwnd, int(l + wd * rx), int(t + ht * ry))


@_gui
def _paste(text: str) -> None:
    _assert_qwen_focus()
    win32clipboard.OpenClipboard()
    win32clipboard.EmptyClipboard()
    win32clipboard.SetClipboardData(win32clipboard.CF_UNICODETEXT, text)
    win32clipboard.CloseClipboard()
    time.sleep(0.15)
    for vk, up in ((0x11, False), (0x56, False), (0x56, True), (0x11, True)):
        win32api.keybd_event(vk, 0, 2 if up else 0, 0)
        time.sleep(0.04)
    time.sleep(0.45)


@_gui
def _copy_chat() -> str:
    hwnd = _find_window()
    _clear_topmost(hwnd)
    if win32gui.GetForegroundWindow() != hwnd:
        raise QwenWorkGuiError(
            "检测到用户操作：QwenWork 不在前台；已安全让出，不抢焦点")
    _click(hwnd, 0.53, 0.29)  # 聊天区
    _assert_qwen_focus()
    # 先清空剪贴板：如果当前页 Ctrl+A/C 没选中/没复制成功，不能读到上一任务的
    # 旧剪贴板内容（2026-12-19 实机：新任务第一次采集读到旧任务 XLSX-DONE）。
    try:
        win32clipboard.OpenClipboard()
        win32clipboard.EmptyClipboard()
        win32clipboard.CloseClipboard()
    except Exception:
        pass
    for vk, up in ((0x11, False), (0x41, False), (0x41, True),
                   (0x11, True), (0x11, False), (0x43, False),
                   (0x43, True), (0x11, True)):
        win32api.keybd_event(vk, 0, 2 if up else 0, 0)
        time.sleep(0.025)
    time.sleep(0.15)
    text = _read_clipboard()
    # 立刻折叠选区：Ctrl+A 只用于复制，不让任务文字一直保持全选高亮
    win32api.keybd_event(0x27, 0, 0, 0)  # VK_RIGHT
    win32api.keybd_event(0x27, 0, 2, 0)
    time.sleep(0.05)
    return text


def _read_clipboard() -> str:
    try:
        win32clipboard.OpenClipboard()
        data = win32clipboard.GetClipboardData(win32clipboard.CF_UNICODETEXT)
        win32clipboard.CloseClipboard()
        return data or ""
    except Exception:
        return ""


@_gui
def _copy_region(rx: float, ry: float) -> str:
    """点按页面区域后 Ctrl+A / Ctrl+C，读取可选中文本。"""
    hwnd = _find_window()
    _focus(hwnd)
    _click(hwnd, rx, ry)
    _assert_qwen_focus()
    for vk, up in ((0x11, False), (0x41, False), (0x41, True),
                   (0x11, True), (0x11, False), (0x43, False),
                   (0x43, True), (0x11, True)):
        win32api.keybd_event(vk, 0, 2 if up else 0, 0)
        time.sleep(0.04)
    time.sleep(0.45)
    return _read_clipboard()


@_gui
def quota() -> dict:
    """账户 → 积分余额 → 订阅与用量：复制页面文本并解析积分/套餐。"""
    hwnd = _find_window()
    _focus(hwnd)
    _dismiss_overlays()
    _click(hwnd, 0.53, 0.10)  # 关闭可能残留的菜单
    time.sleep(0.3)
    _click(hwnd, 0.026, 0.96)  # 头像
    time.sleep(0.9)
    _click(hwnd, 0.08, 0.60)  # 积分余额
    time.sleep(1.2)
    text = _copy_region(0.60, 0.25)
    _dismiss_overlays()
    if "订阅与用量" not in text and "我的积分" not in text:
        return {"ok": False, "error": "未能读取订阅与用量页面",
                "raw": text[-500:]}
    plan = re.search(r"套餐[:：]\s*([^\r\n]+)", text)
    credits = re.search(r"剩余可用\s*[\r\n]+\s*([\d.]+)", text)
    expires = re.search(r"下次到期[:：]\s*([^\r\n]+)", text)
    refresh = re.search(r"下次套餐积分刷新时间[:：]\s*([^\r\n]+)", text)
    buckets = []
    lines = [x.strip() for x in text.splitlines()]
    i = 0
    names = ("每月赠送积分", "赠送积分", "注册赠送积分", "每月订阅积分")
    while i < len(lines):
        if lines[i] in names:
            name = lines[i]
            remaining = None
            valid = ""
            for j in range(i + 1, min(i + 5, len(lines))):
                m = re.search(r"剩余\s*([\d.]+)", lines[j])
                if m:
                    remaining = float(m.group(1))
                m2 = re.search(r"有效期[:：]\s*(.+)", lines[j])
                if m2:
                    valid = m2.group(1).strip()
            if remaining is not None:
                buckets.append({"name": name, "remaining": remaining,
                                "validity": valid})
            i += 1
        else:
            i += 1
    return {
        "ok": True,
        "plan": plan.group(1).strip() if plan else "",
        "credits": float(credits.group(1)) if credits else None,
        "unit": "积分",
        "expires": expires.group(1).strip() if expires else "",
        "refresh_at": refresh.group(1).strip() if refresh else "",
        "buckets": buckets,
        "source": "gui_settings_subscription",
    }


_QWEN_PROGRESS_LINE_RE = re.compile(
    r"^(?:失败\s*)?(?:"
    r"(?:(?:运行了|编辑了|读取了|执行了)\s*\d+\s*"
    r"(?:条命令|个文件|个工具|个步骤)(?:[，,、；;\s]+|$))+"
    r"|工具调用已结束|思考已完成)$")


def _is_ui_progress_line(s: str) -> bool:
    s = (s or "").strip()
    if not s:
        return False
    if s.startswith(("正在准备", "正在理解需求", "正在理解", "正在思考",
                     "正在执行", "正在分析", "正在生成", "思考中",
                     "停止生成", "仍在思考中")):
        return True
    if re.match(r"^已用\s*\d+\s*秒$", s):
        return True
    return bool(_QWEN_PROGRESS_LINE_RE.match(s))


def _qwen_failed_ui() -> bool:
    """2.7.1 实机：任务失败后底部出现「失败」+「重试/重新生成」且无停止按钮。
    旧逻辑把它当仍在运行，一直等到超时；识别后应立即按失败返回。"""
    try:
        raw = _cdp_eval(_CDP_BOTTOM_BTNS_JS)
        btns = json.loads(raw or "[]")
    except Exception:
        return False
    if not isinstance(btns, list):
        return False
    labels = {str(b.get("t") or "").strip() for b in btns
              if isinstance(b, dict)}
    return ("失败" in labels
            and ("重新生成" in labels or "重试" in labels))


def _has_running_progress(text: str) -> bool:
    """2.7.1 实机：运行中会出现「运行了 N 条命令 / 编辑了 N 个文件 /
    工具调用已结束 / 思考已完成」等进度行；它们不是最终回复，也不能
    因为两秒内文本没变就提前判完成（否则后续需求会中途打断任务）。"""
    for line in (text or "").splitlines():
        s = line.strip()
        if not s:
            continue
        if any(m in s for m in _TRANSIENT) or _QWEN_PROGRESS_LINE_RE.match(s):
            return True
    return False


def _parse_reply(text: str, prompt: str) -> str:
    # 只去行尾空白: 代码块的 4 空格缩进必须保留(2026-12-12 实测 code 阶段
    # 缩进全丢, 就是这里 strip() 把行首空格吃掉了)。过滤判断统一用 strip 后的值。
    lines = [x.rstrip() for x in (text or "").splitlines()]
    idx = -1
    for i, x in enumerate(lines):
        s = x.strip()
        if re.match(r"^任务已完成", s) or re.match(r"^已完成\s*\d+", s):
            idx = i
    if idx >= 0:
        body = []
        for x in lines[idx + 1:]:
            s = x.strip()
            if not s:
                continue
            if s in ("复制", "分享", "点赞", "点踩", "重试", "更多操作"):
                continue
            # CDP 读取会包含下一轮已开始的进度行；它们不是本轮回复正文
            if _is_ui_progress_line(s):
                continue
            body.append(x)
        if body and prompt.strip() and body[0] == prompt.strip():
            body = body[1:]
        return "\n".join(body).strip()
    # 有些任务没有「任务已完成」行：以本次 prompt 为锚，取后面的非空内容
    p = (prompt or "").strip()
    if not p:
        return ""
    joined = "\n".join(lines)
    pos = joined.rfind(p)
    if pos >= 0:
        after = joined[pos + len(p):]
    else:
        # 2026-12-19 实机修正: 长提示词被 QwenWork 折叠成「显示全部」且无
        # 「任务已完成」行时，从本次 prompt 起点跳过折叠气泡尾部后再取回复正文。
        at = _find_prompt_anchor(joined, p)
        if at < 0:
            return ""
        seg = joined[at:]
        cut = -1
        for fold_kw in ("显示全部", "展开全部", "收起"):
            kpos = seg.rfind(fold_kw)
            if kpos >= 0:
                cut = max(cut, kpos + len(fold_kw))
        if cut < 0:
            # 兜底：找 prompt 可见行在 seg 中命中的最靠后位置
            for pl in [x.strip() for x in p.splitlines() if x.strip()]:
                probe = pl[:24] if len(pl) >= 24 else pl
                lpos = seg.rfind(probe)
                if lpos >= 0:
                    nl = seg.find("\n", lpos + len(probe))
                    if nl >= 0:
                        cut = max(cut, nl + 1)
        if cut < 0:
            return ""
        after = seg[cut:]
    body = []
    for x in after.splitlines():
        x = x.rstrip()
        s = x.strip()
        if not s:
            continue
        if re.match(r"^\d{1,2}:\d{2}$", s):
            continue
        if s in ("复制", "分享", "点赞", "点踩", "重试", "更多操作", "显示全部"):
            continue
        if _is_ui_progress_line(s):
            continue
        body.append(x)
    return "\n".join(body).strip()


def status() -> dict:
    hwnd = _find_window()
    l, t, wd, ht = _rect(hwnd)
    return {"ok": True, "hwnd": hwnd, "running": True,
            "visible": True, "rect": [l, t, wd, ht],
            # 最小化时 rect 是占位值(-32000,-32000,160,28), 如实标出来
            "minimized": bool(win32gui.IsIconic(hwnd))}


@_gui
def _dismiss_overlays() -> None:
    """ESC 关闭设置弹窗/下拉；不清空当前草稿。"""
    _assert_qwen_focus()
    for _ in range(2):
        win32api.keybd_event(0x1B, 0, 0, 0)
        win32api.keybd_event(0x1B, 0, 2, 0)
        time.sleep(0.25)


@_gui
def _ctrl_a_delete() -> None:
    _assert_qwen_focus()
    for vk, up in ((0x11, False), (0x41, False), (0x41, True),
                   (0x11, True), (0x2E, False), (0x2E, True)):
        win32api.keybd_event(vk, 0, 2 if up else 0, 0)
        time.sleep(0.04)


def _has_chip(hwnd: int) -> bool:
    """composer 左上是否还有附件/技能芯片（采样文件图标位置）。"""
    if ImageGrab is None:
        return False
    l, t, wd, ht = _rect(hwnd)
    x, y = int(l + wd * 0.364), int(t + ht * 0.519)
    try:
        r, g, b = ImageGrab.grab(bbox=(x, y, x + 1, y + 1)).getpixel((0, 0))[:3]
    except Exception:
        return False
    return not (r > 248 and g > 248 and b > 248)


def _find_chip_close_button(hwnd: int):
    """芯片右上角的黑色 X 圆点；返回绝对坐标或 None。"""
    if ImageGrab is None:
        return None
    l, t, wd, ht = _rect(hwnd)
    box = (l + int(wd * 0.33), t + int(ht * 0.465),
           l + int(wd * 0.67), t + int(ht * 0.525))
    try:
        im = ImageGrab.grab(bbox=box).convert("RGB")
    except Exception:
        return None
    xs, ys = [], []
    for yy in range(im.height):
        for xx in range(im.width):
            r, g, b = im.getpixel((xx, yy))
            if r < 90 and g < 90 and b < 90:
                xs.append(xx)
                ys.append(yy)
    if not xs:
        return None
    return (box[0] + sum(xs) // len(xs), box[1] + sum(ys) // len(ys))


@_gui
def _right_click(hwnd: int, rx: float, ry: float) -> None:
    l, t, wd, ht = _rect(hwnd)
    px, py = int(l + wd * rx), int(t + ht * ry)
    _clear_topmost(hwnd)
    if win32gui.GetForegroundWindow() != hwnd:
        raise QwenWorkGuiError(
            "检测到用户操作：QwenWork 不在前台；已中止鼠标操作，不抢焦点")
    if not _point_is_qwenwork(hwnd, px, py):
        raise QwenWorkGuiError("检测到用户操作：QwenWork 芯片位置被遮挡；已安全让出")
    win32api.SetCursorPos((px, py))
    time.sleep(0.12)
    win32api.mouse_event(win32con.MOUSEEVENTF_RIGHTDOWN, 0, 0, 0, 0)
    win32api.mouse_event(win32con.MOUSEEVENTF_RIGHTUP, 0, 0, 0, 0)
    time.sleep(0.3)


def clear_draft() -> None:
    """清空当前草稿文本与已挂附件/技能芯片。"""
    hwnd = _find_window()
    _focus(hwnd)
    for _ in range(6):
        if not _has_chip(hwnd):
            break
        _right_click(hwnd, 0.42, 0.52)
        pt = _find_chip_close_button(hwnd)
        if not pt:
            raise QwenWorkGuiError("检测到附件芯片，但未找到移除按钮")
        _click_point(hwnd, pt[0], pt[1])
        time.sleep(0.3)
    # 芯片清空后再清文本
    _click(hwnd, 0.53, 0.555)
    _ctrl_a_delete()
    _dismiss_overlays()


def new_task() -> None:
    hwnd = _find_window()
    _focus(hwnd)
    _dismiss_overlays()
    # 两次点击：第一次可能只关闭菜单/切换视图，第二次确保进入空白新任务
    _click(hwnd, 0.155, 0.094)
    time.sleep(1.0)
    _click(hwnd, 0.155, 0.094)
    time.sleep(1.0)
    clear_draft()


_GUI_MODELS = [
    "标准", "高级", "Qwen4-Max", "Qwen3.8-Max", "Qwen3.8-Flash",
    "Kimi-K3.2-Flash", "MiniMax-M4", "Step-5", "GLM-5.4",
    "Ling-3.1-Flash", "DeepSeek-V4.1-Flash", "DeepSeek-V4-Pro",
    "GLM-5.3", "GLM-5.3-Flash", "Kimi-K3.1-Pro", "MiniMax-M3.1-Flash",
]
_MODEL_INDEX = {m: i for i, m in enumerate(_GUI_MODELS)}
_ALIASES = {
    "MiniMax M4": "MiniMax-M4",
    "MiniMax-M4": "MiniMax-M4",
    "MiniMax M3.1 Flash": "MiniMax-M3.1-Flash",
    "Qwen 4 Max": "Qwen4-Max",
    "Qwen 3.8 Max": "Qwen3.8-Max",
    "Qwen 3.8 Flash": "Qwen3.8-Flash",
    "Kimi K3.2 Flash": "Kimi-K3.2-Flash",
    "DeepSeek V4.1 Flash": "DeepSeek-V4.1-Flash",
    "DeepSeek V4 Pro": "DeepSeek-V4-Pro",
    "Deepseek-V4-Pro": "DeepSeek-V4-Pro",
}


def _normalize_model(name: str) -> str:
    n = (name or "").strip()
    return _ALIASES.get(n, n)


def _key(vk: int) -> None:
    _assert_qwen_focus()
    win32api.keybd_event(vk, 0, 0, 0)
    win32api.keybd_event(vk, 0, 2, 0)


def _prompt_in_input(got: str, prompt: str) -> bool:
    """提示词是否真的落入输入框（忽略空白差异，容忍界面截断前 20 字）。"""
    n = lambda s: "".join((s or "").split())
    g, p = n(got), n(prompt)
    if not g or not p:
        return False
    return p in g or (len(p) > 20 and p[:20] in g)


def _require_fg(hwnd: int, msg: str) -> None:
    if win32gui.GetForegroundWindow() != hwnd:
        raise QwenWorkGuiError("检测到用户操作：" + msg)


@_gui
def _composer_echo(hwnd: int, rx: float, ry: float) -> str:
    """点输入框 → Ctrl+A/C 读回输入框文本（不发送、不改内容）。"""
    _require_fg(hwnd, "输入框回显校验时前台被切换，已中止发送")
    _click(hwnd, rx, ry)
    _require_fg(hwnd, "输入框回显校验时前台被切换，已中止发送")
    try:
        win32clipboard.OpenClipboard()
        win32clipboard.EmptyClipboard()
        win32clipboard.CloseClipboard()
    except Exception:
        pass
    for vk, up in ((0x11, False), (0x41, False), (0x41, True), (0x11, True),
                   (0x11, False), (0x43, False), (0x43, True), (0x11, True)):
        win32api.keybd_event(vk, 0, 2 if up else 0, 0)
        time.sleep(0.04)
    time.sleep(0.2)
    got = _read_clipboard()
    # 折叠全选到末尾，后续按 Enter 才会发送完整内容
    win32api.keybd_event(0x23, 0, 0, 0)
    win32api.keybd_event(0x23, 0, 2, 0)
    time.sleep(0.06)
    return got


@_gui
def _send_prompt_verified(hwnd: int, prompt: str, rx: float, ry: float) -> None:
    """粘贴后回读输入框确认确实落框，再按 Enter；失败重试 2 次后中止。"""
    _require_fg(hwnd, "投递提示词前前台被切换，已中止发送")
    last = ""
    for _ in range(3):
        _click(hwnd, rx, ry)
        _require_fg(hwnd, "投递提示词前前台被切换，已中止发送")
        _paste(prompt)
        time.sleep(0.12)
        _require_fg(hwnd, "提示词粘贴后前台被切换，已中止发送")
        last = _composer_echo(hwnd, rx, ry)
        _require_fg(hwnd, "输入框回显校验时前台被切换，已中止发送")
        if _prompt_in_input(last, prompt):
            _key(0x0D)
            time.sleep(0.35)
            return
        # 未落框：清掉可能残留的旧草稿，重新粘贴
        _click(hwnd, rx, ry)
        _ctrl_a_delete()
        time.sleep(0.2)
    raise QwenWorkGuiError(
        "输入框回显校验失败：提示词未落入输入框，已放弃发送(读到 %d 字)"
        % len(last))


def _read_model_chip(hwnd: int) -> str | None:
    """OCR 读空态 composer 右下角的模型芯片文字; 截不到/读不到返回 None。"""
    if ImageGrab is None:
        return None
    _l, _t, wd, ht = _rect(hwnd)
    img = _shot(hwnd)
    if img is None:
        return None
    crop = img.crop((int(wd * 0.66), int(ht * 0.555),
                     int(wd * 0.93), int(ht * 0.63)))
    crop = crop.resize((crop.width * 2, crop.height * 2), _RESAMPLE)
    words = win_ocr.read_image(crop)
    if not words:
        return None
    return " ".join(" ".join(ln["parts"]) for ln in win_ocr.lines(words))


def _chip_has(chip: str, name: str) -> bool:
    """芯片读数里是否包含目标模型名(忽略大小写/标点; 逐个词都要出现)。"""
    c = _norm_name(chip)
    return bool(c) and all(_norm_name(p) in c for p in name.split() if p)


def _menu_rows(hwnd: int):
    """截图 + OCR 读模型菜单的行, 返回 [(x, y, w, h, text)]（窗口坐标）。

    只按横向位置过滤: 菜单在窗口右侧; 侧栏任务名在 x<0.55w。纵向不能卡 0.25h
    ——「标准/高级」就在菜单顶部(2026-12-12 实测: 卡了 y 过滤后这两个永远
    找不到, 每个模型白跑 3 次 OCR)。
    """
    img = _shot(hwnd)
    if img is None:
        return None
    words = win_ocr.read_image(img)
    if not words:
        return None
    _, _, wd, _ht = _rect(hwnd)
    rows = []
    for ln in win_ocr.lines(words):
        if ln["x"] < wd * 0.55:
            continue
        rows.append((ln["x"], ln["y"], ln["w"], ln["h"], ln["text"]))
    return rows


def _select_model_inline(name: str) -> str:
    """在空态 composer 上打开模型菜单, **按名字 OCR 定位行**并点击。

    2026-12-12 实测: 之前按「Home + 序号 Down + Enter」选, 以为选了「标准」,
    回读发现芯片还是别的模型 —— Home 在这个下拉里不回到首项, 序号法静默选错
    (旧代码只返回 selected:名字, 没人发现)。现在按名字定位; OCR 找不到才退回
    序号法, 并且如实标 unverified。
    """
    n = _normalize_model(name)
    if n not in _MODEL_INDEX:
        raise QwenWorkGuiError(
            "GUI 模型菜单无此模型: %s（可用: %s）" %
            (n, ", ".join(_GUI_MODELS)))
    hwnd = _find_window()
    _focus(hwnd)
    _click(hwnd, 0.835, 0.5875)
    time.sleep(0.9)

    hit = None
    for attempt in range(3):
        rows = _menu_rows(hwnd) or []
        # 逐行做「整串相等」匹配(OCR 可能把名字拆成多段)
        for x, y, w, h, text in rows:
            if win_ocr.find_text([{"text": text, "x": x, "y": y, "w": w, "h": h}], n):
                hit = (x, y, w, h, text)
                break
        if hit:
            break
        # 没找到: 先把菜单滚到顶再找一遍, 再往下翻
        if attempt == 0:
            _key(0x24)  # HOME
        else:
            _key(0x22)  # PAGEDOWN
        time.sleep(0.6)

    if hit:
        l, t, _wd, _ht = _rect(hwnd)
        cx = l + hit[0] + hit[2] // 2
        cy = t + hit[1] + hit[3] // 2
        _click_point(hwnd, cx, cy)
        time.sleep(0.9)
        way = "ocr-row"
    else:
        # 兜底: 序号法(不可靠, 结果标 unverified)
        _key(0x24)
        time.sleep(0.25)
        for _ in range(_MODEL_INDEX[n]):
            _key(0x28)
            time.sleep(0.16)
        _key(0x0D)
        wait = 0.9
        time.sleep(wait)
        way = "index-fallback"

    _key(0x1B)  # 收起菜单(Enter/点击后列表可能还开着)
    time.sleep(0.6)
    hwnd = _find_window()
    _focus(hwnd)
    chip = _read_model_chip(hwnd)
    if chip is None:
        return "selected:" + n
    for _ in range(3):
        if _chip_has(chip, n):
            return "verified:" + chip.strip()
        time.sleep(0.8)
        chip = _read_model_chip(hwnd) or chip
    # 序号兜底且回读不符: 如实说未验证, 不阻断发送
    return "selected:%s;readback:%s;via=%s" % (
        n, (chip or "").strip()[:30], way)


def select_model(name: str) -> str:
    """在空态模型菜单里选择任意模型（键盘序号，不依赖滚动位置），并 OCR 回读。"""
    n = _normalize_model(name)
    if n not in _MODEL_INDEX:
        raise QwenWorkGuiError(
            "GUI 模型菜单无此模型: %s（可用: %s）" %
            (n, ", ".join(_GUI_MODELS)))
    hwnd = _find_window()
    _focus(hwnd)
    new_task()
    hwnd = _find_window()
    _focus(hwnd)
    return _select_model_inline(n)


# 「+ → 技能」菜单项的顺序会变(2026-12-12 实测: find-skills 从第 1 行挪到
# 第 3 行), 固定坐标把 find-skills 点成了 web-search, 而旧实现没有任何校验,
# 回复非空就报 PASS。现在用 OCR 读「名称列」按名定位行, 不再依赖顺序与坐标。
# 这里只保留菜单里见过的技能名(能力上报 + 排除法用)。
_SKILL_NAMES = [
    "find-skills", "xlsx", "web-search", "qw-pages-supabase",
    "qw-pages", "qw-app", "pptx",
]
_SKILL_LIST = list(_SKILL_NAMES)

# 子菜单在窗口里的位置(相对窗口宽高), 随「+」按钮锚定; composer 首行是
# 技能芯片所在的位置
_SKILL_MENU_BOX = (0.535, 0.33, 0.74, 0.83)
_SKILL_CHIP_BOX = (0.34, 0.46, 0.72, 0.545)
# 技能名 token: 纯 ASCII(字母/数字开头)。行首连续的这类 token 就是技能名,
# 遇到中文说明即停 —— 说明文字里也有英文(Prepare Supabase…), 不能混进来。
_ASCII_TOKEN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-|]*$")
# 多遍识别: 放大倍数 + 二值化阈值(None 不处理)。同一行在不同遍里读数不同,
# 一遍读不出的名字另一遍可能读得出(实测 xlsx 只有 1 倍读得准,
# qw-pages-supabase 只有 2 倍读得准)。
_OCR_PASSES = ((1, None), (2, None), (3, 150), (4, 150))
# 最近一次技能派发的标签证据(探针/诊断读取): pre=发送前 OCR 读到的芯片名,
# post=发出后从消息文本里读到的标签名; rows=菜单行定位方式
_LAST_SKILL = {"skill": None, "pre": None, "post": None, "rows": None}


def last_skill_evidence() -> dict:
    return dict(_LAST_SKILL)


def _norm_name(s: str) -> str:
    # OCR 常把「标准」读成「标 准」、把连字符读成各种符号: 空格也要去掉。
    # 另外 OCR 会把小写 l 认成大写 I(实测 "Flash"→"FIash"), 统一成 l 再比。
    s = (s or "").replace("I", "l")
    return "".join(ch for ch in s
                   if ch not in win_ocr._PUNCT and not ch.isspace()).lower()


def _shot(hwnd: int):
    """整窗截图; Pillow 缺失时返回 None(调用方降级)。"""
    if ImageGrab is None:
        return None
    l, t, wd, ht = _rect(hwnd)
    return ImageGrab.grab(bbox=(l, t, l + wd, t + ht))


def _lead_tokens(row):
    """一行开头连续的 ASCII token(技能名可能被拆成多段)。"""
    out = []
    for t in sorted(row, key=lambda x: x["x"]):
        if not _ASCII_TOKEN.match(t["text"]):
            break
        out.append(t)
    return out


def _assign(lead, names: dict) -> str:
    """把行首 token 依次拼接, 在 token 边界上匹配最长的目录名(返回目录原名)。

    'qw-pages-supabase' 在 1 倍下被读成 'qw-pages supabase': 只认第 1 段会
    把它误判成 'qw-pages', 所以要取能匹配上的最长名字。
    """
    acc = ""
    best = ""
    for t in lead[:4]:
        acc += _norm_name(t["text"])
        if acc in names and len(acc) > len(_norm_name(best)):
            best = names[acc]
    return best


def _read_skill_menu(hwnd: int, want: str | None = None):
    """OCR「+ → 技能」子菜单, 返回 (found, merged, origin)。

    found = {目录名: (x, y, "ocr")}(窗口像素坐标); merged = 菜单行(含未识别行,
    供排除法); origin = 裁剪区左上角。OCR 不可用返回 None。
    want: 目标技能名; 它已在两遍里读到(结果一致)就提前结束, 省掉后面的遍。
    """
    img = _shot(hwnd)
    if img is None:
        return None
    l, t, wd, ht = _rect(hwnd)
    bx0, by0, bx1, by1 = _SKILL_MENU_BOX
    crop = img.crop((int(bx0 * wd), int(by0 * ht), int(bx1 * wd), int(by1 * ht)))
    names = {_norm_name(n): n for n in _SKILL_NAMES}
    merged = []  # [{"cy", "cx", "names": set()}]
    hits = {}    # 目录名 -> 读到它的遍数
    unavailable = False
    for scale, th in _OCR_PASSES:
        if want and hits.get(want, 0) >= 2:
            break
        if len(hits) >= len(_SKILL_NAMES):
            break  # 目录里的名字已全部读到, 不必再跑后面的遍
        im = crop.resize((crop.width * scale, crop.height * scale), _RESAMPLE)
        if th:
            im = im.convert("L").point(
                lambda v, th=th: 0 if v < th else 255).convert("RGB")
        words = win_ocr.read_image(im)
        if words is None:
            if not merged:
                return None  # 一个词都没读到 = OCR 用不了
            unavailable = True
            continue
        seen = set()
        for row in win_ocr._rows(words):
            lead = _lead_tokens(row)
            if not lead:
                continue  # 标题「可用技能」/页脚「添加技能」等中文行
            cy = sum(x["y"] + x["h"] / 2 for x in lead) / len(lead) / scale
            cx = (lead[0]["x"] + lead[0]["w"] / 2) / scale
            hit = None
            for m in merged:
                if abs(m["cy"] - cy) <= 6:
                    hit = m
                    break
            if hit is None:
                hit = {"cy": cy, "cx": cx, "names": set()}
                merged.append(hit)
            got = _assign(lead, names)
            if got:
                hit["names"].add(got)
                seen.add(got)
        for n in seen:
            hits[n] = hits.get(n, 0) + 1
        # 前两遍一个名字都没读到 = 菜单没展开/还没淡入完成, 再跑后面的遍没意义
        if not hits and scale >= 2:
            break
    if unavailable and not merged:
        return None
    merged.sort(key=lambda m: m["cy"])
    # 返回屏幕坐标: 截图里的位置 + 窗口左上角(点击函数用的是屏幕坐标)
    ox, oy = l + int(bx0 * wd), t + int(by0 * ht)
    out = {}
    for m in merged:
        if len(m["names"]) != 1:
            continue
        n = next(iter(m["names"]))
        # 两行都读成同一个名字: 分不清是哪一行, 不采用
        out[n] = None if n in out else (ox + m["cx"], oy + m["cy"], "ocr")
    found = {k: v for k, v in out.items() if v}
    return found, merged, (ox, oy)


def _locate_skill_row(hwnd: int, n: str):
    """返回点击点 (x, y, how) 或抛错; 绝不猜坐标。

    子菜单有淡入动画, 偶尔第一次截图时还没显示出来(实测 7 轮里 2 轮):
    一个名字都没读到就等一下重截, 最多 3 次。
    """
    res = None
    for attempt in range(3):
        res = _read_skill_menu(hwnd, want=n)
        if res is None:
            break
        found = res[0]
        if n in found:
            return found[n]
        if len(found) >= 2:
            break  # 菜单读到了, 确实没有这个名字 → 排除法 / 报错
        time.sleep(0.6)
    if res is None:
        raise QwenWorkGuiError(
            "QwenWork 技能菜单无法识别(需要 Pillow 与系统 OCR), 不猜测坐标; 已中止")
    found, merged, origin = res
    if n in found:
        return found[n]
    # 排除法: 目标行读不出(实测 pptx 总被读成 00t), 只有当菜单里其余行全部
    # 精确对上目录名、且目标行只剩一行未识别时才敢用。
    ox, oy = origin
    named = [m for m in merged if len(m["names"]) == 1]
    if len(named) < 2:
        raise QwenWorkGuiError(
            "QwenWork 技能菜单里找不到「%s」(识别到 %d 行, 不足以定位)" % (
                n, len(merged)))
    ys = sorted(m["cy"] for m in named)
    gaps = sorted(b - a for a, b in zip(ys, ys[1:]))
    pitch = gaps[len(gaps) // 2]
    lo, hi = ys[0] - pitch * 1.1, ys[-1] + pitch * 1.1
    rest = [m for m in merged if not m["names"] and lo <= m["cy"] <= hi]
    got = set()
    for m in named:
        got |= m["names"]
    if len(rest) != 1 or got != set(_SKILL_NAMES) - {n}:
        raise QwenWorkGuiError(
            "QwenWork 技能菜单里找不到「%s」(已识别: %s; 未识别行 %d 个, "
            "无法用排除法)" % (n, ", ".join(sorted(got)), len(rest)))
    return ox + rest[0]["cx"], oy + rest[0]["cy"], "eliminated"


def _read_skill_chip(hwnd: int):
    """OCR composer 首行的技能芯片名。

    返回目录里的技能名(某一遍读对了); 读不准时返回原始读数(可能只是个图标
    乱码, 如 'O'); 一个词都没有返回 ''; OCR 不可用返回 None。
    """
    img = _shot(hwnd)
    if img is None:
        return None
    _l, _t, wd, ht = _rect(hwnd)
    bx0, by0, bx1, by1 = _SKILL_CHIP_BOX
    crop = img.crop((int(bx0 * wd), int(by0 * ht), int(bx1 * wd), int(by1 * ht)))
    names = {_norm_name(n) for n in _SKILL_NAMES}
    raw = ""
    # 芯片字号小: 1 倍会把 find-skills 读成 find-sklllS, 放大后才稳定
    for scale in (3, 2, 4):
        im = crop.resize((crop.width * scale, crop.height * scale), _RESAMPLE)
        words = win_ocr.read_image(im)
        if words is None:
            return None
        for row in win_ocr._rows(words):
            lead = _lead_tokens(row)
            if not lead:
                continue
            got = _join_lead(lead)
            if _norm_name(got) in names:
                return got
            raw = raw or got
            break
    return raw


def _join_lead(lead) -> str:
    """把行首 token 还原成名字: 'find' + '-skills' → 'find-skills'。"""
    out = ""
    for t in lead:
        s = t["text"]
        if out and not out.endswith("-") and not s.startswith("-"):
            out += "-"
        out += s
    return out


def _select_skill_inline(name: str) -> str:
    """+ → 技能 → 按名定位行并点击; 返回 'ocr'(发送前已核对芯片) 或 'unverified'。

    定位不到、或发送前读到的是别的技能: 清草稿并抛错, 不带着错技能发出去。
    """
    n = (name or "").strip().lstrip("/")
    if not n:
        raise QwenWorkGuiError("skill 不能为空")
    if n not in _SKILL_NAMES:
        raise QwenWorkGuiError(
            "GUI 技能菜单暂无此技能: %s（可用: %s）" %
            (n, ", ".join(_SKILL_LIST)))
    last_err = None
    x = y = 0
    how = ""
    for attempt in range(2):
        hwnd = _find_window()
        _focus(hwnd)
        _click(hwnd, 0.35, 0.5875)  # +
        time.sleep(0.8)
        _click(hwnd, 0.40, 0.396)  # 技能
        time.sleep(1.0)
        try:
            x, y, how = _locate_skill_row(hwnd, n)
            last_err = None
            break
        except QwenWorkGuiError as e:
            last_err = e
            _dismiss_overlays()
            # 实测偶发子菜单未弹出/淡入失败(识别 0 行): 重新开菜单再试一次;
            # 已识别出菜单但没有该技能则直接报错，不重复点。
            if "识别到 0 行" not in str(e) and "无法识别" not in str(e):
                raise
            try:
                new_task()
            except Exception:
                pass
            time.sleep(1.0)
    if last_err is not None:
        raise last_err
    hwnd = _find_window()
    _click_point(hwnd, x, y)
    time.sleep(0.9)
    chip = _read_skill_chip(hwnd)
    _LAST_SKILL.update(skill=n, pre=chip, post=None, rows=how)
    other = (chip or "").strip().lstrip("/")
    if other in _SKILL_NAMES and other != n:
        # 读到的是另一个确定的技能名 = 点错了行; 读数只是乱码时不下结论,
        # 交给发送后的消息标签核对
        new_task()  # 清掉选错的芯片
        raise QwenWorkGuiError(
            "QwenWork 技能标签不匹配: 输入框里是「%s」, 不是「%s」(定位方式 %s); 已中止"
            % (chip, n, how))
    return "ocr" if other == n else "unverified"


def chip_in_text(text: str, prompt: str) -> str | None:
    """发出的那条消息里, 提示词上一行就是技能标签; 返回标签名。

    GUI 没有标签计数器, 但 Ctrl+A/Ctrl+C 读出的消息文本形如
    'web-search\\r\\n 只回答 SKILL-OK…\\r\\n13:15'。只认目录里的技能名: 没带
    技能时上一行是空行/时间/别的文本, 一律返回 None(= 没有证据)。
    """
    lines = [x.strip() for x in (text or "").splitlines()]
    first = (prompt or "").strip().splitlines()[0].strip() if (prompt or "").strip() else ""
    if not first:
        return None
    idx = -1
    for i, x in enumerate(lines):
        if x == first or x.startswith(first):
            idx = i
    if idx <= 0:
        return None
    j = idx - 1
    while j >= 0 and not lines[j]:
        j -= 1
    if j < 0:
        return None
    tag = lines[j].lstrip("/")
    return tag if tag in _SKILL_NAMES else None


def _verify_skill_chip(skill, pre, text: str, prompt: str) -> None:
    """发送后的最终核对: 消息上的技能标签必须是要求的那个。

    发送前 OCR 已核对过(pre == 'ocr')就不再重复; 否则以消息文本里的标签行
    为准 —— 对不上说明技能没真正选中, 宁可报失败也不把普通回答当技能结果。
    """
    if not skill:
        return
    n = (skill or "").strip().lstrip("/")
    tag = chip_in_text(text, prompt)
    _LAST_SKILL["post"] = tag
    if pre == "ocr" or tag is None:
        return
    if tag != n:
        raise QwenWorkGuiError(
            "QwenWork 技能标签不匹配: 消息上的标签是「%s」, 不是「%s」; "
            "技能未被真正选中" % (tag, n))


def list_skills() -> list[str]:
    """GUI「+ → 技能」当前列出的可用技能。"""
    return list(_SKILL_LIST)


def add_mcp_stdio(name: str, command: str, timeout_s: int = 60) -> dict:
    """在客户端「连接器 → 添加 → 手动填写配置」添加一个 STDIO MCP。"""
    n = (name or "").strip()
    c = (command or "").strip()
    if not n or not c:
        raise QwenWorkGuiError("MCP name/command 不能为空")
    hwnd = _find_window()
    _focus(hwnd)
    new_task()
    hwnd = _find_window()
    _focus(hwnd)
    _click(hwnd, 0.35, 0.5875)  # +
    time.sleep(0.6)
    _click(hwnd, 0.40, 0.421)  # 连接器
    time.sleep(0.7)
    _click(hwnd, 0.584, 0.625)  # 管理连接器
    time.sleep(1.0)
    _click(hwnd, 0.917, 0.121)  # + 添加
    time.sleep(0.7)
    _click(hwnd, 0.86, 0.1825)  # 手动填写配置
    time.sleep(0.9)
    _click(hwnd, 0.50, 0.33875)  # 名称
    _paste(n)
    _click(hwnd, 0.50, 0.4625)  # 命令
    _paste(c)
    if timeout_s:
        _click(hwnd, 0.50, 0.7975)  # 超时时间
        _paste(str(int(timeout_s)))
    time.sleep(0.4)
    _click(hwnd, 0.583, 0.87)  # 添加
    time.sleep(1.8)
    _dismiss_overlays()
    return {"ok": True, "name": n, "transport": "stdio"}


def _attach_files(paths: list[str]) -> None:
    """在当前新任务草稿上逐个挂附件（+ → 选择文件 → 原生对话框）。

    composer 每多一个附件芯片整体上移约 71px（0.08875），+ 与「选择文件」
    的行位置随之变化；用 n 计算当前坐标，避免第二次点到空白。
    """
    import native_dialog
    hwnd = _find_window()
    for n, p in enumerate(paths):
        _focus(hwnd)
        # 1 个及以上芯片在同一行并排，composer 高度只增加一次（约 71px）
        plus_y = 0.5875 if n == 0 else 0.67625
        file_y = 0.209 if n == 0 else 0.29775
        _click(hwnd, 0.35, plus_y)  # +
        time.sleep(0.8)
        _click(hwnd, 0.40, file_y)  # 选择文件
        time.sleep(0.4)
        r = native_dialog.attach_file(p, image="QwenWorkCN.exe", timeout=12)
        if not r.get("ok"):
            raise QwenWorkGuiError("附件失败: %s" % (r.get("error") or r))
        # 原生对话框关闭 ≠ 附件已挂上: 用户抢前台/焦点时可能丢失。回读附件
        # 芯片像素, 确认输入框里真的出现芯片才允许后续发送。
        seen = False
        for _ in range(10):
            time.sleep(0.5)
            if win32gui.GetForegroundWindow() != hwnd:
                raise QwenWorkGuiError(
                    "检测到用户操作：附件回显校验时前台被切换，已中止发送")
            try:
                if _has_chip(hwnd):
                    seen = True
                    break
            except Exception:
                pass
        if not seen:
            raise QwenWorkGuiError("附件没有出现在输入框(回显校验失败)")
        time.sleep(0.6)


def _find_prompt_anchor(text: str, prompt: str, pre_chat: str = "") -> int:
    """在聊天区文本中定位本次 prompt 起点（兼容 QwenWork 长提示词「显示全部」折叠）。

    2026-12-19 实机教训: QwenWork 对超过 5 行的长提示词会自动折叠末尾并显示
    「显示全部 v」，导致 text.rfind(prompt.strip()) 永远返回 -1 并在 30s 已答完的
    任务上空等满 600s 超时。这里优先精确匹配完整 prompt，找不到时退化为高辨识度
    首行/前几行锚点，并校验锚点不是落在 pre_chat 原样旧段里，防串读旧轮次。
    """
    t = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    p = (prompt or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not t or not p:
        return -1
    at = t.rfind(p)
    if at >= 0:
        return at
    # 长提示词被折叠（「显示全部」）或逐行渲染有微差时，用高辨识度前段锚点定位
    plines = [x.strip() for x in p.splitlines() if x.strip()]
    if not plines:
        return -1
    cands: list[str] = []
    # 跟进路由会拼 "继续之前的任务:" / "[原任务上下文]" 前缀，优先用后续真实内容行
    body_lines = plines[1:] if (
        len(plines) >= 2 and (
            plines[0].startswith("继续之前的任务")
            or plines[0].startswith("[原任务上下文]")
            or plines[0].startswith("以下是原任务的历史上下文")
        )
    ) else plines
    if len(body_lines) >= 3:
        cands.append("\n".join(body_lines[:3]))
    if len(body_lines) >= 2:
        cands.append("\n".join(body_lines[:2]))
    if body_lines:
        first = body_lines[0]
        if len(first) >= 60:
            cands.append(first[:60])
        if len(first) >= 36:
            cands.append(first[:36])
        if len(first) >= 24:
            cands.append(first[:24])
    pre_norm = (pre_chat or "").replace("\r\n", "\n").replace("\r", "\n")
    seen: set[str] = set()
    for anchor in cands:
        if len(anchor) < 20 or anchor in seen:
            continue
        seen.add(anchor)
        search_end = len(t)
        while True:
            pos = t.rfind(anchor, 0, search_end)
            if pos < 0:
                break
            # 防串读旧轮次：若锚点位置完全落在 pre_chat 旧文本相同区间内，继续往前找
            if pre_norm and pos < len(pre_norm) and \
                    t[pos:pos + min(len(anchor) + 40, 120)] == \
                    pre_norm[pos:pos + min(len(anchor) + 40, 120)]:
                search_end = pos
                continue
            return pos
    return -1


def send_and_collect(prompt: str, timeout: float = 180.0,
                     attachments: list[str] | None = None,
                     model: str | None = None,
                     skill: str | None = None,
                     follow_up: bool = False,
                     strict_model: bool = False,
                     thinking_level: str | None = None) -> str:
    """派发任务并等待回复。

    follow_up=True: 不新建任务, 在当前任务底部的输入框里续发 —— 同一个任务
    的上一轮内容模型都看得到(2026-12-12 实测: 记住的暗号下一轮能答出来)。
    """
    if not (prompt or "").strip():
        raise QwenWorkGuiError("prompt 不能为空")
    hwnd = _find_window()
    _clear_topmost(hwnd)
    try:
        import desk_lock as _dl_qw
        _qw_wait_cm = _dl_qw.wait_scope()
        _qw_brief_cm = _dl_qw.brief_action_scope
    except Exception:
        import contextlib as _cl_qw
        _qw_wait_cm = _cl_qw.nullcontext()
        _qw_brief_cm = _cl_qw.nullcontext
    if cdp_available():
        # 纯 CDP 路径全程不抢前台、不碰剪贴板/真实键鼠：进入让锁上下文，与其他桌面执行体真并行。
        with _qw_wait_cm:
            if follow_up:
                # 续聊走 CDP：不抢前台、不用剪贴板选中文本，也不会把窗口置顶
                pre_chat = ""
                try:
                    pre_chat = _cdp_read_chat()
                except Exception:
                    pre_chat = ""
                # follow_up 模型/思考档切换（2026-12-23）：不新建任务，在当前
                # 任务底部 composer 上直接切模型和思考档，再发送续发文本。
                if model:
                    _cdp_select_model(model)
                if thinking_level:
                    select_thinking_level(thinking_level, model)
                _cdp_send_prompt(prompt, pre_chat=pre_chat)
                return _collect(hwnd, prompt, timeout, skill=skill, pre_chat=pre_chat)
            if not skill:
                # 普通文本/附件/显式模型新任务都走 CDP：拖拽文件 + CDP 输入/发送/读取
                # 不打开原生文件对话框，不抢前台，不选中可见文本。
                for _try in range(2):
                    if _cdp_new_task():
                        if model:
                            _cdp_select_model(model)
                        if thinking_level:
                            select_thinking_level(thinking_level, model)
                        if attachments:
                            _cdp_attach_files(attachments)
                        _cdp_send_prompt(prompt)
                        return _collect(hwnd, prompt, timeout, skill=skill)
                    time.sleep(1.0)
                # CDP 路径不可用但目标不在前台: 绝不落入真实键鼠回退抢焦点
                if win32gui.GetForegroundWindow() != hwnd:
                    raise QwenWorkGuiError(
                        "CDP 路径未就绪且 QwenWork 不在前台；已安全中止，不抢焦点")
    if thinking_level:
        raise QwenWorkGuiError("千问办公思考强度切换需要 CDP 路径，已拒绝投递")
    _focus(hwnd)
    if follow_up:
        _dismiss_overlays()
        try:
            pre_chat = _read_chat_text()
        except Exception:
            pre_chat = ""
        _click(hwnd, 0.53, 0.89)   # 已有任务的 composer 在窗口底部
        _ctrl_a_delete()
        time.sleep(0.3)
        hwnd = _find_window()
        _focus(hwnd)
        _send_prompt_verified(hwnd, prompt, 0.53, 0.89)
        return _collect(hwnd, prompt, timeout, skill=skill, pre_chat=pre_chat)
    new_task()
    hwnd = _find_window()
    _focus(hwnd)
    pre = None
    if model:
        sel = _select_model_inline(model)
        # 用户显式点名模型: 只接受 OCR 回读一致的 verified 结果
        if strict_model and not str(sel).startswith("verified:"):
            raise QwenWorkGuiError(
                "千问办公模型没切过去(%s), 已拒绝投递" % str(sel)[:120])
    if skill:
        pre = _select_skill_inline(skill)
        hwnd = _find_window()
        _focus(hwnd)
    if attachments:
        _attach_files(attachments)
        hwnd = _find_window()
        _focus(hwnd)
    composer_y = 0.59 if attachments else 0.555
    _send_prompt_verified(hwnd, prompt, 0.53, composer_y)
    return _collect(hwnd, prompt, timeout, skill=skill, pre=pre)


def _read_chat_text() -> str:
    """优先 CDP 读取（无焦点/无选区/后台可用），否则退回 GUI 复制。"""
    if cdp_available():
        try:
            return _cdp_read_chat()
        except Exception:
            pass
    return _copy_chat()


def _qwen_turn_snapshot(text: str, *, streaming: bool = False,
                        aborted: bool = False) -> dict:
    """QwenWork 聊天区文本观测 -> TurnJudge 快照（B3-01 T3）。"""
    return {
        "streaming": bool(streaming),
        "waiting": False,
        "error": "",
        "final": "",
        "candidate_text": "" if (streaming or aborted) else str(text or ""),
        "aborted": bool(aborted),
        "timed_out": False,
    }


def _collect(hwnd: int, prompt: str, timeout: float, skill: str | None = None,
             pre: str | None = None, pre_chat: str = "") -> str:
    """轮询聊天区文本直到本轮回复稳定; 返回解析后的回复。"""
    deadline = time.time() + timeout
    started = time.time()
    prompt_seen = False
    last = ""
    stable = 0
    judge = result_judge.TurnJudge(waiting_threshold=1, stable_threshold=1,
                                   check_candidate_markers=False)
    pre_norm = (pre_chat or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    use_cdp = cdp_available()
    away_since = None
    while time.time() < deadline:
        time.sleep(1.5 if use_cdp else 2.5)
        if use_cdp:
            try:
                if _qwen_failed_ui():
                    raise QwenWorkGuiError(
                        "QwenWork 任务失败（客户端界面显示「失败」卡，可重试或换执行体）")
                text = _cdp_read_chat()
            except QwenWorkGuiError:
                raise
            except Exception:
                if cdp_available():
                    continue
                use_cdp = False
                continue
            if away_since is not None:
                deadline += min(time.time() - away_since, max(1.0, timeout))
                away_since = None
        else:
            # 非 CDP 回退：用户在使用其他窗口时不抢焦点/不点窗口，安全等到回来
            if win32gui.GetForegroundWindow() != hwnd:
                if away_since is None:
                    away_since = time.time()
                continue
            if away_since is not None:
                deadline += min(time.time() - away_since, max(1.0, timeout))
                away_since = None
            try:
                with _qw_brief_cm():
                    text = _copy_chat()
            except QwenWorkGuiError as e:
                if "检测到用户操作" in str(e):
                    if away_since is None:
                        away_since = time.time()
                    continue
                raise
        if not text:
            continue
        # Windows 剪贴板返回 CRLF，而 prompt 用 LF；统一换行后再做 prompt 锚点
        # 与稳定比较（2026-12-19 实机：不清会永远找不到本次 prompt 直到超时）。
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        if pre_norm and text.strip() == pre_norm:
            stable = 0
            last = text
            continue
        # 必须先看到本次 prompt（支持长提示词「显示全部」折叠锚点）再判完成
        at = _find_prompt_anchor(text, prompt, pre_chat=pre_norm)
        if at < 0:
            stable = 0
            last = text
            if not prompt_seen and time.time() - started > 25.0:
                raise QwenWorkGuiError(
                    "发送未生效：聊天区未出现本次提示词(已等待 25s，中止而非空转超时)")
            continue
        prompt_seen = True
        cur = text[at:]
        transient = _has_running_progress(cur)
        explicit_done = ("任务已完成" in cur
                         or bool(re.search(r"已完成\s*\d+", cur)))
        # 只看「本次提示词之后」的内容: 跟进时同一任务里可能有上一轮留下的
        # 「已停止」状态行, 不能把它当成本轮被停掉
        # 任务被停止(本驱动 stop() 或用户在界面上手动停): 立即返回状态行, 不再
        # 等稳定, 也不把随后弹出的反馈问卷文字当成回复(2026-12-12 实测)
        if _STOPPED_MARK in cur and not transient:
            jr = judge.observe(_qwen_turn_snapshot("", aborted=True))
            if jr.get("status") == "stopped":
                # 统一 stopped 语义：不把停止状态行当普通成功回复返回
                err = QwenWorkGuiError("QwenWork 本轮已被手动终止输出")
                err.stopped = True
                raise err
        done = explicit_done or not transient
        jr = judge.observe(_qwen_turn_snapshot(
            text if done else "", streaming=not done))
        if done:
            if text == last:
                stable += 1
            else:
                stable = 0
            last = text
            # 有明确「任务已完成」行时一次稳定即可；无状态行时多等一轮，
            # 避免 2.7.1 文本流式停顿 1.5s 被提前截断。
            need_stable = 1 if explicit_done else 2
            if stable >= need_stable and jr.get("status") == "done":
                reply = _parse_reply(text, prompt)
                if reply:
                    _verify_skill_chip(skill, pre, text, prompt)
                    return reply
        else:
            stable = 0
            last = text
    # 超时：保留截图，便于定位；若有部分正文则交给任务层「待确认」
    try:
        if ImageGrab is not None:
            l, t, wd, ht = _rect(hwnd)
            ImageGrab.grab(bbox=(l, t, l + wd, t + ht)).save(
                "build/qwenwork_gui_timeout.png")
    except Exception:
        pass
    partial = ""
    if last:
        try:
            partial = _parse_reply(last, prompt) or ""
        except Exception:
            partial = ""
    err = QwenWorkGuiTimeout("QwenWork GUI 任务超时(%ss)" % timeout)
    jr = result_judge.timeout_result(partial)
    if jr.get("status") == "uncertain" and (jr.get("text") or partial):
        err.partial_text = jr.get("text") or partial
        err.uncertain = True
        err.error_code = jr.get("error_code") or "TIMEOUT"
    raise err


# 生成中的标记 / 停止后的状态行(2026-12-12/14 实测文案)
# 「正在理解需求」是新版首屏占位; 不列进来会在第一轮就被当最终回复返回。
_TRANSIENT = ("正在思考", "正在准备", "正在执行", "正在理解需求",
              "正在理解", "正在分析", "正在生成", "思考中", "停止生成")
_STOPPED_MARK = "已停止千问办公的输出"
_STOP_SURVEY = "为什么停止了这次任务"


def _running():
    """(是否仍在生成, 当前页面文本)。优先 CDP，后台读也不抢焦点。"""
    text = _read_chat_text()
    return any(x in text for x in _TRANSIENT), text


def window_alive() -> bool:
    """只查窗口是否存在, **不聚焦/不复制**。

    巡检每 180s 调一次; 之前用 _running() 会触发 _copy_chat -> 抢焦点,
    用户会看到千问办公定时自己弹到前台(2026-12-14 实测反馈)。
    """
    try:
        return bool(_find_window())
    except Exception:
        return False


def visibility() -> dict:
    """执行体概览/引导共用的只读运行态(不抢焦点)。"""
    alive = window_alive()
    return {"running": alive, "visible": alive, "gui": True}


def _qwen_cdp_ui_ready() -> bool:
    """CDP 页面 UI 就绪(编辑器或侧栏导航已渲染)；冷启动首单防误入 GUI 抢焦点。"""
    try:
        return bool(_cdp_eval(
            "(()=>{const ed=document.querySelector('.tiptap.ProseMirror,"
            "div[contenteditable=\"true\"]');"
            "const nt=[...document.querySelectorAll('button,[role=button]')].some(e=>{"
            "if(!e.offsetParent)return false;"
            "const t=(e.innerText||'').trim();"
            "return e.getAttribute('aria-label')==='新任务'||t==='新任务';});"
            "return !!(ed && nt);})()"))
    except Exception:
        return False


def _qwen_proc_count() -> int:
    """QwenWorkCN.exe 进程数(只读, Toolhelp 快照, 不拉起 tasklist); 查不到返回 -1。"""
    try:
        import os
        import winproc
        if os.name != "nt":
            return -1
        return len(winproc.pids_of("QwenWorkCN.exe"))
    except Exception:
        return -1


# 最近一次启动的就绪证据(KI-20261220-03): 失败时随错误一起给出, 供排障/测试读取。
LAST_LAUNCH_DIAG: dict = {}


def launch_diagnostics(exe: str = "", started: float = 0.0) -> dict:
    """启动各阶段的只读证据: 安装路径/版本、进程数、CDP 端口、窗口、已等待时长。

    KI-20261220-03: 冷启动偶发「千问办公启动后未找到窗口」, 但错误里没有任何阶段信息,
    无法判断是进程没起、窗口没出来还是调试口没就绪。
    """
    disc: dict = {}
    try:
        import agent_discovery
        disc = agent_discovery.discover().get("qwenwork") or {}
    except Exception:
        disc = {}
    out = {"exe": exe or disc.get("exe") or "", "version": disc.get("version") or "",
           "procs": _qwen_proc_count(), "cdp": bool(cdp_available()),
           "window": bool(window_alive()),
           "waited_s": round(time.time() - started, 1) if started else 0.0}
    out["stage"] = ("window" if not out["window"] else
                    ("cdp_port" if not out["cdp"] else "cdp_ui"))
    return out


def _diag_text(d: dict) -> str:
    return ("启动诊断[阶段=%s]: exe=%s 版本=%s 进程数=%s CDP(:%d)=%s 窗口=%s 已等待=%.0fs"
            % (d.get("stage"), d.get("exe") or "?", d.get("version") or "?",
               d.get("procs"), _QW_CDP_PORT,
               "可用" if d.get("cdp") else "不可用",
               "有" if d.get("window") else "无", d.get("waited_s") or 0))


def ensure_qwenwork() -> str:
    """确保千问办公窗口/CDP UI 就绪; 不在就用发现到的安装路径拉起(2026-12-14)。

    2026-12-20 冷启动修复: 旧实现窗口一出现就返回, CDP 端口/页面尚未就绪时
    send_and_collect 会掉到真实鼠标 GUI 回退并抢前台/置顶。现在等两者都可用
    并清掉启动期可能残留的 topmost。
    """
    if window_alive():
        for _ in range(20):
            if cdp_available() and _qwen_cdp_ui_ready():
                try:
                    _clear_topmost(_find_window())
                except Exception:
                    pass
                return "cdp-ready"
            time.sleep(0.5)
        # 窗口在但调试口不可用(例如人工启动未带参数): 必须重启才能走 CDP 免焦点
        # 主链路；重启会自然显示窗口(冷启动属 L2，调用方测试应先 warm 再采样)。
        import subprocess
        try:
            subprocess.run(["taskkill", "/IM", "QwenWorkCN.exe", "/F"],
                           capture_output=True, timeout=10,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except Exception:
            pass
        time.sleep(3)
    import os
    import agent_discovery
    exe = agent_discovery.find_exe("qwenwork")
    if not exe or not Path(exe).is_file():
        raise RuntimeError("未找到千问办公安装位置(QwenWorkCN.exe)")
    # 带固定本机调试口启动：任务读写走 CDP 免焦点路径，不抢前景不选中文本
    t_launch = time.time()
    os.startfile(str(Path(exe).resolve()), "open",
                 arguments="--remote-debugging-port=%d" % _QW_CDP_PORT)
    deadline = time.time() + 45
    while time.time() < deadline:
        time.sleep(1.5)
        if window_alive():
            for _ in range(30):
                if cdp_available() and _qwen_cdp_ui_ready():
                    try:
                        _clear_topmost(_find_window())
                    except Exception:
                        pass
                    return "launched:cdp"
                time.sleep(0.5)
            # 窗口出来了但调试口/页面没就绪: 留下阶段证据再返回
            LAST_LAUNCH_DIAG.clear()
            LAST_LAUNCH_DIAG.update(launch_diagnostics(exe, t_launch))
            return "launched"
    diag = launch_diagnostics(exe, t_launch)
    LAST_LAUNCH_DIAG.clear()
    LAST_LAUNCH_DIAG.update(diag)
    raise RuntimeError("千问办公启动后未找到窗口 (%s)" % _diag_text(diag))


def _dismiss_stop_survey(hwnd) -> bool:
    """关掉停止后弹出的「为什么停止了这次任务?」反馈卡 —— 只点它的 ×, 绝不提交。

    卡片位置随已输出内容变化, 用系统 OCR 找标题那一行, × 在同一行的最右侧。
    定位不到就不点: 留着卡片不影响后续任务(下次派发会新建任务页)。
    """
    if ImageGrab is None:
        return False
    l, t, wd, ht = _rect(hwnd)
    # 只识别主面板并放大 2 倍: 整窗 1 倍会把「停止」读成「停上」, 标题行就找不到
    crop = _shot(hwnd).crop((int(0.34 * wd), int(0.06 * ht),
                             int(0.95 * wd), int(0.92 * ht)))
    crop = crop.resize((crop.width * 2, crop.height * 2), _RESAMPLE)
    words = win_ocr.read_image(crop)
    if not words:
        return False
    for ln in win_ocr.lines(words):
        compact = ln["text"].replace(" ", "")
        if "停" in compact and "任务" in compact:
            x = int(l + wd * 0.9008)
            y = int(t + 0.06 * ht + (ln["y"] + ln["h"] / 2) / 2 + 4)
            if not _point_is_qwenwork(hwnd, x, y):
                return False
            _click_point(hwnd, x, y)
            time.sleep(0.6)
            return _STOP_SURVEY not in _read_chat_text()
    return False


@_gui
def stop() -> bool:
    """停止当前生成中的任务; 只有确认真的停了才返回 True。

    盲点一下就返回 True 是假能力(2026-12-12 实测): 任务刚发出、停止按钮还没
    出现时点到的是空白, 调用方以为已停止而不再重试, 任务会一路跑完。
    """
    hwnd = _find_window()
    _focus(hwnd)
    for _ in range(3):
        busy, text = _running()
        if not busy:
            if _STOPPED_MARK in text:
                return True  # 已经是停止态
            time.sleep(1.0)  # 任务可能还没开始生成
            continue
        _click(hwnd, 0.914, 0.924)  # 生成期间发送按钮位置上是停止方块
        for _ in range(5):
            time.sleep(1.0)
            busy, text = _running()
            if not busy:
                # 点了之后不再生成: 认到停止状态行才算停掉(也可能是任务自己跑完了)
                _dismiss_stop_survey(hwnd)
                return _STOPPED_MARK in text
    return False


if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    print("status", status())
    print("reply", send_and_collect("只回答数字 2+3，不要解释", timeout=90))
