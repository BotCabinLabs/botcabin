# -*- coding: utf-8 -*-
"""winproc.py —— 窗口/进程探测共享件(执行体 visibility 数据源,2026-11-26)。"""
import ctypes
from ctypes import wintypes

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32
psapi = ctypes.windll.psapi
ENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)


def proc_running(image_name: str) -> bool:
    """进程是否在跑(按映像名精确匹配,如 Doubao.exe)。"""
    k32 = ctypes.windll.kernel32
    arr = (ctypes.c_ulong * 4096)()
    cb = ctypes.c_ulong()
    if not psapi.EnumProcesses(ctypes.byref(arr), ctypes.sizeof(arr),
                               ctypes.byref(cb)):
        return False
    want = "\\" + image_name.lower()
    for i in range(cb.value // ctypes.sizeof(ctypes.c_ulong)):
        pid = arr[i]
        if not pid:
            continue
        h = k32.OpenProcess(0x1000, False, pid)
        if not h:
            continue
        try:
            buf = ctypes.create_unicode_buffer(512)
            size = wintypes.DWORD(512)
            if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                if buf.value.lower().endswith(want):
                    return True
        finally:
            k32.CloseHandle(h)
    return False


def find_window(image_substring: str) -> int:
    """最大可见顶层窗口(映像名含子串);无则 0。"""
    result = []

    def cb(hwnd, _lp):
        if not user32.IsWindowVisible(hwnd):
            return True
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        h = kernel32.OpenProcess(0x1000, False, pid.value)
        if not h:
            return True
        try:
            buf = ctypes.create_unicode_buffer(512)
            sz = wintypes.DWORD(512)
            if not kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(sz)):
                return True
            if image_substring.lower() not in buf.value.lower():
                return True
        finally:
            kernel32.CloseHandle(h)
        r = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(r))
        if (r.right - r.left) > 200 and (r.bottom - r.top) > 200:
            result.append(hwnd)
        return True

    user32.EnumWindows(ENUMPROC(cb), 0)
    return result[0] if result else 0
