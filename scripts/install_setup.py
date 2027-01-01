# -*- coding: utf-8 -*-
"""BotCabin 一键安装。

做这些事:
  1. 把项目复制到 %USERPROFILE%\\botcabin(已在该目录则原地安装;
     含控制台构建产物 console/dist, 数据目录 config.json/data 永不覆盖)
  2. 从旧版 %USERPROFILE%\\xiaozhi-bridge 迁移 config/data(品牌统一升级)
  3. 校验 Python 与 websockets 依赖
  4. 若包内带配对码(pair.code),向商店核销换取本机隧道令牌
  5. 创建桌面快捷方式「打开控制台」+「启动 BotCabin 守护」
  6. 不默认写开机自启(用户可在控制台「设置 → 启动选项」按需开启), 拉起控制台并打开页面

守护(语音隧道)仍按需由用户/配对流程启动; 没有小智设备的用户不需要它。
安装参数: --autostart 安装时同时写开机自启(可选, 默认关闭; 用户随时可在设置页开关);
--no-autostart 兼容旧参数(默认即关闭); --no-shortcuts 跳过桌面快捷方式(干净环境验收);
--listen HOST:PORT [--listen-token] 自建后台模式。
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import time
import webbrowser
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent
# 技术标识(2026-12-06 品牌统一): 安装目录/自启键/包内前缀统一为 botcabin;
# 旧版 xiaozhi-bridge 目录仅用于升级迁移与清理。
_USER_HOME = Path(os.environ.get("USERPROFILE", str(SRC)))
TARGET = Path(os.environ.get("BOTCABIN_INSTALL_DIR")
              or (_USER_HOME / "botcabin"))
LEGACY_TARGET = _USER_HOME / "xiaozhi-bridge"
# WorkBuddy MCP 注册路径(两个都写,兼容国内版/国际版):
#   国际版读 %USERPROFILE%\.workbuddy-ai\mcp.json(应用「添加 MCP」编辑器报出的路径)
#   国内版/旧版文档写 ~/.workbuddy\mcp.json
WORKBUDDY_MCP_PATHS = [
    Path(os.environ.get("USERPROFILE", "")) / ".workbuddy-ai" / "mcp.json",
    Path(os.environ.get("USERPROFILE", "")) / ".workbuddy" / "mcp.json",
]

# 自建后台联动:install_setup.py --listen 0.0.0.0:8890 --listen-token <令牌>
LISTEN = ""
LISTEN_TOKEN = ""
NO_AUTOSTART = False
AUTOSTART_OPTIN = False  # 默认不强制开机自启; --autostart 才写入, 设置页随时可开关
NO_SHORTCUTS = False   # 干净环境/CI 验收用: 不碰真实桌面快捷方式
NO_LAUNCH = False      # 验收用: 不启动服务/不开浏览器
NO_BROWSER = False     # EXE 安装器: 启动服务, 但由安装器完成页打开浏览器
SKIP_DEPS = False      # 验收用: 只验证复制/事务,不跑依赖安装
SKIP_SELFCHECK = False # 验收用: 不跑安装自检
SKIP_MIGRATE = False   # 验收用: 不从旧品牌目录迁移任何私有数据
LOG_PATH: Path | None = None

# 事务管理的文件/目录；config.json 与 data/ 永不参与
MANAGED_DIRS = ("scripts", "assets", "console/dist")
MANAGED_ROOT_FILES = (
    "SKILL.md", "README.md", "使用说明.txt", "LICENSE", "CHANGELOG.md",
    "requirements.txt", "install.bat", "uninstall.bat",
    "config.template.json", "store.url", "configure_token.bat",
)


def relay_launch_args() -> list[str]:
    args = [str(TARGET / "scripts" / "relay.py")]
    if LISTEN:
        args += ["--listen", LISTEN]
        if LISTEN_TOKEN:
            args += ["--listen-token", LISTEN_TOKEN]
    return args


def _run(cmd: list[str]) -> subprocess.CompletedProcess:
    """Windows 子进程输出多为 GBK,统一按 GBK 解码避免 reader 线程异常。"""
    return subprocess.run(cmd, capture_output=True, text=True, encoding="gbk", errors="replace")


def out(msg: str) -> None:
    print(msg, flush=True)
    if LOG_PATH:
        try:
            LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
            with open(LOG_PATH, "a", encoding="utf-8") as f:
                f.write(time.strftime("[%Y-%m-%d %H:%M:%S] ") + msg + "\n")
        except Exception:
            pass


def _prune_empty_managed_parents(target: Path) -> None:
    """Remove empty console/scripts/assets parents left after a rollback."""
    for parent in ("console", "scripts", "assets"):
        p = target / parent
        try:
            if p.is_dir() and not any(p.iterdir()):
                p.rmdir()
        except OSError:
            pass


def _force_rmtree(path: Path) -> None:
    def onerror(func, p, _exc):
        try:
            os.chmod(p, 0o700)
            func(p)
        except OSError:
            pass
    if path.exists():
        shutil.rmtree(path, onerror=onerror) if path.is_dir() else path.unlink()


class InstallTransaction:
    """Stage new files, swap them in, and restore the old tree on failure.

    Only MANAGED_DIRS / MANAGED_ROOT_FILES participate. config.json and data/
    stay in the target the whole time and are never touched by rollback.
    """

    def __init__(self, src: Path, target: Path, stamp: str | None = None):
        self.src = Path(src)
        self.target = Path(target)
        self.stamp = stamp or time.strftime("%Y%m%d-%H%M%S")
        self.stage = self.target.parent / (self.target.name + ".staging-" + self.stamp)
        self.backup = self.target.parent / (self.target.name + ".backup-" + self.stamp)
        self.items: list[str] = []
        self.backup_items: list[str] = []
        self.installed_items: list[str] = []
        self.status = "new"

    def _journal(self) -> None:
        if not self.backup.exists():
            return
        data = {
            "stamp": self.stamp,
            "status": self.status,
            "src": str(self.src),
            "target": str(self.target),
            "stage": str(self.stage),
            "backup": str(self.backup),
            "items": self.items,
            "backup_items": self.backup_items,
            "installed_items": self.installed_items,
            "updated": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        try:
            (self.backup / "install-transaction.json").write_text(
                json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        except Exception:
            pass

    def prepare(self) -> None:
        if self.src.resolve() == self.target.resolve():
            raise RuntimeError("source and target are the same directory; refusing to install")
        _force_rmtree(self.stage)
        self.stage.mkdir(parents=True, exist_ok=True)
        self.items = []
        self.installed_items = []
        try:
            for rel in MANAGED_DIRS:
                src = self.src / rel
                if not src.exists():
                    continue
                dst = self.stage / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copytree(src, dst,
                                ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
                self.items.append(rel)
            for name in MANAGED_ROOT_FILES:
                src = self.src / name
                if not src.exists():
                    continue
                dst = self.stage / name
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
                self.items.append(name)
            # 离线包首次安装才复制 runtime；已有 runtime 时保留（文件常被占用）
            src_rt = self.src / "runtime"
            if src_rt.exists() and not (self.target / "runtime").exists():
                dst = self.stage / "runtime"
                shutil.copytree(src_rt, dst,
                                ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
                self.items.append("runtime")
        except Exception:
            _force_rmtree(self.stage)
            raise
        self.status = "staged"

    def swap(self) -> None:
        self.target.mkdir(parents=True, exist_ok=True)
        _force_rmtree(self.backup)
        self.backup.mkdir(parents=True, exist_ok=True)
        self.backup_items = []
        self.status = "swapping"
        self._journal()
        try:
            for rel in self.items:
                dst = self.target / rel
                if not dst.exists():
                    continue
                b = self.backup / rel
                b.parent.mkdir(parents=True, exist_ok=True)
                os.replace(dst, b)
                self.backup_items.append(rel)
                self._journal()
            for rel in self.items:
                src = self.stage / rel
                dst = self.target / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                os.replace(src, dst)
                self.installed_items.append(rel)
            self.status = "swapped"
            self._journal()
        except Exception:
            self.rollback()
            raise

    def rollback(self) -> None:
        self.status = "rolling_back"
        self._journal()
        # A running console/relay can hold files open and make os.replace fail.
        _stop_target_processes(self.target)
        # Only remove items that were actually moved in. Items still sitting
        # in the old tree (e.g. the one whose rename failed) must be left alone.
        for rel in self.installed_items:
            _force_rmtree(self.target / rel)
        failed: list[str] = []
        for rel in self.backup_items:
            src = self.backup / rel
            if not src.exists():
                failed.append(rel)
                continue
            dst = self.target / rel
            try:
                dst.parent.mkdir(parents=True, exist_ok=True)
                os.replace(src, dst)
            except OSError:
                failed.append(rel)
        # 新装回滚后 console/dist 被移除，可能留下空 console/ 父目录。
        _prune_empty_managed_parents(self.target)
        _force_rmtree(self.stage)
        self.status = "rollback_failed" if failed else "rolled_back"
        self._journal()
        if failed:
            raise RuntimeError("rollback incomplete: " + ", ".join(failed))

    def commit(self) -> None:
        self.status = "committed"
        self._journal()
        _force_rmtree(self.stage)


def _stop_target_processes(target: Path) -> None:
    """Best-effort: stop console/relay processes running from this target."""
    t = str(target).replace("'", "''")
    ps = (
        "Get-CimInstance Win32_Process | Where-Object { "
        "$_.Name -like 'python*' -and $_.ProcessId -ne $PID -and "
        "$_.CommandLine -like '*" + t + "*' -and "
        "($_.CommandLine -like '*configure_token.py*' -or "
        "$_.CommandLine -like '*relay.py*' -or "
        "$_.CommandLine -like '*desktop_shell.py*') } | "
        "ForEach-Object { Stop-Process -Id $_.ProcessId -Force }"
    )
    try:
        subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                       capture_output=True, text=True, encoding="gbk",
                       errors="replace", timeout=20)
    except Exception:
        pass


def _port_open(port: int = 8877) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.6):
            return True
    except OSError:
        return False


def _stop_console_for_target(target: Path) -> bool:
    """Stop a console process only if it runs from this target, then recheck port."""
    t = str(target).replace("'", "''")
    ps = (
        "Get-CimInstance Win32_Process | Where-Object { "
        "$_.Name -like 'python*' -and $_.ProcessId -ne $PID -and "
        "$_.CommandLine -like '*configure_token.py*' -and "
        "$_.CommandLine -like '*" + t + "*' } | "
        "ForEach-Object { Stop-Process -Id $_.ProcessId -Force }"
    )
    try:
        subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                       capture_output=True, text=True, encoding="gbk",
                       errors="replace", timeout=20)
    except Exception:
        pass
    time.sleep(1)
    return not _port_open()


def restore_backup(target: Path, backup: Path) -> bool:
    journal = backup / "install-transaction.json"
    if not journal.is_file():
        out("回滚失败：备份缺少 install-transaction.json")
        return False
    try:
        data = json.loads(journal.read_text(encoding="utf-8"))
    except Exception as exc:
        out("回滚失败：事务日志损坏 " + str(exc)[:100])
        return False
    _stop_target_processes(target)
    installed = data.get("installed_items")
    if installed is None:
        installed = data.get("items", [])
    for rel in installed:
        _force_rmtree(target / rel)
    failed: list[str] = []
    for rel in data.get("backup_items", []):
        src = backup / rel
        if not src.exists():
            failed.append(rel)
            continue
        dst = target / rel
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            os.replace(src, dst)
        except OSError:
            failed.append(rel)
    _prune_empty_managed_parents(target)
    data["status"] = "rollback_failed" if failed else "rolled_back"
    data["updated"] = time.strftime("%Y-%m-%d %H:%M:%S")
    try:
        journal.write_text(json.dumps(data, ensure_ascii=False, indent=1),
                           encoding="utf-8")
    except Exception:
        pass
    if failed:
        out("回滚不完整，未能恢复: " + ", ".join(failed))
        return False
    return True


def rollback_latest(target: Path) -> int:
    parent = target.parent
    backups = sorted(parent.glob(target.name + ".backup-*"), reverse=True)
    if not backups:
        out("没有找到可回滚的备份: " + str(parent / (target.name + ".backup-*")))
        return 1
    backup = backups[0]
    out("回滚到: " + str(backup))
    if not restore_backup(target, backup):
        return 1
    out("回滚完成。config.json 与 data/ 未参与回滚；请重新启动控制台。")
    return 0



def recover_interrupted(target: Path) -> bool:
    """If a previous install died mid-swap, restore its newest backup.

    A killed process cannot run the exception handler, so the next install must
    inspect the transaction journal before staging anything new.
    """
    parent = target.parent
    backups = sorted(parent.glob(target.name + ".backup-*"),
                     key=lambda p: p.stat().st_mtime, reverse=True)
    for backup in backups:
        journal = backup / "install-transaction.json"
        if not journal.is_file():
            continue
        try:
            data = json.loads(journal.read_text(encoding="utf-8"))
        except Exception:
            continue
        status = data.get("status")
        if status == "rollback_failed":
            out("检测到上次安装回滚不完整(%s)，先人工处理备份后再安装。" % backup.name)
            return False
        if status in ("swapping", "swapped", "rolling_back"):
            out("检测到上次安装未完成(%s)，正在恢复 %s …" % (status, backup.name))
            if not restore_backup(target, backup):
                out("恢复上次安装失败；为避免覆盖，安装中止。")
                return False
            out("上次安装已恢复到旧版本，继续本次安装。")
            return True
        # committed / rolled_back / unknown: no half-swapped tree to repair.
        return True
    return True


def python_exe() -> Path:
    return Path(sys.executable)


def pythonw_exe() -> Path:
    p = python_exe().with_name("pythonw.exe")
    return p if p.exists() else python_exe()


def bundled_runtime() -> Path | None:
    """离线完整包自带的 Python 运行时(优先用安装目录,其次包目录)。"""
    for base in (TARGET, SRC):
        for name in ("pythonw.exe", "python.exe"):
            p = base / "runtime" / name
            if p.exists():
                return p
    return None


def runner_python() -> Path:
    """执行脚本用的解释器: 有内置运行时用内置(免系统 Python), 否则用系统。"""
    rt = bundled_runtime()
    if rt:
        pe = rt.with_name("python.exe")
        return pe if pe.exists() else rt
    return python_exe()


def launcher_pythonw() -> Path:
    """后台进程/快捷方式用的无黑窗解释器。"""
    rt = bundled_runtime()
    if rt:
        pw = rt.with_name("pythonw.exe")
        return pw if pw.exists() else rt
    return pythonw_exe()


def step1_copy() -> None:
    if SRC.resolve() == TARGET.resolve():
        out(f"[1/5] 已在安装目录:{TARGET}")
        return
    TARGET.mkdir(parents=True, exist_ok=True)
    for item in ["scripts", "assets", "runtime"]:
        src = SRC / item
        if not src.exists():
            continue
        dst = TARGET / item
        if item == "runtime" and (dst / "python.exe").exists():
            # 升级保护(2026-12-05): 控制台/守护可能正从安装目录的 runtime 运行,
            # python.exe/dll 被占用无法覆盖 —— 保留现有运行时, 只更新应用脚本。
            out("[1/5] 保留已有内置运行时(升级时文件可能被占用)")
            continue
        if dst.exists():
            shutil.rmtree(dst)
        shutil.copytree(src, dst)
    # v0.9.27(2026-12-05): 控制台构建产物必须随安装落盘 —— 此前只复制
    # scripts+assets, 安装布局下 /console 目录不存在, 控制台打不开(断链)。
    dist_src = SRC / "console" / "dist"
    if dist_src.exists():
        dist_dst = TARGET / "console" / "dist"
        if dist_dst.exists():
            shutil.rmtree(dist_dst)
        shutil.copytree(dist_src, dist_dst)
    for name in ["SKILL.md", "README.md", "使用说明.txt", "LICENSE",
                 "CHANGELOG.md", "requirements.txt", "install.bat",
                 "uninstall.bat", "config.template.json", "store.url"]:
        s = SRC / name
        if s.exists():
            shutil.copy2(s, TARGET / name)
    # 绝不覆盖目标目录已有的 config.json / data
    out(f"[1/5] 已复制到 {TARGET}(保留原 config.json 与 data)")


def _stop_legacy_processes() -> None:
    """升级迁移: 停掉仍在跑旧版目录(relay/console)的进程。"""
    try:
        ps = ("Get-CimInstance Win32_Process | Where-Object { "
              "$_.Name -like 'python*' -and $_.CommandLine -like '*"
              + str(LEGACY_TARGET).replace("'", "''") + "*' } | "
              "ForEach-Object { Stop-Process -Id $_.ProcessId -Force "
              "-ErrorAction SilentlyContinue }")
        subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                       capture_output=True, timeout=30)
    except Exception:
        pass


def migrate_legacy_install() -> None:
    """从旧版 %USERPROFILE%\\xiaozhi-bridge 迁移(2026-12-06 品牌统一)。

    只迁移配置与运行数据, 不覆盖新版已有文件; 迁移完成后旧目录改名为
    xiaozhi-bridge.backup-<时间>(可逆)。安装源本身在旧目录内时跳过改名。
    """
    if LEGACY_TARGET.resolve() == TARGET.resolve():
        return
    if not LEGACY_TARGET.exists():
        return
    if LEGACY_TARGET.resolve() == SRC.resolve() or \
            str(SRC.resolve()).startswith(str(LEGACY_TARGET.resolve()) + os.sep):
        out("[1.5/5] 安装源位于旧版目录内, 跳过迁移(请从新包运行安装器)")
        return
    _stop_legacy_processes()
    # config.json
    src_cfg = LEGACY_TARGET / "config.json"
    dst_cfg = TARGET / "config.json"
    if src_cfg.is_file() and not dst_cfg.exists():
        try:
            shutil.copy2(src_cfg, dst_cfg)
            out("[1.5/5] 已迁移 config.json(配对/接入点保留)")
        except OSError as e:
            out(f"[1.5/5] config.json 迁移失败:{e}")
    # data/
    src_data = LEGACY_TARGET / "data"
    dst_data = TARGET / "data"
    if src_data.is_dir() and not dst_data.exists():
        try:
            shutil.copytree(src_data, dst_data)
            out("[1.5/5] 已迁移 data/(任务/会话/签到台账保留)")
        except OSError as e:
            out(f"[1.5/5] data 迁移失败:{e}")
    # 旧目录备份(不删除, 可逆)
    try:
        bak = LEGACY_TARGET.with_name(
            "xiaozhi-bridge.backup-" + time.strftime("%Y%m%d-%H%M"))
        LEGACY_TARGET.rename(bak)
        out(f"[1.5/5] 旧版目录已备份: {bak}")
    except OSError as e:
        out(f"[1.5/5] 旧版目录改名失败(保留原样):{e}")


def step2_deps() -> bool:
    out("[2/5] 校验 Python 与 websockets …")
    py = runner_python()
    if py.parent.name == "runtime" or (py.parent / "python312._pth").exists():
        out(f"      使用内置运行时: {py.parent}")
    r = subprocess.run([str(py), "-c",
                        "import websockets,sys;print(websockets.__version__)"],
                       capture_output=True, text=True)
    if r.returncode == 0:
        out(f"      websockets {r.stdout.strip()} 就绪")
        return True
    if (py.parent / "python312._pth").exists():
        # 内置运行时没有 pip: 依赖缺失说明包不完整, 重下完整离线包
        out("      内置运行时缺少 websockets —— 离线包不完整,请重新下载完整包")
        return False
    out("      缺少 websockets,尝试安装 …")
    for extra in ([], ["-i", "https://pypi.tuna.tsinghua.edu.cn/simple"]):
        r = subprocess.run([str(py), "-m", "pip", "install", "websockets==12.0", *extra],
                           capture_output=True, text=True)
        if r.returncode == 0:
            out("      安装成功")
            return True
    out(f"      安装失败:{(r.stderr or '').strip()[:300]}")
    return False


# 说明:开机自启(HKCU Run 键)是「用户在配置页显式点击」的动作,逻辑位于
# configure_token.py(/api/autostart 端点);本安装器不包含、不调用这些持久化逻辑。
def _auto_pair_from_package() -> None:
    """云端安装闭环:包内自带 pair.code(下载时云端注入)→ 自动核销配对,用户零填码。

    码在安装包根目录(SRC,即用户解压/下载的位置);核销成功则提示重跑安装以隧道模式
    拉起守护;失败不阻塞安装(用户仍可走配置页配对码通道或 --token 直录)。
    """
    try:
        code_file = SRC / "pair.code"
        if not code_file.exists():
            # 离线/通用包路径:无自动配对,给两分支明确指引
            try:
                _paired = bool(json.loads((TARGET / "config.json")
                                          .read_text(encoding="utf-8")).get("tunnel_url"))
            except Exception:
                _paired = False
            if not _paired:
                out("[3.5/5] 包内无配对码 —— 小智语音只是入口之一, 两条路:"
                    "① 有小智设备:装完后对设备说「配对」拿码, 在控制台「设置」页填入;"
                    "② 没有小智设备:无需配对,直接打开控制台(127.0.0.1:8877/console)用"
                    "网页入口发任务,或把 MCP 客户端指向 scripts/mcp_server.py")
            return
        code = code_file.read_text(encoding="utf-8").strip()
        if not (code.isdigit() and len(code) == 6):
            return
        out(f"[3.5/5] 检测到包内配对码,自动核销 {code} …")
        r = _run([str(runner_python()), str(TARGET / "scripts" / "setup_pair.py"), "--code", code])
        echo = (r.stdout or "").strip().splitlines()
        for line in echo[-4:]:
            out("      " + line)
        if r.returncode == 0:
            # v0.9.27: 核销成功才焚毁 —— 此前先删后核, 核销失败码已消失,
            # 用户只能重新对设备说「配对」(码 1 小时内有效, 失败保留可重试)。
            code_file.unlink(missing_ok=True)
            out("[3.5/5] ✅ 配对完成 —— 守护重启后即以隧道模式连上小智语音入口(重跑本安装脚本或重启电脑生效)")
        else:
            out("[3.5/5] 自动配对未成功(配对码已保留,可稍后重试或在控制台「设置」页手填)")
    except Exception as e:
        out(f"[3.5/5] 自动配对异常(忽略):{e}")


def _real_desktop() -> Path:
    r"""解析系统真实桌面路径:Known Folder 可能被用户重定向(OneDrive/自定义盘符),
    猜 ~/Desktop 会写进用户看不见的遗留文件夹。解析链:
    HKCU User Shell Folders\Desktop(REG_EXPAND_SZ)→ ~/Desktop。"""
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
    home_desk = Path(os.environ.get("USERPROFILE", str(Path.home()))) / "Desktop"
    if home_desk.is_dir():
        return home_desk
    return Path.home() / "Desktop"


def _ps_encoded(script: str) -> subprocess.CompletedProcess:
    """用 EncodedCommand 执行 PowerShell, 避免 cmd 代码页破坏中文路径。"""
    import base64
    enc = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    return subprocess.run(["powershell", "-NoProfile", "-EncodedCommand", enc],
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=40)


def step5_shortcut() -> None:
    desktop = _real_desktop()
    # v0.9.29: 快捷方式名"打开控制台"; v0.9.33: 中文文件名改由 .NET Move 落盘
    # (COM CreateShortcut 在部分中文 Windows 上对中文文件名会 FileNotFound)
    lnk = desktop / "打开控制台.lnk"
    tmp = desktop / "BotCabin-tmp.lnk"
    # 快捷方式直接指向 pythonw + 客户端脚本, 不再经过 bat(2026-12-14)
    pyw = launcher_pythonw()
    client_py = TARGET / "scripts" / "desktop_shell.py"
    esc = lambda p: str(p).replace("'", "''")
    ps = (
        "$s=New-Object -ComObject WScript.Shell;"
        f"$tmp='{esc(tmp)}';$dst='{esc(lnk)}';"
        "if (Test-Path $dst) { Remove-Item $dst -Force };"
        "$e=$s.CreateShortcut($tmp);"
        f"$e.TargetPath='{esc(pyw)}';"
        f"$e.Arguments='\"{esc(client_py)}\"';"
        f"$e.WorkingDirectory='{esc(TARGET)}';"
        "$e.IconLocation=(Join-Path $env:SystemRoot 'System32\\shell32.dll') + ',174';"
        "$e.Save();"
        "[IO.File]::Move($tmp,$dst)"
    )
    r = _ps_encoded(ps)
    if lnk.exists():
        out(f"[4/5] 桌面快捷方式:打开控制台")
    else:
        out(f"[4/5] 快捷方式创建失败({(r.stderr or '').strip()[:120]}),手动运行 {bat} 也可以")
    for legacy in ("配置小智接入点.lnk",):
        try:
            (desktop / legacy).unlink(missing_ok=True)
        except OSError:
            pass


def _config_has_endpoint() -> bool:
    try:
        cfg = json.loads((TARGET / "config.json").read_text(encoding="utf-8"))
        return bool((cfg.get("tunnel_url") or "").strip()
                    or (cfg.get("mcp_endpoint") or "").strip())
    except Exception:
        return False


def step5b_autostart() -> None:
    """可选的 Windows 开机自启(用户显式选择后才写入)。

    默认不写任何开机启动项: 是否开机运行由用户在控制台「设置 → 启动选项」
    自己开关(写/删 HKCU Run)。安装时只有传 `--autostart` 才代为开启一次;
    `--no-autostart` 保持兼容(等同默认关闭)。
    """
    if NO_AUTOSTART or not AUTOSTART_OPTIN:
        out("[4.5/5] 未开启开机自启(默认关闭; 可在控制台「设置」按需开启/关闭)")
        return
    try:
        import winreg
        run_key = r"Software\Microsoft\Windows\CurrentVersion\Run"
        pyw = launcher_pythonw()
        launcher = TARGET / "launcher.py"
        if launcher.is_file():
            # 2027-01-01: 与设置页一致, 开机自启静默启动到托盘(不弹窗)
            console_cmd = f'"{pyw}" "{launcher}" --tray'
        else:
            console_cmd = f'"{pyw}" "{TARGET / "scripts" / "configure_token.py"}" --no-browser --port 8877'
        relay_cmd = f'"{pyw}" "{TARGET / "scripts" / "relay.py"}"'
        if LISTEN:
            relay_cmd += f" --listen {LISTEN}"
            if LISTEN_TOKEN:
                relay_cmd += f" --listen-token {LISTEN_TOKEN}"
        key = winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, run_key, 0,
                                 winreg.KEY_SET_VALUE)
        with key:
            winreg.SetValueEx(key, "botcabin-console", 0, winreg.REG_SZ,
                              console_cmd)
            if LISTEN or _config_has_endpoint():
                winreg.SetValueEx(key, "botcabin", 0, winreg.REG_SZ,
                                  relay_cmd)
            else:
                try:
                    winreg.DeleteValue(key, "botcabin")
                except FileNotFoundError:
                    pass
            # 清理旧品牌自启键(升级迁移)
            for legacy in ("xiaozhi-bridge", "xiaozhi-bridge-console"):
                try:
                    winreg.DeleteValue(key, legacy)
                except FileNotFoundError:
                    pass
        out("[4.5/5] 已按参数设为开机自启:控制台/签到"
            + (" + 语音守护" if (LISTEN or _config_has_endpoint()) else "")
            + "(可在控制台「设置」随时关闭)")
    except OSError as e:
        out(f"[4.5/5] 开机自启设置失败(可在控制台手动开启):{e}")


def _daemon_bat_text(feedback: bool = False) -> str:
    pyw = launcher_pythonw()
    relay = TARGET / "scripts" / "relay.py"
    # v0.9.27: bat 以 utf-8 写入且含中文 → 需 chcp 65001, 否则 cmd(GBK)
    # 下 echo 乱码; 状态文件路径改用实际安装目录(此前写死
    # %USERPROFILE%\xiaozhi-bridge, 非默认目录安装时永远找不到)。
    lines = ["@echo off\r\n", "chcp 65001 >nul\r\n",
             f'start "" "{pyw}" "{relay}"\r\n']
    if feedback:
        # 桌面版:给用户可见反馈(守护是分离进程,暂停只压住本窗口,不影响守护)
        lines += [
            'timeout /t 3 >nul\r\n',
            f'findstr /c:"\\"connected\\": true" "{TARGET / "data" / "status.json"}" >nul 2>&1\r\n',
            'if %errorlevel%==0 (echo [OK] BotCabin 守护已启动并连上服务器) else (echo [OK] BotCabin 守护已启动,连接确认请打开控制台)\r\n',
            'echo 本窗口可以关闭。守护会一直在,开机也会自动运行。\r\n',
            'pause >nul\r\n',
        ]
    return "".join(lines)


def start_daemon_detached() -> bool:
    """以普通分离进程拉起守护(不带脱离作业对象标志;能否存活由启动方决定,
    起不来时如实报告,由用户双击桌面图标启动)。核验:25 秒内 status.json
    有新写入、或进程持续在跑,即视为已启动。"""
    pyw = launcher_pythonw()
    relay = TARGET / "scripts" / "relay.py"
    flags = (getattr(subprocess, "DETACHED_PROCESS", 0)
             | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
    launch_ts = time.time()
    proc = subprocess.Popen([str(pyw), str(relay)], cwd=str(TARGET),
                            creationflags=flags, close_fds=True)
    st = TARGET / "data" / "status.json"
    deadline = launch_ts + 25
    while time.time() < deadline:
        time.sleep(1.0)
        rc = proc.poll()
        if rc is not None:
            return rc == 0
        try:
            data = json.loads(st.read_text(encoding="utf-8"))
            if data.get("updated_ts", 0) >= launch_ts - 1:
                return True
        except Exception:
            pass
    return proc.poll() is None


def step6_start() -> None:
    cfg = TARGET / "config.json"
    # 配置页服务必须由安装器拉起:此前只开 URL 不起服务,新用户会看到"无法访问此网站"
    try:
        subprocess.Popen(
            # --no-browser: 浏览器由本脚本在下面统一打开一次(否则服务本身
            # 也会自动开页, 安装时弹两个标签)
            [str(launcher_pythonw()), str(TARGET / "scripts" / "configure_token.py"),
             "--no-browser", "--port", "8877"],
            cwd=str(TARGET),
            creationflags=getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
        )
        out("[5/5] 控制台服务已启动(127.0.0.1:8877,仅本机可访问)")
    except Exception as e:
        out(f"[5/5] 控制台服务启动失败(可手动双击桌面「打开控制台」):{e}")

    # 桌面手动启动入口:守护由用户双击/配置页按钮启动,安装器不代拉(行为清单如实)
    try:
        desk = _real_desktop()
        bat = TARGET / "启动 BotCabin 守护.bat"
        bat.write_text(_daemon_bat_text(feedback=False), encoding="utf-8")
        _fb = TARGET / "启动 BotCabin 守护反馈.bat"
        _fb.write_text(_daemon_bat_text(feedback=True), encoding="utf-8")
        if NO_SHORTCUTS:
            # 干净环境/CI 验收: 不碰真实桌面
            out("[5/5] 按参数跳过桌面守护入口(干净环境/CI 验收)")
        else:
            shutil.copy2(_fb, desk / "启动 BotCabin 守护.bat")  # 桌面版带反馈
            for old in ("启动小智守护.bat",):
                try:
                    (desk / old).unlink(missing_ok=True)
                except OSError:
                    pass
            out(f"[5/5] 桌面已创建「启动 BotCabin 守护」({desk},双击即启动守护)")
    except OSError:
        pass

    # 监听模式(自建后台)仍由安装器直接拉起:这是用户以 --listen 显式表达的模式
    if LISTEN:
        subprocess.Popen(
            [str(launcher_pythonw()), *relay_launch_args()],
            cwd=str(TARGET),
            creationflags=getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
        )
        out(f"[5/5] relay 已以监听模式启动({LISTEN}),等自建后台连入")
    else:
        out("[5/5] 守护未自动启动 —— 打开控制台点「启动语音入口」,或双击桌面「启动 BotCabin 守护」。"
            "开机自启在控制台设置页开启即可。")
    time.sleep(1.0)  # 给配置页服务一点起服务的时间,再开浏览器
    if NO_BROWSER:
        out("[5/5] 已跳过自动打开浏览器(由 EXE 安装器完成页打开)")
        return
    # v0.9.27(2026-12-05): 安装后直达 Vue 控制台「设置」向导(启动/配对/
    # 自启 均为真实接线), 不再落在旧 HTML 配置页 —— "装完开旧页、日常用新
    # 控制台"的两套 UI 割裂是小白断链主因; 控制台产物缺失时回退旧页兜底。
    if (TARGET / "console" / "dist" / "index.html").exists():
        url = "http://127.0.0.1:8877/console/#/settings"
    else:
        url = "http://127.0.0.1:8877"
    subprocess.Popen(["cmd", "/c", "start", "", url], shell=False)
    webbrowser.open(url)
    out(f"      控制台:{url}(若没自动弹出请手动打开)")


def main() -> None:
    global LISTEN, LISTEN_TOKEN, NO_AUTOSTART, AUTOSTART_OPTIN, NO_SHORTCUTS
    global NO_LAUNCH, NO_BROWSER, SKIP_DEPS, SKIP_SELFCHECK, SKIP_MIGRATE, LOG_PATH, TARGET
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    argv = sys.argv[1:]
    if "--autostart" in argv:
        AUTOSTART_OPTIN = True
    if "--no-autostart" in argv:
        NO_AUTOSTART = True
        AUTOSTART_OPTIN = False
    if "--no-shortcuts" in argv:
        NO_SHORTCUTS = True
    if "--no-launch" in argv:
        NO_LAUNCH = True
    if "--no-browser" in argv:
        NO_BROWSER = True
    if "--skip-deps" in argv:
        SKIP_DEPS = True
    if "--skip-selfcheck" in argv:
        SKIP_SELFCHECK = True
    if "--skip-migrate" in argv:
        SKIP_MIGRATE = True
    if "--listen" in argv:
        i = argv.index("--listen")
        if i + 1 < len(argv):
            LISTEN = argv[i + 1]
    argv_eq = [a for a in argv if a.startswith("--listen=")]
    if argv_eq:
        LISTEN = argv_eq[0].split("=", 1)[1]
    if "--listen-token" in argv:
        i = argv.index("--listen-token")
        if i + 1 < len(argv):
            LISTEN_TOKEN = argv[i + 1]
    argv_eq = [a for a in argv if a.startswith("--listen-token=")]
    if argv_eq:
        LISTEN_TOKEN = argv_eq[0].split("=", 1)[1]

    target_arg = ""
    if "--target" in argv:
        i = argv.index("--target")
        if i + 1 < len(argv):
            target_arg = argv[i + 1]
    argv_eq = [a for a in argv if a.startswith("--target=")]
    if argv_eq:
        target_arg = argv_eq[0].split("=", 1)[1]
    if target_arg:
        TARGET = Path(target_arg).expanduser()
    TARGET = TARGET.resolve()

    if "--rollback" in argv:
        sys.exit(rollback_latest(TARGET))

    LOG_PATH = TARGET.parent / (TARGET.name + ".install.log")
    if LISTEN:
        out("=== BotCabin 安装(自建后台·监听模式)===")
    else:
        out("=== BotCabin 安装 ===")
    out("安装目标: " + str(TARGET))

    if not recover_interrupted(TARGET):
        sys.exit(1)

    tx = InstallTransaction(SRC, TARGET)
    try:
        out("[1/5] 暂存新版本(不碰旧版)…")
        tx.prepare()
        out("[1/5] 备份旧版本并换入新版本…")
        tx.swap()
    except Exception as e:
        rollback_ok = True
        try:
            tx.rollback()
        except Exception as re:
            rollback_ok = False
            out("回滚不完整: " + str(re)[:200])
        if rollback_ok:
            out("安装复制失败，已回滚: " + str(e)[:200])
        else:
            out("安装复制失败，回滚不完整；请保留备份并查看事务日志: " + str(e)[:200])
        sys.exit(1)

    try:
        if SKIP_MIGRATE:
            out("[1.5/5] 按参数跳过旧品牌目录迁移(验收模式)")
        else:
            migrate_legacy_install()
        if SKIP_DEPS:
            out("[2/5] 按参数跳过依赖检查(验收模式)")
        elif not step2_deps():
            out("依赖没装好，安装中止；正在回滚旧版本…")
            tx.rollback()
            sys.exit(1)
        _auto_pair_from_package()
        if NO_SHORTCUTS:
            out("[4/5] 按参数跳过桌面快捷方式(干净环境/CI 验收)")
        else:
            step5_shortcut()
        step5b_autostart()
        if NO_LAUNCH:
            out("[5/5] 按参数跳过启动服务/打开浏览器(验收模式)")
        else:
            if _port_open(8877):
                out("[5/5] 端口 8877 已被占用，尝试停止本安装目录的旧控制台…")
                if not _stop_console_for_target(TARGET) or _port_open(8877):
                    out("[5/5] 端口 8877 被其他程序/其他 BotCabin 安装占用；"
                        "请先停止旧控制台后重试。安装中止并回滚。")
                    tx.rollback()
                    sys.exit(1)
            step6_start()

        selfcheck_ok = True
        if SKIP_SELFCHECK:
            out("[6/6] 按参数跳过安装自检(验收模式)")
        else:
            # 安装自检(2026-12-05): 把"装好了没"变成可执行的检查,而不是让用户猜。
            try:
                out("[6/6] 安装自检 …")
                verify_args = [
                    str(runner_python()),
                    str(TARGET / "scripts" / "verify_install.py"),
                    "--root", str(TARGET),
                    "--wait", "0" if NO_LAUNCH else "10",
                ]
                if NO_LAUNCH:
                    verify_args.append("--allow-no-service")
                r = subprocess.run(
                    verify_args,
                    capture_output=True, text=True, encoding="utf-8",
                    errors="replace", timeout=60)
                for line in (r.stdout or "").splitlines():
                    if line.startswith(("[WARN]", "[FAIL]", "== 安装自检")):
                        out("      " + line)
                if r.returncode != 0:
                    selfcheck_ok = False
            except Exception as e:
                out(f"[6/6] 安装自检执行失败(不影响安装):{str(e)[:120]}")

        if not selfcheck_ok:
            out("安装自检发现 FAIL 项；停止新版本并回滚…")
            _stop_target_processes(TARGET)
            tx.rollback()
            out("已回滚到上一版。请按上面的 FAIL 项处理后重试。")
            sys.exit(1)

        tx.commit()
        out("=== 安装完成 ===")
        out("下一步: 控制台「设置」选入口 —— 有小智设备→启动守护并配对;"
            "没有设备→直接新建任务,或接 MCP/手动接入点。")
        if LISTEN:
            out(f"=== 监听模式 {LISTEN} 已就绪;后台接入点填 "
                f"ws://这台电脑的IP:{LISTEN.rpartition(':')[2]}/"
                + (f"?token={LISTEN_TOKEN}" if LISTEN_TOKEN else "") + " ===")
    except SystemExit:
        raise
    except Exception as e:
        out("安装异常，正在回滚: " + str(e)[:200])
        try:
            _stop_target_processes(TARGET)
            tx.rollback()
        except Exception:
            pass
        sys.exit(1)


if __name__ == "__main__":
    main()
