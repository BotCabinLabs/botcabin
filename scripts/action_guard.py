# -*- coding: utf-8 -*-
"""action_guard.py —— 键鼠自动化中的用户打断检测与附件回显校验。

2026-12-19 用户要求: 本地 GUI 操作期间用户接管键鼠、窗口切前台时，任务
不能假装成功，也不能把“对话框已关闭”误当成“附件已上传”。本模块提供:

  · UserInterrupted / AttachmentNotVisible 结构化异常；
  · is_user_interruption()：统一判断错误文本是否属于用户打断；
  · dom_count_js() / dom_attachment_count() / wait_attachment_visible()：
    在页面 DOM（含 CodeBuddy iframe）里按文件名特征计数，验证附件芯片确实
    出现在输入框；发送前必须通过该校验，失败则不发送并给出 ATTACH_FAIL。
"""
from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path

INTERRUPT_RE = re.compile(
    r"用户打断|被用户打断|检测到用户|用户正在操作|用户接管|用户操作中断|"
    r"前台被切换|窗口被切换|输入时前台|用户切换窗口|用户操作打断"
)


class UserInterrupted(RuntimeError):
    """检测到用户正在操作桌面，自动化已安全让出。"""
    code = "USER_INTERRUPTED"


class AttachmentNotVisible(RuntimeError):
    """原生对话框已关闭，但输入框里没有出现附件回显。"""
    code = "ATTACH_FAIL"


def is_user_interruption(msg: str) -> bool:
    return bool(INTERRUPT_RE.search(str(msg or "")))


def require_foreground(get_foreground, hwnd, context: str = "键鼠操作") -> None:
    """前台归属不是目标任务窗口时立即抛出 UserInterrupted。"""
    try:
        fg = get_foreground()
    except Exception as e:
        raise UserInterrupted("检测到用户操作：无法确认前台窗口 %s" % str(e)[:80])
    if fg != hwnd:
        raise UserInterrupted(
            "检测到用户操作：%s 前前台已切换到其他窗口，已安全让出" % context)


def foreground_is_image(keys) -> bool:
    """当前 OS 前台窗口是否属于指定进程映像(如 workbuddy/codebuddy)。

    用于决定是否允许 L2 原生文件对话框兜底: 只有用户本来就在用目标
    客户端时才可弹出，否则绝不从别的窗口抢焦点。
    """
    if isinstance(keys, str):
        keys = (keys,)
    keys = tuple(str(k).lower() for k in (keys or ()) if k)
    if not keys:
        return False
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        k32 = ctypes.windll.kernel32
        h = int(user32.GetForegroundWindow() or 0)
        if not h:
            return False
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(wintypes.HWND(h), ctypes.byref(pid))
        if not pid.value:
            return False
        ph = k32.OpenProcess(0x1000, False, int(pid.value))
        if not ph:
            return False
        try:
            buf = ctypes.create_unicode_buffer(1024)
            size = ctypes.c_ulong(1024)
            if not k32.QueryFullProcessImageNameW(ph, 0, buf, ctypes.byref(size)):
                return False
            low = buf.value.replace("\\", "/").rsplit("/", 1)[-1].lower()
            return any(k in low for k in keys)
        finally:
            k32.CloseHandle(ph)
    except Exception:
        return False


def attachment_needle(filename: str) -> str:
    """取文件名的高辨识度前缀（兼容芯片截断显示，去空白后计数）。"""
    name = Path(str(filename or "")).name
    norm = re.sub(r"\s+", "", name)
    if not norm:
        return ""
    stem = norm.rsplit(".", 1)[0] if "." in norm else norm
    if len(stem) >= 3:
        return stem[:12]
    return norm[:12]


def count_text_occurrences(text: str, needle: str) -> int:
    if not needle:
        return 0
    n = 0
    start = 0
    while True:
        i = (text or "").find(needle, start)
        if i < 0:
            return n
        n += 1
        start = i + len(needle)


def dom_count_js(needle: str) -> str:
    """生成计数表达式；同时覆盖主文档与 CodeBuddy 的 frame[0]。"""
    return r"""
      (() => {
        const k = __NEEDLE__;
        if (!k) return 0;
        const norm = s => (s || "").replace(/\s+/g, "");
        const texts = [document.body ? (document.body.innerText || "") : ""];
        try {
          const f = window.frames && window.frames[0];
          if (f && f.document && f.document.body) {
            texts.push(f.document.body.innerText || "");
          }
        } catch (e) {}
        let n = 0;
        for (const raw of texts) {
          const t = norm(raw);
          let i = 0;
          while ((i = t.indexOf(k, i)) >= 0) { n++; i += k.length; }
        }
        return n;
      })()
    """.replace("__NEEDLE__", json.dumps(needle, ensure_ascii=False))


async def dom_attachment_count(ws, eval_fn, filename: str) -> int:
    needle = attachment_needle(filename)
    if not needle:
        return 0
    try:
        raw = await eval_fn(ws, dom_count_js(needle))
        return int(raw or 0)
    except Exception:
        return 0


async def wait_attachment_visible(ws, eval_fn, filename: str, *,
                                  before: int | None = None,
                                  timeout: float = 5.0,
                                  interval: float = 0.5) -> bool:
    """等待附件特征出现数严格大于 before（默认先现场取基线）。"""
    needle = attachment_needle(filename)
    if not needle:
        return False
    if before is None:
        before = await dom_attachment_count(ws, eval_fn, filename)
    deadline = asyncio.get_event_loop().time() + max(0.1, float(timeout))
    while True:
        now = await dom_attachment_count(ws, eval_fn, filename)
        if now > int(before):
            return True
        if asyncio.get_event_loop().time() >= deadline:
            return False
        await asyncio.sleep(interval)
