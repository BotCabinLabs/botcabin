# -*- coding: utf-8 -*-
"""event_schema.py —— beta.4 M10/B4-26 本地事件 schema（最小本地观测）。

只定义事件类型与白名单字段；默认不接前端、不上传、不扩 Worker 白名单。
所有字段必须短、可枚举；绝不接受任务正文/回复/路径/令牌/自定义模型原始 id。
E4 完整埋点/本地统计与 Worker 扩展复用本 schema。
"""
from __future__ import annotations

import re

SCHEMA_VERSION = 1

# 事件 -> 允许字段
EVENT_FIELDS: dict[str, set[str]] = {
    "console_page_view": {"source", "kind"},
    "dispatch_focus": {"source", "first_run"},
    "model_picker_open": {"agent", "model_count_bucket", "source_group_count_bucket"},
    "model_source_expand": {"source_group"},
    "model_select": {"agent", "model_family", "is_custom_model", "source_group",
                     "free", "thinking_supported"},
    "thinking_level_change": {"agent", "model_family", "level", "result"},
    "dispatch_submit": {"route_mode", "agent", "model_family", "attachments",
                        "result"},
    "route_decision": {"agent", "model_family", "source_group", "reason_code",
                       "candidate_count_bucket", "fallback"},
    "task_action": {"action", "result", "error_code", "stage"},
    "ui_error": {"error_code", "category", "ui_state", "action", "screen",
                 "retryable"},
    "error_action_click": {"error_code", "action", "result"},
    "feedback_submit": {"category", "has_diagnostic"},
    "update_check": {"phase", "result"},
}

ENUMS: dict[str, set[str]] = {
    "source": {"console", "web", "voice", "mcp", "recurring"},
    "kind": {"home", "tasks", "needs", "focus", "automations", "templates",
             "memory", "decisions", "agents", "usage", "settings", "diag",
             "help", "plugins", "welcome", "other"},
    "source_group": {"product_catalog", "opencode_config", "opencode_cli",
                     "opencode_cache", "opencode_builtin", "dsh_config",
                     "magpie_cache", "dsh_builtin", "mixed", "other"},
    "route_mode": {"agent", "model", "auto"},
    "result": {"created", "queued", "rejected", "confirm", "ok", "failed",
               "cancelled"},
    "action": {"retry", "handoff", "login", "wait_retry", "copy_diag",
               "stop", "pause", "resume", "archive", "adopt", "review",
               "compare", "answer", "confirm", "reject", "accept",
               "recollect", "check_app", "check_quota", "none",
               "fork", "budget", "schedule",
               "template_apply", "template_save", "template_delete",
               "example_fill", "view_failures", "view_needs",
               "automation_toggle", "plan_create", "plan_reassign",
               "memory_save", "memory_delete", "workspace_save",
               "workspace_delete", "a2a_toggle",
               "onboarding_start", "onboarding_complete", "onboarding_skip"},
    "phase": {"check", "download", "install", "done", "failed"},
    "level": {"low", "medium", "high", "xhigh", "max", "auto", "off"},
    "ui_state": {"inline", "dialog", "toast"},
    "screen": {"home", "tasks", "needs", "focus", "automations", "templates",
               "memory", "decisions", "agents", "usage", "settings", "diag",
               "help", "plugins", "welcome", "other"},
    "category": {"network", "http", "auth", "validation", "server", "unknown",
                 "bug", "feature", "ux", "other"},
}
_STR_MAX = 64
_CODE_RE = re.compile(r"^[A-Z][A-Z0-9_]{1,48}$")
# 永远禁止出现的字段（即使调用方误传）
FORBIDDEN_FIELDS = {
    "prompt", "text", "reply", "message", "path", "task_id", "url", "token",
    "cookie", "authorization", "model", "model_id", "provider", "email",
}


BOOL_FIELDS = {"first_run", "is_custom_model", "free", "thinking_supported",
               "retryable", "fallback", "has_diagnostic"}
INT_FIELDS = {"model_count_bucket", "source_group_count_bucket",
              "attachments", "candidate_count_bucket"}


def validate_event(event: str, props: dict | None = None) -> dict:
    """校验并返回白名单事件；未知事件/字段/类型/枚举/超长一律抛 ValueError。

    类型规则与前端 analytics.js / Worker 白名单对齐：布尔/整数/字符串各归其位，
    不接受 dict/list 强转字符串，也不把数字/布尔塞进字符串字段。
    """
    if event not in EVENT_FIELDS:
        raise ValueError("unknown_event: %s" % event)
    allowed = EVENT_FIELDS[event]
    out: dict = {}
    for k, v in (props or {}).items():
        if k == "version":
            if not isinstance(v, str):
                raise ValueError("bad_type: version")
            s = v.strip()
            if not s or len(s) > 40 or not re.match(r"^[0-9A-Za-z._\-]+$", s):
                raise ValueError("bad_value: version")
            out[k] = s
            continue
        if k in FORBIDDEN_FIELDS or k not in allowed:
            raise ValueError("forbidden_field: %s" % k)
        if k in BOOL_FIELDS:
            if not isinstance(v, bool):
                raise ValueError("bad_type: %s" % k)
            out[k] = v
            continue
        if k in INT_FIELDS:
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                raise ValueError("bad_type: %s" % k)
            if isinstance(v, float) and not v.is_integer():
                raise ValueError("bad_type: %s" % k)
            iv = int(v)
            if iv < 0 or iv > 1000000:
                raise ValueError("bad_value: %s" % k)
            out[k] = iv
            continue
        if v is None:
            continue
        if not isinstance(v, str):
            raise ValueError("bad_type: %s" % k)
        s = v.strip()
        if not s:
            continue
        if len(s) > _STR_MAX or "\n" in s or "\r" in s:
            raise ValueError("invalid_value: %s" % k)
        enum = ENUMS.get(k)
        if enum is not None and s not in enum:
            raise ValueError("invalid_enum: %s" % k)
        if k == "error_code" and not _CODE_RE.match(s):
            raise ValueError("invalid_error_code")
        out[k] = s
    return out
