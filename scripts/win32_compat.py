# -*- coding: utf-8 -*-
"""win32_compat.py —— 用 ctypes 实现 pywin32 的一小撮接口。

离线完整包只内置 websockets(pywin32 不打进运行时, 体积与 DLL 依赖都不值得),
而 QwenWork 的 GUI 驱动需要窗口枚举/键鼠/剪贴板。这里按驱动实际用到的
子集, 分别提供 win32api / win32gui / win32con / win32clipboard / win32process
五个同名对象, 供 `try: import win32api ... except ImportError: from win32_compat import ...`
降级使用。开发机上装了 pywin32 时仍走原库, 行为一致。

只做本机窗口/输入/剪贴板操作, 不发网络请求。
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as w

_u = ctypes.windll.user32
_k = ctypes.windll.kernel32
_psapi = ctypes.windll.psapi

# 64 位下必须显式声明句柄类返回值, 否则默认 c_int 会把句柄截断(GlobalLock
# 会因此失败)。这里只声明本模块用到的函数。
_HANDLE = ctypes.c_void_p
_k.OpenProcess.argtypes = (w.DWORD, w.BOOL, w.DWORD)
_k.OpenProcess.restype = _HANDLE
_k.CloseHandle.argtypes = (_HANDLE,)
_k.CloseHandle.restype = w.BOOL
_k.OpenProcess.restype = _HANDLE
_k.GlobalAlloc.argtypes = (w.UINT, ctypes.c_size_t)
_k.GlobalAlloc.restype = _HANDLE
_k.GlobalLock.argtypes = (_HANDLE,)
_k.GlobalLock.restype = _HANDLE
_k.GlobalUnlock.argtypes = (_HANDLE,)
_k.GlobalUnlock.restype = w.BOOL
_k.GlobalFree.argtypes = (_HANDLE,)
_k.GlobalFree.restype = _HANDLE
_u.OpenClipboard.argtypes = (w.HWND,)
_u.OpenClipboard.restype = w.BOOL
_u.EmptyClipboard.restype = w.BOOL
_u.SetClipboardData.argtypes = (w.UINT, _HANDLE)
_u.SetClipboardData.restype = _HANDLE
_u.GetClipboardData.argtypes = (w.UINT,)
_u.GetClipboardData.restype = _HANDLE
_u.GetWindowTextLengthW.argtypes = (w.HWND,)
_u.GetWindowTextLengthW.restype = ctypes.c_int
_u.GetWindowLongW.restype = ctypes.c_long
_psapi.GetModuleFileNameExW.argtypes = (_HANDLE, _HANDLE, w.LPWSTR, w.DWORD)
_psapi.GetModuleFileNameExW.restype = w.DWORD

# WINFUNCTYPE 回调(驱动里 cb(hwnd, extra) 返回 True 继续枚举)
_EnumProc = ctypes.WINFUNCTYPE(ctypes.c_bool, w.HWND, w.LPARAM)

_PROCESS_QUERY_INFORMATION = 0x0400
_PROCESS_VM_READ = 0x0010
_GA_ROOT = 2


class _win32con:
    SW_HIDE = 0
    SW_MINIMIZE = 6
    SW_RESTORE = 9
    MOUSEEVENTF_LEFTDOWN = 0x0002
    MOUSEEVENTF_LEFTUP = 0x0004
    MOUSEEVENTF_RIGHTDOWN = 0x0008
    MOUSEEVENTF_RIGHTUP = 0x0010


win32con = _win32con()


class _win32api:
    @staticmethod
    def OpenProcess(access, inherit, pid):
        h = _k.OpenProcess(int(access), bool(inherit), int(pid))
        if not h:
            raise OSError("OpenProcess failed: pid=%s err=%s"
                          % (pid, ctypes.get_last_error()))
        return int(h)

    @staticmethod
    def CloseHandle(h):
        return bool(_k.CloseHandle(int(h)))

    @staticmethod
    def keybd_event(vk, scan, flags, extra):
        _u.keybd_event(int(vk) & 0xFF, int(scan) & 0xFF, int(flags), 0)

    @staticmethod
    def SetCursorPos(pt):
        x, y = pt
        return bool(_u.SetCursorPos(int(x), int(y)))

    @staticmethod
    def mouse_event(flags, dx, dy, data, extra):
        _u.mouse_event(int(flags), int(dx), int(dy), int(data), 0)


win32api = _win32api()


class _win32process:
    @staticmethod
    def GetWindowThreadProcessId(hwnd):
        pid = w.DWORD()
        tid = _u.GetWindowThreadProcessId(int(hwnd), ctypes.byref(pid))
        return int(tid), int(pid.value)

    @staticmethod
    def GetModuleFileNameEx(handle, module=None):
        buf = ctypes.create_unicode_buffer(2048)
        n = ctypes.windll.psapi.GetModuleFileNameExW(
            int(handle), None, buf, len(buf))
        if not n:
            return ""
        return buf.value


win32process = _win32process()


class _win32gui:
    @staticmethod
    def EnumWindows(cb, extra):
        return bool(_u.EnumWindows(_EnumProc(cb), int(extra)))

    @staticmethod
    def IsWindowVisible(hwnd):
        return bool(_u.IsWindowVisible(int(hwnd)))

    @staticmethod
    def IsIconic(hwnd):
        return bool(_u.IsIconic(int(hwnd)))

    @staticmethod
    def GetWindowText(hwnd):
        n = _u.GetWindowTextLengthW(int(hwnd))
        buf = ctypes.create_unicode_buffer(n + 2)
        _u.GetWindowTextW(int(hwnd), buf, n + 2)
        return buf.value

    @staticmethod
    def GetClassName(hwnd):
        buf = ctypes.create_unicode_buffer(256)
        _u.GetClassNameW(int(hwnd), buf, 256)
        return buf.value

    @staticmethod
    def GetWindowRect(hwnd):
        r = w.RECT()
        if not _u.GetWindowRect(int(hwnd), ctypes.byref(r)):
            raise OSError("GetWindowRect failed: hwnd=%s" % hwnd)
        return (int(r.left), int(r.top), int(r.right), int(r.bottom))

    @staticmethod
    def GetForegroundWindow():
        return int(_u.GetForegroundWindow())

    @staticmethod
    def ShowWindow(hwnd, cmd):
        return bool(_u.ShowWindow(int(hwnd), int(cmd)))

    @staticmethod
    def BringWindowToTop(hwnd):
        return bool(_u.BringWindowToTop(int(hwnd)))

    @staticmethod
    def SetForegroundWindow(hwnd):
        return bool(_u.SetForegroundWindow(int(hwnd)))

    @staticmethod
    def GetAncestor(hwnd, flags=_GA_ROOT):
        return int(_u.GetAncestor(int(hwnd), int(flags)))

    @staticmethod
    def WindowFromPoint(pt):
        x, y = pt
        return int(_u.WindowFromPoint(w.POINT(int(x), int(y))))


win32gui = _win32gui()


class _win32clipboard:
    CF_UNICODETEXT = 13
    _GMEM_MOVEABLE = 0x0002

    def OpenClipboard(self):
        if not _u.OpenClipboard(None):
            raise OSError("OpenClipboard failed")

    def EmptyClipboard(self):
        if not _u.EmptyClipboard():
            raise OSError("EmptyClipboard failed")

    def CloseClipboard(self):
        _u.CloseClipboard()

    def SetClipboardData(self, fmt, text):
        data = ctypes.create_unicode_buffer(text)
        size = ctypes.sizeof(data)
        h = _k.GlobalAlloc(self._GMEM_MOVEABLE, size)
        if not h:
            raise OSError("GlobalAlloc failed")
        p = _k.GlobalLock(h)
        if not p:
            _k.GlobalFree(h)
            raise OSError("GlobalLock failed")
        try:
            ctypes.memmove(p, ctypes.byref(data), size)
        finally:
            _k.GlobalUnlock(h)
        if not _u.SetClipboardData(int(fmt), h):
            _k.GlobalFree(h)
            raise OSError("SetClipboardData failed")
        return h  # 所有权已交给系统

    def GetClipboardData(self, fmt):
        h = _u.GetClipboardData(int(fmt))
        if not h:
            return ""
        p = _k.GlobalLock(h)
        if not p:
            return ""
        try:
            return ctypes.wstring_at(p)
        finally:
            _k.GlobalUnlock(h)


win32clipboard = _win32clipboard()
