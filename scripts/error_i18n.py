# -*- coding: utf-8 -*-
"""Core backend error-code English mapping (beta.5 ENG-03).

Chinese remains the default/fallback; unknown codes fall back to the provided
Chinese label rather than inventing English text. Used by API payloads that
expose `label_en`/`hint_en` and by the console dictionary generator.
"""

ERROR_LABELS_EN = {
    "APP_NOT_INSTALLED": "App not installed",
    "APP_BROKEN": "App broken / bad version",
    "LOGIN_WALL": "App is on the login screen",
    "CREDENTIALS_MISSING": "Model credentials missing / not signed in",
    "PANEL_CLOSED": "Chat panel not open",
    "SELECTOR_MISS": "Input selector not found",
    "MODEL_UNAVAILABLE": "Model unavailable / retired",
    "QUOTA_EXHAUSTED": "Quota / credits exhausted",
    "ACCOUNT_RESTRICTED": "Account restricted",
    "SECRET_BLOCKED": "Blocked by privacy firewall (sensitive credentials)",
    "LOCAL_ONLY_BLOCKED": "Blocked by local-only mode",
    "SEND_FAIL": "Send did not take effect",
    "COLLECT_EMPTY": "Collected empty reply (version difference)",
    "NO_DRIVABLE_PAGE": "No drivable page",
    "WINDOW_NOT_FOUND": "Client window not found",
    "DEBUG_PORT_FAIL": "Debug port failed to start",
    "EXE_NOT_FOUND": "Executable not found",
    "TIMEOUT": "Timed out",
    "FORK_NEEDS_HUMAN": "Fork needs your choice",
    "ASK_USER": "Agent is waiting for your answer",
    "STOPPED": "Stopped manually",
    "USER_INTERRUPTED": "You are using the desktop",
    "CONTEXT_TOO_LONG": "Input exceeds model context",
    "ATTACH_FAIL": "Attachment upload failed",
    "MODEL_SWITCH_FAIL": "Model switch did not take effect",
    "SKILL_NOT_FOUND": "Skill not found",
    "NETWORK_ERROR": "Network error",
    "RATE_LIMITED": "Rate limited",
    "VENDOR_REJECTED": "Agent or upstream returned an error",
    "CONFIG_INVALID": "Configuration missing or incomplete",
    "BRIDGE_ERROR": "Local bridge error",
    "SESSION_MISMATCH": "Session state mismatch",
    "HANDOFF_FAILED": "Handoff failed",
    "BUSY": "Agent busy",
    "DISABLED": "Agent disabled",
    "DESK_LOCK_TIMEOUT": "Timed out waiting for desktop lock",
    "FALLBACK_FORBIDDEN": "Explicit model never falls back silently",
    "OP_IN_FLIGHT": "Another operation is already running for this task",
    "HANDOFF_INFLIGHT": "Task handoff in progress",
    "COMPARE_INFLIGHT": "Task comparison in progress",
    "REVIEW_INFLIGHT": "Task review in progress",
    "NO_AGENT_AVAILABLE": "No agent available yet",
    "SAFETY_GATE": "Blocked by safety gate",
    "SKILL_GATE": "Skill blocked by safety gate",
    "INPUT_TOO_LONG": "Text too long, not sent",
    "TIER_SWITCH_FAILED": "Task tier not supported",
    "PREFLIGHT_REJECT": "Preflight rejected dispatch",
    "AGENT_BUSY": "Agent is still handling the previous task",
    "UNCERTAIN": "Needs confirmation (may be complete)",
    "CONFIRM_REQUIRED": "Confirmation required",
    "MISSING_INFO": "Missing required information",
    "TASK_CLOSED": "Task archived",
    "TASK_PAUSED": "Task paused",
    "OK": "OK",
    "UNKNOWN": "Unclassified error",
}

ERROR_HINTS_EN = {
    "APP_NOT_INSTALLED": "Install the app, then rerun verification",
    "APP_BROKEN": "Repair the app or roll back to a previous version folder",
    "LOGIN_WALL": "Sign in manually once (session persists), then retry",
    "CREDENTIALS_MISSING": "Sign in inside the app or configure model credentials, then retry",
    "PANEL_CLOSED": "Open the app to its chat view (or open the panel), then retry",
    "SELECTOR_MISS": "Inspect the real selector via devtools and update input_selector in the manifest",
    "MODEL_UNAVAILABLE": "Switch to an available model in the app (or update the model catalog) and retry",
    "QUOTA_EXHAUSTED": "Check in / top up or switch to a free tier, then retry",
    "ACCOUNT_RESTRICTED": "Check the restriction reason in the official client or use another account/agent; do not auto-retry",
    "SECRET_BLOCKED": "Remove passwords, keys, tokens or bank-card details before sending",
    "LOCAL_ONLY_BLOCKED": "Local-only mode is on and blocked sending to a cloud agent; turn it off in Settings or use a local agent",
    "SEND_FAIL": "Switch send_mode to real_mouse (frameworks check isTrusted) or check selectors",
    "COLLECT_EMPTY": "Collection domain polluted or container class changed; report the app version so selectors can be updated",
    "NO_DRIVABLE_PAGE": "App is not running with a debug port or chat page is closed; check install path and launch args",
    "WINDOW_NOT_FOUND": "Confirm the client is running and signed in, then retry (or let the bridge launch it)",
    "DEBUG_PORT_FAIL": "Port may be in use; try another port. If the app exits immediately, repair the app first",
    "EXE_NOT_FOUND": "Fill the full executable path in exe_candidates (watch for dual exe names)",
    "TIMEOUT": "Task timed out without reply; check whether the agent UI is stuck on a fork or quota prompt",
    "FORK_NEEDS_HUMAN": "Choose in Task Center or send your choice back to the same session via follow_up",
    "ASK_USER": "Answer in the agent window, or continue the task with another agent",
    "STOPPED": "Resend the task if you need the full result",
    "USER_INTERRUPTED": "Input yielded safely; retry after you finish and queued follow-ups will resume automatically",
    "CONTEXT_TOO_LONG": "Shorten the task, remove attachments or switch to a model with a larger context",
    "ATTACH_FAIL": "Check attachment path/format and the client input box, then retry",
    "MODEL_SWITCH_FAIL": "Reselect an available model on the agent page, then retry",
    "SKILL_NOT_FOUND": "Confirm the skill is installed in the agent's skill menu",
    "NETWORK_ERROR": "Check network or proxy settings, then retry",
    "RATE_LIMITED": "Retry later or switch model service/endpoint",
    "VENDOR_REJECTED": "Check the prompt in the agent window or retry later",
    "CONFIG_INVALID": "Check endpoint or plugin configuration, then retry",
    "BRIDGE_ERROR": "Retry; if it still fails, copy the diagnostic summary and report it",
    "SESSION_MISMATCH": "Make sure the target app is idle, or resend the task from the console",
    "HANDOFF_FAILED": "Check the target agent's status and error details; fix it and retry or pick another agent",
    "BUSY": "Wait, or stop the previous task",
    "DISABLED": "Enable the agent in the console, then rerun",
    "DESK_LOCK_TIMEOUT": "Another agent still holds the desktop; retry later or switch agents",
    "FALLBACK_FORBIDDEN": "You explicitly chose a model; it will not switch silently on low quota. Switch model or top up, then retry",
    "OP_IN_FLIGHT": "Handoff/review/compare is running; wait until it finishes",
    "HANDOFF_INFLIGHT": "Wait for the handoff to finish",
    "COMPARE_INFLIGHT": "Wait for the comparison to finish",
    "REVIEW_INFLIGHT": "Wait for the review to finish",
    "NO_AGENT_AVAILABLE": "Install or open an AI app on the Agents page before sending a task",
    "SAFETY_GATE": "This operation requires your confirmation in the console",
    "SKILL_GATE": "This skill can only be invoked after confirmation in the console",
    "INPUT_TOO_LONG": "Shorten the task, split it into parts or switch agents, then resend",
    "TIER_SWITCH_FAILED": "Remove the tier requirement or switch to a supporting agent",
    "PREFLIGHT_REJECT": "Retry later or switch to another agent",
    "AGENT_BUSY": "Wait for it to finish or switch agents",
    "UNCERTAIN": "Treat as done, re-collect, or retry",
    "CONFIRM_REQUIRED": "Confirm in the task and retry",
    "MISSING_INFO": "Provide the missing information and continue",
    "TASK_CLOSED": "Archived tasks are read-only; create a new task to rerun",
    "TASK_PAUSED": "Resume it in Task Center before continuing",
    "OK": "",
    "UNKNOWN": "Report the full error to the bridge team so the classifier can be extended",
}


# beta.5 ENG-03 edge extension: PLAN_/CHECKIN_/RECURRING_/TEMPLATE_/WORKSPACE_ codes.
# Stored separately so ERROR_LABELS_EN stays strictly equal to core ERROR_CODES
# (tests/test_beta5_tpl_guide_report.py); label()/hint() merge fallback.
EXTENDED_ERROR_LABELS_EN = {
    "PLAN_NOT_FOUND": "Plan not found",
    "PLAN_INVALID_STATE": "Plan state does not allow this action",
    "PLAN_STEP_NOT_FOUND": "Plan step not found",
    "PLAN_STEP_FAILED": "Plan step failed",
    "PLAN_LIMIT_EXCEEDED": "Plan step limit exceeded",
    "PLAN_TOO_FEW_STEPS": "Plan has too few steps",
    "PLAN_INVALID_ACTION": "Invalid plan action",
    "PLAN_GOAL_REQUIRED": "Plan goal is required",
    "PLAN_GOAL_TOO_LONG": "Plan goal is too long",
    "PLAN_TEMPLATE_NOT_FOUND": "Plan template not found",
    "PLAN_CONFIRM_FORBIDDEN": "Only draft plans can be confirmed",
    "PLAN_ACCEPT_FORBIDDEN": "Only plans awaiting acceptance can be accepted",
    "PLAN_RERUN_FORBIDDEN": "Plan cannot rerun a step right now",
    "PLAN_EXECUTION_FAILED": "Plan execution failed",
    "CHECKIN_FAILED": "Check-in failed",
    "CHECKIN_NOT_SUPPORTED": "Check-in is not supported for this agent",
    "CHECKIN_ALREADY_DONE": "Already checked in today",
    "CHECKIN_NOT_READY": "Agent is not ready for check-in",
    "CHECKIN_DISABLED": "Check-in is disabled",
    "CHECKIN_TIMEOUT": "Check-in timed out",
    "CHECKIN_NO_CHANNEL": "No check-in channel available",
    "CHECKIN_INVALID_AGENT": "Invalid check-in agent",
    "CHECKIN_PARAMS_INVALID": "Invalid check-in parameters",
    "CHECKIN_NOT_FOUND": "Check-in task not found",
    "RECURRING_NOT_FOUND": "Recurring task not found",
    "RECURRING_INVALID": "Invalid recurring task",
    "RECURRING_INVALID_SCHEDULE": "Invalid recurring schedule",
    "RECURRING_FORMAT_ERROR": "Recurring task format is invalid",
    "RECURRING_DISABLED": "Recurring task is disabled",
    "RECURRING_LIMIT_REACHED": "Recurring task limit reached",
    "RECURRING_DISPATCH_FAILED": "Recurring task dispatch failed",
    "TEMPLATE_NOT_FOUND": "Template not found",
    "TEMPLATE_NAME_EXISTS": "Template name already exists",
    "TEMPLATE_ALREADY_EXISTS": "Template already exists",
    "TEMPLATE_MISSING_ID": "Missing template ID",
    "TEMPLATE_INVALID_ID": "Invalid template ID",
    "TEMPLATE_INVALID": "Invalid template",
    "TEMPLATE_INVALID_JSON": "Invalid template JSON",
    "TEMPLATE_LIMIT_REACHED": "Template limit reached",
    "TEMPLATE_STEPS_INVALID": "Template steps must be a list",
    "TEMPLATE_STEP_TOO_LONG": "Template step title or text is too long",
    "TEMPLATE_VARIABLE_INVALID": "Invalid variable name",
    "TEMPLATE_VARIABLE_MISSING": "Missing template variables",
    "TEMPLATE_VARIABLE_DUPLICATE": "Duplicate variable name",
    "TEMPLATE_UNKNOWN_PLACEHOLDER": "Unknown template placeholder",
    "TEMPLATE_TYPE_INVALID": "Unsupported template type",
    "TEMPLATE_BUILTIN_IMMUTABLE": "Built-in template cannot be deleted",
    "TEMPLATE_IMPORT_UNSUPPORTED": "Imported template version is not supported",
    "TEMPLATE_SAVE_CONFLICT": "Template save conflict; please retry",
    "WORKSPACE_NOT_FOUND": "Workspace not found",
    "WORKSPACE_INVALID": "Invalid workspace",
    "WORKSPACE_NAME_EMPTY": "Workspace name cannot be empty",
    "WORKSPACE_NAME_EXISTS": "Workspace name already exists",
    "WORKSPACE_ALREADY_EXISTS": "Workspace already exists",
    "WORKSPACE_IN_USE": "Workspace is still in use",
    "WORKSPACE_LIMIT_REACHED": "Workspace limit reached",
    "WORKSPACE_ACCESS_DENIED": "No access to this workspace",
    "WORKSPACE_DEFAULT_PROTECTED": "Default workspace cannot be deleted",
}

EXTENDED_ERROR_HINTS_EN = {
    "PLAN_NOT_FOUND": "Refresh the plan list and select an existing plan",
    "PLAN_INVALID_STATE": "Check the current plan status before retrying this action",
    "PLAN_STEP_NOT_FOUND": "Reload the plan and pick an existing step",
    "PLAN_STEP_FAILED": "Open the failed step details, check the agent error, then rerun or edit the step",
    "PLAN_LIMIT_EXCEEDED": "Reduce the number of plan steps (maximum 4) and try again",
    "PLAN_TOO_FEW_STEPS": "A plan needs at least 2 steps; keep it as a single task instead",
    "PLAN_INVALID_ACTION": "Use a supported action such as approve or stop",
    "PLAN_GOAL_REQUIRED": "Describe the goal you want the plan to achieve",
    "PLAN_GOAL_TOO_LONG": "Shorten the goal description and try again",
    "PLAN_TEMPLATE_NOT_FOUND": "Choose another built-in or saved plan template",
    "PLAN_CONFIRM_FORBIDDEN": "Edit or reload the plan; only draft plans can start execution",
    "PLAN_ACCEPT_FORBIDDEN": "Wait until all steps finish and the plan awaits acceptance",
    "PLAN_RERUN_FORBIDDEN": "Wait for the current run or confirmation to finish before rerunning",
    "PLAN_EXECUTION_FAILED": "Inspect the failed step's agent error and retry or switch agents",
    "CHECKIN_FAILED": "Open the agent and check whether it is signed in, then retry check-in",
    "CHECKIN_NOT_SUPPORTED": "Sign in and claim rewards manually inside that app",
    "CHECKIN_ALREADY_DONE": "No further check-in is needed today",
    "CHECKIN_NOT_READY": "Open the app, finish login, and retry check-in",
    "CHECKIN_DISABLED": "Enable automatic check-in in the automation or check-in settings",
    "CHECKIN_TIMEOUT": "Retry later or run check-in manually in the client",
    "CHECKIN_NO_CHANNEL": "Open the client window so UI check-in can run, then retry",
    "CHECKIN_INVALID_AGENT": "Pick a supported agent for check-in",
    "CHECKIN_PARAMS_INVALID": "Check the selected agent and options, then retry",
    "CHECKIN_NOT_FOUND": "Refresh the check-in list; the task may have been removed",
    "RECURRING_NOT_FOUND": "Refresh the recurring task list before retrying",
    "RECURRING_INVALID": "Check the recurring task fields and save again",
    "RECURRING_INVALID_SCHEDULE": "Set a valid time window or interval (in minutes)",
    "RECURRING_FORMAT_ERROR": "Recreate or re-import the recurring task with valid fields",
    "RECURRING_DISABLED": "Enable the recurring task before expecting it to run",
    "RECURRING_LIMIT_REACHED": "Delete an unused recurring task first",
    "RECURRING_DISPATCH_FAILED": "Check whether a target agent is online and available, then retry",
    "TEMPLATE_NOT_FOUND": "Refresh the template library and choose an existing template",
    "TEMPLATE_NAME_EXISTS": "Pick a different template name or use overwrite on import",
    "TEMPLATE_ALREADY_EXISTS": "Rename the template or enable overwrite when importing",
    "TEMPLATE_MISSING_ID": "Select a template first so its ID is provided",
    "TEMPLATE_INVALID_ID": "Reload the template from the library instead of passing a hand-typed ID",
    "TEMPLATE_INVALID": "Fill in the template name and valid fields, then save again",
    "TEMPLATE_INVALID_JSON": "Check that the JSON file is well-formed template data",
    "TEMPLATE_LIMIT_REACHED": "Delete an unused template before creating or importing more",
    "TEMPLATE_STEPS_INVALID": "Format template steps as a JSON list",
    "TEMPLATE_STEP_TOO_LONG": "Shorten the step title or instruction within the limit",
    "TEMPLATE_VARIABLE_INVALID": "Use letters, digits and underscores, starting with a letter or underscore",
    "TEMPLATE_VARIABLE_MISSING": "Fill in values for all listed variables before rendering",
    "TEMPLATE_VARIABLE_DUPLICATE": "Remove duplicate variable names in the template",
    "TEMPLATE_UNKNOWN_PLACEHOLDER": "Replace unknown placeholders with names declared in template variables",
    "TEMPLATE_TYPE_INVALID": "Use one of task, plan or pipeline as the template type",
    "TEMPLATE_BUILTIN_IMMUTABLE": "Duplicate the built-in template and edit your copy",
    "TEMPLATE_IMPORT_UNSUPPORTED": "Export a fresh copy from this version and merge manually if needed",
    "TEMPLATE_SAVE_CONFLICT": "Another window is saving templates; wait a moment and retry",
    "WORKSPACE_NOT_FOUND": "Refresh the workspace list or switch back to the default workspace",
    "WORKSPACE_INVALID": "Check the workspace name or ID and try again",
    "WORKSPACE_NAME_EMPTY": "Enter a non-empty workspace name",
    "WORKSPACE_NAME_EXISTS": "Choose another workspace name",
    "WORKSPACE_ALREADY_EXISTS": "Switch to the existing workspace or rename the new one",
    "WORKSPACE_IN_USE": "Move or finish tasks in this workspace before deleting it",
    "WORKSPACE_LIMIT_REACHED": "Remove an unused workspace first",
    "WORKSPACE_ACCESS_DENIED": "Switch to a workspace available on this machine",
    "WORKSPACE_DEFAULT_PROTECTED": "Rename the default workspace instead of deleting it",
}


def _is_en(lang) -> bool:
    return str(lang or "").lower().replace("_", "-").startswith("en")


def label(code: str, lang: str = "zh", fallback: str = "") -> str:
    code = str(code or "").strip()
    if _is_en(lang):
        en = ERROR_LABELS_EN.get(code) or EXTENDED_ERROR_LABELS_EN.get(code)
        if en:
            return en
        return fallback or code or "Unknown error"
    return fallback or code


def hint(code: str, lang: str = "zh", fallback: str = "") -> str:
    code = str(code or "").strip()
    if _is_en(lang):
        en = ERROR_HINTS_EN.get(code)
        if en is None:
            en = EXTENDED_ERROR_HINTS_EN.get(code)
        if en is not None:
            return en
        return fallback or ""
    return fallback or ""


def localize_error(err: dict, lang: str = "en") -> dict:
    """Return a copy of an error dict with label/hint translated for `lang`.

    Unknown codes keep the original Chinese label/hint (never invent English).
    """
    out = dict(err or {})
    code = str(out.get("code") or "").strip()
    if not code or not _is_en(lang):
        return out
    zh_label = str(out.get("label") or "")
    zh_hint = str(out.get("hint") or "")
    out["label"] = label(code, "en", zh_label)
    if zh_hint:
        out["hint"] = hint(code, "en", zh_hint)
    out["label_en"] = out["label"]
    if zh_hint:
        out["hint_en"] = out["hint"]
    return out
