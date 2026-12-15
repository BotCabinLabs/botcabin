# -*- coding: utf-8 -*-
"""agent_capability_audit.py — 执行体能力契约审计（离线、无 UI 操作）。

用途：
  1. 每次新增/升级执行体后，先跑离线审计，确认 capabilities() 结构完整；
  2. 生成机器可读 audit.json 与可读 audit.md；
  3. 发现“模型数 != 逐模型档案数”“声称支持却没有入口”等假能力。

不启动应用、不发任务、不改配置。在线验收用 tools/agent_probe.py。

用法：
  python tools/agent_capability_audit.py
  python tools/agent_capability_audit.py --agents workbuddy,codebuddy,trae,doubao,qwenwork
  python tools/agent_capability_audit.py --all --strict
"""
from __future__ import annotations

import argparse
import json
import sys
import traceback
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import agent_adapter  # noqa: E402
import agent_router  # noqa: E402

DEFAULT_AGENTS = ["workbuddy", "codebuddy", "trae", "doubao", "qwenwork"]
REQUIRED_TOP = ("agent", "label", "text", "follow_up", "stop", "models",
                "models_detail", "model_selection", "reasoning",
                "attachments", "skills", "mcp", "modes", "permissions",
                "checkin", "quota", "blocked")


def _bool(x) -> bool:
    return bool(x)


def audit_one(name: str, caps: dict, enabled: bool | None) -> dict:
    errors: list[str] = []
    warnings: list[str] = []

    for key in REQUIRED_TOP:
        if key not in caps:
            errors.append("capabilities 缺字段 %s" % key)
    if caps.get("agent") != name:
        errors.append("capabilities.agent=%r 与请求名 %r 不一致"
                      % (caps.get("agent"), name))
    if not caps.get("label"):
        warnings.append("label 为空")

    models = caps.get("models") or []
    details = caps.get("models_detail") or []
    if not isinstance(models, list):
        errors.append("models 不是数组")
        models = []
    if not isinstance(details, list):
        errors.append("models_detail 不是数组")
        details = []
    if len(models) != len(set(models)):
        dup = sorted({m for m in models if models.count(m) > 1})
        errors.append("models 有重复: %s" % ", ".join(dup))
    detail_ids = [d.get("id") for d in details]
    if set(detail_ids) != set(models):
        missing = sorted(set(models) - set(detail_ids))
        extra = sorted(set(detail_ids) - set(models))
        if missing:
            errors.append("models_detail 缺模型: %s" % ", ".join(missing))
        if extra:
            errors.append("models_detail 多出模型: %s" % ", ".join(extra))
    if caps.get("model_selection") and not models:
        errors.append("model_selection=true 但 models 为空")

    agent_reasoning = caps.get("reasoning") or {}
    rmode = agent_reasoning.get("mode", "none")
    if rmode not in ("auto", "independent", "model_tier", "none"):
        errors.append("reasoning.mode 非法: %r" % rmode)
    for d in details:
        mid = d.get("id")
        if not mid:
            errors.append("models_detail 有条目缺 id")
            continue
        r = d.get("reasoning") or {}
        if r.get("mode") not in ("auto", "independent", "model_tier", "none"):
            errors.append("%s reasoning.mode 非法: %r" % (mid, r.get("mode")))
        levels = r.get("levels") or []
        blocked = d.get("blocked")
        if r.get("mode") == "independent" and not levels and not blocked:
            errors.append("%s 标 independent 但没有 levels" % mid)
        if r.get("mode") != "independent" and levels:
            warnings.append("%s 非 independent 却带 levels" % mid)
        if blocked and not (blocked.get("code") and blocked.get("reason")):
            errors.append("%s blocked 缺 code/reason" % mid)
        for flag in ("attachments", "skills", "mcp"):
            if not isinstance(d.get(flag), bool):
                warnings.append("%s.%s 不是 bool" % (mid, flag))

    att = caps.get("attachments") or {}
    if _bool(att.get("supported")):
        if not att.get("kinds"):
            errors.append("attachments.supported=true 但 kinds 为空")
        if not att.get("method"):
            warnings.append("attachments 缺 method")

    skills = caps.get("skills") or {}
    if _bool(skills.get("supported")):
        if not skills.get("method"):
            warnings.append("skills 缺 method")
        if not skills.get("invoke"):
            warnings.append("skills 菜单可见但 invoke=false")
        cnt = int(skills.get("count") or 0)
        examples = skills.get("examples") or []
        if cnt and cnt < len(examples):
            errors.append("skills.count 小于 examples 数量")
        # 技能目录(2026-12-12): items 是实采的真实菜单, count/examples 必须与它同源
        items = skills.get("items")
        if items is not None:
            if not isinstance(items, list):
                errors.append("skills.items 不是列表")
            else:
                names = [x.get("name") for x in items if isinstance(x, dict)]
                if cnt != len(items):
                    errors.append("skills.count(%d) != items 数量(%d)" % (cnt, len(items)))
                if len(names) != len(set(names)):
                    errors.append("skills.items 有重名技能")
                for x in items:
                    if not isinstance(x, dict) or not (x.get("name") or "").strip():
                        errors.append("skills.items 有无名条目")
                        continue
                    if not x.get("desc"):
                        warnings.append("技能「%s」没有描述(菜单未提供)" % x["name"])
                    bad = set(x.get("tags") or []) - {"payment", "external", "system", "ide"}
                    if bad:
                        errors.append("技能「%s」未知标签 %s" % (x["name"], sorted(bad)))
                for ex in examples:
                    if ex not in names:
                        errors.append("examples 里的「%s」不在 items 里" % ex)
                if _bool(skills.get("invoke")) and not items:
                    errors.append("skills.invoke=true 但技能目录为空")

    mcp = caps.get("mcp") or {}
    if _bool(mcp.get("supported")):
        if not mcp.get("method"):
            warnings.append("mcp 缺 method")
        if not mcp.get("servers"):
            warnings.append("mcp 已声明支持，但当前未配置服务")
        if mcp.get("invoke") is False:
            warnings.append("mcp 菜单可见但 invoke=false")

    if caps.get("blocked"):
        b = caps["blocked"] or {}
        if not (b.get("code") and b.get("reason")):
            errors.append("顶层 blocked 缺 code/reason")
        warnings.append("当前阻塞: %s (%s)" % (b.get("code"), b.get("reason")))
    if enabled is False:
        warnings.append("registry.enabled=false")

    ok = not errors
    return {
        "agent": name,
        "enabled": enabled,
        "ok": ok,
        "errors": errors,
        "warnings": warnings,
        "summary": {
            "text": _bool(caps.get("text")),
            "models": len(models),
            "model_selection": _bool(caps.get("model_selection")),
            "reasoning": rmode,
            "attachments": _bool(att.get("supported")),
            "skills_supported": _bool(skills.get("supported")),
            "skills_invoke": _bool(skills.get("invoke")),
            "mcp_supported": _bool(mcp.get("supported")),
            "mcp_invoke": _bool(mcp.get("invoke")),
            "stop": _bool(caps.get("stop")),
            "follow_up": _bool(caps.get("follow_up")),
            "checkin": _bool(caps.get("checkin")),
            "quota": _bool(caps.get("quota")),
            "blocked": (caps.get("blocked") or {}).get("code") if caps.get("blocked") else "",
        },
    }


def _enabled_map() -> dict:
    try:
        reg = json.loads((ROOT / "scripts" / "agent_registry.json").read_text(
            encoding="utf-8"))
        return {k: v.get("enabled") for k, v in reg.items() if isinstance(v, dict)}
    except Exception:
        return {}


def render_markdown(rows: list[dict], stamp: str) -> str:
    cols = ["agent", "enabled", "text", "models", "reasoning", "attachments",
            "skills", "mcp", "blocked", "result"]
    lines = [
        "# 执行体能力契约审计",
        "",
        "- 时间：%s" % stamp,
        "- 范围：离线 capabilities/registry 契约，不启动 UI、不发任务",
        "- 在线验收请跑：`python tools/agent_probe.py --quick`",
        "",
        "| " + " | ".join(cols) + " |",
        "|" + "|".join(["---"] * len(cols)) + "|",
    ]
    for r in rows:
        s = r["summary"]
        vals = [
            r["agent"], str(r.get("enabled")), "✅" if s["text"] else "—",
            str(s["models"]), s["reasoning"],
            "✅" if s["attachments"] else "—",
            ("✅" if s["skills_invoke"] else ("菜单" if s["skills_supported"] else "—")),
            ("✅" if s["mcp_invoke"] else ("菜单" if s["mcp_supported"] else "—")),
            s["blocked"] or "",
            "PASS" if r["ok"] else "FAIL",
        ]
        lines.append("| " + " | ".join(vals) + " |")
    lines += ["", "## 错误 / 警告", ""]
    for r in rows:
        if not r["errors"] and not r["warnings"]:
            continue
        lines.append("### %s" % r["agent"])
        for e in r["errors"]:
            lines.append("- ERROR: %s" % e)
        for w in r["warnings"]:
            lines.append("- WARN: %s" % w)
        lines.append("")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--agents", default=",".join(DEFAULT_AGENTS),
                    help="逗号分隔；--all 时忽略")
    ap.add_argument("--all", action="store_true",
                    help="包含 qoder 等已停用/历史执行体")
    ap.add_argument("--out", default="", help="输出目录（默认 data/capability_runs/<时间>）")
    ap.add_argument("--strict", action="store_true", help="有 WARN 也返回非零")
    args = ap.parse_args()

    names = (list(agent_adapter.all_capabilities().keys())
             if args.all else [x.strip() for x in args.agents.split(",") if x.strip()])
    enabled = _enabled_map()
    rows = []
    for name in names:
        try:
            ad = agent_adapter.get_adapter(name)
            caps = ad.capabilities()
            rows.append(audit_one(name, caps, enabled.get(name)))
        except Exception as e:
            rows.append({
                "agent": name, "enabled": enabled.get(name), "ok": False,
                "errors": ["capabilities() 抛异常: %s: %s" % (type(e).__name__, e)],
                "warnings": [],
                "summary": {},
                "traceback": traceback.format_exc(),
            })

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    outdir = Path(args.out) if args.out else (
        ROOT / "data" / "capability_runs" / stamp)
    outdir.mkdir(parents=True, exist_ok=True)
    payload = {"stamp": stamp, "agents": names, "rows": rows}
    (outdir / "audit.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    md = render_markdown(rows, stamp)
    (outdir / "audit.md").write_text(md, encoding="utf-8")
    print(md)
    print("\n报告: %s" % outdir)

    failed = [r for r in rows if not r["ok"]]
    warned = [r for r in rows if r["warnings"]]
    if failed or (args.strict and warned):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
