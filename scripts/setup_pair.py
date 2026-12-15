# -*- coding: utf-8 -*-
"""配对核销:拿配对码到商店换正式令牌,写进本机配置,让守护切到隧道模式。

用法(通常由 WorkBuddy 照 SKILL.md 执行,用户只负责把听到的配对码说出来):
  python scripts/setup_pair.py --code 8432
  python scripts/setup_pair.py --code 8432 --store http://127.0.0.1:8899
  python scripts/setup_pair.py --token <32位随机串>   # 重装同账号:直接复用手里的旧令牌,跳过配对

商店地址不给时,读包里预置的 store.url(打包时由 build_package.py --store 写入)。
成功后 config.json 会有 tunnel_url/store_server/store_token,relay 重启即走隧道模式。
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import task_queue  # noqa: E402  # 只为复用同一 ROOT(config.json 落点)

ROOT = task_queue.ROOT
CONFIG_FILE = ROOT / "config.json"


def default_store() -> str:
    f = ROOT / "store.url"
    if f.exists():
        url = f.read_text(encoding="utf-8").strip()
        if url:
            return url.rstrip("/")
    return ""


def redeem(store: str, code: str) -> tuple:
    """核销配对码:主/备双地址回退。返回 (store_used, resp)。

    主(store.url 域名)连接 3 秒不通或 5 秒无响应即切备
    (<backup-store-host>);备用成功后下次仍先试主(封锁解除自动回)。
    """
    import netaddr
    from netutil import USER_AGENT

    return netaddr.post_json_failover(
        store, "/api/pair/redeem", {"code": code}, user_agent=USER_AGENT)


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="xiaozhi-bridge 配对核销")
    ap.add_argument("--code", default=None, help="设备语音念出来的配对码")
    ap.add_argument("--token", default=None, help="已有正式令牌(重装同账号时直录,跳过配对)")
    ap.add_argument("--agent", default="agent-001", help="智能体编号(--token 模式用)")
    ap.add_argument("--store", default=None, help="商店地址;不给则读包内 store.url")
    args = ap.parse_args()

    store = (args.store or default_store()).rstrip("/")
    if not store:
        print("[pair] 缺少商店地址:请用 --store 指定,或确认包里有 store.url")
        sys.exit(1)

    if args.token:
        token = args.token.strip()
        ws_base = store.replace("https://", "wss://", 1).replace("http://", "ws://", 1)
        resp = {"ok": True, "token": token, "agent_id": args.agent,
                "bridge_url": f"{ws_base}/bridge/{token}"}
        print(f"[pair] 直录已有令牌({token[:8]}…),跳过配对核销。")
    else:
        if not args.code:
            print("[pair] 需要 --code(设备念出的配对码)或 --token(已有令牌直录)")
            sys.exit(1)
        print(f"[pair] 向 {store} 核销配对码 {args.code} …")
        try:
            store_used, resp = redeem(store, args.code)
            if store_used.rstrip("/") != store.rstrip("/"):
                print(f"[pair] 主地址不通,已自动切换备用地址:{store_used}")
        except Exception as e:
            print(f"[pair] 核销失败(网络/服务端):{e}")
            sys.exit(1)
        if not resp.get("ok"):
            print(f"[pair] 核销被拒:{resp.get('message', '未知原因')}")
            sys.exit(2)

    cfg = {}
    if CONFIG_FILE.exists():
        try:
            cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception:
            cfg = {}
    cfg["mode"] = "tunnel"
    cfg["tunnel_url"] = resp["bridge_url"]
    cfg["store_server"] = store
    cfg["store_token"] = resp["token"]
    cfg["agent_id"] = resp.get("agent_id", "")
    cfg["paired_ts"] = __import__("time").time()
    CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_FILE.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")

    print("[pair] 配对成功!已写入本机配置(隧道模式)。")
    print(f"       智能体:{cfg['agent_id']}")
    print(f"       隧道:{cfg['tunnel_url']}")
    print("       下一步:重启守护(重跑 install_setup.py 或重启 relay),然后对小智说句话试试。")


if __name__ == "__main__":
    main()
