# -*- coding: utf-8 -*-
"""agent_router.py —— 任务路由器(v0.9)。

职责:把过闸(gate_task)后的任务按 agent_registry.json 分发给对应执行体,
并回收结果。当前注册:workbuddy(CDP 驱动);CLI 执行体(opencode 等)v1.0 接入。

设计原则(multi-agent-lean-architecture.md):
  - 差异=数据:新执行体只需在 registry 加一个条目;
  - 桥=投递+回传:不做任务拆分/编排;
  - 单并发:每个执行体同一时刻一条任务(WB 单会话限制)。
"""
from __future__ import annotations

import copy
import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REGISTRY_FILE = Path(__file__).resolve().parent / "agent_registry.json"
try:
    from cdp_driver import _dbg  # 调试日志:追加 data/bridge.log
except Exception:
    def _dbg(msg):
        pass
try:
    import task_state  # 任务状态机(权威状态源,v1.1.0)
except Exception:
    task_state = None
try:
    import model_catalog  # 模型参数目录: 上下文/输入上限/按上下文择模(2026-12-13)
except Exception:
    model_catalog = None

_lock = threading.Lock()
_busy: dict[str, bool] = {}
_TASK_META: dict[str, dict] = {}  # task_id -> {agent, complexity, model}(观测记录用)
_fu_worker = None  # FollowUpWorker 单例(FR-C03)
_fu_wake = threading.Event()   # 有新跟进入队 → 立刻唤醒 worker(不等 30s 周期)


def kick_follow_up_worker() -> None:
    """控制台/接口刚入队一条跟进: 让续发 worker 马上跑一轮(2026-12-14)。"""
    _fu_wake.set()

# 执行体状态探测会逐个连本机 CDP 端口；应用未开时每次 connect 可能要等满
# 超时。串行探测 6~8 个执行体会把「执行体」页拖到 10s+。
# 这里并行探测 + 10s 缓存：首次最慢约等于单个 driver 的超时，之后秒开。
_OVERVIEW_TTL = 10.0
_overview_cache: dict = {"ts": 0.0, "payload": None}
_overview_lock = threading.Lock()
_DRIVER_MODS = {"cdp": "cdp_driver", "cb": "codebuddy_driver",
                "trae": "trae_driver", "qoder": "qoder_driver",
                "doubao": "doubao_driver",
                "cli": "cli_driver", "cli_doubao": "cli_driver",
                "douyin_cli": "douyin_cli",
                "openai_compat": "openai_compat_driver",
                "opencode": "opencode_driver"}


def invalidate_overview_cache() -> None:
    with _overview_lock:
        _overview_cache["ts"] = 0.0
        _overview_cache["payload"] = None


def _registry() -> dict:
    """内置 agent_registry.json + plugins/*.plugin.json 合并(内置同名优先)。

    插排机制(v2,2026-11-26):新执行体丢一个 manifest 进 plugins/ 即注册,
    带缓存自动重载,免重启守护。
    """
    try:
        data = json.loads(REGISTRY_FILE.read_text(encoding="utf-8"))
        builtin = data if isinstance(data, dict) else {}
    except Exception:
        builtin = {}
    try:
        import agent_plugin
        return agent_plugin.merged_registry(builtin)
    except Exception:
        return builtin


def registered_agents() -> list[str]:
    return [k for k, v in _registry().items() if v.get("enabled")]


def default_agent() -> str:
    reg = _registry()
    for k, v in reg.items():
        if v.get("enabled") and v.get("default"):
            return k
    enabled = registered_agents()
    return enabled[0] if enabled else "workbuddy"


def set_enabled(agent: str, enabled: bool) -> dict:
    """启用/禁用执行体的路由开关(写 registry;不做进程启停管理)。

    保护:不允许禁用最后一个启用的执行体(否则语音任务无去处)。
    修正(2026-12-05): 此前把**合并后的全量 registry**(含插件追加项)整体
    回写进内置文件 —— 插件条目被固化进内置表并反过来遮蔽插件 manifest,
    导致插件中心的开关成了假开关(doubaox 实锤)。现改为:
      插件执行体 → 写 manifest 开关(agent_plugin.set_plugin_enabled);
      内置执行体 → 只写内置条目(剔除 plugin 标记项), 不再污染。
    """
    reg = _registry()
    if agent not in reg:
        return {"ok": False, "message": f"执行体 {agent} 未注册"}
    if not enabled:
        others = [k for k, v in reg.items() if k != agent and v.get("enabled")]
        if not others:
            return {"ok": False, "message": "至少保留一个启用的执行体"}
    try:
        import agent_plugin as _ap
        if agent in _ap.load_plugins():
            res = _ap.set_plugin_enabled(agent, enabled)
            if res.get("ok"):
                invalidate_overview_cache()
            return res
    except Exception:
        pass
    try:
        data = json.loads(REGISTRY_FILE.read_text(encoding="utf-8")) or {}
    except Exception:
        data = {}
    if not isinstance(data, dict):
        data = {}
    builtin = {k: v for k, v in data.items()
               if not (isinstance(v, dict) and v.get("plugin"))}
    if agent not in builtin:
        return {"ok": False, "message": f"执行体 {agent} 不在内置注册表"}
    builtin[agent]["enabled"] = bool(enabled)
    try:
        REGISTRY_FILE.write_text(json.dumps(builtin, ensure_ascii=False, indent=2),
                                 encoding="utf-8")
        invalidate_overview_cache()
        return {"ok": True, "agent": agent, "enabled": bool(enabled)}
    except Exception as e:
        return {"ok": False, "message": f"写入失败:{e}"}


def _probe_entry(entry: dict, r: dict) -> dict:
    """探测单个执行体的运行状态；失败时保留 entry 并标记未探测。"""
    if not entry["enabled"]:
        return entry
    drv = entry["driver"]
    try:
        if drv == "cdp":
            from cdp_driver import wb_visibility
            entry["status"] = wb_visibility()
            entry["probed"] = True
        elif drv == "cb":
            from codebuddy_driver import cb_running, cdp_alive
            entry["status"] = {
                "running": cb_running(),
                "cdp": cdp_alive(timeout=0.8),
                "visible": cb_running(),  # CB 常驻可见窗口
            }
            entry["probed"] = True
        elif r.get("plugin"):
            # 插件执行体:generic_cdp 直接探运行状态;自定义驱动不探测
            try:
                import agent_plugin
                if not agent_plugin.driver_module_name(r):
                    from cdp_generic_driver import get_driver
                    entry["status"] = get_driver(r).visibility()
                    entry["probed"] = True
            except Exception:
                pass
        else:
            mod_name = _DRIVER_MODS.get(drv)
            if mod_name:
                import importlib
                mod = importlib.import_module(mod_name)
                if hasattr(mod, "visibility"):
                    entry["status"] = mod.visibility()
                    entry["probed"] = True
    except Exception:
        pass
    return entry


def agents_overview() -> dict:
    """全部执行体的注册信息 + 运行状态(配置页「执行体」卡数据源)。

    状态探测只做本机只读 visibility；多个执行体并行探测，并缓存 5 秒，
    避免逐个等待未启动应用的 CDP connect 超时。
    """
    with _overview_lock:
        cached = _overview_cache.get("payload")
        if cached and (time.monotonic() - _overview_cache.get("ts", 0.0)) < _OVERVIEW_TTL:
            payload = copy.deepcopy(cached)
            for a in payload.get("agents", []):
                a["busy"] = bool(_busy.get(a.get("name")))
            return payload

    reg = _registry()
    default = default_agent()
    agents = []
    probes = []
    for name, r in reg.items():
        entry = {
            "name": name,
            "driver": r.get("driver", ""),
            "enabled": bool(r.get("enabled")),
            "default": bool(r.get("default")),
            "model_prefix": r.get("model_prefix", ""),
            "description": r.get("description", ""),
            "busy": bool(_busy.get(name)),
            "probed": False,
        }
        agents.append(entry)
        if entry["enabled"]:
            probes.append((entry, r))

    if probes:
        # 线程数封顶 8，避免插件很多时开过多 socket。
        with ThreadPoolExecutor(max_workers=min(8, len(probes)),
                                 thread_name_prefix="agent-probe") as pool:
            list(pool.map(lambda pair: _probe_entry(pair[0], pair[1]), probes))

    payload = {"agents": agents, "default": default}
    with _overview_lock:
        _overview_cache["ts"] = time.monotonic()
        _overview_cache["payload"] = copy.deepcopy(payload)
    return payload


def _infer_agent(text: str) -> str:
    """任务文本点名执行体时路由给点名者(v1.0.2):「让 CodeBuddy …」由 CB 本体
    执行,不再由默认执行体代劳;未点名走默认。点名者未启用时回退默认,不拒单。
    ASR 变体(v1.0.3):cobody/code boddy/扣德巴迪 等听写走样照样命中。
    v1.0.4:Trae 点名(ASR 常把 Trae 听成「车/踹/tar」等)。
    v1.1.1:Qoder 点名(「扣德/寇德」两字单独出现判 Qoder;三字「扣德巴迪」
    判 CodeBuddy —— 检查顺序:先 CB 长词,再 Qoder 短词,长词优先防误吞)。
    v1.1.2 词边界(v1.1.2 实测事故:「打开 .../trae_check.ps1」这类**文件名**
    曾被当成点名 Trae,把委托任务路由给了 Trae):英文名前后必须是边界,
    路径/文件名形态(trae_driver.py、trae-check.ps1、qoder_driver)不触发。
    """
    t = (text or "").lower()
    reg = _registry()
    # 插件执行体点名(v2 插排机制):manifest.match 规则(en 词边界/zh/asr 子串)
    try:
        import agent_plugin
        for pname, m in agent_plugin.load_plugins().items():
            pr = reg.get(pname) or {}
            if pr.get("enabled") and agent_plugin.match_agent(m, text):
                return pname
    except Exception:
        pass
    boundary = r"(?<![a-z0-9])(%s)(?![a-z0-9_\-])"
    if (re.search(boundary % r"codebuddy|code buddy|cobody|code boddy", t)
            or "\u6263\u5fb7\u5df4\u8fea" in t or "\u5bc7\u5fb7\u5df4\u8fea" in t) \
            and (reg.get("codebuddy") or {}).get("enabled"):
        return "codebuddy"
    if (re.search(boundary % r"qoder", t)
            or "\u5bc7\u5fb7" in t or "\u6263\u5fb7" in t) \
            and (reg.get("qoder") or {}).get("enabled"):
        return "qoder"
    if (re.search(boundary % r"trae", t)
            or "\u7fe0\u6ce2" in t or "\u8e29\u96f7" in t) \
            and (reg.get("trae") or {}).get("enabled"):
        return "trae"
    # 抖音点名(2026-12-05):「抖音」「douyin」「热搜」→ douyin 执行体
    # (dy CLI;热榜免登录, 发布/互动需 dy init 扫码)
    if (re.search(boundary % r"douyin|tiktok", t)
            or "\u6296\u97f3" in t or "\u70ed\u641c" in t) \
            and (reg.get("douyin") or {}).get("enabled"):
        return "douyin"
    # 豆包点名(v1.1.4):「豆包」「doubao」;ASR 变体「豆宝/都包」
    if (re.search(boundary % r"doubao", t)
            or "\u8c46\u5305" in t or "\u8c46\u5b9d" in t or "\u90fd\u5305" in t) \
            and (reg.get("doubao") or {}).get("enabled"):
        return "doubao"
    return default_agent()


# ---------------- 任务复杂度 → 模型选型(v1.1.1) ----------------
#
# 实测 WB 模型清单(2026-11-24 CDP 枚举,含价格倍率):
#   免费/极低档: Hy4 flash 0.00x(限时免费) / GLM-5.3-Flash 0.08x / Space-Bunny 0.08x
#               / MiniMax-M3.1-Flash 0.08x / Xiaomi MiMo-V2.6-Pro 0.13x
#   中档:       DeepSeek-V4.1-Flash 0.11x / Step-5-Preview 0.33x / Hy4 0.29x / GLM-5.3 0.69x
#   高档:       Kimi-K3.1-Pro 0.97x / Kimi-K2.8-Preview 0.77x / DeepSeek-V4-Pro 0.51x
#               / GLM-5.2 0.79x / Kimi-K3 1.62x
# 选型原则: 简单任务零消耗(免费档);复杂任务按能力挑中高档,价格可接受即选;
#           点名模型(「用 Kimi 做…」)直接尊重用户指定。

# 简单任务特征: 单一动作/单文件/无依赖链
_SIMPLE_MARKERS = ("打开", "几点", "几号", "今天", "现在", "新建文件夹",
                   "新建一个文件夹", "截图", "打开文件", "念一下", "搜索",
                   "查一下", "翻译", "朗读", "音量", "关机前确认", "时间")
# 复杂任务特征: 多步/多文件/工程性/设计性/长链路
# v1.1.3 扩充(实测漏判:「做一个单文件网页」被判 medium): 交付物类词 + 约束动词计数。
_COMPLEX_MARKERS = ("实现", "重构", "设计", "分析", "完整", "全部", "所有", "部署", "上线",
                    "主页", "网站", "页面", "网页", "项目", "工程", "测试用例", "矩阵", "规划",
                    "调研", "报告", "总结成文", "批量", "遍历", "调试", "修复并", "更新",
                    "改造", "生成", "编写", "开发", "工具", "组件", "表单", "图表",
                    "可视化", "接口", "api", "爬取", "解析", "统计", "上传", "下载")
# 约束动词: 一句话里对交付物提出多项要求(要求/需要/支持/处理/确保/包含)时,
# 即使没有复杂词也按 complex 处理 —— "做一个X,要求A、B、C" 是典型工程任务。
_CONSTRAINT_MARKERS = ("要求", "需要", "支持", "处理", "确保", "包含")
# 中间档特征: 单文件多步,或涉及代码
_MEDIUM_MARKERS = ("脚本", "代码", "函数", "修复", "改一下", "调整", "优化", "写一个")


def _estimate_complexity(text: str) -> str:
    """粗估任务复杂度: simple / medium / complex。

    规则简明可解释(不做 LLM 打分,避免额外消耗):
    - 命中复杂词 ≥2 个,或文本长 >120 字,或含步骤序号 → complex
    - 命中简单词且无复杂词 → simple
    - 其余 → medium
    """
    t = text or ""
    tl = t.lower()
    n_complex = sum(1 for w in _COMPLEX_MARKERS if w in tl)
    n_medium = sum(1 for w in _MEDIUM_MARKERS if w in tl)
    n_simple = sum(1 for w in _SIMPLE_MARKERS if w in tl)
    n_constraint = sum(1 for w in _CONSTRAINT_MARKERS if w in t)
    has_steps = ("1." in t or "①" in t or "第一步" in t)
    if n_complex >= 2 or len(t) > 120 or has_steps:
        return "complex"
    if n_complex >= 1 and (n_medium or len(t) > 60):
        return "complex"
    # v1.1.3: 交付物类任务 + 多项约束 → complex(实测漏判修复)
    if n_complex >= 1 and n_constraint >= 2:
        return "complex"
    if n_constraint >= 3:
        return "complex"
    # 口算/常识快问快答(v1.1.5 实测修复:「豆包 7+8=几」零标记词会落 medium,
    # 导致豆包链错过 Lite 免费档):纯算式或「=几」且无任何复杂/中等词 → simple
    import re as _re
    if n_complex == 0 and n_medium == 0 and (
            _re.search(r"\d+\s*[+\-*/×÷]\s*\d+", t) or "=几" in t or "等于几" in t):
        return "simple"
    if n_simple >= 1 and n_complex == 0 and n_medium == 0:
        return "simple"
    if n_medium >= 1 or n_complex == 1:
        return "medium"
    return "medium"


# 每档的候选模型(按性价比排序: 能力达标的前提下选便宜的)
# 能力依据(公开基准的大盘认知,非精确评测):
#   - DeepSeek-V4-Pro: 代码/综合强,0.51x 性价比高 → complex 首选
#   - Kimi-K3.1-Pro: 长上下文/写作强,0.97x → complex 备选(长文档任务)
#   - GLM-5.2: 均衡,0.79x → complex 兜底
#   - DeepSeek-V4.1-Flash: 代码小任务快且便宜,0.11x → medium 首选
# 价格倍率(2026-11-24 已从模型下拉 UI 枚举核验): 见 wb_tasks/model_calib/ 报告。
# 校准修正(2026-11-24,价格驱动;质量实测因模型切换失效待人工补跑):
#   - medium 第 2/3 位对调: Step-5-Preview(0.33x) 提到 GLM-5.3(0.69x) 之前,消除价格倒挂
#   - complex 第 3/4 位对调: Kimi-K2.8-Preview(0.77x) 提到 GLM-5.2(0.79x) 之前(影响微小)
_MODEL_TIERS = {
    "simple": ["Hy4 flash", "GLM-5.3-Flash", "Space-Bunny", "MiniMax-M3.1-Flash"],
    "medium": ["DeepSeek-V4.1-Flash", "Step-5-Preview", "GLM-5.3"],
    "complex": ["DeepSeek-V4-Pro", "Kimi-K3.1-Pro", "Kimi-K2.8-Preview", "GLM-5.2"],
}


# ---------------- 任务类型 → 模型（2026-12-12 起，与复杂度正交） ----------------
# 复杂度回答"要多强"，任务类型回答"谁更擅长"：代码任务优先代码强的档，写作
# 优先长文强的档。只有 complex 才走 by_task（普通任务仍按价格优先），避免日常
# 小事被路由到贵档。规则显式可读，不做 LLM 打分（不额外消耗额度）。
_TASK_TYPES = (
    ("translation", ("翻译", "translate", "译成", "英文版")),
    ("extraction", ("提取", "抽取", "整理成", "转成", "json", "字段", "识别",
                    "统计", "表格")),
    ("code", ("代码", "函数", "脚本", "重构", "调试", "bug", "报错", "接口",
              "api", "实现", "算法", "sql", "正则", "单元测试", "编译", "类",
              "组件", "前端", "后端", "数据库")),
    ("long_context", ("长文", "全文", "附件", "pdf", "文档里", "这份资料",
                      "报告里", "通读", "总结这份")),
    ("writing", ("写", "文案", "说明", "报告", "总结", "润色", "邮件", "介绍",
                 "短文", "文章", "标题", "推广", "演讲稿", "文案稿")),
    ("reasoning", ("计算", "多少", "推理", "逻辑", "证明", "分析", "对比",
                   "评估", "方案", "为什么", "原因")),
)


def classify_task_type(text: str) -> str:
    """按关键词判定任务类型（code/writing/reasoning/extraction/
    translation/long_context/general）。顺序即优先级：翻译→抽取→代码→长文→
    写作→推理。只用于复杂任务的模型倾向，普通任务不改变低价档。"""
    t = (text or "").lower()
    for name, kws in _TASK_TYPES:
        n = sum(1 for k in kws if k in t)
        if n:
            return name
    return "general"


def model_candidate_groups(text: str, agent: str = "workbuddy",
                           complexity: str | None = None) -> list[list[str]]:
    """这次投递在该执行体上依次考虑的模型, 按优先级分组(2026-12-13)。

    与 _deliver_impl 的选模顺序一致: 点名别名 → [复杂任务的 by_task] → [复杂度档];
    豆包用它驱动自己的档位链(点名 + 兜底顺序)。每组内部按价格/擅长排, 前面的组
    优先。没有配置返回 []。pick_model 据此挑装得下文本的那个。
    """
    reg = _registry().get(agent) or {}
    mm = reg.get("models") or {}
    if agent == "doubao":
        try:
            from doubao_driver import model_chain_for
            return [list(model_chain_for(
                text, complexity or _estimate_complexity(text)))]
        except Exception:
            pass
    if mm:
        t = (text or "").lower()
        named = mm.get("named") or {}
        # 精确别名优先(长的在前,防「seed-code」被「seed」截胡)
        for alias in sorted(named, key=len, reverse=True):
            if alias and alias in t:
                return [[named[alias]]]
        tiers = mm.get("tiers") or {}
        level = complexity or _estimate_complexity(text)
        groups = []
        if level == "complex":
            groups.append(list((mm.get("by_task") or {}).get(
                classify_task_type(text)) or []))
        groups.append(list(tiers.get(level) or tiers.get("simple") or []))
        return groups
    if agent != "workbuddy":
        return []
    m = _pick_wb_model(text, complexity)
    return [[m]] if m else []


def pick_model(text: str, agent: str = "workbuddy",
               complexity: str | None = None) -> str | None:
    """按任务类型 + 复杂度选模型(v2.4 全执行体)。

    优先级:注册表 models 配置(点名别名→复杂任务的 by_task→复杂度档)→
    WB 内置校准档 → None。
    complexity(M-7 2026-12-05): effort 显式覆盖 —— low→simple/medium→medium/
    high·ultra·max→complex; 缺省=按文本自动估复杂度。
    by_task(2026-12-12): 复杂任务按"谁更擅长这类"选第一个; 普通任务不看类型,
    只按价格档 —— 日常小事不许被路由到贵模型。
    按上下文择模(2026-12-13): 每组候选取**装得下这段文本**的第一个 —— 装不下的
    (超过模型上下文 / 实测失败点)跳过, 同组里实测通过范围内的优先; 这一组全
    装不下才看下一组。全都装不下返回链首, 由输入长度闸(_size_gate)明确拒绝。
    """
    groups = model_candidate_groups(text, agent, complexity)
    for chain in groups:
        m = model_catalog.pick_fitting(agent, chain, text)
        if m:
            return m
    for chain in groups:
        if chain:
            return chain[0]
    return None


def _pick_wb_model(text: str, complexity: str | None = None) -> str | None:
    t = (text or "").lower()
    # 用户点名模型优先(部分常用别名)。
    # 判序:先精确别名(deepseek flash / glm pro / 免费 / hy4),再宽松别名(kimi /
    # deepseek / glm / miniMax),避免「deepseek flash」被宽松的「deepseek」抢走。
    named = (
        # 精确别名 → 具体档位(校准/精细点名用)
        (any(v in t for v in ("deepseek flash", "ds flash", "v4.1")) and "DeepSeek-V4.1-Flash") or
        (any(v in t for v in ("glm pro", "glm5.3")) and "GLM-5.3") or
        (any(v in t for v in ("glm flash", "glm5.3 flash")) and "GLM-5.3-Flash") or
        (any(v in t for v in ("step-5", "step5")) and "Step-5-Preview") or
        (any(v in t for v in ("k2.8", "kimi preview")) and "Kimi-K2.8-Preview") or
        (("mimo" in t) and "MiniMax-M3.1-Flash") or
        (("免费" in text or "hy4" in t) and "Hy4 flash") or
        # 宽松别名 → 各系默认档
        ("kimi" in t and "Kimi-K3.1-Pro") or
        ("deepseek" in t and "DeepSeek-V4-Pro") or
        ("glm" in t and "GLM-5.3") or
        ("miniMax" in t.lower() and "MiniMax-M3.1-Flash")
    )
    if named:
        return named
    level = complexity or _estimate_complexity(text)
    return (_MODEL_TIERS.get(level) or [None])[0]


# effort(M-7) → 复杂度档覆盖: low 用轻模型省钱快速, high+ 用强模型
# (全 agent 通用 —— registry tiers / WB 内置档 / doubao 链都按此三档组织)
_EFFORT_TO_COMPLEXITY = {"low": "simple", "medium": "medium",
                         "high": "complex", "ultra": "complex",
                         "max": "complex"}


def _effort_complexity(effort: str | None) -> str | None:
    return _EFFORT_TO_COMPLEXITY.get((effort or "").lower()) or None


def _set_task_model(task_id: str, model: str | None) -> None:
    """选档结果写回任务记录(任务卡"模型"列数据源, M-7)。"""
    if model and task_state is not None:
        try:
            task_state.set_meta(task_id, "model", str(model))
        except Exception:
            pass


def _record_telemetry(task_id: str, agent: str, complexity: str,
                      model: str | None, ok: bool, seconds: float) -> None:
    """遥测埋点:每单成功/失败各追加一行到 data/model_telemetry.jsonl。

    只做追加,不做任何路由/选型决策;写失败不影响主流程(静默吞掉)。
    """
    try:
        tel_path = Path(__file__).resolve().parent.parent / "data" / "model_telemetry.jsonl"
        line = {
            "ts": time.time(),
            "task_id": task_id,
            "agent": agent,
            "complexity": complexity,
            "model": model,
            "ok": ok,
            "seconds": round(seconds, 3),
        }
        with open(tel_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(line, ensure_ascii=False) + "\n")
    except Exception:
        pass


# 瞬态错误标记(v2.3 统一重试):界面未就绪/发送竞态/面板抖动是间歇性的;
# 额度/订阅类是永久错误,重试无意义,不重试。
_TRANSIENT = ("发送未生效", "请先打开", "首次启动", "聊天面板", "输入框未就绪",
              "面板未能打开", "CDP 投递失败", "发送按钮", "调试口未能启动",
              "无可驱动页面")
_PERMANENT = ("额度", "订阅", "out of credits", "credits",
              # 2026-12-13 实测: 输入超过模型上下文时 Trae 直接回这张错误卡,
              # 原样重试只会再被拒一次(每次都白等一轮)
              "上下文长度已超过最大限制", "context length")


def _skill_gate(skill: str | None, agent: str | None,
                source: str) -> tuple[str, str]:
    """技能风险闸(2026-12-12): 按技能目录的风险标签 + 入口分级。

    技能菜单里有会付款、对外发布、操作电脑的条目(WorkBuddy 的
    weixinpay-pay、Trae 的一键部署/飞书系列、豆包的抖音商城订单…)。
    文本安全闸只看任务正文, 看不见"调用了哪个技能", 这里补上:
      payment          涉及付款/下单/兑换 —— 只有控制台(有确认弹窗)可调用;
      external/system  会在外部系统或本机桌面留下操作 —— 无人值守入口拒绝;
      目录里没有的名字  风险未知 —— 无人值守入口同样拒绝。
    """
    if not skill:
        return "pass", "no-skill"
    try:
        import task_executor as _te
        unattended = _te.entry_policy(source).get("deny") == "all"
    except Exception:
        unattended = True
    try:
        from agent_adapter import get_adapter
        info = get_adapter(agent or "").skill_info(skill)
    except Exception:
        info = None
    tags = set((info or {}).get("tags") or [])
    name = (skill or "").strip().lstrip("/")
    if "payment" in tags and source != "console":
        return "deny", "技能「%s」涉及付款/下单, 只能在控制台确认后调用" % name
    if unattended:
        if tags & {"external", "system"}:
            return "deny", ("技能「%s」会在外部系统或本机桌面产生操作, "
                            "无人值守入口不能调用" % name)
        if info is None:
            return "deny", ("技能「%s」不在该执行体的技能目录里(风险未知), "
                            "无人值守入口不能调用" % name)
    return "pass", "tags=" + (",".join(sorted(tags)) or "-")


# ---- 输入长度闸(2026-12-13) ---------------------------------------------
# 参与改派的执行体: 能对话、在模型参数目录里、并且**登记过输入上限**的。
# QwenWork 的上限还没测(要前台焦点), 不知道会不会也静默截断 —— 不参与改派。
_SIZE_REROUTE_DRIVERS = ("cdp", "cb", "trae", "qoder", "doubao")


def _agents_that_fit(text: str, exclude: str) -> list[dict]:
    """启用且装得下这段文本的执行体(注册表顺序), 各自用低价档。

    没点名执行体的长文本不该因此跑到贵模型上, 所以固定按 simple 档选。
    """
    out = []
    for name, r in _registry().items():
        if name == exclude or not r.get("enabled"):
            continue
        if r.get("driver") not in _SIZE_REROUTE_DRIVERS:
            continue
        if not model_catalog.agent_limits(name).get("input_chars"):
            continue
        m = pick_model(text, name, complexity="simple")
        if m and model_catalog.fits(name, m, text)["level"] != "block":
            out.append({"agent": name, "model": m})
    return out


def _size_deny_speak(agent: str, model: str | None, fit: dict, text: str) -> str:
    """拒绝时说清楚: 为什么装不下、换成什么能发、以及兜底办法。"""
    labels = model_catalog.AGENT_LABELS
    label = labels.get(agent, agent)
    # 是执行体本身装不下(输入框上限), 还是这个模型装不下(上下文/实测失败点):
    # 前者与选了哪个模型无关, 不提模型名, 免得让人以为是模型的问题
    agent_level = model_catalog.fits(agent, None, text)["level"] == "block"
    msg = "文本太长, %s%s发不出去 —— %s。" % (
        label, "" if agent_level or not model else "(%s) " % model,
        "; ".join(fit["reasons"]))
    tips = []
    alts = _agents_that_fit(text, exclude=agent)
    if alts:
        tips.append("可以改用: " + "、".join(
            "%s(%s)" % (labels.get(a["agent"], a["agent"]), a["model"])
            for a in alts[:3]))
    elif not agent_level:
        # 同一个端上换模型能不能发(已知不可用的不提)
        same = [m["id"] for m in model_catalog.catalog_for(agent)
                if m["id"] != model
                and not model_catalog.model_blocked(agent, m)
                and model_catalog.fits(agent, m["id"], text)["level"] != "block"]
        if same:
            tips.append("在%s上换用 %s 可以发出" % (label, "、".join(same[:3])))
    tips.append("或者把内容拆成几段分次发送, 或存成文件作为附件发送")
    return msg + " " + "; ".join(tips) + "。"


def _size_gate(text: str, agent: str, model_override: str | None = None,
               effort: str | None = None, pinned: bool = True) -> dict:
    """输入长度闸: 这段文本能不能经 (执行体, 将要用的模型) 发出去。

    返回 {action, agent, model, fit, note[, speak]}:
      pass     发得出去。model = 需要钉住的模型(链首选装不下、已顺延到装得下的
               那个), 否则 None; 超出实测范围时 note 里带 warn 说明。
      reroute  没点名执行体、默认的装不下 → 改派到一个装得下的(低价档)。
      deny     发不出去: 点名了执行体, 或者没有启用的执行体装得下。speak 里写明
               原因和可行的替代。**任何情况下都不截断后发送。**
    """
    if not text:
        return {"action": "pass", "agent": agent, "model": None, "fit": None}
    complexity = _effort_complexity(effort)
    plan = model_override or pick_model(text, agent, complexity=complexity)
    fit = model_catalog.fits(agent, plan, text)
    if fit["level"] != "block":
        note = None
        if fit["warn"]:
            note = {"level": "warn", "warn": fit["warn"], "model": plan,
                    "chars": fit["chars"], "est_tokens": fit["est_tokens"]}
            _dbg("size gate WARN [%s] %s" % (agent, fit["warn"][:140]))
        # 链首选装不下、已顺延到装得下的那个 → 钉住模型, 让后面每条投递路径
        # (驱动分支和能力路径)都用到同一个。链首选装得下就不钉: effort 档位等
        # 原有选模逻辑保持不变。
        natural = next((g[0] for g in model_candidate_groups(
            text, agent, complexity) if g), None)
        pin = None
        if model_override is None and plan and plan != natural and \
                model_catalog.fits(agent, natural, text)["level"] == "block":
            pin = plan
        return {"action": "pass", "agent": agent, "model": pin, "fit": fit,
                "note": note}
    if not pinned:
        alt = _agents_that_fit(text, exclude=agent)
        if alt:
            _dbg("size gate REROUTE %s -> %s (%s): %s" % (
                agent, alt[0]["agent"], alt[0]["model"],
                " / ".join(fit["reasons"])[:120]))
            return {"action": "reroute", "agent": alt[0]["agent"],
                    "model": alt[0]["model"], "fit": fit, "from": agent,
                    "note": {"from": agent, "to": alt[0]["agent"],
                             "model": alt[0]["model"],
                             "reasons": fit["reasons"],
                             "chars": fit["chars"]}}
    return {"action": "deny", "agent": agent, "model": plan, "fit": fit,
            "speak": _size_deny_speak(agent, plan, fit, text)}


def _notify_needs_user(task_id: str, text: str, reason: str) -> None:
    """任务需要用户处理: 托盘气泡 + needs_action 元数据(2026-12-14)。

    同一任务只提醒一次, 避免每次轮询重复弹。
    """
    try:
        if task_state is not None:
            t = task_state.get_task(task_id) or {}
            if t.get("needs_user_notified"):
                return
            task_state.set_meta(task_id, "needs_user_notified", time.time())
        import telemetry
        msg = ("%s — %s" % ((text or "")[:60], (reason or "")[:100]))
        msg = msg.replace("'", "’").replace('"', "’").replace("\n", " ")
        telemetry.notify("BotCabin 需要你处理", msg)
    except Exception:
        pass


def _mark_waiting(task_id: str, agent: str, model: str | None = None) -> None:
    """执行体已开始处理: 记录等待回复阶段, 供首页/任务详情显示耗时。"""
    if task_state is None:
        return
    try:
        task_state.set_phase(
            task_id, "waiting_reply", "已交给执行体，等待回复",
            "%s · %s" % (agent, model or "自动"))
    except Exception:
        pass


def _desk_wait_note(task_id: str, agent: str) -> None:
    try:
        if task_state is not None and task_id:
            task_state.set_phase(task_id, "waiting_desk", "等待桌面",
                                 "%s 排队：另一个执行体正在使用桌面输入" % (agent or ""))
    except Exception:
        pass


def _with_desk(agent: str, task_id: str, fn):
    """在全局桌面锁内执行一个 UI 动作(多个执行体不互相抢焦点)。"""
    import desk_lock
    desk_lock.acquire(agent, on_wait=lambda: _desk_wait_note(task_id, agent))
    try:
        return fn()
    finally:
        desk_lock.release()


def _record_session(task_id: str, agent: str, text: str, result: dict,
                    t0: float, meta: dict) -> None:
    """会话柄入档(标题 → 任务元数据 + sessions 记录)。

    2026-12-14 从 deliver 收尾提前到分叉处置**之前**: 分叉的自动续答走
    follow_up, 而 follow_up 靠会话记录/标题定向 —— 收尾才写等于路由层
    "知道答案却发不出去", 只能把能自动答的问题也丢给用户。
    """
    try:
        import agent_observability as obs
        # v2.8 会话柄入档(修复 follow_up 断链): title 供跟进定向。
        # 2026-12-14 修正: 只有 WorkBuddy(cdp 驱动)才有"按标题定向"的会话柄;
        # 其他执行体若去读 cdp 的标题, 会读到 WorkBuddy 当前会话(“你好，你是谁”),
        # 拿它给 CodeBuddy 定向就会打开不存在的会话、发送三级全失败。
        _sess_title = ""
        try:
            reg = _registry().get(agent) or {}
        except Exception:
            reg = {}
        if reg.get("driver") == "cdp":
            try:
                from cdp_driver import last_session_title as _lst
                _sess_title = _lst() or ""
            except Exception:
                pass
            if not _sess_title:
                # 兜底: 活动标题读空(切换时滞) → 读侧栏最新卡片标题
                try:
                    import asyncio as _aio
                    from cdp_driver import _latest_session_title_async as _lst2
                    _sess_title = _aio.run(_lst2()) or ""
                except Exception:
                    pass
        if _sess_title and task_state is not None:
            try:
                task_state.set_meta(task_id, "session_title", _sess_title)
            except Exception:
                pass
        obs.record_session(task_id, agent, text,
                           result, time.monotonic() - t0,
                           complexity=meta.get("complexity") or "",
                           model=meta.get("model"), title=_sess_title)
    except Exception:
        pass


# 路由层自动续答轮数上限: 超过说明执行体在反复追问, 交人。
_FORK_AUTO_ROUNDS = 2


def _defer_fork(task_id: str, agent: str, reply: str, fork: dict,
                note: str = "") -> dict:
    """自动答不了的分叉: 选择 → 交用户选; 确认/澄清 → 失败并给可执行指引。

    两种都落决策账本(decisions, decision=deferred)、needs_action 元数据和
    「需处理」提醒 —— 不再悄悄挂着等人翻历史。
    """
    import decisions as _dc
    state = fork.get("state")
    q = (fork.get("question") or "")[:200]
    try:
        _dc.record(task_id, agent, fork, "deferred", reason=note or q)
        task_state.set_meta(task_id, "fork_pending", {
            "state": state, "question": q[:120],
            "options": [str(o)[:80] for o in (fork.get("options") or [])][:6]})
    except Exception:
        pass
    if state == "asking_choice":
        try:
            task_state.set_meta(task_id, "needs_action", {
                "kind": "choice",
                "reason": (note or q or "执行体在等你选择")[:200]})
            task_state.add_event(task_id, "fork", "等你选择", (note or q)[:200])
        except Exception:
            pass
        _notify_needs_user(task_id, reply, q or "执行体在等你选择")
        return {"status": task_state.AWAITING_INPUT,
                "speak": "[需你选择·%s] %s" % (state, reply), "error": None}
    # 确认/澄清无法在安全前提下自动回答: 不再无限等待, 直接失败并给出
    # 可执行指引(用户可在卡上直接补充/确认, 或改任务后重派)。
    kind = ("CONFIRM_REQUIRED" if state == "asking_confirmation"
            else "MISSING_INFO")
    label = "需要人工确认" if kind == "CONFIRM_REQUIRED" else "缺少必要信息"
    err = {"code": kind, "category": "bridge", "label": label, "hint": q,
           "rule": "fork_policy"}
    try:
        task_state.add_event(task_id, "fork", "无法自动决策：" + label,
                             (note or q)[:200])
        task_state.set_meta(task_id, "needs_action", {
            "kind": ("confirm" if kind == "CONFIRM_REQUIRED" else "info"),
            "reason": (note or q or label)[:200]})
    except Exception:
        pass
    _notify_needs_user(task_id, reply, q or label)
    _dbg("task %s fork %s -> deferred to user (no safe auto-answer)"
         % (task_id, state))
    return {"status": "failed",
            "speak": ("[%s] %s\n%s" % (label, q or reply[:200],
                                       "请补充/确认后重派, 或在客户端手动处理。")),
            "error": err}


def _settle_fork(task_id: str, reply: str, task_text: str, agent: str,
                 model: str | None = None, rounds: int | None = None) -> dict:
    """一轮回复后的分叉处置(2026-12-14): 能安全自动答就同会话续答。

    每一步落决策账本与任务事件。返回 {status, speak, error}:
      · 回复末尾没有真的在等用户 → done;
      · 选择卡: 命中"用户对同一张卡的历史选择"→ 自动续答, 否则交用户选;
      · 确认/澄清: 白名单/任务文本给得出安全答案 → 自动续答(≤ rounds 轮),
        给不出 → failed(CONFIRM_REQUIRED / MISSING_INFO), 进「需处理」。
    """
    import agent_fork as _af
    import decisions as _dc
    max_rounds = _FORK_AUTO_ROUNDS if rounds is None else int(rounds)
    ctx = {"task_id": task_id, "agent": agent, "model": model}
    cur = reply or ""
    for rnd in range(max_rounds + 1):
        f = _af.detect(cur)
        state = f.get("state")
        if state not in ("asking_choice", "asking_confirmation",
                         "asking_clarification") \
                or not _af.is_actionable_fork(cur):
            return {"status": "done", "speak": cur, "error": None}
        if rnd >= max_rounds:
            return _defer_fork(task_id, agent, cur, f,
                               note="自动续答 %d 轮后执行体仍在追问" % max_rounds)
        remember = (_dc.remembered_choice(agent, f)
                    if state == "asking_choice" else None)
        if state == "asking_choice" and not remember:
            return _defer_fork(task_id, agent, cur, f)
        auto = _af.auto_respond(f, task_text=task_text, ctx=ctx)
        if not auto:
            return _defer_fork(task_id, agent, cur, f)
        kind_label = _dc.KIND_LABEL.get(state, state)
        try:
            task_state.add_event(task_id, "fork", "自动决策·" + kind_label,
                                 (auto or "")[:200])
        except Exception:
            pass
        _dbg("task %s fork[%s] auto-decision round %d: %s"
             % (task_id, state, rnd + 1, (auto or "")[:60]))
        r = follow_up(task_id, auto, agent=agent, settle=False,
                      _reentry=bool(_busy.get(agent)))
        if not r.get("ok"):
            return _defer_fork(task_id, agent, cur, f,
                               note="自动续答没有发出：" + (r.get("speak") or "")[:120])
        cur = r.get("speak") or ""
    return _defer_fork(task_id, agent, cur, _af.detect(cur))


def _validate_tiers(agent: str, context_tier: str | None,
                    thinking_level: str | None, max_mode: bool | None) -> dict:
    """只校验声明是否支持, 不操作 UI(2026-12-14)。

    真正的切换必须在新会话/选模型之后执行, 否则会被产品重置; 这里提前拒绝
    明确不支持的组合, 避免把任务发出去后才发现。
    """
    try:
        import agent_adapter
        ad = agent_adapter.get_adapter(agent)
        caps = ad.capabilities()
        ctl = (caps.get("tier_controls") or {}).get("switch") or {}
        if context_tier and not ctl.get("context"):
            return {"ok": False, "err": "%s 不支持切上下文档位" % agent}
        if thinking_level and not ctl.get("thinking"):
            return {"ok": False, "err": "%s 不支持切思考强度" % agent}
        if max_mode is not None and not ctl.get("max"):
            return {"ok": False, "err": "%s 不支持 Max 开关" % agent}
        return {"ok": True}
    except Exception as e:
        return {"ok": False, "err": str(e)[:200]}


def _apply_tiers(agent: str, model: str | None, context_tier: str | None,
                 thinking_level: str | None, max_mode: bool | None) -> dict:
    """把**任务级**产品档位应用到执行体(2026-12-13)。

    每一项都必须回读成功; 任何一项失败都返回 ok=False, 由调用方明确拒绝投递 ——
    绝不「切档失败但照样用默认档发出去」(那样用户以为用了 960K, 实际 300K)。
    顺序: 先切档位(部分端会连带把模型设为当前模型), 模型本身由调用方选定。
    """
    try:
        import agent_adapter
        ad = agent_adapter.get_adapter(agent)
        caps = ad.capabilities()
        ctl = (caps.get("tier_controls") or {}).get("switch") or {}
        drv = ad.driver
        applied = []
        if context_tier:
            if not ctl.get("context"):
                return {"ok": False, "err": "%s 不支持切上下文档位" % agent}
            r = drv.select_context_tier(context_tier, model)
            rec = r.get("context") or {}
            if not rec.get("changed"):
                fixed = str(rec.get("fixed") or "")
                if fixed and fixed.lower() == context_tier.lower():
                    applied.append({"kind": "context", "level": context_tier,
                                    "fixed": fixed})
                else:
                    return {"ok": False, "err": rec.get("err") or "上下文没切过去"}
            else:
                applied.append({"kind": "context", "level": context_tier})
        if thinking_level:
            if not ctl.get("thinking"):
                return {"ok": False, "err": "%s 不支持切思考强度" % agent}
            fn = getattr(drv, "select_thinking_level", None)
            if fn is None:
                # 豆包的推理强度走 select_effort(low/medium/high/ultra/max)
                fn = getattr(drv, "select_effort", None)
            if fn is None:
                return {"ok": False, "err": "%s 驱动没有切思考强度的方法" % agent}
            if getattr(fn, "__name__", "") == "select_effort":
                r = fn(thinking_level)
            else:
                r = fn(thinking_level, model)
            if isinstance(r, str):
                # 豆包 select_effort 返回字符串("verified:…"), 视为成功
                applied.append({"kind": "thinking", "level": thinking_level,
                                "raw": r[:80]})
            else:
                rec = r.get("thinking") or {}
                if not rec.get("changed"):
                    # 固定档模型(Hy4 系思考固定 High): 目标档恰好等于固定值
                    # 就算已生效, 不能因为「没有滑杆」判失败。
                    fixed = str(rec.get("fixed") or "")
                    if fixed and fixed.lower() == thinking_level.lower():
                        applied.append({"kind": "thinking", "level": thinking_level,
                                        "fixed": fixed})
                    else:
                        return {"ok": False,
                                "err": rec.get("err") or "思考强度没切过去"}
                else:
                    applied.append({"kind": "thinking", "level": thinking_level})
        if max_mode is not None:
            if not ctl.get("max"):
                return {"ok": False, "err": "%s 不支持 Max 开关" % agent}
            r = drv.set_max_mode(bool(max_mode), model)
            rec = r.get("max") or {}
            if not rec.get("changed") and not rec.get("note"):
                return {"ok": False, "err": rec.get("err") or "Max 没切过去"}
            applied.append({"kind": "max", "on": bool(max_mode)})
        return {"ok": True, "applied": applied}
    except Exception as e:
        return {"ok": False, "err": str(e)[:200]}


def deliver(task_id: str, text: str, agent: str | None = None,
            model_override: str | None = None,
            effort: str | None = None,
            source: str | None = None,
            attachments: list[str] | None = None,
            skill: str | None = None,
            mode: str | None = None,
            context_tier: str | None = None,
            thinking_level: str | None = None,
            max_mode: bool | None = None) -> dict:
    """投递入口(v2.5): 系统性意图判定 → 状态机流转 → 瞬态重试 → 会话/用量记录。

    ① 意图判定(task_state.classify):延续请求自动路由到同会话续发;
      WB 忙碌中 → 跟进排队不打断;
    ② 全新任务 → 新任务隔离投递(状态机 queued→dispatching→…);
    ③ 完成后落状态(done/failed)+会话存档。
    effort(M-7 2026-12-05): 推理强度 low/medium/high/ultra/max;
      尽力而为语义 —— 执行体不支持时静默跳过, 不阻断投递。
    source(2026-12-05): 来源入口(xiaozhi/console/mcp/recurring…, 见
      scripts/entry_registry.json)。所有投递路径在此必经入口级安全闸,
      策略按入口分级; 来源写入任务元数据。缺省按 console。"""
    from cdp_driver import _dbg
    t0 = time.monotonic()
    agent_resolved = agent or _infer_agent(text)

    # ⓪ 入口级安全闸(2026-12-05, 所有投递路径必经): 语音/控制台/MCP/定时
    #    同一套裁决(此前控制台与 MCP 绕过安全闸, 同一句话语音被拒而它们直执行)。
    src = (source or "").strip() or "console"
    try:
        import task_executor as _te
        verdict, gate_note = _te.entry_gate(text, src)
    except Exception:
        verdict, gate_note = "pass", "gate_unavailable"
    if verdict == "deny":
        msg = "任务被安全闸拒绝:" + gate_note
        _dbg("entry gate DENY [%s] %s" % (src, gate_note))
        if task_state is not None:
            try:
                if not task_state.get_task(task_id):
                    task_state.create_task(task_id, agent_resolved, text,
                                           model_override)
                task_state.set_meta(task_id, "source", src)
                task_state.set_status(task_id, "failed", msg)
                task_state.set_meta(task_id, "error",
                                    {"code": "SAFETY_GATE", "category": "bridge",
                                     "label": "安全闸拒绝", "hint": gate_note,
                                     "rule": "entry_gate"})
            except Exception:
                pass
        return {"ok": False, "speak": msg}

    # ⓪·2 技能风险闸: 文本闸看不见"调用了哪个技能", 付款/对外操作类技能按入口分级
    if skill:
        s_verdict, s_note = _skill_gate(skill, agent_resolved, src)
        if s_verdict == "deny":
            msg = "技能调用被安全闸拒绝:" + s_note
            _dbg("skill gate DENY [%s] %s" % (src, s_note))
            if task_state is not None:
                try:
                    if not task_state.get_task(task_id):
                        task_state.create_task(task_id, agent_resolved, text,
                                               model_override)
                    task_state.set_meta(task_id, "source", src)
                    task_state.set_status(task_id, "failed", msg)
                    task_state.set_meta(task_id, "error",
                                        {"code": "SKILL_GATE", "category": "bridge",
                                         "label": "技能安全闸拒绝", "hint": s_note,
                                         "rule": "skill_gate"})
                except Exception:
                    pass
            return {"ok": False, "speak": msg}

    # ① 系统性意图判定:延续 or 全新
    if task_state is not None:
        cls = task_state.classify_request(text, agent_resolved)
        if cls["intent"] == "follow_up":
            target = cls["target_task_id"]
            tst = task_state.get_task(target) or {}
            if tst.get("status") == task_state.RUNNING:
                # WB 正在执行该任务 → 排队不打断(实测教训:插队=弄停)
                n = task_state.queue_follow_up(target, text)
                _dbg("follow_up queued for %s (n=%d)" % (target, n))
                return {"ok": False,
                        "speak": f"任务 {target} 还在执行中,本次跟进已排队"
                                 f"(第 {n} 条),该单完成后自动续发"}
            if tst.get("status") == task_state.AWAITING_INPUT:
                _dbg("intent=follow_up -> %s (awaiting input)" % target)
                result = follow_up(target, text, agent=agent_resolved)
                meta = _TASK_META.pop(task_id, {}) or {}
                try:
                    import agent_observability as obs
                    obs.record_session(task_id, target, text, result,
                                       time.monotonic() - t0,
                                       complexity=cls.get("open_task_status") or "",
                                       model=meta.get("model"))
                except Exception:
                    pass
                return result
            # 目标任务已完结 → 当全新任务走下面的流程

    # ② 全新任务(含项目记忆注入 FR-C08 + 建链 FR-C06)
    # 项目 memory.md 自动携带(2026-12-13 提前到建任务之前): 发给执行体的正文是
    # 注入后的 text, 任务记录里仍存原文 raw_text(任务中心显示/跟进取路径用原文)。
    # 提前是为了让下面的输入长度闸量到**真正要发出去的**文本 —— 注入的记忆
    # 同样占输入框。
    raw_text = text
    memory_info: dict = {}
    try:
        import agent_memory
        text, memory_info = agent_memory.inject_memory_with_meta(text)
    except Exception:
        pass
    # ⓪·3 输入长度闸(2026-12-13): 文本装不进执行体的输入框/模型上下文时不再
    #    发出去。此前 WorkBuddy/CodeBuddy 超过 100,000 字会被输入框**静默截断**
    #    (界面无提示): 任务看着发出去了, 实际只发了前半段; Trae/豆包超过模型
    #    上下文会报错或答非所问。没点名执行体 → 改派一个装得下的(低价档);
    #    点名了 → 明确拒绝并给出可行的替代。任何情况下都不截断后发送。
    size = _size_gate(text, agent_resolved, model_override, effort,
                      pinned=bool(agent) or agent_resolved != default_agent())
    if size["action"] == "deny":
        msg = "任务没有发出:" + size["speak"]
        _dbg("size gate DENY [%s] %s" % (src, " / ".join(
            size["fit"]["reasons"])[:160]))
        if task_state is not None:
            try:
                if not task_state.get_task(task_id):
                    task_state.create_task(task_id, agent_resolved, raw_text,
                                           model_override)
                task_state.set_meta(task_id, "source", src)
                task_state.set_status(task_id, "failed", msg)
                task_state.set_meta(task_id, "error",
                                    {"code": "INPUT_TOO_LONG", "category": "bridge",
                                     "label": "文本过长", "hint": size["speak"],
                                     "rule": "size_gate",
                                     "chars": size["fit"]["chars"],
                                     "est_tokens": size["fit"]["est_tokens"]})
            except Exception:
                pass
        return {"ok": False, "speak": msg, "code": "INPUT_TOO_LONG"}
    if size["action"] == "reroute":
        agent_resolved = size["agent"]
    if size.get("model"):
        model_override = size["model"]

    # ⓪·4 任务级产品档位(2026-12-14 修正): 这里只做**能力校验**, 不碰 UI。
    #     真正的切换必须在各执行体新建会话/选完模型之后进行 —— 提前切会被
    #     新会话重置; CodeBuddy 在没有聊天面板时还会直接找不到控件。
    if context_tier or thinking_level or max_mode is not None:
        tier = _validate_tiers(agent_resolved, context_tier,
                               thinking_level, max_mode)
        if not tier["ok"]:
            msg = "任务没有发出:产品档位不支持 —— " + str(tier.get("err") or "")
            _dbg("tier validate FAILED [%s] %s" % (agent_resolved, tier.get("err")))
            if task_state is not None:
                try:
                    if not task_state.get_task(task_id):
                        task_state.create_task(task_id, agent_resolved, raw_text,
                                               model_override)
                    task_state.set_meta(task_id, "source", src)
                    task_state.set_status(task_id, "failed", msg)
                    task_state.set_meta(task_id, "error",
                                        {"code": "TIER_SWITCH_FAILED",
                                         "category": "bridge",
                                         "label": "档位不支持",
                                         "hint": str(tier.get("err") or ""),
                                         "rule": "tier_switch"})
                except Exception:
                    pass
            return {"ok": False, "speak": msg, "code": "TIER_SWITCH_FAILED"}

    if task_state is not None:
        task_state.create_task(task_id, agent_resolved, raw_text, model_override)
        if size.get("note"):
            # 改派记录 / 超出实测范围的告警: 任务卡可追溯"为什么换了执行体/模型"
            try:
                task_state.set_meta(task_id, "size_gate", size["note"])
            except Exception:
                pass
        # effort(M-7): create_task 会覆盖 dispatch 受理时的登记, 补写
        if effort:
            try:
                task_state.set_meta(task_id, "effort", effort)
            except Exception:
                pass
        # 任务级产品档位: 记录用户要求的档位; 投递分支只有在回读验证通过后
        # 才会成功返回, 所以任务成功即代表这些档位已生效。
        _tiers_req = []
        if context_tier:
            _tiers_req.append({"kind": "context", "level": context_tier})
        if thinking_level:
            _tiers_req.append({"kind": "thinking", "level": thinking_level})
        if max_mode is not None:
            _tiers_req.append({"kind": "max", "on": bool(max_mode)})
        if _tiers_req:
            try:
                task_state.set_meta(task_id, "tiers", _tiers_req)
            except Exception:
                pass
        # 记忆携带(2026-12-14): 任务详情里能看到这单带了哪份 memory.md
        if memory_info:
            try:
                task_state.set_meta(task_id, "memory", {
                    "injected": True,
                    "chars": memory_info.get("chars") or 0,
                    "path": memory_info.get("path") or "",
                    "source": "memory.md",
                })
            except Exception:
                pass
        # 能力参数(2026-12-10): 附件/技能/模式同样会被 create_task 覆盖, 补写
        for _k, _v in (("attachments", attachments), ("skill", skill),
                       ("mode", mode)):
            if _v:
                try:
                    task_state.set_meta(task_id, _k, _v)
                except Exception:
                    pass
        # 来源入口入档(2026-12-05): 任务可追溯"从哪个入口来"
        try:
            task_state.set_meta(task_id, "source", src)
        except Exception:
            pass

    # ②·pre 执行前置判定(必经闸门, 2026-12-01 用户定则成文):
    #   先判执行体当前状态与任务归属, 再决定 继续接上/新会话/排队。
    pf = preflight(agent_resolved, task_id)
    _dbg("preflight %s[%s]: %s (%s)"
         % (task_id, agent_resolved, pf["action"], pf.get("reason", "")))
    try:
        if task_state is not None:
            task_state.set_meta(task_id, "preflight",
                                {"action": pf["action"],
                                 "reason": pf.get("reason", "")})
    except Exception:
        pass
    if pf["action"] == "reject":
        return {"ok": False,
                "speak": pf.get("reason") or "前置判定拒绝投递"}

    # (项目记忆已在建任务前注入, 见 ② 处的说明 —— 输入长度闸要量到注入后的文本)
    # new_session 决策 → WB 先开全新会话(不接在当前活动会话上)
    if pf["action"] == "deliver_new_session" and agent_resolved == "workbuddy":
        try:
            from cdp_driver import new_chat
            _with_desk(agent_resolved, task_id, new_chat)
        except Exception:
            pass
    # 运行态(2026-12-14): 从这里开始才算真正交给执行体, 之前都是受理/校验。
    # UI 依据 phase + events 显示过程, 不再把整个执行期都叫 "dispatching"。
    if task_state is not None:
        try:
            task_state.set_status(task_id, task_state.RUNNING)
            task_state.set_phase(task_id, "preparing", "准备执行体",
                                 agent_resolved)
        except Exception:
            pass
    result = _with_desk(
        agent_resolved, task_id,
        lambda: _deliver_impl(task_id, text, agent_resolved, model_override,
                              effort=effort, attachments=attachments,
                              skill=skill, mode=mode,
                              context_tier=context_tier,
                              thinking_level=thinking_level,
                              max_mode=max_mode))
    if not result.get("ok"):
        err = result.get("speak") or ""
        if any(m in err for m in _TRANSIENT) and \
                not any(p in err.lower() for p in _PERMANENT):
            _dbg("transient retry: %s" % err[:90])
            time.sleep(8)
            result = _with_desk(
                agent_resolved, task_id,
                lambda: _deliver_impl(task_id, text, agent_resolved,
                                      model_override, effort=effort,
                                      attachments=attachments, skill=skill,
                                      mode=mode,
                                      context_tier=context_tier,
                                      thinking_level=thinking_level,
                                      max_mode=max_mode))
    meta = _TASK_META.pop(task_id, {}) or {}
    # 会话柄先入档: 下面的分叉自动续答要走 follow_up(靠会话记录/标题定向)。
    _record_session(task_id, agent_resolved, text, result, t0, meta)
    final_status = "done" if result.get("ok") else "failed"
    fork_error = None
    # 上游排队/模型拥挤横幅不是任务结果(2026-12-14 Trae Kuka-T 实测: 返回
    # 「排队提醒 当前模型请求量较高，你目前排在 1852 位」被误判为 done)。
    if final_status == "done":
        _sp = (result.get("speak") or "").strip()
        if len(_sp) < 260 and ("排队提醒" in _sp and ("目前排在" in _sp or "请求量较高" in _sp)):
            final_status = "failed"
            result["ok"] = False
    # 控制面·分叉处置(2026-11-29; 2026-12-14 重写): 只有回复末尾**真的在等
    # 用户动作**才算分叉(旧逻辑对整段回复做关键词匹配, 会把已完成任务误挂成
    # awaiting_input 一挂 24h)。规则给得出安全答案的立即同会话续答 —— 此前
    # 这里只把任务标成"等你处理", 能自动答的问题也从没真正发出去。
    if final_status == "done":
        try:
            settle = _settle_fork(task_id, result.get("speak") or "", raw_text,
                                  agent_resolved, model=meta.get("model"))
            final_status = settle["status"]
            result["speak"] = settle["speak"]
            fork_error = settle.get("error")
        except Exception:
            pass
    if task_state is not None:
        # 用户控制态不被覆盖(2026-11-29 stop 竞态教训: 后台投递线程收尾
        # 会把 stop_task 刚写的 cancelled/paused 冲掉)
        try:
            cur = (task_state.get_task(task_id) or {}).get("status")
            if cur in ("cancelled", "paused"):
                _dbg("task %s keep user-state %s (skip %s)"
                     % (task_id, cur, final_status))
                return result
        except Exception:
            pass
        task_state.set_status(task_id, final_status, result.get("speak") or "")
        _notify_task_status(task_id, final_status, result.get("speak") or "")
        # 错误归位(2026-11-29 用户定则): 失败必须分类落账——任务挂 error 字段,
        # 执行体挂健康账本;控制台/SDK/onboard 从这两处读,不再有散落的报错文本
        if final_status == "failed" and not fork_error:
            try:
                import agent_errors
                err = agent_errors.classify(result.get("speak") or "")
                task_state.set_meta(task_id, "error", err)
                agent_errors.record_health(agent_resolved, False,
                                           result.get("speak") or "",
                                           source="deliver")
                if err.get("code") in ("SEND_FAIL", "PERMISSION"):
                    # 客户端弹了允许/权限、或发送被界面拦住: 控制台显式提醒
                    task_state.set_meta(task_id, "needs_action", {
                        "kind": "permission",
                        "reason": err.get("hint") or err.get("label") or "客户端需要你处理"})
                    _notify_needs_user(task_id, raw_text,
                                       err.get("hint") or err.get("label") or "")
            except Exception:
                pass
        if fork_error:
            try:
                task_state.set_meta(task_id, "error", fork_error)
            except Exception:
                pass
        # FR-C06: 新任务自动建链(链头=本任务)
        try:
            if not task_state.chain_of_task(task_id):
                task_state.create_chain(task_id,
                                        (text or "")[:60],
                                        task_id, agent_resolved)
        except Exception:
            pass
        # FR-C09: 注意力事件(done/failed/stalled 三类在此; needs_confirm 在确认闸)
        try:
            import agent_events
            if not agent_events._consumers:
                agent_events.register_defaults()
            agent_events.emit("task." + ("done" if result.get("ok") else "failed"),
                              task_id=task_id, agent=agent_resolved,
                              summary=(result.get("speak") or "")[:120])
        except Exception:
            pass
    # (会话柄/sessions 记录已在分叉处置前由 _record_session 写入)
    return result


# 并行执行体(每任务独立会话, 可并行多任务): 2026-12-01 实验 A/B/C 实证
_PARALLEL_AGENTS = ("workbuddy", "doubao", "doubaox")


def preflight(agent: str, task_id: str) -> dict:
    """执行前置判定(必经闸门, 2026-12-01 用户定则成文)。

    Agent 做任务前必须先判当前任务状态:
      ① 有没有别的任务在跑?  ② 是不是我要做的那个任务?
      ③ 用户手动活动(UI 信号自动感知, 不需要用户报告)
    判完才决定: 继续接上 / 新会话投递 / 排队 / 拒绝。

    返回 {action, reason, checks}:
      deliver            — 直接投递(执行体空闲)
      deliver_new_session— 开新会话投递(并行执行体忙于别的任务/用户活动)
      reject             — 拒投(非并行执行体忙于别人的任务)
    判定过程写入 checks(可审计)。
    """
    checks = []

    # ⓪ 用户手动活动感知(v2.8, 仅 WB —— UI 信号自动判, 不问用户):
    #   停止按钮可见 = 有回合在跑(用户手动任务!); 活动会话非桥柄 =
    #   用户手动会话。WB 支持并行 → 开新会话投递, 绝不打断用户回合。
    if agent == "workbuddy":
        try:
            import cdp_driver
            act = cdp_driver.activity_state()
            checks.append({"check": "user_activity", **{
                k: act.get(k) for k in
                ("stop_visible", "has_title", "is_bridge_session")}})
            if act.get("stop_visible"):
                checks.append({"check": "user_turn_running",
                               "decision": "new_session_no_interrupt"})
                return {"action": "deliver_new_session",
                        "reason": "检测到用户回合正在执行(停止按钮可见),"
                                  " 本任务开新会话并行投递, 不打断",
                        "checks": checks}
        except Exception:
            checks.append({"check": "user_activity", "error": "unavailable"})

    # ① 桥内状态: 该执行体是否在跑任务? 在跑谁?
    busy_task = _busy.get(agent)
    busy_status = None
    if busy_task and task_state is not None:
        busy_status = (task_state.get_task(busy_task) or {}).get("status")
    checks.append({"check": "bridge_busy", "task": busy_task,
                   "status": busy_status})

    if busy_task and busy_task != task_id \
            and busy_status in ("running", "dispatching", None):
        if agent in _PARALLEL_AGENTS:
            return {"action": "deliver_new_session",
                    "reason": "执行体正在跑 %s, 本任务开新会话并行投递"
                              % busy_task,
                    "checks": checks}
        return {"action": "reject",
                "reason": "执行器 %s 正在处理 %s, 本任务需排队稍后再试"
                          % (agent, busy_task),
                "checks": checks}

    # ② 会话归属(WB): 新任务默认新会话隔离 —— 不接在当前活动会话上
    # (用户可能正在会话里干活; new_chat 由调用方执行)。
    if agent == "workbuddy":
        checks.append({"check": "session_isolation",
                       "action": "new_chat_before_deliver"})

    return {"action": "deliver", "reason": "执行体空闲", "checks": checks}


def _pending_fork(task_id: str) -> dict:
    """任务上挂着的那条"待选择/待确认"(fork_pending 元数据)。"""
    try:
        if task_state is None:
            return {}
        return (task_state.get_task(task_id) or {}).get("fork_pending") or {}
    except Exception:
        return {}


def _note_user_decision(task_id: str, agent: str, text: str,
                        pending: dict | None = None) -> dict | None:
    """用户的这条跟进是在回答"待选择/待确认": 记账 + 学习(选择类)。

    决策账本(2026-12-14)里, 用户怎么处理一条待办是最有价值的信号 ——
    同一张选择卡下次自动照此选(见 decisions.learn)。pending 由调用方在
    发送**前**读出、发送成功后再传入: 发送失败的答复不计入, 避免重试重复学习。
    """
    try:
        pending = _pending_fork(task_id) if pending is None else (pending or {})
        if not pending:
            return None
        import decisions as _dc
        rec = _dc.note_user_answer(task_id, agent, pending, text)
        task_state.add_event(task_id, "fork", "你已处理", (text or "")[:120])
        return rec
    except Exception:
        return None


def follow_up(task_id: str, text: str, agent: str | None = None,
              settle: bool = True, _reentry: bool = False) -> dict:
    """Run-to-Done 跟进(v1.1.0):向既有任务会话续发,不新建会话。

    text 建议"继续完成剩余部分/加上 XX",前序产出仍在新执行器上下文里。
    返回 {ok, speak, turns};会话柄与回合数记录在该任务 sessions 记录上。
    settle(2026-12-14): 续发后执行体若又追问, 规则答得了的继续自动答。
    _reentry: 调用方已持有该执行体的忙标记(路由层自动续答), 不重复加锁。"""
    from cdp_driver import _dbg
    sess = None
    try:
        import agent_observability as obs
        sess = obs.session_detail(task_id)
    except Exception:
        pass
    if not sess:
        return {"ok": False, "speak": "找不到任务 %s 的会话记录" % task_id}
    # 入口级安全闸(2026-12-05): 跟进文本沿用原任务的入口策略
    # (语音任务的跟进仍按语音策略; 无人值守入口不能借 follow_up 绕闸)
    try:
        import task_executor as _te
        _src = (((task_state.get_task(task_id) or {}).get("source")
                 if task_state is not None else "") or "console")
        _v, _n = _te.entry_gate(text, _src)
    except Exception:
        _v, _n = "pass", ""
    if _v == "deny":
        return {"ok": False, "speak": "任务被安全闸拒绝:" + _n}
    tgt = agent or sess.get("agent")
    # 决策账本: 续发线程(控制台请求线程/续发 worker)不一定带任务上下文,
    # 这里显式标一次, 保证驱动层自动决策记到本任务。
    try:
        import agent_fork as _af_fu
        _af_fu.set_task_context(task_id, tgt)
    except Exception:
        pass
    reg = _registry().get(tgt) or {}
    if not reg.get("enabled"):
        return {"ok": False, "speak": f"执行器 {tgt} 未启用,无法跟进"}
    if not _reentry and _busy.get(tgt):
        return {"ok": False, "speak": f"执行器 {tgt} 正在处理上一条任务,请稍后再试"}
    # 守卫(v1.1.0 实测教训):只允许跟进该执行体**最新一单**——
    # WB 是连续会话,跟进文本会进它当前聊天;若它在做别的任务,
    # 指令就会插错会话(2026-11-27 误发"改三行"进 UI 任务会话的教训)。
    latest = None
    try:
        import agent_observability as obs_l
        for r in obs_l._read_all():
            if r.get("agent") == tgt:
                if not latest or r.get("ts", 0) >= latest.get("ts", 0):
                    latest = r
    except Exception:
        pass
    if latest and latest.get("task_id") != task_id:
        cur = latest.get("task_id")
        # v2.6 任务隔离(2026-12-01, 用户定则): 目标不符时**判会话归属**——
        # 最新任务已完结 → 本跟进自动降级为新任务(开新会话投递, 不死掉);
        # 最新任务在跑 → 不打断, 提示排队(原语义)。
        cur_status = None
        try:
            import task_state as _ts
            cur_status = (_ts.get_task(cur) or {}).get("status")
        except Exception:
            pass
        if cur_status in ("done", "failed", "cancelled"):
            _dbg("follow_up %s -> target %s finished(%s), "
                 "downgrade to new session task" % (task_id, cur, cur_status))
            r = deliver("fu-%s-%s" % (task_id[:18],
                                      time.strftime("%m%d-%H%M%S")),
                        text, agent=tgt)
            r["speak"] = ("原任务 %s 已完结(%s), 本跟进已转新任务执行。 "
                          % (cur, cur_status)) + (r.get("speak") or "")
            r["degraded"] = True
            r["new_task_id"] = "fu-%s-%s" % (task_id[:18],
                                             time.strftime("%m%d-%H%M%S"))
            return r
        return {"ok": False,
                "speak": f"执行器 {tgt} 正在执行 {cur}(非 {task_id}),"
                         f"本跟进已拒发以防插错会话; 请等 {cur} 完成后再试,"
                         f"或直接跟进 {cur}"}

    fu_text = "继续之前的任务:%s" % text if "继续" not in (text or "")[:6] else text    # FR-C07 context_pack(FR-C08 L1 回合记忆的注入形态):
    #   跨执行器接力(agent 显式且≠原执行器)→ full 全量摘要注入
    #   同执行器续发 → 不注入(GUI 会话自带上下文)
    # 2026-12-14 修正: 原执行器以任务的 active_agent 为准 —— sessions 记录可能
    # 混入换执行体前的旧记录, 会把同执行体跟进误判成接力(实测 CodeBuddy 被灌
    # 了 qwenwork 的摘要, 还带着对方的会话标题去定向, 三次发送全失败)。
    _task_now = {}
    try:
        _task_now = task_state.get_task(task_id) or {}
    except Exception:
        _task_now = {}
    orig_agent = (_task_now.get("active_agent") or _task_now.get("agent")
                  or sess.get("agent") or "")
    if agent and orig_agent and agent != orig_agent:
        try:
            import context_pack
            pack = context_pack.build(tgt, strategy="full")
            fu_text = context_pack.inject(pack, fu_text)
            _dbg("context_pack injected (%d chars) for relay %s→%s"
                 % (len(pack), orig_agent, tgt))
        except Exception as e:
            _dbg("context_pack skipped: %s" % str(e)[:90])
    # Run-to-Done(v1.1.0):WB 完成多步开发要 5-20 分钟,跟进轮询窗口给足
    fu_timeout = max(900.0, float(reg.get("timeout", 180)))
    # FR-C11: 原始任务文本传给驱动层——分叉自动应答(路径澄清)从中取答案
    orig_text = ""
    try:
        orig_text = (task_state.get_task(task_id) or {}).get("text", "")
    except Exception:
        pass
    # 路径显式化(2026-11-28 实测): 跟进用相对引用("core_test.txt")时 WB 会
    # 犹豫反问"建议换会话"而不执行。原任务里有绝对路径而跟进没提 → 自动附上。
    try:
        import re as _re
        if orig_text and not _re.search(r"[A-Za-z]:[\\/]", text or ""):
            paths = _re.findall(r"[A-Za-z]:[\\/][^\s,，;；\"']{4,}", orig_text)
            if paths:
                fu_text += "\n涉及路径:%s" % " ".join(dict.fromkeys(paths))
                _dbg("follow_up paths appended (%d)" % len(paths))
    except Exception:
        pass
    # FR-C05 会话柄: 跟进前按标题定向激活原会话+内容验证(实测盲发会
    # 落进 HOME 编辑器新开会话/落进遗留分叉会话,T05 两次教训)
    # 2026-12-14: 只认"这个执行体自己的"标题 —— 换过执行体后任务上留的旧
    # 标题属于上一个执行体, 拿去给新执行体定向会打开不存在的会话。
    resume_title = ""
    try:
        _sess_agent = (sess or {}).get("agent") or ""
        if _sess_agent and _sess_agent == tgt:
            resume_title = (sess or {}).get("title") or ""
        if not resume_title and orig_agent == tgt:
            resume_title = (task_state.get_task(task_id) or {}).get(
                "session_title", "") if orig_text else ""
    except Exception:
        pass
    # 输入长度闸(2026-12-13): 跟进文本同样受输入框上限约束(续发的文本里有前缀、
    # 有接力摘要、有路径补充, 都占输入框)。装不下就明确拒绝, 不截断后发送。
    try:
        _fit = model_catalog.fits(tgt, None, fu_text)
        if _fit["level"] == "block":
            return {"ok": False, "code": "INPUT_TOO_LONG",
                    "speak": "跟进没有发出:" + _size_deny_speak(tgt, None, _fit, fu_text)}
    except Exception:
        pass
    # 决策账本: 这条跟进若是在回答"待选择/待确认", 先把待办读出来; 发送
    # 成功后再记账(失败的答复不算一次用户决策)。
    _pending = _pending_fork(task_id) if settle else {}
    t0 = time.monotonic()
    _prev_status = None
    _desk_held = False
    if not _reentry:
        _busy[tgt] = True
    try:
        import desk_lock as _dl
        _dl.acquire(tgt, on_wait=lambda: _desk_wait_note(task_id, tgt))
        _desk_held = True
    except Exception:
        pass
    try:
        # 续发期间状态应为执行中(此前只改 phase, 任务卡在等待回复时仍显示已完成)
        _prev_status = (task_state.get_task(task_id) or {}).get("status")
        task_state.set_status(task_id, task_state.RUNNING)
    except Exception:
        pass
    _mark_waiting(task_id, tgt, "跟进")
    try:
        if reg.get("driver") == "cdp":
            from cdp_driver import deliver_and_collect
            reply = deliver_and_collect(fu_text,
                                        timeout=fu_timeout,
                                        follow_up=True,
                                        task_text=orig_text,
                                        resume_title=resume_title,
                                        resume_marker=(orig_text or "")[:16])
        elif reg.get("plugin"):
            import agent_plugin
            mod = agent_plugin.driver_module_name(reg)
            if mod:
                import importlib
                drv = importlib.import_module(mod)
            else:
                from cdp_generic_driver import get_driver
                drv = get_driver(reg)
            if hasattr(drv, "send_and_collect_follow_up"):
                reply = drv.send_and_collect_follow_up(
                    fu_text, timeout=float(reg.get("timeout", 180)))
            else:
                reply = drv.send_and_collect(fu_text,
                                             timeout=float(reg.get("timeout", 180)))
        elif reg.get("driver") == "qwenwork":
            # GUI 客户端: 续接 = 不新建任务, 在当前任务底部的输入框里续发
            from agent_adapter import get_adapter
            reply = get_adapter("qwenwork").send(
                fu_text, timeout=float(reg.get("timeout", 300)), follow_up=True)
        else:
            mod_name = {"trae": "trae_driver", "qoder": "qoder_driver",
                        "doubao": "doubao_driver",
                        "cb": "codebuddy_driver"}.get(reg.get("driver"))
            if not mod_name:
                return {"ok": False, "speak": f"执行器 {tgt} 暂不支持跟进"}
            import importlib as _il
            mod = _il.import_module(mod_name)
            if hasattr(mod, "send_and_collect_follow_up"):
                reply = mod.send_and_collect_follow_up(
                    fu_text, timeout=float(reg.get("timeout", 180)))
            else:  # 这些执行体天然同会话,直接续发
                reply = mod.send_and_collect(fu_text,
                                             timeout=float(reg.get("timeout", 180)))
        _dbg("follow_up %s -> ok (%d chars)" % (task_id, len(reply or "")))
        final_reply = reply
        try:
            import agent_observability as obs
            obs.append_turn(task_id, fu_text, reply,
                            time.monotonic() - t0, agent=tgt)
        except Exception:
            pass
        if _pending:
            _note_user_decision(task_id, tgt, text, _pending)
        try:
            if task_state is not None:
                task_state.append_turn(task_id, reply,
                                       time.monotonic() - t0)
                task_state.set_meta(task_id, "needs_action", None)
                task_state.set_meta(task_id, "fork_pending", None)
        except Exception:
            pass
        if settle:
            # 用户答复后执行体又追问: 规则答得了的继续自动答, 答不了再转人工
            try:
                st = _settle_fork(task_id, reply, orig_text, tgt)
                final_reply = st.get("speak") or reply
                if st.get("status") == "failed" and task_state is not None:
                    task_state.set_status(task_id, task_state.FAILED, final_reply)
                    if st.get("error"):
                        task_state.set_meta(task_id, "error", st["error"])
                elif st.get("status") == "done" and task_state is not None:
                    # 用户答复后执行体把事情做完了: 收尾成 done, 清掉过期的错误
                    # 标记 —— 否则这单会带着"缺少信息"永远挂在「需处理」里
                    # (2026-12-14 实测: 答复后仍显示需处理)。
                    task_state.set_meta(task_id, "error", None)
                    task_state.set_meta(task_id, "needs_user_notified", None)
                    task_state.set_status(task_id, task_state.DONE, final_reply)
            except Exception:
                final_reply = reply
        try:
            _fin = (task_state.get_task(task_id) or {}).get("status")
            if _fin in ("done", "failed", "awaiting_input"):
                _notify_task_status(task_id, _fin, final_reply)
        except Exception:
            pass
        return {"ok": True, "speak": final_reply}
    except Exception as e:
        # 发送失败: 把"执行中"还原成发送前的状态, 否则 worker 的瞬态重试
        # 会被卡住(它只扫 done/failed/awaiting, RUNNING 不在扫描范围)。
        try:
            cur = (task_state.get_task(task_id) or {}).get("status")
            if _prev_status and cur == task_state.RUNNING:
                task_state.set_status(task_id, _prev_status)
        except Exception:
            pass
        return {"ok": False, "speak": f"跟进失败:{e}"}
    finally:
        if _desk_held:
            try:
                import desk_lock as _dl2
                _dl2.release()
            except Exception:
                pass
        if not _reentry:
            _busy[tgt] = False


def agent_busy(agent: str) -> bool:
    """该执行体当前是否有回合在跑(控制面接力前预检用)。"""
    return bool(_busy.get(agent))


def _notify_task_status(task_id: str, status: str, reply: str = "") -> None:
    """任务走到用户可见的终态时, 给桌面壳托盘写一条通知(尽力而为)。"""
    if status not in ("done", "failed", "awaiting_input"):
        return
    if task_state is None:
        return
    # 测试/校准/冒烟任务的 id 不弹托盘(避免测试跑一遍弹一堆)
    if re.match(r"^(case-|calib-|sm-|size-|tier-|probe-|verify-|test|a6|tm-|m3-)",
                str(task_id or ""), re.I):
        return
    try:
        t = task_state.get_task(task_id) or {}
        title = (t.get("first_prompt") or t.get("text") or task_id or "")[:60]
        agent = t.get("active_agent") or t.get("agent") or ""
        label = {"done": "完成", "failed": "失败",
                 "awaiting_input": "需要你处理"}.get(status, status)
        msg = "%s · %s" % (agent or "执行体", title)
        if reply:
            msg += "：" + str(reply).replace("\n", " ")[:80]
        import tray_notify
        tray_notify.push(status, "BotCabin · 任务" + label, msg,
                         task_id=task_id, status=status)
    except Exception:
        pass


def handoff_task(task_id: str, agent: str, text: str) -> dict:
    """跨执行体接力(2026-12-14): 同一任务换一个执行体继续。

    与 follow_up 的区别: 目标执行体没有原会话, 必须把任务上下文显式带过去;
    调用方(m2_api.handoff)已经确认过「上下文外发」并且任务不在执行中。
    任务归属切到新执行体, agent_runs 保留历史归属。
    """
    from cdp_driver import _dbg
    if task_state is None:
        return {"ok": False, "speak": "任务状态不可用"}
    t = task_state.get_task(task_id) or {}
    if not t:
        return {"ok": False, "speak": "任务不存在: %s" % task_id}
    # 异步线程启动前状态可能已变(又来了一单/被用户继续), 这里再判一次
    if t.get("status") in (task_state.RUNNING, task_state.DISPATCHING,
                           task_state.QUEUED):
        return {"ok": False, "code": "TASK_RUNNING",
                "speak": "这一轮还在执行，等它结束后再接力"}
    reg = _registry().get(agent) or {}
    if not reg.get("enabled"):
        return {"ok": False, "speak": "执行器 %s 未启用, 无法接力" % agent}
    old_agent = t.get("active_agent") or t.get("agent") or ""
    # 入口级安全闸沿用原任务 source(远程/语音/无人值守入口不能借接力绕闸)
    try:
        import task_executor as _te
        _v, _n = _te.entry_gate(text or "继续完成任务", t.get("source") or "console")
    except Exception:
        _v, _n = "pass", ""
    if _v == "deny":
        return {"ok": False, "speak": "任务被安全闸拒绝:" + _n}
    # 上下文: 原任务 + 上一轮回复 + 当时在等的问题/选项 + 本次指令
    parts = []
    orig = (t.get("text") or t.get("first_prompt") or "").strip()
    if orig:
        parts.append("原任务（由 %s 执行）：%s" % (old_agent or "上一个执行体", orig))
    last = (t.get("last_reply") or "").strip()
    if last:
        parts.append("上一轮回复：%s" % last[:1200])
    pending = t.get("fork_pending") or {}
    if isinstance(pending, dict) and pending.get("question"):
        parts.append("上一轮执行体在等用户回答：%s" % pending.get("question"))
        opts = [str(o) for o in (pending.get("options") or [])][:6]
        if opts:
            parts.append("当时的可选项：%s" % " / ".join(opts))
    parts.append("现在由 %s 接力继续，请接着做，不要从头重来。\n%s"
                 % (agent, text or "继续完成剩余部分。"))
    prompt = "\n\n".join(parts)
    # 目标执行体输入长度闸
    try:
        fits = model_catalog.fits(agent, None, prompt)
        if fits.get("level") == "block":
            return {"ok": False, "code": "INPUT_TOO_LONG",
                    "speak": "接力没有发出:" + _size_deny_speak(agent, None, fits, prompt)}
    except Exception:
        pass
    if _busy.get(agent):
        return {"ok": False, "code": "BUSY",
                "speak": "执行器 %s 正在处理上一条任务, 请稍后再接力" % agent}
    _busy[agent] = True
    _desk_held = False
    try:
        import desk_lock as _dl
        _dl.acquire(agent, on_wait=lambda: _desk_wait_note(task_id, agent))
        _desk_held = True
    except Exception:
        pass
    t0 = time.monotonic()
    try:
        task_state.append_agent_run(task_id, agent, handoff_from=old_agent)
        task_state.add_event(task_id, "handoff", "换执行体接力",
                             "%s → %s" % (old_agent or "?", agent))
        for _k in ("error", "needs_action", "needs_user_notified", "fork_pending"):
            try:
                task_state.set_meta(task_id, _k, None)
            except Exception:
                pass
        # 旧会话标题属于上一个执行体, 不能留给新执行体定向
        try:
            task_state.set_meta(task_id, "session_title", None)
        except Exception:
            pass
        try:
            task_state.set_status(task_id, task_state.RUNNING)
        except Exception:
            pass
        _mark_waiting(task_id, agent, "接力")
        from agent_adapter import get_adapter
        ad = get_adapter(agent)
        reply = ad.send(prompt, timeout=float(reg.get("timeout", 300)))
        seconds = time.monotonic() - t0
        _record_session(task_id, agent, prompt,
                        {"ok": True, "speak": reply}, t0, {})
        try:
            import agent_observability as obs
            obs.append_turn(task_id, prompt, reply, seconds, agent=agent)
        except Exception:
            pass
        task_state.append_turn(task_id, reply, seconds)
        _dbg("handoff %s -> %s done in %.1fs" % (task_id, agent, seconds))
        # 新执行体若又追问, 规则答得了的继续自动答一轮
        try:
            st = _settle_fork(task_id, reply, prompt, agent, rounds=1)
            final_reply = st.get("speak") or reply
            if st.get("status") == "done":
                task_state.set_meta(task_id, "error", None)
                task_state.set_status(task_id, task_state.DONE, final_reply)
            elif st.get("status") == "failed" and st.get("error"):
                task_state.set_meta(task_id, "error", st["error"])
        except Exception:
            final_reply = reply
        try:
            _fin = (task_state.get_task(task_id) or {}).get("status")
            if _fin in ("done", "failed", "awaiting_input"):
                _notify_task_status(task_id, _fin, final_reply)
        except Exception:
            pass
        return {"ok": True, "speak": final_reply, "agent": agent,
                "status": (task_state.get_task(task_id) or {}).get("status")}
    except Exception as e:
        msg = "接力失败:%s" % str(e)[:300]
        try:
            task_state.set_status(task_id, task_state.FAILED, msg)
        except Exception:
            pass
        return {"ok": False, "speak": msg}
    finally:
        if _desk_held:
            try:
                import desk_lock as _dl2
                _dl2.release()
            except Exception:
                pass
        _busy[agent] = False


class FollowUpWorker(threading.Thread):
    """FR-C03 队列续发 worker(v1.1.0,SRS DETAIL-A 规格)。

    30s 周期扫描 awaiting_input 且有排队跟进的任务,自动同会话续发。
    在 relay 守护进程内启动(daemon 线程);失败分流:
      瞬态 → 回队首(内存计数≤3, 超限标 failed+通知)
      执行体忙 → 保持队列下轮再试
      永久(额度/订阅) → 清队列 + failed + 通知
    完成/失败均走 FEEDBACK(F02 toast;F01 TTS v1.3)。"""

    def __init__(self, interval: float = 30.0):
        super().__init__(daemon=True, name="follow-up-worker")
        self.interval = interval
        self._stop = threading.Event()
        self._retries: dict[str, int] = {}  # task_id → 连续瞬态失败次数

    def stop(self) -> None:
        self._stop.set()

    def run(self) -> None:
        # 首轮先等一个 interval(2026-11-29 竞态教训: 立即执行的 cycle 会在
        # 调用方 pause_task 落盘前抢跑,把刚入队的跟进按失败清掉)
        while not self._stop.is_set():
            if self._stop.wait(0.5 if _fu_wake.is_set() else self.interval):
                break
            _fu_wake.clear()
            try:
                self._cycle()
            except Exception as e:
                _dbg("follow-up worker cycle error: %s" % str(e)[:120])

    def _cycle(self) -> None:
        if task_state is None:
            return
        for t in task_state.tasks_with_pending_follow_ups():
            tid = t.get("task_id")
            agent = t.get("active_agent") or t.get("agent")
            if not tid or not agent or _busy.get(agent):
                continue
            # 暂停态(控制面 pause_task): 冻结续发,直到 resume_task
            if t.get("status") == "paused":
                continue
            # 执行中的任务等它本轮结束(队列保留, 下一轮扫描再发)
            if t.get("status") in ("queued", "dispatching", "running"):
                continue
            # 守卫一致:只续发执行体最新一单(非最新=插错会话风险)
            latest = task_state.latest_task_for_agent(agent)
            if not latest or latest.get("task_id") != tid:
                continue
            self._continue_one(tid, agent)

    def _continue_one(self, task_id: str, agent: str) -> None:
        from cdp_driver import _dbg
        text = task_state.pop_follow_up(task_id)
        if not text:
            return
        t0 = time.monotonic()
        result = follow_up(task_id, text, agent=agent)
        if result.get("ok"):
            self._retries.pop(task_id, None)
            if result.get("degraded"):
                try:
                    task_state.add_event(task_id, "continue", "已转新任务继续",
                                         result.get("new_task_id") or "")
                except Exception:
                    pass
            _dbg("worker: follow-up delivered for %s" % task_id)
            try:
                import telemetry
                telemetry.notify("BotCabin · 跟进完成",
                                 (result.get("speak") or "")[:80])
            except Exception:
                pass
            return

        speak = result.get("speak") or ""
        if "正在处理上一条任务" in speak or "正在处理" in speak:
            task_state.requeue_front(task_id, text)  # 忙,保持队首下轮再试
            _dbg("worker: %s busy, requeued" % agent)
            return
        if any(m in speak for m in _TRANSIENT) and \
                not any(p in speak.lower() for p in _PERMANENT):
            n = self._retries.get(task_id, 0) + 1
            self._retries[task_id] = n
            if n <= 3:
                task_state.requeue_front(task_id, text)
                _dbg("worker: transient, requeued (%d/3)" % n)
                return
            speak = f"跟进连续失败 {n} 次:{speak}"
        # 永久失败/重试超限:清队列 + 标 failed + 通知
        # 用户控制态不被覆盖(stop/pause 刚写的 cancelled/paused 优先)
        try:
            cur = (task_state.get_task(task_id) or {}).get("status")
            if cur in ("cancelled", "paused"):
                _dbg("worker: %s user-state %s, skip fail-mark" % (task_id, cur))
                return
        except Exception:
            pass
        task_state.set_status(task_id, task_state.FAILED, speak)
        task_state.pop_follow_up(task_id) if task_state.has_queued_follow_up(task_id) else None
        while task_state.has_queued_follow_up(task_id):
            task_state.pop_follow_up(task_id)
        self._retries.pop(task_id, None)
        _dbg("worker: follow-up FAILED for %s: %s" % (task_id, speak[:90]))
        try:
            import telemetry
            telemetry.notify("BotCabin · 跟进失败", speak[:80])
        except Exception:
            pass


def start_follow_up_worker(interval: float = 30.0) -> FollowUpWorker:
    """启动队列续发 worker(relay 守护进程调用;幂等)。"""
    global _fu_worker
    if _fu_worker and _fu_worker.is_alive():
        return _fu_worker
    _fu_worker = FollowUpWorker(interval)
    _fu_worker.start()
    _dbg("follow-up worker started (interval=%ss)" % interval)
    return _fu_worker


# ---------- 控制面(2026-11-29): stop / pause / resume ----------
# 用户验收点: 对执行体的控制=发任务/停/暂停/继续/自动应答/状态反馈 全部可用。

def pause_task(task_id: str) -> dict:
    """暂停: 状态置 paused,FollowUpWorker 跳过,队列里的跟进不再自动续发。"""
    t = task_state.set_status(task_id, "paused")
    if not t:
        return {"ok": False, "speak": "找不到任务 %s" % task_id}
    _dbg("task %s paused" % task_id)
    return {"ok": True, "speak": "任务 %s 已暂停(跟进队列冻结)" % task_id}


def resume_task(task_id: str) -> dict:
    """继续: paused → awaiting_input,队列跟进恢复自动续发。"""
    t = task_state.get_task(task_id)
    if not t:
        return {"ok": False, "speak": "找不到任务 %s" % task_id}
    if t.get("status") != "paused":
        return {"ok": False, "speak": "任务 %s 不在暂停态(%s)"
                                        % (task_id, t.get("status"))}
    task_state.set_status(task_id, task_state.AWAITING_INPUT)
    _dbg("task %s resumed" % task_id)
    return {"ok": True, "speak": "任务 %s 已继续" % task_id}


def stop_task(task_id: str) -> dict:
    """停止: 点执行体 UI 的「停止」按钮终止当前回合,任务置 cancelled。

    WB 多任务并行模型下这只停"当前活动回合"——若执行体同时跑多个任务,
    以执行体当前会话为准(如实反馈,不假装精确)。
    """
    t = task_state.get_task(task_id)
    if not t:
        return {"ok": False, "speak": "找不到任务 %s" % task_id}
    agent = t.get("agent") or "workbuddy"
    reg = _registry().get(agent) or {}
    clicked = False
    try:
        if agent == "workbuddy" or reg.get("driver") == "cdp":
            from cdp_driver import stop_wb
            clicked = bool(stop_wb())
        elif reg.get("driver") in ("trae", "qoder", "doubao", "cb"):
            import importlib
            mod = {"trae": "trae_driver", "qoder": "qoder_driver",
                   "doubao": "doubao_driver",
                   "cb": "codebuddy_driver"}[reg["driver"]]
            drv = importlib.import_module(mod)
            if hasattr(drv, "stop"):
                clicked = bool(drv.stop())
    except Exception as e:
        _dbg("stop_task driver error: %s" % str(e)[:120])
    task_state.set_status(task_id, "cancelled",
                          "用户执行了停止(执行体按钮%s)"
                          % ("已点击" if clicked else "未找到,仅标记取消"))
    _dbg("task %s stopped (driver stop=%s)" % (task_id, clicked))
    return {"ok": True,
            "speak": "任务 %s 已停止(%s)" % (task_id,
                                            "已点执行体停止按钮" if clicked
                                            else "执行体无运行回合,仅标记取消")}


_FORK_ROUNDS = 3  # 单次投递内分叉自动应答轮数上限(与 WB 版一致)
_DONE_HINTS_FORK = ("已完成", "已经完成", "已创建", "已修改", "已删除", "已写入",
                    "已追加", "已保存", "任务完成", "已生成", "已提取", "已更新")


def _fork_loop_generic(send_fn, reply: str, task_text: str, timeout: float,
                       label: str = "") -> str:
    """FR-C11 通用分叉桥(router 层,所有执行器共用)。

    send_fn(text, timeout) 是执行器的原路续发入口(同会话语义)。
    循环: detect → auto_respond → 续发 → 再收集;≤ _FORK_ROUNDS 轮。
    完成语防护(礼貌收尾≠提问)/无答案转人工,与 WB 版 _handle_forks 同语义;
    结果回写案例库(FR-C11-L 学习闭环)。
    """
    import agent_fork as _af
    last_key = None    # 上一轮答过的(类型, 问句, 答案): 原样再问就不再重复灌
    for rnd in range(1, _FORK_ROUNDS + 1):
        fork = _af.detect(reply)
        if fork["state"] in ("normal", "awaiting_input"):
            return reply
        if any(h in reply for h in _DONE_HINTS_FORK):
            return reply
        auto = _af.auto_respond(fork, task_text=task_text)
        if not auto:
            _dbg("fork[%s] detected but no auto-answer, needs human"
                 % fork["state"])
            return reply
        key = (fork.get("state"), fork.get("question"), auto)
        if key == last_key:
            # 同一个问题、同一条答案, 执行体没接受(2026-12-14 实测: 连灌 3 轮
            # 同一句话, 只是浪费额度并把执行体问烦) —— 停下交给用户。
            _dbg("fork[%s] same question after same answer, needs human"
                 % fork["state"])
            return reply
        last_key = key
        _dbg("fork[%s] round %d -> auto-respond: %s"
             % (fork["state"], rnd, auto[:60]))
        try:
            reply2 = send_fn(auto, timeout=min(timeout, 180.0))
        except Exception as e:
            _dbg("fork auto-respond send failed: %s" % str(e)[:120])
            _af.record_case(reply, fork.get("state"), auto, "unhandled",
                            source=label or "router")
            return reply
        if not reply2:
            _af.record_case(reply, fork.get("state"), auto, "answered",
                            source=label or "router")
            return reply
        outcome = "re_asked" if reply2 == reply else (
            "resolved" if _af.detect(reply2)["state"]
            in ("normal", "awaiting_input") else "answered")
        _af.record_case(reply, fork.get("state"), auto, outcome,
                        source=label or "router")
        reply = reply2
    return reply


def doubao_plan(prompt: str, timeout: float = 120) -> str:
    """LLM 规划器(2026-12-05, 供 douyin_cli 的复杂意图翻译用)。

    用户指出的架构缺口: dy CLI 是确定性工具无模型, 复杂意图需要 agent 规划。
    这里用豆包(GUI)做一次性命令规划 —— 轻模型(Lite 免费档)、低推理,
    只输出命令 JSON。失败返回空串(调用方回退规则层)。
    """
    try:
        from doubao_driver import send_and_collect, select_model
        try:
            select_model("豆包 2.1 Lite")
        except Exception:
            pass  # 保持当前档也能规划
        return send_and_collect(prompt, timeout=timeout) or ""
    except Exception as e:
        _dbg("doubao_plan failed: %s" % str(e)[:100])
        return ""


def _deliver_impl(task_id: str, text: str, agent: str | None = None,
                  model_override: str | None = None,
                  effort: str | None = None,
                  attachments: list[str] | None = None,
                  skill: str | None = None,
                  mode: str | None = None,
                  context_tier: str | None = None,
                  thinking_level: str | None = None,
                  max_mode: bool | None = None) -> dict:
    """把任务投递给指定(或点名)执行体,阻塞至完成,返回 {"speak": 结论}。

    线程模型:每个执行体单并发(锁保证);由调用方(relay 的任务线程)决定
    在自己线程里同步等待,不阻塞隧道主循环。
    effort(M-7): 推理强度,尽力而为 —— 豆包真档位切换,Qoder 映射档位,
    其他执行体静默跳过。
    """
    t_start = time.monotonic()
    _tel_agent = None
    _tel_complexity = _estimate_complexity(text)
    _tel_model = None
    _tel_ok = False
    agent = (agent or "").strip() or _infer_agent(text)
    # 决策账本(2026-12-14): 标记本线程在跑哪一单, 驱动层的分叉自动决策
    # (CDP 循环/通用分叉桥)据此记到正确的任务上。
    try:
        import agent_fork as _af_ctx
        _af_ctx.set_task_context(task_id, agent, model_override)
    except Exception:
        pass
    _tel_agent = agent
    # effort(M-7) → 复杂度覆盖: low/simple·medium/high+/complex,
    # 全 agent 通用(registry tiers / WB 内置档 / doubao 链都按此三档组织)
    eff_complex = _effort_complexity(effort)
    reg = _registry().get(agent)
    if not reg or not reg.get("enabled"):
        _record_telemetry(task_id, agent, _tel_complexity, _tel_model, False,
                          time.monotonic() - t_start)
        return {"ok": False, "speak": f"执行器 {agent} 未注册或未启用"}
    # M-10 复核(2026-12-05): effort 仅对明确支持的执行体生效(WB 三档/
    # Qoder 档位/豆包五档)。默认如实记"未应用", 各分支真正切换成功才改写
    # 为 True —— 不让台账出现"要求了高档位就已应用"的假象。
    if effort:
        try:
            task_state.set_meta(task_id, "effort_applied", False)
        except Exception:
            pass

    with _lock:
        if _busy.get(agent):
            # v2.6 并行解锁(A11+preflight): 并行执行体(WB/doubao)每任务
            # 独立会话可并行 —— preflight 已判会话归属, 此处不拒绝;
            # 串行执行体保持单并发拒绝。
            if agent not in _PARALLEL_AGENTS:
                _record_telemetry(task_id, agent, _tel_complexity, _tel_model,
                                  False, time.monotonic() - t_start)
                return {"ok": False,
                        "speak": f"执行器 {agent} 正在处理上一条任务,请稍后再试"}
        _busy[agent] = agent if agent in _PARALLEL_AGENTS else True
    try:
        # 标准化能力路径(2026-12-10): 附件/技能/模式由 agent_adapter 统一编排。
        # 仅在新参数出现时走这里; 纯文本+模型+档位仍走原有驱动分支, 避免回归。
        if attachments or skill or mode:
            from agent_adapter import get_adapter
            try:
                ad = get_adapter(agent)
                _mark_waiting(task_id, agent, model_override)
                reply = ad.send(
                    text, model=model_override, effort=effort,
                    attachments=attachments, skill=skill, mode=mode,
                    timeout=float(reg.get("timeout", 180)),
                    tiers={"context_tier": context_tier,
                           "thinking_level": thinking_level,
                           "max_mode": max_mode})
                _tel_ok = True
                _tel_model = model_override or "(capability)"
                _set_task_model(task_id, _tel_model)
                return {"ok": True, "speak": reply}
            except Exception as e:
                return {"ok": False, "speak": f"执行失败:{e}"}
        if reg.get("driver") == "cdp":
            from cdp_driver import deliver_and_collect
            # 瞬态重试(v1.0.3):界面未就绪/发送竞态是间歇性的,等 10 秒重试一次;
            # 实测同一任务第二轮即成。非瞬态错误(未找到 exe 等)直接如实返回。
            transient = ("发送未生效", "请先打开", "首次启动", "聊天面板")
            last_err = ""
            has_tiers = bool(context_tier or thinking_level
                             or max_mode is not None)
            for attempt in range(1, 3):
                try:
                    # 消耗策略(v2.4): model_override(协助开发钉档)优先,
                    # 否则按任务复杂度自动选档,模型切换在新会话内、输入前执行。
                    # M-7: effort 显式覆盖复杂度(low→轻档/high+→强档)。
                    # M-10(2026-12-05 实测): WB 模型下拉前三项是**原生推理档位**
                    # 快速0.15x/均衡0.50x/极致1.00x —— effort 直接映射档位;
                    # 指定了具体模型(model_override)则模型优先(档位与模型互斥)。
                    if has_tiers:
                        # 任务级档位: 必须在**新会话 + 选模型之后**应用。
                        # 之前的顺序是先切档再投递, 而投递内部会新建会话,
                        # 产品会把模型/档位重置, 用户以为用了 960K 实际回默认。
                        from cdp_driver import new_chat as _wb_new_chat
                        model_pref = model_override or pick_model(
                            text, agent, complexity=eff_complex)
                        if not _wb_new_chat():
                            return {"ok": False,
                                    "speak": "执行失败:无法进入全新会话,拒绝投递"}
                        if model_pref:
                            from cdp_driver import select_model as _wb_select
                            _wb_select(model_pref)
                        _tier = _apply_tiers(agent, model_pref, context_tier,
                                             thinking_level, max_mode)
                        if not _tier.get("ok"):
                            return {"ok": False,
                                    "speak": "执行失败:产品档位没切过去 —— "
                                             + str(_tier.get("err") or "")}
                        _tel_model = model_pref
                        _set_task_model(task_id, model_pref)
                        _mark_waiting(task_id, agent, model_pref)
                        reply = deliver_and_collect(
                            text, timeout=float(reg.get("timeout", 180)),
                            model_pref=None, skip_new_task=True)
                    else:
                        if model_override:
                            model_pref = model_override
                        elif effort and agent == "workbuddy":
                            _WB_EFFORT = {"low": "快速0.15x", "medium": "均衡0.50x",
                                          "high": "极致1.00x", "ultra": "极致1.00x",
                                          "max": "极致1.00x"}
                            model_pref = _WB_EFFORT.get(effort)
                            if model_pref:
                                task_state.set_meta(task_id, "effort_applied", True)
                            if not model_pref:
                                model_pref = pick_model(text, agent,
                                                        complexity=eff_complex)
                        else:
                            model_pref = pick_model(text, agent,
                                                    complexity=eff_complex)
                        _tel_model = model_pref
                        _set_task_model(task_id, model_pref)
                        _mark_waiting(task_id, agent, model_pref)
                        reply = deliver_and_collect(
                            text, timeout=float(reg.get("timeout", 180)),
                            model_pref=model_pref,
                            strict_model=bool(model_override))
                    _tel_ok = True
                    # FR-C05 会话柄: 记下刚工作的会话标题,跟进期定向用
                    try:
                        import task_state as _ts
                        from cdp_driver import last_session_title
                        if last_session_title():
                            _ts.set_meta(task_id, "session_title",
                                         last_session_title())
                    except Exception:
                        pass
                    return {"ok": True, "speak": reply}
                except Exception as e:
                    last_err = str(e)
                    if attempt < 2 and any(m in last_err for m in transient):
                        time.sleep(10)
                        continue
                    return {"ok": False, "speak": f"执行失败:{last_err}"}
            return {"ok": False, "speak": f"执行失败:{last_err}"}
        if reg.get("driver") == "trae":
            # Trae 本体驱动(v1.1):CDP 9225,聊天主文档直接驱动
            from trae_driver import send_and_collect, select_model, current_model
            try:
                model_pref = model_override or pick_model(
                    text, agent, complexity=eff_complex)
                _tel_model = model_pref
                _set_task_model(task_id, model_pref)
                if model_pref:
                    try:
                        select_model(model_pref)
                    except Exception as e:
                        # M-10 复核(2026-12-05): 切换失败不能再让台账停留在
                        # "意图模型" —— 回读芯片, 如实记录实际生效档。
                        _dbg("trae model keep-current: %s" % str(e)[:90])
                        try:
                            actual = current_model()
                        except Exception:
                            actual = ""
                        _tel_model = actual or "keep-current"
                        _set_task_model(task_id, _tel_model)
                # 切模型可能重置档位: 选完模型后再切一次并回读验证
                if context_tier or thinking_level or max_mode is not None:
                    _tier = _apply_tiers(agent, model_pref, context_tier,
                                         thinking_level, max_mode)
                    if not _tier.get("ok"):
                        return {"ok": False,
                                "speak": "执行失败:产品档位没切过去 —— "
                                         + str(_tier.get("err") or "")}
                _mark_waiting(task_id, agent, model_pref)
                reply = send_and_collect(text, timeout=float(reg.get("timeout", 180)))
                _tel_ok = True
                reply = _fork_loop_generic(send_and_collect, reply, text,
                                           float(reg.get("timeout", 180)),
                                           label=agent)
                return {"ok": True, "speak": reply}
            except Exception as e:
                return {"ok": False, "speak": f"执行失败:{e}"}
        if reg.get("driver") == "douyin_cli":
            # 抖音 CLI(2026-12-05): 命令式工具 —— 桥做"自然语言→dy 子命令"
            # 翻译(热点/搜索/数据/下载/发布), JSON 结果转人读结论
            import douyin_cli
            try:
                reply = douyin_cli.dispatch_text(
                    text, timeout=float(reg.get("timeout", 120)))
                _tel_ok = True
                _tel_model = "dy"
                return {"ok": True, "speak": reply}
            except Exception as e:
                return {"ok": False, "speak": f"抖音操作失败:{e}"}
        if reg.get("driver") == "cli":
            import cli_driver
            try:
                reply = cli_driver.send_and_collect(
                    text, timeout=float(reg.get("timeout", 300)),
                    effort=effort, model=model_override)
                _tel_ok = True
                _tel_model = model_override or ("auto(effort=%s)" % effort
                                                if effort else "auto")
                _set_task_model(task_id, _tel_model)
                reply = _fork_loop_generic(
                    lambda t, to: cli_driver.send_and_collect(
                        t, timeout=to, effort=effort, model=model_override),
                    reply, text, float(reg.get("timeout", 300)), label=agent)
                return {"ok": True, "speak": reply}
            except Exception as e:
                return {"ok": False, "speak": f"执行失败:{e}"}
        if reg.get("driver") == "qoder":
            # Qoder 本体驱动(v1.1.1):CDP 9226,订阅 Credits 内无按次计费;
            # 工作区由 Qoder 自管(落 Documents\Qoder\<日期>\<hash>),适合描述性任务
            # M-7: 档位即强度(经济/快速/极致)——effort 直接映射档位名
            from qoder_driver import send_and_collect, select_model
            try:
                _QODER_EFFORT = {"low": "经济", "medium": "快速", "high": "极致"}
                if model_override:
                    model_pref = model_override
                elif effort and effort in _QODER_EFFORT:
                    model_pref = _QODER_EFFORT[effort]
                    task_state.set_meta(task_id, "effort_applied", True)
                else:
                    model_pref = pick_model(text, agent,
                                            complexity=eff_complex)
                _tel_model = model_pref
                _set_task_model(task_id, model_pref)
                if model_pref:
                    try:
                        select_model(model_pref)
                    except Exception as e:
                        _dbg("qoder model keep-current: %s" % str(e)[:90])
                reply = send_and_collect(text, timeout=float(reg.get("timeout", 180)))
                _tel_ok = True
                reply = _fork_loop_generic(send_and_collect, reply, text,
                                           float(reg.get("timeout", 180)),
                                           label=agent)
                return {"ok": True, "speak": reply}
            except Exception as e:
                return {"ok": False, "speak": f"执行失败:{e}"}
        if reg.get("driver") == "doubao":
            # 豆包桌面版驱动(v1.2,2026-11-25):CDP 9227 + 真鼠标模型切换
            # (React 校验 isTrusted,合成事件无效;档位链 simple=Lite 免费,
            #  medium=DS Flash 0.01x,complex=Qwen 4 Max→Kimi→DS Flash 兜底;
            #  需订阅的档位自动落到链内下一个可用档)
            # M-7(2026-12-05): effort 真档位 —— 面板「推理强度」二级菜单
            # 低/中/高/极高/最高;失败不阻断投递(尽力而为)。
            from doubao_driver import (select_model_chain, select_model,
                                       send_and_collect, select_effort,
                                       new_chat as _doubao_new_chat)
            try:
                # 新任务先开新对话(2026-12-12): 此前所有任务都接在同一个对话里,
                # 上下文越滚越大; 新对话也不会沿用上一轮的模型芯片, 所以先新建、
                # 再选模型。续接同一对话走 follow_up。
                try:
                    _doubao_new_chat()
                except Exception as _e:
                    _dbg("doubao new_chat skipped: %s" % str(_e)[:60])
                if model_override:
                    select_model(model_override)
                    _tel_model = model_override
                    _set_task_model(task_id, model_override)
                else:
                    # M-7: effort 覆盖复杂度 → 档位链(low→Lite 链, high→强模型链)
                    _tel_model = select_model_chain(
                        text, eff_complex or _tel_complexity)
                    _set_task_model(task_id, _tel_model)
                if effort:
                    try:
                        import model_catalog as _mc
                        eff = _mc.resolve_effort("doubao", _tel_model, effort) or effort
                        r_eff = select_effort(eff)
                        _dbg("doubao effort -> %s (%s)" % (eff, r_eff))
                        task_state.set_meta(task_id, "effort_applied", True)
                    except Exception as e:
                        _dbg("doubao effort skip %s: %s" % (effort, str(e)[:80]))
                # 新对话会重置模型侧的档位: 选完模型后再切一次并回读验证
                if context_tier or thinking_level or max_mode is not None:
                    _tier = _apply_tiers(agent, model_override or _tel_model,
                                         context_tier, thinking_level, max_mode)
                    if not _tier.get("ok"):
                        return {"ok": False,
                                "speak": "执行失败:产品档位没切过去 —— "
                                         + str(_tier.get("err") or "")}
                _mark_waiting(task_id, agent, model_override or _tel_model)
                reply = send_and_collect(text, timeout=float(reg.get("timeout", 180)))
                _tel_ok = True
                reply = _fork_loop_generic(send_and_collect, reply, text,
                                           float(reg.get("timeout", 180)),
                                           label=agent)
                return {"ok": True, "speak": reply}
            except Exception as e:
                return {"ok": False, "speak": f"执行失败:{e}"}
        if reg.get("driver") == "qwenwork":
            # QwenWork 自带 qoderclicn CLI：无头 -p，不依赖 GUI/CDP
            try:
                from agent_adapter import get_adapter
                ad = get_adapter("qwenwork")
                _mark_waiting(task_id, agent, model_override)
                reply = ad.send(text, model=model_override, effort=effort,
                                timeout=float(reg.get("timeout", 300)))
                reply = _fork_loop_generic(
                    lambda t, timeout: ad.send(
                        t, timeout=timeout, follow_up=True),
                    reply, text, float(reg.get("timeout", 300)),
                    label="qwenwork")
                _tel_ok = True
                _tel_model = model_override or "auto"
                _set_task_model(task_id, _tel_model)
                return {"ok": True, "speak": reply}
            except Exception as e:
                return {"ok": False, "speak": f"执行失败:{e}"}
        if reg.get("driver") == "cb":
            from codebuddy_driver import (send_and_collect, select_model,
                                          new_chat as _cb_new_chat)
            try:
                # 新任务从空对话开始(2026-12-12): 此前所有任务都接在同一个对话
                # 后面, 单轮上下文涨到 10 万 tokens; 续接同一对话走 follow_up。
                # 模型在进了新对话之后再切。
                _cb_new_chat()
                model_pref = model_override or pick_model(
                    text, agent, complexity=eff_complex) \
                    or reg.get("model_prefix") or "Hy4Free"
                _tel_model = model_pref
                _set_task_model(task_id, model_pref)
                try:
                    sel = select_model(model_pref)
                    # 用户显式点名模型: 未回读验证(且不是“已经是该模型”)就不发
                    if model_override and not (
                            str(sel).startswith("verified:")
                            or str(sel).startswith("already:")):
                        raise RuntimeError(
                            "CodeBuddy 模型切换未验证(%s), 已拒绝投递" % str(sel)[:120])
                except Exception as e:
                    if model_override:
                        raise
                    _dbg("cb model keep-current: %s" % str(e)[:90])
                # 新会话会重置产品档位: 选完模型后再切一次并回读验证
                if context_tier or thinking_level or max_mode is not None:
                    _tier = _apply_tiers(agent, model_pref, context_tier,
                                         thinking_level, max_mode)
                    if not _tier.get("ok"):
                        return {"ok": False,
                                "speak": "执行失败:产品档位没切过去 —— "
                                         + str(_tier.get("err") or "")}
                _mark_waiting(task_id, agent, model_pref)
                reply = send_and_collect(text, timeout=float(reg.get("timeout", 180)))
                _tel_ok = True
                reply = _fork_loop_generic(send_and_collect, reply, text,
                                           float(reg.get("timeout", 180)),
                                           label=agent)
                return {"ok": True, "speak": reply}
            except Exception as e:
                return {"ok": False, "speak": f"执行失败:{e}"}
        if reg.get("driver") in ("openai_compat", "opencode"):
            # 标准模块驱动(2026-12-05 补线): openai_compat_driver /
            # opencode_driver 早已存在但路由没有分支 —— 启用后会落到
            # "CLI 驱动尚未接入"的兜底。契约与插件驱动一致
            # (visibility/ensure/send_and_collect), 实验性, 默认关闭。
            import importlib
            try:
                drv = importlib.import_module(
                    {"openai_compat": "openai_compat_driver",
                     "opencode": "opencode_driver"}[reg["driver"]])
                _tel_model = model_override or "auto"
                _set_task_model(task_id, _tel_model)
                reply = drv.send_and_collect(
                    text, timeout=float(reg.get("timeout", 180)))
                _tel_ok = True
                reply = _fork_loop_generic(
                    lambda t, to: drv.send_and_collect(t, timeout=to),
                    reply, text, float(reg.get("timeout", 180)), label=agent)
                return {"ok": True, "speak": reply}
            except Exception as e:
                return {"ok": False, "speak": f"执行失败:{e}"}
        if reg.get("plugin"):
            # 插件执行体(v2 插排机制,2026-11-26):manifest 驱动,零核心代码接入。
            # driver=generic_cdp → 通用 CDP 驱动(manifest 填选择器/端口/真鼠标开关);
            # driver=module:x    → 自定义驱动模块(契约: ensure/send_and_collect/
            #                      select_model/visibility)。
            # 选档链来自 manifest.models(点名别名优先→复杂度档),切换失败自动落
            # 链内下一个;无 models 配置则保持当前档不切。
            import importlib
            try:
                import agent_plugin
                mod = agent_plugin.driver_module_name(reg)
                if mod:
                    drv = importlib.import_module(mod)
                else:
                    from cdp_generic_driver import get_driver
                    drv = get_driver(reg)
                chain = agent_plugin.model_chain(reg, text, _tel_complexity) \
                    if hasattr(drv, "select_model") else []
                # 注意: 此处绝不写函数内 `from cdp_driver import _dbg`——
                # 那会把 _dbg 变成整个 _deliver_impl 的局部变量,导致前面
                # 各分支 select_model 失败兜底调 _dbg 时 UnboundLocalError
                # (2026-11-29 AST 扫描定位,trae/qoder/cb 真错误全被它遮住)。
                for m in chain:
                    try:
                        drv.select_model(m)
                        _tel_model = m
                        _dbg("plugin %s model -> %s" % (agent, m))
                        break
                    except Exception as e:
                        _dbg("plugin %s model skip %s: %s" % (agent, m, str(e)[:90]))
                reply = drv.send_and_collect(text, timeout=float(reg.get("timeout", 180)))
                _tel_ok = True
                reply = _fork_loop_generic(
                    lambda t, to: drv.send_and_collect(t, timeout=to),
                    reply, text, float(reg.get("timeout", 180)), label=agent)
                return {"ok": True, "speak": reply}
            except Exception as e:
                return {"ok": False, "speak": f"执行失败:{e}"}
        # 未识别驱动(占位): 如实报出驱动类型, 便于接入新执行体时定位
        return {"ok": False,
                "speak": f"执行器 {agent} 的驱动 {reg.get('driver')} 尚未接入"}
    finally:
        _busy[agent] = False
        _TASK_META[task_id] = {"agent": _tel_agent or agent,
                               "complexity": _tel_complexity,
                               "model": _tel_model}
        _record_telemetry(task_id, _tel_agent or agent, _tel_complexity,
                          _tel_model, _tel_ok, time.monotonic() - t_start)
