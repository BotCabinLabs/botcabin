# -*- coding: utf-8 -*-
"""opencode_driver.py —— OpenCode CLI 执行体驱动(2026-12-17 升级)。

OpenCode 是开源 CLI coding agent；本驱动按统一执行体契约接入：
  · `opencode run --format json [--model provider/model] [--session <id>] <text>`
  · 解析 NDJSON 事件拿最终文本与 sessionID；新任务独立会话，跟进复用同一 session
  · 不内置开发者本机模型：未指定模型时不传 --model，沿用用户 OpenCode 自身默认；
    用户显式选择/环境变量 BOTCABIN_OPENCODE_MODEL 时再覆盖
  · 子进程 CREATE_NO_WINDOW，超时杀进程树；不猜、不伪造能力

定位: CLI 优先（官方 headless 接口，结构化输出、不抢焦点）；不需要桌面 GUI。
依赖: 用户机器已安装 opencode CLI（`opencode --version`，https://opencode.ai）。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

_MODEL: str | None = None
_LAST_SESSION_ID = ""
_LOCK = threading.Lock()
_ENV_MODEL = "BOTCABIN_OPENCODE_MODEL"


def _resolve_shim(p: Path) -> str | None:
    """从 npm 的 opencode.cmd shim 找到真实 opencode.exe。"""
    if not p.is_file():
        return None
    if p.suffix.lower() == ".exe":
        return str(p)
    if p.suffix.lower() in (".cmd", ".bat"):
        for cand in (
            p.parent / "node_modules" / "@opencode" / "cli" / "bin"
            / "opencode.exe",
            p.parent / "node_modules" / "opencode-ai" / "bin"
            / "opencode.exe",
        ):
            if cand.is_file():
                return str(cand)
        try:
            txt = p.read_text(encoding="utf-8", errors="replace")
            m = re.search(r'["\']([^"\'\r\n]*opencode\.exe)["\']', txt, re.I)
            if m:
                raw = m.group(1).replace("%dp0%", str(p.parent) + os.sep)
                raw = os.path.expandvars(raw)
                cand = Path(raw)
                if cand.is_file():
                    return str(cand)
        except Exception:
            pass
    return None


def _oc_exe() -> str | None:
    env = os.environ.get("BOTCABIN_OPENCODE_EXE", "").strip().strip('"')
    cands: list[str | Path] = []
    if env:
        cands.append(env)
    for name in ("opencode.exe", "opencode"):
        w = shutil.which(name)
        if w:
            cands.append(w)
    appdata = os.environ.get("APPDATA", "")
    if appdata:
        cands.append(Path(appdata) / "npm" / "opencode.cmd")
        cands.append(Path(appdata) / "npm" / "opencode")
    for root in (
        Path.home() / ".opencode" / "bin",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "opencode",
    ):
        cands.append(root / "opencode.exe")
        cands.append(root / "opencode")
    for raw in cands:
        if not raw:
            continue
        p = Path(str(raw))
        exe = _resolve_shim(p)
        if exe:
            return exe
        if p.is_file() and p.name.lower().startswith("opencode") \
                and p.suffix.lower() == ".exe":
            return str(p)
    return None


def _workspace() -> Path:
    try:
        import task_queue
        base = Path(task_queue.DATA_DIR) / "opencode_workspace"
    except Exception:
        base = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) \
            / "BotCabin" / "data" / "opencode_workspace"
    base.mkdir(parents=True, exist_ok=True)
    return base


def visibility() -> dict:
    exe = _oc_exe()
    return {"running": bool(exe), "cdp": False, "visible": bool(exe),
            "installed": bool(exe)}


def ensure() -> str:
    """OpenCode 是 CLI: 找到可执行文件即就绪。"""
    if _oc_exe():
        return "cli-ready"
    raise RuntimeError("未找到可执行文件 opencode CLI(https://opencode.ai 安装)")


_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def version(timeout: float = 5.0) -> str:
    """OpenCode CLI 版本（短超时；失败返回空串，不阻断模型发现）。"""
    exe = _oc_exe()
    if not exe:
        return ""
    try:
        p = subprocess.run([exe, "--version"], capture_output=True, text=True,
                           timeout=max(1.0, float(timeout)),
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        out = _ANSI_RE.sub("", (p.stdout or p.stderr or "")).strip()
        m = re.search(r"(\d+\.\d+(?:\.\d+)?(?:[-+][0-9A-Za-z.-]+)?)", out)
        return m.group(1) if m else out.splitlines()[0][:40]
    except Exception:
        return ""


def _run_api_command(args: list[str], timeout: float = 30.0) -> tuple[int, str, str]:
    """Run a fixed opencode CLI command with timeout/taskkill; returns (rc, stdout, stderr)."""
    exe = _oc_exe()
    if not exe:
        raise RuntimeError("未找到可执行文件 opencode CLI")
    nw = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.Popen(
        [exe] + list(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        creationflags=nw)
    try:
        out, err = proc.communicate(timeout=max(3.0, float(timeout)))
    except subprocess.TimeoutExpired:
        try:
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                           capture_output=True, timeout=15, creationflags=nw)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        raise RuntimeError("OpenCode 命令执行超时")
    text = _ANSI_RE.sub("", (out or b"").decode("utf-8", "replace"))
    err_text = _ANSI_RE.sub("", (err or b"").decode("utf-8", "replace"))
    return proc.returncode, text, err_text


def list_models_standalone(timeout: float = 20.0) -> list[str]:
    """运行 `opencode models --standalone` 读取本机实时模型清单。

    使用私有/临时 server，避免后台常驻服务缓存旧配置；固定参数列表、不拼 shell。
    """
    rc, text, err_text = _run_api_command(["models", "--standalone"], timeout)
    if rc != 0:
        # 兼容旧版 OpenCode CLI（如 1.1.x）：不支持 --standalone，回退到 `models`。
        # 旧版可能需联网刷新模型目录，给足 30s；成功与否仍按真实退出码判定。
        rc2, text2, err2 = _run_api_command(["models"], max(float(timeout), 30.0))
        if rc2 != 0:
            msg = (err_text or err2 or "").strip()[:160]
            raise RuntimeError("OpenCode models 读取失败: " + (msg or "退出码 %s" % rc2))
        rc, text = rc2, text2
    ids = []
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith(("Error", "error", "{", "[")):
            continue
        if "/" in s and " " not in s:
            ids.append(s)
    return ids


_VARIANT_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,23}$")


def _extract_variants(row: dict) -> list[str]:
    variants = row.get("variants")
    out: list[str] = []
    if isinstance(variants, dict):
        items = list(variants.keys())
    elif isinstance(variants, list):
        items = []
        for v in variants:
            if isinstance(v, dict):
                items.append(v.get("id"))
            else:
                items.append(v)
    else:
        items = []
    for raw in items:
        s = str(raw or "").strip().lower()
        if s and _VARIANT_RE.match(s) and s not in out:
            out.append(s)
    return out


def _is_free_model(row: dict, mid: str) -> bool:
    costs = row.get("cost")
    entries = costs if isinstance(costs, list) else ([costs] if isinstance(costs, dict) else [])
    vals = []
    for c in entries:
        if not isinstance(c, dict):
            continue
        try:
            inp = float(c.get("input") or 0)
            out = float(c.get("output") or 0)
        except (TypeError, ValueError):
            continue
        vals.append((inp, out))
    if vals and all(a == 0 and b == 0 for a, b in vals):
        return True
    return "-free" in str(mid or "").lower()


def list_models_rich(timeout: float = 30.0) -> list[dict]:
    """Read OpenCode's own provider/model metadata (`api --standalone model.list`).

    This is the source OpenCode uses for its picker: provider, model id, display
    name, context/output limits, input modalities, reasoning capability, variant
    list and status. It covers built-in catalog models, configured providers and
    user custom models in one call (no per-model probing).

    Privacy: only whitelisted metadata fields are copied; `settings`, `headers`
    and provider options (which may contain API keys) are never returned.
    """
    rc, text, err_text = _run_api_command(
        ["api", "--standalone", "model.list"], timeout)
    if rc != 0:
        raise RuntimeError("OpenCode model.list 读取失败: " + (
            (err_text or "").strip()[:160] or "退出码 %s" % rc))
    try:
        doc = json.loads(text)
    except Exception:
        raise RuntimeError("OpenCode model.list 返回无法解析的 JSON")
    rows = doc.get("data") if isinstance(doc, dict) else doc
    if not isinstance(rows, list):
        raise RuntimeError("OpenCode model.list 响应缺少 data 列表")
    out: list[dict] = []
    seen = set()
    for r in rows:
        if not isinstance(r, dict):
            continue
        prov = str(r.get("providerID") or r.get("provider") or "").strip()
        mid = str(r.get("modelID") or r.get("id") or "").strip()
        if not prov or not mid:
            continue
        # Tolerate an id that already carries the provider prefix.
        full = mid if mid.startswith(prov + "/") else "%s/%s" % (prov, mid)
        if full in seen:
            continue
        seen.add(full)
        lim = r.get("limit") if isinstance(r.get("limit"), dict) else {}
        try:
            ctx = int(lim.get("context") or 0)
        except (TypeError, ValueError):
            ctx = 0
        try:
            max_out = int(lim.get("output") or 0)
        except (TypeError, ValueError):
            max_out = 0
        caps = r.get("capabilities") if isinstance(r.get("capabilities"), dict) else {}
        inp_raw = caps.get("input")
        if isinstance(inp_raw, list):
            inp = [str(x).strip().lower() for x in inp_raw if str(x).strip()]
        elif isinstance(inp_raw, dict):
            inp = [k for k, v in inp_raw.items() if v]
        else:
            mods = r.get("modalities") if isinstance(r.get("modalities"), dict) else {}
            mi = mods.get("input") if isinstance(mods.get("input"), list) else []
            inp = [str(x).strip().lower() for x in mi if str(x).strip()]
        vision = True if "image" in inp else (False if inp else None)
        efforts = _extract_variants(r)
        reasoning = bool(caps.get("reasoning")) or bool(efforts)
        enabled = r.get("enabled")
        out.append({
            "id": full,
            "provider": prov,
            "model": mid,
            "display": str(r.get("name") or mid).strip() or mid,
            "context": ctx,
            "max_output": max_out or None,
            "input": inp,
            "vision": vision,
            "efforts": efforts,
            "reasoning": reasoning,
            "free": _is_free_model(r, mid),
            "status": str(r.get("status") or "active"),
            "enabled": True if enabled is None else bool(enabled),
            "metadata_known": bool(ctx or max_out or inp or efforts),
            "source": "opencode_model_list",
            "note": "OpenCode 本机模型源（api model.list）",
        })
    return out


def stop() -> bool:
    try:
        from winproc import kill_image
        return kill_image("opencode.exe") > 0
    except Exception:
        return False


def select_model(name: str) -> str:
    """记录本轮模型(provider/model 格式, 见 `opencode models`)。"""
    global _MODEL
    _MODEL = str(name or "").strip() or None
    return f"model queued: {_MODEL or '(default)'}"


def new_session() -> None:
    global _LAST_SESSION_ID
    with _LOCK:
        _LAST_SESSION_ID = ""


def _default_model() -> str:
    """只允许用户显式环境变量覆盖；未指定时交给 OpenCode 自身默认模型。"""
    return os.environ.get(_ENV_MODEL, "").strip()


def _parse_output(stdout: str) -> tuple[str, str]:
    """解析 `--format json` NDJSON；返回 (最终文本, sessionID)。"""
    texts: list[str] = []
    errors: list[str] = []
    session = ""
    saw_json = False
    for raw in (stdout or "").splitlines():
        line = raw.strip()
        if not line.startswith("{"):
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if not isinstance(ev, dict):
            continue
        saw_json = True
        sid = ev.get("sessionID") or ev.get("sessionId") or ev.get("session_id")
        if sid:
            session = str(sid)
        typ = str(ev.get("type") or "")
        if typ == "text":
            part = ev.get("part") if isinstance(ev.get("part"), dict) else {}
            t = part.get("text") if isinstance(part, dict) else None
            if t is None:
                t = ev.get("text")
            if isinstance(t, str) and t:
                texts.append(t)
        elif typ == "error":
            err = ev.get("error") or ev.get("message") or ev.get("part") or ev
            errors.append(str(err)[:300])
    if errors:
        # 错误事件是终态：即使前面已经输出部分文本，也不能把失败回合当成功返回
        raise RuntimeError("OpenCode: " + errors[0])
    if texts:
        return "\n".join(texts).strip(), session
    if not saw_json:
        return (stdout or "").strip(), session
    return "", session


def _friendly_error(msg: str) -> str:
    low = (msg or "").lower()
    if "variant unavailable" in low or "no-route" in low:
        return ("OpenCode 该模型不支持所选推理档（variant）：请换一个档位或模型")
    if "free-limit" in low or "free usage limit" in low:
        return ("OpenCode 免费模型额度已用完：请在 OpenCode 里配置其他模型/服务商，"
                "或稍后再试")
    if any(k in low for k in ("429", "rate limit", "rate-limit",
                              "too many requests", "limit exceeded")):
        return ("OpenCode 请求太频繁或暂时受限：请稍后再试，"
                "或在 OpenCode 里配置其他模型/服务商")
    if any(k in low for k in ("not authenticated", "no credentials",
                              "not logged in", "api key", "unauthorized",
                              "401")):
        return ("OpenCode 还没有可用的模型凭据：请先运行 `opencode auth login` "
                "或用免费模型/配置 provider 后再试")
    return "OpenCode 执行失败: " + (msg or "未知错误")[:260]


def _model_with_effort(model: str | None, effort: str | None = None) -> str | None:
    """把推理档(variant)合入 OpenCode --model 串: provider/model#variant。"""
    m = str(model or "").strip()
    e = str(effort or "").strip().lower()
    if not m:
        return None
    if not e or "#" in m:
        return m
    return "%s#%s" % (m, e)


def _run(text: str, timeout: float, session_id: str = "",
         model: str | None = None, effort: str | None = None,
         cwd: str | Path | None = None) -> str:
    exe = _oc_exe()
    if not exe:
        raise RuntimeError("未找到可执行文件 opencode CLI(https://opencode.ai 安装)")
    if cwd is not None and str(cwd).strip():
        work_dir = Path(cwd)
        if not work_dir.is_dir():
            raise RuntimeError("配置缺失或不完整: 指定的隔离工作目录不存在")
    else:
        work_dir = _workspace()
    use_model = (_model_with_effort(model, effort)
                 or _MODEL or _default_model()).strip()
    argv = [exe, "run", "--format", "json"]
    if use_model:
        argv += ["--model", use_model]
    if session_id:
        argv += ["--session", session_id]
    body = str(text or "")
    if body.startswith("-"):
        argv.append("--")
    argv.append(body)
    nw = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.Popen(
        argv, cwd=str(work_dir),
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, creationflags=nw,
    )
    try:
        out, err = proc.communicate(timeout=max(5.0, float(timeout)))
    except subprocess.TimeoutExpired:
        try:
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                           capture_output=True, timeout=15, creationflags=nw)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        try:
            proc.communicate(timeout=5)
        except Exception:
            pass
        raise RuntimeError("OpenCode 执行超时(%ss)" % int(timeout))
    except Exception as e:
        try:
            proc.kill()
        except Exception:
            pass
        raise RuntimeError("OpenCode 启动失败: %s" % str(e)[:160])
    stdout = (out or b"").decode("utf-8", "replace")
    stderr = (err or b"").decode("utf-8", "replace").strip()
    try:
        reply, sid = _parse_output(stdout)
    except RuntimeError as e:
        raise RuntimeError(_friendly_error(str(e)))
    if sid:
        global _LAST_SESSION_ID
        with _LOCK:
            _LAST_SESSION_ID = sid
    if not reply:
        msg = stderr or (stdout.strip()[-300:] if stdout.strip() else "")
        if proc.returncode != 0 or msg:
            raise RuntimeError(_friendly_error(msg or "退出码 %s" % proc.returncode))
        raise RuntimeError("OpenCode 没有返回文本结果")
    return reply


def send_and_collect(text: str, timeout: float = 300,
                     model: str | None = None,
                     effort: str | None = None,
                     cwd: str | Path | None = None) -> str:
    """发送新任务(新 OpenCode session)；返回最终文本。"""
    new_session()
    return _run(text, timeout, session_id="", model=model, effort=effort, cwd=cwd)


def send_and_collect_follow_up(text: str, timeout: float = 300,
                               model: str | None = None,
                               session_id: str | None = None,
                               effort: str | None = None,
                               allow_global_fallback: bool = True,
                               cwd: str | Path | None = None) -> str:
    """跟进: 续接指定/上次 sessionID 的 OpenCode 会话。

    allow_global_fallback=False 时，任务没有保存 session_id 就不回退到进程
    全局最后会话（避免桥重启/对比轮后串到别的任务会话）。
    """
    with _LOCK:
        sid = str(session_id or (
            _LAST_SESSION_ID if allow_global_fallback else "") or "")
    return _run(text, timeout, session_id=sid, model=model, effort=effort, cwd=cwd)


def last_session_id() -> str:
    with _LOCK:
        return str(_LAST_SESSION_ID or "")


# 兼容桥调用签名
def send_and_collect_model(text: str, timeout: float = 300,
                           model: str | None = None) -> str:
    return send_and_collect(text, timeout=timeout, model=model)


if __name__ == "__main__":
    import sys
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    print("opencode:", _oc_exe() or "(未安装)")
    if _oc_exe():
        print(send_and_collect("只回复 OK，不要调用任何工具。", timeout=120))
