"""ASR 识别后端：OpenAI 兼容 /audio/transcriptions（云端或本地服务）或本地命令。"""

from __future__ import annotations

import io
import json
import os
import wave
import re
import shlex
import subprocess
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import uuid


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


def transcribe(wav: bytes, cfg: dict) -> str:
    engine = (cfg.get("engine") or "openai").strip().lower()
    if engine == "openai":
        text = _transcribe_openai(wav, cfg)
    elif engine == "command":
        text = _transcribe_command(wav, cfg)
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

    req = urllib.request.Request(url, data=bytes(body), method="POST")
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


def _transcribe_command(wav: bytes, cfg: dict) -> str:
    command = cfg.get("command")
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

    tmp = tempfile.NamedTemporaryFile(prefix="voice_", suffix=".wav", delete=False)
    try:
        tmp.write(wav)
        tmp.close()
        has_placeholder = any("{wav}" in str(x) for x in argv)
        argv = [str(x).replace("{wav}", tmp.name) for x in argv]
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
