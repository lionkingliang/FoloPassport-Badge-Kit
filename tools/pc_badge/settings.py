"""电脑端工具的设置表单 ↔ config.json 转换（不依赖 tkinter，可单独单元测试）。"""

from __future__ import annotations

import copy
import io
import json
import os
import shlex
import shutil
import subprocess
import sys
import wave
from pathlib import Path

if getattr(sys, "frozen", False):
    HERE = Path(sys.executable).resolve().parent
else:
    HERE = Path(__file__).resolve().parent
VALID_ENGINES = ("openai", "command")


def command_to_text(command) -> str:
    """把 asr.command（列表或字符串）转成界面上可编辑的一行命令。"""
    if isinstance(command, (list, tuple)):
        argv = [str(x) for x in command]
        if not argv:
            return ""
        if os.name == "nt":
            return subprocess.list2cmdline(argv)
        return shlex.join(argv)
    if command is None:
        return ""
    return str(command)


def text_to_command(text: str):
    """把界面输入的一行命令转成配置值；留空返回空列表。"""
    text = (text or "").strip()
    return text if text else []


VALID_TRANSLATE_ENGINES = ("ai", "whisper")


def cfg_to_form(cfg: dict) -> dict:
    asr_cfg = cfg.get("asr") or {}
    engine = str(asr_cfg.get("engine") or "openai").strip().lower()
    if engine not in VALID_ENGINES:
        engine = "openai"
    polish_cfg = cfg.get("polish") or {}
    server_cfg = asr_cfg.get("server") if isinstance(asr_cfg.get("server"), dict) else {}
    translate_cfg = cfg.get("translate") if isinstance(cfg.get("translate"), dict) else {}
    translate_engine = str(translate_cfg.get("engine") or "ai").strip().lower()
    if translate_engine not in VALID_TRANSLATE_ENGINES:
        translate_engine = "ai"
    return {
        "device_name": str(cfg.get("device_name") or ""),
        "auto_paste": bool(cfg.get("auto_paste", True)),
        "hotwords": str(cfg.get("hotwords") or ""),
        "engine": engine,
        "base_url": str(asr_cfg.get("base_url") or ""),
        "api_key": str(asr_cfg.get("api_key") or ""),
        "model": str(asr_cfg.get("model") or "whisper-1"),
        "language": str(asr_cfg.get("language") or ""),
        "timeout_s": str(asr_cfg.get("timeout_s") or 60),
        "command": command_to_text(asr_cfg.get("command")),
        "server_enabled": bool(server_cfg.get("enabled", True)),
        "server_idle_timeout_s": str(server_cfg.get("idle_timeout_s") or 60),
        "polish_enabled": bool(polish_cfg.get("enabled", False)),
        "polish_base_url": str(polish_cfg.get("base_url") or "https://api.deepseek.com/v1"),
        "polish_api_key": str(polish_cfg.get("api_key") or ""),
        "polish_model": str(polish_cfg.get("model") or "deepseek-chat"),
        "polish_timeout_s": str(polish_cfg.get("timeout_s") or 20),
        "polish_prompt": str(polish_cfg.get("prompt") or ""),
        "translate_enabled": bool(translate_cfg.get("enabled", False)),
        "translate_engine": translate_engine,
    }


def _parse_timeout(value, default: float = 60.0):
    try:
        parsed = float(str(value).strip())
    except (TypeError, ValueError):
        return default
    if parsed <= 0:
        return default
    return int(parsed) if parsed == int(parsed) else parsed


def form_to_cfg(form: dict, base: dict) -> dict:
    """用表单值更新已有配置（保留服务 UUID 等表单外的字段）。"""
    cfg = copy.deepcopy(base)
    cfg["device_name"] = (
        (form.get("device_name") or "").strip()
        or cfg.get("device_name")
        or "FoloPassport-Mic"
    )
    cfg["auto_paste"] = bool(form.get("auto_paste", True))
    cfg["hotwords"] = (form.get("hotwords") or "").strip()
    asr_cfg = cfg.setdefault("asr", {})
    engine = str(form.get("engine") or "openai").strip().lower()
    if engine not in VALID_ENGINES:
        engine = "openai"
    asr_cfg["engine"] = engine
    asr_cfg["base_url"] = (form.get("base_url") or "").strip()
    asr_cfg["api_key"] = (form.get("api_key") or "").strip()
    asr_cfg["model"] = (form.get("model") or "").strip() or "whisper-1"
    asr_cfg["language"] = (form.get("language") or "").strip()
    asr_cfg["timeout_s"] = _parse_timeout(
        form.get("timeout_s"), asr_cfg.get("timeout_s") or 60
    )
    asr_cfg["command"] = text_to_command(form.get("command") or "")
    server_cfg = asr_cfg.get("server") if isinstance(asr_cfg.get("server"), dict) else {}
    if "server_enabled" in form:
        server_cfg["enabled"] = bool(form.get("server_enabled"))
    if "server_idle_timeout_s" in form:
        server_cfg["idle_timeout_s"] = _parse_timeout(
            form.get("server_idle_timeout_s"), server_cfg.get("idle_timeout_s") or 60
        )
    if server_cfg:
        asr_cfg["server"] = server_cfg
    polish_cfg = cfg.setdefault("polish", {})
    polish_cfg["enabled"] = bool(form.get("polish_enabled", False))
    polish_cfg["base_url"] = (
        (form.get("polish_base_url") or "").strip() or "https://api.deepseek.com/v1"
    )
    polish_key = (form.get("polish_api_key") or "").strip()
    if polish_key.lower().startswith("api:"):
        polish_key = polish_key[4:].strip()
    polish_cfg["api_key"] = polish_key
    polish_cfg["model"] = (form.get("polish_model") or "").strip() or "deepseek-chat"
    polish_cfg["timeout_s"] = _parse_timeout(
        form.get("polish_timeout_s"), polish_cfg.get("timeout_s") or 20
    )
    polish_cfg["prompt"] = (form.get("polish_prompt") or "").strip()
    translate_cfg = cfg.setdefault("translate", {})
    if "translate_enabled" in form:
        translate_cfg["enabled"] = bool(form.get("translate_enabled"))
    if "translate_engine" in form:
        te = str(form.get("translate_engine") or "ai").strip().lower()
        translate_cfg["engine"] = te if te in VALID_TRANSLATE_ENGINES else "ai"
    return cfg


def save_config_file(cfg: dict, path) -> None:
    """写入 config.json，保留文件中已有的 _说明 等注释键与未知字段。"""
    path = Path(path)
    data: dict = {}
    if path.exists():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                data = raw
        except (OSError, json.JSONDecodeError):
            data = {}
    for key in ("device_name", "device_address", "service_uuid", "auto_paste", "hotwords"):
        if key in cfg:
            data[key] = cfg[key]
    asr_data = data.get("asr") if isinstance(data.get("asr"), dict) else {}
    for key in ("engine", "base_url", "api_key", "model", "language", "timeout_s", "command",
                "to_simplified", "server"):
        if key in cfg.get("asr", {}):
            asr_data[key] = cfg["asr"][key]
    data["asr"] = asr_data
    polish_data = data.get("polish") if isinstance(data.get("polish"), dict) else {}
    for key in ("enabled", "base_url", "api_key", "model", "timeout_s", "prompt"):
        if key in cfg.get("polish", {}):
            polish_data[key] = cfg["polish"][key]
    data["polish"] = polish_data
    translate_data = data.get("translate") if isinstance(data.get("translate"), dict) else {}
    for key in ("enabled", "engine"):
        if key in cfg.get("translate", {}):
            translate_data[key] = cfg["translate"][key]
    if translate_data:
        data["translate"] = translate_data
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


# ---------------------------------------------------------------------------
# 本地 whisper 工具自动检测 / 测试识别辅助
# ---------------------------------------------------------------------------

ASR_DEFAULT_PROMPT = (
    "以下是普通话语音，请用简体中文转写。"
)
_GPU_MODEL_KEYS = ("large-v3-turbo", "turbo", "large-v3", "large", "medium", "small", "base")
_CPU_MODEL_KEYS = ("small", "base", "medium", "large-v3-turbo", "turbo", "large")


def _exe_name(base: str) -> str:
    return base + (".exe" if os.name == "nt" else "")


def _candidate_tool_dirs(search_roots=None) -> list[Path]:
    """按优先级列出可能包含 whisper 工具的目录（程序目录/包内 whisper/D:/whisper）。"""
    raw: list = []
    if search_roots is not None:
        if isinstance(search_roots, (str, Path)):
            raw.append(search_roots)
        else:
            raw.extend(search_roots)
    raw.append(HERE)
    env_dir = os.environ.get("WHISPER_DIR")
    if env_dir:
        raw.append(env_dir)
    try:
        import asr_assets
        raw.extend(asr_assets.install_dir_candidates())
    except Exception:  # noqa: BLE001
        pass
    raw.extend([Path("D:/whisper"), Path("C:/whisper")])

    seen: list[Path] = []

    def add(p) -> None:
        try:
            path = Path(p).expanduser()
        except (TypeError, ValueError):
            return
        if path not in seen:
            seen.append(path)

    # 先加入显式目录（程序目录、安装器目录等），再补祖先目录下的 whisper\
    for root in raw:
        p = Path(root)
        add(p)
        add(p / "whisper")
    for root in raw:
        cur = Path(root)
        for _ in range(5):
            parent = cur.parent
            if parent == cur:
                break
            add(parent / "whisper")
            cur = parent
    return [p for p in seen if p.is_dir()]


def _find_cli(whisper_dir: Path):
    cli_name = _exe_name("whisper-cli")
    gpu_paths = [
        whisper_dir / "cuda" / "Release" / cli_name,
        whisper_dir / "cuda" / cli_name,
        whisper_dir / "cuda" / "bin" / cli_name,
        whisper_dir / "gpu" / "Release" / cli_name,
    ]
    cpu_paths = [
        whisper_dir / "bin" / "Release" / cli_name,
        whisper_dir / "bin" / cli_name,
        whisper_dir / "Release" / cli_name,
        whisper_dir / "cpu" / "Release" / cli_name,
        whisper_dir / cli_name,
    ]
    gpu_cli = next((p for p in gpu_paths if p.is_file()), None)
    cpu_cli = next((p for p in cpu_paths if p.is_file()), None)
    if gpu_cli is None or cpu_cli is None:
        try:
            for found in whisper_dir.rglob(cli_name):
                if not found.is_file():
                    continue
                low = found.as_posix().lower()
                if "cuda" in low or "gpu" in low:
                    gpu_cli = gpu_cli or found
                else:
                    cpu_cli = cpu_cli or found
                if gpu_cli is not None and cpu_cli is not None:
                    break
        except OSError:
            pass
    return gpu_cli, cpu_cli


def _find_model(whisper_dir: Path, keys: tuple[str, ...]) -> Path | None:
    models: list[Path] = []
    for folder in (
        whisper_dir / "models",
        whisper_dir,
        whisper_dir / "Release",
        whisper_dir / "cuda" / "Release",
        whisper_dir / "bin" / "Release",
    ):
        if not folder.is_dir():
            continue
        try:
            for p in sorted(folder.glob("ggml-*.bin")):
                if p.is_file() and p not in models:
                    models.append(p)
        except OSError:
            continue
    if not models:
        return None
    for key in keys:
        for p in models:
            if key in p.name.lower():
                return p
    return models[0]


def _gpu_available() -> bool:
    exe = shutil.which("nvidia-smi")
    if not exe:
        candidate = Path(os.environ.get("SystemRoot", "C:/Windows")) / "System32" / "nvidia-smi.exe"
        if not candidate.is_file():
            return False
        exe = str(candidate)
    try:
        kwargs: dict = {}
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.run(
            [exe], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5, **kwargs
        )
        return proc.returncode == 0
    except Exception:  # noqa: BLE001
        return False


def _build_asr_command(cli: Path, model: Path, variant: str) -> str:
    cmd = f'"{cli}" -m "{model}" -l zh -nt -np -f {{wav}}'
    if variant == "cpu":
        threads = min(12, max(1, os.cpu_count() or 4))
        cmd += f" -t {threads} -bs 1 -bo 1 -nf"
    cmd += f' --prompt "{ASR_DEFAULT_PROMPT}"'
    return cmd


def detect_local_asr(search_roots=None, prefer_gpu=None, gpu_available=None) -> dict:
    """自动探测本机 whisper-cli + 模型，返回可直接写入 asr.command 的配置。

    prefer_gpu=None 时自动检测 NVIDIA GPU；也可传入 True/False 强制选择。
    """
    if gpu_available is None:
        gpu_available = _gpu_available()
    want_gpu = bool(gpu_available) if prefer_gpu is None else bool(prefer_gpu)
    dirs = _candidate_tool_dirs(search_roots)
    checked = ", ".join(str(d) for d in dirs[:4]) if dirs else "（无）"
    saw_tool_no_model = False
    for whisper_dir in dirs:
        gpu_cli, cpu_cli = _find_cli(whisper_dir)
        if gpu_cli is None and cpu_cli is None:
            continue
        order = (
            [("cuda", gpu_cli, _GPU_MODEL_KEYS), ("cpu", cpu_cli, _CPU_MODEL_KEYS)]
            if want_gpu
            else [("cpu", cpu_cli, _CPU_MODEL_KEYS), ("cuda", gpu_cli, _GPU_MODEL_KEYS)]
        )
        for variant, cli, keys in order:
            if cli is None:
                continue
            model = _find_model(whisper_dir, keys)
            if model is None:
                saw_tool_no_model = True
                continue
            server_exe = cli.parent / _exe_name("whisper-server")
            server_ok = server_exe.is_file()
            command = _build_asr_command(cli, model, variant)
            label = "CUDA" if variant == "cuda" else "CPU"
            server_note = (
                f"常驻服务 {server_exe.name} 可用"
                if server_ok else "未找到 whisper-server.exe，将使用命令行识别"
            )
            return {
                "found": True,
                "variant": variant,
                "whisper_dir": str(whisper_dir),
                "cli": str(cli),
                "model": str(model),
                "server_exe": str(server_exe) if server_ok else "",
                "command": command,
                "message": f"已检测到 {label} 识别工具：{cli} + {model.name}（{server_note}）",
            }
    if saw_tool_no_model:
        message = (
            "找到了 whisper-cli，但没有找到模型文件（models/ggml-*.bin）。"
            "可在「设置 → 模型与加速组件」中下载或导入模型，"
            f"也可把 ggml 模型放到 whisper/models/ 下。已检查：{checked}"
        )
    else:
        message = (
            "未找到本地 whisper 工具（whisper-cli.exe）。请把 whisper 工具与模型放到程序目录的 "
            f"whisper\\ 文件夹，或设置环境变量 WHISPER_DIR。已检查：{checked}"
        )
    return {"found": False, "message": message}


def make_test_wav(seconds: float = 0.8, sample_rate: int = 16000) -> bytes:
    """生成一段 16kHz 单声道静音 WAV，用于测试识别链路是否可运行。"""
    frames = max(1, int(seconds * sample_rate))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        w.writeframes(b"\x00\x00" * frames)
    return buf.getvalue()


def find_test_wav(search_roots=None) -> Path | None:
    """查找 whisper 目录自带的 test_tts.wav 测试音频。"""
    for folder in _candidate_tool_dirs(search_roots):
        candidate = folder / "test_tts.wav"
        if candidate.is_file():
            return candidate
    return None
