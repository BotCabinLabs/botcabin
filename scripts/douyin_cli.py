# -*- coding: utf-8 -*-
"""douyin_cli.py —— 抖音 CLI(`dy`, pip 包 dy-cli)桥接层(2026-12-05)。

架构定位(用户定则: "先支持抖音CLI"):
  抖音 CLI **不是**任务式 agent(不像 doubao -p "任务"), 而是**命令式工具**
  (dy search/download/publish/...)。所以桥承担两层职责:
    1) 意图翻译: 自然语言 → dy 子命令(语音"看看抖音热点" → dy trending)
    2) 结果格式化: --json-output 的 {ok,schema_version,data} → 人读结论

  注册形态: 执行体(driver="douyin_cli")—— 因为它要接语音任务;
  同时命令清单可被控制台/agent 复用(插件中心展示)。

前置(安装引导):
  pip install dy-cli
  playwright install chromium
  dy init        # 扫码登录
验证: dy status --json-output

实测命令面(19 子命令, 均支持 --json-output):
  search 搜索 | detail 作品详情 | download 下载 | trending 热点
  live list/info/record 直播 | publish 发布(视频/图文, --dry-run)
  like/fav/comment/follow 互动 | comments 评论 | profile 用户主页
  me 我的账号 | analytics 数据分析 | notifications 通知
  login/status/account/config 账号与配置
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

_LOCK = threading.Lock()
_EXE = "dy"
_TIMEOUT = 120
_LOG = Path(__file__).resolve().parent.parent / "data" / "bridge.log"


def _dbg(msg: str) -> None:
    try:
        with open(_LOG, "a", encoding="utf-8") as f:
            f.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] [dy] {msg}\n")
    except Exception:
        pass


def installed() -> bool:
    return bool(shutil.which(_EXE))


def _run(args: list[str], timeout: float = _TIMEOUT,
         json_out: bool = True) -> tuple[int, dict]:
    """运行 dy 子命令;json_out 时追加 --json-output(注意: 非全局参数,
    仅 search/trending/analytics 等业务命令支持, status 等不支持)。"""
    exe = shutil.which(_EXE) or _EXE
    full = [exe, *args] + (["--json-output"] if json_out else [])
    try:
        r = subprocess.run(full, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        return 124, {"ok": False, "error": {"code": "timeout",
                                            "message": "dy 执行超时"}}
    except FileNotFoundError:
        return 127, {"ok": False, "error": {
            "code": "not_installed",
            "message": "抖音 CLI 未安装: pip install dy-cli && "
                       "playwright install chromium && dy init"}}
    out = (r.stdout or "").strip()
    # dy 会在 JSON 前打印进度行(ℹ 正在获取…), 需从第一个 { 起截取
    start = out.find("{")
    end = out.rfind("}")
    if start >= 0 and end > start:
        body = out[start:end + 1]
        try:
            j = json.loads(body)
            return r.returncode, j
        except Exception:
            pass
    try:
        j = json.loads(out)
        return r.returncode, j
    except Exception:
        # 非 JSON: 提取可读错误(dy 用 ✗ 前缀打业务错误, ℹ 是进度提示)
        msg = ""
        for ln in out.splitlines():
            s = ln.strip()
            if s.startswith("✗"):
                msg = s.lstrip("✗ ").strip()
                break
        if not msg:
            msg = out[:200] or "无输出"
        code = "login_required" if "登录" in msg else (
            "not_found" if "不存在" in msg else "dy_error")
        return r.returncode, {"ok": False, "raw": out[:600],
                              "error": {"code": code, "message": msg[:200]}}


def status() -> dict:
    """登录/账号健康检查(dy status;该命令不支持 --json-output, 解析文本)。"""
    if not installed():
        return {"ok": False, "installed": False,
                "hint": "pip install dy-cli → playwright install chromium "
                        "→ dy init(扫码)"}
    rc, j = _run(["status"], json_out=False)
    raw = str(j.get("raw") or (j.get("error") or {}).get("message") or "")
    logged = rc == 0 and ("未登录" not in raw and "login" not in raw.lower())
    return {"ok": logged, "installed": True, "raw": raw[:300]}


def visibility() -> dict:
    """三态健康: installed / logged_in / usable。
    实测(2026-12-05): 仅 trending(热榜)免登录; search(搜索)/analytics/
    publish/互动 均需 dy init 扫码登录。"""
    if not installed():
        return {"running": False, "installed": False,
                "logged_in": False, "usable": False, "kind": "douyin-cli",
                "note": "pip install dy-cli → playwright install chromium"}
    st = status()
    logged = bool(st.get("ok"))
    return {"running": True, "installed": True, "logged_in": logged,
            "usable": True, "kind": "douyin-cli",
            "note": "已就绪: 热榜可用; 搜索/发布/互动需 dy init 扫码"
                    if not logged else "已登录, 全部功能可用"}


# ---------------- 意图 → 子命令翻译 ----------------
# 语音/文本 → (subcommand_args, 说明)。顺序=优先级(具体优先于泛化)。
_INTENTS = [
    (r"热点|热门|热搜|趋势|trending",
     ["trending", "--count", "10"], "抖音实时热点 TOP10"),
    (r"数据|分析|播放量|粉丝|analytics",
     ["analytics"], "账号数据分析"),
    (r"通知|消息|notifications",
     ["notifications"], "抖音通知"),
    (r"直播列表|有哪些直播|live list",
     ["live", "list", "--count", "10"], "当前直播列表"),
    (r"搜索(.+)|搜一下(.+)|找(.+)",
     None, "抖音搜索"),          # 关键词需动态提取
    (r"我的(账号|主页)|我(自己)?的(信息|数据)|me\b",
     ["me"], "我的账号信息"),
    (r"下载|download",
     None, "下载作品"),          # 需链接/索引
    (r"发布|发个视频|发视频|publish",
     None, "发布内容"),          # 需标题/文件
    (r"评论|comments",
     None, "查看评论"),          # 需作品索引
]

_KW_RE = re.compile(r"(?:搜索|搜一下|搜|查找|找)\s*[：:]?\s*(.+)$")
# 疑问词黑名单: 提取到的"关键词"是这些词时视为未指定(走热搜兜底)
_KW_STOP = {"有哪些", "什么", "啥", "什么内容", "一下", "看看", "热点",
            "热门", "热搜", "的东西", "视频"}


def _extract_keyword(text: str) -> str:
    m = _KW_RE.search(text)
    if m:
        kw = m.group(1).strip().strip("。.!？?")[:40]
        if kw in _KW_STOP or len(kw) < 1:
            return ""
        return kw
    return ""


# 脏关键词特征: 含修饰结构的长句(说明用户说了一整句话, 需要 LLM 拆解)
_NOISY_KW_RE = re.compile(
    r"关于|挑|选|最高|最低|最多|最近|然后|并且|的(视频|内容|作品)|三个|几个|"
    r"播放量|点赞数|\d+\s*个")


def _sort_of(text: str) -> str:
    """排序意图 → dy --sort 取值(综合|最多点赞|最新发布)。"""
    if re.search(r"最新|最近|新发", text):
        return "最新发布"
    if re.search(r"播放量|点赞|最多|最热", text):
        return "最多点赞"
    return "综合"


def plan(text: str) -> tuple[list[str] | None, str, bool]:
    """自然语言 → dy 命令参数; 返回 (args, desc, confident)。
    confident=False 表示走的是兜底/猜测 —— 调用方可升级到 LLM 规划。"""
    t = (text or "").strip()
    # 热点/热搜优先于搜索("抖音热搜有哪些"不该当搜索)
    if re.search(r"热点|热门|热搜|趋势|trending", t, re.I):
        return ["trending", "--count", "10"], "抖音实时热点 TOP10", True
    # 搜索类(带关键词)
    if any(k in t for k in ("搜索", "搜一下", "搜", "查找", "找")):
        kw = _extract_keyword(t)
        # 关键词含修饰结构 → 说明是复杂意图, 交给 LLM 拆解
        if kw and len(kw) <= 16 and not _NOISY_KW_RE.search(kw):
            return ["search", kw, "--sort", _sort_of(t)], \
                f"搜索「{kw}」({_sort_of(t)})", True
        return ["trending", "--count", "10"], "意图复杂, 待 LLM 规划", False
    for pat, args, desc in _INTENTS:
        if args is not None and re.search(pat, t, re.I):
            return list(args), desc, True
    # 兜底: 热门(不确定, 允许 LLM 升级)
    return ["trending", "--count", "10"], "默认: 抖音热点 TOP10", False


# ---------------- LLM 规划层(用户指出的缺口: dy 无模型, 复杂意图需 agent) ----------------
COMMAND_SPEC = {
    "trending": "--count N (热榜, 免登录)",
    "search": "<关键词> [--sort 综合|最多点赞|最新发布] "
              "[--type general|video|user] (搜索, 免登录)",
    "detail": "<作品ID或短索引>",
    "comments": "<作品ID或短索引> (看评论)",
    "download": "<作品ID/分享链接/短索引> [-q best|1080p...] (下载)",
    "live": "list|info <房间ID>|record <房间ID> (直播)",
    "publish": "-t 标题 -v 视频文件|-i 图片(可多个) --tags a,b "
               "[--visibility ...] [--dry-run] (发布, 需登录)",
    "like": "<作品ID> [--unlike] | favorite <ID> | follow <用户ID>"
            " | comment <ID> -c '内容' (互动, 需登录)",
    "profile": "<SEC_USER_ID> [--posts] (用户主页)",
    "me": "(我的账号信息, 需登录)",
    "analytics": "(创作者数据分析, 需登录)",
    "notifications": "(通知消息, 需登录)",
}


def _llm_plan(text: str) -> tuple[list[str] | None, str]:
    """复杂意图 → 让有模型的 agent 做命令规划(GUI 侧豆包)。

    循环依赖说明: agent_router 会 import 本模块, 故此处**延迟 import**。
    成本控制: 六成意图已被规则层接住; 只有规则置信度低才走这里。
    """
    try:
        import agent_router as ar
        spec = json.dumps(COMMAND_SPEC, ensure_ascii=False)
        prompt = (
            "你是抖音命令规划器。把用户需求翻译成一条 dy 命令。\n"
            f"用户需求:{text}\n"
            f"可用命令(JSON 键=子命令, 值=参数说明):{spec}\n"
            "只输出一个 JSON 对象, 不要解释、不要 markdown:\n"
            '{"cmd": ["子命令", "参数1", ...], "desc": "一句话说明"}\n'
            "拿不准时选 trending。"
        )
        reply = ar.doubao_plan(prompt) if hasattr(ar, "doubao_plan") else ""
        if not reply:
            return None, "LLM 规划不可用"
        # 从回复里提取 JSON(可能带讲解文字)
        start, end = reply.find("{"), reply.rfind("}")
        if start < 0 or end <= start:
            return None, "LLM 输出无 JSON"
        j = json.loads(reply[start:end + 1])
        cmd = j.get("cmd")
        if not isinstance(cmd, list) or not cmd or not isinstance(cmd[0], str):
            return None, "LLM 输出命令格式非法"
        # 白名单校验(防 LLM 幻觉出不存在的子命令)
        ALLOWED = {"search", "detail", "download", "trending", "live",
                   "publish", "like", "favorite", "fav", "comment",
                   "follow", "comments", "profile", "me", "analytics",
                   "notifications", "status"}
        if cmd[0] not in ALLOWED:
            return None, f"LLM 规划了非白名单命令 {cmd[0]}"
        args = [str(a)[:200] for a in cmd[:12]]
        return args, str(j.get("desc") or "LLM 规划")
    except Exception as e:
        return None, f"LLM 规划异常:{str(e)[:80]}"


def _format_result(desc: str, j: dict) -> str:
    """JSON → 人读结论(语音可播报的短句 + 明细)。
    适配 dy 真实字段: trending 用 word/hot_value, 视频用 title/desc 等。"""
    if not j.get("ok"):
        err = j.get("error") or {}
        return f"抖音操作失败({err.get('code', '?')}):" \
               f"{str(err.get('message') or j.get('raw') or '')[:160]}"
    data = j.get("data")
    lines = [f"【{desc}】"]
    if isinstance(data, list):
        for i, item in enumerate(data[:10], 1):
            if isinstance(item, dict):
                # dy 字段优先级: 热榜 word → 视频 desc/title → 用户 nickname
                title = (item.get("word") or item.get("desc")
                         or item.get("title") or item.get("nickname")
                         or item.get("name") or "")
                extra = ""
                for k, label in (("hot_value", "热度"), ("play_count", "播放"),
                                 ("digg_count", "点赞"), ("like_count", "赞"),
                                 ("viewer_count", "在看"),
                                 ("follower_count", "粉丝")):
                    v = item.get(k)
                    if v:
                        n = int(v) if isinstance(v, (int, float)) else v
                        if isinstance(n, int) and n >= 10000:
                            extra = f" · {label} {n / 10000:.1f}w"
                        else:
                            extra = f" · {label} {n}"
                        break
                lines.append(f"{i}. {str(title)[:60]}{extra}")
            else:
                lines.append(f"{i}. {str(item)[:80]}")
    elif isinstance(data, dict):
        for k, v in list(data.items())[:12]:
            if isinstance(v, (str, int, float, bool)) or v is None:
                lines.append(f"{k}: {v}")
    return "\n".join(lines)


def dispatch_text(text: str, timeout: float = _TIMEOUT) -> str:
    """语音/控制台任务入口: 三段式 ——
    ① 规则翻译(高频意图, 零成本零延迟, confident=True 直接用)
    ② LLM 规划(复杂意图, 用豆包 agent 输出命令 JSON —— 补 dy 无模型的缺口)
    ③ 规则兜底(LLM 不可用时仍能回热榜)
    未登录降级: 搜索/发布/互动类需登录, 未登录时自动降级热榜并引导扫码。
    """
    with _LOCK:
        args, desc, confident = plan(text)
        if not confident:
            l_args, l_desc = _llm_plan(text)
            if l_args:
                args, desc = l_args, l_desc
                _dbg(f"llm plan -> dy {' '.join(args)} ({desc})")
            else:
                _dbg(f"llm plan unavailable ({l_desc}); fallback rule: {desc}")
        if not args:
            raise RuntimeError(f"无法映射抖音命令:{desc}")
        # 未登录降级: 非 trending 且未登录 → 先给热榜 + 登录引导
        needs_login = bool(args) and args[0] != "trending"
        if needs_login and not status().get("ok"):
            _dbg(f"not logged in, downgrade {args[0]} -> trending")
            hint = ("需要登录抖音才能" +
                    ("搜索" if args[0] == "search" else "执行该操作") +
                    "。先给你看当前热榜 —— 在电脑终端运行 `dy init` 扫码后"
                    "即可解锁搜索/发布/互动。\n")
            rc, j = _run(["trending", "--count", "10"], timeout=timeout)
            return hint + _format_result("抖音实时热点 TOP10", j)
        _dbg(f"dispatch {desc} -> dy {' '.join(args)}")
        rc, j = _run(args, timeout=timeout)
        out = _format_result(desc, j)
        if not j.get("ok") and (j.get("error") or {}).get("code") == \
                "login_required":
            out += "\n(提示: 电脑终端运行 `dy init` 扫码登录后可解锁该功能)"
        return out


def run_command(name: str, args: list[str],
                timeout: float = _TIMEOUT) -> dict:
    """控制台/插件中心显式命令调用(白名单校验)。"""
    ALLOWED = {"search", "detail", "download", "trending", "live", "publish",
               "like", "fav", "comment", "follow", "comments", "profile",
               "me", "analytics", "notifications", "status", "login",
               "account", "config", "init"}
    if name not in ALLOWED:
        return {"ok": False, "error": {"code": "not_allowed",
                                       "message": f"命令 {name} 不在白名单"}}
    safe_args = [str(a)[:200] for a in (args or [])][:12]
    rc, j = _run([name, *safe_args], timeout=timeout)
    return j


# ---------------- 契约(与 agent_router 插件契约对齐) ----------------
def ensure() -> str:
    if not installed():
        raise RuntimeError(
            "抖音 CLI 未安装: pip install dy-cli && "
            "playwright install chromium && dy init(扫码登录)")
    # 热榜/搜索免登录可跑; 仅发布/互动类子命令需要登录(dy 会自行报错)
    return "dy-ready"


def send_and_collect(text: str, timeout: float = _TIMEOUT) -> str:
    ensure()
    return dispatch_text(text, timeout=timeout)


def select_model(name: str) -> str:
    return "douyin-cli:model-n/a"


def select_effort(effort: str) -> str:
    return "douyin-cli:effort-n/a"


def stop() -> bool:
    return False


if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    print("installed:", installed())
    print("status:", json.dumps(status(), ensure_ascii=False)[:300])
    for q in ("看看抖音热点", "搜索周杰伦", "我的抖音数据分析",
              "帮我找最近关于AI的视频挑播放量最高的三个"):
        args, desc, conf = plan(q)
        print(f"  {q!r} -> {args} ({desc}) confident={conf}")
