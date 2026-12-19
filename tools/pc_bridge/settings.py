"""电脑端工具的设置表单 ↔ config.json 转换（不依赖 tkinter，可单独单元测试）。"""

from __future__ import annotations

import copy
import json
import os
import shlex
import subprocess
from pathlib import Path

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


def cfg_to_form(cfg: dict) -> dict:
    asr_cfg = cfg.get("asr") or {}
    engine = str(asr_cfg.get("engine") or "openai").strip().lower()
    if engine not in VALID_ENGINES:
        engine = "openai"
    polish_cfg = cfg.get("polish") or {}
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
        "polish_enabled": bool(polish_cfg.get("enabled", False)),
        "polish_base_url": str(polish_cfg.get("base_url") or "https://api.deepseek.com/v1"),
        "polish_api_key": str(polish_cfg.get("api_key") or ""),
        "polish_model": str(polish_cfg.get("model") or "deepseek-chat"),
        "polish_timeout_s": str(polish_cfg.get("timeout_s") or 20),
        "polish_prompt": str(polish_cfg.get("prompt") or ""),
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
    for key in ("device_name", "service_uuid", "auto_paste", "hotwords"):
        if key in cfg:
            data[key] = cfg[key]
    asr_data = data.get("asr") if isinstance(data.get("asr"), dict) else {}
    for key in ("engine", "base_url", "api_key", "model", "language", "timeout_s", "command",
                "to_simplified"):
        if key in cfg.get("asr", {}):
            asr_data[key] = cfg["asr"][key]
    data["asr"] = asr_data
    polish_data = data.get("polish") if isinstance(data.get("polish"), dict) else {}
    for key in ("enabled", "base_url", "api_key", "model", "timeout_s", "prompt"):
        if key in cfg.get("polish", {}):
            polish_data[key] = cfg["polish"][key]
    data["polish"] = polish_data
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
