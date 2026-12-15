# -*- coding: utf-8 -*-
"""从 model_catalog + agent_registry 生成模型参数清单文档。

    python tools/model_params_doc.py            # 写到 docs/MODEL-PARAMETERS.md
    python tools/model_params_doc.py --stdout   # 只打印

口径(2026-12-13 纠正): BotCabin 驱动的是客户端, 不直接调厂商 API。所以主数据是
**产品在客户端里给每个模型的档位**(上下文档位/默认档/Max/思考强度), 厂商 API
文档的数字只是旁证; 经客户端实测的输入上限/找针边界另列。没读到的如实写「未读到」。
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import model_catalog as mc  # noqa: E402

OUT = ROOT / "docs" / "MODEL-PARAMETERS.md"
AGENTS = ("workbuddy", "codebuddy", "trae", "doubao", "qwenwork")
_KIND = {"hard_cap": "硬上限（超出被静默截断）", "at_least": "≥（未探到顶）",
         "unknown": "未测"}


def tk(n) -> str:
    return mc._fmt_tokens(n) if n else "—"


def yes(v) -> str:
    return {True: "✓", False: "—", None: "?"}[v]


def control_table(reg) -> list[str]:
    rows = ["| 执行体 | 上下文在产品里怎么控制 | 思考强度在产品里怎么控制 |",
            "|---|---|---|"]
    for a in AGENTS:
        lim = (reg.get(a) or {}).get("limits") or {}
        rows.append("| %s | %s | %s |" % (
            mc.AGENT_LABELS.get(a, a),
            lim.get("context_control") or "未核实", lim.get("thinking_control") or "未核实"))
    return rows


def limits_table(reg) -> list[str]:
    rows = ["| 执行体 | 单次输入上限 | 性质 | 实测上下文（默认模型） |",
            "|---|---|---|---|"]
    for a in AGENTS:
        lim = (reg.get(a) or {}).get("limits") or {}
        cap = lim.get("input_chars")
        cv = lim.get("context_verified") or {}
        if cv:
            ctx = "%s：通过 %s token / %s 字" % (
                cv.get("model"), format(cv.get("ok_tokens") or 0, ","),
                format(cv.get("ok_chars") or 0, ","))
            if cv.get("fail_tokens"):
                ctx += "；失败 %s token" % format(cv["fail_tokens"], ",")
        else:
            ctx = "未测"
        kind = lim.get("input_chars_kind") or "unknown"
        cap_txt = ("%s 字" % format(int(cap), ",")) if cap else "—"
        if lim.get("input_chars_stall"):
            cap_txt += "（写到 %s 字卡死）" % format(int(lim["input_chars_stall"]), ",")
        rows.append("| %s | %s | %s | %s |" % (
            mc.AGENT_LABELS.get(a, a), cap_txt, _KIND.get(kind, kind), ctx))
    return rows


def model_table(agent: str) -> list[str]:
    rows = ["| 模型 | 产品给的上下文档位 | 默认档 | Max | 思考强度档 | 计费 | 备注 |",
            "|---|---|---|---|---|---|---|"]
    for m in mc.catalog_for(agent):
        tiers = m.get("context_tiers") or []
        if tiers:
            tiers_txt = " / ".join(tiers)
        elif agent == "trae" and m.get("max_mode"):
            tiers_txt = "未标(只有 Max 开关)"     # Trae 不开 Max 时的窗口大小产品没写
        elif "自动档位" in (m.get("product_note") or ""):
            tiers_txt = "产品不提供(自动档位)"     # 快速/均衡: 卡上就没有这个入口
        else:
            tiers_txt = "未读到"
        think = m.get("thinking_levels") or []
        if think:
            think_txt = " / ".join(think)
        elif m.get("thinking_read"):
            think_txt = "无(产品不提供)"          # 读过了: 产品就是不给这个模型思考强度
        else:
            think_txt = "未读到"
        note = m.get("product_note") or ""
        if m.get("max_mode"):
            note = ("Max → %s；" % m["max_mode"] + note).rstrip("；")
        rows.append("| %s | %s | %s | %s | %s | %s | %s |" % (
            m["id"], tiers_txt, m.get("context_default") or "—",
            m.get("max_mode") or "—",
            think_txt,
            (m.get("credits") or "").replace("|", "/") or "—",
            note.replace("|", "/") or "—"))
    return rows


def vendor_table() -> list[str]:
    rows = ["| 厂商模型键 | 上下文 | 最大输入 | 最大输出 | 图片 | 置信度 | 出处键 |",
            "|---|---|---|---|---|---|---|"]
    for key, v in mc.VENDOR.items():
        rows.append("| %s | %s | %s | %s | %s | %s | %s |" % (
            key, tk(v.get("context")), tk(v.get("max_input")), tk(v.get("max_output")),
            yes(v.get("vision")), v.get("conf") or "unknown", v.get("src") or "—"))
    return rows


def build() -> str:
    reg = json.loads((ROOT / "scripts" / "agent_registry.json")
                     .read_text(encoding="utf-8"))
    L = []
    L.append("# 模型参数清单（自动生成）")
    L.append("")
    L.append("> 由 `python tools/model_params_doc.py` 生成，不要手改。"
             " 生成时间：%s" % time.strftime("%Y-%m-%d %H:%M"))
    L.append("")
    L.append("BotCabin 驱动的是**客户端**（WorkBuddy / CodeBuddy / Trae / 豆包 / QwenWork），"
             "不直接调模型厂商的 API。")
    L.append("所以「模型带的上下文是多少」要看**产品在客户端里给这个模型的档位**——"
             "多数模型默认只按 300K 跑，要更大的窗口得在产品里")
    L.append("手动切档，而且更费积分。这和厂商 API 文档里的「1M」不是一回事。")
    L.append("")
    L.append("数据分三类，各带来源：")
    L.append("")
    L.append("1. **产品内实际提供的（主数据）**：上下文档位、默认档、Max 模式、思考强度档。"
             "2026-12-13 在客户端界面里逐模型读出；")
    L.append("   没读到的如实写「未读到」，不拿厂商数字去补。")
    L.append("2. **经客户端实测的边界**：输入框单次上限、长上下文找针的通过点/失败点。")
    L.append("3. **厂商 API 文档口径（旁证）**：只作参考，不参与拦截。")
    L.append("")
    L.append("## 一、上下文 / 思考强度在产品里怎么控制")
    L.append("")
    L.extend(control_table(reg))
    L.append("")
    L.append("「BotCabin 已支持读取与切换」= 驱动实机验证过: 能读当前档、能切、切完回读校验"
             "（2026-12-13：WorkBuddy / CodeBuddy 的上下文与思考强度、Trae 的思考强度与 Max、"
             "豆包的推理强度）。产品里有但没实现的，能力表里 `tier_controls` 写 false，不冒充支持。")
    L.append("")
    L.append("调用方式：`POST /api/agent-tiers/<agent>`，body "
             "`{\"action\":\"read|context|thinking|max\",\"model\":\"…\",\"level\":\"…\",\"on\":true}`；"
             "控制台在「执行体 → 详情 → 产品档位」里可视化操作。")
    L.append("注意 CodeBuddy 的产品行为：给某个模型改档位会**把它设为当前模型**；"
             "切高档单轮积分消耗更大，BotCabin 不会自动升档。")
    L.append("")
    L.append("## 二、经客户端实测的边界")
    L.append("")
    L.extend(limits_table(reg))
    L.append("")
    L.append("- WorkBuddy / CodeBuddy 的输入框在 100,000 字处**静默截断**：界面无提示，"
             "粘贴 103,125 字后编辑器里只剩 100,000 字。路由按此拦截，绝不截断后发送。")
    L.append("- Trae 的 Seed-Code 约 178k token 能正确找回针，约 356k token 报错 4026；"
             "豆包的 豆包 2.1 Lite 约 178k token 通过，约 356k token 不报错但答非所问。")
    L.append("- QwenWork 的输入上限还没测（GUI 驱动要前台焦点）。")
    L.append("")
    for a in AGENTS:
        L.append("## %s 的模型" % mc.AGENT_LABELS.get(a, a))
        L.append("")
        L.extend(model_table(a))
        L.append("")
    L.append("## 三、旁证：厂商 API 文档口径")
    L.append("")
    L.append("下面是模型在**厂商 API** 上的数字（逐条查官方文档，出处见文末），"
             "不是我们消费的数，列在这里只为对照：")
    L.append("同一款模型在产品里的默认档往往比它小得多。")
    L.append("")
    L.extend(vendor_table())
    L.append("")
    L.append("## 出处")
    L.append("")
    for key, url in sorted(mc.VENDOR_SOURCES.items(), key=lambda kv: kv[1]):
        L.append("- `%s` — %s" % (key, url))
    L.append("")
    L.append("产品侧文档（2026-12-13 查证）：")
    L.append("- WorkBuddy 模型配置 / 更新日志：https://www.workbuddy.cn/docs/workbuddy/"
             "From-Beginner-to-Expert-Guide/Function-Description/Model ，"
             "https://www.workbuddy.cn/docs/workbuddy/Changelog")
    L.append("- CodeBuddy IDE 更新日志 / models.json："
             "https://www.codebuddy.cn/docs/ide/release-notes/release-notes ，"
             "https://www.codebuddy.cn/docs/ide/Features/models")
    L.append("- Trae 内置模型 / 自定义模型 / 上下文压缩：https://docs.trae.cn/ide_trae-built-in-models ，"
             "https://docs.trae.cn/ide_models ，https://docs.trae.cn/ide_context-compaction")
    L.append("- 豆包工作帮助中心：https://www.doubao.com/work/docs/llms.txt （没有模型参数类文章）")
    L.append("")
    L.append("## 复测方法")
    L.append("")
    L.append("```bat")
    L.append("rem 输入框上限（二进制搜索）")
    L.append("python tools\\model_params_probe.py --agent workbuddy --stage input")
    L.append("rem 长上下文找针（只判答案部分）")
    L.append("python tools\\model_params_probe.py --agent workbuddy --stage context --sizes 32000,99000")
    L.append("```")
    L.append("")
    L.append("产品档位是 2026-12-13 用只读脚本在界面里逐个读的（证据在 `build/wb_context_tiers.json`"
             " 与探针截图），结论登记在 `scripts/model_catalog.py` 的 `PRODUCT` 表；"
             "产品改版后按同样方法重读再同步。")
    L.append("")
    return "\n".join(L)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    text = build()
    if "--stdout" in sys.argv:
        print(text)
    else:
        OUT.write_text(text, encoding="utf-8")
        print("wrote %s (%d chars)" % (OUT, len(text)))
