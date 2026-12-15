# -*- coding: utf-8 -*-
"""onboard.py —— 标准化接入器(一致性闸门): 一条命令完成新机器接入+验收+报告。

    python scripts/onboard.py                # 验收全部已注册执行体 + 报告
    python scripts/onboard.py --full         # 另外把扫描到的新 app 注册并验收

产出(机内可见):
  data/onboard_report.json  —— 机器级一致性报告(供控制台/SDK)
  data/onboard_report.md    —— 人读报告
  控制台: GET /api/onboard/report ; POST /api/onboard/run {"full":bool}

判定: 全部 PASS → 该机器"标准化可用";有 FAIL → 报告内含逐项调参指引(L2 自愈),
只有框架不支持(L3)才需要桥侧。
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

ROOT = Path(__file__).resolve().parent.parent
REPORT_JSON = ROOT / "data" / "onboard_report.json"
REPORT_MD = ROOT / "data" / "onboard_report.md"


def run(full: bool = False, verbose: bool = True) -> dict:
    from verify_agent import verify
    import agent_router as ar
    import agent_scan

    report = {"ts": time.time(), "machine": "", "agents": {}, "new_candidates": [],
              "pass": 0, "fail": 0, "warn": 0}

    try:
        import socket
        report["machine"] = socket.gethostname()
    except Exception:
        pass

    reg = ar._registry()
    # 1) 已注册执行体逐个验收
    for name, r in sorted(reg.items()):
        if not r.get("enabled"):
            report["agents"][name] = {"ok": None, "state": "disabled"}
            continue
        if verbose:
            print("== verify %s ==" % name, flush=True)
        res = verify(name, verbose=verbose)
        ent = {"ok": res["ok"], "stages": res["stages"]}
        if res.get("fail"):
            ent["fail"] = res["fail"]
        report["agents"][name] = ent
        if res["ok"]:
            report["pass"] += 1
        else:
            # ⚠ 仅限"发送成功但收集受限"(阶段3过、阶段4未过)=版本差异;
            # 投递(阶段3)就失败=该机需要调参,归 FAIL(NEEDS-TUNING)
            st3 = next((s for s in res["stages"] if s["n"] == 3), None)
            if st3 and st3["ok"]:
                report["warn"] += 1
                ent["state"] = "version-limited"
            else:
                report["fail"] += 1

    # 2) 扫描新 app(默认只列清单;--full 才注册+验收)
    try:
        sc = agent_scan.scan_installed()
        reg_names = set(reg.keys())
        for c in sc.get("candidates", []):
            cname = c.get("name")
            if cname in reg_names:
                continue
            if full:
                try:
                    import agent_plugin
                    r = agent_plugin.install_manifest(
                        json.dumps(c.get("manifest") or c, ensure_ascii=False),
                        allow_overwrite=True)
                    if r.get("ok"):
                        res = verify(cname, verbose=verbose)
                        report["agents"][cname] = {
                            "ok": res["ok"], "stages": res["stages"],
                            "state": "auto-registered"}
                        if res["ok"]:
                            report["pass"] += 1
                        else:
                            report["fail"] += 1
                        continue
                except Exception as e:
                    ent = {"ok": False, "state": "register-error",
                           "err": str(e)[:120]}
                    report["agents"][cname] = ent
                    report["fail"] += 1
                    continue
            report["new_candidates"].append(
                {"name": cname, "display": c.get("display"),
                 "exe": c.get("exe"), "electron": c.get("electron")})
    except Exception as e:
        report["scan_err"] = str(e)[:160]

    # 3) 结论
    report["verdict"] = ("STANDARD-READY" if report["fail"] == 0
                         else "NEEDS-TUNING" if report["warn"] == 0
                         else "READY-WITH-LIMITS")

    # 4) 落盘(JSON + MD)
    REPORT_JSON.parent.mkdir(parents=True, exist_ok=True)
    REPORT_JSON.write_text(json.dumps(report, ensure_ascii=False, indent=1),
                           encoding="utf-8")
    lines = ["# 机器一致性报告 — %s (%s)" % (
        report["machine"], time.strftime("%Y-%m-%d %H:%M:%S")), "",
        "结论: **%s**  PASS=%d FAIL=%d 版本受限=%d" % (
            report["verdict"], report["pass"], report["fail"],
            report["warn"]), ""]
    for name, ent in report["agents"].items():
        if ent.get("ok") is None:
            lines.append("- %s: 已停用" % name)
        elif ent.get("ok"):
            lines.append("- ✅ %s" % name)
        elif ent.get("state") == "version-limited":
            f = ent.get("fail") or {}
            lines.append("- ⚠ %s: 版本受限(%s) — %s" % (name, f.get("label"),
                                                        f.get("how", "")))
        else:
            f = ent.get("fail") or {}
            lines.append("- ✗ %s: %s — 改 %s(%s)" % (
                name, f.get("why", "")[:80], f.get("field"), f.get("how", "")[:80]))
    if report["new_candidates"]:
        lines.append("")
        lines.append("扫描到未接入的新 app(--full 可自动注册): ")
        lines += ["- %s (%s)" % (c["display"], c["exe"])
                  for c in report["new_candidates"]]
    REPORT_MD.write_text("\n".join(lines), encoding="utf-8")

    if verbose:
        print("\n".join(lines), flush=True)
        print("\n报告: %s" % REPORT_MD, flush=True)
    return report


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    run(full="--full" in sys.argv)
