# -*- coding: utf-8 -*-
"""agent_plugin.py —— 执行体插件加载器(插排机制 v1,2026-11-26)。

目标:新执行体接入 = 丢一个 <name>.plugin.json 进 scripts/plugins/ 即插,
     零核心代码改动;异构应用再补一个实现约定契约的自定义驱动 py。

manifest 最小结构:
    {
      "name": "doubaox",
      "driver": "generic_cdp",            // generic_cdp 或 "module:<py模块名>"
      "enabled": true,
      "timeout": 180,
      "description": "…",
      "match": {"en": ["doubaox"], "zh": ["豆宝X"], "asr": ["都宝X"]},
      "cdp":   { … generic_cdp 参数(端口/进程名/选择器/发送方式/真鼠标开关) … },
      "models": { … 别名+档位链(可选;缺省=不切档,保持当前) … }
    }

契约(自定义驱动 module:x 需实现,函数式或类均可):
    ensure() / send_and_collect(text, timeout) / select_model(name) / visibility()

合并规则:内置 agent_registry.json 优先(同名插件被忽略),插件仅追加。
"""
from __future__ import annotations

import json
import re
import threading
import time
from pathlib import Path

PLUGINS_DIR = Path(__file__).resolve().parent / "plugins"
# beta.3 B3-06: 启用/默认状态覆盖层放在数据目录, 更新 EXE/重装插件文件不重置
# 用户选择。manifest 里的 enabled/default 只作为初始值。
DATA = Path(__file__).resolve().parent.parent / "data"
STATE_FILE = DATA / "plugins_state.json"
_lock = threading.Lock()
_cache: dict | None = None
_cache_ts: float = 0.0
RELOAD_INTERVAL = 5.0  # 秒;目录有变化自动重载(丢文件即插,免重启守护)


def _load_state() -> dict:
    try:
        if not STATE_FILE.is_file():
            return {}
        d = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _save_state(state: dict) -> bool:
    try:
        STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2),
                              encoding="utf-8")
        return True
    except Exception:
        return False


def _apply_overlay(m: dict, state: dict) -> dict:
    ent = state.get(m.get("name"))
    if isinstance(ent, dict):
        if "enabled" in ent:
            m["enabled"] = bool(ent.get("enabled"))
        if "default" in ent:
            m["default"] = bool(ent.get("default"))
    return m


def plugins_dir() -> Path:
    PLUGINS_DIR.mkdir(parents=True, exist_ok=True)
    return PLUGINS_DIR


def _parse_manifest(path: Path) -> dict | None:
    try:
        m = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(m, dict):
        return None
    name = str(m.get("name") or "").strip().lower()
    driver = str(m.get("driver") or "").strip()
    if not re.fullmatch(r"[a-z][a-z0-9_\-]{1,31}", name) or not driver:
        return None  # name 必须是合法标识符;driver 必填
    m["_source"] = path.name
    m.setdefault("enabled", True)
    m.setdefault("timeout", 180)
    m.setdefault("default", False)
    m.setdefault("description", "")
    m.setdefault("match", {})
    m.setdefault("models", {})
    m["plugin"] = True
    return m


def load_plugins(force: bool = False) -> dict:
    """扫描 plugins/*.plugin.json → {name: manifest}。带 5s 缓存,丢文件即插。"""
    global _cache, _cache_ts
    now = time.time()
    with _lock:
        if not force and _cache is not None and (now - _cache_ts) < RELOAD_INTERVAL:
            return _cache
        out: dict = {}
        state = _load_state()
        try:
            for p in sorted(plugins_dir().glob("*.plugin.json")):
                m = _parse_manifest(p)
                if m and m["name"] not in out:
                    out[m["name"]] = _apply_overlay(m, state)
        except Exception:
            pass
        _cache = out
        _cache_ts = now
        return out


def merged_registry(builtin: dict) -> dict:
    """内置 registry + 插件(内置同名优先,插件只追加)。"""
    reg = dict(builtin or {})
    for name, m in load_plugins().items():
        if name in reg:
            continue
        reg[name] = m
    return reg


def match_agent(manifest: dict, text: str) -> bool:
    """manifest.match 点名匹配:en 走词边界正则,zh/asr 走子串(与内置规则同款)。"""
    t = (text or "").lower()
    mt = manifest.get("match") or {}
    ens = [w for w in (mt.get("en") or []) if w]
    if ens:
        boundary = r"(?<![a-z0-9])(%s)(?![a-z0-9_\-])" % "|".join(
            re.escape(w) for w in ens)
        if re.search(boundary, t):
            return True
    for w in list(mt.get("zh") or []) + list(mt.get("asr") or []):
        if w and w in (text or ""):
            return True
    return False


def model_chain(manifest: dict, text: str, complexity: str = "simple") -> list:
    """manifest.models → 档位链(点名别名优先,含兜底顺序);无 models 配置返回 []。"""
    mm = manifest.get("models") or {}
    tiers = mm.get("tiers") or {}
    chain = []
    tl = (text or "").lower()
    for alias, full in (mm.get("named") or {}).items():
        if alias and alias in tl and full not in chain:
            chain.append(full)
    for m in tiers.get(complexity) or tiers.get("simple") or []:
        if m not in chain:
            chain.append(m)
    return chain


def driver_module_name(manifest: dict) -> str | None:
    """'module:xyz' → 'xyz';generic_cdp → None(走通用驱动)。"""
    d = str(manifest.get("driver") or "")
    return d[7:] if d.startswith("module:") else None


# ---------------- 导入入口(v2.1,2026-11-26):配置页/向导共用 ----------------

def _validate(obj) -> tuple[dict | None, str]:
    if isinstance(obj, str):
        try:
            obj = json.loads(obj)
        except Exception as e:
            return None, "manifest 不是合法 JSON:%s" % e
    if not isinstance(obj, dict):
        return None, "manifest 必须是 JSON 对象"
    name = str(obj.get("name") or "").strip().lower()
    driver = str(obj.get("driver") or "").strip()
    if not re.fullmatch(r"[a-z][a-z0-9_\-]{1,31}", name):
        return None, "name 非法(小写字母开头,2-32 位 [a-z0-9_-]):%r" % name
    if not (driver == "generic_cdp" or driver.startswith("module:")):
        return None, "driver 必须是 generic_cdp 或 module:<模块名>"
    if driver == "generic_cdp" and not (obj.get("cdp") or {}).get("port"):
        return None, "generic_cdp 需要填 cdp.port"
    obj.setdefault("enabled", True)
    obj.setdefault("timeout", 180)
    obj.setdefault("default", False)
    obj.setdefault("description", "")
    obj.setdefault("match", {})
    obj.setdefault("models", {})
    obj["plugin"] = True
    obj["_source"] = "%s.plugin.json" % name
    return obj, ""


def install_manifest(data, allow_overwrite: bool = False) -> dict:
    """安装 manifest(dict 或 JSON 字符串):校验 → 落盘 plugins/ → 立即重载。"""
    m, err = _validate(data)
    if not m:
        return {"ok": False, "message": err}
    name = m["name"]
    try:
        reg_builtin = json.loads((plugins_dir().parent / "agent_registry.json")
                                 .read_text(encoding="utf-8"))
    except Exception:
        reg_builtin = {}
    if name in (reg_builtin or {}):
        return {"ok": False, "message": "%s 与内置执行体重名,请换一个 name" % name}
    dst = plugins_dir() / ("%s.plugin.json" % name)
    if dst.exists() and not allow_overwrite:
        return {"ok": False, "message": "%s 已安装(如要覆盖请先停用并删除)" % name}
    try:
        dst.write_text(json.dumps(m, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception as e:
        return {"ok": False, "message": "写入失败:%s" % e}
    load_plugins(force=True)
    return {"ok": True, "name": name, "message": "已安装并生效(路由即刻可用)"}


def set_plugin_enabled(name: str, enabled: bool) -> dict:
    dst = plugins_dir() / ("%s.plugin.json" % name)
    if not dst.exists():
        return {"ok": False, "message": "插件 %s 未安装" % name}
    state = _load_state()
    ent = state.get(name) if isinstance(state.get(name), dict) else {}
    ent["enabled"] = bool(enabled)
    state[name] = ent
    if not _save_state(state):
        return {"ok": False, "message": "保存插件状态失败"}
    load_plugins(force=True)
    return {"ok": True, "name": name, "enabled": bool(enabled)}


def set_plugin_default(name: str, default: bool = True) -> dict:
    """设/清插件执行体的默认标记(写数据目录覆盖层, 不写 manifest/内置表)。

    default=True 时清掉其它插件的 default; 内置表的 default 由调用方
    (agent_router.set_default) 负责清掉, 保证全局只有一个默认执行体。
    """
    pdir = plugins_dir()
    target = pdir / ("%s.plugin.json" % name)
    if not target.exists():
        return {"ok": False, "message": "插件 %s 未安装" % name}
    try:
        state = _load_state()
        names = set(load_plugins().keys())
        for p in sorted(pdir.glob("*.plugin.json")):
            try:
                m = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(m, dict) and m.get("name"):
                    names.add(str(m["name"]).strip().lower())
            except Exception:
                continue
        for n in names:
            ent = state.get(n) if isinstance(state.get(n), dict) else {}
            ent["default"] = bool(default and n == name)
            state[n] = ent
        if not _save_state(state):
            return {"ok": False, "message": "保存插件状态失败"}
    except Exception as e:
        return {"ok": False, "message": "修改失败:%s" % e}
    load_plugins(force=True)
    return {"ok": True, "name": name, "default": bool(default)}


def clear_plugin_defaults() -> int:
    """清除所有插件在覆盖层中的 default 标记(切回内置默认执行体时用)。"""
    changed = 0
    try:
        state = _load_state()
        for n, ent in list(state.items()):
            if isinstance(ent, dict) and ent.get("default"):
                ent = dict(ent)
                ent["default"] = False
                state[n] = ent
                changed += 1
        if changed:
            _save_state(state)
            load_plugins(force=True)
    except Exception:
        return 0
    return changed


def uninstall_plugin(name: str) -> dict:
    dst = plugins_dir() / ("%s.plugin.json" % name)
    if not dst.exists():
        return {"ok": False, "message": "插件 %s 未安装" % name}
    try:
        dst.unlink()
    except Exception as e:
        return {"ok": False, "message": "删除失败:%s" % e}
    state = _load_state()
    if name in state:
        state.pop(name, None)
        _save_state(state)
    load_plugins(force=True)
    return {"ok": True, "name": name}


def plugins_detail(builtin: dict | None = None) -> list:
    """已装插件明细(配置页导入卡数据源)。"""
    out = []
    for name, m in load_plugins().items():
        out.append({
            "name": name,
            "driver": m.get("driver", ""),
            "enabled": bool(m.get("enabled")),
            "source": m.get("_source", ""),
            "description": m.get("description", ""),
            "builtin_conflict": name in (builtin or {}),
        })
    return out
