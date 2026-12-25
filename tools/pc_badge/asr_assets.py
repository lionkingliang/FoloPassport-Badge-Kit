"""FoloPassport 识别引擎的资产清单与安装位置约定（客户端与打包脚本共用）。

本模块只保存静态元数据与路径约定，不进行网络或磁盘写入操作。
模型与 CUDA 组件均由客户端按需下载；安装器只携带 CPU 识别工具。
"""

from __future__ import annotations

import os
from pathlib import Path

PRODUCT_NAME = "FoloPassport 识别引擎"
INSTALLER_VERSION = "1.0.0"
MANIFEST_VERSION = 1

# 预置模型清单：大小与 SHA-256 与 Hugging Face 官方 LFS 元数据一致。
MODELS = [
    {
        "id": "small-q5_1",
        "filename": "ggml-small-q5_1.bin",
        "title": "Small Q5_1（CPU 推荐）",
        "size": 190085487,
        "sha256": "ae85e4a935d7a567bd102fe55afc16bb595bdb618e11b2fc7591bc08120411bb",
        "tag": "cpu",
        "note": "CPU 推荐：体积小、识别快，无显卡可用",
        "sources": [
            "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-small-q5_1.bin",
            "https://hf-mirror.com/ggerganov/whisper.cpp/resolve/main/ggml-small-q5_1.bin",
        ],
    },
    {
        "id": "large-v3-turbo-q5_0",
        "filename": "ggml-large-v3-turbo-q5_0.bin",
        "title": "Large v3 Turbo Q5_0（NVIDIA 推荐）",
        "size": 574041195,
        "sha256": "394221709cd5ad1f40c46e6031ca61bce88931e6e088c188294c6d5a55ffa7e2",
        "tag": "gpu",
        "note": "NVIDIA 显卡推荐：精度更高，配合 CUDA 加速使用",
        "sources": [
            "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-large-v3-turbo-q5_0.bin",
            "https://hf-mirror.com/ggerganov/whisper.cpp/resolve/main/ggml-large-v3-turbo-q5_0.bin",
        ],
    },
]

# CUDA 加速组件：来自 whisper.cpp 官方 GitHub Release（带官方 SHA-256 摘要）。
CUDA_COMPONENT = {
    "id": "cuda-12.4",
    "title": "CUDA 加速组件（NVIDIA 显卡）",
    "release": "b5907",
    "version": "whisper.cpp b5907 / CUDA 12.4",
    "filename": "whisper-bin-win-cuda-12.4.0-x64.zip",
    "size": 735571214,
    "sha256": "34f872ce724ca1ff0a4afca481853e5ee74250f8cb22153e499f953562846039",
    "urls": [
        "https://github.com/ggml-org/whisper.cpp/releases/download/"
        "b5907/whisper-bin-win-cuda-12.4.0-x64.zip",
    ],
    "note": "约 702 MB，解压约 1.3 GB；含 ggml-cuda.dll、cuBLAS 等",
}


def format_size(num) -> str:
    """把字节数格式化为易读文本。"""
    try:
        value = float(num or 0)
    except (TypeError, ValueError):
        return "0 B"
    if value < 1024:
        return f"{int(value)} B"
    if value < 1024 * 1024:
        return f"{value / 1024:.0f} KB"
    if value < 1024 ** 3:
        return f"{value / (1024 * 1024):.0f} MB"
    return f"{value / (1024 ** 3):.2f} GB"


def model_entry(model_id: str):
    """按 id 或文件名查找预置模型条目。"""
    for item in MODELS:
        if item["id"] == model_id or item["filename"] == model_id:
            return item
    return None


def default_install_dir() -> Path:
    """识别引擎默认安装目录（与安装器 DefaultDirName 保持一致）。"""
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA")
        if base:
            return Path(base) / "FoloPassport" / "ASR"
        return Path.home() / "AppData" / "Local" / "FoloPassport" / "ASR"
    return Path.home() / ".local" / "share" / "FoloPassport" / "ASR"


def registry_install_dirs() -> list[Path]:
    """读取安装器写入的 HKCU 注册表项（安装后无需重启即可被客户端发现）。"""
    if os.name != "nt":
        return []
    dirs: list[Path] = []
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\FoloPassport\ASR") as key:
            value, _ = winreg.QueryValueEx(key, "InstallDir")
            if value:
                dirs.append(Path(str(value)))
    except OSError:
        pass
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
            value, _ = winreg.QueryValueEx(key, "WHISPER_DIR")
            if value:
                dirs.append(Path(str(value)))
    except OSError:
        pass
    return dirs


def install_dir_candidates() -> list[Path]:
    """列出可能的识别引擎安装目录（去重，不检查是否存在）。"""
    raw: list[Path] = [default_install_dir()]
    raw.extend(registry_install_dirs())
    env_dir = os.environ.get("WHISPER_DIR")
    if env_dir:
        raw.append(Path(env_dir))
    if os.name == "nt":
        for env_key in ("ProgramFiles", "ProgramFiles(x86)"):
            base = os.environ.get(env_key)
            if base:
                raw.append(Path(base) / "FoloPassport" / "ASR")
    seen: list[Path] = []
    for item in raw:
        try:
            path = Path(item).expanduser()
        except (TypeError, ValueError):
            continue
        if path not in seen:
            seen.append(path)
    return seen


def build_manifest() -> dict:
    """安装器写入识别引擎目录的 manifest.json（记录版本与下载源）。"""
    return {
        "manifest_version": MANIFEST_VERSION,
        "product": PRODUCT_NAME,
        "installer_version": INSTALLER_VERSION,
        "models": [dict(item) for item in MODELS],
        "cuda": dict(CUDA_COMPONENT),
    }
