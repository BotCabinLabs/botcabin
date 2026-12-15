# -*- coding: utf-8 -*-
"""install_voice.py —— 语音入口·识别引擎一键安装(用户机器本地执行)。

流程:能力闸 → pip 装 sherpa-onnx(仅 CPU 推理) → 多镜像下载中文流式模型(~90MB)
→ Windows SAPI 合成语音自检(不依赖真实麦克风即可验证全栈)
→ 状态写 data/voice_state.json(体检页轮询展示)。

红线:一切下载/识别都在用户机器上完成;我们服务器只发这个脚本本身。
"""
import ctypes
import json
import os
import shutil
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HOME = Path(os.path.expanduser("~"))
TARGET = Path(os.environ.get("XIAOZHI_BRIDGE_ROOT") or (HOME / "xiaozhi-bridge"))
DATA = TARGET / "data"
STATE = (DATA / "voice_state.json").resolve()
VOICE_DIR = (HOME / ".xiaozhi-voice").resolve()
MODEL_DIR = (VOICE_DIR / "model").resolve()
SMOKE_WAV = (VOICE_DIR / "smoke.wav").resolve()

# 固定字面量下载源(https):HuggingFace 官方仓经国内镜像,单文件独立下载+断点续传
# 模型:csukuangfj/sherpa-onnx-streaming-zipformer-zh-int8-2025-06-30(总 ~160MB,
# 比旧 437MB tarball 砍 63%;transducer 结构,含 decoder/joiner)
HF_BASE = ("https://hf-mirror.com/"
           "csukuangfj/sherpa-onnx-streaming-zipformer-zh-int8-2025-06-30/resolve/main/")
HF_BASES = (HF_BASE,
            "https://huggingface.co/"
            "csukuangfj/sherpa-onnx-streaming-zipformer-zh-int8-2025-06-30/resolve/main/")
MODEL_FILES = ("encoder.int8.onnx", "decoder.onnx", "joiner.int8.onnx", "tokens.txt")
VALID_HOSTS = ("hf-mirror.com", "huggingface.co")


def _safe(p) -> Path:
    """路径规范化+锚点校验:所有文件操作限定在 VOICE_DIR / DATA 内。"""
    p = Path(p).resolve()
    anchors = (VOICE_DIR, DATA)
    if not any(p == a or a in p.parents for a in anchors):
        raise ValueError(f"path escapes anchor: {p}")
    return p


def set_state(phase, progress="", model="", smoke_text="", error=""):
    DATA.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(
        {"phase": phase, "progress": str(progress)[:180], "model": model,
         "smoke_text": smoke_text, "error": str(error)[:300], "ts": time.time(),
         "pid": os.getpid()},
        ensure_ascii=False), encoding="utf-8")


def _pid_alive(pid) -> bool:
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    h = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
    if h:
        ctypes.windll.kernel32.CloseHandle(h)
        return True
    return False


def fail(msg):
    print("[voice] FAIL:", msg, flush=True)
    set_state("error", error=msg)
    sys.exit(1)


def check_hw():
    cores = os.cpu_count() or 1

    class MS(ctypes.Structure):
        _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

    ms = MS()
    ms.dwLength = ctypes.sizeof(MS)
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(ms))
    ram = ms.ullTotalPhys / (1024 ** 3)
    disk = shutil.disk_usage(str(HOME)).free / (1024 ** 3)
    ok = cores >= 2 and ram >= 4 and disk >= 2
    print(f"[voice] hw: cpu={cores} ram={ram:.1f}GB disk={disk:.1f}GB -> "
          f"{'OK' if ok else 'NO'}(最低 2核/4GB,推荐 4核/8GB)", flush=True)
    return ok


def ensure_sherpa():
    try:
        import sherpa_onnx  # noqa: F401
        print("[voice] sherpa-onnx already installed", flush=True)
        return
    except ImportError:
        pass
    set_state("installing", "pip 安装 sherpa-onnx…")
    # 国内网络实测 PyPI 直连可能极慢:先清华镜像,失败再回退官方源
    last_err = ""
    for label, extra in (("清华镜像",
                          ["-i", "https://pypi.tuna.tsinghua.edu.cn/simple"]),
                         ("官方源", [])):
        try:
            set_state("installing", f"pip 安装 sherpa-onnx({label})…")
            r = subprocess.run([sys.executable, "-m", "pip", "install",
                                "sherpa-onnx", *extra],
                               capture_output=True, text=True, timeout=900)
            if r.returncode == 0:
                print("[voice] sherpa-onnx installed via", label, flush=True)
                return
            last_err = ((r.stderr or "") or (r.stdout or "")).strip()[:200]
        except subprocess.TimeoutExpired:
            last_err = f"{label} 超时(900s)"
        print(f"[voice] pip via {label} failed: {last_err}", flush=True)
    fail("pip 安装 sherpa-onnx 失败:" + last_err)


def _dl_resume(url: str, dst: Path) -> int:
    """带断点续传的下载:Range 续传 + 完整性校验,部分文件跨镜像复用。
    返回最终字节数;未完成/服务器不支持 Range 时按序重试。"""
    from urllib.parse import urlsplit
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.hostname not in VALID_HOSTS:
        raise ValueError(f"非法下载地址:{url[:80]}")
    dst = _safe(dst)
    last_prog = 0
    for cycle in range(30):
        got = dst.stat().st_size if dst.exists() else 0
        req = urllib.request.Request(
            url, headers={"User-Agent": "xiaozhi-bridge/1.0",
                          "Range": f"bytes={got}-"})
        try:
            with urllib.request.urlopen(req, timeout=90) as resp:
                status = resp.status
                cl = int(resp.headers.get("Content-Length") or 0)
                if status == 206:
                    target = got + cl
                else:
                    got = 0
                    target = cl
                with dst.open("r+b" if (dst.exists() and status == 206) else "wb") as f:
                    if status == 206:
                        f.seek(got)
                    else:
                        f.truncate(0)
                    while True:
                        chunk = resp.read(1024 * 512)
                        if not chunk:
                            break
                        f.write(chunk)
                        got += len(chunk)
                        if got - last_prog >= 5 * 1024 * 1024:
                            last_prog = got
                            mb = got / (1024 * 1024)
                            msg = (f"下载模型 {mb:.1f}MB"
                                   + (f"/{target / (1024 * 1024):.0f}MB" if target else ""))
                            print("[voice]", msg, flush=True)
                            set_state("installing", msg)
            if target and got >= target:
                return got
            if not target and got > 10 * 1024 * 1024:
                return got  # 无 Content-Length:交给 tar 校验定生死
            print(f"[voice] incomplete at {got}/{target}, will resume", flush=True)
        except urllib.error.HTTPError as e:
            if e.code in (401, 403, 404):
                raise  # 致命:资源不存在/无权限,续传无意义
            print(f"[voice] dl cycle {cycle + 1} http {e.code}, resume...", flush=True)
        except Exception as e:
            print(f"[voice] dl cycle {cycle + 1} error: {str(e)[:120]}, resume...", flush=True)
        time.sleep(min(5 + cycle * 2, 30))
    raise RuntimeError(f"下载未完成(最终 {got}B),已重试 30 轮")


def ensure_model():
    have = (MODEL_DIR.is_dir()
            and (MODEL_DIR / "tokens.txt").is_file()
            and any(f.name.startswith("encoder") for f in MODEL_DIR.iterdir()))
    if have:
        print("[voice] model already present", flush=True)
        return
    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    for fname in MODEL_FILES:
        dst = MODEL_DIR / fname
        if dst.is_file() and dst.stat().st_size > 0:
            print(f"[voice] {fname} already present", flush=True)
            continue
        done = False
        for base in HF_BASES:
            try:
                set_state("installing", f"下载 {fname}…")
                n = _dl_resume(base + fname, dst)
                if n < 1024:
                    raise RuntimeError(f"{fname} 体积异常 {n}B")
                done = True
                break
            except Exception as e:
                print(f"[voice] {fname} via {urlsplit(base).hostname} failed: {str(e)[:120]}",
                      flush=True)
        if not done:
            fail(f"{fname} 双源均失败")
    if not (MODEL_DIR / "tokens.txt").is_file():
        fail("模型文件不完整(缺 tokens.txt)")
    print("[voice] model ready:", MODEL_DIR, flush=True)


def synth_smoke_wav(path: Path):
    """下载模型官方中文测试音频作自检素材(locale 无关,判据可靠)。"""
    path = _safe(path)
    url = HF_BASE + "test_wavs/0.wav"
    for attempt in range(6):
        try:
            r = subprocess.run(["curl.exe", "-s", "-L", "--max-time", "90",
                                "-o", str(path), url],
                               capture_output=True, text=True, timeout=120)
            if path.is_file() and path.stat().st_size > 50 * 1024:
                return
            print(f"[voice] test wav attempt {attempt + 1}: rc={r.returncode} "
                  f"size={path.stat().st_size if path.exists() else 0}", flush=True)
        except Exception as e:
            print(f"[voice] test wav attempt {attempt + 1} error: {str(e)[:120]}", flush=True)
        time.sleep(5)
    raise RuntimeError("自检音频下载失败(镜像波动)——稍后重跑 install_voice.py 即可续")


def smoke_test():
    set_state("installing", "识别自检(官方中文样本回读)…")
    import wave

    import sherpa_onnx

    def pick(prefix):
        cands = sorted(f.name for f in MODEL_DIR.iterdir() if f.name.startswith(prefix))
        if not cands:
            raise RuntimeError(f"模型缺少 {prefix}* 文件")
        for f in cands:
            if "int8" in f:
                return f
        return cands[0]

    synth_smoke_wav(SMOKE_WAV)
    samples = []
    with wave.open(str(SMOKE_WAV), "rb") as w:
        sr = w.getframerate()
        raw = w.readframes(w.getnframes())
    import array
    samples = array.array("h")
    samples.frombytes(raw)

    recognizer = sherpa_onnx.OnlineRecognizer.from_transducer(
        tokens=str(MODEL_DIR / "tokens.txt"),
        encoder=str(MODEL_DIR / pick("encoder")),
        decoder=str(MODEL_DIR / pick("decoder")),
        joiner=str(MODEL_DIR / pick("joiner")),
        num_threads=2,
        decoding_method="greedy_search",
    )
    s = recognizer.create_stream()
    s.accept_waveform(16000, [v / 32768.0 for v in samples])
    s.input_finished()
    while recognizer.is_ready(s):
        recognizer.decode_stream(s)
    text = (recognizer.get_result(s) or "").strip()
    print("[voice] smoke recognize:", text, flush=True)
    has_cjk = any("\u4e00" <= ch <= "\u9fff" for ch in text)
    if not text or not has_cjk:
        fail("识别自检未产出中文文本(text=" + text[:60] + ")")
    set_state("ok", model="streaming-zipformer-zh-int8", smoke_text=text)
    SMOKE_WAV.unlink(missing_ok=True)


def main():
    try:
        # 单实例锁:仅当记录中的安装进程仍存活时才拒绝第二个实例;
        # 进程已死(被杀/崩溃)则锁自动失效,直接接管重跑。
        try:
            st = json.loads(STATE.read_text(encoding="utf-8"))
            if (st.get("phase") == "installing"
                    and _pid_alive(st.get("pid"))
                    and time.time() - st.get("ts", 0) < 1800):
                print("[voice] another install is running (pid", st.get("pid"),
                      "alive), exit", flush=True)
                sys.exit(0)
        except Exception:
            pass
        set_state("installing", "硬件能力检测…")
        if not check_hw():
            fail("硬件低于最低线(2核/4GB/磁盘2GB)——建议用文本输入")
        ensure_sherpa()
        ensure_model()
        smoke_test()
        print("[voice] ALL DONE", flush=True)
    except SystemExit:
        raise
    except Exception as e:
        fail(f"未预期异常:{e}"[:280])


if __name__ == "__main__":
    main()
