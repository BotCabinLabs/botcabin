# -*- coding: utf-8 -*-
"""winproc.py —— 窗口/进程探测共享件(执行体 visibility 数据源,2026-11-26)。"""
import ctypes
import os
import subprocess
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


class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_void_p),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", wintypes.LONG),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]


def pids_of(image_name: str) -> list[int]:
    """按映像名精确列出 PID(Toolhelp 快照,不拉起 tasklist/控制台)。"""
    if not image_name or os.name != "nt":
        return []
    TH32CS_SNAPPROCESS = 0x00000002
    k32 = kernel32
    k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    k32.Process32FirstW.argtypes = [wintypes.HANDLE,
                                    ctypes.POINTER(_PROCESSENTRY32W)]
    k32.Process32FirstW.restype = wintypes.BOOL
    k32.Process32NextW.argtypes = [wintypes.HANDLE,
                                   ctypes.POINTER(_PROCESSENTRY32W)]
    k32.Process32NextW.restype = wintypes.BOOL
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.CloseHandle.restype = wintypes.BOOL
    snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snap or snap == wintypes.HANDLE(-1).value:
        return []
    want = str(image_name).lower()
    out = []
    try:
        entry = _PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
        if k32.Process32FirstW(snap, ctypes.byref(entry)):
            while True:
                if str(entry.szExeFile or "").lower() == want:
                    out.append(int(entry.th32ProcessID))
                if not k32.Process32NextW(snap, ctypes.byref(entry)):
                    break
    finally:
        try:
            k32.CloseHandle(snap)
        except Exception:
            pass
    return out


def kill_image(image_name: str) -> int:
    """结束映像名匹配的所有进程(无控制台)。返回结束个数。"""
    n = 0
    k32 = kernel32
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    k32.TerminateProcess.restype = wintypes.BOOL
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.CloseHandle.restype = wintypes.BOOL
    for pid in pids_of(image_name):
        h = k32.OpenProcess(0x0001, False, pid)  # PROCESS_TERMINATE
        if not h:
            continue
        try:
            if k32.TerminateProcess(h, 1):
                n += 1
        finally:
            k32.CloseHandle(h)
    return n


def suppress_child_consoles() -> None:
    """让本进程后续所有 subprocess 调用默认带 CREATE_NO_WINDOW。

    桥此前只靠 launcher/desktop_shell 打补丁; 直接由 pythonw 启动的源码桥
    未经过外壳, tasklist/taskkill 等短命令会弹 conhost 黑框(实测用户反馈)。
    DETACHED_PROCESS/CREATE_NEW_CONSOLE 调用不叠加(Windows 语义互斥)。
    """
    if os.name != "nt" or getattr(subprocess, "_bc_no_window", False):
        return
    Base = subprocess.Popen
    DETACHED = 0x00000008
    NEW_CONSOLE = 0x00000010
    NO_WINDOW = 0x08000000

    class _NoWindowPopen(Base):
        def __init__(self, *args, **kwargs):
            flags = int(kwargs.get("creationflags") or 0)
            if not (flags & (DETACHED | NEW_CONSOLE)):
                kwargs["creationflags"] = flags | NO_WINDOW
            super().__init__(*args, **kwargs)

    subprocess.Popen = _NoWindowPopen
    subprocess._bc_no_window = True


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
