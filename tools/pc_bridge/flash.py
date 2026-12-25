"""固件烧录辅助：串口枚举、合并镜像校验与 esptool 调用（不依赖 tkinter）。"""

from __future__ import annotations

import hashlib
import importlib.util
import io
import os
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


def default_firmware_path() -> Path:
    """默认合并固件路径：源码运行时为 <repo>/build/...；打包成 exe 后从 exe 目录向上查找。"""
    if getattr(sys, "frozen", False):
        base = Path(sys.executable).resolve().parent
        for parent in [base, *list(base.parents)[:5]]:
            candidate = parent / "build" / "FoloToy-AI-Passport-full.bin"
            if candidate.is_file():
                return candidate
        return base / "build" / "FoloToy-AI-Passport-full.bin"
    root = Path(__file__).resolve().parents[2]
    return root / "build" / "FoloToy-AI-Passport-full.bin"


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
    if importlib.util.find_spec("esptool") is None:
        missing.append("esptool")
    if importlib.util.find_spec("serial") is None:
        missing.append("pyserial")
    if missing:
        return (
            "缺少烧录依赖: " + "、".join(missing)
            + "。请执行: pip install -r tools/pc_bridge/requirements.txt"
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


def build_flash_command(port: str, firmware, python_exe: str | None = None) -> list[str]:
    """构造 esptool 命令：从 0x0 写入合并固件并在完成后硬复位。"""
    exe = python_exe or sys.executable
    return [
        exe, "-m", "esptool",
        "--chip", "esp32c3",
        "--port", str(port),
        "--before", "default_reset",
        "--after", "hard_reset",
        "write_flash", f"0x{FLASH_OFFSET:x}", str(firmware),
    ]


class _LogWriter(io.TextIOBase):
    """把 esptool 的 stdout/stderr 按行转发给 on_log（打包后的 exe 内使用）。"""

    def __init__(self, on_log=None) -> None:
        self._on_log = on_log
        self._buf = ""
        self._last = ""

    def write(self, text: str) -> int:
        if not text:
            return 0
        self._buf += str(text).replace("\r", "\n")
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            self._emit(line)
        return len(text)

    def _emit(self, line: str) -> None:
        line = line.rstrip()
        if not line or line == self._last:
            return
        self._last = line
        if self._on_log:
            self._on_log(line)

    def flush(self) -> None:
        if self._buf:
            self._emit(self._buf)
            self._buf = ""

    def isatty(self) -> bool:
        return False

    @property
    def encoding(self) -> str:
        return "utf-8"


def _flash_inprocess(port: str, firmware, on_log=None) -> int:
    """在打包后的 exe 内直接调用 esptool.main（没有独立 python 解释器可启动）。

    正常成功返回 0，参数错误/端口打开失败/写入失败返回非 0，并把 esptool 输出
    逐行转发给 on_log。
    """
    import contextlib

    try:
        import esptool
    except Exception as exc:  # noqa: BLE001
        if on_log:
            on_log(f"无法加载 esptool: {exc}")
        return 1
    args = build_flash_command(port, firmware)[3:]
    writer = _LogWriter(on_log)
    rc = 0
    try:
        with contextlib.redirect_stdout(writer), contextlib.redirect_stderr(writer):
            esptool.main(args)
    except SystemExit as exc:
        code = exc.code
        rc = code if isinstance(code, int) else (0 if code is None else 1)
    except BaseException as exc:  # noqa: BLE001 - esptool 失败时抛出 FatalError 等
        message = str(exc).strip()
        if message:
            for line in message.splitlines():
                writer._emit(line)  # noqa: SLF001
        rc = 1
    finally:
        writer.flush()
    return rc


def flash_firmware(
    port: str,
    firmware,
    on_log=None,
    timeout: float = 300.0,
    python_exe: str | None = None,
) -> int:
    """运行 esptool 刷写合并固件；逐行回调 on_log，返回进程退出码。"""
    if getattr(sys, "frozen", False) and python_exe is None:
        return _flash_inprocess(port, firmware, on_log=on_log)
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
