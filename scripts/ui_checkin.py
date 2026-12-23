# -*- coding: utf-8 -*-
"""ui_checkin.py —— 通用 CDP 签到点击器(GAL 层, 不经 agent 聊天)。

原理: CDP 附加到桌面 app → 搜索 UI 里的「签到」按钮 → 真鼠标点击 →
读取签到结果。零 agent 调用、零额度消耗、零思考时间。

用法:
  python scripts/ui_checkin.py trae
  python scripts/ui_checkin.py doubao
  python scripts/ui_checkin.py workbuddy
"""
from __future__ import annotations

import asyncio
import io
import json
import sys
import time
from pathlib import Path as _P

sys.path.insert(0, str(_P(__file__).resolve().parent))

if sys.stdout is not None and hasattr(sys.stdout, "reconfigure"):
    # pythonw(开机自启的控制台/守护)下 sys.stdout 为 None; 无守卫会在
    # import 阶段直接抛 AttributeError, 让自主签到全部误判失败。
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

# 每个执行体的 CDP 连接参数
# pre_click_css: 签到面板入口(第一段点击); trae 签到藏在顶栏 Credits 面板里
# (2026-12-01 实测: .icube-titlebar-cn-free-upgrade-button, aria="Credits N")
AGENTS = {
    "trae": {"module": "trae_driver", "url_fn": "_page_url",
             "pre_click_css": ".icube-titlebar-cn-free-upgrade-button"},
    "doubao": {"module": "doubao_driver", "url_fn": "_chat_url"},
    "doubaowork": {"module": "doubaowork_driver", "url_fn": "_chat_url"},
    "workbuddy": {"module": "cdp_driver", "url_fn": "_page"},
    "codebuddy": {"module": "codebuddy_driver", "url_fn": "_find_chat_target"},
}

# 签到按钮搜索策略(JS): 只认短标签(≤8字)或白名单精确文案。
# 2026-12-01 教训: 宽关键词会命中聊天气泡里我们自己的任务文本
# ("完成 Trae 每日签到…并领取"), 造成误点击聊天记录的风险。
CHECKIN_FIND_JS = """
  (() => {
    const vis = x => { const r = x.getBoundingClientRect();
        return r.width > 5 && r.height > 5 && r.x >= 0 && r.y >= 0; };
    const exact = new Set(['签到', '已签到', '立即签到', '每日签到', '签到有礼',
                           '去签到', '领取奖励', '领取积分', '领积分',
                           'check in', 'checkin', 'sign in']);
    const isBtnText = t => {
      if (!t) return false;
      const low = t.toLowerCase();
      if (exact.has(low) || exact.has(t)) return true;
      if (t.length <= 8 &&
          (t.includes('\\u7b7e\\u5230') || low.includes('checkin') ||
           low.includes('check in') || low.includes('sign in'))) return true;
      return false;
    };
    let hit = null, minLen = 1e9;
    for (const el of document.querySelectorAll(
        'button, a, div[role=button], span, [tabindex]')) {
      if (!vis(el)) continue;
      const t = (el.innerText || '').trim();
      if (!isBtnText(t)) continue;
      if (t.length < minLen) { hit = el; minLen = t.length; }
    }
    if (hit) {
      const r = hit.getBoundingClientRect();
      return JSON.stringify({found: true, text: (hit.innerText||'').trim().slice(0,40),
                             x: r.x + r.width/2, y: r.y + r.height/2,
                             tag: hit.tagName, cls: (hit.className||'').toString().slice(0,50)});
    }
    hit = [...document.querySelectorAll('[aria-label]')].filter(vis)
      .find(x => isBtnText((x.getAttribute('aria-label')||'').trim()));
    if (hit) {
      const r = hit.getBoundingClientRect();
      return JSON.stringify({found: true, text: hit.getAttribute('aria-label').slice(0,40),
                             x: r.x + r.width/2, y: r.y + r.height/2,
                             tag: hit.tagName, aria: true});
    }
    return JSON.stringify({found: false});
  })()
"""


async def _cdp_click(port_module_name: str, url_fn_name: str,
                     pre_click_css: str | None = None) -> dict:
    """CDP 附加 → 搜索签到按钮 → 真鼠标点击。

    两段式(trae): 首轮搜索无签到按钮时, 先点 pre_click_css 入口
    (顶栏 Credits)展开积分面板, 再搜一轮。
    """
    import importlib
    import inspect
    mod = importlib.import_module(port_module_name)
    url_fn = getattr(mod, url_fn_name)

    if inspect.iscoroutinefunction(url_fn):
        url = await url_fn()
    else:
        url = url_fn()

    import websockets
    async with websockets.connect(url, open_timeout=10,
                                  max_size=20 * 1024 * 1024) as ws:
        eid = [0]

        async def call(method, params=None):
            eid[0] += 1
            await ws.send(json.dumps({"id": eid[0], "method": method,
                                      "params": params or {}}))
            while True:
                m = json.loads(await asyncio.wait_for(ws.recv(), timeout=20))
                if m.get("id") == eid[0]:
                    res = (m.get("result") or {}).get("result", {})
                    if res.get("subtype") == "error":
                        raise RuntimeError(str(res.get("description"))[:150])
                    return res.get("value")

        # 确保窗口前台(Electron 真鼠标需要)
        try:
            await call("Page.bringToFront")
        except Exception:
            pass
        await asyncio.sleep(0.5)

        async def search():
            raw = await call("Runtime.evaluate",
                             {"expression": CHECKIN_FIND_JS,
                              "returnByValue": True})
            return json.loads(raw or "{}")

        async def click(pt):
            for ev in ("mousePressed", "mouseReleased"):
                await call("Input.dispatchMouseEvent",
                           {"type": ev, "x": pt["x"], "y": pt["y"],
                            "button": "left", "clickCount": 1})

        pt = await search()
        opened_panel = False
        if not pt.get("found") and pre_click_css:
            # 第一段: 点开签到面板入口
            open_js = """
              (() => {
                const el = document.querySelector(%s);
                if (!el) return JSON.stringify({found: false});
                const r = el.getBoundingClientRect();
                return JSON.stringify({found: true,
                                       x: r.x + r.width/2, y: r.y + r.height/2});
              })()
            """ % json.dumps(pre_click_css)
            raw = await call("Runtime.evaluate",
                             {"expression": open_js, "returnByValue": True})
            gate = json.loads(raw or "{}")
            if not gate.get("found"):
                return {"ok": False, "reason": "签到入口不存在: " + pre_click_css}
            await click(gate)
            await asyncio.sleep(2)
            opened_panel = True
            pt = await search()
        if not pt.get("found"):
            return {"ok": False,
                    "reason": "未找到签到按钮" + ("(面板已展开)" if opened_panel else "")}

        await click(pt)
        await asyncio.sleep(3)

        # 验证: 重新搜索, 按钮变为「已签到/已领取/已完成」才算成功。
        # v2.10(2026-12-05) 修假阳性: 旧逻辑"点到按钮即 ok=True", 豆包
        # 服务端 710010702 时按钮文案不变, 12-05 16:52 台账被误记为
        # ok=True(after=立即签到)。点击未确认一律按失败处理。
        pt2 = await search()
        after_txt = (pt2.get("text") or "").strip()
        confirmed = any(k in after_txt for k in ("已签到", "已领取", "已完成"))
        if not confirmed:
            return {"ok": False, "clicked": pt.get("text", "")[:30],
                    "after": after_txt[:30], "already": False,
                    "via": "panel" if opened_panel else "direct",
                    "reason": "clicked_but_unconfirmed(按钮未变为已签到)"}
        return {"ok": True, "clicked": pt.get("text", "")[:30],
                "after": after_txt[:30], "already": "已签到" in after_txt,
                "via": "panel" if opened_panel else "direct"}


def ui_checkin(agent: str, quiet: bool = False) -> dict:
    """入口: 优先专用通道(doubao 接口型 / trae 头像菜单真点击,
    2026-12-01 均实测通过), 失败回落通用 CDP UI 点击。

    quiet=True(定时签到): 只走不需要抢焦点的通道(API/IPC/后台 CDP),
    不点会置前的 UI 路径; 宁可失败留台账, 也不打断用户正在做的事。
    """
    cfg = AGENTS.get(agent)
    if not cfg:
        return {"ok": False, "error": f"不支持的执行体: {agent}"}

    # 专用通道: 零额度、零聊天、确定性最高
    dedicated = {"doubao": "doubao_driver", "doubaowork": "doubaowork_driver",
                 "trae": "trae_driver", "workbuddy": "workbuddy_api"}
    mod_name = dedicated.get(agent)
    if mod_name:
        try:
            import importlib
            import inspect
            mod = importlib.import_module(mod_name)
            fn = getattr(mod, "checkin")
            try:
                accepts = "quiet" in inspect.signature(fn).parameters
            except Exception:
                accepts = False
            r = fn(quiet=quiet) if accepts else fn()
            if r.get("ok"):
                r["agent"] = agent
                # 保留驱动内部通道(如 trae ipc / doubao ui_click), 便于台账区分
                r.setdefault("via", "dedicated")
                return r
            # 专用驱动已内置自己的 UI 兜底(workbuddy 气泡/trae 头像/
            # doubao 接口+UI)。再走通用「全页搜签到按钮」容易命中聊天记录
            # 里的“签到”文本(2026-12-06 实测 doubao 出现 clicked_but_unconfirmed
            # 的误点), 因此有专用通道时失败即如实返回, 不再通用点击。
            r["agent"] = agent
            return r
        except Exception as exc:
            return {"ok": False, "agent": agent,
                    "error": "dedicated_exc:%s" % str(exc)[:140]}

    if quiet:
        return {"ok": False, "agent": agent, "error": "quiet_unsupported"}

    try:
        result = asyncio.run(_cdp_click(cfg["module"], cfg["url_fn"],
                                        cfg.get("pre_click_css")))
        result["agent"] = agent
        return result
    except Exception as e:
        return {"ok": False, "error": str(e)[:160], "agent": agent}


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("用法: python scripts/ui_checkin.py <trae|doubao|workbuddy|codebuddy>")
        sys.exit(2)
    agent = sys.argv[1].strip().lower()
    r = ui_checkin(agent)
    print(json.dumps(r, ensure_ascii=False, indent=1))
    sys.exit(0 if r.get("ok") else 1)
