# -*- coding: utf-8 -*-
"""model_catalog.py —— 模型与执行体的参数目录（2026-12-13 重构）。

BotCabin 驱动的是**客户端**(WorkBuddy/CodeBuddy/Trae/豆包/QwenWork), 不直接调
模型厂商的 API。所以「模型带的上下文是多少」要看**产品在客户端里给这个模型
的档位**, 而不是厂商 API 文档 —— 两者不是一回事(多数模型默认只按 300K 跑,
要 1M 得在产品里手动切档且更费积分)。

数据分三层, 各带来源, 不混用:

①' PRODUCT —— 产品内实际提供的(主数据, 2026-12-13 在客户端界面逐模型读出):
   context_tiers 上下文档位(如 300K/600K/960K)、context_default 默认档、
   max_mode(Trae 的 Max 开关)、thinking_levels 思考强度档(逐模型不同)。
   没读到的模型如实留空, 不拿厂商数字去补。
① VENDOR —— 厂商 API 文档的口径(旁证): 上下文/最大输入/最大输出/模态,
   VENDOR_SOURCES 是出处。只作参考, **不参与拦截**。
② agent_context —— 2026-12-10 目录里的沿用值(出处已回溯不到), 同样只是旁证。
③ 执行体硬限制与实测边界 —— scripts/agent_registry.json 的 limits
   (输入框单次上限 / 默认模型实测通过、失败的 token 数), 由
   tools/model_params_probe.py 实测后同步进去。

任务能不能经某个执行体发出去, 由 fits() 判定: **只对经客户端实测到的硬事实
拦截**(输入框硬截断上限 / 实测卡死点 / 实测失败点), 其余只告警。

对齐 magpie 模型元数据 schema:
  {id, display, context(产品给的最大上下文档位), efforts, max_output,
   credits(计费倍率/免费), free, note}
+ 产品内: context_tiers, context_default, max_mode, thinking_levels, context_source
+ 旁证: max_input, vision, video, vendor_context, agent_context

重要语义（2026-12-10 复核）：
  - 豆包：推理强度是**独立五档**，逐模型不同（见 DOUBAO_MODELS 的 efforts）；
  - WorkBuddy：前三项「快速/均衡/极致」是**模型档位**，不是独立推理档；
    产品另有独立的「思考强度」设置(2026-12-13 文档确认, 入口未读到);
  - CodeBuddy / Trae：产品都有逐模型的「思考强度」(PRODUCT.thinking), 但
    BotCabin **还没有实现切换** —— efforts_for() 仍返回空, 不冒充支持;
  - QwenWork：输入区没有独立的思考档控件(2026-12-13 截图); 模型菜单内未核实。
`efforts_for()` 对 WB/Qoder 仍返回 low/medium/high，含义是“档位映射”，
由 agent_adapter 的 reasoning.mode=model_tier 明确标注，UI 不冒充思考档。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

EFFORT_ORDER = ["none", "low", "medium", "high", "ultra", "max", "xhigh"]

# 豆包推理强度菜单（独立于模型，逐模型生效）
DOUBAO_EFFORTS = ["low", "medium", "high", "ultra", "max"]


# =====================================================================
# ① 厂商官方口径（2026-12-13 联网逐个查证；数字为 tokens）
#    conf: official=官方文档明示 | media=仅媒体报道 | partial=部分核实 | unknown=未公开
# =====================================================================
def _v(context=0, max_input=None, max_output=None, vision=None, video=None,
       audio=None, src="", conf="official", note=""):
    return {"context": context, "max_input": max_input, "max_output": max_output,
            "vision": vision, "video": video, "audio": audio, "src": src,
            "conf": conf, "note": note}


VENDOR = {
    # 腾讯混元: 上下文 1024k / 最大输入 960k / 最大输出 64k; Hy4 与 flash 支持图片
    "hy4": _v(1_048_576, 983_040, 65_536, vision=True, src="hy"),
    "hy4-flash": _v(1_048_576, 983_040, 65_536, vision=True, src="hy-flash"),
    # 智谱 GLM: 全系 1M 上下文 / 128K 输出; 5.4 与 5.3-Flash 支持图片视频文件, 5.3/5.2 纯文本
    "glm-5.4": _v(1_000_000, None, 131_072, vision=True, video=True, src="glm-5.4"),
    "glm-5.3": _v(1_000_000, None, 131_072, vision=False, src="glm-5.3"),
    "glm-5.3-flash": _v(1_000_000, None, 131_072, vision=True, video=True,
                        src="glm-5.3-flash"),
    "glm-5.3-flashx": _v(1_000_000, None, 131_072, src="glm-price", conf="partial",
                         note="无独立文档页, 上下文取自官方定价页"),
    "glm-5.2": _v(1_000_000, None, 131_072, vision=False, src="glm-5.2"),
    # 字节 Seed / 豆包(火山方舟): 0915 版 1024K, 260628 版 256K; 输出 256K
    "doubao-2.1-lite": _v(1_048_576, 1_048_576, 262_144, vision=True, video=True,
                          audio=True, src="ark"),
    "doubao-2.1-pro": _v(1_048_576, 1_048_576, 262_144, vision=True, video=True,
                         src="ark"),
    "seed-2.1-turbo": _v(262_144, 262_144, 262_144, vision=True, video=True,
                         src="ark"),
    "seed-evolving": _v(1_048_576, 1_048_576, 262_144, vision=True, video=True,
                        src="ark"),
    "seed-code": _v(262_144, None, None, vision=True, src="seed-code-media",
                    conf="media",
                    note="方舟模型列表里没有它; 256K 上下文与视觉能力只有媒体口径"
                         "(AI 工具集), 最大输出未公开"),
    "kuka-t": _v(conf="unknown",
                 note="仅 Trae 有 12-03~12-17 限时免费活动, 归属/上下文均无官方口径"),
    # 阿里 Qwen: 1M 上下文 / 最大输入 991,808 / 输出 131,072; 文本图像视频
    "qwen4-max": _v(1_000_000, 991_808, 131_072, vision=True, video=True,
                    src="qwen4-max"),
    "qwen3.8-max": _v(1_000_000, 991_808, 131_072, vision=True, video=True,
                      src="qwen3.8-max"),
    "qwen3.8-flash": _v(1_000_000, 991_808, 131_072, vision=True, video=True,
                        src="qwen3.8-flash"),
    # 阶跃 Step-5: 1M 上下文, max_tokens 上限 64K
    "step-5": _v(1_000_000, None, 65_536, vision=True, video=True, src="step-5"),
    # 蚂蚁 Ling-3.1-flash: 1M 上下文 / 输出 262,144, 纯文本
    "ling-3.1-flash": _v(1_048_576, 1_048_576, 262_144, vision=False, src="ling"),
    # 小米 MiMo-V2.6: 1M 上下文 / 输出 128K, 文本图像视频音频
    "mimo-v2.6-pro": _v(1_000_000, None, 131_072, vision=True, video=True,
                        audio=True, src="mimo"),
    "mimo-v2.6-flash": _v(1_000_000, None, 131_072, vision=True, video=True,
                          audio=True, src="mimo"),
    # MiniMax: M4 输出上限 256K, M3.1-Flash / M3 输出上限 512K; 文本图像视频
    "minimax-m4": _v(1_000_000, None, 262_144, vision=True, video=True, src="mm-m4"),
    "minimax-m3.1-flash": _v(1_000_000, None, 524_288, vision=True, video=True,
                             src="mm-m31f"),
    "minimax-m3": _v(1_000_000, None, 524_288, vision=True, video=True, src="mm-m3"),
    # Space-Bunny: MiniMax 官方称它是「M3.1 Flash 的早期版本」
    "space-bunny": _v(1_000_000, None, None, vision=True, video=True, src="mm-m31f",
                      conf="media", note="厂商=MiniMax(官方), 1M 上下文为媒体口径"),
    # DeepSeek: 1M 上下文 / 输出 384K; V4 Pro 不支持图片, V4.1 Flash 支持
    "deepseek-v4-pro": _v(1_000_000, None, 393_216, vision=False, src="ds"),
    "deepseek-v4.1-flash": _v(1_000_000, None, 393_216, vision=True, src="ds"),
    # Kimi: 1,048,576 上下文, 输出默认 131,072(可设到 1M); 文本图像视频
    "kimi-k3.1-pro": _v(1_048_576, None, 131_072, vision=True, video=True, src="kimi",
                        note="最大输出默认 131,072, 可设到 1,048,576"),
    "kimi-k3.1-pro-highspeed": _v(1_048_576, None, 131_072, vision=True, video=True,
                                  src="kimi"),
    "kimi-k3": _v(1_048_576, None, 131_072, vision=True, video=True, src="kimi"),
    "kimi-k2.8-preview": _v(1_048_576, None, None, vision=True, video=True,
                            src="kimi-code", note="最大输出官方未公开"),
    # Qoder 自研模型: 官方未披露任何参数
    "qoder-sonus": _v(conf="unknown", note="Qoder 内置模型, 官方未公开"),
    "qoder-cantus": _v(conf="unknown", note="Qoder 内置模型, 官方未公开"),
}

VENDOR_SOURCES = {
    "hy": "https://hunyuan.tencent.com/research/hy4",
    "hy-flash": "https://hunyuan.tencent.com/research/hy4-flash",
    "hy-guide": "https://cloud.tencent.com/document/product/1823/132252",
    "glm-price": "https://docs.bigmodel.cn/cn/guide/start/pricing",
    "glm-5.4": "https://docs.bigmodel.cn/cn/guide/models/glm-5.4",
    "glm-5.3": "https://docs.bigmodel.cn/cn/guide/models/text/glm-5.3",
    "glm-5.3-flash": "https://docs.bigmodel.cn/cn/guide/models/vlm/glm-5.3-flash",
    "glm-5.2": "https://docs.bigmodel.cn/cn/guide/models/text/glm-5.2",
    "ark": "https://docs.volcengine.com/docs/ark/model-list",
    "seed-code-media": "https://ai-bot.cn/doubao-seed-code/",
    "qwen4-max": "https://help.aliyun.com/zh/model-studio/qwen4-max",
    "qwen3.8-max": "https://help.aliyun.com/zh/model-studio/qwen3-8-max",
    "qwen3.8-flash": "https://help.aliyun.com/zh/model-studio/qwen3-8-flash",
    "step-5": "https://platform.stepfun.com/docs/zh/guides/models/step-5",
    "ling": "https://help.aliyun.com/zh/model-studio/ling-3-1-flash-by-antdigital",
    "mimo": "https://mimo.mi.com/models/zh-CN/mimo-v2.6-pro",
    "mm-m4": "https://www.minimax.io/blog/m4",
    "mm-m31f": "https://www.minimax.io/blog/minimax-m31f",
    "mm-m3": "https://www.minimax.io/blog/minimax-m3",
    "mm-api": "https://platform.minimax.io/docs/api-reference/text-chat-openai.md",
    "ds": "https://api-docs.deepseek.com/zh-cn/quick_start/pricing",
    "kimi": "https://platform.kimi.com/docs/api/chat",
    "kimi-code": "https://kimi.com/code/docs/en/kimi-code/models.html",
}
VENDOR_VERIFIED = "2026-12-13"


# 模型文档里常见的 1024 进制档位(128K=131072 等)按习惯写法显示, 其余用十进制
# 取整(200000 → 200K, 192000 → 192K)。
_POW_LABELS = {65536: "64K", 131072: "128K", 262144: "256K", 393216: "384K",
               524288: "512K", 983040: "960K"}


def _fmt_tokens(n) -> str:
    """token 数写成人看的样子; 未知返回 —。"""
    if not n:
        return "—"
    if n >= 1_000_000:
        return "%dM" % round(n / 1_000_000)
    if n in _POW_LABELS:
        return _POW_LABELS[n]
    if n >= 1000:
        return "%dK" % round(n / 1000)
    return str(n)


# =====================================================================
# 各端模型清单: (id, 显示名, 厂商口径键, 计费, 推理档, 免费档, 备注, 沿用值)
# =====================================================================
def _m(mid: str, display: str, key: str | None = None, efforts=None,
       max_output: int | None = None, credits: str = "",
       free: bool = False, note: str = "", agent_context: int = 0) -> dict:
    v = VENDOR.get(key or "", {})
    # context / context_tiers / context_default / thinking_levels 由下面的
    # _apply_product() 按「产品内实际提供的参数」填; 这里先留空。
    # vendor_* 与 agent_context 只是旁证(厂商 API 文档 / 12-10 沿用值), 不是我们
    # 消费的数 —— 我们驱动的是客户端, 不直接调厂商 API。
    return {"id": mid, "display": display, "key": key,
            "vendor_context": v.get("context") or 0,
            "context": 0, "context_source": "unknown",
            "context_tiers": [], "context_default": "", "max_mode": "",
            "thinking_levels": [], "thinking_source": "", "thinking_read": False,
            "product_note": "",
            "efforts": efforts or [],
            # 兼容旧字段: 目录里没单独写执行体口径的最大输出时取厂商的
            "max_output": max_output if max_output is not None else v.get("max_output"),
            "max_input": v.get("max_input"),
            "vision": v.get("vision"), "video": v.get("video"),
            "audio": v.get("audio"),
            "vendor_src": v.get("src") or "",
            "vendor_conf": v.get("conf") or "unknown",
            "vendor_note": v.get("note") or "",
            "agent_context": agent_context,
            "credits": credits, "free": free, "note": note}


# ---- 豆包（2026-12-10 模型面板实测 18 项；推理档按模型枚举） ----
_D_LOW = ["low", "medium", "high"]
_D_LHM = ["low", "high", "max"]
_D_LHU = ["low", "high", "ultra"]
_D_ALL = ["low", "medium", "high", "ultra", "max"]

DOUBAO_MODELS = [
    _m("自动", "自动(路由)", None, credits="小额免费",
       note="自动选模型；档位随命中模型"),
    _m("豆包 2.1 Lite", "豆包 2.1 Lite", "doubao-2.1-lite", _D_LOW,
       credits="限时优惠 0.01x", free=True, note="仅低/中/高"),
    _m("豆包 2.1 Pro", "豆包 2.1 Pro", "doubao-2.1-pro", [],
       credits="0.65x", note="当前账号点选弹「升级豆包订阅」，档位未采"),
    _m("DeepSeek V4.1 Flash", "DeepSeek V4.1 Flash", "deepseek-v4.1-flash", _D_ALL,
       credits="面板未标价", note="完整五档"),
    _m("GLM 5.4", "GLM 5.4", "glm-5.4", _D_LHM, credits="新上线 0.80x",
       note="低/高/最高，无中/极高"),
    _m("Qwen 4 Max", "Qwen 4 Max", "qwen4-max", _D_LHU, credits="新上线 0.47x",
       note="低/高/极高，无中/最高"),
    _m("Kimi K3.1 Pro", "Kimi K3.1 Pro", "kimi-k3.1-pro", _D_ALL,
       credits="0.95x", note="完整五档"),
    _m("Kimi K3.1 Pro 高速", "Kimi K3.1 Pro 高速", "kimi-k3.1-pro-highspeed", _D_ALL,
       credits="1.44x", note="完整五档"),
    _m("Kimi K3", "Kimi K3", "kimi-k3", [],
       credits="1.48x", note="当前账号点选弹「升级豆包订阅」，档位未采"),
    _m("GLM 5.3", "GLM 5.3", "glm-5.3", _D_LHM, credits="0.80x",
       note="低/高/最高"),
    _m("GLM 5.3 Flash", "GLM 5.3 Flash", "glm-5.3-flash", _D_LHM, credits="0.08x",
       note="低/高/最高"),
    _m("DeepSeek V4 Pro", "DeepSeek V4 Pro", "deepseek-v4-pro", _D_ALL,
       credits="0.46x", note="完整五档"),
    _m("Qwen 3.8 Max", "Qwen 3.8 Max", "qwen3.8-max", _D_LHU, credits="0.74x",
       note="低/高/极高"),
    _m("Qwen 3.8 Flash", "Qwen 3.8 Flash", "qwen3.8-flash", _D_LHU, credits="0.05x",
       note="低/高/极高"),
    _m("MiniMax M4", "MiniMax M4", "minimax-m4", _D_ALL, credits="0.38x",
       note="完整五档"),
    _m("Step 5", "Step 5", "step-5", _D_ALL, credits="面板未标价", note="完整五档"),
    _m("MiMo V2.6 Pro", "MiMo V2.6 Pro", "mimo-v2.6-pro", _D_LOW, credits="0.07x",
       note="仅低/中/高"),
    _m("MiMo V2.6 Flash", "MiMo V2.6 Flash", "mimo-v2.6-flash", _D_LOW,
       credits="0.03x", note="仅低/中/高"),
]

# ---- WorkBuddy（2026-12-10 实测 19 个可选模型；前三项是模型档位） ----
WORKBUDDY_MODELS = [
    _m("快速", "快速档位", None, credits="0.15x", note="模型档位，非独立推理档",
       agent_context=200000),
    _m("均衡", "均衡档位", None, credits="0.50x", note="模型档位，非独立推理档",
       agent_context=200000),
    _m("极致", "极致档位", None, credits="1.00x", note="模型档位，非独立推理档",
       agent_context=200000),
    _m("Hy4", "Hy4", "hy4", credits="0.29x（上新）", agent_context=192000),
    _m("Hy4 flash", "Hy4 flash", "hy4-flash", credits="限时免费 0.00x", free=True),
    _m("MiniMax-M4", "MiniMax-M4", "minimax-m4", credits="0.35x", agent_context=512000),
    _m("MiniMax-M3.1-Flash", "MiniMax M3.1 Flash", "minimax-m3.1-flash",
       credits="0.08x", agent_context=512000),
    _m("DeepSeek-V4.1-Flash", "DeepSeek V4.1 Flash", "deepseek-v4.1-flash",
       credits="0.11x（夜间折扣）"),
    _m("DeepSeek-V4-Pro", "DeepSeek V4 Pro", "deepseek-v4-pro",
       credits="0.51x（夜间折扣）"),
    _m("GLM-5.4", "GLM 5.4", "glm-5.4", credits="0.69x（订阅优先）"),
    _m("GLM-5.3", "GLM 5.3", "glm-5.3", credits="0.69x（订阅优先）"),
    _m("GLM-5.3-Flash", "GLM 5.3 Flash", "glm-5.3-flash", credits="0.08x（订阅优先）"),
    _m("GLM-5.2", "GLM 5.2", "glm-5.2", credits="0.79x（夜间折扣）"),
    _m("Kimi-K3.1-Pro", "Kimi K3.1 Pro", "kimi-k3.1-pro", credits="0.97x（订阅优先）"),
    _m("Kimi-K3", "Kimi K3", "kimi-k3", credits="1.62x", agent_context=256000),
    _m("Kimi-K2.8-Preview", "Kimi K2.8 Preview", "kimi-k2.8-preview",
       credits="0.77x（订阅优先）", agent_context=256000),
    _m("Space-Bunny", "Space-Bunny", "space-bunny", credits="0.08x",
       agent_context=200000),
    _m("Step-5", "Step-5", "step-5", credits="0.33x", agent_context=200000),
    _m("Xiaomi MiMo-V2.6-Pro", "Xiaomi MiMo V2.6 Pro", "mimo-v2.6-pro",
       credits="0.13x", agent_context=200000),
]

# ---- Qoder（0.6.2 实测；档位/倍率即模型，不是独立推理档） ----
QODER_MODELS = [
    _m("Auto", "Auto", None, credits="0.3×", note="模型/计费档", agent_context=200000),
    _m("极致", "极致", None, credits="2.0×", note="模型/计费档", agent_context=200000),
    _m("快速", "快速", None, credits="0.6×", note="模型/计费档", agent_context=200000),
    _m("经济", "经济", None, credits="0.1×", note="模型/计费档", agent_context=200000),
    _m("Sonus", "Sonus", "qoder-sonus", credits="8.0×", agent_context=200000),
    _m("Cantus", "Cantus", "qoder-cantus", credits="4.0×", agent_context=200000),
    _m("Qwen4-Max", "Qwen 4 Max", "qwen4-max", credits="0.4×", agent_context=200000),
    _m("Qwen3.8-Max", "Qwen 3.8 Max", "qwen3.8-max", credits="0.5×", agent_context=200000),
    _m("Qwen3.8-Flash", "Qwen 3.8 Flash", "qwen3.8-flash", credits="", agent_context=200000),
    _m("MiniMax-M4", "MiniMax-M4", "minimax-m4", credits="0.16×（上新）",
       agent_context=512000),
    _m("MiniMax-M3.1-Flash", "MiniMax M3.1 Flash", "minimax-m3.1-flash", credits="",
       agent_context=512000),
    _m("Step-5", "Step-5", "step-5", credits="0.18×", agent_context=200000),
    _m("GLM-5.4", "GLM 5.4", "glm-5.4", credits="0.8×", agent_context=1000000),
    _m("GLM-5.3", "GLM 5.3", "glm-5.3", credits="", agent_context=1000000),
    _m("GLM-5.3-Flash", "GLM 5.3 Flash", "glm-5.3-flash", credits="", agent_context=1000000),
    _m("Kimi-K3.1-Pro", "Kimi K3.1 Pro", "kimi-k3.1-pro", credits="1.0×",
       agent_context=1000000),
    _m("Kimi-K2.8-Preview", "Kimi K2.8 Preview", "kimi-k2.8-preview", credits="",
       agent_context=256000),
    _m("DeepSeek-V4-Pro", "DeepSeek V4 Pro", "deepseek-v4-pro", credits="",
       agent_context=1000000),
    _m("DeepSeek-Flash", "DeepSeek Flash", "deepseek-v4.1-flash", credits="",
       agent_context=1000000),
    _m("MiMo-V2.6-Pro", "MiMo V2.6 Pro", "mimo-v2.6-pro", credits="", agent_context=200000),
]

# ---- Trae（2026-12-10 实测 23 项；产品有逐模型「思考强度」与 Max 开关，见 PRODUCT） ----
TRAE_MODELS = [
    _m("Kuka-T", "Kuka-T", "kuka-t", credits="限时免费 0.00x", free=True,
       agent_context=128000),
    _m("Seed-2.1-Turbo", "Seed 2.1 Turbo", "seed-2.1-turbo", credits="0.20x",
       agent_context=200000),
    _m("Seed-2.1-Pro-0915", "Seed 2.1 Pro 0915", "doubao-2.1-pro", credits="0.80x",
       agent_context=200000),
    _m("Seed-Evolving", "Seed Evolving", "seed-evolving", credits="0.80x",
       agent_context=200000),
    _m("Seed-Code", "Seed-Code", "seed-code", credits="0.06x", agent_context=128000),
    _m("GLM-5.4", "GLM 5.4", "glm-5.4", credits="0.78x",
       note="当前账号受限: 免费方案下带锁(2026-12-13 悬浮实读)"),
    _m("GLM-5.3-Flash", "GLM 5.3 Flash", "glm-5.3-flash", credits="0.08x"),
    _m("GLM-5.3-FlashX", "GLM 5.3 FlashX", "glm-5.3-flashx", credits="0.31x"),
    _m("GLM-5.3", "GLM 5.3", "glm-5.3", credits="0.78x"),
    _m("MiniMax-M4", "MiniMax-M4", "minimax-m4", credits="0.37x",
       note="芯片上的 Max 是「更大上下文(Max)」开着的标记, 不是推理档",
       agent_context=512000),
    _m("DeepSeek-V4.1-Flash", "DeepSeek V4.1 Flash", "deepseek-v4.1-flash",
       credits="0.06x"),
    _m("DeepSeek-V4-Pro", "DeepSeek V4 Pro", "deepseek-v4-pro", credits="0.72x"),
    _m("Kimi-K3.1-Pro-Highspeed", "Kimi K3.1 Pro Highspeed", "kimi-k3.1-pro-highspeed",
       credits="1.91x", note="当前账号受限: 免费方案下带锁(2026-12-13 悬浮实读)"),
    _m("Kimi-K3.1-Pro", "Kimi K3.1 Pro", "kimi-k3.1-pro", credits="1.20x",
       note="当前账号受限: 免费方案下带锁(2026-12-13 悬浮实读)"),
    _m("Kimi-K3", "Kimi K3", "kimi-k3", credits="1.83x", agent_context=256000),
    _m("MiMo-V2.6-Flash", "MiMo V2.6 Flash", "mimo-v2.6-flash", credits="0.06x",
       agent_context=200000),
    _m("MiMo-V2.6-Pro", "MiMo V2.6 Pro", "mimo-v2.6-pro", credits="0.15x",
       agent_context=200000),
    _m("MiniMax-M3.1-Flash", "MiniMax M3.1 Flash", "minimax-m3.1-flash",
       credits="0.09x", agent_context=512000),
    _m("MiniMax-M3", "MiniMax M3", "minimax-m3", credits="0.26x",
       agent_context=512000),
    _m("Step-5", "Step-5", "step-5", credits="0.61x", agent_context=200000),
    _m("Qwen4-Max", "Qwen 4 Max", "qwen4-max", credits="0.69x",
       note="当前账号受限: 免费方案下带锁(2026-12-13 悬浮实读)", agent_context=200000),
    _m("Qwen3.8-Flash", "Qwen 3.8 Flash", "qwen3.8-flash", credits="0.08x",
       agent_context=200000),
    _m("Qwen3.8-Max", "Qwen 3.8 Max", "qwen3.8-max", credits="1.50x",
       agent_context=200000),
]

# ---- CodeBuddy（2026-12-10 实测 17 项；产品有逐模型「思考强度」滑杆与上下文档位，见 PRODUCT） ----
CODEBUDDY_MODELS = [
    _m("Auto", "Auto", None, credits="自动", agent_context=200000),
    _m("Hy4", "Hy4", "hy4", credits="0.29x（上新）", agent_context=192000),
    _m("Hy4 flash", "Hy4 flash", "hy4-flash", credits="限时免费 0.00x", free=True),
    _m("Step-5", "Step-5", "step-5", credits="0.33x", agent_context=200000),
    _m("Space-Bunny", "Space-Bunny", "space-bunny", credits="0.08x",
       agent_context=200000),
    _m("MiniMax-M4", "MiniMax-M4", "minimax-m4", credits="0.35x", agent_context=512000),
    _m("MiniMax-M3.1-Flash", "MiniMax M3.1 Flash", "minimax-m3.1-flash", credits="",
       agent_context=512000),
    _m("Deepseek-V4.1-Flash", "DeepSeek V4.1 Flash", "deepseek-v4.1-flash",
       credits="0.11x"),
    _m("Deepseek-V4-Pro", "DeepSeek V4 Pro", "deepseek-v4-pro", credits="0.51x"),
    _m("GLM-5.4", "GLM 5.4", "glm-5.4", credits="0.69x"),
    _m("GLM-5.3", "GLM 5.3", "glm-5.3", credits=""),
    _m("GLM-5.3-Flash", "GLM 5.3 Flash", "glm-5.3-flash", credits=""),
    _m("GLM-5.2", "GLM 5.2", "glm-5.2", credits="0.79x（夜间折扣）"),
    _m("Kimi-K3.1-Pro", "Kimi K3.1 Pro", "kimi-k3.1-pro", credits="0.97x"),
    _m("Kimi-K3", "Kimi K3", "kimi-k3", credits="1.62x", agent_context=256000),
    _m("Kimi-K2.8-Preview", "Kimi K2.8 Preview", "kimi-k2.8-preview",
       credits="0.77x", agent_context=256000),
    _m("Xiaomi MiMo-V2.6-Pro", "Xiaomi MiMo V2.6 Pro", "mimo-v2.6-pro",
       credits="0.13x", agent_context=200000),
]

# ---- QwenWork（GUI 实测 15 项, 2026-12-11; credits 是界面上的计费档文案） ----
_QW_NOTE = "GUI 实测模型菜单；键盘序号选择 + OCR 回读芯片文字"
QWENWORK_MODELS = [
    _m("标准", "标准（自动·会员限免）", None, credits="免费", free=True, note=_QW_NOTE),
    _m("高级", "高级（自动·更高质量）", None, credits="适中", note=_QW_NOTE),
    _m("Qwen4-Max", "Qwen 4 Max", "qwen4-max", credits="较高", note=_QW_NOTE),
    _m("Qwen3.8-Max", "Qwen 3.8 Max", "qwen3.8-max", credits="较高", note=_QW_NOTE),
    _m("Qwen3.8-Flash", "Qwen 3.8 Flash", "qwen3.8-flash", credits="极低", note=_QW_NOTE),
    _m("MiniMax-M4", "MiniMax-M4", "minimax-m4", credits="较低", note=_QW_NOTE),
    _m("Step-5", "Step-5", "step-5", credits="较低", note=_QW_NOTE),
    _m("GLM-5.4", "GLM-5.4", "glm-5.4", credits="适中", note=_QW_NOTE),
    _m("Ling-3.1-Flash", "Ling-3.1-Flash", "ling-3.1-flash", credits="极低", note=_QW_NOTE),
    _m("DeepSeek-V4.1-Flash", "DeepSeek-V4.1-Flash", "deepseek-v4.1-flash",
       credits="极低", note=_QW_NOTE),
    _m("DeepSeek-V4-Pro", "DeepSeek-V4-Pro", "deepseek-v4-pro", credits="", note=_QW_NOTE),
    _m("GLM-5.3", "GLM-5.3", "glm-5.3", credits="适中", note=_QW_NOTE),
    _m("GLM-5.3-Flash", "GLM-5.3-Flash", "glm-5.3-flash", credits="极低", note=_QW_NOTE),
    _m("Kimi-K3.1-Pro", "Kimi-K3.1-Pro", "kimi-k3.1-pro", credits="较高", note=_QW_NOTE),
    _m("MiniMax-M3.1-Flash", "MiniMax-M3.1-Flash", "minimax-m3.1-flash", credits="适中",
       note=_QW_NOTE),
]

CATALOGS = {
    "doubao": DOUBAO_MODELS,
    "workbuddy": WORKBUDDY_MODELS,
    "qoder": QODER_MODELS,
    "trae": TRAE_MODELS,
    "codebuddy": CODEBUDDY_MODELS,
    "qwenwork": QWENWORK_MODELS,
    "doubaox": DOUBAO_MODELS,
}

AGENT_LABELS = {"workbuddy": "WorkBuddy", "codebuddy": "CodeBuddy", "trae": "Trae",
                "doubao": "豆包", "doubaox": "豆包", "qwenwork": "QwenWork",
                "qoder": "Qoder"}


# =====================================================================
# ①' 产品内实际提供的参数(2026-12-13 在客户端界面里逐模型读出)
#    我们驱动的是客户端: 模型「带的上下文」是产品按模型给的**档位**, 默认档
#    通常比模型对外宣称的上限小(多数默认 300K), 切到更高档要手动操作且更费
#    积分。这和厂商 API 文档的数字是两回事。没读到的模型不写(如实留空),
#    不拿厂商数字去补。
# =====================================================================
PRODUCT_VERIFIED = "2026-12-13"
_T3H, _T3, _T2 = ["300K", "600K", "960K"], ["300K", "600K", "1M"], ["300K", "1M"]
_T5 = ["Low", "Medium", "High", "X-High", "Max"]

PRODUCT: dict = {}


def _prod(agent: str, ids, tiers=None, default=None, thinking=None,
          max_mode=None, note: str = "") -> None:
    for i in ids:
        PRODUCT[(agent, i)] = {"tiers": tiers, "default": default, "thinking": thinking,
                               "max_mode": max_mode, "note": note}


# WorkBuddy: 逐模型的「上下文窗口 / 思考强度」在**模型选择器的信息卡**上
#   (悬浮模型行 -> 信息卡, 每项后面有 ›, 悬浮展开子菜单; 官方文档《模型配置》的入口)。
#   上下文还能在输入框的「上下文用量圆环」面板底部切(档位只对当前任务生效)。
#   2026-12-13 19 个模型逐个实读; 思考强度档位与官方配图不同处按界面为准。
_W_L5 = ["低", "中", "高", "超高", "极致"]
_W_L3 = ["低", "高", "极致"]
_W_L2 = ["高", "超高"]
_prod("workbuddy", ["Hy4", "Hy4 flash"], _T3H, "300K", ["高"],
      note="思考强度固定一档「高」, 产品不提供切换")
_prod("workbuddy", ["MiniMax-M4", "MiniMax-M3.1-Flash", "Space-Bunny"],
      _T3, "300K", _W_L5)
_prod("workbuddy", ["Step-5"], _T2, "300K", _W_L5)
_prod("workbuddy", ["DeepSeek-V4.1-Flash", "GLM-5.4", "GLM-5.3", "GLM-5.3-Flash",
                    "Kimi-K3.1-Pro", "Kimi-K3", "Kimi-K2.8-Preview"], _T3, "300K", _W_L3)
_prod("workbuddy", ["DeepSeek-V4-Pro", "GLM-5.2"], _T3, "300K", _W_L2)
_prod("workbuddy", ["Xiaomi MiMo-V2.6-Pro"], _T3, "300K", [],
      note="产品不提供思考强度")
_prod("workbuddy", ["极致"], ["300K"], "300K", [],
      note="自动档位: 信息卡上没有逐模型参数; 圆环面板里只有一档 300K")
_prod("workbuddy", ["快速", "均衡"], [], "", [],
      note="自动档位: 信息卡上没有逐模型的上下文/思考强度入口")

# CodeBuddy: 模型面板里 hover 模型行, 弹出信息层, 里面是「上下文」「思考强度」滑杆。
#   2026-12-13 17 个模型全部读到(面板下半部分要先把行滚进视口再 hover)。
#   上下文滑杆都停在最左档 300K; 思考强度档逐模型不同, 个别模型没有这个控件。
_L3, _L3H, _L2 = ["Low", "High", "Max"], ["Low", "High", "X-High"], ["Low", "Medium", "High"]
_prod("codebuddy", ["Auto"], ["256K"], "256K", [],
      note="面板写「上下文窗口 256K」, 无档位控件, 也没有思考强度")
_prod("codebuddy", ["Hy4", "Hy4 flash"], _T3H, "300K", ["High"],
      note="思考强度固定 High, 不可调")
_prod("codebuddy", ["Step-5"], ["1M"], "1M", _T5)
_prod("codebuddy", ["Space-Bunny", "MiniMax-M4", "MiniMax-M3.1-Flash"], _T3, "300K", _T5)
_prod("codebuddy", ["Deepseek-V4.1-Flash", "GLM-5.4", "GLM-5.3", "GLM-5.3-Flash",
                    "Kimi-K3.1-Pro"], _T3, "300K", _L3)
_prod("codebuddy", ["Deepseek-V4-Pro"], _T3, "300K", _L3H,
      note="信息层里这一栏叫「思考模式」")
_prod("codebuddy", ["GLM-5.2"], _T3, "300K", ["High", "X-High"],
      note="信息层里这一栏叫「思考模式」")
_prod("codebuddy", ["Kimi-K3"], ["1M"], "1M", [],
      note="面板写「上下文窗口 1M」, 无档位控件, 也没有思考强度")
_prod("codebuddy", ["Kimi-K2.8-Preview"], _T3, "300K", _L2)
_prod("codebuddy", ["Xiaomi MiMo-V2.6-Pro"], _T3, "300K", [],
      note="没有思考强度控件")

# Trae: hover 模型行 → 信息层里的「思考强度」单选 + Max 开关。
#   官方文档《TRAE 内置模型》: 轻 适合快速问答 / 高 适合常规编码 / 极高 适合复杂逻辑推理;
#   Max「开启后上下文窗口扩展至 1M，适用于复杂长任务；更多积分消耗」。
#   不开 Max 时的窗口大小产品没标。2026-12-13 23 个全部读到。
_TL2, _TL3 = ["轻", "高"], ["轻", "高", "极高"]
_TRAE_LOCK = ("带锁, 没显示档位: 「因资源有限，暂时仅限 Lite, Pro, Pro+, Ultra, Express "
              "用户使用，升级后即可解锁」(当前账号是免费方案)")
_prod("trae", ["Kuka-T", "Seed-Evolving", "MiMo-V2.6-Flash", "MiMo-V2.6-Pro", "MiniMax-M3"],
      None, None, [], max_mode="1M", note="只有 Max 开关, 没有思考强度")
# 2026-12-14 复核: Seed-Code / Seed-2.1-Turbo / Seed-2.1-Pro-0915 / Step-5 / GLM-5.3
# 当前产品信息层只有 Max, 没有「思考强度」滑杆(实机逐一复读), 不再对外声明思考档。
_prod("trae", ["Seed-2.1-Turbo", "Seed-Code", "Seed-2.1-Pro-0915", "Step-5", "GLM-5.3"],
      None, None, [], max_mode="1M", note="只有 Max 开关, 2026-12-14 实读无思考强度")
_prod("trae", ["GLM-5.3-Flash", "GLM-5.3-FlashX", "MiniMax-M4",
               "DeepSeek-V4.1-Flash", "DeepSeek-V4-Pro", "Kimi-K3", "MiniMax-M3.1-Flash",
               "Qwen3.8-Flash", "Qwen3.8-Max"], None, None, _TL3, max_mode="1M")
_prod("trae", ["GLM-5.4", "Kimi-K3.1-Pro-Highspeed", "Kimi-K3.1-Pro", "Qwen4-Max"],
      None, None, None, note=_TRAE_LOCK)


def _tier_tokens(label) -> int:
    """档位标签 → token 数: 300K → 300000, 1M → 1000000; 认不出返回 0。"""
    m = re.match(r"([\d.]+)\s*([KM])", (label or "").upper())
    if not m:
        return 0
    return int(float(m.group(1)) * (1_000_000 if m.group(2) == "M" else 1000))


def _apply_product() -> None:
    """把 PRODUCT 里的产品档位并进每个模型条目。只在模块加载时跑一次。"""
    for agent, models in CATALOGS.items():
        for m in models:
            p = PRODUCT.get((agent, m["id"]))
            p = p or {}
            m["context_tiers"] = list(p.get("tiers") or [])
            m["context_default"] = p.get("default") or ""
            m["max_mode"] = p.get("max_mode") or ""
            m["product_note"] = p.get("note") or ""
            th = p.get("thinking")   # None=没读到; []=读到了, 产品不给这个模型思考强度控件
            if th is None and agent in ("doubao", "doubaox") and m["efforts"]:
                # 豆包的「推理强度」是产品面板上的独立菜单(2026-12-10 实测)
                m["thinking_levels"] = list(m["efforts"])
                m["thinking_source"] = "product_ui_2026-12-10"
                m["thinking_read"] = True
            else:
                m["thinking_levels"] = list(th or [])
                m["thinking_source"] = ("product_ui_%s" % PRODUCT_VERIFIED
                                        if th else "")
                m["thinking_read"] = th is not None
            if m["context_tiers"]:
                m["context"] = max(_tier_tokens(t) for t in m["context_tiers"])
                m["context_source"] = "product_ui_%s" % PRODUCT_VERIFIED


_apply_product()


def catalog_for(agent: str) -> list[dict]:
    return [dict(m) for m in CATALOGS.get((agent or "").lower(), [])]


# 免费档别名 → 面板/芯片上的名字(CodeBuddy 的 'Hy4Free' 芯片显示 'Hy4 flash')
_ALIASES = {"hy4free": "Hy4 flash"}


def _norm(s: str | None) -> str:
    """模型名归一化: 小写并去掉空格与标点(GLM-5.4 / GLM 5.4 同串)。"""
    return re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", (s or "").lower())


def model_info(agent: str, model_id: str | None) -> dict | None:
    """某个执行体上某个模型的参数(找不到模型返回 None; 找得到就一定有 dict)。

    模型名按归一化后的串匹配, 所以 registry 档位名、芯片回读、别名都能查到。
    context = 产品给这个模型的最大上下文档位(tokens, 0=产品没给档位信息);
    context_tiers / context_default 是档位清单与默认档; context_source 说明来源。
    """
    key = _norm(_ALIASES.get(_norm(model_id), model_id))
    if not key:
        return None
    for m in catalog_for(agent):
        if _norm(m["id"]) == key:
            return m
    return None


MODALITY_SOURCE = "vendor_docs_" + VENDOR_VERIFIED


def model_blocked(agent: str, m: dict) -> dict | None:
    """目录层面的已知不可用(纯数据判定, 不碰 UI; 2026-12-10 面板实测)。

    agent_adapter._model_details 与路由的输入长度闸共用这一处口径。
    """
    a = (agent or "").lower()
    note = m.get("note") or ""
    if a == "qoder":
        return {"code": "model_invalid",
                "reason": "账号模型全部 aria-disabled=true"}
    if a == "doubao" and "订阅" in note:
        return {"code": "subscription", "reason": "点选弹「升级豆包订阅」"}
    if a == "trae" and "受限" in note:
        return {"code": "restricted",
                "reason": "当前 Trae 方案该模型受限(restricted)"}
    return None


def model_params(m: dict | None) -> dict:
    """目录条目里对外暴露的参数(catalog → capabilities/models_detail 共用)。

    主数据 = **产品内(客户端)实际提供的**: 上下文档位、默认档、Max 模式、
    思考强度档。我们驱动的是客户端, 这些才是生效的数。
    vendor_* / max_input / max_output / vision 等是旁证(厂商 API 文档), 只作参考,
    不参与拦截; None = 厂商没写 / 目录里没有这个模型。
    """
    m = m or {}
    return {
        # 产品内实际提供的
        "context": m.get("context") or 0,                 # 产品最大档; 0=产品没给
        "context_source": m.get("context_source") or "unknown",
        "context_tiers": list(m.get("context_tiers") or []),
        "context_default": m.get("context_default") or "",
        "max_mode": m.get("max_mode") or "",
        "thinking_levels": list(m.get("thinking_levels") or []),
        "thinking_source": m.get("thinking_source") or "",
        # True = 在产品界面里读过了(没有控件也是读过的结论); False = 没读到, 如实留空
        "thinking_read": bool(m.get("thinking_read")),
        "product_note": m.get("product_note") or "",
        # 旁证: 厂商 API 文档
        "vendor_context": m.get("vendor_context") or 0,
        "max_input": m.get("max_input"),
        "max_output": m.get("max_output"),
        "vision": m.get("vision"),
        "video": m.get("video"),
        "audio": m.get("audio"),
        "modality_source": MODALITY_SOURCE if m else None,
    }


def efforts_for(agent: str, model_id: str | None) -> list[str]:
    """该端可独立切换的推理档。

    豆包=逐模型(最多五档)；WB/Qoder 的 low/medium/high 是**模型档位映射**（由
    agent_adapter 的 reasoning.mode=model_tier 标注）；其余端取目录里的 efforts。
    """
    a = (agent or "").lower()
    if a == "doubao":
        for m in DOUBAO_MODELS:
            if m["id"] == (model_id or ""):
                return list(m["efforts"])
        return list(DOUBAO_EFFORTS)
    if a == "workbuddy":
        return ["low", "medium", "high"]
    if a == "qoder":
        return ["low", "medium", "high"]
    for m in CATALOGS.get(a, []):
        if m["id"] == (model_id or "") and m["efforts"]:
            return m["efforts"]
    return []


def resolve_effort(agent: str, model_id: str | None,
                   effort: str | None) -> str | None:
    if not effort:
        return None
    allowed = efforts_for(agent, model_id)
    if not allowed or effort in allowed:
        return effort
    e = effort.lower()
    order = [x for x in EFFORT_ORDER if x in allowed]
    if not order:
        return effort
    below = [x for x in order if EFFORT_ORDER.index(x) <= EFFORT_ORDER.index(e)]
    return below[-1] if below else order[0]


# =====================================================================
# ③ 执行体硬限制与实测边界（数据源: scripts/agent_registry.json 的 limits）
# =====================================================================
_REGISTRY_FILE = Path(__file__).resolve().parent / "agent_registry.json"
_REG_CACHE: list = [None, None]      # [mtime, parsed]


def _registry() -> dict:
    try:
        mt = _REGISTRY_FILE.stat().st_mtime
    except OSError:
        return {}
    if _REG_CACHE[0] != mt or _REG_CACHE[1] is None:
        try:
            _REG_CACHE[1] = json.loads(_REGISTRY_FILE.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            _REG_CACHE[1] = {}
        _REG_CACHE[0] = mt
    return _REG_CACHE[1] or {}


def agent_limits(agent: str) -> dict:
    """执行体的输入框上限与实测上下文边界(没登记返回空字典)。

    input_chars_kind: hard_cap = 超过会被**静默截断**(WorkBuddy/CodeBuddy 实测
    100,000); at_least = 写到这个数仍未截断, 真实上限更高或未知。
    context_verified: 默认模型实测通过(ok_tokens)/失败(fail_tokens)的 token 数。
    """
    lim = ((_registry().get((agent or "").lower()) or {}).get("limits")) or {}
    return dict(lim) if isinstance(lim, dict) else {}


def estimate_tokens(text: str) -> int:
    """粗估 token 数(偏保守, 宁大勿小): 中日韩文字(含全角标点) 1 字 ≈ 1 token,
    其余约 3 字符 ≈ 1 token。只用于拦截明显放不下的任务, 不当作精确计数。"""
    n = text or ""
    cjk = 0
    for c in n:
        o = ord(c)
        if 0x2E80 <= o <= 0x9FFF or 0xF900 <= o <= 0xFAFF or 0xFF00 <= o <= 0xFFEF \
                or 0x3000 <= o <= 0x303F:
            cjk += 1
    return int(cjk + (len(n) - cjk) / 3.0)


def fits(agent: str, model: str | None, text: str) -> dict:
    """任务文本能否经 (执行体, 模型) 发出去。

    返回 {level, reasons, warn, chars, est_tokens, input_chars, context}:
      block  发不出去或会被静默截断 —— 输入框硬上限(实测) / 实测卡死点 /
             这个模型在这个端上的实测失败点;
      warn   发得出去, 但超出了实测通过的范围, 可能答非所问;
      ok     在已验证范围内。
    拦截只认**经这个客户端实测到的硬事实**。厂商 API 文档的上下文数字是旁证,
    不拿来拦截(我们驱动的是客户端, 产品给的档位与厂商口径不是一回事)。
    实测边界只对「量过的那个模型」算硬证据; 同一个端上换别的模型, 只拿来提示。
    """
    agent = (agent or "").lower()
    label = AGENT_LABELS.get(agent, agent)
    lim = agent_limits(agent)
    info = model_info(agent, model) or {}
    chars = len(text or "")
    tok = estimate_tokens(text)
    reasons = []

    cap = lim.get("input_chars")
    if cap and lim.get("input_chars_kind") == "hard_cap" and chars > int(cap):
        reasons.append("文本 %s 字超过 %s 输入框的硬上限 %s 字, 超出部分会被静默截断"
                       % (format(chars, ","), label, format(int(cap), ",")))
    # 实测写到这个字数时输入框卡死(写入超时) —— 也是发不进去
    stall = int(lim.get("input_chars_stall") or 0)
    if stall and chars >= stall:
        reasons.append("文本 %s 字, %s 输入框实测写到 %s 字时卡死(写入超时), 发不进去"
                       % (format(chars, ","), label, format(stall, ",")))
    ver = lim.get("context_verified") or {}
    fail_tok = int(ver.get("fail_tokens") or 0)
    ok_tok = int(ver.get("ok_tokens") or 0)
    vm = ver.get("model") or ""
    measured = bool(vm) and _norm(vm) == _norm(model)
    tiers = info.get("context_tiers") or []
    default_tok = _tier_tokens(info.get("context_default"))

    warn = ""
    if not reasons:
        bounds = []
        if measured and fail_tok and tok >= fail_tok:
            reasons.append("文本约 %s token, 达到或超过 %s 上 %s 的实测失败点 %s token"
                           % (format(tok, ","), label, vm, format(fail_tok, ",")))
        else:
            if ok_tok and tok > ok_tok:
                bounds.append("%s实测只通过到 %s token(更大的输入没有验证过)"
                              % (vm if measured else "同端 %s " % vm,
                                 format(ok_tok, ",")))
            if default_tok and len(tiers) > 1 and tok > default_tok:
                bounds.append("%s 里这个模型默认 %s 档(更高档 %s 要在产品里手动切, "
                              "更费积分; BotCabin 不会自动切)"
                              % (label, info.get("context_default"),
                                 "/".join(tiers[1:])))
        if bounds:
            warn = "文本约 %s token, %s" % (format(tok, ","), "; ".join(bounds))
    return {"level": "block" if reasons else ("warn" if warn else "ok"),
            "reasons": reasons, "warn": warn, "chars": chars, "est_tokens": tok,
            "input_chars": cap or None, "input_chars_kind": lim.get("input_chars_kind"),
            "context": int(info.get("context") or 0) or None,
            "context_tiers": tiers, "model": model or None}


_FIT_RANK = {"ok": 0, "warn": 1}


def order_by_fit(agent: str, chain: list[str] | None, text: str) -> list[str]:
    """候选链里装得下这段文本的模型, 按优先顺序排好(2026-12-13 按上下文择模)。

    链是按价格/擅长排的。block(确定发不出去或会被截断)的直接剔除; 剩下的
    ok(实测通过范围内)排在前, warn(发得出去但超出实测范围)排在后, 同一级别
    保持链的原顺序。全都装不下返回 []。
    """
    ranked = []
    for i, m in enumerate(chain or []):
        level = fits(agent, m, text)["level"]
        if level != "block":
            ranked.append((_FIT_RANK[level], i, m))
    ranked.sort()
    return [m for _, _, m in ranked]


def pick_fitting(agent: str, chain: list[str] | None, text: str) -> str | None:
    """order_by_fit 的第一个; 全都装不下返回 None。"""
    ordered = order_by_fit(agent, chain, text)
    return ordered[0] if ordered else None


def vendor_sources() -> dict:
    return dict(VENDOR_SOURCES)


if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    for agent in ("workbuddy", "codebuddy", "trae", "doubao", "qwenwork", "qoder"):
        ms = catalog_for(agent)
        lim = agent_limits(agent)
        print("== %s (%d 模型) limits=%s" % (
            agent, len(ms), json.dumps(lim, ensure_ascii=False) if lim else "—"))
        for m in ms:
            ctx = _fmt_tokens(m["context"]) if m["context"] else "—"
            if m["vendor_context"] != m["context"]:
                ctx += "(沿用值, 厂商口径未知)"
            print("   %-30s ctx=%-24s out<=%-5s img=%-3s efforts=%s %s" % (
                m["id"], ctx,
                _fmt_tokens(m["max_output"]) if m["max_output"] else "—",
                {True: "yes", False: "no", None: "?"}[m["vision"]],
                m["efforts"] or "—", m["credits"]))
