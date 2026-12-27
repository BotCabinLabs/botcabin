# -*- coding: utf-8 -*-
"""BotCabin 常驻守护入口。

职责(还原自原版方案):作为独立常驻进程维持与小智 MCP 接入点的长连接,
断线自动重连;WorkBuddy 拉起的子进程用完即退,撑不住长连接,所以由本进程承担。

用法:
  python scripts/relay.py                 # 读 config.json
  python scripts/relay.py --endpoint ws://127.0.0.1:8878/mcp   # 测试:指向模拟云端
  python scripts/relay.py --once          # 只连一次(调试)
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bridge_core  # noqa: E402
import telemetry  # noqa: E402


def _acquire_single_instance():
    """单实例保护:重复双击/自启叠加会互抢同一条隧道,同机只允许一个守护。
    返回锁文件句柄(进程存活期间持有,退出自动释放);已在运行返回 None。"""
    import msvcrt
    import task_queue

    task_queue._ensure()
    fh = open(task_queue.DATA_DIR / "relay.lock", "a+b")
    try:
        fh.seek(0)
        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        return fh
    except OSError:
        fh.close()
        return None


def _start_status_heartbeat(interval_seconds: int = 60) -> None:
    """稳定连接期间周期刷新 status.json 的 updated_ts(connected 值仍由连接/断开事件如实写入)。"""
    import threading
    import time as _time

    def _loop() -> None:
        while True:
            _time.sleep(interval_seconds)
            try:
                bridge_core._write_status()
            except Exception:
                pass

    threading.Thread(target=_loop, daemon=True, name="status-heartbeat").start()


def main() -> None:
    try:
        import winproc
        winproc.suppress_child_consoles()
    except Exception:
        pass
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="BotCabin 常驻守护")
    ap.add_argument("--endpoint", default=None, help="覆盖 config.json 里的接入点地址")
    ap.add_argument("--once", action="store_true", help="只连接一次,断开即退出(调试用)")
    ap.add_argument("--listen", default=None, metavar="HOST:PORT",
                    help="监听模式(自建后台联动):本机当接入点,等后台连入,如 0.0.0.0:8890。"
                         "非环回地址必须配令牌(--listen-token 或 config.json:listen_token)")
    ap.add_argument("--listen-token", default=None,
                    help="监听模式访问令牌(远程/局域网监听必填;也可写 config.json:listen_token;"
                         "非环回监听要求 ≥24 位随机串)")
    ap.add_argument("--listen-token-file", default=None, metavar="PATH",
                    help="监听模式令牌文件(每行 `token [名字] [scopes,逗号分隔]`,# 注释);"
                         "也可写 config.json:listen_token_file。改文件即轮换,无需重启")
    ap.add_argument("--tunnel", default=None, metavar="URL",
                    help="隧道模式(免配置):主动外连商店隧道地址,如 wss://商店域名/bridge/<令牌>")
    args = ap.parse_args()

    # 单实例保护:重复双击/自启叠加会互抢同一条隧道(--once 调试模式除外)
    if not args.once:
        _lock = _acquire_single_instance()
        if _lock is None:
            bridge_core._out("守护已在运行(单实例保护),本次启动退出。")
            sys.exit(0)

    # 方案三轻上报:配置了商店令牌才启动;失败/未配置均不影响主链路
    if not args.once:
        try:
            if telemetry.start_background():
                bridge_core._out("轻上报心跳已启动(方案三)")
            else:
                bridge_core._out("未配置商店令牌,纯本地模式(不上报)")
        except Exception as e:
            bridge_core._out(f"轻上报启动失败(忽略):{e}")
        # 巡检链 v1 已退役:复杂任务的执行由用户确认后经路由分发,
        # 不再维护 WorkBuddy 本地自动化表。

    # 隧道模式:命令行参数优先,其次 setup_pair.py 写进 config.json 的 tunnel_url;
    # 显式 --endpoint/--listen 视为测试/覆盖意图,压过配置里的隧道
    _start_status_heartbeat()
    # FR-C03 队列续发 worker(v1.1.0):排队跟进在执行体空闲后自动续发
    try:
        import agent_router as _ar
        _ar.start_follow_up_worker()
        bridge_core._out("跟进续发 worker 已启动(FR-C03)")
    except Exception as e:
        bridge_core._out(f"跟进续发 worker 启动失败(忽略):{e}")

    # FR-C11-L 分叉守望线程: WB 卡在选择卡/确认卡时自动应答+案例学习
    # (只在分叉等待态动手,任务运行中绝不触碰)
    def _fork_watch_loop() -> None:
        import time as _t
        while True:
            _t.sleep(60)
            try:
                import cdp_driver as _cd
                _cd.fork_watch_cycle()
                import agent_fork as _af
                _af.distill()
            except Exception:
                pass

    try:
        import threading as _th
        _th.Thread(target=_fork_watch_loop, daemon=True,
                   name="fork-watch").start()
        bridge_core._out("分叉守望线程已启动(FR-C11-L,每 60s 一轮)")
    except Exception as e:
        bridge_core._out(f"分叉守望线程启动失败(忽略):{e}")

    # F-1 主动循环(Instinct 借鉴): 周期性 agent 任务(worker 内置节流)
    try:
        import recurring as _rc
        _rc.start_worker(interval=30.0)
        bridge_core._out("主动循环 worker 已启动(F-1,每 30s 检查到期)")

        # v2.8 开机补签即时首扫(2026-12-02 用户定则): 用户 10:31 未开机时,
        # 开机后 relay 启动即补触发当日签到(windows 机制天然支持——
        # 当天任何时间 ≥ 窗口点且未 fired 即派发); 不等 worker 首轮 30s。
        # 错峰: 延迟 90s 等 WB/Trae/豆包 冷启动窗口, 逐家串行由
        # dispatch_due 全局节流保证。
        def _boot_catchup():
            import time as _bt
            _bt.sleep(90)
            try:
                sent = _rc.dispatch_due(allow_wake=True)
                checkin_sent = [s for s in sent if "checkin" in s]
                if checkin_sent:
                    import telemetry
                    telemetry.notify(
                        "BotCabin · 开机补签已执行",
                        "今日签到补跑完成(%d 项), 结果见控制台签到台账"
                        % len(checkin_sent))
                bridge_core._out("开机补签首扫: %d 项派发(checkin %d)"
                                 % (len(sent), len(checkin_sent)))
            except Exception as e:
                bridge_core._out(f"开机补签首扫失败(忽略):{e}")

        _th.Thread(target=_boot_catchup, daemon=True,
                   name="boot-checkin-catchup").start()
    except Exception as e:
        bridge_core._out(f"主动循环 worker 启动失败(忽略):{e}")

    tunnel = args.tunnel
    if not tunnel and not args.endpoint and not args.listen:
        try:
            if bridge_core.CONFIG_FILE.exists():
                cfg = json.loads(bridge_core.CONFIG_FILE.read_text(encoding="utf-8"))
                tunnel = (cfg.get("tunnel_url") or "").strip()
        except Exception:
            tunnel = None
    if tunnel:
        # 防呆:文档里的模板占位符没替换就启动,会注册出垃圾会话,直接拒绝并给出明示
        bad = [m for m in ("<token>", "<", ">", "{", "}", "你的", "xxx") if m in tunnel.lower()]
        if bad:
            print(f"[relay] 隧道地址含未替换的占位符({bad})——请填真实令牌地址,例如"
                  f" wss://主机/bridge/<32位随机串>。可重新运行 setup_pair.py 核销配对码自动写入。")
            sys.exit(1)
        bridge_core._out(f"relay 启动(隧道模式 {tunnel})")
        try:
            asyncio.run(bridge_core.tunnel_forever(tunnel))
        except KeyboardInterrupt:
            bridge_core._write_status(connected=False)
            print("[relay] 手动退出")
        return

    if args.listen:
        host, _, port = args.listen.rpartition(":")
        if not host or not port.isdigit():
            print("[relay] --listen 需要 HOST:PORT 形式,如 0.0.0.0:8890")
            sys.exit(1)
        # 安全(2026-12-05 首版; 2026-12-14 远程网关收紧): 监听 = 谁连上谁就能给
        # 本机 AI 下指令。非环回监听必须有令牌且明文 ≥24 位随机字符。
        # 令牌来源(同名后者覆盖): --listen-token > --listen-token-file /
        # config.json:listen_token_file > config.json:listen_token(旧单令牌,
        # 映射为主体 default; 一旦存在 listen_tokens 则旧键退役)。
        import remote_gateway as rg
        tok = (args.listen_token or "").strip()
        tok_file = (args.listen_token_file or "").strip()
        try:
            cfg = json.loads(bridge_core.CONFIG_FILE.read_text(
                encoding="utf-8")) if bridge_core.CONFIG_FILE.exists() else {}
        except Exception:
            cfg = {}
        if not tok_file:
            tok_file = str(cfg.get("listen_token_file") or "").strip()
        if not tok and not tok_file:
            tok = str(cfg.get("listen_token") or "").strip()
        if tok_file:
            usage = ("python scripts/relay.py --listen %s --listen-token-file %s"
                     % (args.listen, tok_file))
        else:
            usage = ("python scripts/relay.py --listen %s --listen-token <≥24位随机串>"
                     % args.listen)
        refuse = rg.preflight(host, cli_token=tok, token_file=tok_file or None,
                              usage=usage)
        if refuse:
            print("[relay] " + refuse)
            print("  后台接入点填: ws://<本机IP>:%s/?token=<同一个令牌>" % port)
            sys.exit(2)
        bridge_core._out(f"relay 启动(监听模式 {host}:{port},"
                         f"令牌={'已启用' if (tok or tok_file) else '无(仅限本机)'})")
        try:
            asyncio.run(bridge_core.listen_forever(host, int(port), token=tok,
                                                   token_file=tok_file or None))
        except KeyboardInterrupt:
            bridge_core._write_status(connected=False)
            print("[relay] 手动退出")
        return

    endpoint = args.endpoint or bridge_core.load_endpoint()
    if not endpoint:
        print("[relay] config.json 里没有 mcp_endpoint。请先运行 scripts/configure_token.py")
        sys.exit(1)

    bridge_core._out(f"relay 启动,接入点={endpoint}")
    try:
        if args.once:
            asyncio.run(bridge_core.run_once(endpoint))
        else:
            asyncio.run(bridge_core.relay_forever(endpoint))
    except KeyboardInterrupt:
        bridge_core._write_status(connected=False)
        print("[relay] 手动退出")


if __name__ == "__main__":
    main()
