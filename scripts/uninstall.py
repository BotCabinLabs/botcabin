# -*- coding: utf-8 -*-
"""BotCabin 卸载器 —— 与 install_setup.py 对称,七步还原本机:

  1. 暂停两棵 WorkBuddy 配置树里本桥创建/注入的全部自动化行(先停班次,防卸载中再触发)
  2. 结束本桥进程(新版 botcabin / 旧版 xiaozhi-bridge;只认本桥路径,不误伤其他 python)
  3. 删除 HKCU 开机自启项(新版两键 + 旧版两键)
  4. 删除桌面快捷方式「打开控制台」/旧版入口
  5. 从两棵树的 mcp.json 摘除本桥条目(只动自己的条目,其他连接器原样保留)
  6. 移除技能目录 ~/.workbuddy/skills/botcabin(及旧版目录)
  7. 安装目录整体改名为 botcabin.uninstalled-<时刻>(可逆备份;含 config.json/token/队列)

用法:
  python uninstall.py            # 标准卸载(保留改名备份,可随时删掉备份目录)
  python uninstall.py --purge    # 卸载并直接删除备份目录(彻底清盘)

配对令牌在商店服务端不受影响;重装后重新配对即可换绑。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

HOME = Path(os.environ.get("USERPROFILE", str(Path.home())))
TARGET = HOME / "botcabin"
LEGACY_TARGET = HOME / "xiaozhi-bridge"
# winreg 子键路径(相对 HKEY_CURRENT_USER),不带 "HKCU\" 前缀(与安装侧一致)
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
# 新版两键 + 旧版两键(升级残留)都清理
RUN_NAMES = ("botcabin", "botcabin-console",
             "xiaozhi-bridge", "xiaozhi-bridge-console")
MCP_PATHS = [HOME / ".workbuddy-ai" / "mcp.json", HOME / ".workbuddy" / "mcp.json"]
DB_PATHS = [HOME / ".workbuddy-ai" / "workbuddy.db", HOME / ".workbuddy" / "workbuddy.db"]
SKILL_DIRS = [HOME / ".workbuddy" / "skills" / "botcabin",
              HOME / ".workbuddy-ai" / "skills" / "botcabin",
              HOME / ".workbuddy" / "skills" / "xiaozhi-bridge",
              HOME / ".workbuddy-ai" / "skills" / "xiaozhi-bridge"]
OUR_NAMES = ("小智桥守候巡检", "小智巡检", "小智巡检-续", "小智巡检保活",
             "小智设备单条守候巡检", "小智语音任务")
SHORTCUTS = [HOME / "Desktop" / "打开控制台.lnk",
             HOME / "OneDrive" / "Desktop" / "打开控制台.lnk",
             HOME / "Desktop" / "配置小智接入点.lnk",
             HOME / "OneDrive" / "Desktop" / "配置小智接入点.lnk"]


def out(msg: str) -> None:
    print(msg, flush=True)


def _run(cmd: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, encoding="gbk", errors="replace")


def step1_pause_automations() -> int:
    """旧版(v0.8.2 前)巡检自动化残留的清理提示。

    发行包不含直写 automations 的代码;若用户从更早版本升级,
    可能有旧巡检行残留——不在卸载器里写数据库(保持发行包零 DB 操作),
    改为提示用户按需运行主页提供的清理工具(retire_watch.py,不随包)。
    """
    residue = [db for db in DB_PATHS if db.exists()]
    if residue:
        out("[1/7] 检测到 WorkBuddy 数据文件;若自动化列表里有旧版「小智桥守候巡检」残留,")
        out("      请到下载主页获取清理工具(retire_watch.py)运行一次即可,不影响本机其他数据。")
    else:
        out("[1/7] 没有发现需要清理的旧数据")
    return 0


def _our_process(pid_cmd: tuple[int, str]) -> bool:
    """只认本桥安装目录下的 python 入口(relay/连接器/配置页);
    WorkBuddy 会话进程即便引用了桥路径也不动。"""
    cmd = pid_cmd[1].lower()
    if "botcabin" not in cmd and "xiaozhi-bridge" not in cmd:
        return False
    if not any(k in cmd for k in ("relay.py", "connector_server.py", "configure_token.py")):
        return False
    parts = cmd.split()
    first = parts[0].strip('"') if parts else ""
    return "python" in os.path.basename(first)


def step2_kill_processes() -> int:
    r = _run(["powershell", "-NoProfile", "-Command",
              "Get-CimInstance Win32_Process | "
              "Where-Object {$_.CommandLine -like '*botcabin*' -or "
              "$_.CommandLine -like '*xiaozhi-bridge*'} | "
              "ForEach-Object { \"$($_.ProcessId)|$($_.CommandLine)\" }"])
    killed = 0
    for line in (r.stdout or "").splitlines():
        line = line.strip()
        if "|" not in line:
            continue
        pid_s, cmd = line.split("|", 1)
        if not pid_s.isdigit() or not _our_process((int(pid_s), cmd)):
            continue
        k = _run(["taskkill", "/PID", pid_s, "/F"])
        if k.returncode == 0:
            killed += 1
            out(f"[2/7] 已结束进程 {pid_s}({Path(cmd.strip()).name} 等入口)")
    if not killed:
        out("[2/7] 没有正在运行的本桥进程")
    return killed


def step3_unregister_autostart() -> None:
    """HKCU 自启清除用 winreg 直写(与安装侧对称,不依赖外部 reg.exe 进程)。"""
    try:
        import winreg
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE)
        removed = 0
        with key:
            for rn in RUN_NAMES:
                try:
                    winreg.DeleteValue(key, rn)
                    removed += 1
                except FileNotFoundError:
                    pass
        out("[3/7] 开机自启已移除(%d 项)" % removed if removed
            else "[3/7] 自启项本就不存在")
    except OSError as e:
        out(f"[3/7] 自启移除失败(可手动):{e}")


def step3b_unregister_keepalive() -> None:
    """移除守候链自愈兜底计划任务(与 install_setup.step3b 对称)。"""
    r = _run(["schtasks", "/Delete", "/TN", "xiaozhi-bridge-watch-keepalive", "/F"])
    if r.returncode == 0:
        out("[3.5/7] 守候兜底计划任务已移除")
    else:
        out("[3.5/7] 守候兜底计划任务本就不存在或移除失败(忽略)")


def step4_remove_shortcuts() -> None:
    n = 0
    for lnk in SHORTCUTS:
        if lnk.exists():
            try:
                lnk.unlink()
                n += 1
            except OSError as e:
                out(f"[4/7] 警告:删除快捷方式失败({lnk}):{e}")

    # 本桥的启动 bat:真实桌面 + 遗留桌面 + 旧版可能投递过的 Startup(都按已知名清)
    bat_names = ("启动 BotCabin 守护.bat", "启动 BotCabin 守护反馈.bat",
                 "启动小智守护.bat")
    spots = [HOME / "AppData" / "Roaming" / "Microsoft" / "Windows"
             / "Start Menu" / "Programs" / "Startup",
             HOME / "Desktop", HOME / "OneDrive" / "Desktop",
             _real_desktop()]
    for spot in spots:
        for name in bat_names:
            p = spot / name
            if p.exists():
                try:
                    p.unlink()
                    n += 1
                except OSError as e:
                    out(f"[4/7] 警告:移除 {p} 失败:{e}")
    out(f"[4/7] 桌面/Startup 清理完成({n})" if n else "[4/7] 没有桌面快捷方式或启动 bat")


def _real_desktop() -> Path:
    """与安装器同构的真实桌面解析(重定向桌面也要清到)。"""
    try:
        import winreg
        k = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                           r"Software\Microsoft\Windows\CurrentVersion\Explorer"
                           r"\User Shell Folders")
        with k:
            v, _ = winreg.QueryValueEx(k, "Desktop")
        p = Path(os.path.expandvars(v))
        if p.is_dir():
            return p
    except OSError:
        pass
    home_desk = HOME / "Desktop"
    if home_desk.is_dir():
        return home_desk
    return Path.home() / "Desktop"


def step5_unregister_connector() -> None:
    for mcp_path in MCP_PATHS:
        if not mcp_path.exists():
            continue
        try:
            data = json.loads(mcp_path.read_text(encoding="utf-8"))
        except Exception:
            out(f"[5/7] 警告:{mcp_path} 无法解析,未改动")
            continue
        servers = data.get("mcpServers")
        if isinstance(servers, dict) and "xiaozhi-ring" in servers:
            servers.pop("xiaozhi-ring")
            try:
                mcp_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
                out(f"[5/7] xiaozhi-ring 已摘除:{mcp_path}(其余连接器保留:{list(servers) or '无'})")
                continue
            except OSError as e:
                out(f"[5/7] 警告:{mcp_path} 回写失败:{e}")
                continue
        out(f"[5/7] {mcp_path} 里没有 xiaozhi-ring,跳过")


def step6_remove_skills() -> None:
    n = 0
    for d in SKILL_DIRS:
        if d.exists():
            shutil.rmtree(d, ignore_errors=True)
            if not d.exists():
                n += 1
    out(f"[6/7] 技能目录已移除({n})" if n else "[6/7] 没有技能目录")


def step7_archive_install_dir(purge: bool) -> None:
    victim = TARGET if TARGET.exists() else (
        LEGACY_TARGET if LEGACY_TARGET.exists() else None)
    if victim is None:
        out("[7/7] 安装目录不存在,无需处理")
        return
    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup = victim.with_name(f"{victim.name}.uninstalled-{stamp}")
    try:
        victim.rename(backup)
    except OSError as e:
        out(f"[7/7] 安装目录改名失败(可能有文件被占用,稍后手动处理):{e}")
        return
    if purge:
        shutil.rmtree(backup, ignore_errors=True)
        out(f"[7/7] 安装目录已彻底删除(原 {victim})")
    else:
        out(f"[7/7] 安装目录已备份为 {backup}(确认不要后可手动删除)")


def _preserve_data(dest: Path) -> bool:
    """EXE 卸载前把 config.json/data 复制到用户选择的位置。"""
    try:
        dest.mkdir(parents=True, exist_ok=True)
        for name in ("config.json", "data"):
            src = TARGET / name
            if not src.exists():
                continue
            target = dest / name
            if src.is_dir():
                shutil.copytree(src, target, dirs_exist_ok=True)
            else:
                shutil.copy2(src, target)
        out(f"[7/7] 配置和数据已保留到 {dest}")
        return True
    except OSError as e:
        out(f"[7/7] 保留配置失败，卸载中止: {e}")
        return False


def main() -> int:
    global TARGET
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    argv = sys.argv[1:]
    purge = "--purge" in argv
    exe_uninstall = "--exe-uninstall" in argv

    # EXE 安装目录不一定在 %USERPROFILE%\botcabin；默认按脚本位置推导。
    if "--target" in argv:
        i = argv.index("--target")
        if i + 1 < len(argv):
            TARGET = Path(argv[i + 1]).expanduser().resolve()
    elif exe_uninstall:
        TARGET = Path(__file__).resolve().parent.parent

    preserve_dir = ""
    if "--preserve-data" in argv:
        i = argv.index("--preserve-data")
        if i + 1 < len(argv):
            preserve_dir = argv[i + 1]
    preserve_dir = next((a.split("=", 1)[1] for a in argv
                         if a.startswith("--preserve-data=")), preserve_dir)

    out("=== BotCabin 卸载 ===")
    step1_pause_automations()
    step2_kill_processes()
    step3_unregister_autostart()
    step3b_unregister_keepalive()
    step4_remove_shortcuts()
    step5_unregister_connector()
    step6_remove_skills()
    if preserve_dir and not _preserve_data(Path(preserve_dir).expanduser()):
        return 1
    if exe_uninstall:
        out("[7/7] EXE 卸载模式：保留安装目录，由安装器删除")
    else:
        step7_archive_install_dir(purge)
    out("=== 卸载完成。WorkBuddy 里如仍有旧信任条目,重载一次即消失;重装请重新运行安装并配对 ===")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
