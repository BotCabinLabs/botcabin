# -*- coding: utf-8 -*-
"""verify_brand.py —— 品牌边界回归(BotCabin / 小智仅作入口名)。

规则见 docs/BRAND-BOUNDARY.md:
  · 黑名单品牌词(小智桥/小智助手/小智桥管理台) → FAIL;
  · “小智”只能出现在入口/接口语境(语音/设备/云端/接入点/配对/播报…) → 否则 FAIL;
  · “xiaozhi”只允许接口/协议/旧版兼容标识(见白名单) → 否则 FAIL。

扫描范围: 公开源码中的 scripts、console 源码与关键公开文档。
历史 CHANGELOG/roadmap/复盘文档不计入(保留历史记录)。

用法: python scripts/verify_brand.py
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

BANNED = ("小智桥", "小智助手", "小智桥管理台")
LEGACY_FILES = {"uninstall.py", "wb_watch.py", "retire_watch.py"}

# “小智”允许的入口/接口语境(覆盖产品里合法的入口称谓)
_ENTRY_WORDS = (
    "语音", "设备", "云端", "接入点", "服务器", "官方", "MCP", "后台",
    "音箱", "ESP32", "云", "端", "配对", "巡检", "说", "会", "播报",
    "生态", "连接", "连上", "启动", "入口", "读给", "对小智", "小智(",
    "小智说", "小智会",
)

# xiaozhi 允许的接口/协议/旧版兼容标识
_XZ_ALLOW = re.compile(
    r"xiaozhi\.me|xiaozhi-esp32-server|xiaozhi-ring|xiaozhi-local|"
    r"xiaozhi-standard|XIAOZHI_[A-Z_]+|xiaozhi-bridge|\.xiaozhi-voice|"
    r"[\"']xiaozhi[\"']|`xiaozhi`|source\s*[=:].*xiaozhi|agent\s*==\s*[\"']xiaozhi|"
    r"xiaozhi/console|xiaozhi_ws|xiaozhi_cloud", re.I)
_LEGACY_HINT = re.compile(
    r"旧版|旧包|兼容|迁移|backup|备份|卸载|清理|residue|old|uninstalled|回退")


def _target_files() -> list[Path]:
    out: list[Path] = []
    out.extend(sorted((ROOT / "scripts").glob("*.py")))
    out.extend(p for p in (ROOT / "console" / "src").rglob("*")
               if p.suffix in (".vue", ".js", ".css", ".html"))
    for name in (
        "README.zh-CN.md",
        "docs/PLUGBOARD.md",
        "docs/DEPLOYMENT.md",
        "docs/DEVELOPMENT.md",
        "docs/BRAND-GUIDE.md",
        "docs/BRAND-BOUNDARY.md",
        "docs/PUBLIC-SCOPE.md",
    ):
        p = ROOT / name
        if p.is_file():
            out.append(p)
    return sorted(set(out))


def _line_ok(line: str, fname: str) -> str | None:
    """返回 None=通过, 否则返回违规原因。"""
    for w in BANNED:
        if w in line:
            if w == "小智桥" and "小智桥守候巡检" in line \
                    and fname in LEGACY_FILES:
                continue
            return "黑名单品牌词「%s」" % w
    if "小智" in line:
        if not any(w in line for w in _ENTRY_WORDS):
            return "「小智」不在入口/接口语境"
    low = line.lower()
    if "xiaozhi" in low and not _XZ_ALLOW.search(low):
        if "xiaozhi-bridge" in low and _LEGACY_HINT.search(line):
            return None
        return "「xiaozhi」非接口/非旧版兼容标识"
    return None


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    bad: list[str] = []
    for p in _target_files():
        if p.name == "verify_brand.py":
            continue  # 规则文档本身含黑名单词示例
        if p.name == "BRAND-BOUNDARY.md":
            continue  # 规则文档本身含黑名单词示例
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        rel = p.relative_to(ROOT)
        for i, line in enumerate(text.splitlines(), 1):
            reason = _line_ok(line, p.name)
            if reason:
                bad.append("%s:%d  %s: %s"
                           % (rel, i, reason, line.strip()[:110]))
    if bad:
        print("品牌边界检查 FAIL: %d 处" % len(bad))
        for b in bad[:80]:
            print("  -", b)
        return 1
    print("品牌边界检查 PASS: 产品品牌 BotCabin; 小智仅保留入口/接口名")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
