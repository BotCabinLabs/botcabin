# -*- coding: utf-8 -*-
"""build_stamp.py —— 代码内容指纹（2027-01-01）。

背景：桌面壳启动时若发现 8877 上已有桥在跑，旧逻辑只检查端口存活就直接复用。
如果那是旧版本（或源码模式）进程，内存里跑的是旧脚本 —— 新壳的新功能一律
不生效，用户看到的就是「修了跟没修一样」。

这里用**内容指纹**（scripts/*.py + launcher.py + console/dist）判断桥的新旧：
  · 桥启动时记录自己的指纹（/api/bridge-info 返回）；
  · 新壳启动时算当前磁盘上的指纹，不一致则视为旧桥，空闲时自动重启。
指纹只读文件内容，不依赖 mtime（单文件 EXE 每次解压 mtime 都不同）。
"""
from __future__ import annotations

import hashlib
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent


def app_root() -> Path:
    """scripts/ 的上级目录（源码 = 仓库根；EXE = %LOCALAPPDATA%\\BotCabin）。"""
    return SCRIPTS_DIR.parent


def code_stamp(root=None) -> str:
    """返回 16 位十六进制指纹；读文件失败时跳过该项（返回仍稳定）。"""
    base = Path(root) if root else app_root()
    h = hashlib.sha256()

    def _feed(path: Path, tag: str) -> None:
        try:
            h.update(tag.encode("utf-8"))
            h.update(b"\x00")
            h.update(path.read_bytes())
            h.update(b"\x00")
        except OSError:
            pass

    scripts = base / "scripts"
    if scripts.is_dir():
        for p in sorted(scripts.glob("*.py")):
            _feed(p, p.name)
    launch = base / "launcher.py"
    if launch.is_file():
        _feed(launch, "launcher.py")
    idx = base / "console" / "dist" / "index.html"
    if idx.is_file():
        _feed(idx, "console/dist/index.html")
    assets = base / "console" / "dist" / "assets"
    if assets.is_dir():
        for p in sorted(assets.iterdir()):
            if p.is_file():
                _feed(p, "console/dist/assets/" + p.name)
    return h.hexdigest()[:16]
