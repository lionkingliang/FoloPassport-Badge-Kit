"""固件烧录辅助：串口枚举、合并镜像校验与 esptool 调用（不依赖 tkinter）。"""

from __future__ import annotations

import hashlib
import importlib.util
import os
import re
import subprocess
import sys
import time
from pathlib import Path

FLASH_OFFSET = 0x0
PARTITION_TABLE_OFFSET = 0x8000
APP_OFFSET = 0x10000
PARTITION_MAGIC = b"\xaa\x50"

# 常见 USB 串口芯片：ESP32-C3 内置 USB-Serial/JTAG 与常见桥接芯片
_ESP_VID_PIDS = {
    (0x303A, 0x1001),  # ESP32 USB-Serial/JTAG
    (0x303A, 0x0002),  # ESP32 USB CDC
}
_BRIDGE_VID_PIDS = {
    (0x10C4, 0xEA60),  # CP210x
    (0x1A86, 0x7523),  # CH340
    (0x1A86, 0x55D4),  # CH9102
    (0x0403, 0x6001),  # FT232
}


def esptool_helper_path() -> Path | None:
    """打包后内嵌的 esptool 助手 exe（位于 PyInstaller 解压目录）。"""
    base = getattr(sys, "_MEIPASS", None)
    if not base:
        return None
    for name in ("FoloPassport-esptool.exe", "FoloPassport-esptool"):
        candidate = Path(base) / name
        if candidate.is_file():
            return candidate
    return None


def default_firmware_path() -> Path:
    """工牌版默认合并固件路径：独立目录 build/pc_badge/。

    不再读取共享的 <repo>/build/FoloToy-AI-Passport-full.bin（该路径保留给
    旧语音客户端与其语音固件），避免两个项目互相覆盖/刷错固件。
    """
    root = Path(__file__).resolve().parents[2]
    if getattr(sys, "frozen", False):
        base = Path(sys.executable).resolve().parent
        candidates = [
            base / "FoloToy-AI-Passport-full.bin",
            base / "firmware" / "FoloToy-AI-Passport-full.bin",
            base.parent / "pc_badge" / "FoloToy-AI-Passport-full.bin",
            base.parent / "build" / "pc_badge" / "FoloToy-AI-Passport-full.bin",
        ]
        for candidate in candidates:
            if candidate.is_file():
                return candidate
        return candidates[0]
    return root / "build" / "pc_badge" / "FoloToy-AI-Passport-full.bin"


def sha256_file(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def validate_merged_image(data: bytes) -> None:
    """校验镜像像可写入 0x0 的合并固件：至少覆盖 app 区且 0x8000 处有分区表魔数。"""
    if len(data) < APP_OFFSET + 16:
        raise ValueError("固件文件过小，不像可写入 0x0 的完整合并镜像")
    if data[PARTITION_TABLE_OFFSET:PARTITION_TABLE_OFFSET + 2] != PARTITION_MAGIC:
        raise ValueError(
            "未在 0x8000 发现分区表标记：这可能是 app-only 镜像或非合并固件，不能从 0x0 刷写"
        )


def validate_firmware_file(path) -> tuple[int, str]:
    """校验合并固件文件，返回 (字节数, SHA-256)。失败抛 ValueError。"""
    p = Path(path)
    if not p.is_file():
        raise ValueError(f"固件文件不存在: {p}")
    data = p.read_bytes()
    validate_merged_image(data)
    return len(data), sha256_file(p)


def dependencies_status() -> str:
    """检查烧录依赖是否就绪；就绪返回空串，否则返回安装提示。"""
    missing = []
    frozen = getattr(sys, "frozen", False)
    if frozen:
        if esptool_helper_path() is None:
            missing.append("esptool")
    elif importlib.util.find_spec("esptool") is None:
        missing.append("esptool")
    if not frozen and importlib.util.find_spec("serial") is None:
        missing.append("pyserial")
    if missing:
        return (
            "缺少烧录依赖: " + "、".join(missing)
            + "。请执行: pip install -r tools/pc_badge/requirements.txt"
        )
    return ""


def list_serial_ports() -> list[dict]:
    """枚举本机串口，ESP32/USB 串口优先。"""
    try:
        from serial.tools import list_ports
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"缺少 pyserial，无法枚举串口: {exc}") from exc
    result = []
    for info in list_ports.comports():
        vid = getattr(info, "vid", None)
        pid = getattr(info, "pid", None)
        is_esp = (vid, pid) in _ESP_VID_PIDS
        is_bridge = (vid, pid) in _BRIDGE_VID_PIDS
        hwid = str(getattr(info, "hwid", "") or "")
        is_usb = is_esp or is_bridge or ("VID" in hwid.upper() and "USB" in hwid.upper())
        desc = str(getattr(info, "description", "") or "")
        label = f"{info.device}  {desc}".strip()
        if is_esp:
            label += "  [ESP32 USB]"
        result.append({
            "device": str(info.device),
            "description": desc,
            "hwid": hwid,
            "vid": vid,
            "pid": pid,
            "is_esp": is_esp,
            "is_usb": is_usb,
            "label": label,
        })
    result.sort(key=lambda x: (not x["is_esp"], not x["is_usb"], x["device"]))
    return result


def _esptool_major_version() -> int:
    """探测已安装的 esptool 主版本（用于选择命令写法）；未知返回 0。"""
    try:
        from importlib import metadata
        match = re.search(r"(\d+)", metadata.version("esptool"))
        return int(match.group(1)) if match else 0
    except Exception:  # noqa: BLE001
        return 0


def build_flash_command(port: str, firmware, python_exe: str | None = None) -> list[str]:
    """构造 esptool 命令：从 0x0 写入合并固件并在完成后硬复位。"""
    frozen = getattr(sys, "frozen", False)
    if python_exe:
        base = [str(python_exe), "-m", "esptool"]
    elif frozen:
        helper = esptool_helper_path()
        if helper is None:
            raise RuntimeError("未找到内置 esptool 助手，无法烧录")
        base = [str(helper)]
    else:
        base = [sys.executable, "-m", "esptool"]
    # esptool 5.x 起推荐使用连字符命令；打包内置的是 5.x
    if frozen or _esptool_major_version() >= 5:
        return [
            *base,
            "--chip", "esp32c3",
            "--port", str(port),
            "--before", "default-reset",
            "--after", "hard-reset",
            "write-flash", f"0x{FLASH_OFFSET:x}", str(firmware),
        ]
    return [
        *base,
        "--chip", "esp32c3",
        "--port", str(port),
        "--before", "default_reset",
        "--after", "hard_reset",
        "write_flash", f"0x{FLASH_OFFSET:x}", str(firmware),
    ]


def flash_firmware(
    port: str,
    firmware,
    on_log=None,
    timeout: float = 300.0,
    python_exe: str | None = None,
) -> int:
    """运行 esptool 刷写合并固件；逐行回调 on_log，返回进程退出码。"""
    cmd = build_flash_command(port, firmware, python_exe)
    kwargs: dict = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    env = dict(os.environ)
    env.setdefault("PYTHONIOENCODING", "utf-8")
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        stdin=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        env=env,
        **kwargs,
    )
    start = time.monotonic()
    tail: list[str] = []
    try:
        assert proc.stdout is not None
        for line in proc.stdout:
            line = line.rstrip("\r\n")
            if not line:
                continue
            tail.append(line)
            if len(tail) > 20:
                tail.pop(0)
            if on_log:
                on_log(line)
            if time.monotonic() - start > timeout:
                proc.kill()
                raise TimeoutError("烧录超时")
    finally:
        if proc.poll() is None:
            proc.kill()
    return proc.wait()
