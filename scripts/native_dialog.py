# -*- coding: utf-8 -*-
"""native_dialog.py —— Windows 原生文件对话框自动化（附件上传用）。

Electron 系执行体（CodeBuddy/Trae/Qoder/WorkBuddy/豆包）的「添加文件」最终都
弹系统 #32770 对话框，不会在 DOM 里留下 input[type=file]。CDP 无法操作原生
对话框，这里用 Win32 消息 + 真实键鼠完成：

  find_dialog()       按标题/属主 PID/进程名找可见对话框
  attach_file()       前台 → 点文件名框 → Ctrl+A → Unicode 输入路径 → Enter
  attach_files()      逐个文件重复（每个文件重新点一次「添加文件」）

只用本机窗口消息与 SendInput，不发网络请求；路径由调用方校验存在性。
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as w
import time
from pathlib import Path

_u = ctypes.windll.user32
_k32 = ctypes.windll.kernel32

_EnumProc = ctypes.WINFUNCTYPE(ctypes.c_bool, w.HWND, w.LPARAM)
_OPEN_TITLES = ("打开", "Open", "选择文件", "Select File", "Select Files",
                "Select files as context", "Select file as context")
_OPEN_BUTTONS = ("打开", "Open", "选择", "Select", "打开(&O)", "Open(&O)")


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", w.WORD), ("wScan", w.WORD), ("dwFlags", w.DWORD),
                ("time", w.DWORD), ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong))]


class _INPUT(ctypes.Structure):
    class _I(ctypes.Union):
        _fields_ = [("ki", _KEYBDINPUT), ("pad", ctypes.c_byte * 32)]
    _fields_ = [("type", w.DWORD), ("ii", _I)]


def _text(h) -> str:
    b = ctypes.create_unicode_buffer(512)
    _u.GetWindowTextW(h, b, 512)
    return b.value


def _cls(h) -> str:
    b = ctypes.create_unicode_buffer(128)
    _u.GetClassNameW(h, b, 128)
    return b.value


def _pid(h) -> int:
    p = w.DWORD()
    _u.GetWindowThreadProcessId(h, ctypes.byref(p))
    return int(p.value)


def _visible(h) -> bool:
    return bool(_u.IsWindowVisible(h))


def _pid_image(pid: int) -> str:
    """进程完整路径（失败返回空串）。"""
    h = _k32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        size = w.DWORD(2048)
        buf = ctypes.create_unicode_buffer(size.value)
        if _k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return buf.value
        return ""
    finally:
        _k32.CloseHandle(h)


def _children(h):
    out = []

    def cb(ch, l):
        out.append(ch)
        return True

    _u.EnumChildWindows(h, _EnumProc(cb), 0)
    return out


def _rect(h):
    r = w.RECT()
    _u.GetWindowRect(h, ctypes.byref(r))
    return r


def find_dialog(pid: int | None = None, timeout: float = 10.0,
                image: str | None = None):
    """等一个可见的打开/选择对话框。

    pid: 精确属主 PID；image: 进程名后缀（如 "CodeBuddy CN.exe"），
    两者都不给则匹配任意进程。
    """
    deadline = time.time() + timeout
    while time.time() < deadline:
        found = []

        def cb(h, l):
            if not (_visible(h) and _cls(h) == "#32770"):
                return True
            if _text(h) not in _OPEN_TITLES:
                return True
            if pid is not None and _pid(h) != pid:
                return True
            if image:
                img = _pid_image(_pid(h)).replace("/", "\\").lower()
                if not img.endswith(image.lower()):
                    return True
            found.append(h)
            return True

        _u.EnumWindows(_EnumProc(cb), 0)
        if found:
            return found[-1]
        time.sleep(0.2)
    return None


def _bring_to_front(hwnd) -> None:
    fg = _u.GetForegroundWindow()
    ft = _u.GetWindowThreadProcessId(fg, None)
    tt = _u.GetWindowThreadProcessId(hwnd, None)
    attached = False
    try:
        if ft and tt and ft != tt:
            attached = bool(_u.AttachThreadInput(ft, tt, True))
        _u.ShowWindow(hwnd, 9)  # SW_RESTORE
        _u.SetForegroundWindow(hwnd)
        time.sleep(0.25)
    finally:
        if attached:
            _u.AttachThreadInput(ft, tt, False)


class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


def _root(h):
    return _u.GetAncestor(h, 2) if h else 0  # GA_ROOT


def fg_is_dialog(dlg) -> bool:
    """对话框(或其子控件)是否就是当前前台窗口。

    键盘事件(keybd_event/SendInput)只发给前台窗口 —— 对话框不在前台时
    路径和回车会被敲进别的应用(2026-12-12 实测: QwenWork 在前台时给 Trae
    挂附件, 对话框没抢到前台)。输入前必须过这一关。
    """
    fg = _u.GetForegroundWindow()
    return bool(fg) and _root(fg) == dlg


def point_in_dialog(dlg, x: int, y: int) -> bool:
    """屏幕点上的窗口是否属于这个对话框(避免点到盖在上面的别的窗口)。"""
    h = _u.WindowFromPoint(_POINT(int(x), int(y)))
    return bool(h) and _root(h) == dlg


def _click(x: int, y: int) -> None:
    _u.SetCursorPos(int(x), int(y))
    time.sleep(0.08)
    _u.mouse_event(2, 0, 0, 0, 0)  # LEFTDOWN
    _u.mouse_event(4, 0, 0, 0, 0)  # LEFTUP
    time.sleep(0.15)


def _key(vk: int, up: bool = False) -> None:
    _u.keybd_event(vk, 0, 2 if up else 0, 0)
    time.sleep(0.03)


def _ctrl_a() -> None:
    _key(0x11)  # CTRL down
    _key(0x41)  # A down
    _key(0x41, True)
    _key(0x11, True)


def _type_unicode(text: str) -> None:
    inp = _INPUT()
    inp.type = 1  # INPUT_KEYBOARD
    for ch in text:
        inp.ii.ki = _KEYBDINPUT(0, ord(ch), 0x0004, 0, None)  # UNICODE
        _u.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT))
        time.sleep(0.008)


def _filename_edit(dlg):
    edits = [h for h in _children(dlg) if _cls(h) == "Edit"]
    for h in edits:
        if _u.GetDlgCtrlID(h) == 1148:
            return h
    def width(h):
        r = _rect(h)
        return r.right - r.left
    return max(edits, key=width) if edits else None


def _accept_button(dlg):
    """找确认按钮(兼容「打开(O)」「Open(&O)」「确定」等不同本地化/快捷键文案)。"""
    for h in _children(dlg):
        if _cls(h) != "Button":
            continue
        txt = _text(h).strip()
        if txt in _OPEN_BUTTONS:
            return h
        import re as _re
        base = _re.sub(r"[\(（].*?[\)）]", "", txt).replace("&", "").strip().lower()
        if base in ("打开", "open", "选择", "select", "确定", "ok"):
            return h
    return None


def _control_text(h) -> str:
    buf = ctypes.create_unicode_buffer(1024)
    try:
        _u.SendMessageW(h, 0x000D, 1024, ctypes.addressof(buf))
        return buf.value
    except Exception:
        return ""


def _set_control_text(h, text: str) -> bool:
    try:
        buf = ctypes.create_unicode_buffer(text)
        _u.SendMessageW(h, 0x000C, 0, ctypes.addressof(buf))
        return True
    except Exception:
        return False


try:
    _u.SendMessageW.argtypes = [w.HWND, w.UINT, w.WPARAM, w.LPARAM]
    _u.SendMessageW.restype = w.LPARAM
except Exception:
    pass


def _dialog_gone(dlg, timeout: float = 4.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not _u.IsWindow(dlg) or not _visible(dlg):
            return True
        time.sleep(0.15)
    return False


def _ensure_dialog_foreground(dlg) -> bool:
    """把对话框置前并**验证**它真的在前台。

    SetForegroundWindow 会被系统的前台锁拒绝(调用方不是前台进程时)。
    兜底: 点一下对话框自己的标题栏(真实点击可激活窗口), 点之前先确认该点
    属于对话框。两步都不行就返回 False —— 调用方必须放弃输入。
    """
    _bring_to_front(dlg)
    if fg_is_dialog(dlg):
        return True
    r = _rect(dlg)
    tx, ty = (r.left + r.right) // 2, r.top + 14
    if ty < r.top + 6:
        ty = r.top + 10
    if point_in_dialog(dlg, tx, ty):
        _click(tx, ty)
        time.sleep(0.35)
    return fg_is_dialog(dlg)


def attach_file(path, pid: int | None = None, image: str | None = None,
                timeout: float = 10.0) -> dict:
    """把已存在文件填进当前打开对话框并确认。

    返回 {ok, dialog, path, error}; 不抛异常，便于驱动降级。
    对话框不在前台/点击点不属于对话框时直接放弃, 绝不把按键发给别的应用。
    """
    p = Path(path)
    if not p.is_file():
        return {"ok": False, "error": "file not found: %s" % p}
    dlg = find_dialog(pid=pid, timeout=timeout, image=image)
    if not dlg:
        return {"ok": False, "error": "open dialog not found"}
    if not _ensure_dialog_foreground(dlg):
        cancel_dialog(dlg)
        return {"ok": False, "dialog": dlg,
                "error": "对话框未能置前, 已取消(避免把路径输入其它应用)"}
    ed = _filename_edit(dlg)
    if not ed:
        cancel_dialog(dlg)
        return {"ok": False, "dialog": dlg, "error": "filename edit not found"}
    r = _rect(ed)
    ex, ey = (r.left + r.right) // 2, (r.top + r.bottom) // 2
    if not fg_is_dialog(dlg):
        cancel_dialog(dlg)
        return {"ok": False, "dialog": dlg, "error": "对话框失去前台, 已取消"}
    # 点一下文件名框取得焦点; 该点被别的窗口盖住时不点(打开对话框默认焦点
    # 就在文件名框, 直接输入即可)
    if point_in_dialog(dlg, ex, ey):
        _click(ex, ey)
    _ctrl_a()
    target = str(p.resolve())
    _type_unicode(target)
    time.sleep(0.45)
    if not fg_is_dialog(dlg):
        # 输入途中前台被换走: 尝试把对话框重新置前；仍失败才取消(绝不把按键发给别的应用)
        if not _ensure_dialog_foreground(dlg):
            cancel_dialog(dlg)
            return {"ok": False, "dialog": dlg,
                    "error": "输入路径时前台被切换, 已取消"}
    # 2026-12-19 实机: 个别 Electron 文件框键盘输入后未真正落入文件名编辑框/未提交，
    # 用 WM_GETTEXT 校验并以 WM_SETTEXT 兜底，再通过按钮/IDOK 多个路径提交。
    cur_txt = _control_text(ed)
    if cur_txt.strip().strip('"') != target:
        _set_control_text(ed, target)
        time.sleep(0.25)
    if not fg_is_dialog(dlg):
        if not _ensure_dialog_foreground(dlg):
            cancel_dialog(dlg)
            return {"ok": False, "dialog": dlg,
                    "error": "提交路径前对话框不在前台, 已取消"}
    _key(0x0D)  # Enter
    _key(0x0D, True)
    if _dialog_gone(dlg, 2.5):
        return {"ok": True, "dialog": dlg, "path": target}
    # 兜底 1：真实点击「选择/打开」确认按钮
    btn = _accept_button(dlg)
    if btn:
        if not fg_is_dialog(dlg):
            _ensure_dialog_foreground(dlg)
        br = _rect(btn)
        bx, by = (br.left + br.right) // 2, (br.top + br.bottom) // 2
        if fg_is_dialog(dlg) and point_in_dialog(dlg, bx, by):
            _click(bx, by)
            if _dialog_gone(dlg, 2.5):
                return {"ok": True, "dialog": dlg, "path": target}
    # 兜底 2：对已确认属主对话框发送 IDOK（不向其他应用发键）
    try:
        _set_control_text(ed, target)
        _u.PostMessageW(dlg, 0x0111, 1, 0)  # WM_COMMAND IDOK
        if _dialog_gone(dlg, 2.5):
            return {"ok": True, "dialog": dlg, "path": target}
    except Exception:
        pass
    # 兜底 3：再发一次 Enter
    if fg_is_dialog(dlg):
        _key(0x0D)
        _key(0x0D, True)
        if _dialog_gone(dlg, 1.5):
            return {"ok": True, "dialog": dlg, "path": target}
    cancel_dialog(dlg)
    return {"ok": False, "dialog": dlg,
            "error": "dialog did not close after path input"}


def attach_files(paths, pid: int | None = None, image: str | None = None,
                 timeout: float = 10.0) -> dict:
    """逐个附件确认；返回 {ok, attached, failed}。"""
    attached, failed = [], []
    for p in paths:
        r = attach_file(p, pid=pid, image=image, timeout=timeout)
        if r.get("ok"):
            attached.append(str(p))
        else:
            failed.append({"path": str(p), "error": r.get("error")})
    return {"ok": not failed, "attached": attached, "failed": failed}


def cancel_dialog(dlg) -> None:
    if not dlg:
        return
    _u.PostMessageW(dlg, 0x0100, 0x1B, 0)  # WM_KEYDOWN ESC
    _u.PostMessageW(dlg, 0x0101, 0x1B, 0)  # WM_KEYUP ESC
