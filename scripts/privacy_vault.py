# -*- coding: utf-8 -*-
"""privacy_vault.py —— beta.5 B5-P1 本地敏感上下文仓库（仅本机加密存储）。

职责：
- 本机保存隐私防火墙偏好（默认关闭）、用户自定义敏感词典、以及任务级占位符映射表；
- Windows 优先使用 DPAPI（CryptProtectData / CryptUnprotectData，当前用户态加密），
  其他平台兜底本机权限受限密钥文件（hex 编码避免空白字节截断）；
- 解密失败时显式抛 VaultDecryptError（fail-closed，不静默清空或覆写旧库）；
- 绝不保存完整任务正文，绝不联网，绝不向日志/遥测/诊断暴露原始映射值。
"""
from __future__ import annotations

import base64
import ctypes
import hashlib
import hmac
import json
import os
import re
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
VAULT_FILE = DATA / "privacy_vault.dat"
PREFS_FILE = DATA / "privacy_prefs.json"
AUDIT_FILE = DATA / "privacy_audit.jsonl"
FALLBACK_KEY_FILE = DATA / ".privacy_vault.key"

MAX_CUSTOM_TERMS = 200
MAX_SESSIONS = 100
SESSION_TTL_S = 7 * 86400
MAX_AUDIT_ROWS = 1000

_TAG_RE = re.compile(r"^[A-Z][A-Z0-9_]{1,19}$")
_LOCK = threading.RLock()

DEFAULT_PREFS: dict = {
    "enabled": False,
    "local_only": False,
    "redact_paths": True,
    "redact_amounts": True,
    "block_secrets": True,
}


class VaultDecryptError(RuntimeError):
    """本机加密仓库存在但无法解密或损坏时抛出，调用方必须 fail-closed。"""


def _j(ok: bool, **kw) -> str:
    return json.dumps(dict({"ok": ok}, **kw), ensure_ascii=False)


def mask_value(value: str) -> str:
    """对敏感实体做脱敏展示（短词仅保留首字符，避免泄露 3-4 字真实姓名）。"""
    s = str(value or "")
    n = len(s)
    if n <= 1:
        return "*"
    if n <= 4:
        return s[0] + "*" * (n - 1)
    if n <= 6:
        return s[0] + "*" * (n - 2) + s[-1]
    return s[:2] + "*" * min(8, n - 4) + s[-2:]


# ---------------- 加密层（Windows DPAPI 优先 / 跨平台本地密钥兜底） ----------------

class _DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", ctypes.c_uint32), ("pbData", ctypes.POINTER(ctypes.c_byte))]


def _dpapi_protect(raw: bytes) -> bytes | None:
    if sys.platform != "win32":
        return None
    try:
        crypt32 = ctypes.windll.crypt32
        kernel32 = ctypes.windll.kernel32
        buf = ctypes.create_string_buffer(raw, len(raw))
        blob_in = _DATA_BLOB(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_byte)))
        blob_out = _DATA_BLOB()
        # CRYPTPROTECT_UI_FORBIDDEN = 0x1
        ok = crypt32.CryptProtectData(
            ctypes.byref(blob_in), "BotCabinPrivacyVault", None, None, None, 0x1, ctypes.byref(blob_out)
        )
        if not ok:
            return None
        try:
            out = ctypes.string_at(blob_out.pbData, blob_out.cbData)
            return b"DPAPI1:" + base64.b64encode(out)
        finally:
            kernel32.LocalFree(blob_out.pbData)
    except Exception:
        return None


def _dpapi_unprotect(token: bytes) -> bytes | None:
    if sys.platform != "win32":
        return None
    try:
        raw = base64.b64decode(token[len(b"DPAPI1:"):])
        crypt32 = ctypes.windll.crypt32
        kernel32 = ctypes.windll.kernel32
        buf = ctypes.create_string_buffer(raw, len(raw))
        blob_in = _DATA_BLOB(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_byte)))
        blob_out = _DATA_BLOB()
        ok = crypt32.CryptUnprotectData(
            ctypes.byref(blob_in), None, None, None, None, 0x1, ctypes.byref(blob_out)
        )
        if not ok:
            return None
        try:
            return ctypes.string_at(blob_out.pbData, blob_out.cbData)
        finally:
            kernel32.LocalFree(blob_out.pbData)
    except Exception:
        return None


def _fallback_key(create: bool = True) -> bytes | None:
    try:
        if FALLBACK_KEY_FILE.is_file():
            text = FALLBACK_KEY_FILE.read_text(encoding="ascii", errors="ignore").strip()
            try:
                raw = bytes.fromhex(text)
            except ValueError:
                raw = FALLBACK_KEY_FILE.read_bytes()
            if len(raw) >= 32:
                return hashlib.sha256(raw).digest()
        if not create:
            return None
        FALLBACK_KEY_FILE.parent.mkdir(parents=True, exist_ok=True)
        key = os.urandom(32)
        FALLBACK_KEY_FILE.write_text(key.hex() + "\n", encoding="ascii")
        try:
            os.chmod(FALLBACK_KEY_FILE, 0o600)
        except Exception:
            pass
        return hashlib.sha256(key).digest()
    except Exception:
        return None


def _keystream(key: bytes, nonce: bytes, length: int) -> bytes:
    out = bytearray()
    counter = 0
    while len(out) < length:
        block = hmac.new(key, nonce + counter.to_bytes(4, "big"), hashlib.sha256).digest()
        out.extend(block)
        counter += 1
    return bytes(out[:length])


def _local_encrypt(raw: bytes) -> bytes:
    key = _fallback_key(create=True)
    if not key:
        raise RuntimeError("local_key_unavailable")
    nonce = os.urandom(16)
    stream = _keystream(key, nonce, len(raw))
    ct = bytes(a ^ b for a, b in zip(raw, stream))
    mac = hmac.new(key, b"LOCAL1:" + nonce + ct, hashlib.sha256).digest()[:16]
    return b"LOCAL1:" + base64.b64encode(nonce + mac + ct)


def _local_decrypt(token: bytes) -> bytes | None:
    key = _fallback_key(create=False)
    if not key:
        return None
    try:
        blob = base64.b64decode(token[len(b"LOCAL1:"):])
        if len(blob) < 32:
            return None
        nonce, mac, ct = blob[:16], blob[16:32], blob[32:]
        exp = hmac.new(key, b"LOCAL1:" + nonce + ct, hashlib.sha256).digest()[:16]
        if not hmac.compare_digest(mac, exp):
            return None
        stream = _keystream(key, nonce, len(ct))
        return bytes(a ^ b for a, b in zip(ct, stream))
    except Exception:
        return None


def encrypt_bytes(raw: bytes) -> tuple[bytes, str]:
    dp = _dpapi_protect(raw)
    if dp is not None:
        return dp, "dpapi"
    return _local_encrypt(raw), "local_key"


def decrypt_bytes(token: bytes) -> tuple[bytes | None, str]:
    if token.startswith(b"DPAPI1:"):
        return _dpapi_unprotect(token), "dpapi"
    if token.startswith(b"LOCAL1:"):
        return _local_decrypt(token), "local_key"
    return None, "unknown"


def vault_backend() -> str:
    if VAULT_FILE.is_file():
        try:
            head = VAULT_FILE.read_bytes()[:7]
            if head == b"DPAPI1:":
                return "dpapi"
            if head == b"LOCAL1:":
                return "local_key"
        except Exception:
            pass
    if sys.platform == "win32" and _dpapi_protect(b"probe") is not None:
        return "dpapi"
    return "local_key"


def _replace_file_safe(tmp: Path, dst: Path) -> None:
    for attempt in range(4):
        try:
            os.replace(tmp, dst)
            return
        except PermissionError:
            if attempt == 3:
                raise
            time.sleep(0.02 * (attempt + 1))


# ---------------- 偏好读写 ----------------

def _read_prefs_file() -> dict:
    prefs = dict(DEFAULT_PREFS)
    if PREFS_FILE.is_file():
        raw = json.loads(PREFS_FILE.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            for k in ("enabled", "local_only", "redact_paths", "redact_amounts", "block_secrets"):
                if k in raw and isinstance(raw[k], bool):
                    prefs[k] = raw[k]
    return prefs


def get_prefs() -> dict:
    try:
        prefs = _read_prefs_file()
    except Exception:
        prefs = dict(DEFAULT_PREFS)
    env_en = os.environ.get("BOTCABIN_PRIVACY_FIREWALL", "").strip().lower()
    if env_en in ("1", "true", "yes", "on"):
        prefs["enabled"] = True
    elif env_en in ("0", "false", "no", "off"):
        prefs["enabled"] = False
    env_lo = os.environ.get("BOTCABIN_LOCAL_ONLY", "").strip().lower()
    if env_lo in ("1", "true", "yes", "on"):
        prefs["local_only"] = True
        prefs["enabled"] = True
    elif env_lo in ("0", "false", "no", "off"):
        prefs["local_only"] = False
    if prefs["enabled"]:
        prefs["block_secrets"] = True
    return prefs


def update_prefs(patch: dict) -> dict:
    """只持久化文件本身，不把环境变量覆盖值写死进 privacy_prefs.json。"""
    if not isinstance(patch, dict):
        return {"ok": False, "message": "偏好参数必须是对象"}
    with _LOCK:
        try:
            prefs = _read_prefs_file()
        except Exception:
            prefs = dict(DEFAULT_PREFS)
        for k in ("enabled", "local_only", "redact_paths", "redact_amounts"):
            if k in patch:
                prefs[k] = bool(patch[k])
        if prefs["enabled"]:
            prefs["block_secrets"] = True
        PREFS_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = PREFS_FILE.with_name(f"{PREFS_FILE.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(prefs, ensure_ascii=False, indent=2), encoding="utf-8")
        _replace_file_safe(tmp, PREFS_FILE)
    return {"ok": True, "prefs": get_prefs()}


# ---------------- 加密仓库读写 ----------------

def _empty_vault() -> dict:
    return {"version": 1, "custom_terms": [], "sessions": {}}


def _load_vault(strict: bool = False) -> dict:
    if not VAULT_FILE.is_file():
        return _empty_vault()
    try:
        token = VAULT_FILE.read_bytes()
    except Exception as e:
        if strict:
            raise VaultDecryptError("无法读取本机隐私仓库，已阻断外发（fail-closed）") from e
        return _empty_vault()
    raw, _ = decrypt_bytes(token)
    if not raw:
        if strict:
            raise VaultDecryptError("本机隐私仓库解密失败，已阻断外发（fail-closed）；请检查当前用户态或重置仓库")
        return _empty_vault()
    try:
        obj = json.loads(raw.decode("utf-8"))
        if not isinstance(obj, dict):
            raise ValueError("vault_not_dict")
        terms = obj.get("custom_terms") if isinstance(obj.get("custom_terms"), list) else []
        sessions = obj.get("sessions") if isinstance(obj.get("sessions"), dict) else {}
        return {"version": 1, "custom_terms": terms, "sessions": sessions}
    except Exception as e:
        if strict:
            raise VaultDecryptError("本机隐私仓库内容损坏，已阻断外发（fail-closed）") from e
        return _empty_vault()


def _save_vault(data: dict) -> None:
    VAULT_FILE.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    enc, _ = encrypt_bytes(raw)
    tmp = VAULT_FILE.with_name(f"{VAULT_FILE.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_bytes(enc)
    _replace_file_safe(tmp, VAULT_FILE)


def _prune_sessions(sessions: dict, now: float | None = None) -> dict:
    now_ts = float(now if now is not None else time.time())
    kept = []
    for sid, rec in sessions.items():
        if not isinstance(rec, dict):
            continue
        ts_val = float(rec.get("updated_ts") or 0)
        if ts_val and (now_ts - ts_val) > SESSION_TTL_S:
            continue
        kept.append((ts_val, sid, rec))
    kept.sort(key=lambda x: x[0], reverse=True)
    return {sid: rec for _, sid, rec in kept[:MAX_SESSIONS]}


# ---------------- 自定义敏感词典 CRUD ----------------

def list_custom_terms() -> list[dict]:
    """返回自定义敏感词条（脱敏展示值，不回传完整原文）。"""
    with _LOCK:
        v = _load_vault(strict=False)
    out = []
    for t in v["custom_terms"]:
        if not isinstance(t, dict):
            continue
        out.append({
            "id": str(t.get("id") or ""),
            "tag": str(t.get("tag") or "ENTITY"),
            "label": str(t.get("label") or ""),
            "masked_value": mask_value(str(t.get("value") or "")),
            "created_ts": float(t.get("created_ts") or 0),
        })
    return out


def raw_custom_terms(strict: bool = True) -> list[dict]:
    with _LOCK:
        v = _load_vault(strict=strict)
    return [t for t in v["custom_terms"] if isinstance(t, dict) and str(t.get("value") or "").strip()]


_raw_custom_terms = raw_custom_terms


def add_custom_term(value: str, tag: str = "ENTITY", label: str = "") -> dict:
    val = str(value or "").strip()
    if not val:
        return {"ok": False, "message": "敏感词不能为空"}
    if len(val) > 120 or "\n" in val or "\r" in val:
        return {"ok": False, "message": "敏感词长度需在 1–120 字符且不能换行"}
    if "{{" in val or "}}" in val:
        return {"ok": False, "message": "敏感词不能包含占位符标记 {{ 或 }}"}
    tg = str(tag or "ENTITY").strip().upper()
    if not _TAG_RE.match(tg):
        tg = "ENTITY"
    lbl = str(label or "").strip()[:40]
    with _LOCK:
        v = _load_vault(strict=True)
        terms = v["custom_terms"]
        for existing in terms:
            if isinstance(existing, dict) and str(existing.get("value") or "") == val:
                existing["tag"] = tg
                if lbl:
                    existing["label"] = lbl
                _save_vault(v)
                return {
                    "ok": True,
                    "item": {
                        "id": existing["id"],
                        "tag": existing["tag"],
                        "label": existing.get("label") or "",
                        "masked_value": mask_value(val),
                    },
                }
        if len(terms) >= MAX_CUSTOM_TERMS:
            return {"ok": False, "message": "自定义敏感词最多 %d 条" % MAX_CUSTOM_TERMS}
        tid = "t_" + hashlib.sha256(f"{time.time()}:{val}".encode("utf-8")).hexdigest()[:10]
        rec = {"id": tid, "tag": tg, "label": lbl, "value": val, "created_ts": time.time()}
        terms.append(rec)
        _save_vault(v)
    return {
        "ok": True,
        "item": {"id": tid, "tag": tg, "label": lbl, "masked_value": mask_value(val)},
    }


def delete_custom_term(term_id: str) -> dict:
    tid = str(term_id or "").strip()
    if not tid:
        return {"ok": False, "message": "缺少 term id"}
    with _LOCK:
        v = _load_vault(strict=True)
        before = len(v["custom_terms"])
        v["custom_terms"] = [
            t for t in v["custom_terms"]
            if not (isinstance(t, dict) and str(t.get("id") or "") == tid)
        ]
        if len(v["custom_terms"]) == before:
            return {"ok": False, "message": "词条不存在"}
        _save_vault(v)
    return {"ok": True, "deleted": tid}


def clear_vault(clear_terms: bool = False) -> dict:
    with _LOCK:
        if clear_terms:
            v = _empty_vault()
        else:
            v = _load_vault(strict=False)
            v["sessions"] = {}
        _save_vault(v)
    return {"ok": True, "cleared_terms": bool(clear_terms)}


# ---------------- 任务级占位符映射表（原子事务） ----------------

def get_session_map(task_id: str) -> dict[str, str]:
    sid = str(task_id or "").strip()
    if not sid:
        return {}
    with _LOCK:
        v = _load_vault(strict=False)
        rec = v["sessions"].get(sid)
        if not isinstance(rec, dict):
            return {}
        ph = rec.get("placeholders")
        if not isinstance(ph, dict):
            return {}
        return {str(k): str(val) for k, val in ph.items() if k and val}


def update_session_atomic(task_id: str, updater, now: float | None = None):
    """在锁内原子执行 read → compute → write，避免同任务并发续发竞争覆盖。"""
    sid = str(task_id or "").strip()
    now_ts = float(now if now is not None else time.time())
    with _LOCK:
        v = _load_vault(strict=True)
        rec = v["sessions"].get(sid) if sid else None
        existing = (
            {str(k): str(val) for k, val in (rec.get("placeholders") or {}).items() if k and val}
            if isinstance(rec, dict) and isinstance(rec.get("placeholders"), dict)
            else {}
        )
        result, new_map = updater(existing)
        if sid and new_map and new_map != existing:
            v["sessions"][sid] = {"placeholders": dict(new_map), "updated_ts": now_ts}
            v["sessions"] = _prune_sessions(v["sessions"], now=now_ts)
            _save_vault(v)
        return result


def save_session_map(task_id: str, placeholders: dict[str, str], now: float | None = None) -> int:
    sid = str(task_id or "").strip()
    if not sid or not placeholders:
        return 0
    def _merge(existing):
        merged = dict(existing)
        for k, val in placeholders.items():
            if k and val:
                merged[str(k)] = str(val)
        return len(merged), merged
    return update_session_atomic(sid, _merge, now=now)


# ---------------- 脱敏审计日志（绝不含原文） ----------------

def append_audit(row: dict) -> None:
    safe = {
        "ts": float(row.get("ts") or time.time()),
        "task_id_hash": str(row.get("task_id_hash") or "")[:16],
        "op": str(row.get("op") or "dispatch")[:24],
        "agent": str(row.get("agent") or "")[:40],
        "action": str(row.get("action") or "pass")[:24],
        "sensitivity": str(row.get("sensitivity") or "public")[:20],
        "rule_hits": row.get("rule_hits") if isinstance(row.get("rule_hits"), dict) else {},
        "placeholder_count": int(row.get("placeholder_count") or 0),
        "outbound_sha256": str(row.get("outbound_sha256") or "")[:16],
    }
    with _LOCK:
        try:
            AUDIT_FILE.parent.mkdir(parents=True, exist_ok=True)
            with AUDIT_FILE.open("a", encoding="utf-8") as f:
                f.write(json.dumps(safe, ensure_ascii=False) + "\n")
            if AUDIT_FILE.stat().st_size > 512 * 1024:
                lines = AUDIT_FILE.read_text(encoding="utf-8", errors="replace").splitlines()
                tmp = AUDIT_FILE.with_name(f"{AUDIT_FILE.name}.{os.getpid()}.tmp")
                tmp.write_text("\n".join(lines[-MAX_AUDIT_ROWS:]) + "\n", encoding="utf-8")
                _replace_file_safe(tmp, AUDIT_FILE)
        except Exception:
            pass


def read_audit(limit: int = 50) -> list[dict]:
    try:
        n = max(1, min(200, int(limit)))
    except (TypeError, ValueError):
        n = 50
    if not AUDIT_FILE.is_file():
        return []
    out = []
    try:
        lines = AUDIT_FILE.read_text(encoding="utf-8", errors="replace").splitlines()
        for line in lines[-n:]:
            try:
                obj = json.loads(line)
                if isinstance(obj, dict):
                    out.append(obj)
            except Exception:
                continue
    except Exception:
        return []
    out.reverse()
    return out


def status_summary() -> dict:
    prefs = get_prefs()
    vault_error = ""
    terms: list[dict] = []
    session_count = 0
    with _LOCK:
        try:
            v = _load_vault(strict=True)
            v["sessions"] = _prune_sessions(v["sessions"])
            session_count = len(v["sessions"])
            for t in v["custom_terms"]:
                if not isinstance(t, dict):
                    continue
                terms.append({
                    "id": str(t.get("id") or ""),
                    "tag": str(t.get("tag") or "ENTITY"),
                    "label": str(t.get("label") or ""),
                    "masked_value": mask_value(str(t.get("value") or "")),
                    "created_ts": float(t.get("created_ts") or 0),
                })
        except VaultDecryptError as e:
            vault_error = str(e)
    audit = read_audit(limit=50)
    blocked_count = sum(1 for a in audit if str(a.get("action") or "").startswith("blocked"))
    redacted_count = sum(1 for a in audit if a.get("action") == "redacted")
    return {
        "ok": not bool(vault_error),
        "vault_error": vault_error,
        "prefs": prefs,
        "backend": vault_backend(),
        "custom_terms": terms,
        "custom_term_count": len(terms),
        "active_sessions": session_count,
        "recent_audit_count": len(audit),
        "recent_redacted_count": redacted_count,
        "recent_blocked_count": blocked_count,
    }
