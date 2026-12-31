# -*- coding: utf-8 -*-
"""NF-07 统一模板/工作流库：本地 JSON、严格校验、无网络/代码执行。"""
from __future__ import annotations

import copy
import json
import math
import os
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
SCHEMA_VERSION = 1
MAX_TEMPLATES = 50
MAX_STEPS = 8
MAX_VARIABLES = 20
_LOCK = threading.RLock()

LIMITS = {
    "max_templates": MAX_TEMPLATES,
    "max_steps": MAX_STEPS,
    "max_variables": MAX_VARIABLES,
    "name": 80,
    "description": 300,
    "goal": 4000,
    "step_title": 120,
    "instruction": 4000,
    "acceptance": 600,
    "agent": 60,
    "model": 120,
    "effort": 40,
    "skill": 120,
    "source": 200,
    "depends_on": 64,
}
_KINDS = {"task", "plan", "pipeline"}
_ID_RE = re.compile(r"^tl_[0-9a-f]{8}$")
_VARIABLE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_PLACEHOLDER_RE = re.compile(r"\{\{([^{}]*)\}\}")
_URL_RE = re.compile(r"(?i)(?:\b[a-z][a-z0-9+.-]*://|\bwww\.)")
_WINDOWS_PATH_RE = re.compile(r"(?i)(?<![a-z0-9_])[a-z]:[\\/]")
_UNC_PATH_RE = re.compile(r"\\\\[^\\\s]+\\[^\\\s]+")
_UNIX_PATH_RE = re.compile(r"(?<![\w:])/(?:[^/\s]+/)+[^/\s]*")
_HOME_PATH_RE = re.compile(r"(?<!\w)~[\\/]")
_SECRET_RE = re.compile(
    r"(?i)(?:\b(?:cookie|token|password|passwd|pwd|secret|api[_-]?key|"
    r"access[_-]?key|authorization)\b|密码|口令|令牌|密钥)"
    r"\s*[\"']?\s*(?::|：|=|是|为)\s*[^\s,;，；]+"
)
_BEARER_RE = re.compile(r"(?i)\bbearer\s+[a-z0-9._~+/=-]{8,}")


def _path() -> Path:
    return Path(DATA) / "template_library.json"


def limits() -> dict[str, int]:
    return dict(LIMITS)


def _check_safe(text: str, label: str) -> None:
    if "\x00" in text:
        raise ValueError(f"{label}包含非法字符")
    if (_URL_RE.search(text) or _WINDOWS_PATH_RE.search(text)
            or _UNC_PATH_RE.search(text) or _UNIX_PATH_RE.search(text)
            or _HOME_PATH_RE.search(text)):
        raise ValueError(f"{label}不能包含绝对路径或 URL")
    if _SECRET_RE.search(text) or _BEARER_RE.search(text):
        raise ValueError(f"{label}不能包含凭据或密码")


def _text(value: Any, label: str, limit: int, *, required: bool = False) -> str:
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise ValueError(f"{label}必须是字符串")
    text = value.strip()
    if required and not text:
        raise ValueError(f"{label}不能为空")
    if len(text) > limit:
        raise ValueError(f"{label}过长（最多 {limit} 字）")
    _check_safe(text, label)
    return text


def _timestamp(value: Any, label: str, default: float) -> float:
    if value in (None, ""):
        return float(default)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label}必须是时间戳")
    result = float(value)
    if not math.isfinite(result) or result < 0:
        raise ValueError(f"{label}不合法")
    return result


def _normalize_step(raw: Any, index: int) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError(f"第 {index} 步必须是对象")
    prefix = f"第 {index} 步"
    depends_raw = raw.get("depends_on", [])
    if not isinstance(depends_raw, list) or len(depends_raw) > MAX_STEPS:
        raise ValueError(f"{prefix}依赖必须是至多 {MAX_STEPS} 项的列表")
    depends = [
        _text(v, f"{prefix}依赖", LIMITS["depends_on"], required=True)
        for v in depends_raw
    ]
    approval = raw.get("approval_after", False)
    if not isinstance(approval, bool):
        raise ValueError(f"{prefix}审批标记必须是布尔值")
    return {
        "title": _text(raw.get("title"), f"{prefix}标题", LIMITS["step_title"]),
        "instruction": _text(raw.get("instruction"), f"{prefix}说明", LIMITS["instruction"]),
        "agent": _text(raw.get("agent"), f"{prefix}执行体", LIMITS["agent"]),
        "model": _text(raw.get("model"), f"{prefix}模型", LIMITS["model"]),
        "depends_on": depends,
        "approval_after": approval,
        "acceptance": _text(raw.get("acceptance"), f"{prefix}验收", LIMITS["acceptance"]),
    }


def _normalize(raw: Any, *, now: float | None = None) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError("模板必须是对象")
    now = time.time() if now is None else float(now)
    kind = _text(raw.get("kind"), "模板类型", 20, required=True)
    if kind not in _KINDS:
        raise ValueError("模板类型仅支持 task、plan、pipeline")
    steps_raw = raw.get("steps", [])
    if not isinstance(steps_raw, list):
        raise ValueError("模板步骤必须是列表")
    if len(steps_raw) > MAX_STEPS:
        raise ValueError(f"模板最多 {MAX_STEPS} 步")
    variables_raw = raw.get("variables", [])
    if not isinstance(variables_raw, list):
        raise ValueError("模板变量必须是列表")
    if len(variables_raw) > MAX_VARIABLES:
        raise ValueError(f"模板最多 {MAX_VARIABLES} 个变量")
    variables: list[str] = []
    for value in variables_raw:
        if not isinstance(value, str) or not _VARIABLE_RE.fullmatch(value):
            raise ValueError("变量名不合法")
        if value in variables:
            raise ValueError(f"变量名重复：{value}")
        variables.append(value)
    template_id = raw.get("id") or ""
    if not isinstance(template_id, str):
        raise ValueError("模板 ID 不合法")
    template_id = template_id.strip()
    if template_id and not _ID_RE.fullmatch(template_id):
        raise ValueError("模板 ID 不合法")
    return {
        "id": template_id,
        "name": _text(raw.get("name"), "模板名称", LIMITS["name"], required=True),
        "kind": kind,
        "description": _text(raw.get("description"), "模板描述", LIMITS["description"]),
        "goal": _text(raw.get("goal"), "模板目标", LIMITS["goal"]),
        "steps": [_normalize_step(v, i) for i, v in enumerate(steps_raw, 1)],
        "variables": variables,
        "agent": _text(raw.get("agent"), "执行体", LIMITS["agent"]),
        "model": _text(raw.get("model"), "模型", LIMITS["model"]),
        "effort": _text(raw.get("effort"), " effort", LIMITS["effort"]),
        "skill": _text(raw.get("skill"), "技能", LIMITS["skill"]),
        "created_at": _timestamp(raw.get("created_at"), "创建时间", now),
        "updated_at": _timestamp(raw.get("updated_at"), "更新时间", now),
        "source": _text(raw.get("source"), "来源", LIMITS["source"]),
    }


def _read() -> list[dict[str, Any]]:
    path = _path()
    if not path.exists():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise ValueError("模板库文件损坏，未执行写入") from None
    if isinstance(raw, list):
        items = raw
    elif isinstance(raw, dict) and isinstance(raw.get("items"), list):
        if raw.get("schema_version", SCHEMA_VERSION) != SCHEMA_VERSION:
            raise ValueError("模板库版本不受支持")
        items = raw["items"]
    else:
        raise ValueError("模板库文件结构无效，未执行写入")
    if len(items) > MAX_TEMPLATES:
        raise ValueError("模板库内容超过上限")
    result: list[dict[str, Any]] = []
    try:
        for item in items:
            rec = _normalize(item)
            if not rec["id"]:
                raise ValueError("missing id")
            result.append(rec)
    except ValueError:
        raise ValueError("模板库内容无效，未执行写入") from None
    ids = [x["id"] for x in result]
    names = [x["name"].casefold() for x in result]
    if len(set(ids)) != len(ids) or len(set(names)) != len(names):
        raise ValueError("模板库存在重复 ID 或名称")
    return result


def _write(items: list[dict[str, Any]]) -> None:
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
    tmp.write_text(json.dumps({
        "schema_version": SCHEMA_VERSION,
        "items": items,
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _sorted(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(items, key=lambda x: (x["updated_at"], x["created_at"], x["id"]),
                  reverse=True)


def _new_id(items: list[dict[str, Any]]) -> str:
    used = {x["id"] for x in items}
    while True:
        template_id = "tl_" + uuid.uuid4().hex[:8]
        if template_id not in used:
            return template_id


def list_templates() -> list[dict[str, Any]]:
    with _LOCK:
        return copy.deepcopy(_sorted(_read()))


def get_template(template_id: str) -> dict[str, Any]:
    if not isinstance(template_id, str) or not template_id.strip():
        raise ValueError("缺少模板 ID")
    template_id = template_id.strip()
    with _LOCK:
        item = next((x for x in _read() if x["id"] == template_id), None)
        if item is None:
            raise ValueError("模板不存在")
        return copy.deepcopy(item)


def save_template(payload: dict[str, Any]) -> dict[str, Any]:
    candidate = _normalize(payload)
    with _LOCK:
        items = _read()
        now = time.time()
        template_id = candidate["id"]
        index = next((i for i, x in enumerate(items) if x["id"] == template_id), -1) \
            if template_id else -1
        if template_id and index < 0:
            raise ValueError("模板不存在")
        duplicate_name = next((x for x in items
                               if x["name"].casefold() == candidate["name"].casefold()
                               and x["id"] != template_id), None)
        if duplicate_name:
            raise ValueError("模板名称已存在")
        if index < 0:
            if len(items) >= MAX_TEMPLATES:
                raise ValueError(f"模板数量已达上限（{MAX_TEMPLATES}）")
            candidate["id"] = _new_id(items)
            candidate["created_at"] = now
            candidate["updated_at"] = now
            items.append(candidate)
        else:
            candidate["created_at"] = items[index]["created_at"]
            candidate["updated_at"] = now
            items[index] = candidate
        _write(items)
        return copy.deepcopy(candidate)


def delete_template(template_id: str) -> dict[str, Any]:
    if not isinstance(template_id, str) or not template_id.strip():
        raise ValueError("缺少模板 ID")
    template_id = template_id.strip()
    with _LOCK:
        items = _read()
        left = [x for x in items if x["id"] != template_id]
        if len(left) == len(items):
            raise ValueError("模板不存在")
        _write(left)
        return {"id": template_id}


def _import_raw(data: Any) -> list[Any]:
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except json.JSONDecodeError:
            raise ValueError("导入 JSON 无效") from None
    if isinstance(data, dict) and "items" in data:
        if data.get("schema_version", SCHEMA_VERSION) != SCHEMA_VERSION:
            raise ValueError("导入模板库版本不受支持")
        data = data["items"]
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        raise ValueError("导入内容必须是模板对象或数组")
    if len(data) > MAX_TEMPLATES:
        raise ValueError(f"一次最多导入 {MAX_TEMPLATES} 个模板")
    return data


def import_templates(data: Any, overwrite: bool = False) -> list[dict[str, Any]]:
    if not isinstance(overwrite, bool):
        raise ValueError("overwrite 必须是布尔值")
    raw_items = _import_raw(data)
    if not raw_items:
        return []
    with _LOCK:
        items = _read()
        working = copy.deepcopy(items)
        imported: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        seen_names: set[str] = set()
        for raw in raw_items:
            rec = _normalize(raw)
            if not rec["id"]:
                rec["id"] = _new_id(working + imported)
            name_key = rec["name"].casefold()
            if rec["id"] in seen_ids or name_key in seen_names:
                raise ValueError("导入内容存在重复 ID 或名称")
            seen_ids.add(rec["id"])
            seen_names.add(name_key)
            by_id = next((x for x in working if x["id"] == rec["id"]), None)
            by_name = next((x for x in working if x["name"].casefold() == name_key), None)
            if by_id and by_name and by_id["id"] != by_name["id"]:
                raise ValueError("模板 ID 与名称指向不同记录")
            conflict = by_id or by_name
            if conflict and not overwrite:
                raise ValueError(f"模板已存在：{rec['name']}")
            if conflict:
                working = [x for x in working if x["id"] != conflict["id"]]
            working.append(rec)
            imported.append(rec)
            if len(working) > MAX_TEMPLATES:
                raise ValueError(f"模板数量已达上限（{MAX_TEMPLATES}）")
        _write(working)
        return copy.deepcopy(imported)


def export_templates(template_id: str | None = None) -> dict[str, Any] | list[dict[str, Any]]:
    if template_id is None or not str(template_id).strip():
        return list_templates()
    return get_template(str(template_id).strip())


def _render_text(text: str, variables: list[str], values: dict[str, Any]) -> str:
    matches = list(_PLACEHOLDER_RE.finditer(text))
    remainder = _PLACEHOLDER_RE.sub("", text)
    unknown = []
    missing = []
    for match in matches:
        name = match.group(1).strip()
        if not _VARIABLE_RE.fullmatch(name) or name not in variables:
            unknown.append(name or "空占位符")
        elif name not in values:
            missing.append(name)
    if "{{" in remainder or "}}" in remainder:
        unknown.append("格式错误")
    if unknown:
        raise ValueError("未知占位符：" + "、".join(dict.fromkeys(unknown)))
    if missing:
        raise ValueError("缺少变量：" + "、".join(dict.fromkeys(missing)))

    def replace(match: re.Match) -> str:
        value = values[match.group(1).strip()]
        if value is None:
            return ""
        if isinstance(value, bool):
            return "true" if value else "false"
        return str(value)

    return _PLACEHOLDER_RE.sub(replace, text)


def _render_value(value: Any, variables: list[str], values: dict[str, Any]) -> Any:
    if isinstance(value, str):
        return _render_text(value, variables, values)
    if isinstance(value, list):
        return [_render_value(x, variables, values) for x in value]
    if isinstance(value, dict):
        return {k: _render_value(v, variables, values) for k, v in value.items()}
    return value


def _referenced_variables(template: dict[str, Any]) -> list[str]:
    used: set[str] = set()
    fields = [template.get(k) for k in
              ("name", "description", "goal", "steps", "agent", "model",
               "effort", "skill", "source")]
    def collect(value: Any) -> None:
        if isinstance(value, str):
            for match in _PLACEHOLDER_RE.finditer(value):
                used.add(match.group(1).strip())
        elif isinstance(value, list):
            for item in value:
                collect(item)
        elif isinstance(value, dict):
            for item in value.values():
                collect(item)
    collect(fields)
    return [name for name in template.get("variables", []) if name in used]


def render_template(template_id: str, values: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(values, dict):
        raise ValueError("变量值必须是对象")
    template = get_template(template_id)
    variables_used = _referenced_variables(template)
    result = copy.deepcopy(template)
    for key in ("name", "description", "goal", "steps", "agent", "model",
                "effort", "skill", "source"):
        result[key] = _render_value(result[key], template["variables"], values)
    result["variables_used"] = variables_used
    return result
