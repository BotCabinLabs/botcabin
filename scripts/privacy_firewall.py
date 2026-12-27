# -*- coding: utf-8 -*-
"""privacy_firewall.py —— beta.5 B5-P2/P3/P4/P6 出站隐私防火墙、仅本地闸门与本地回填。

安全契约（经独立评审加固）：
1. 默认关闭（由 privacy_vault.get_prefs() 控制），未开启时零侵入、零延迟回归；
2. 开启后严格 fail-closed：
   - `secret` 类（API Key / Bearer / JWT / 私钥 / 密码 / 验证码 / Luhn 银行卡）100% 阻断；
   - 附件高危文件名与文本附件内容同步扫描，命中 secret 立即阻断；
   - Vault 解密失败或防火墙运行异常一律阻断外发，绝不静默回退原文；
3. 单遍最长优先替换（不产生嵌套占位符、不死循环），预扫描原文已有 `{{TAG_N}}` 避免编号冲突，
   跨轮次映射在 Vault 锁内原子更新；
4. B5-P4 仅本地模式（local_only）：拒绝云端执行体；
5. B5-P6 本地回填（reidentify）：仅在本机内存还原展示，绝不写回磁盘日志。
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path

import privacy_vault as pv

# 仅本机执行体白名单（云端桌面客户端与远端 API 均视为非 local_only）
LOCAL_ONLY_AGENTS = {"ollama", "local-llama", "local-script"}

# 附件高危文件名（命中直接阻断，不读内容）
_SECRET_ATTACHMENT_NAMES = re.compile(
    r"(?i)(?:^\.env(?:\..+)?|\.(?:pem|key|p12|pfx|kdbx|jks|ppk)$|"
    r"^id_(?:rsa|dsa|ecdsa|ed25519)(?:\.pub)?$|"
    r"(?:^|[_\-.])(?:secrets?|credentials?|private[_\-]?key|api[_\-]?keys?)(?:[_\-.]|$))"
)
_SCANNABLE_TEXT_EXTS = {
    ".txt", ".md", ".markdown", ".json", ".yaml", ".yml", ".toml", ".ini",
    ".cfg", ".conf", ".env", ".csv", ".log", ".py", ".js", ".ts", ".jsx",
    ".tsx", ".sh", ".bash", ".ps1", ".bat", ".cmd", ".xml", ".html", ".htm",
    ".sql", ".properties", ".java", ".go", ".rs", ".c", ".cpp", ".h",
}
_MAX_ATTACHMENT_SCAN_BYTES = 512 * 1024


def _luhn_ok(digits: str) -> bool:
    if not digits.isdigit() or not (16 <= len(digits) <= 19):
        return False
    total = 0
    rev = digits[::-1]
    for i, ch in enumerate(rev):
        n = ord(ch) - 48
        if i % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return (total % 10) == 0


# Tier 1: secret 类（fail-closed，命中即阻断）
_SECRET_RULES: list[tuple[str, re.Pattern]] = [
    ("private_key", re.compile(r"-----BEGIN\s+[A-Z0-9 ]*PRIVATE KEY-----")),
    ("openai_key", re.compile(r"\bsk-(?:proj-|ant-|live-|test-)?[A-Za-z0-9_-]{16,}\b")),
    ("stripe_key", re.compile(r"\b(?:sk|rk|pk)_(?:live|test)_[A-Za-z0-9]{16,}\b")),
    ("github_token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b")),
    ("aws_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("google_key", re.compile(r"\bAIza[0-9A-Za-z\-_]{30,}\b")),
    ("slack_token", re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{10,}\b")),
    ("provider_token", re.compile(r"\b(?:xai-[A-Za-z0-9]{20,}|gsk_[A-Za-z0-9]{20,}|hf_[A-Za-z0-9]{20,})\b")),
    ("zhipu_key", re.compile(r"\b[0-9a-f]{32}\.[A-Za-z0-9]{12,}\b")),
    ("telegram_bot_token", re.compile(r"\b\d{8,10}:[A-Za-z0-9_-]{30,}\b")),
    ("jwt_token", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b")),
    ("bearer_token", re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._\-+/=]{16,}")),
    ("kv_secret", re.compile(
        r"(?i)\b(?:api[_-]?key|secret[_-]?key|access[_-]?token|refresh[_-]?token|"
        r"password|passwd|pwd|client[_-]?secret|private[_-]?key|auth[_-]?token)"
        r"\s*[:=：]\s*['\"]?(?!\w+\()(?!os\.environ)(?![/\\][A-Za-z0-9]{1,3}\b)[^\s'\",;，。()]{8,}"
    )),
    ("zh_secret", re.compile(
        r"(?:(?:密码|口令|验证码|支付密码|银行卡密码|密钥)\s*[:：=是为]\s*[^\s'\",;，。]{4,}"
        r"|(?:密码|口令|验证码|支付密码|银行卡密码|密钥)\s+[A-Za-z0-9!@#$%^&*._-]{4,})"
    )),
    ("bank_card", re.compile(
        r"(?<!\d)(?:4\d{2,3}|5[1-5]\d{1,2}|62\d{1,2})(?:[-\s]?\d{3,4}){3,4}(?!\d)"
    )),
]

# Tier 2: confidential 类（单遍最长优先替换为稳定可逆占位符）
_CONF_RULES: list[tuple[str, str, re.Pattern]] = [
    ("id_card", "ID_CARD", re.compile(
        r"(?<!\d)[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx](?!\d)"
    )),
    ("email", "EMAIL", re.compile(
        r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"
    )),
    ("phone", "PHONE", re.compile(
        r"(?<!\d)(?:\+\d{1,3}[-\s]?\d{3,4}[-\s]?\d{3,4}[-\s]?\d{2,4}|1[3-9]\d{9})(?!\d)"
    )),
]

_PATH_RULE = (
    "path",
    "PATH",
    re.compile(
        r"(?:[A-Za-z]:\\(?:[^\\/:*?\"<>|\r\n]+\\)*[^\\/:*?\"<>|\s，。；、）)】》]+"
        r"|/(?:Users|home)/[A-Za-z0-9._-]+/[^\s，。；、）)】》]+)"
    ),
)

# 避免误伤代码里的 $0 / $1 变量，要求货币前缀或千分位/小数/≥两位数且非 $0/$1
_AMOUNT_RULE = (
    "amount",
    "AMOUNT",
    re.compile(
        r"(?:(?:¥|￥|USD\s+|RMB\s+|CNY\s+)\d[\d,]*(?:\.\d+)?(?:\s*(?:万|亿|k|K|M))?"
        r"|\$\s*(?:\d{1,3}(?:,\d{3})+|\d+\.\d{1,2}|[1-9]\d+(?:\.\d+)?)(?:\s*(?:万|亿|k|K|M))?(?![A-Za-z0-9_])"
        r"|\d+(?:\.\d+)?\s*(?:万元|亿元|美元|欧元|港币|人民币))"
    ),
)

_PH_RE = re.compile(r"\{\{([A-Z][A-Z0-9_]{0,20})_(\d+)\}\}")


def is_active(prefs: dict | None = None) -> bool:
    p = prefs if prefs is not None else pv.get_prefs()
    return bool(p.get("enabled") or p.get("local_only"))


def is_local_only_agent(agent: str | None) -> bool:
    return str(agent or "").strip().lower() in LOCAL_ONLY_AGENTS


def check_local_only(agent: str | None, prefs: dict | None = None) -> dict:
    p = prefs if prefs is not None else pv.get_prefs()
    if not p.get("local_only"):
        return {"blocked": False}
    if is_local_only_agent(agent):
        return {"blocked": False}
    return {
        "blocked": True,
        "code": "LOCAL_ONLY_BLOCKED",
        "message": "当前处于「仅本地模式」，已阻止发送到云端执行体"
                   + (f"（{agent}）" if agent else "")
                   + "；请关闭仅本地模式或改用本地执行体。",
    }


def _scan_secrets(raw: str) -> dict[str, int]:
    hits: dict[str, int] = {}
    for rule_name, pat in _SECRET_RULES:
        if rule_name == "bank_card":
            matches = [m.group(0) for m in pat.finditer(raw)]
            valid = [m for m in matches if _luhn_ok(re.sub(r"[-\s]", "", m))]
            if valid:
                hits[rule_name] = len(valid)
        else:
            found = pat.findall(raw)
            if found:
                hits[rule_name] = len(found)
    return hits


def check_attachments(paths: list[str] | None, agent: str = "",
                      task_id: str = "", op: str = "dispatch",
                      prefs: dict | None = None) -> dict:
    """B5-P3 附件安全检查：local_only 拦截 + 高危文件名阻断 + 文本附件内容 secret 扫描。"""
    p = prefs if prefs is not None else pv.get_prefs()
    if not is_active(p):
        return {"ok": True, "blocked": False}
    atts = [str(x or "").strip() for x in (paths or []) if str(x or "").strip()]
    if not atts:
        return {"ok": True, "blocked": False}
    lo = check_local_only(agent, prefs=p)
    if lo["blocked"]:
        return {
            "ok": False, "action": "blocked_local_only", "blocked": True,
            "code": lo["code"], "sensitivity": "internal",
            "rule_hits": {"local_only": 1}, "message": lo["message"],
        }
    if not p.get("block_secrets", True):
        return {"ok": True, "blocked": False}
    secret_hits: dict[str, int] = {}
    for raw_p in atts:
        name = Path(raw_p).name
        if _SECRET_ATTACHMENT_NAMES.search(name):
            secret_hits["secret_filename"] = secret_hits.get("secret_filename", 0) + 1
            continue
        pp = Path(raw_p)
        if pp.suffix.lower() in _SCANNABLE_TEXT_EXTS:
            try:
                if pp.is_file() and pp.stat().st_size <= _MAX_ATTACHMENT_SCAN_BYTES:
                    content = pp.read_text(encoding="utf-8", errors="ignore")
                    sub = _scan_secrets(content)
                    for k, v in sub.items():
                        secret_hits[k] = secret_hits.get(k, 0) + v
            except Exception:
                # 附件读取失败不静默放行
                secret_hits["unreadable_attachment"] = secret_hits.get("unreadable_attachment", 0) + 1
    if secret_hits:
        msg = "检测到附件包含高敏凭据/密钥文件（%s），已阻断外发；请移除敏感附件后重试。" % "、".join(sorted(secret_hits))
        pv.append_audit({
            "ts": time.time(), "task_id_hash": _task_hash(task_id),
            "op": op, "agent": str(agent or ""), "action": "blocked_secret",
            "sensitivity": "secret", "rule_hits": secret_hits,
            "placeholder_count": 0, "outbound_sha256": "",
        })
        return {
            "ok": False, "action": "blocked_secret", "blocked": True,
            "code": "SECRET_BLOCKED", "sensitivity": "secret",
            "rule_hits": secret_hits, "message": msg,
        }
    return {"ok": True, "blocked": False}


def _task_hash(task_id: str) -> str:
    if not task_id:
        return ""
    return hashlib.sha256(str(task_id).encode("utf-8")).hexdigest()[:12]


def _text_hash(text: str) -> str:
    if not text:
        return ""
    return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()[:16]


def _apply_single_pass(raw: str, existing_map: dict[str, str],
                       custom_terms: list[dict], p: dict) -> tuple[str, dict[str, str], dict[str, int]]:
    """单遍最长非重叠替换：杜绝自定义词死循环、杜绝路径内嵌自定义词导致的嵌套占位符，
    并预扫描原文已有 `{{TAG_N}}` 避免编号冲突。"""
    value_to_ph: dict[str, str] = {val: ph for ph, val in existing_map.items()}
    counters: dict[str, int] = {}
    for ph in existing_map:
        m = _PH_RE.fullmatch(ph)
        if m:
            tag, num = m.group(1), int(m.group(2))
            counters[tag] = max(counters.get(tag, 0), num)
    # 预扫描原文中已存在的字面占位符，避免新分配的占位符与之冲突
    for m in _PH_RE.finditer(raw):
        tag, num = m.group(1), int(m.group(2))
        counters[tag] = max(counters.get(tag, 0), num)

    new_map: dict[str, str] = dict(existing_map)
    rule_hits: dict[str, int] = {}

    def _alloc(val: str, tag: str, rule_name: str) -> str:
        rule_hits[rule_name] = rule_hits.get(rule_name, 0) + 1
        if val in value_to_ph:
            return value_to_ph[val]
        nxt = counters.get(tag, 0) + 1
        counters[tag] = nxt
        ph = "{{%s_%d}}" % (tag, nxt)
        value_to_ph[val] = ph
        new_map[ph] = val
        return ph

    # 收集全部匹配区间 (start, end, priority, matched_text, tag, rule_name)
    # 优先级：路径 > 较长匹配 > 自定义词 > 其他规则，确保整条路径成为一个完整 {{PATH_N}}
    spans: list[tuple[int, int, int, str, str, str]] = []

    if p.get("redact_paths", True):
        for m in _PATH_RULE[2].finditer(raw):
            spans.append((m.start(), m.end(), 3, m.group(0), "PATH", "path"))

    for term in custom_terms:
        val = str(term.get("value") or "").strip()
        if not val or "{{" in val or "}}" in val:
            continue
        tag = str(term.get("tag") or "ENTITY").strip().upper()
        if val.isascii() and re.match(r"^[A-Za-z0-9_]+$", val):
            pat = re.compile(r"(?i)\b" + re.escape(val) + r"\b")
        else:
            pat = re.compile(re.escape(val))
        for m in pat.finditer(raw):
            spans.append((m.start(), m.end(), 2, m.group(0), tag, "custom_term"))

    rules = list(_CONF_RULES)
    if p.get("redact_amounts", True):
        rules.append(_AMOUNT_RULE)
    for rule_name, tag, pat in rules:
        for m in pat.finditer(raw):
            spans.append((m.start(), m.end(), 1, m.group(0), tag, rule_name))

    if not spans:
        return raw, new_map, rule_hits

    # 排序：起点靠前优先，其次更长区间优先，其次更高优先级（PATH > custom_term > builtin）
    spans.sort(key=lambda sp: (sp[0], -(sp[1] - sp[0]), -sp[2]))
    chosen: list[tuple[int, int, str, str, str]] = []
    cursor = 0
    for st, en, _prio, txt, tag, rname in spans:
        if st < cursor:
            continue
        chosen.append((st, en, txt, tag, rname))
        cursor = en

    parts: list[str] = []
    pos = 0
    for st, en, txt, tag, rname in chosen:
        if st > pos:
            parts.append(raw[pos:st])
        parts.append(_alloc(txt, tag, rname))
        pos = en
    if pos < len(raw):
        parts.append(raw[pos:])
    return "".join(parts), new_map, rule_hits


def redact(
    text: str,
    task_id: str = "",
    agent: str = "",
    op: str = "dispatch",
    prefs: dict | None = None,
    persist_map: bool = True,
    record_audit: bool = True,
) -> dict:
    """对出站文本执行隐私检查与占位符脱敏；secret 命中或 Vault 损坏一律 fail-closed 阻断。"""
    raw = str(text or "")
    p = prefs if prefs is not None else pv.get_prefs()

    # 1) local_only 闸门优先
    lo = check_local_only(agent, prefs=p)
    if lo["blocked"]:
        if record_audit:
            pv.append_audit({
                "ts": time.time(), "task_id_hash": _task_hash(task_id),
                "op": op, "agent": str(agent or ""), "action": "blocked_local_only",
                "sensitivity": "internal", "rule_hits": {"local_only": 1},
                "placeholder_count": 0, "outbound_sha256": "",
            })
        return {
            "ok": False,
            "action": "blocked_local_only",
            "blocked": True,
            "code": lo["code"],
            "sensitivity": "internal",
            "original_len": len(raw),
            "redacted_text": "",
            "placeholder_count": 0,
            "rule_hits": {"local_only": 1},
            "rules_triggered": ["local_only"],
            "message": lo["message"],
        }

    # 2) Tier 1 secret 检查（开启即 fail-closed 阻断）
    secret_hits = _scan_secrets(raw) if p.get("block_secrets", True) else {}
    if secret_hits:
        msg = "检测到高敏凭据/密钥（%s），已阻断外发；请移除凭据后再发送。" % "、".join(sorted(secret_hits))
        if record_audit:
            pv.append_audit({
                "ts": time.time(), "task_id_hash": _task_hash(task_id),
                "op": op, "agent": str(agent or ""), "action": "blocked_secret",
                "sensitivity": "secret", "rule_hits": secret_hits,
                "placeholder_count": 0, "outbound_sha256": "",
            })
        return {
            "ok": False,
            "action": "blocked_secret",
            "blocked": True,
            "code": "SECRET_BLOCKED",
            "sensitivity": "secret",
            "original_len": len(raw),
            "redacted_text": "",
            "placeholder_count": 0,
            "rule_hits": secret_hits,
            "rules_triggered": sorted(secret_hits.keys()),
            "message": msg,
        }

    # 3) Tier 2 confidential 单遍脱敏（Vault 读改写全程持锁，损坏时 fail-closed）
    try:
        if persist_map and task_id:
            def _do_tx(existing_map):
                terms = pv.raw_custom_terms(strict=True)
                out, new_map, hits = _apply_single_pass(raw, existing_map, terms, p)
                return (out, new_map, hits), new_map
            out, new_map, rule_hits = pv.update_session_atomic(task_id, _do_tx)
        else:
            existing_map = {}
            terms = pv.raw_custom_terms(strict=True)
            out, new_map, rule_hits = _apply_single_pass(raw, existing_map, terms, p)
    except pv.VaultDecryptError as e:
        if record_audit:
            pv.append_audit({
                "ts": time.time(), "task_id_hash": _task_hash(task_id),
                "op": op, "agent": str(agent or ""), "action": "blocked_vault_error",
                "sensitivity": "secret", "rule_hits": {"vault_error": 1},
                "placeholder_count": 0, "outbound_sha256": "",
            })
        return {
            "ok": False,
            "action": "blocked_vault_error",
            "blocked": True,
            "code": "SECRET_BLOCKED",
            "sensitivity": "secret",
            "original_len": len(raw),
            "redacted_text": "",
            "placeholder_count": 0,
            "rule_hits": {"vault_error": 1},
            "rules_triggered": ["vault_error"],
            "message": str(e),
        }

    changed = out != raw
    action = "redacted" if changed else "pass"
    sensitivity = "confidential" if changed else "public"
    if record_audit and (changed or op != "preview"):
        pv.append_audit({
            "ts": time.time(), "task_id_hash": _task_hash(task_id),
            "op": op, "agent": str(agent or ""), "action": action,
            "sensitivity": sensitivity, "rule_hits": rule_hits,
            "placeholder_count": len(new_map) if changed else 0,
            "outbound_sha256": _text_hash(out),
        })

    return {
        "ok": True,
        "action": action,
        "blocked": False,
        "code": "",
        "sensitivity": sensitivity,
        "original_len": len(raw),
        "redacted_text": out,
        "placeholder_count": len(new_map) if changed else 0,
        "rule_hits": rule_hits,
        "rules_triggered": sorted(rule_hits.keys()),
        "message": ("已脱敏 %d 处敏感信息后再外发" % sum(rule_hits.values())) if changed else "",
    }


def reidentify(text: str, task_id: str, extra_map: dict[str, str] | None = None) -> tuple[str, int]:
    """B5-P6 本地回填：仅在内存中把 {{TAG_N}} 占位符还原为真实实体，不写盘。"""
    raw = str(text or "")
    if not raw or "{{" not in raw:
        return raw, 0
    mapping = {}
    if task_id:
        mapping.update(pv.get_session_map(task_id))
    if extra_map:
        mapping.update(extra_map)
    if not mapping:
        return raw, 0
    restored = 0

    def _sub(m: re.Match) -> str:
        nonlocal restored
        token = m.group(0)
        if token in mapping:
            restored += 1
            return mapping[token]
        return token

    out = _PH_RE.sub(_sub, raw)
    return out, restored


def guard_outbound(
    text: str,
    task_id: str = "",
    agent: str = "",
    op: str = "dispatch",
    attachments: list[str] | None = None,
) -> dict:
    """发送链路统一入口：未开启时快速放行；开启时 fail-closed 执行 local_only + 附件 + 文本检查。"""
    try:
        prefs = pv.get_prefs()
    except Exception as e:
        return {
            "ok": False, "action": "blocked_vault_error", "blocked": True,
            "code": "SECRET_BLOCKED", "sensitivity": "secret",
            "original_len": len(str(text or "")), "redacted_text": "",
            "placeholder_count": 0, "rule_hits": {"prefs_error": 1},
            "rules_triggered": ["prefs_error"],
            "message": f"隐私偏好读取异常，已阻断外发（fail-closed）：{str(e)[:80]}",
        }
    if not is_active(prefs):
        return {
            "ok": True,
            "action": "pass",
            "blocked": False,
            "code": "",
            "sensitivity": "public",
            "original_len": len(str(text or "")),
            "redacted_text": str(text or ""),
            "placeholder_count": 0,
            "rule_hits": {},
            "rules_triggered": [],
            "message": "",
        }
    att_res = check_attachments(attachments, agent=agent or "", task_id=task_id, op=op, prefs=prefs)
    if att_res.get("blocked"):
        return {
            "ok": False,
            "action": att_res.get("action") or "blocked_secret",
            "blocked": True,
            "code": att_res.get("code") or "SECRET_BLOCKED",
            "sensitivity": att_res.get("sensitivity") or "secret",
            "original_len": len(str(text or "")),
            "redacted_text": "",
            "placeholder_count": 0,
            "rule_hits": att_res.get("rule_hits") or {},
            "rules_triggered": sorted((att_res.get("rule_hits") or {}).keys()),
            "message": att_res.get("message") or "附件包含高敏凭据，已阻断外发",
        }
    return redact(
        text, task_id=task_id, agent=agent, op=op,
        prefs=prefs, persist_map=True, record_audit=True,
    )


def preview(text: str, task_id: str = "", agent: str = "") -> dict:
    """发送前脱敏预览（只读演练：不写 Vault、不写审计日志，不因 local_only 误阻断文本预览）。"""
    real_prefs = pv.get_prefs()
    sim_prefs = dict(real_prefs)
    sim_prefs["enabled"] = True
    sim_prefs["local_only"] = False
    sim_prefs["block_secrets"] = True
    res = redact(
        text, task_id=task_id, agent=agent, op="preview",
        prefs=sim_prefs, persist_map=False, record_audit=False,
    )
    res["preview"] = True
    res["firewall_enabled"] = bool(real_prefs.get("enabled"))
    res["local_only_active"] = bool(real_prefs.get("local_only"))
    return res


def _j(ok: bool, **kw) -> str:
    return json.dumps(dict({"ok": ok}, **kw), ensure_ascii=False)


def status_json() -> str:
    # status_summary() already carries its own "ok" (vault decrypt health);
    # passing True positionally collided with **kw -> TypeError (500) on fresh installs.
    return _j(**pv.status_summary())


def prefs_set_json(payload: dict) -> str:
    return _j(**pv.update_prefs(payload))


def preview_json(payload: dict) -> str:
    if not isinstance(payload, dict):
        return _j(False, message="参数格式错误")
    text = str(payload.get("text") or "")
    task_id = str(payload.get("task_id") or "").strip()
    agent = str(payload.get("agent") or "").strip()
    return _j(**preview(text, task_id=task_id, agent=agent))


def audit_json(limit: int = 50) -> str:
    return _j(True, items=pv.read_audit(limit=limit))


def vault_terms_json(payload: dict) -> str:
    if not isinstance(payload, dict):
        return _j(False, message="参数格式错误")
    act = str(payload.get("action") or "add").strip().lower()
    try:
        if act == "add":
            return _j(**pv.add_custom_term(
                payload.get("value") or "",
                tag=payload.get("tag") or "ENTITY",
                label=payload.get("label") or "",
            ))
        if act == "delete":
            return _j(**pv.delete_custom_term(payload.get("id") or ""))
        if act == "clear_sessions":
            return _j(**pv.clear_vault(clear_terms=False))
        if act == "clear_all":
            return _j(**pv.clear_vault(clear_terms=True))
        return _j(False, message="未知操作: %s" % act)
    except pv.VaultDecryptError as e:
        return _j(False, code="VAULT_DECRYPT_ERROR", message=str(e))
