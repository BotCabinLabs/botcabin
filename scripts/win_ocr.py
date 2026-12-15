# -*- coding: utf-8 -*-
"""win_ocr.py —— Windows 自带 OCR（Windows.Media.Ocr，经 PowerShell 调用）。

纯 GUI 客户端（QwenWork）没有 DOM 可读：技能菜单的行、composer 里的技能芯片
只能从截图识别。这里调用系统自带 OCR 引擎，不装第三方包、不联网。

  read_words(png_path)   识别一张图，返回 [{text,x,y,w,h}]；不可用返回 None
  read_image(img)        PIL.Image 版本（临时落盘，用完即删）
  lines(words)           同一行的词合并成一行
  find_text(words, ...)  按精确文本定位，返回 (x, y, w, h) 或 None

OCR 不可用（无语言包 / PowerShell 被禁用 / 超时）时一律返回 None，
调用方必须降级并如实标注「未校验」，不能当成识别成功。
"""
from __future__ import annotations

import base64
import os
import subprocess
import tempfile
import time

# 单引号里的路径来自调用方生成的临时文件名；这里改用环境变量传入，避免拼接。
_PS = r"""
[Console]::OutputEncoding=[Text.Encoding]::UTF8
$ErrorActionPreference='Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null=[Windows.Storage.StorageFile,Windows.Storage,ContentType=WindowsRuntime]
$null=[Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime]
$null=[Windows.Graphics.Imaging.BitmapDecoder,Windows.Graphics,ContentType=WindowsRuntime]
$null=[Windows.Globalization.Language,Windows.Globalization,ContentType=WindowsRuntime]
$asTaskGeneric=([System.WindowsRuntimeSystemExtensions].GetMethods()|Where-Object{$_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'})[0]
function Await($t,$rt){$a=$asTaskGeneric.MakeGenericMethod($rt);$n=$a.Invoke($null,@($t));$n.Wait(-1)|Out-Null;$n.Result}
$f=Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($env:BC_OCR_IMAGE)) ([Windows.Storage.StorageFile])
$s=Await ($f.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
$d=Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($s)) ([Windows.Graphics.Imaging.BitmapDecoder])
$b=Await ($d.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
$e=$null
$l=New-Object Windows.Globalization.Language 'zh-Hans'
if([Windows.Media.Ocr.OcrEngine]::IsLanguageSupported($l)){$e=[Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($l)}
if(-not $e){$e=[Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()}
if(-not $e){Write-Output 'NO_ENGINE';exit 2}
$r=Await ($e.RecognizeAsync($b)) ([Windows.Media.Ocr.OcrResult])
foreach($line in $r.Lines){foreach($word in $line.Words){$q=$word.BoundingRect;Write-Output ('{0}|{1},{2},{3},{4}' -f $word.Text,[int]$q.X,[int]$q.Y,[int]$q.Width,[int]$q.Height)}}
"""

_PUNCT = ".,;:·'\"“”‘’()（）[]【】<>|_-"
# 同一行里相邻词的纵向重叠比例门槛、词间最大空隙
_OVERLAP = 0.5


def _powershell() -> str | None:
    from pathlib import Path
    root = os.environ.get("SystemRoot") or r"C:\Windows"
    for rel in (r"System32\WindowsPowerShell\v1.0\powershell.exe",
                r"Sysnative\WindowsPowerShell\v1.0\powershell.exe"):
        p = Path(root) / rel
        if p.is_file():
            return str(p)
    return None


def read_words(png_path: str, timeout: float = 60.0):
    """识别一张 PNG。返回词列表；OCR 不可用或失败返回 None。"""
    exe = _powershell()
    if not exe:
        return None
    env = dict(os.environ, BC_OCR_IMAGE=str(png_path))
    enc = base64.b64encode(_PS.encode("utf-16-le")).decode()
    try:
        r = subprocess.run(
            [exe, "-NoProfile", "-NonInteractive", "-EncodedCommand", enc],
            capture_output=True, timeout=timeout, env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception:
        return None
    if r.returncode != 0 or b"NO_ENGINE" in r.stdout:
        return None
    out = []
    for ln in r.stdout.decode("utf-8", "replace").splitlines():
        ln = ln.strip()
        if not ln or ln.startswith("#< CLIXML"):
            continue
        text, sep, box = ln.rpartition("|")
        if not sep:
            continue
        try:
            x, y, w, h = [int(float(v)) for v in box.split(",")]
        except ValueError:
            continue
        text = text.strip()
        if text:
            out.append({"text": text, "x": x, "y": y, "w": w, "h": h})
    return out


def read_image(img, timeout: float = 60.0):
    """识别 PIL.Image（截图）。Pillow 缺失或 OCR 不可用返回 None。"""
    if img is None:
        return None
    fd, path = tempfile.mkstemp(prefix="bc-ocr-", suffix=".png")
    os.close(fd)
    try:
        img.save(path, format="PNG")
        return read_words(path, timeout=timeout)
    except Exception:
        return None
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


def _rows(words):
    """按纵向中心聚类成行; 每行是按 x 排好序的词列表。"""
    ws = sorted(words, key=lambda t: (t["y"] + t["h"] / 2, t["x"]))
    rows: list[list[dict]] = []
    for wd in ws:
        cy = wd["y"] + wd["h"] / 2
        for row in rows:
            ry = sum(t["y"] + t["h"] / 2 for t in row) / len(row)
            rh = sum(t["h"] for t in row) / len(row)
            if abs(cy - ry) <= max(3.0, _OVERLAP * min(rh, wd["h"])):
                row.append(wd)
                break
        else:
            rows.append([wd])
    return rows


def lines(words):
    """把同一行的词合并: [{text, parts, x, y, w, h}]（text 以空格连接）。"""
    out = []
    for row in _rows(words):
        row.sort(key=lambda t: t["x"])
        out.append({
            "text": " ".join(t["text"] for t in row),
            "parts": [t["text"] for t in row],
            "x": min(t["x"] for t in row),
            "y": min(t["y"] for t in row),
            "w": max(t["x"] + t["w"] for t in row) - min(t["x"] for t in row),
            "h": max(t["y"] + t["h"] for t in row) - min(t["y"] for t in row)})
    return out


def _norm(s: str) -> str:
    """比对用: 去掉标点与空格、转小写(OCR 会把连字符读成各种符号)。"""
    return "".join(ch for ch in (s or "") if ch not in _PUNCT).lower()


def _box(seg):
    x0 = min(t["x"] for t in seg)
    y0 = min(t["y"] for t in seg)
    x1 = max(t["x"] + t["w"] for t in seg)
    y1 = max(t["y"] + t["h"] for t in seg)
    return (x0, y0, x1 - x0, y1 - y0)


def find_text(words, text: str, region=None, last: bool = False):
    """在词列表里精确定位 text（忽略大小写与标点，允许被 OCR 拆成多段）。

    region=(x0, y0, x1, y1) 限定命中框中心点的范围。返回命中的
    (x, y, w, h)（图像像素），没有则 None。只认「整串相等」:
    'qw-pages' 不会命中 'qw-pages-supabase'。
    """
    if not words or not text:
        return None
    target = _norm(text)
    if not target:
        return None
    boxes = []
    for row in _rows(words):
        parts = [_norm(t["text"]) for t in row]
        i = 0
        while i < len(row):
            acc = ""
            for j in range(i, min(i + 4, len(row))):
                acc += parts[j]
                if len(acc) >= len(target):
                    break
            if acc == target:
                box = _box(row[i:j + 1])
                if region:
                    rx0, ry0, rx1, ry1 = region
                    cx, cy = box[0] + box[2] / 2, box[1] + box[3] / 2
                    if rx0 <= cx <= rx1 and ry0 <= cy <= ry1:
                        boxes.append(box)
                else:
                    boxes.append(box)
                i = j + 1
                continue
            i += 1
    if not boxes:
        return None
    boxes.sort(key=lambda b: (b[1], b[0]))
    return boxes[-1] if last else boxes[0]


def read_region(img, region, timeout: float = 60.0):
    """识别截图中的一个区域(裁剪后识别, 更快更准)。返回词列表或 None;
    词坐标相对于裁剪区域。"""
    if img is None:
        return None
    return read_image(img.crop(region), timeout=timeout)
