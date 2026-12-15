# -*- coding: utf-8 -*-
"""opencode_driver.py —— OpenCode 执行体驱动(magpie 插件生态入口)。

OpenCode(开源编码 agent) + magpie-community 插件 = 40+ 厂商 agent 的
API 级访问(doubao-work/workbuddy/trae/qoder/kimi-work/kiro/cursor…)。
本驱动把它包成桥的标准执行体:

    opencode run -m <provider/model> "<任务文本>"   → stdout 即回复

manifest 模板(plugins/opencode.plugin.json):
  {"name":"opencode","driver":"module:opencode_driver","enabled":true,...}
模型字段: "doubao-work/doubao云电脑" 等(provider/model, 见 opencode models)。

依赖: 用户机器已装 opencode CLI(https://opencode.ai);插件经
  magpie plugin add @magpie-community/doubao-work  (或 opencode.json 挂载)
  登录一次即可。详见 docs/roadmap/MAGPIE-ECOSYSTEM.md。
"""
from __future__ import annotations

import json
import shutil
import subprocess
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
POLL_TIMEOUT = 300
_MODEL: str | None = None


def _oc_exe() -> str | None:
    for name in ("opencode", "opencode.exe"):
        p = shutil.which(name)
        if p:
            return p
    return None


def visibility() -> dict:
    exe = _oc_exe()
    return {"running": bool(exe), "cdp": False, "visible": bool(exe)}


def ensure() -> str:
    """OpenCode 是 CLI: 存在即就绪。"""
    if _oc_exe():
        return "cli-ready"
    raise RuntimeError(
        "未找到 opencode CLI(https://opencode.ai 安装;插件经 magpie plugin add)")


def select_model(name: str) -> str:
    """记录本轮模型;真正传给 opencode run 的 -m。"""
    global _MODEL
    _MODEL = str(name or "").strip() or None
    return f"model queued: {_MODEL or '(default)'}"


def send_and_collect(text: str, timeout: float = POLL_TIMEOUT,
                     model: str | None = None) -> str:
    """跑一条任务: opencode run -m <model> <text> → stdout 即回复。"""
    global _MODEL
    exe = _oc_exe()
    if not exe:
        raise RuntimeError("opencode CLI 未安装(https://opencode.ai)")
    use_model = model or _MODEL
    argv = [exe, "run"]
    if use_model:
        argv += ["-m", use_model]
    argv.append(text)
    r = subprocess.run(argv, capture_output=True, text=True,
                       timeout=timeout, encoding="utf-8", errors="replace")
    out = (r.stdout or "").strip()
    if not out and r.stderr:
        raise RuntimeError("opencode 无输出: %s" % r.stderr.strip()[:200])
    return out


# 兼容桥调用签名
def send_and_collect_model(text: str, timeout: float = POLL_TIMEOUT,
                           model: str | None = None) -> str:
    return send_and_collect(text, timeout=timeout, model=model)


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    print("opencode:", _oc_exe() or "(未安装)")
    if _oc_exe():
        print(send_and_collect("用一句话回答:1+1 等于几?只回答数字",
                               timeout=120))
