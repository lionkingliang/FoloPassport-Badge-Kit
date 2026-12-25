"""ASR 识别后端：OpenAI 兼容 /audio/transcriptions（云端或本地服务）或本地命令。

本地命令模式下可选启用常驻 whisper-server（asr.server.enabled）：
按 WAV 时长动态计算 audio_ctx 降低 CPU 编码耗时，模型只加载一次，空闲超时后自动退出。
"""

from __future__ import annotations

import atexit
import io
import json
import math
import os
import re
import shlex
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import wave
from pathlib import Path


class AsrError(RuntimeError):
    """识别失败（配置缺失、网络错误、服务返回错误等）。"""


def normalize_text(text: str) -> str:
    """去掉首尾空白并把连续空白折叠为单个空格。"""
    if not isinstance(text, str):
        return ""
    return re.sub(r"\s+", " ", text).strip()


_converter = None
_converter_loaded = False


def to_simplified(text: str) -> str:
    """繁体中文转简体（OpenCC t2s）；未安装 opencc 时原样返回。"""
    global _converter, _converter_loaded
    if not text:
        return text
    if not _converter_loaded:
        _converter_loaded = True
        try:
            import opencc  # type: ignore

            _converter = opencc.OpenCC("t2s")
        except Exception:  # noqa: BLE001
            _converter = None
    if _converter is None:
        return text
    try:
        return _converter.convert(text)
    except Exception:  # noqa: BLE001
        return text


def _api_key(cfg: dict) -> str:
    return (
        cfg.get("api_key")
        or os.environ.get("VOICE_BRIDGE_API_KEY")
        or os.environ.get("OPENAI_API_KEY")
        or ""
    )


def wav_duration_s(wav: bytes) -> float:
    """读取 WAV 字节串的时长（秒）；解析失败返回 0。"""
    try:
        with wave.open(io.BytesIO(wav), "rb") as w:
            rate = w.getframerate()
            if rate > 0:
                return w.getnframes() / float(rate)
    except Exception:  # noqa: BLE001
        pass
    return 0.0


def effective_timeout(wav: bytes, cfg: dict, default: float = 120.0) -> float:
    """识别命令超时：随录音时长自动放宽，避免长录音在识别中被误判超时。"""
    timeout = float(cfg.get("timeout_s") or default)
    duration = wav_duration_s(wav)
    if duration > 0:
        timeout = max(timeout, duration * 4.0 + 30.0)
    return timeout


def _is_local_url(url: str) -> bool:
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    return host in ("localhost", "127.0.0.1", "::1")


def _decode_output(raw: bytes) -> str:
    """本地命令输出优先按 UTF-8 解码，失败时回退 GBK（Windows 控制台常见）。"""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("gbk", errors="replace")


# ---------------------------------------------------------------------------
# 日志回调
# ---------------------------------------------------------------------------

_log_callback = None


def set_log_callback(cb) -> None:
    """设置日志回调（客户端把常驻识别服务事件写入日志区与 gui.log）。"""
    global _log_callback
    _log_callback = cb


def _log(msg: str) -> None:
    cb = _log_callback
    if cb is None:
        return
    try:
        cb(msg)
    except Exception:  # noqa: BLE001
        pass


# ---------------------------------------------------------------------------
# 命令行解析辅助
# ---------------------------------------------------------------------------

def _command_argv(command) -> list[str]:
    """把 asr.command（字符串或列表）统一解析为 argv 列表。"""
    if not command:
        raise AsrError("asr.command 未配置")
    if isinstance(command, str):
        if os.name == "nt":
            # Windows 下按非 POSIX 规则切分并去掉包裹引号，避免反斜杠被当作转义。
            argv = [
                tok[1:-1] if len(tok) >= 2 and tok[0] == tok[-1] and tok[0] in "\"'"
                else tok
                for tok in shlex.split(command, posix=False)
            ]
        else:
            argv = shlex.split(command, posix=True)
    elif isinstance(command, (list, tuple)):
        argv = [str(x) for x in command]
    else:
        raise AsrError("asr.command 必须是命令列表或字符串")
    if not argv:
        raise AsrError("asr.command 为空")
    return argv


def _arg_value(argv: list[str], names: tuple[str, ...], default=None):
    """读取带值参数（如 -m model / --model=model）的值；未出现返回 default。"""
    for i, tok in enumerate(argv):
        tok = str(tok)
        for name in names:
            if tok == name:
                if i + 1 < len(argv):
                    return str(argv[i + 1])
                return default
            if tok.startswith(name + "="):
                return tok.split("=", 1)[1]
    return default


def _arg_flag(argv: list[str], names: tuple[str, ...]) -> bool:
    """判断命令行中是否出现某个标志参数（不带值）。"""
    for tok in argv:
        tok = str(tok)
        for name in names:
            if tok == name or tok.startswith(name + "="):
                return True
    return False


def _audio_ctx_for(wav: bytes) -> int:
    """按 WAV 时长计算 whisper.cpp audio_ctx（1 帧 = 20ms，默认 1500 = 30 秒）。

    whisper.cpp 固定按 30 秒窗口编码，短录音 CPU 编码耗时占识别总时间约 80%；
    公式 ceil(时长秒 × 50) + 128，限制在 [256, 1500]。
    """
    duration = wav_duration_s(wav)
    if duration <= 0:
        return 1500
    return max(256, min(1500, int(math.ceil(duration * 50.0)) + 128))


def _multipart_body(fields: dict, wav: bytes) -> tuple[bytes, str]:
    boundary = "----VoiceBridge" + uuid.uuid4().hex
    body = bytearray()
    for name, value in fields.items():
        body += (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{name}"\r\n\r\n'
            f"{value}\r\n"
        ).encode("utf-8")
    body += (
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="file"; filename="audio.wav"\r\n'
        "Content-Type: audio/wav\r\n\r\n"
    ).encode("utf-8")
    body += wav
    body += f"\r\n--{boundary}--\r\n".encode("utf-8")
    return bytes(body), boundary


# ---------------------------------------------------------------------------
# 常驻 whisper-server 管理
# ---------------------------------------------------------------------------

_job_handles: list = []


def _bind_kill_on_close(proc) -> None:
    """Windows 下将子进程加入 Kill-on-Close Job Object，父进程异常退出时子进程自动结束。"""
    if os.name != "nt":
        return
    try:
        import ctypes
        from ctypes import wintypes

        class _BASIC_LIMIT(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class _IO_COUNTERS(ctypes.Structure):
            _fields_ = [
                ("ReadOperationCount", ctypes.c_uint64),
                ("WriteOperationCount", ctypes.c_uint64),
                ("OtherOperationCount", ctypes.c_uint64),
                ("ReadTransferCount", ctypes.c_uint64),
                ("WriteTransferCount", ctypes.c_uint64),
                ("OtherTransferCount", ctypes.c_uint64),
            ]

        class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", _BASIC_LIMIT),
                ("IoInfo", _IO_COUNTERS),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        kernel32.SetInformationJobObject.argtypes = [
            wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
        ]
        kernel32.SetInformationJobObject.restype = wintypes.BOOL
        kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        job = kernel32.CreateJobObjectW(None, None)
        if not job:
            return
        info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        info.BasicLimitInformation.LimitFlags = 0x2000
        ok = kernel32.SetInformationJobObject(
            job, 9, ctypes.byref(info), ctypes.sizeof(info)
        )
        handle = getattr(proc, "_handle", None)
        if ok and handle is not None:
            ok = kernel32.AssignProcessToJobObject(job, wintypes.HANDLE(int(handle)))
        if ok:
            _job_handles.append(job)
        else:
            kernel32.CloseHandle(job)
    except Exception:  # noqa: BLE001
        pass


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _port_open(port: int, timeout: float = 0.2) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def _server_exe_for(cli_exe: str) -> str | None:
    """查找与 whisper-cli.exe 同目录的 whisper-server.exe。"""
    path = Path(cli_exe)
    candidates: list[Path] = []
    if str(path.parent) not in ("", "."):
        candidates.append(path.parent / "whisper-server.exe")
        candidates.append(path.parent / "whisper-server")
    else:
        found = shutil.which("whisper-server")
        if found:
            candidates.append(Path(found))
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return None


class _ResidentServer:
    """常驻 whisper-server 进程；空闲超时由 watchdog 线程自动关闭。"""

    def __init__(
        self,
        signature,
        argv: list[str],
        language: str,
        prompt: str,
        idle_timeout: float,
        translate: bool = False,
    ):
        self.signature = signature
        self.argv = argv
        self.language = language
        self.prompt = prompt
        self.idle_timeout = idle_timeout
        self.translate = bool(translate)
        self.proc: subprocess.Popen | None = None
        self.port: int | None = None
        self.last_used = time.monotonic()
        self.busy = 0
        self.closed = False
        self._state_lock = threading.RLock()

    def start(self, timeout: float = 60.0) -> int:
        port = _find_free_port()
        argv = [*self.argv, "--host", "127.0.0.1", "--port", str(port)]
        run_kwargs: dict = {}
        if os.name == "nt":
            run_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            self.proc = subprocess.Popen(
                argv,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                **run_kwargs,
            )
        except OSError as exc:
            raise AsrError(f"无法启动常驻识别服务: {exc}") from exc
        _bind_kill_on_close(self.proc)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            proc = self.proc
            if proc is None:
                break
            if proc.poll() is not None:
                code = proc.returncode
                self.proc = None
                raise AsrError(f"常驻识别服务启动失败（退出码 {code}）")
            if _port_open(port):
                self.port = port
                self.last_used = time.monotonic()
                watchdog = threading.Thread(
                    target=self._watch, name="asr-server-watchdog", daemon=True
                )
                watchdog.start()
                return port
            time.sleep(0.05)
        self.stop()
        raise AsrError("常驻识别服务启动超时")

    def alive(self) -> bool:
        with self._state_lock:
            return (
                not self.closed
                and self.proc is not None
                and self.proc.poll() is None
                and self.port is not None
            )

    def _watch(self) -> None:
        while True:
            time.sleep(1.0)
            with self._state_lock:
                if self.closed:
                    return
                proc = self.proc
                if proc is None or proc.poll() is not None:
                    return
                if self.busy > 0:
                    continue
                if time.monotonic() - self.last_used < self.idle_timeout:
                    continue
            self.stop(
                f"常驻识别服务空闲超过 {self.idle_timeout:g} 秒，已自动关闭"
            )
            return

    def stop(self, reason: str | None = None) -> None:
        with self._state_lock:
            if self.closed:
                return
            self.closed = True
            proc = self.proc
            self.proc = None
            self.port = None
        if proc is not None:
            try:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=2.0)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        try:
                            proc.wait(timeout=2.0)
                        except subprocess.TimeoutExpired:
                            pass
            except Exception:  # noqa: BLE001
                pass
        if reason:
            _log(reason)

    def transcribe(self, wav: bytes, timeout: float) -> str:
        with self._state_lock:
            if self.closed or self.proc is None or self.port is None:
                raise AsrError("常驻识别服务已停止")
            if self.proc.poll() is not None:
                raise AsrError("常驻识别服务进程已退出")
            self.busy += 1
            self.last_used = time.monotonic()
        try:
            return self._post(wav, timeout)
        finally:
            with self._state_lock:
                self.busy = max(0, self.busy - 1)
                self.last_used = time.monotonic()

    def _post(self, wav: bytes, timeout: float) -> str:
        url = f"http://127.0.0.1:{self.port}/inference"
        fields = {
            "response_format": "text",
            "audio_ctx": str(_audio_ctx_for(wav)),
        }
        if self.language:
            fields["language"] = str(self.language)
        if self.translate:
            fields["translate"] = "true"
        elif self.prompt:
            fields["prompt"] = str(self.prompt)
        body, boundary = _multipart_body(fields, wav)
        req = urllib.request.Request(url, data=body, method="POST")
        req.add_header("Content-Type", f"multipart/form-data; boundary={boundary}")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:300]
            raise AsrError(f"常驻识别服务返回 HTTP {exc.code}: {detail}") from exc
        except Exception as exc:  # noqa: BLE001
            raise AsrError(f"常驻识别服务请求失败: {exc}") from exc
        try:
            data = json.loads(raw)
            text = data.get("text", "") if isinstance(data, dict) else raw
        except json.JSONDecodeError:
            text = raw
        return normalize_text(str(text))


_server_lock = threading.Lock()
_server: _ResidentServer | None = None
_server_failed_sig = None
_server_failed_at = 0.0
_SERVER_RETRY_COOLDOWN = 30.0


_TRANSLATE_MODEL_PRIORITY = ("small", "base", "medium", "large-v3", "large")
_logged_notes: set[str] = set()


def _log_note_once(note: str) -> None:
    if note and note not in _logged_notes:
        _logged_notes.add(note)
        _log(note)


def _translate_model_candidates(models_dir: Path) -> list[Path]:
    """可用的非 turbo 模型（Whisper 离线翻译要求 non-turbo 模型）。"""
    try:
        files = [
            p
            for p in models_dir.glob("ggml-*.bin")
            if p.is_file() and "turbo" not in p.name.lower()
        ]
    except OSError:
        return []

    def rank(path: Path):
        low = path.name.lower()
        for i, key in enumerate(_TRANSLATE_MODEL_PRIORITY):
            if key in low:
                return (i, low)
        return (len(_TRANSLATE_MODEL_PRIORITY), low)

    return sorted(files, key=rank)


def _strip_prompt_args(argv: list[str]) -> list[str]:
    """去掉 --prompt 及其值（翻译任务不需要提示词，避免干扰源语言判定）。"""
    out: list[str] = []
    skip_next = False
    for tok in argv:
        s = str(tok)
        if skip_next:
            skip_next = False
            continue
        if s == "--prompt":
            skip_next = True
            continue
        if s.startswith("--prompt="):
            continue
        out.append(s)
    return out


def _resolve_translate_command(command) -> tuple[list[str], str]:
    """构造离线翻译命令：turbo 模型自动换 non-turbo、去 prompt、加 -tr。"""
    argv = _command_argv(command)
    model = _arg_value(argv, ("-m", "--model"))
    note = ""
    if model and "turbo" in Path(str(model)).name.lower():
        alt = next(iter(_translate_model_candidates(Path(str(model)).parent)), None)
        if alt is None:
            raise AsrError(
                "Whisper 离线翻译需要非 turbo 模型（如 ggml-small-q5_1.bin）；"
                "请在客户端「设置 → 模型与加速组件」下载或导入后重试"
            )
        for i, tok in enumerate(argv):
            s = str(tok)
            if s in ("-m", "--model") and i + 1 < len(argv):
                argv[i + 1] = str(alt)
                break
            if s.startswith("--model="):
                argv[i] = f"--model={alt}"
                break
        note = f"离线翻译不支持 turbo 模型，已自动切换到 {alt.name}"
    argv = _strip_prompt_args(argv)
    if not _arg_flag(argv, ("-tr", "--translate")):
        argv.insert(1, "-tr")
    return argv, note


def _translate_config(cfg: dict) -> tuple[dict, str]:
    command = cfg.get("command")
    if not command:
        raise AsrError("Whisper 离线翻译需要本地识别命令（asr.command）")
    argv, note = _resolve_translate_command(command)
    cfg2 = dict(cfg)
    cfg2["command"] = argv
    return cfg2, note


DEFAULT_ZH_PROMPT = "以下是普通话语音，请用简体中文转写。"
_LEGACY_EN_PROMPT_MARK = "Mandarin Chinese speech"


def _normalize_zh_prompt(prompt: str) -> str:
    """把空提示词或旧版英文提示词替换为中文引导提示。

    whisper-server 在英文 --prompt 下会把中文语音稳定地转写成英文，
    因此服务端改用中文提示，并在每次请求中下发。
    """
    text = (prompt or "").strip()
    if not text or _LEGACY_EN_PROMPT_MARK in text:
        return DEFAULT_ZH_PROMPT
    return text


def _build_server_plan(cfg: dict, server_cfg: dict, translate: bool = False):
    """由 asr.command 与 asr.server 配置生成常驻服务启动参数。"""
    argv = _command_argv(cfg.get("command"))
    server_exe = _server_exe_for(argv[0])
    if not server_exe:
        raise AsrError(
            f"未找到 whisper-server.exe（应与 {argv[0]} 同目录）"
        )

    def pick(server_key: str, names: tuple[str, ...], default=None):
        override = server_cfg.get(server_key)
        if override not in (None, "", 0):
            return str(override)
        value = _arg_value(argv, names)
        return value if value not in (None, "") else default

    model = pick("model", ("-m", "--model"), "")
    if not model:
        raise AsrError("常驻识别服务缺少模型参数（asr.command 中未找到 -m/--model）")

    language = pick("language", ("-l", "--language"), cfg.get("language") or "")
    threads = pick("threads", ("-t", "--threads"), "")
    prompt = (
        ""
        if translate
        else _normalize_zh_prompt(pick("prompt", ("--prompt",), ""))
    )
    beam_size = _arg_value(argv, ("-bs", "--beam-size"))
    best_of = _arg_value(argv, ("-bo", "--best-of"))
    no_fallback = _arg_flag(argv, ("-nf", "--no-fallback"))

    server_argv = [server_exe]
    server_argv += ["-m", model]
    if language:
        server_argv += ["-l", language]
    if threads:
        server_argv += ["-t", str(threads)]
    if beam_size:
        server_argv += ["-bs", str(beam_size)]
    if best_of:
        server_argv += ["-bo", str(best_of)]
    if no_fallback:
        server_argv += ["-nf"]
    # 提示词改为每次请求下发，不放进服务启动参数。

    try:
        idle_timeout = float(server_cfg.get("idle_timeout_s", 60) or 60)
    except (TypeError, ValueError):
        idle_timeout = 60.0
    if idle_timeout <= 0:
        idle_timeout = 60.0

    signature = (tuple(server_argv), idle_timeout, prompt, bool(translate))
    return signature, server_argv, language, prompt, idle_timeout


def _get_resident_server(
    signature, server_argv, language, prompt, idle_timeout, translate=False
) -> _ResidentServer:
    global _server, _server_failed_sig, _server_failed_at
    with _server_lock:
        if _server is not None and _server.alive() and _server.signature == signature:
            return _server
        if _server is not None:
            _server.stop()
            _server = None
        now = time.monotonic()
        if _server_failed_sig == signature and now - _server_failed_at < _SERVER_RETRY_COOLDOWN:
            raise AsrError("常驻识别服务近期启动失败，暂用命令行模式")
        server = _ResidentServer(signature, server_argv, language, prompt, idle_timeout, translate)
        try:
            port = server.start()
        except Exception as exc:
            _server_failed_sig = signature
            _server_failed_at = time.monotonic()
            raise AsrError(str(exc)) from exc
        _server = server
        _server_failed_sig = None
        _log(
            f"常驻识别服务已启动（端口 {port}，空闲 {idle_timeout:g} 秒后自动关闭）"
        )
        return server


def _transcribe_server(wav: bytes, cfg: dict, server_cfg: dict, translate: bool = False) -> str:
    global _server
    if translate:
        cfg, note = _translate_config(cfg)
        _log_note_once(note)
    signature, server_argv, language, prompt, idle_timeout = _build_server_plan(
        cfg, server_cfg, translate
    )
    server = _get_resident_server(
        signature, server_argv, language, prompt, idle_timeout, translate
    )
    try:
        return server.transcribe(wav, effective_timeout(wav, cfg, 120.0))
    except Exception as exc:
        with _server_lock:
            if _server is server:
                server.stop()
                _server = None
        raise AsrError(str(exc)) from exc


def shutdown() -> None:
    """关闭常驻识别服务（客户端退出时调用）。"""
    global _server
    with _server_lock:
        server = _server
        _server = None
    if server is not None:
        server.stop()


atexit.register(shutdown)


def transcribe(wav: bytes, cfg: dict, translate: bool = False) -> str:
    engine = (cfg.get("engine") or "openai").strip().lower()
    if translate and engine != "command":
        raise AsrError("Whisper 离线翻译仅支持本地命令引擎（asr.engine=command）")
    if engine == "openai":
        text = _transcribe_openai(wav, cfg)
    elif engine == "command":
        text = None
        server_cfg = cfg.get("server")
        if isinstance(server_cfg, dict) and server_cfg.get("enabled"):
            try:
                text = _transcribe_server(wav, cfg, server_cfg, translate)
            except Exception as exc:  # noqa: BLE001
                _log(f"常驻识别服务不可用，回退命令行识别: {exc}")
        if text is None:
            text = _transcribe_command(wav, cfg, translate)
    else:
        raise AsrError(f"未知的 ASR 引擎: {engine}（可选 openai / command）")
    text = normalize_text(text)
    if cfg.get("to_simplified", True):
        text = normalize_text(to_simplified(text))
    return text


def _transcribe_openai(wav: bytes, cfg: dict) -> str:
    base = (cfg.get("base_url") or "https://api.openai.com/v1").rstrip("/")
    url = base + "/audio/transcriptions"
    key = _api_key(cfg)
    if not key and not _is_local_url(url):
        raise AsrError(
            "未配置 API Key（在 config.json 的 asr.api_key 或环境变量 "
            "VOICE_BRIDGE_API_KEY / OPENAI_API_KEY 中设置）"
        )
    fields = {"model": cfg.get("model") or "whisper-1"}
    language = cfg.get("language")
    if language:
        fields["language"] = str(language)

    body, boundary = _multipart_body(fields, wav)
    req = urllib.request.Request(url, data=body, method="POST")
    req.add_header("Content-Type", f"multipart/form-data; boundary={boundary}")
    if key:
        req.add_header("Authorization", f"Bearer {key}")
    timeout = float(cfg.get("timeout_s") or 60)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:300]
        raise AsrError(f"ASR 接口返回 HTTP {exc.code}: {detail}") from exc
    except Exception as exc:  # noqa: BLE001
        raise AsrError(f"无法连接 ASR 接口: {exc}") from exc

    try:
        data = json.loads(raw)
        text = data.get("text", "") if isinstance(data, dict) else str(data)
    except json.JSONDecodeError:
        text = raw
    return normalize_text(text)


def _transcribe_command(wav: bytes, cfg: dict, translate: bool = False) -> str:
    if translate:
        cfg, note = _translate_config(cfg)
        _log_note_once(note)
    argv = _command_argv(cfg.get("command"))
    tmp = tempfile.NamedTemporaryFile(prefix="voice_", suffix=".wav", delete=False)
    try:
        tmp.write(wav)
        tmp.close()
        has_placeholder = any("{wav}" in str(x) for x in argv)
        argv = [str(x).replace("{wav}", tmp.name) for x in argv]
        # 动态 audio_ctx：短录音不再按 30 秒窗口编码（用户命令已带 -ac 时不覆盖）。
        if not _arg_flag(argv, ("-ac", "--audio-ctx")):
            argv.extend(["-ac", str(_audio_ctx_for(wav))])
        if not has_placeholder:
            argv.append(tmp.name)
        timeout = effective_timeout(wav, cfg, 120.0)
        # Windows 下避免控制台程序（whisper-cli 等）从 GUI 弹出黑色控制台窗口。
        run_kwargs: dict = {}
        if os.name == "nt":
            run_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            proc = subprocess.run(argv, capture_output=True, timeout=timeout, **run_kwargs)
        except FileNotFoundError as exc:
            raise AsrError(f"找不到本地识别命令: {argv[0]}") from exc
        except subprocess.TimeoutExpired as exc:
            raise AsrError("本地识别命令超时") from exc
        if proc.returncode != 0:
            err = proc.stderr.decode("utf-8", errors="replace").strip()[:300]
            raise AsrError(f"本地识别命令失败（退出码 {proc.returncode}）: {err}")
        text = _decode_output(proc.stdout)
        return normalize_text(text)
    finally:
        try:
            os.unlink(tmp.name)
        except OSError:
            pass
