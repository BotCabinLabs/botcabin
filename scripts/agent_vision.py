# -*- coding: utf-8 -*-
"""agent_vision.py —— 执行体的“视觉旁证”：整窗截图 + 系统 OCR。

原则（2026-12-12 教训）：凡是“做不到 / 不支持”的结论，先截图看一眼再说。
豆包的停止键就是例子 —— DOM 里没有 aria-label、类名也不变，只看 DOM 会得出
“没有停止入口”的错误结论；截图里它就是输入框右侧那个圆钮（箭头 ↔ 方块）。

  capture(agent)                 执行体窗口截图（PIL.Image）；截不到返回 None
  look(agent, texts, ...)        截图 + OCR，检查 texts 是否真的出现在画面上
  find(agent, text, region)      在截图里定位一段文字，返回 (x, y, w, h)
  save(img, folder, name)        证据图落盘（文件名白名单校验）

截图后端：CDP 应用优先 Page.captureScreenshot（窗口被遮挡也能截）；
失败或纯 GUI 客户端（QwenWork）退回 Win32 PrintWindow(PW_RENDERFULLCONTENT)。
OCR 用系统自带 Windows.Media.Ocr（见 win_ocr）；缺语言包/被禁用时如实返回
None —— 调用方必须标“未校验”，不能当成识别成功。
"""
from __future__ import annotations

import asyncio
import base64
import ctypes
import ctypes.wintypes as w
import io
import json
import re
import time
from pathlib import Path

try:
    from PIL import Image
except Exception:  # pragma: no cover - 取决于运行环境
    Image = None

import win_ocr

AGENTS = ("workbuddy", "workbuddy-ai", "codebuddy", "trae", "doubao",
          "doubaowork", "qwenwork")
# 纯 GUI 客户端：没有 CDP，只有窗口截图后端
_GUI_ONLY = ("qwenwork",)
_IMAGES = {"workbuddy": "workbuddy-app.exe",
           "workbuddy-ai": "workbuddyai-app.exe",
           "codebuddy": "codebuddy cn.exe",
           "trae": "trae cn.exe", "doubao": "doubao.exe",
           "doubaowork": "doubaowork.exe",
           "qwenwork": "qwenworkcn.exe"}
_SAFE_NAME = re.compile(r"^[A-Za-z0-9_.-]+$")
_RESAMPLE = getattr(getattr(Image, "Resampling", Image), "LANCZOS", 1) if Image else 1

# 私有的 user32/gdi32 实例：不改全局 ctypes.windll 上共享函数对象的类型声明
_u32 = ctypes.WinDLL("user32", use_last_error=True)
_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_g32 = ctypes.WinDLL("gdi32", use_last_error=True)


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", w.UINT), ("biWidth", w.LONG), ("biHeight", w.LONG),
                ("biPlanes", w.WORD), ("biBitCount", w.WORD),
                ("biCompression", w.DWORD), ("biSizeImage", w.DWORD),
                ("biXPelsPerMeter", w.LONG), ("biYPelsPerMeter", w.LONG),
                ("biClrUsed", w.DWORD), ("biClrImportant", w.DWORD)]


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", _BITMAPINFOHEADER), ("bmiColors", w.DWORD * 3)]


def _find_window(agent: str) -> int:
    """该执行体最大的可见顶层窗口句柄；没有返回 0。"""
    want = (_IMAGES.get(agent) or "").lower()
    if not want:
        return 0
    best = [0, 0]

    def cb(hwnd, _lp):
        if not _u32.IsWindowVisible(hwnd):
            return True
        pid = w.DWORD()
        _u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        _k32.OpenProcess.restype = ctypes.c_void_p
        h = _k32.OpenProcess(0x1000, False, pid.value)
        if not h:
            return True
        try:
            buf = ctypes.create_unicode_buffer(512)
            size = w.DWORD(512)
            if not _k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                return True
            if not buf.value.lower().endswith("\\" + want):
                return True
        finally:
            _k32.CloseHandle(ctypes.c_void_p(h))
        r = w.RECT()
        _u32.GetWindowRect(hwnd, ctypes.byref(r))
        area = (r.right - r.left) * (r.bottom - r.top)
        if area > best[1]:
            best[0], best[1] = hwnd, area
        return True

    proto = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)
    _u32.EnumWindows(proto(cb), 0)
    return best[0]


def _print_window(hwnd: int):
    """Win32 PrintWindow 截图；失败/空白返回 None。"""
    if Image is None or not hwnd:
        return None
    r = w.RECT()
    if not _u32.GetWindowRect(hwnd, ctypes.byref(r)):
        return None
    wd, ht = r.right - r.left, r.bottom - r.top
    if wd < 50 or ht < 50 or wd * ht > 40_000_000:
        return None
    # 64 位下 HDC/HBITMAP/HGDIOBJ 都是指针型句柄：必须声明成 c_void_p，
    # 否则被截成 32 位后拿到的是坏句柄（与 win32_compat 的 GlobalLock 同一个坑）
    _u32.GetWindowDC.restype = ctypes.c_void_p
    _u32.GetWindowDC.argtypes = [w.HWND]
    _u32.ReleaseDC.argtypes = [w.HWND, ctypes.c_void_p]
    _u32.PrintWindow.argtypes = [w.HWND, ctypes.c_void_p, ctypes.c_uint]
    _g32.CreateCompatibleDC.restype = ctypes.c_void_p
    _g32.CreateCompatibleDC.argtypes = [ctypes.c_void_p]
    _g32.CreateCompatibleBitmap.restype = ctypes.c_void_p
    _g32.CreateCompatibleBitmap.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
    _g32.SelectObject.restype = ctypes.c_void_p
    _g32.SelectObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    _g32.DeleteObject.argtypes = [ctypes.c_void_p]
    _g32.DeleteDC.argtypes = [ctypes.c_void_p]
    _g32.GetDIBits.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint,
                               ctypes.c_uint, ctypes.c_void_p,
                               ctypes.POINTER(_BITMAPINFO), ctypes.c_uint]
    hdc = _u32.GetWindowDC(hwnd)
    if not hdc:
        return None
    mdc = _g32.CreateCompatibleDC(hdc)
    bmp = _g32.CreateCompatibleBitmap(hdc, wd, ht)
    old = _g32.SelectObject(mdc, bmp)
    try:
        if not _u32.PrintWindow(hwnd, mdc, 2):  # PW_RENDERFULLCONTENT
            return None
        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = wd
        bmi.bmiHeader.biHeight = -ht  # 自上而下
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = 0  # BI_RGB
        buf = ctypes.create_string_buffer(wd * ht * 4)
        got = _g32.GetDIBits(mdc, bmp, 0, ht, buf, ctypes.byref(bmi), 0)
        if got != ht:
            return None
        return Image.frombuffer("RGB", (wd, ht), buf, "raw", "BGRX", 0, 1)
    finally:
        _g32.SelectObject(mdc, old)
        _g32.DeleteObject(bmp)
        _g32.DeleteDC(mdc)
        _u32.ReleaseDC(hwnd, hdc)


async def _cdp_url(agent: str):
    try:
        if agent == "workbuddy":
            import cdp_driver
            return await cdp_driver._page()
        if agent == "workbuddy-ai":
            import workbuddy_ai_driver
            return await workbuddy_ai_driver._page()
        if agent == "trae":
            import trae_driver
            return await trae_driver._page_url()
        if agent == "doubao":
            import doubao_driver
            return doubao_driver._chat_url()
        if agent == "codebuddy":
            import codebuddy_driver
            pages = codebuddy_driver._http_list() or []
            page = next((p for p in pages if p.get("type") == "page"
                         and p.get("webSocketDebuggerUrl")), None)
            return (page or {}).get("webSocketDebuggerUrl")
    except Exception:
        return None
    return None


async def _cdp_capture(url: str):
    import websockets
    async with websockets.connect(url, open_timeout=10,
                                  max_size=64 * 1024 * 1024) as ws:
        await ws.send(json.dumps({"id": 1, "method": "Page.captureScreenshot",
                                  "params": {"format": "png"}}))
        while True:
            m = json.loads(await asyncio.wait_for(ws.recv(), timeout=15))
            if m.get("id") == 1:
                data = (m.get("result") or {}).get("data")
                if not data or Image is None:
                    return None
                return Image.open(io.BytesIO(base64.b64decode(data)))


def _blank(img) -> bool:
    lo, hi = img.convert("L").getextrema()
    return hi - lo < 8


def _run_coro(coro):
    """在可能已有事件循环的环境里安全跑协程(截图可在 async 上下文里调用)。"""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    import threading
    box = {}

    def _go():
        try:
            box["v"] = asyncio.run(coro)
        except Exception as e:  # pragma: no cover - 取决于环境
            box["e"] = e

    t = threading.Thread(target=_go, daemon=True)
    t.start()
    t.join(30)
    if box.get("e"):
        raise box["e"]
    return box.get("v")


def capture(agent: str):
    """执行体窗口截图（PIL.Image）；截不到/空白返回 None。"""
    img = None
    if agent not in _GUI_ONLY:
        try:
            url = _run_coro(_cdp_url(agent))
            if url:
                img = _run_coro(_cdp_capture(url))
        except Exception:
            img = None
        if img is not None and _blank(img):
            img = None
    if img is None:
        try:
            img = _print_window(_find_window(agent))
        except Exception:
            img = None
        if img is not None and _blank(img):
            img = None
    return img


def _px(region, img):
    """相对比例区域 (x0, y0, x1, y1) → 像素框。"""
    x0, y0, x1, y1 = region
    return (int(img.width * x0), int(img.height * y0),
            int(img.width * x1), int(img.height * y1))


def read(img, region=None, scale: int = 1, timeout: float = 30.0):
    """对一张截图（或其局部）做 OCR；OCR 不可用返回 None。"""
    if img is None:
        return None
    crop = img.crop(_px(region, img)) if region else img
    if scale != 1:
        crop = crop.resize((crop.width * scale, crop.height * scale), _RESAMPLE)
    return win_ocr.read_image(crop, timeout=timeout)


def find(img, text: str, region=None, scales=(1, 2)):
    """截图里定位 text（整串相等，忽略大小写/标点）；没有或 OCR 不可用返回 None。"""
    if not img or not text:
        return None
    crop = img.crop(_px(region, img)) if region else img
    for s in scales:
        frame = crop if s == 1 else crop.resize(
            (crop.width * s, crop.height * s), _RESAMPLE)
        words = win_ocr.read_image(frame, timeout=30.0)
        if words and win_ocr.find_text(words, text):
            box = win_ocr.find_text(words, text)
            return tuple(int(v / s) for v in box)
    return None


def save(img, folder, name: str):
    """证据图落盘。name 只允许字母数字与 _.-（不含路径分隔符）；返回路径或 None。"""
    if img is None or not folder or not _SAFE_NAME.match(name or ""):
        return None
    p = Path(folder)
    p.mkdir(parents=True, exist_ok=True)
    out = p / name
    try:
        img.save(out, format="PNG")
    except Exception:
        return None
    return str(out)


def look(agent: str, texts, region=None, scales=(1, 2), save_dir=None, tag=""):
    """截图 + OCR，检查 texts 是否真的出现在执行体画面上。

    返回 {shot, ocr, hit, miss, lines}:
      shot  证据截图路径（没给 save_dir 则为 None）
      ocr   True=OCR 可用；None=截图失败或 OCR 不可用（必须按“未校验”处理）
      hit / miss  画面上找到 / 没找到的文本（整串相等，忽略大小写与标点）
      lines 1 倍图识别出的文本行（留档，便于人工复核）
    """
    res = {"shot": None, "ocr": None, "hit": [], "miss": list(texts), "lines": []}
    want = [t for t in texts if t]
    try:
        img = capture(agent)
    except Exception:
        img = None
    if img is None:
        return res
    if save_dir and tag:
        res["shot"] = save(img, save_dir, tag)
    crop = img.crop(_px(region, img)) if region else img
    for s in scales:
        frame = crop if s == 1 else crop.resize(
            (crop.width * s, crop.height * s), _RESAMPLE)
        words = win_ocr.read_image(frame, timeout=30.0)
        if words is None:
            continue
        res["ocr"] = True
        if s == 1:
            res["lines"] = [ln["text"] for ln in win_ocr.lines(words)][:80]
        for t in want:
            if t not in res["hit"] and win_ocr.find_text(words, t):
                res["hit"].append(t)
        if len(res["hit"]) == len(want):
            break
    res["miss"] = [t for t in want if t not in res["hit"]]
    return res


if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    for a in (sys.argv[1:] or list(AGENTS)):
        t0 = time.time()
        r = look(a, [], save_dir="build", tag="vision_%s.png" % a)
        print("%-10s shot=%s ocr=%s lines=%d %.1fs" % (
            a, r["shot"], r["ocr"], len(r["lines"]), time.time() - t0))
