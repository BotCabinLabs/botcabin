# -*- coding: utf-8 -*-
"""worktree_manager.py —— Git Worktree 隔离管理器（2026-12-26，P0-4）。

让多个执行体可以同时在同一个代码仓库里并行开发、重构、对比而互不踩踏文件：
  - 每个任务独立分支 `botcabin/<task_id>` 与独立工作目录 `<data_dir>/worktrees/<task_id>`；
  - 绝不自动合并回用户主分支：只读审阅 diff / 变更文件清单，显式用户确认后才做 `git apply --check` 应用；
  - 严格防注入与路径穿越：`shell=False`、禁止 URL、校验 task_id 白名单与仓库边界。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
_TID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{2,63}$")
_IDX_LOCK = threading.Lock()
_MAX_DIFF_PREVIEW = 8000
MAX_ACTIVE_WORKTREES = 20


def _run_git_bytes(args: list[str], cwd: str | Path | None = None,
                   timeout: float = 15.0) -> tuple[int, bytes, bytes]:
    """原始 bytes 执行 git（用于 diff/apply 全链路保真，防 CRLF 误冲突与非 UTF-8/GBK 乱码）。"""
    nw = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        p = subprocess.run(
            [_git_exe()] + list(args),
            cwd=str(cwd) if cwd else None,
            capture_output=True,
            timeout=max(2.0, float(timeout)),
            creationflags=nw,
        )
        return p.returncode, (p.stdout or b""), (p.stderr or b"")
    except FileNotFoundError:
        return 127, b"", b"git not found"
    except subprocess.TimeoutExpired:
        return 124, b"", b"git timeout"
    except Exception as e:
        return 1, b"", str(e).encode("utf-8", "replace")[:160]


def _data_dir() -> Path:
    try:
        import task_queue
        return Path(task_queue.DATA_DIR)
    except Exception:
        return DATA_DIR


def _wt_root() -> Path:
    d = _data_dir() / "worktrees"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _index_path() -> Path:
    return _wt_root() / "index.json"


def _git_exe() -> str:
    env = os.environ.get("BOTCABIN_GIT_EXE", "").strip().strip('"')
    if env and Path(env).is_file():
        return env
    found = shutil.which("git")
    if found:
        return found
    pf = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
    pf86 = Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))
    lad = Path(os.environ.get("LOCALAPPDATA", ""))
    cands = [
        pf / "Git" / "cmd" / "git.exe",
        pf / "Git" / "bin" / "git.exe",
        pf86 / "Git" / "cmd" / "git.exe",
        lad / "Programs" / "Git" / "cmd" / "git.exe",
    ]
    choco = os.environ.get("ChocolateyInstall", "").strip()
    if choco:
        cands.append(Path(choco) / "bin" / "git.exe")
    # 便携/工具目录安装（不写死盘符）：依次看各固定盘的常见 \tools\Git 与 \Git
    try:
        import ctypes
        mask = int(ctypes.windll.kernel32.GetLogicalDrives())
        drives = [chr(65 + i) for i in range(26) if mask & (1 << i)]
    except Exception:
        drives = [str(os.environ.get("SystemDrive", "C")).rstrip(":\\")[:1] or "C"]
    for d in drives:
        cands.append(Path("%s:\\tools\\Git\\cmd\\git.exe" % d))
        cands.append(Path("%s:\\tools\\Git\\bin\\git.exe" % d))
        cands.append(Path("%s:\\Git\\cmd\\git.exe" % d))
    for cand in cands:
        if cand.is_file():
            return str(cand)
    return "git"


def _run_git(args: list[str], cwd: str | Path | None = None,
             timeout: float = 15.0, *, strip_stdout: bool = True) -> tuple[int, str, str]:
    nw = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        p = subprocess.run(
            [_git_exe()] + list(args),
            cwd=str(cwd) if cwd else None,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=max(2.0, float(timeout)),
            creationflags=nw,
        )
        raw_out = p.stdout or ""
        out = raw_out.strip() if strip_stdout else raw_out.rstrip("\r\n")
        return p.returncode, out, (p.stderr or "").strip()
    except FileNotFoundError:
        return 127, "", "未找到 git 命令"
    except subprocess.TimeoutExpired:
        return 124, "", "git 命令执行超时"
    except Exception as e:
        return 1, "", str(e)[:160]


def validate_repo_path(repo_path: str | Path) -> dict[str, Any]:
    raw = str(repo_path or "").strip()
    if not raw or "://" in raw:
        return {"ok": False, "code": "INVALID_REPO_PATH", "message": "仓库路径必须是本机有效目录"}
    p = Path(raw)
    if not p.exists() or not p.is_dir():
        return {"ok": False, "code": "REPO_NOT_FOUND", "message": "指定仓库目录不存在"}
    rc, out, err = _run_git(["rev-parse", "--show-toplevel"], cwd=p, timeout=8.0)
    if rc != 0 or not out:
        return {"ok": False, "code": "NOT_A_GIT_REPO",
                "message": f"目录不是有效 Git 仓库: {(err or 'rev-parse 失败')[:120]}"}
    root = str(Path(out.strip()).resolve())
    return {"ok": True, "repo_root": root}


def _load_index() -> dict[str, dict[str, Any]]:
    p = _index_path()
    try:
        if p.is_file():
            d = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                return d
    except Exception:
        pass
    return {}


def _save_index(data: dict[str, dict[str, Any]]) -> None:
    p = _index_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, p)


def create_worktree(task_id: str, repo_path: str | Path,
                    base_ref: str = "HEAD") -> dict[str, Any]:
    """为指定任务创建独立 Git Worktree 与隔离分支 `botcabin/<task_id>`。"""
    tid = str(task_id or "").strip()
    if not _TID_RE.match(tid):
        return {"ok": False, "code": "INVALID_TASK_ID", "message": "非法 task_id"}
    chk = validate_repo_path(repo_path)
    if not chk.get("ok"):
        return chk
    repo_root = chk["repo_root"]
    ref = str(base_ref or "HEAD").strip()
    if ref.startswith("-") or " " in ref or ".." in ref:
        return {"ok": False, "code": "INVALID_BASE_REF", "message": "非法 base_ref"}

    wt_dir = _wt_root() / tid
    branch = f"botcabin/{tid}"

    with _IDX_LOCK:
        idx = _load_index()
        existing = idx.get(tid)
        if existing and Path(existing.get("worktree_path") or "").is_dir():
            return {"ok": True, "reused": True, **existing}

        active_count = sum(
            1 for k, v in idx.items()
            if k != tid and isinstance(v, dict) and v.get("status") == "active"
        )
        if active_count >= MAX_ACTIVE_WORKTREES:
            return {
                "ok": False,
                "code": "WORKTREE_LIMIT_EXCEEDED",
                "message": f"活跃隔离工作树已达上限({MAX_ACTIVE_WORKTREES})，请先清理旧任务工作树后再试",
            }

        # 如果残留失效目录，仅移除我们自己的受管目录，绝不调用全局 git worktree prune 误伤用户外接盘工作树
        if wt_dir.exists():
            try:
                inside = _wt_root().resolve() in wt_dir.resolve().parents
            except Exception:
                inside = False
            if inside:
                _run_git(["worktree", "remove", "--force", str(wt_dir)], cwd=repo_root, timeout=15.0)

        rc, out, err = _run_git(
            ["worktree", "add", "-b", branch, str(wt_dir), ref],
            cwd=repo_root, timeout=25.0,
        )
        if rc != 0:
            # 分支可能已存在（重试场景）：尝试挂接已有分支或新建唯一后缀分支
            rc2, out2, err2 = _run_git(
                ["worktree", "add", str(wt_dir), ref, "--detach"],
                cwd=repo_root, timeout=25.0,
            )
            if rc2 != 0:
                return {
                    "ok": False,
                    "code": "WORKTREE_CREATE_FAILED",
                    "message": f"创建隔离工作树失败: {(err2 or err or out2 or out)[:180]}",
                }
            branch = f"detached@{ref}"

        rec = {
            "task_id": tid,
            "repo_root": repo_root,
            "worktree_path": str(wt_dir.resolve()),
            "branch": branch,
            "base_ref": ref,
            "status": "active",
            "created_at": time.time(),
        }
        idx[tid] = rec
        _save_index(idx)
        return {"ok": True, **rec}


def inspect_worktree(task_id: str) -> dict[str, Any]:
    """只读审阅工作树变更文件清单、diff 统计与受限 patch 预览。"""
    tid = str(task_id or "").strip()
    with _IDX_LOCK:
        rec = _load_index().get(tid)
    if not rec:
        return {"ok": False, "code": "WORKTREE_NOT_FOUND", "message": f"未找到任务 {tid} 的隔离工作树"}
    wt_dir = Path(rec.get("worktree_path") or "")
    if not wt_dir.is_dir():
        return {"ok": False, "code": "WORKTREE_MISSING", "message": "工作树目录已被移除", **rec}

    rc_st, st_out, _ = _run_git(["status", "--porcelain"], cwd=wt_dir, timeout=10.0, strip_stdout=False)
    changed: list[str] = []
    untracked: list[str] = []
    if rc_st == 0 and st_out:
        for line in st_out.splitlines():
            if len(line) < 4:
                continue
            code = line[:2]
            rel = line[3:].strip()
            if code == "??":
                untracked.append(rel)
            else:
                changed.append(rel)

    _, stat_out, _ = _run_git(["diff", "HEAD", "--stat"], cwd=wt_dir, timeout=10.0)
    _, numstat_out, _ = _run_git(["diff", "HEAD", "--numstat"], cwd=wt_dir, timeout=10.0)
    added_lines = 0
    deleted_lines = 0
    if numstat_out:
        for nline in numstat_out.splitlines():
            parts = nline.split("\t")
            if len(parts) >= 2:
                try:
                    added_lines += int(parts[0])
                except ValueError:
                    pass
                try:
                    deleted_lines += int(parts[1])
                except ValueError:
                    pass
    _, diff_out, _ = _run_git(["diff", "HEAD"], cwd=wt_dir, timeout=10.0, strip_stdout=False)
    preview = diff_out[:_MAX_DIFF_PREVIEW]
    truncated = len(diff_out) > _MAX_DIFF_PREVIEW

    return {
        "ok": True,
        **rec,
        "dirty": bool(changed or untracked),
        "changed_files": changed,
        "untracked_files": untracked,
        "added_lines": added_lines,
        "deleted_lines": deleted_lines,
        "diff_stat": stat_out,
        "diff_preview": preview,
        "diff_truncated": truncated,
    }


def compare_worktrees(task_a: str, task_b: str, *, blind: bool = False) -> dict[str, Any]:
    """并排对比两个隔离工作树的变更集、增删行、冲突重叠文件与 Diff 预览（支持 Arena 盲测模式）。"""
    a = inspect_worktree(task_a)
    if not a.get("ok"):
        return {"ok": False, "code": "WORKTREE_A_INVALID", "message": a.get("message") or "方案 A 工作树不可用"}
    b = inspect_worktree(task_b)
    if not b.get("ok"):
        return {"ok": False, "code": "WORKTREE_B_INVALID", "message": b.get("message") or "方案 B 工作树不可用"}

    files_a = set(a.get("changed_files") or []) | set(a.get("untracked_files") or [])
    files_b = set(b.get("changed_files") or []) | set(b.get("untracked_files") or [])
    overlap = sorted(files_a & files_b)
    same_repo = bool(
        a.get("repo_root") and b.get("repo_root")
        and Path(a["repo_root"]).resolve() == Path(b["repo_root"]).resolve()
    )

    def _pack(slot: str, info: dict[str, Any]) -> dict[str, Any]:
        out: dict[str, Any] = {
            "slot": slot,
            "label": f"方案 {slot}",
            "task_id": info.get("task_id") or "",
            "dirty": bool(info.get("dirty")),
            "changed_files": list(info.get("changed_files") or []),
            "untracked_files": list(info.get("untracked_files") or []),
            "added_lines": int(info.get("added_lines") or 0),
            "deleted_lines": int(info.get("deleted_lines") or 0),
            "diff_stat": info.get("diff_stat") or "",
            "diff_preview": info.get("diff_preview") or "",
            "diff_truncated": bool(info.get("diff_truncated")),
        }
        if not blind:
            out["branch"] = info.get("branch") or ""
            out["repo_root"] = info.get("repo_root") or ""
            try:
                import task_state as _ts
                t = _ts.get_task(info.get("task_id") or "") or {}
                if t.get("agent") or t.get("active_agent"):
                    out["agent"] = t.get("active_agent") or t.get("agent")
            except Exception:
                pass
        return out

    return {
        "ok": True,
        "blind": bool(blind),
        "same_repo": same_repo,
        "overlapping_files": overlap,
        "has_overlap_risk": bool(overlap and same_repo),
        "candidates": [_pack("A", a), _pack("B", b)],
    }


def cleanup_if_clean(task_id: str, *, reason: str = "auto_clean") -> dict[str, Any]:
    """仅当工作树无任何已跟踪或未跟踪改动时自动清理，避免失败/取消任务留下空工作树；有改动则严格保留。"""
    tid = str(task_id or "").strip()
    insp = inspect_worktree(tid)
    if not insp.get("ok"):
        return {"ok": True, "cleaned": False, "reason": "not_found_or_removed"}
    if insp.get("dirty"):
        return {"ok": True, "cleaned": False, "reason": "dirty_preserved", "task_id": tid}
    rm = remove_worktree(tid, delete_branch=True)
    return {
        "ok": bool(rm.get("ok")),
        "cleaned": bool(rm.get("removed")),
        "reason": reason,
        "task_id": tid,
    }


def apply_worktree_patch(task_id: str, *, dry_run: bool = False) -> dict[str, Any]:
    """将工作树内已跟踪改动安全导出并应用回原仓库（先 --check 校验，冲突即拒，绝不破坏主分支）。"""
    info = inspect_worktree(task_id)
    if not info.get("ok"):
        return info
    if not info.get("dirty"):
        return {"ok": True, "applied": False, "message": "工作树暂无变更需要应用", **info}

    wt_dir = Path(info["worktree_path"])
    repo_root = Path(info["repo_root"])
    rc_d, patch_bytes_raw, err_d_b = _run_git_bytes(["diff", "HEAD"], cwd=wt_dir, timeout=15.0)
    if rc_d != 0:
        return {"ok": False, "code": "DIFF_EXPORT_FAILED",
                "message": err_d_b.decode("utf-8", "replace")[:160]}
    if not patch_bytes_raw.strip():
        return {
            "ok": True,
            "applied": False,
            "untracked_files": info["untracked_files"],
            "message": "没有已跟踪文件的 diff 变更（仅有未跟踪新文件，请人工从工作树拷贝确认）",
            "worktree_path": str(wt_dir),
        }

    nw = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    chk = subprocess.run(
        [_git_exe(), "-C", str(repo_root), "apply", "--check", "-"],
        input=patch_bytes_raw, capture_output=True, timeout=15.0, creationflags=nw,
    )
    if chk.returncode != 0:
        return {
            "ok": False,
            "code": "PATCH_CONFLICT",
            "message": "补丁与主仓库存在冲突，已拒绝自动合并，请人工审阅 worktree 改动",
            "detail": (chk.stderr or b"").decode("utf-8", "replace").strip()[:240],
            "worktree_path": str(wt_dir),
        }
    if dry_run:
        return {
            "ok": True,
            "applied": False,
            "dry_run": True,
            "changed_files": info["changed_files"],
            "diff_stat": info["diff_stat"],
            "message": "补丁校验通过（dry-run 未写入主仓库）",
        }

    ap = subprocess.run(
        [_git_exe(), "-C", str(repo_root), "apply", "-"],
        input=patch_bytes_raw, capture_output=True, timeout=15.0, creationflags=nw,
    )
    if ap.returncode != 0:
        return {
            "ok": False,
            "code": "PATCH_APPLY_FAILED",
            "message": (ap.stderr or b"").decode("utf-8", "replace").strip()[:200],
        }
    return {
        "ok": True,
        "applied": True,
        "changed_files": info["changed_files"],
        "untracked_files": info["untracked_files"],
        "diff_stat": info["diff_stat"],
        "message": "已将工作树补丁安全应用到主仓库（未自动 commit）",
    }


def remove_worktree(task_id: str, *, delete_branch: bool = True) -> dict[str, Any]:
    """清理指定任务的隔离工作树及临时分支。"""
    tid = str(task_id or "").strip()
    with _IDX_LOCK:
        idx = _load_index()
        rec = idx.get(tid)
        if not rec:
            return {"ok": True, "removed": False, "message": "记录不存在或已清理"}
        wt_dir = Path(rec.get("worktree_path") or "")
        repo_root = Path(rec.get("repo_root") or "")
        branch = str(rec.get("branch") or "")
        try:
            wt_resolved = wt_dir.resolve()
            root_resolved = _wt_root().resolve()
            inside_managed = (wt_resolved == root_resolved) or (root_resolved in wt_resolved.parents)
        except Exception:
            inside_managed = False
        if repo_root.is_dir():
            if wt_dir.exists():
                if not inside_managed:
                    return {"ok": False, "code": "WORKTREE_OUTSIDE_MANAGED",
                            "message": "工作树目录不在受管目录内，已拒绝删除"}
                rc_rm, _, err_rm = _run_git(
                    ["worktree", "remove", "--force", str(wt_dir)],
                    cwd=repo_root, timeout=15.0,
                )
                if rc_rm != 0 and wt_dir.exists():
                    return {"ok": False, "code": "WORKTREE_REMOVE_FAILED",
                            "message": f"移除工作树失败: {err_rm[:160]}"}
            if delete_branch and branch.startswith("botcabin/"):
                _run_git(["branch", "-D", branch], cwd=repo_root, timeout=10.0)
        rec["status"] = "removed"
        rec["removed_at"] = time.time()
        _save_index(idx)
        return {"ok": True, "removed": True, "task_id": tid, "branch": branch}


def list_worktrees(active_only: bool = True) -> list[dict[str, Any]]:
    with _IDX_LOCK:
        items = list(_load_index().values())
    if active_only:
        items = [x for x in items if x.get("status") == "active"]
    items.sort(key=lambda x: float(x.get("created_at") or 0), reverse=True)
    return items
