# -*- coding: utf-8 -*-
"""openai_compat_driver.py —— 通用 OpenAI 兼容端点执行体(标准化关键件)。

一个驱动接入**所有** OpenAI 兼容网关,直接复用社区成熟项目,零逆向:
  - workbuddy2api-panel/hub(~5k★): WB 账号池→OpenAI API(轮转/熔断/签到)
  - Magpie 本地网关(127.0.0.1:3425): 多订阅池/智能路由/隐私掩码
  - OpenRouter / Ollama / 任意本地推理服务

配置(数据文件 data/openai_compat.json, onboard/向导可写):
  {"base_url": "http://127.0.0.1:3025/v1",
   "api_key":  "sk-...",
   "model":    "workbuddy/claude-max",
   "name":     "workbuddy-api"}

安全: api_key 只落本机文件;请求仅发往 base_url(本机网关优先)。
"""
from __future__ import annotations

import http.client
import json
import time
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
CFG = ROOT / "data" / "openai_compat.json"
POLL_TIMEOUT = 180


def _cfg() -> dict:
    try:
        return json.loads(CFG.read_text(encoding="utf-8"))
    except Exception:
        return {}


def set_config(base_url: str, api_key: str = "", model: str = "",
               name: str = "openai-compat") -> None:
    CFG.parent.mkdir(parents=True, exist_ok=True)
    CFG.write_text(json.dumps(
        {"base_url": base_url, "api_key": api_key, "model": model,
         "name": name}, ensure_ascii=False, indent=1), encoding="utf-8")


def _endpoint() -> tuple:
    """返回 (host, port, https, request_path)。校验 scheme。"""
    c = _cfg()
    base = (c.get("base_url") or "").strip()
    u = urlsplit(base)
    if u.scheme not in ("http", "https"):
        raise ValueError("base_url 必须 http(s)://")
    host = u.hostname or ""
    port = u.port or (443 if u.scheme == "https" else 80)
    path = (u.path or "").rstrip("/")
    if not path.endswith("/chat/completions"):
        path = path + "/chat/completions"
    return host, port, u.scheme == "https", path


def visibility() -> dict:
    c = _cfg()
    return {"running": bool(c.get("base_url")), "cdp": False,
            "visible": bool(c.get("base_url"))}


def ensure() -> str:
    if not _cfg().get("base_url"):
        raise RuntimeError(
            "未配置 OpenAI 兼容端点: 写 data/openai_compat.json"
            "(base_url/api_key/model)或用 onboard 配置")
    return "endpoint-configured"


def send_and_collect(text: str, timeout: float = POLL_TIMEOUT) -> str:
    """POST /chat/completions → choices[0].message.content。"""
    host, port, https, path = _endpoint()
    c = _cfg()
    body = json.dumps({
        "model": c.get("model") or "default",
        "messages": [{"role": "user", "content": text}],
    }).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if c.get("api_key"):
        headers["Authorization"] = "Bearer " + c["api_key"]

    if https:
        import ssl
        conn = http.client.HTTPSConnection(host, port, timeout=timeout)
    else:
        conn = http.client.HTTPConnection(host, port, timeout=timeout)
    t0 = time.time()
    try:
        conn.request("POST", path, body=body, headers=headers)
        r = conn.getresponse()
        raw = r.read().decode("utf-8", "replace")
        status = r.status
    finally:
        conn.close()
    dt = round(time.time() - t0, 1)
    if status == 401:
        raise RuntimeError("端点鉴权失败(401): 检查 api_key")
    if status == 429:
        raise RuntimeError("端点限流(429): 稍后重试或换端点")
    if status != 200:
        raise RuntimeError("端点错误 %s: %s" % (status, raw[:160]))
    try:
        data = json.loads(raw)
        reply = ((data.get("choices") or [{}])[0].get("message") or {}).get(
            "content") or ""
    except Exception:
        reply = raw[:400]
    if not reply.strip():
        raise RuntimeError("端点返回空回复(%ss)" % dt)
    return reply.strip()


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    c = _cfg()
    print("config:", {k: (v[:40] if isinstance(v, str) else v)
                      for k, v in c.items()} or "(未配置)")
