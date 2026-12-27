# -*- coding: utf-8 -*-
"""workbuddy_api.py —— WorkBuddy 每日签到(WB 原生通道, 零外部依赖)。

WB 有两套独立的每日奖励(2026-12-01 全链路实测):

【主通道: 成长计划连登】(用户认知中的"签到", 零外部依赖)
  每日签到气泡(.daily-checkin--bubble, shadow DOM)→「立即前往」→
  growth-center iframe(workbuddy.cn/profile/growth-center)打开即
  **自动记录当日连登**(+2 能量 · +1 补签卡 · +1 抽奖), 状态文案
  「本月已连登 N 天」/「当前连续登录天 N」。
  实现: CDP 点气泡按钮(主 DOM shadow) → 等 iframe target 出现 →
  attach 后读连登状态 → 可选点「兑换奖励」。
  2026-12-01 实测: 连登 1 天, 抽奖(1) 入账。

【可选增强: billing 积分签到】(+100 积分/天, 另一套体系)
  协议自 magpie-community/plugins 复刻; 凭据用 magpie browser 登录
  token(plugin-auth.json)。**无 magpie 时自动跳过**, 不影响主通道。
  WB 5.6+ 桌面 auth 文件($wbEncrypted 信封)只有 App 自解, 不可用。

失败语义: 主通道气泡消失时(已 dismiss/已签日)视为已完成, 不算失败。
"""
from __future__ import annotations

import asyncio
import http.client
import json
import os
import ssl
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MAGPIE_AUTH = Path.home() / ".config" / "magpie" / "plugin-auth.json"

WB_HOST = "copilot.tencent.com"   # billing endpoint(字面常量)
PATH_STATUS = "/v2/billing/meter/checkin-activity-status"
PATH_CHECKIN = "/v2/billing/meter/daily-checkin"
UA_APP = "WorkBuddy/5.9.3"
WB_CDP_PORT = 9222

# 气泡「立即前往」按钮(主 DOM shadow)点击
_JS_CLICK_GO = r"""
  (() => {
    const slot = document.querySelector('.daily-checkin--bubble .wb-slot');
    if (!slot || !slot.shadowRoot) return JSON.stringify({found: false});
    const hits = [];
    const walk = (root, depth) => {
      if (depth > 8) return;
      for (const el of root.querySelectorAll('*')) {
        if (el.shadowRoot) walk(el.shadowRoot, depth + 1);
        const own = [...el.childNodes].filter(n => n.nodeType === 3)
          .map(n => n.textContent.trim()).join('');
        if (own === '立即前往') {
          const r = el.getBoundingClientRect();
          hits.push({x: Math.round(r.x + r.width/2),
                     y: Math.round(r.y + r.height/2)});
        }
      }
    };
    walk(slot.shadowRoot, 0);
    return JSON.stringify({found: hits.length > 0, hit: hits[0] || null});
  })()
"""

# 连登状态读取(growth-center iframe 上下文)
_JS_STREAK_READ = r"""
  (() => {
    const t = document.body.innerText || "";
    const m1 = t.match(/\u672c\u6708\u5df2\u8fde\u767b\s*(\d+)\s*\u5929/);
    const m2 = t.match(/\u5f53\u524d\u8fde\u7eed\u767b\u5f55\u5929[^0-9]*(\d+)/);
    const lottery = /\u62bd\u5956\s*\((\d+)\)/.exec(t);
    return JSON.stringify({
      month_streak: m1 ? Number(m1[1]) : null,
      cur_streak: m2 ? Number(m2[1]) : null,
      lottery: lottery ? Number(lottery[1]) : null});
  })()
"""


def _dbg(msg: str) -> None:
    try:
        from cdp_driver import _dbg
        _dbg("wb-api: %s" % msg)
    except Exception:
        pass


def _main_page_url():
    import http.client
    conn = http.client.HTTPConnection("127.0.0.1", WB_CDP_PORT, timeout=5)
    conn.request("GET", "/json/list")
    pages = json.loads(conn.getresponse().read().decode("utf-8", "replace"))
    conn.close()
    for p in pages:
        if p.get("type") == "page" and "WorkBuddy" in (p.get("title") or ""):
            return p["webSocketDebuggerUrl"]
    for p in pages:
        if p.get("type") == "page" and p.get("webSocketDebuggerUrl"):
            return p["webSocketDebuggerUrl"]
    raise RuntimeError("WB 无可驱动页面")


def _growth_iframe_url(timeout_s: float = 8.0):
    import http.client
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            conn = http.client.HTTPConnection("127.0.0.1", WB_CDP_PORT,
                                              timeout=5)
            conn.request("GET", "/json/list")
            pages = json.loads(conn.getresponse().read().decode("utf-8",
                                                                "replace"))
            conn.close()
            for p in pages:
                if (p.get("type") == "iframe"
                        and "growth-center" in (p.get("url") or "")):
                    return p["webSocketDebuggerUrl"]
        except Exception:
            pass
        time.sleep(1)
    return None


async def _native_checkin_async() -> dict:
    import websockets
    url = _main_page_url()
    async with websockets.connect(url, open_timeout=10,
                                  max_size=20 * 1024 * 1024) as ws:
        eid = [0]

        async def call(method, params=None):
            eid[0] += 1
            await ws.send(json.dumps({"id": eid[0], "method": method,
                                      "params": params or {}}))
            while True:
                m = json.loads(await asyncio.wait_for(ws.recv(), timeout=25))
                if m.get("id") == eid[0]:
                    res = (m.get("result") or {}).get("result", {})
                    if res.get("subtype") == "error":
                        raise RuntimeError(str(res.get("description"))[:150])
                    return res.get("value")

        raw = await call("Runtime.evaluate",
                         {"expression": _JS_CLICK_GO,
                          "returnByValue": True})
        g = json.loads(raw.get("value") if isinstance(raw, dict) else raw)
        if not g.get("found"):
            # v2.9 修正(2026-12-03): 气泡不在 ≠ 已签! 气泡只在启动时段弹,
            # 弹过/dismiss/未弹都可能。不再误报 already —— 如实报需 UI 确认
            # (连登确认依赖成长中心打开, billing 通道可独立签 +100 积分)。
            return {"ok": False,
                    "err": "bubble_absent(气泡未弹, 连登未确认——billing 通道可独立签)",
                    "need_ui": True}
        # 2026-12-15: 不再 Page.bringToFront —— 定时签到不应抢用户焦点。
        # CDP Input 事件直接投递给页面, 不需要 OS 前台。
        for evn in ("mousePressed", "mouseReleased"):
            await call("Input.dispatchMouseEvent",
                       {"type": evn, "x": g["hit"]["x"], "y": g["hit"]["y"],
                        "button": "left", "clickCount": 1})

    # 等 growth-center iframe 出现并读连登状态
    iframe_url = _growth_iframe_url()
    if not iframe_url:
        return {"ok": False, "err": "growth_iframe_not_open"}
    async with websockets.connect(iframe_url, open_timeout=10,
                                  max_size=20 * 1024 * 1024) as ws:
        eid = [0]

        async def call2(method, params=None):
            eid[0] += 1
            await ws.send(json.dumps({"id": eid[0], "method": method,
                                      "params": params or {}}))
            while True:
                m = json.loads(await asyncio.wait_for(ws.recv(), timeout=25))
                if m.get("id") == eid[0]:
                    res = (m.get("result") or {}).get("result", {})
                    return res.get("value")

        # 等页面 ready + 文本就绪
        streak = None
        for _ in range(8):
            await asyncio.sleep(1.2)
            raw = await call2("Runtime.evaluate",
                              {"expression": _JS_STREAK_READ,
                               "returnByValue": True})
            streak = json.loads(raw.get("value") if isinstance(raw, dict)
                                else raw)
            if streak.get("month_streak") is not None:
                break
    if streak is None or streak.get("month_streak") is None:
        return {"ok": False, "err": "streak_unreadable"}
    return {"ok": True, "already": False, "via": "growth_center",
            "month_streak": streak.get("month_streak"),
            "cur_streak": streak.get("cur_streak"),
            "lottery": streak.get("lottery"),
            "note": "成长中心打开即记当日连登(+能量+补签卡+抽奖)"}


def checkin_native(quiet: bool = False) -> dict:
    """主通道: WB 原生签到气泡 → 成长中心连登(零外部依赖)。"""
    try:
        # v2.8: WB 未运行时先拉起(每日签到时 WB 可能被用户关闭)
        import cdp_driver
        if not cdp_driver.cdp_alive():
            if quiet:
                # 定时签到不主动拉起(拉起会把窗口弹到前台)
                return {"ok": False, "err": "not_running_quiet"}
            cdp_driver.ensure_wb()
    except Exception:
        pass
    try:
        return asyncio.run(_native_checkin_async())
    except Exception as exc:
        return {"ok": False, "err": "native_exc:%s" % str(exc)[:120]}


# ---------------- 可选增强: billing 积分签到(magpie token) ----------------

def _load_auth() -> dict | None:
    try:
        d = json.loads(MAGPIE_AUTH.read_text(encoding="utf-8"))
        a = d.get("workbuddy") or {}
    except Exception:
        return None
    token, uid = a.get("access"), a.get("uid")
    if not token or not uid:
        return None
    exp = a.get("expires") or 0
    if exp and exp < time.time() * 1000:
        return None
    return {"token": token, "uid": uid,
            "domain": a.get("domain") or WB_HOST}


def _post(path: str, a: dict, timeout: float = 20.0):
    ctx = ssl.create_default_context()
    conn = http.client.HTTPSConnection(WB_HOST, timeout=timeout, context=ctx)
    try:
        conn.request("POST", path, body=json.dumps({}), headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": UA_APP,
            "Authorization": "Bearer " + a["token"],
            "X-User-Id": a["uid"],
            "X-Domain": a["domain"],
            "X-Product": "SaaS",
            "X-IDE-Type": "WorkBuddy",
        })
        resp = conn.getresponse()
        return resp.status, json.loads(resp.read().decode("utf-8", "replace"))
    finally:
        conn.close()


def billing_enabled() -> bool:
    """可选的 Magpie-token billing 增强：仅当本机已存在 Magpie 授权时才生效。

    不要求用户安装/登录 Magpie、不创建凭据；无 Magpie 时自动跳过并走官方
    客户端原生连登（含自动唤醒最小化拉起）。如需完全禁用可设
    BOTCABIN_ENABLE_MAGPIE_BILLING=0。
    """
    return str(os.environ.get("BOTCABIN_ENABLE_MAGPIE_BILLING", "1")
               ).strip().lower() not in ("0", "false", "off", "no", "disable")


def checkin_billing() -> dict:
    """可选增强: billing 积分签到(+100 积分/天)。仅在本机已有 Magpie 授权时生效；
    无 Magpie 授权自动跳过（不是必需依赖，也不默认向用户索取 Magpie 登录）。"""
    if not billing_enabled():
        return {"ok": True, "skipped": True,
                "note": "disabled_by_default(no_magpie_dependency)"}
    a = _load_auth()
    if not a:
        return {"ok": True, "skipped": True,
                "note": "no_magpie_auth(主通道不受影响)"}
    try:
        st, data = _post(PATH_STATUS, a)
    except Exception as exc:
        return {"ok": True, "skipped": True,
                "note": "status_exc:%s" % str(exc)[:80]}
    if st != 200:
        return {"ok": True, "skipped": True, "note": "status_http_%d" % st}
    d = data.get("data") or {}
    if data.get("code") == 1001 or not d.get("active"):
        return {"ok": True, "skipped": True, "note": "no_activity"}
    if d.get("today_checked_in"):
        return {"ok": True, "already": True, "credit": d.get("today_credit"),
                "streak": d.get("streak_days")}
    time.sleep(1)
    try:
        st, data = _post(PATH_CHECKIN, a)
    except Exception as exc:
        return {"ok": True, "skipped": True,
                "note": "checkin_exc:%s" % str(exc)[:80]}
    code = data.get("code")
    dd = data.get("data") or {}
    if st == 200 and code == 0:
        return {"ok": True, "already": False, "credit": dd.get("credit"),
                "streak": dd.get("streak_days")}
    if code == 1001:
        return {"ok": True, "already": True}
    return {"ok": True, "skipped": True,
            "note": "code_%s" % code}


def checkin(quiet: bool = False) -> dict:
    """统一入口: 主通道(原生连登)必做 + billing 积分(可选)顺带。

    2026-12-06: billing 是独立有效通道(+100 积分/天)。原生气泡只在启动
    时段弹, 未弹时旧逻辑返回 ok=False, 导致自主签到任务误判失败并回落到
    聊天派发(多绕一圈 LLM)。billing 已签/新签即视为今日签到完成。
    quiet=True: 定时签到不置前窗口。
    """
    r = checkin_native(quiet=quiet)
    b = checkin_billing()
    if b.get("skipped"):
        r["billing"] = "skipped"
    elif b.get("ok"):
        r["billing"] = ("already:%s" % b.get("credit") if b.get("already")
                        else "claimed:%s" % b.get("credit"))
        if not r.get("ok"):
            r = {"ok": True, "already": bool(b.get("already")),
                 "via": "billing", "credit": b.get("credit"),
                 "streak": b.get("streak"),
                 "note": "billing 通道已完成(+%s); native:%s"
                         % (b.get("credit"),
                            str(r.get("err") or r.get("reason"))[:60])}
    else:
        r["billing"] = "fail:%s" % str(b.get("err"))[:40]
    return r


def checkin_status() -> dict:
    """读 billing 活动状态(verify_claims 用)。"""
    a = _load_auth()
    if not a:
        return {"ok": False, "err": "no_billing_auth"}
    try:
        st, data = _post(PATH_STATUS, a)
    except Exception as exc:
        return {"ok": False, "err": "status_exc:%s" % str(exc)[:100]}
    if st != 200:
        return {"ok": False, "err": "status_http_%d" % st}
    d = data.get("data") or {}
    return {"ok": True, "active": bool(d.get("active")),
            "checked_in": bool(d.get("today_checked_in")),
            "streak": d.get("streak_days"),
            "daily_credit": d.get("daily_credit") or d.get("today_credit")}


if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if len(sys.argv) > 1 and sys.argv[1] == "status":
        print(json.dumps(checkin_status(), ensure_ascii=False))
    elif len(sys.argv) > 1 and sys.argv[1] == "native":
        print(json.dumps(checkin_native(), ensure_ascii=False))
    else:
        print(json.dumps(checkin(), ensure_ascii=False))
