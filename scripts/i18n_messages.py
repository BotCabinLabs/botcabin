# -*- coding: utf-8 -*-
"""Whitelist-based English localization for backend Chinese API messages (beta.5).

Pure functions, no I/O. Only known task/plan/checkin/recurring/template-library/
workspace error sentence templates are translated. Unknown strings are returned
verbatim so user task text and agent replies are never altered. Never raises.
"""
from __future__ import annotations

import re

EXACT_EN = {
    "模板不存在": "Template not found",
    "模板名称已存在": "Template name already exists",
    "缺少模板 ID": "Missing template ID",
    "模板 ID 不合法": "Invalid template ID",
    "模板数量已达上限": "Template limit reached",
    "变量名不合法": "Invalid variable name",
    "模板步骤必须是列表": "Template steps must be a list",
    "缺少变量：": "Missing variables:",
    "未知占位符：": "Unknown placeholders:",
    "未知占位符": "Unknown placeholders",
    "缺少变量": "Missing variables",
    "模板必须是对象": "Template must be an object",
    "模板类型仅支持 task、plan、pipeline": "Template type must be one of task, plan, pipeline",
    "模板变量必须是列表": "Template variables must be a list",
    "模板库文件损坏，未执行写入": "Template library file is corrupted; nothing was written",
    "模板库版本不受支持": "Template library version is not supported",
    "模板库文件结构无效，未执行写入": "Template library file structure is invalid; nothing was written",
    "模板库内容超过上限": "Template library content exceeds the limit",
    "模板库内容无效，未执行写入": "Template library content is invalid; nothing was written",
    "模板库存在重复 ID 或名称": "Template library contains duplicate IDs or names",
    "模板 ID 与名称指向不同记录": "Template ID and name refer to different records",
    "导入 JSON 无效": "Invalid import JSON",
    "导入模板库版本不受支持": "Imported template library version is not supported",
    "导入内容必须是模板对象或数组": "Import content must be a template object or an array",
    "导入内容存在重复 ID 或名称": "Import content contains duplicate IDs or names",
    "overwrite 必须是布尔值": "overwrite must be a boolean",
    "变量值必须是对象": "Variable values must be an object",
    "渲染参数必须是对象": "Render parameters must be an object",
    "导入参数必须是对象": "Import parameters must be an object",
    "模板内容不能为空": "Template content cannot be empty",
    "模板内容过长（最多 4000 字）": "Template content is too long (max 4000 characters)",
    "模板包含非法字符": "Template content contains invalid characters",
    "执行体名称不合法": "Invalid agent name",
    "模板正在保存，请稍后重试": "Template is being saved, please retry shortly",
    "参数必须是对象": "Parameters must be an object",
    "任务目标不能为空": "Task goal cannot be empty",
    "未知计划模板": "Unknown plan template",
    "计划不存在": "Plan not found",
    "每个步骤都需要说明": "Every step needs an instruction",
    "只有草稿计划可以确认执行": "Only draft plans can be confirmed for execution",
    "当前没有等待确认的步骤": "There are no steps waiting for confirmation",
    "只有等待验收的计划可以接受": "Only plans awaiting acceptance can be accepted",
    "计划正在执行或待确认，不能重跑单步": "Plan is running or awaiting confirmation; a single step cannot be rerun",
    "步骤不存在": "Step not found",
    "action 仅支持 approve/stop": "action only supports approve/stop",
    "模板名称不能为空": "Template name cannot be empty",
    "模板需要 2–4 个步骤": "Plan template needs 2-4 steps",
    "内置模板不可删除": "Built-in templates cannot be deleted",
    "周期任务不存在": "Recurring task not found",
    "周期任务格式错误": "Recurring task format is invalid",
    "任务说明不能为空": "Task instruction cannot be empty",
    "任务说明最多 500 字": "Task instruction can be at most 500 characters",
    "周期任务不存在或已被删除": "Recurring task does not exist or has been deleted",
    "签到参数不合法": "Invalid check-in parameters",
    "不支持该执行体签到": "Check-in is not supported for this agent",
    "该执行体不支持签到": "This agent does not support check-in",
    "未找到签到通道": "No check-in channel found",
    "今天已经记录为已签到": "Already recorded as checked in today",
    "签到开关参数不合法": "Invalid check-in toggle value",
    "缺少签到执行体参数": "Missing check-in agent parameter",
    "工作区不存在": "Workspace not found",
    "工作区名称不能为空": "Workspace name cannot be empty",
    "工作区名称已存在": "Workspace name already exists",
    "工作区 ID 不合法": "Invalid workspace ID",
    "缺少工作区 ID": "Missing workspace ID",
    "工作区已达数量上限": "Workspace limit reached",
    "默认工作区不可删除": "The default workspace cannot be deleted",
    "计划任务不存在": "Scheduled plan not found",
    "计划时间格式不合法": "Invalid schedule time format",
    "调度时间不能为空": "Schedule time cannot be empty",
    "任务内容不能为空": "Task content cannot be empty",
}

_FIELD_LABELS = {
    "模板名称": "Template name",
    "模板描述": "Template description",
    "模板目标": "Template goal",
    "模板类型": "Template type",
    "执行体": "Agent",
    "模型": "Model",
    "effort": "Effort",
    "技能": "Skill",
    "来源": "Source",
    "创建时间": "Created time",
    "更新时间": "Updated time",
}
_STEP_FIELDS = {
    "标题": "title",
    "说明": "instruction",
    "执行体": "agent",
    "模型": "model",
    "依赖": "dependency",
    "验收": "acceptance criteria",
    "审批标记": "approval flag",
    "": "",
}
_REASON_EN = {
    "包含非法字符": "contains invalid characters",
    "不能包含绝对路径或 URL": "must not contain absolute paths or URLs",
    "不能包含凭据或密码": "must not contain credentials or passwords",
    "必须是字符串": "must be a string",
    "不能为空": "cannot be empty",
    "必须是时间戳": "must be a timestamp",
    "不合法": "is invalid",
}

_LABEL_GROUP = r"(?:模板名称|模板描述|模板目标|模板类型|执行体|模型|effort|技能|来源|创建时间|更新时间)"
_FIELD_REASON_BODY = r"包含非法字符|不能包含绝对路径或 URL|不能包含凭据或密码|必须是字符串|不能为空|必须是时间戳|不合法"


def _step_field_en(step_no: str, field_zh: str) -> str:
    f = _STEP_FIELDS.get(field_zh, "")
    return f"Step {step_no}" + (f" {f}" if f else "")


_REGEX_RULES = [
    (re.compile(r"^模板数量已达上限[（(](\d+)[）)]$"),
     lambda m: f"Template limit reached ({m.group(1)} max)"),
    (re.compile(r"^一次最多导入 (\d+) 个模板$"),
     lambda m: f"You can import at most {m.group(1)} templates at once"),
    (re.compile(r"^模板最多 (\d+) 步$"),
     lambda m: f"A template can have at most {m.group(1)} steps"),
    (re.compile(r"^模板最多 (\d+) 个变量$"),
     lambda m: f"A template can have at most {m.group(1)} variables"),
    (re.compile(r"^模板最多 (\d+) 个步骤$"),
     lambda m: f"A plan template can have at most {m.group(1)} steps"),
    (re.compile(r"^模板需要 2[–-]4 个步骤$"),
     lambda m: "A plan template needs 2-4 steps"),
    (re.compile(r"^最多保存 (\d+) 个自定义计划模板$"),
     lambda m: f"You can save at most {m.group(1)} custom plan templates"),
    (re.compile(r"^计划最多 (\d+) 步$"),
     lambda m: f"A plan can have at most {m.group(1)} steps"),
    (re.compile(r"^计划至少需要 (\d+) 步$"),
     lambda m: f"A plan needs at least {m.group(1)} steps"),
    (re.compile(r"^任务目标过长[（(]最多 (\d+) 字[）)]$"),
     lambda m: f"Task goal is too long (max {m.group(1)} characters)"),
    (re.compile(r"^模板内容过长[（(]最多 (\d+) 字[）)]$"),
     lambda m: f"Template content is too long (max {m.group(1)} characters)"),
    (re.compile(r"^第 (\d+) 步必须是对象$"),
     lambda m: f"Step {m.group(1)} must be an object"),
    (re.compile(r"^第 (\d+) 步依赖必须是至多 (\d+) 项的列表$"),
     lambda m: f"Step {m.group(1)} dependencies must be a list of at most {m.group(2)} items"),
    (re.compile(r"^第 (\d+) 步审批标记必须是布尔值$"),
     lambda m: f"Step {m.group(1)} approval flag must be a boolean"),
    (re.compile(r"^第 (\d+) 步(标题|说明|执行体|模型|依赖|验收|审批标记)过长[（(]最多 (\d+) 字[）)]$"),
     lambda m: f"{_step_field_en(m.group(1), m.group(2))} is too long (max {m.group(3)} characters)"),
    (re.compile(r"^第 (\d+) 步(标题|说明|执行体|模型|依赖|验收|审批标记)?(" + _FIELD_REASON_BODY + r")$"),
     lambda m: f"{_step_field_en(m.group(1), m.group(2) or '')} {_REASON_EN[m.group(3)]}"),
    (re.compile(r"^(" + _LABEL_GROUP + r")过长[（(]最多 (\d+) 字[）)]$"),
     lambda m: f"{_FIELD_LABELS[m.group(1).strip()]} is too long (max {m.group(2)} characters)"),
    (re.compile(r"^(" + _LABEL_GROUP + r")(" + _FIELD_REASON_BODY + r")$"),
     lambda m: f"{_FIELD_LABELS[m.group(1).strip()]} {_REASON_EN[m.group(2)]}"),
    (re.compile(r"^变量名重复：([A-Za-z0-9_]{1,64})$"),
     lambda m: f"Duplicate variable name: {m.group(1)}"),
    (re.compile(r"^模板已存在：(.{1,80})$"),
     lambda m: f"Template already exists: {m.group(1)}"),
    (re.compile(r"^缺少变量：(.{1,300})$"),
     lambda m: "Missing variables: " + m.group(1).replace("、", ", ")),
    (re.compile(r"^未知占位符：(.{1,300})$"),
     lambda m: "Unknown placeholders: " + m.group(1).replace("、", ", ")),
    (re.compile(r"^周期任务不存在[:：]\s*(.{1,120})$"),
     lambda m: f"Recurring task not found: {m.group(1)}"),
    (re.compile(r"^计划不存在[:：]\s*(.{1,120})$"),
     lambda m: f"Plan not found: {m.group(1)}"),
    (re.compile(r"^工作区不存在[:：]\s*(.{1,120})$"),
     lambda m: f"Workspace not found: {m.group(1)}"),
]


def _is_en(lang) -> bool:
    return str(lang or "").lower().replace("_", "-").startswith("en")


def localize_message(msg: str, lang: str = "en") -> str:
    """Translate whitelisted Chinese API message templates to English.

    Unknown strings are returned unchanged; never raises; None -> "".
    """
    if msg is None:
        return ""
    if not isinstance(msg, str):
        return msg
    try:
        if not msg or not _is_en(lang):
            return msg
        if msg in EXACT_EN:
            return EXACT_EN[msg]
        for rx, fn in _REGEX_RULES:
            m = rx.match(msg)
            if m:
                return fn(m)
        return msg
    except Exception:
        return msg
