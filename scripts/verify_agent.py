# -*- coding: utf-8 -*-
"""verify_agent.py —— 执行体验收(标准化一致性闸门,内置自修复)。

两种用法:
  CLI:    python scripts/verify_agent.py <name>      # 单个验收
  库调用:  from verify_agent import verify
          result = verify("workbuddy")   # -> {ok, stages, name, fail?, self_heal?}

五阶段(每阶段失败即停,报告指明改哪个字段/怎么改):
  1 发现   exe 存在/端口配置
  2 启动   ensure() 后 CDP 就绪
  3 投递   真发一条最小任务("只回答数字 8")
  4 收集   回复非空且含 8
  5 路由   自然语言点名能命中该执行体

自修复(纠错机制通道①, 2026-11-30): ui 类失败自动尝试修复动作
(面板恢复/重启)后重验一次;仍败才如实上报(分类已落账 agent_errors)。
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

PROBE_TASK = "连通测试,只回答数字 8,不要做别的。"
EXPECT_TOKEN = "8"


def verify(name: str, verbose: bool = False, _retried: bool = False,
           _drv=None) -> dict:
    """验收单个执行体,返回 {ok, name, stages, fail?, self_heal?}。"""
    res = {"name": name, "ok": False, "stages": [], "fail": None}
    drv = _drv

    def stage(n, label, ok, detail=""):
        res["stages"].append({"n": n, "label": label, "ok": bool(ok),
                              "detail": detail[:160]})
        if verbose:
            print("  %s [%d/%d] %s %s" % ("✓" if ok else "✗", n, 5, label,
                                          detail[:120]), flush=True)
        return ok

    def fail(stage_n, label, why, field, how):
        res["fail"] = {"stage": stage_n, "label": label, "why": why[:160],
                       "field": field, "how": how[:240]}
        try:
            import agent_errors
            agent_errors.record_health(name, False, why, source="verify")
        except Exception:
            pass

    import agent_router as ar

    reg = ar._registry().get(name)
    if not reg:
        fail(0, "注册", "未找到已安装的执行体「%s」" % name, "plugins/",
             "plugins/ 里应有 <name>.plugin.json;或先跑向导 import_agent.py")
        return res

    # ---- 1 发现 ----
    exe_list = (reg.get("cdp") or {}).get("exe_candidates") or []
    if exe_list and not any(Path(p).exists() for p in exe_list):
        fail(1, "发现", "exe_candidates 都不存在: %s" % exe_list,
             "cdp.exe_candidates",
             "填应用主程序 exe 完整路径(exe 常有双名,如 CodeBuddy CN.exe)")
        return res
    stage(1, "发现", True, "port=%s" % (reg.get("cdp") or {}).get("port", "?"))

    # ---- 2 启动 ----
    try:
        if reg.get("plugin"):
            import agent_plugin
            mod = agent_plugin.driver_module_name(reg)
            if mod:
                import importlib
                drv = importlib.import_module(mod)
            else:
                from cdp_generic_driver import get_driver
                drv = get_driver(reg)
        else:
            import importlib
            d = reg.get("driver") or "cdp"
            if d.startswith("module:"):
                drv = importlib.import_module(d.split("module:", 1)[1])
            else:
                drv = importlib.import_module(
                    {"cdp": "cdp_driver", "trae": "trae_driver",
                     "qoder": "qoder_driver", "doubao": "doubao_driver",
                     "cb": "codebuddy_driver",
                     "openai_compat": "openai_compat_driver",
                     }.get(d, "cdp_driver"))
    except Exception as e:
        fail(2, "启动", "驱动加载失败: %s" % str(e)[:120], "driver",
             "generic_cdp 免代码;自定义 module 须在 scripts/ 且实现完整管线")
        return res
    try:
        st = drv.ensure() if hasattr(drv, "ensure") else "assumed"
        stage(2, "启动", True, str(st))
    except Exception as e:
        msg = str(e)
        if "登录" in msg or "login" in msg.lower():
            fail(2, "启动", "应用停在登录墙: %s" % msg[:100], "(界面状态)",
                 "先手动登录一次(登录态保留)再验收")
        elif "exe" in msg.lower() or "可执行" in msg:
            fail(2, "启动", msg[:120], "cdp.exe_candidates",
                 "填对主程序 exe 路径(双名问题)")
        else:
            fail(2, "启动", msg[:140], "cdp.port/process_name",
                 "端口占用就换;进程名不符就改;应用秒退是应用问题先修复")
        return res

    # ---- 3+4 投递+收集 ----
    fn = None
    if reg.get("driver") == "cdp":
        fn = lambda text, timeout=90.0: drv.deliver_and_collect(
            text, timeout=timeout, task_text=text)
    elif hasattr(drv, "send_and_collect"):
        fn = drv.send_and_collect
    elif hasattr(drv, "get_driver"):
        fn = getattr(drv.get_driver(reg), "send_and_collect", None)
    if fn is None:
        fail(3, "投递", "驱动缺少收发函数", "driver",
             "generic_cdp 自带;自定义模块须实现 send_and_collect")
        return res
    t0 = time.time()
    try:
        reply = (fn(PROBE_TASK, timeout=90.0) or "").strip()
    except Exception as e:
        msg = str(e)
        if "发送未生效" in msg or "编辑器" in msg:
            fail(3, "投递", msg[:140],
                 "cdp.input_selector / send_mode / real_mouse",
                 "选择器不对→devtools 查真实 selector;发不出去→"
                 "send_mode 改 real_mouse(框架校验 isTrusted)")
        elif "未就绪" in msg or "面板" in msg:
            fail(3, "投递", msg[:140], "(界面状态)",
                 "应用停在欢迎页/登录墙——打开到聊天界面再验收")
        else:
            fail(3, "投递/收集", msg[:140], "cdp.*",
                 "按报错对应 manifest 字段;不确定把完整报错发桥侧")
        return _self_heal(res, name, drv, verbose, _retried)
    dt = round(time.time() - t0, 1)
    if EXPECT_TOKEN not in reply:
        fail(4, "收集", "回复 %d 字符但未含「%s」(可能 UI 噪声污染或收集域错)"
             % (len(reply), EXPECT_TOKEN), "收集域",
             "若尾部是纯正文则放宽判定;否则报桥侧调该应用收集选择器")
        res["reply_tail"] = reply[-160:]
        return _self_heal(res, name, drv, verbose, _retried)
    stage(3, "投递", True, "%.1fs" % dt)
    stage(4, "收集", True, "命中「%s」" % EXPECT_TOKEN)

    # ---- 5 路由 ----
    zh = (reg.get("match") or {}).get("zh") or [name]
    hit = ar._infer_agent("用%s 帮我测试" % zh[0])
    if hit != name:
        fail(5, "路由", "「用%s」命中 %s 而非 %s" % (zh[0], hit, name),
             "match.zh/en", "把中文叫法写进 match.zh;en 放英文名")
        return res
    stage(5, "路由", True, hit)

    res["ok"] = True
    try:
        import agent_errors
        agent_errors.record_health(name, True, source="verify")
    except Exception:
        pass
    return res


def _self_heal(res: dict, name: str, drv, verbose: bool,
               _retried: bool) -> dict:
    """纠错通道①(自修复): ui 类失败→修复动作→重验一次;仍败才上报。

    修复动作: CB 面板恢复(_open_chat_view) / 通用重启(ensure)。
    env/flow/framework 类不经此路(env 需人,flow 已接状态机,framework 上报)。
    """
    f = res.get("fail") or {}
    if _retried or not f:
        return res
    try:
        import agent_errors
        err = agent_errors.classify(f.get("why", "") + " " + f.get("field", ""))
        if err.get("category") != "ui":
            return res
        if verbose:
            print("  ↻ 自修复尝试(%s)…" % err.get("code"), flush=True)
        if drv is not None and hasattr(drv, "_open_chat_view"):
            import asyncio as _aio
            _aio.run(drv._open_chat_view())
        elif drv is not None and hasattr(drv, "ensure"):
            drv.ensure()
        import time as _t
        _t.sleep(3)
    except Exception:
        pass
    res2 = verify(name, verbose=verbose, _retried=True, _drv=drv)
    res2["self_heal"] = {"attempted": (res.get("fail") or {}).get("label"),
                         "ok": res2["ok"]}
    return res2


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if len(sys.argv) < 2:
        print("用法: python scripts/verify_agent.py <name>")
        sys.exit(2)
    name = sys.argv[1].strip().lower()
    r = verify(name, verbose=True)
    if r.get("fail"):
        f = r["fail"]
        heal = r.get("self_heal") or {}
        if heal:
            print("  (自修复已尝试: %s → %s)" % (
                heal.get("attempted"), "成功" if heal.get("ok") else "仍失败"))
        print("\n✗ [%s] %s" % (f["label"], f["why"]))
        print("  → 改 manifest 字段: %s" % f["field"])
        print("  → 怎么改: %s" % f["how"])
        print("\n== 验收未过: 修复后重跑 python scripts/verify_agent.py %s =="
              % name, flush=True)
        sys.exit(1)
    zh = (agent_router_reg(name).get("match") or {}).get("zh") or [name]
    print("\n== 验收 PASS: %s 已可用(对小智说「用%s 帮我…」) ==" % (name, zh[0]),
          flush=True)
    sys.exit(0)


def agent_router_reg(name: str) -> dict:
    import agent_router as ar
    return ar._registry().get(name) or {}


if __name__ == "__main__":
    main()
