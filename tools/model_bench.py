# -*- coding: utf-8 -*-
"""model_bench.py — 模型能力评测（按任务类型打分，可重复运行）。

目的（2026-12-12 用户提出）：不是“都在调一个模型”，而是先**量出**每个模型在
哪类任务上够用，再据此做自动选型/路由。判分全部确定性：正则、精确文本、
代码块缩进计数 —— 不靠人看，不靠“感觉不错”。

题库：tests/fixtures/model_bench.json（simple/language/extraction/code/
reasoning/writing/long_context/instruction_following 八类）。

用法：
  python tools/model_bench.py --agents codebuddy --models Hy4Free         # 免费档
  python tools/model_bench.py --agents codebuddy,doubao --all-cheap        # 各端低价档
  python tools/model_bench.py --agents workbuddy --models DeepSeek-V4-Pro  # 单个模型
  python tools/model_bench.py --agents codebuddy --models GLM-5.4 --allow-cost 1.0
  python tools/model_bench.py --list

成本闸：模型倍率(credits 里的 0.xx x)高于 --allow-cost(默认 0.00，即只跑免费)
就直接拒绝，除非显式 --yes。默认只跑注册表 tiers.simple[0]。

输出：data/model_bench/<stamp>/bench.json + bench.md
      --write-doc 时刷新 docs/roadmap/MODEL-BENCH-LATEST.md
"""
from __future__ import annotations

import argparse
import json
import re
import secrets
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import agent_adapter  # noqa: E402
import model_catalog  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "model_bench.json"
AGENTS = ["workbuddy", "codebuddy", "doubao", "qwenwork", "trae"]
CATS = ["simple", "language", "extraction", "code", "reasoning",
        "writing", "long_context", "instruction_following"]
_NO_WS = re.compile(r"\s+")


def _norm(s: str) -> str:
    for ch in ("\u2010", "\u2011", "\u2012", "\u2013", "\u2014", "\u2212"):
        s = s.replace(ch, "-")
    return s


def _credit_mult(credits: str) -> float | None:
    m = re.search(r"([\d.]+)\s*x", credits or "", re.I)
    return float(m.group(1)) if m else None


def _needle_doc(needle: str) -> str:
    """造一段 6k 字的长文，中间埋一个工单号；随机填充避免模型猜。"""
    filler = ("本次巡检覆盖了边缘节点、调度器与对象存储网关，记录里包含若干"
              "无关的会话编号与重试次数。")
    parts = ["%s（第 %d 段，编号 %s）" % (filler, i,
                                        secrets.token_hex(3).upper())
             for i in range(1, 61)]
    parts[37] = "异常重试三次后由值班同事手动恢复，对应工单 %s，已闭环。" % needle
    return "".join(parts)


def _first_json(text: str):
    """从回复里取出第一个 JSON 对象(允许前后有解释文字/代码围栏)。"""
    s = text or ""
    for m in re.finditer(r"\{", s):
        depth = 0
        for i in range(m.start(), len(s)):
            if s[i] == "{":
                depth += 1
            elif s[i] == "}":
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(s[m.start():i + 1])
                    except Exception:
                        break
    return None


def _as_amount(v) -> float | None:
    """'人民币 12,480.50 元' / '12,480.50' / 12480.5 → 12480.5"""
    if isinstance(v, (int, float)):
        return float(v)
    digits = re.sub(r"[^0-9.\-]", "", str(v or ""))
    try:
        return float(digits)
    except ValueError:
        return None


def _as_date(v) -> str | None:
    """'2026 年 3 月 8 日' / '2026/3/8' / '2026-03-08' → '2026-03-08'。"""
    s = str(v or "")
    m = re.search(r"(\d{4})\s*[-/年.]\s*(\d{1,2})\s*[-/月.]\s*(\d{1,2})", s)
    if not m:
        return None
    y, mo, d = (int(x) for x in m.groups())
    return "%04d-%02d-%02d" % (y, mo, d)


def grade(task: dict, reply: str) -> dict:
    """确定性判分。返回 {ok, reasons}。"""
    text = _norm(reply or "")
    reasons = []
    if task.get("max_chars") and len(text) > int(task["max_chars"]) * 3:
        reasons.append("回复过长(%d 字)" % len(text))
    if task.get("min_chars") and len(re.sub(r"\s", "", text)) < int(task["min_chars"]):
        reasons.append("回复太短")
    if task.get("max_chars") and len(re.sub(r"\s", "", text)) > int(task["max_chars"]):
        reasons.append("超出字数上限")
    exp = task.get("expect")
    if exp and not re.search(exp, text, re.I | re.S | re.M):
        reasons.append("未命中判据 %s" % exp[:40])
    for kw in task.get("must_have") or []:
        if kw not in text:
            reasons.append("缺少 %s" % kw)
    n_ind = int(task.get("min_indented_lines") or 0)
    if n_ind:
        got = len([ln for ln in text.splitlines() if ln.startswith("    ")])
        if got < n_ind:
            reasons.append("缩进行不足(%d<%d)" % (got, n_ind))
    # 结构化字段(抽取题): 解析 JSON 后按语义比对, 容忍千分位/单位/中文日期
    fields = task.get("json_fields") or {}
    if fields:
        obj = _first_json(text)
        if not isinstance(obj, dict):
            reasons.append("没有可解析的 JSON 对象")
        else:
            low = {str(k).lower(): v for k, v in obj.items()}
            for key, want in fields.items():
                got = low.get(key.lower())
                if isinstance(want, (int, float)):
                    amt = _as_amount(got)
                    if amt is None or abs(amt - float(want)) > 0.01:
                        reasons.append("%s 不符(%r)" % (key, got))
                elif key.lower() == "date":
                    if _as_date(got) != want:
                        reasons.append("%s 不符(%r)" % (key, got))
                else:
                    if str(got or "").strip() != str(want):
                        reasons.append("%s 不符(%r)" % (key, got))
    for key in task.get("json_keys") or []:
        if ('"%s"' % key) not in text and ("'%s'" % key) not in text:
            reasons.append("JSON 缺键 %s" % key)
    return {"ok": not reasons, "reasons": reasons}


def load_tasks() -> list[dict]:
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return data["tasks"]


def _models_for(agent: str, args) -> list[str]:
    caps = agent_adapter.get_adapter(agent).capabilities()
    ids = list(caps.get("models") or [])
    if args.models:
        want = [x.strip() for x in args.models.split(",") if x.strip()]
        miss = [w for w in want if w not in ids]
        if miss:
            raise SystemExit("%s 没有这些模型: %s" % (agent, ", ".join(miss)))
        return want
    if args.all_cheap:
        return [agent_adapter.registry_default_model(agent)] if \
            agent_adapter.registry_default_model(agent) else ids[:1]
    d = agent_adapter.registry_default_model(agent)
    return [d] if d else ids[:1]


def _cost_ok(agent: str, model: str, allow: float) -> tuple[bool, str]:
    detail = {m.get("id"): m for m in model_catalog.catalog_for(agent)}
    d = detail.get(model) or {}
    mult = _credit_mult(d.get("credits") or "")
    if mult is None:
        return True, "倍率未知(按允许处理)"
    if mult > allow:
        return False, "倍率 %sx > 允许 %sx" % (mult, allow)
    return True, "倍率 %sx" % mult


def _answer_only(reply: str, prompt: str) -> tuple[str, list[str]]:
    """只取答案部分用来判分。返回 (答案, 判不了的原因列表)。

    2026-12-13: CodeBuddy 新对话采到的是「提问全文 + 答案」, 找针题的针就在
    提问里 —— 对着带回显的回复跑正则, 模型没答也会命中。先去掉整段回显;
    长提问下回复里仍带着提问开头(回显没去干净, 例如存档时被截断), 就不下
    结论, 标明需要重跑。
    """
    prompt = (prompt or "").strip()
    ans = agent_adapter.strip_echo(reply or "", prompt)
    head = _NO_WS.sub("", prompt)[:12]
    if len(prompt) >= 64 and head and head in _NO_WS.sub("", ans):
        return "", ["回复含提问回显(不是纯答案), 无法可靠判分, 需重跑"]
    return ans, []


def run(agent: str, model: str, tasks: list[dict], timeout: float) -> dict:
    ad = agent_adapter.get_adapter(agent)
    out = {"agent": agent, "model": model, "rows": [], "started": _now()}
    t_all = time.time()
    for task in tasks:
        prompt = task["prompt"]
        if task.get("needle"):
            prompt = prompt.replace("{{NEEDLE_DOC}}", _needle_doc(task["needle"]))
        t0 = time.time()
        row = {"id": task["id"], "category": task["category"],
               "weight": task.get("weight", 1)}
        try:
            reply = ad.send(prompt, model=model, timeout=timeout)
            ans, bad = _answer_only(reply or "", prompt)
            g = grade(task, ans) if not bad else {"ok": False, "reasons": bad}
            row.update(status="pass" if g["ok"] else "fail",
                       reasons=g["reasons"], reply=(ans or reply or "")[:500])
        except Exception as e:
            row.update(status="fail",
                       reasons=["%s: %s" % (type(e).__name__, str(e)[:200])])
        row["seconds"] = round(time.time() - t0, 1)
        out["rows"].append(row)
        print("  %-22s %-8s %5.1fs %s" % (
            row["id"], row["status"], row["seconds"],
            "; ".join(row.get("reasons") or [])[:80]), flush=True)
    out["seconds"] = round(time.time() - t_all, 1)
    out["score"] = _score(out["rows"])
    out["finished"] = _now()
    return out


def _score(rows: list[dict]) -> dict:
    by_cat: dict[str, dict] = {}
    for r in rows:
        c = by_cat.setdefault(r["category"], {"pass": 0, "n": 0})
        c["n"] += 1
        c["pass"] += 1 if r["status"] == "pass" else 0
    wp = sum(r.get("weight", 1) for r in rows if r["status"] == "pass")
    wt = sum(r.get("weight", 1) for r in rows) or 1
    return {"pass": sum(1 for r in rows if r["status"] == "pass"),
            "total": len(rows),
            "weighted": round(wp / wt * 100, 1),
            "by_category": {k: "%d/%d" % (v["pass"], v["n"])
                            for k, v in sorted(by_cat.items())}}


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def render_md(report: dict) -> str:
    lines = [
        "# 模型能力评测（自动判分）",
        "",
        "- 时间：%s" % report["stamp"],
        "- 题库：`tests/fixtures/model_bench.json`（%d 题，8 类）" % report["n_tasks"],
        "- 判分：正则/精确文本/代码缩进计数，全部确定性；不看“感觉”",
        "- 成本闸：只跑倍率 ≤ %sx 的模型（`--allow-cost` 可放宽）" % report["allow_cost"],
        "",
        "| 执行体 | 模型 | 得分(加权) | 通过 | 分类明细 | 耗时 |",
        "|---|---|---:|---:|---|---:|",
    ]
    for r in report["results"]:
        s = r["score"]
        cats = "；".join("%s %s" % (k, v) for k, v in s["by_category"].items())
        lines.append("| %s | %s | %s%% | %s/%s | %s | %ss |" % (
            r["agent"], r["model"], s["weighted"], s["pass"], s["total"],
            cats, r["seconds"]))
    lines += ["", "## 逐题明细", ""]
    for r in report["results"]:
        lines.append("### %s · %s" % (r["agent"], r["model"]))
        lines.append("")
        lines.append("| 题 | 类别 | 结果 | 耗时 | 原因 |")
        lines.append("|---|---|---|---:|---|")
        for row in r["rows"]:
            lines.append("| %s | %s | %s | %ss | %s |" % (
                row["id"], row["category"], row["status"], row["seconds"],
                "; ".join(row.get("reasons") or [])[:80] or "—"))
        lines.append("")
    # 建议: 每类任务上表现最好的模型
    best: dict[str, list[str]] = {}
    for r in report["results"]:
        for cat, val in r["score"]["by_category"].items():
            p, n = [int(x) for x in val.split("/")]
            if p == n:
                best.setdefault(cat, []).append("%s/%s" % (r["agent"], r["model"]))
    lines += ["## 结论（自动生成）", ""]
    if not best:
        lines.append("- 本轮没有模型在任一类别上全对，需要扩大模型范围或复核题库。")
    for cat in CATS:
        if cat in best:
            lines.append("- **%s**：通过全部题目的模型 — %s" % (
                cat, "、".join(best[cat])))
    fails = [(r["agent"], r["model"], row["id"], "; ".join(row.get("reasons") or []))
             for r in report["results"] for row in r["rows"]
             if row["status"] != "pass"]
    if fails:
        lines += ["", "### 失败项（说明该类任务不适合这个档位）", ""]
        for a, m, tid, why in fails:
            lines.append("- %s/%s · %s：%s" % (a, m, tid, why[:120]))
    return "\n".join(lines)


def _task_prompt(task: dict) -> str:
    prompt = task.get("prompt") or ""
    if task.get("needle"):
        prompt = prompt.replace("{{NEEDLE_DOC}}", _needle_doc(task["needle"]))
    return prompt


def regrade(path: Path, tasks: dict) -> dict:
    """用**已保存的原始回复**重新判分(判据修正后不必重跑模型, 不花额度)。"""
    d = json.loads(path.read_text(encoding="utf-8"))
    for r in d.get("results") or []:
        rows = []
        for row in r.get("rows") or []:
            task = tasks.get(row.get("id")) or {}
            if not task:
                rows.append(row)
                continue
            ans, bad = _answer_only(row.get("reply") or "", _task_prompt(task))
            g = grade(task, ans) if not bad else {"ok": False, "reasons": bad}
            row["status"] = "pass" if g["ok"] else "fail"
            row["reasons"] = g["reasons"]
            rows.append(row)
        r["rows"] = rows
        r["score"] = _score(rows)
    return d


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--agents", default=",".join(AGENTS[:4]))
    ap.add_argument("--models", default="",
                    help="逗号分隔；缺省=注册表低价档")
    ap.add_argument("--all-cheap", action="store_true",
                    help="每个执行体的低价档各跑一遍")
    ap.add_argument("--allow-cost", type=float, default=0.0,
                    help="允许的最大倍率(默认 0.00 = 只跑免费档)")
    ap.add_argument("--yes", action="store_true", help="跳过成本确认")
    ap.add_argument("--tasks", default="", help="只跑这些 id(逗号分隔)")
    ap.add_argument("--timeout", type=float, default=240.0)
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--write-doc", action="store_true")
    ap.add_argument("--regrade", default="",
                    help="用已保存的回复重新判分: 文件或目录(不调用任何模型)")
    ap.add_argument("--merge", default="",
                    help="和 --regrade 一起: 把多份结果合并成一份 JSON 报告")
    args = ap.parse_args()

    tasks = load_tasks()
    if args.tasks:
        want = {x.strip() for x in args.tasks.split(",") if x.strip()}
        tasks = [t for t in tasks if t["id"] in want]
    if args.regrade:
        p = Path(args.regrade)
        files = [p] if p.is_file() else sorted(p.glob("*/bench.json"))
        if not files:
            raise SystemExit("没有找到 bench.json: %s" % p)
        all_tasks = {t["id"]: t for t in load_tasks()}
        merged = {"stamp": datetime.now().strftime("%Y%m%d-%H%M%S"),
                  "n_tasks": len(all_tasks), "allow_cost": 0.0,
                  "results": [], "regraded_from": [str(x) for x in files]}
        for f in files:
            d = regrade(f, all_tasks)
            d["stamp"] = f.parent.name
            print("regraded:", f, "->",
                  ", ".join("%s %s%%" % (r["agent"], r["score"]["weighted"])
                            for r in d.get("results") or []))
            merged["results"].extend(d.get("results") or [])
        md = render_md(merged)
        out = Path(args.merge) if args.merge else (files[0].parent.parent
                                                   / "merged-bench.json")
        out.write_text(json.dumps(merged, ensure_ascii=False, indent=2),
                       encoding="utf-8")
        (out.parent / "merged-bench.md").write_text(md, encoding="utf-8")
        print("\n" + md)
        print("\nmerged:", out)
        return 0
    if args.list:
        for t in tasks:
            print("%-22s %-22s w=%d" % (t["id"], t["category"],
                                        t.get("weight", 1)))
        for a in AGENTS:
            try:
                m = agent_adapter.registry_default_model(a)
            except Exception:
                m = None
            print("  %-10s 低价档: %s" % (a, m))
        return 0

    agents = [x.strip() for x in args.agents.split(",") if x.strip()]
    plan = []
    for a in agents:
        for m in _models_for(a, args):
            ok, why = _cost_ok(a, m, args.allow_cost)
            plan.append((a, m, ok, why))
    print("评测计划：")
    for a, m, ok, why in plan:
        print("  %-10s %-28s %s  (%s)" % (a, m, "OK" if ok else "拒绝", why))
    blocked = [p for p in plan if not p[2]]
    if blocked and not args.yes:
        print("\n以下模型超出成本闸，未运行（确认要花额度时加 --yes）：")
        for a, m, _ok, why in blocked:
            print("  %s/%s: %s" % (a, m, why))
        if len(blocked) == len(plan):
            return 2

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    outdir = ROOT / "data" / "model_bench" / stamp
    outdir.mkdir(parents=True, exist_ok=True)
    report = {"stamp": stamp, "n_tasks": len(tasks),
              "allow_cost": args.allow_cost, "results": []}
    for a, m, ok, why in plan:
        if not ok and not args.yes:
            continue
        print("\n[%s · %s]" % (a, m), flush=True)
        try:
            report["results"].append(run(a, m, tasks, args.timeout))
        except Exception as e:
            report["results"].append({
                "agent": a, "model": m, "rows": [], "seconds": 0,
                "score": {"pass": 0, "total": 0, "weighted": 0.0,
                          "by_category": {}},
                "error": "%s: %s" % (type(e).__name__, e),
                "traceback": traceback.format_exc()[-1500:]})
    md = render_md(report)
    (outdir / "bench.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    (outdir / "bench.md").write_text(md, encoding="utf-8")
    print("\n" + md)
    print("\n报告: %s" % outdir)
    if args.write_doc:
        p = ROOT / "docs" / "roadmap" / "MODEL-BENCH-LATEST.md"
        p.write_text(md, encoding="utf-8")
        print("written:", p)
    return 0


if __name__ == "__main__":
    sys.exit(main())
