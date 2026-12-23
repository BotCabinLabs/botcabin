# -*- coding: utf-8 -*-
"""cli_driver.py —— 通用 CLI agent 驱动(M-6 首个实现, 2026-12-05)。

契约(与 agent_router 插件契约一致): ensure / send_and_collect /
select_model / select_effort / visibility。

非交互模式驱动 CLI agent:
  spawn `doubao -p "<task>" --effort High ...` → capture stdout → 回复。

首个适配: 豆包 CLI(@bytedance/doubao-cli, npm 全局安装, 命令 `doubao`):
  doubao -p "<task>"              非交互一次性任务, stdout=回复
  doubao --effort Low|Medium|High 原生推理强度参数(M-7 语义直通!)
  doubao --model <model>          模型指定(默认 Auto)
  doubao -C <dir>                 工作目录
  doubao --permission-mode always_allow  自动化免确认
  doubao --resume <id> -p "..."   会话续接(接力预留)
  doubao auth status              登录态(login_required → 提示扫码)
国内个人用户免费; 海外对应产品为 TRAE CLI(trae.ai, 同源命令形态)。

注册方式: registry 条目 {driver: "module:cli_driver", exe: "doubao", ...}
—— CLI agent 是完整任务执行端, 归执行体; 插件中心只做发现/安装引导。
"""
from __future__ import annotations

import shutil
import subprocess
import threading
import time
from pathlib import Path

_LOCK = threading.Lock()
_EXE = "doubao"
_TIMEOUT = 300  # CLI 执行上限(秒)
_LOG = Path(__file__).resolve().parent.parent / "data" / "bridge.log"

EFFORT_MAP = {"low": "Low", "medium": "Medium", "high": "High"}


def _dbg(msg: str) -> None:
    try:
        with open(_LOG, "a", encoding="utf-8") as f:
            f.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] [cli] {msg}\n")
    except Exception:
        pass


def _run(args: list[str], timeout: float = 60) -> tuple[int, str]:
    """运行 CLI 子进程, 返回 (rc, stdout)。UTF-8 优先。"""
    exe = shutil.which(_EXE) or _EXE
    try:
        r = subprocess.run([exe, *args], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    except subprocess.TimeoutExpired:
        return 124, "(timeout)"
    except FileNotFoundError:
        return 127, "doubao CLI 未安装(npm install -g @bytedance/doubao-cli)"


def installed() -> bool:
    return bool(shutil.which(_EXE))


def ensure() -> str:
    """确保 CLI 可用且已登录。返回状态说明; 未登录抛错引导扫码。"""
    if not installed():
        raise RuntimeError(
            "doubao CLI 未安装: npm install -g @bytedance/doubao-cli")
    rc, out = _run(["auth", "status"])
    if "login_required" in out or rc != 0:
        raise RuntimeError(
            "豆包 CLI 未登录 —— 终端运行 `doubao login` 扫码授权(一次即可)")
    return "cli-ready"


def visibility() -> dict:
    if not installed():
        return {"running": False, "note": "CLI 未安装"}
    rc, out = _run(["auth", "status"])
    logged_in = "login_required" not in out
    rc2, ver = _run(["--version"])
    return {"running": logged_in, "logged_in": logged_in,
            "version": ver.strip()[:24], "kind": "cli"}


def send_and_collect(text: str, timeout: float = _TIMEOUT,
                     effort: str | None = None,
                     model: str | None = None,
                     cwd: str | None = None) -> str:
    """非交互执行: doubao -p "<task>" [--effort E] [--model M] [-C dir]。
    返回 stdout(=回复)。effort 直通原生参数 Low/Medium/High。"""
    with _LOCK:
        ensure()
        args = ["-p", text]
        e = EFFORT_MAP.get((effort or "").lower())
        if e:
            args += ["--effort", e]
        if model:
            args += ["--model", model]
        if cwd:
            args += ["-C", cwd]
        _dbg(f"cli run ({len(text)} chars, effort={effort or 'auto'}, "
             f"model={model or 'auto'})")
        rc, out = _run(args, timeout=timeout)
        out = (out or "").strip()
        if rc != 0 and not out:
            raise RuntimeError(f"doubao CLI 执行失败 rc={rc}: {out[:120]}")
        return out


def select_model(name: str) -> str:
    """CLI 模式下模型是单次任务参数, 无持久切换 —— 记录并返回确认。"""
    _dbg(f"cli model set: {name}")
    return f"cli-model:{name}"


def select_effort(effort: str) -> str:
    """CLI 推理强度为单次任务参数(--effort), 同上。"""
    return f"cli-effort:{effort}"


def stop() -> bool:
    return False  # 非交互进程天然短生命周期, 无回合可停


if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    print("installed:", installed())
    print("visibility:", visibility())
