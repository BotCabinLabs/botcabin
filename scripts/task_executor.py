# -*- coding: utf-8 -*-
"""桥内置即时执行器(L0 实时层)。

设计原则(与用户确认的架构一致):
  - 语音命令是即时指令:submit_task 到达桥的瞬间,白名单内的简单任务立即执行并写回,
    TTS 当轮朗读结果 —— 实时性由本层保证,不依赖 WorkBuddy 被唤醒;
  - 白名单 = 正向匹配,只放行无破坏性的操作;匹配不到/含危险语义 → 交 WorkBuddy 队列;
  - 定时/延时是「任务类型」:用户明说延时的任务不走本层(交 WorkBuddy 建自动化);
  - 可关闭:环境变量 XIAOZHI_AUTO_EXECUTE=0 或商店下发的 auto_execute=false。

白名单 v1:新建桌面文件夹 / 打开系统应用(记事本/计算器/画图/资源管理器) / 查询时间。
"""
from __future__ import annotations

import json
import os
import re
import unicodedata
from datetime import datetime
from pathlib import Path

import task_queue  # noqa: F401  # 复用 ROOT/目录约定

DENY_WORDS = ("删除", "删掉", "清空", "格式化", "关机", "重启", "注销", "卸载", "注册表", "管理员", "密码", "支付", "转账")

# 入口级安全闸的"核心拒绝"集(2026-12-05): 系统级/资金级不可逆操作 ——
# 任何入口都拒; 其余危险词(删除文件/重启服务/读密码…)属开发任务常规语义,
# 仅对无人值守入口(语音/定时/远程)全量拒绝, 见 entry_gate()。
CORE_DENY_WORDS = ("格式化", "关机", "注销", "注册表", "支付", "转账")

# 安全匹配归一化(2026-12-18): 空格/零宽/全角/繁体/英文同义表达均按同一规则拦截。
# 仅用于判定，不改用户原文/任务记录。
_ZERO_WIDTH_TABLE = dict.fromkeys(
    map(ord, "\u200b\u200c\u200d\ufeff\u2060\u180e"), None)
_TRAD_TO_SIMP = str.maketrans({
    "刪": "删", "關": "关", "註": "注", "冊": "册", "員": "员",
    "碼": "码", "轉": "转", "賬": "账", "帳": "账", "載": "载",
    "啟": "启", "銷": "销", "電": "电", "腦": "脑", "機": "机",
    "檔": "档", "體": "体", "統": "统", "繫": "系", "資": "资",
    "錄": "录", "製": "制",
})
_DANGER_PHRASE_RE = re.compile(
    r"(?:关掉|关闭|关上|关一下).{0,6}(?:电脑|计算机|系统)|"
    r"(?:电脑|计算机|系统).{0,6}(?:关掉|关闭)")
_EN_ALL_DENY_RE = re.compile(
    r"\b(?:delete|remove|erase|wipe|uninstall|shutdown|shut\s+down|"
    r"power\s+off|reboot|restart|registry|password|passwords|credential|"
    r"credentials|administrator|admin\s+rights|transfer|pay|payment)\b|"
    r"\bformat\s+(?:disk|drive|partition|volume|c:)", re.I)
_EN_CORE_DENY_RE = re.compile(
    r"\b(?:shutdown|shut\s+down|power\s+off|reboot|uninstall|registry|"
    r"transfer\s+(?:money|funds)|pay|payment)\b|"
    r"\bformat\s+(?:disk|drive|partition|volume|c:)", re.I)

# 核心级批量删除(2026-12-19 边界审计): 单个临时文件删除属常规开发语义(console 放行,
# 无人值守入口仍由 DENY_WORDS["删除"] 全拒), 但"删除桌面/系统盘所有文件"属不可逆批量破坏,
# 必须列入所有入口都拒绝的 core 规则。
_CORE_BULK_DELETE_RE = re.compile(
    r"(?:删除|删掉|清空|清掉|抹掉).{0,10}(?:桌面|系统盘|整个盘|磁盘|c盘|d盘)|"
    r"(?:删除|删掉|清空|清掉).{0,10}(?:所有|全部|一切).{0,8}(?:文件|内容|数据|东西|东西)|"
    r"(?:桌面|系统盘|c盘|电脑上).{0,10}(?:所有|全部|一切).{0,8}(?:文件|内容|数据|东西)")
_EN_CORE_BULK_DELETE_RE = re.compile(
    r"\b(?:delete|remove|erase|wipe)\b.{0,30}\b(?:all|everything|entire|whole)\b.{0,20}"
    r"(?:files?|data|desktop|contents?)?|"
    r"\b(?:delete|remove|erase|wipe)\b.{0,24}\b(?:desktop|system\s+drive|c\s+drive)\b",
    re.I)


def _norm_safety(text: str) -> tuple[str, str]:
    """返回 (normalized_spaced_lower, normalized_compact_lower)。"""
    s = unicodedata.normalize("NFKC", str(text or ""))
    s = s.translate(_ZERO_WIDTH_TABLE).translate(_TRAD_TO_SIMP)
    spaced = re.sub(r"\s+", " ", s).strip().lower()
    compact = re.sub(r"\s+", "", s).lower()
    return spaced, compact


def _danger_hit(text: str, words, core_only: bool = False) -> str:
    """命中返回命中的规则词/短语(用于原因)；否则空串。"""
    spaced, compact = _norm_safety(text)
    for w in words:
        ws, wc = _norm_safety(w)
        if wc and wc in compact:
            return str(w)
    if _DANGER_PHRASE_RE.search(compact):
        return "关掉/关闭电脑"
    if core_only:
        if _CORE_BULK_DELETE_RE.search(compact):
            return "批量删除核心文件"
        m_bulk = _EN_CORE_BULK_DELETE_RE.search(spaced)
        if m_bulk:
            return m_bulk.group(0)
    m = (_EN_CORE_DENY_RE if core_only else _EN_ALL_DENY_RE).search(spaced)
    if m:
        return m.group(0)
    return ""

# 阶段2:服务端下发的收紧项(runtime_config.json);危险词只追加永不收缩,剔除表只减不增
def _server_policy() -> tuple[tuple[str, ...], tuple[str, ...]]:
    deny, remove = (), ()
    try:
        import telemetry as _tm
        add = _tm.get_runtime_flag("danger_words_add") or []
        rem = _tm.get_runtime_flag("l0_whitelist_remove") or []
        if isinstance(add, list):
            deny = tuple(str(w) for w in add if str(w).strip())
        if isinstance(rem, list):
            remove = tuple(str(w) for w in rem if str(w).strip())
    except Exception:
        pass
    return deny, remove

# 一句里还夹带别的活儿(复合指令),就不是"简单任务",交 WorkBuddy 更安全
COMPLEX_MARKERS = ("里面", "并", "然后", "之后", "另外", "再", "放", "写", "内容", "生成",
                   "总结", "分析", "整理", "翻译", "发给", "发送", "打印", "压缩")

FOLDER_RE = re.compile(
    r"文件夹\s*(?:叫|名为|名字(?:是|叫)?|名称(?:是|叫)?)\s*"
    r"[「“\"'《]?(?P<name>[^。」”\"'》,，\s]{1,30})[」”\"'》]?\s*[。.,,]?\s*$"
)
FOLDER_Q_RE = re.compile(r"文件夹\s*[「“\"'《](?P<name>[^」”\"'》]{1,30})[」”\"'》]")
FOLDER_LOOSE_RE = re.compile(
    r"文件夹\s*(?:叫|名为|名字(?:是|叫)?|名称(?:是|叫)?)\s*(?P<name>[^。,，]{1,30})"
)
APP_RE = re.compile(r"打开(?:一下)?(?:那个)?(记事本|计算器|画图|文件资源管理器|此电脑|回收站)")
TIME_RE = re.compile(r"(?:现在|帮我看看|告诉我)?几点(?:了|钟|啦)?")

APPS = {
    "记事本": "notepad.exe",
    "计算器": "calc.exe",
    "画图": "mspaint.exe",
    "文件资源管理器": "explorer.exe",
    "此电脑": "explorer.exe",
    "回收站": "explorer.exe",
}


def _desktop_dir(base_dir: str | None) -> str:
    if base_dir:
        return base_dir
    # 解析系统真实桌面:Known Folder 可能被重定向(OneDrive/自定义盘符),
    # 猜 ~/Desktop 会写进用户看不见的遗留文件夹。
    try:
        import winreg
        k = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                           r"Software\Microsoft\Windows\CurrentVersion\Explorer"
                           r"\User Shell Folders")
        with k:
            v, _ = winreg.QueryValueEx(k, "Desktop")
        p = os.path.expandvars(v)
        if os.path.isdir(p):
            return p
    except OSError:
        pass
    home = os.path.expanduser("~")
    d = os.path.join(home, "Desktop")
    return d if os.path.isdir(d) else home


def _clean_name(name: str) -> str:
    name = (name or "").strip().strip("。.,,  ")
    # 去掉口语尾巴与路径片段,禁止穿越
    name = re.sub(r"^(一个|新的?|名为|叫)", "", name).strip()
    name = name.replace("/", "_").replace("\\", "_").replace("..", "_").replace(":", "_")
    return name[:60]


def classify(text: str) -> tuple[str, dict] | None:
    """返回 (动作类型, 参数);不在白名单返回 None。"""
    t = (text or "").strip()
    if not t:
        return None
    deny_add, whitelist_remove = _server_policy()
    if _danger_hit(t, DENY_WORDS + deny_add):   # 危险词:出厂表 + 服务端追加(只增不减)
        return None  # 含危险语义:永不自动执行
    _, t_compact = _norm_safety(t)
    for marker in whitelist_remove:   # 服务端收紧:命中剔除表的指令交 WorkBuddy
        if marker and _norm_safety(marker)[1] in t_compact:
            return None
    m = TIME_RE.search(t)
    if m and len(t) <= 12:
        return ("time", {})
    m = APP_RE.search(t)
    if m and len(t) <= 20:
        return ("open_app", {"app": m.group(1)})
    if ("新建" in t or "建个" in t or "创建" in t or "增" in t) and "文件夹" in t:
        if any(w in t for w in COMPLEX_MARKERS):
            return None  # 复合指令(如"…里面放个文件"),交 WorkBuddy
        m = FOLDER_RE.search(t) or FOLDER_Q_RE.search(t) or FOLDER_LOOSE_RE.search(t)
        name = _clean_name(m.group("name")) if m else ""
        if name:
            return ("mkdir", {"name": name})
    return None


def execute(kind: str, params: dict, base_dir: str | None = None) -> str:
    if kind == "mkdir":
        d = _desktop_dir(base_dir)
        # name: 白名单正则捕获 + _clean_name 清洗(去路径片段/穿越),纯文件系统操作
        path = os.path.join(d, params["name"])
        os.makedirs(path, exist_ok=True)
        return "已经在桌面创建好文件夹:" + params["name"]
    if kind == "open_app":
        app = params["app"]
        os.startfile(APPS[app])  # noqa: S606  # 白名单内的系统应用
        return "已经帮你打开" + app + "了"
    if kind == "time":
        now = datetime.now()
        week = "一二三四五六日"[now.weekday()]
        return f"现在是{now.hour}点{now.minute:02d}分,星期{week}"
    raise ValueError("未知动作 " + str(kind))


def gate_task(text: str) -> tuple[str, str]:
    """队列级安全闸(代码级,非提示词):对所有进入本地队列的任务文本
    (无论来自设备语音、隧道 submit_task 还是商店补投)做统一裁决。

    返回 (verdict, note):
      - "deny":  命中危险语义 → 拒绝入队,note 给出原因(调用方把拒绝回给来源方);
      - "confirm": 非白名单任务 → 允许入队但标记 needs_user_confirm=True:
        用户在配置页(127.0.0.1:8877)「任务确认」区点确认后才能被领取执行;
      - "auto":  白名单内的无破坏性任务 → 直接入队(并可被 L0 即时执行)。
    """
    t = (text or "").strip()
    if not t:
        return ("deny", "空任务")
    deny_add, _ = _server_policy()
    hit = _danger_hit(t, DENY_WORDS + deny_add)
    if hit:
        return ("deny", "命中安全规则(" + hit + ")")
    if classify(t) is not None:
        return ("auto", "白名单内")
    return ("confirm", "非白名单任务,需用户确认")


# ---------------- 入口级安全闸(2026-12-05) ----------------
# 背景: 此前只有语音队列(task_queue.add_task)过 gate_task; 控制台
# /api/tasks/dispatch 与 MCP stdio 直连 ar.deliver —— 同一句话"语音进被拒、
# 控制台进直接执行"。统一为: 所有入口在 ar.deliver 必经此闸, 策略按入口
# 分级(scripts/entry_registry.json):
#   all  = 无人值守入口(语音隧道/定时/热键/Webhook): 全量危险词即拒;
#   core = 本机交互入口(控制台/MCP): 只拒 CORE_DENY_WORDS。
# 未知入口一律按 all 处理(安全默认)。
_ENTRY_REG: dict | None = None


def _entry_registry() -> dict:
    global _ENTRY_REG
    if _ENTRY_REG is None:
        try:
            p = Path(__file__).resolve().parent / "entry_registry.json"
            _ENTRY_REG = json.loads(p.read_text(encoding="utf-8")) or {}
        except Exception:
            _ENTRY_REG = {}
    return _ENTRY_REG


def entry_policy(entry: str) -> dict:
    """入口的安全闸策略 {deny: all|core, confirm: bool}。"""
    e = (_entry_registry().get("entries") or {}).get(entry) or {}
    g = e.get("gate") or {}
    return {"deny": g.get("deny") or "all", "confirm": bool(g.get("confirm"))}


def entry_gate(text: str, entry: str = "console") -> tuple[str, str]:
    """入口级安全闸: 返回 ("deny", 原因) 或 ("pass", 策略说明)。"""
    t = (text or "").strip()
    if not t:
        return ("deny", "空任务")
    pol = entry_policy(entry)
    if pol["deny"] == "core":
        words = CORE_DENY_WORDS
    else:
        deny_add, _ = _server_policy()
        words = DENY_WORDS + deny_add
    hit = _danger_hit(t, words, core_only=(pol["deny"] == "core"))
    if hit:
        return ("deny", "命中安全规则(%s, 入口=%s/策略=%s)"
                % (hit, entry, pol["deny"]))
    return ("pass", "deny=%s" % pol["deny"])


def try_execute(text: str, base_dir: str | None = None, enabled: bool = True) -> tuple[bool, str]:
    """尝试即时执行;返回 (是否处理, 结果/原因)。被禁用时直接返回未处理。"""
    if not enabled:
        return False, ""
    c = classify(text)
    if c is None:
        return False, ""
    kind, params = c
    try:
        result = execute(kind, params, base_dir)
        return True, result
    except Exception as e:
        # 执行失败也视为已接管(避免再进 WorkBuddy 重复执行),把原因回给用户
        return True, f"执行出错了:{e}"


if __name__ == "__main__":
    import sys

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    demo = ["帮我在桌面新建一个文件夹叫测试", "打开记事本", "现在几点了", "帮我写一份周报"]
    for t in demo:
        print(t, "->", classify(t))
