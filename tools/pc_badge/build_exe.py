#!/usr/bin/env python3
"""把「FoloPassport 工牌与语音」桌面客户端打包为 Windows 单文件 exe（PyInstaller）。

用法（在项目根目录）：
  .venv\\Scripts\\python.exe tools\\pc_badge\\build_exe.py

产物：
  build/desktop-exe/FoloPassport-Badge.exe   主程序（双击启动，单文件）
  build/desktop-exe/config.example.json      配置示例（复制为 config.json 后修改）
  build/desktop-exe/selfcheck.log            打包后自检结果

实现说明：
  - 主程序为窗口程序（--windowed / --onefile），内嵌 esptool 助手与图标。
  - 冻结后配置 config.json、卡片缓存 badge_cards.json、日志 gui.log 均位于 exe 同目录。
  - 固件烧录通过内嵌的 FoloPassport-esptool.exe 助手执行。
"""

from __future__ import annotations

import hashlib
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
OUT_DIR = ROOT / "build" / "desktop-exe"
WORK_DIR = OUT_DIR / "_work"
APP_NAME = "FoloPassport-Badge"
HELPER_NAME = "FoloPassport-esptool"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def ensure_pyinstaller() -> None:
    try:
        import PyInstaller  # noqa: F401
    except ImportError as exc:
        raise SystemExit(
            "缺少 PyInstaller，请先在虚拟环境中执行:\n"
            "  .venv\\Scripts\\python.exe -m pip install pyinstaller"
        ) from exc


def ensure_icon() -> Path:
    """生成工牌图标（多尺寸 .ico）；已存在则复用。"""
    icon = HERE / "assets" / "badge_app.ico"
    if icon.is_file():
        return icon
    from PIL import Image, ImageDraw

    img = Image.new("RGBA", (256, 256), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle((8, 8, 248, 248), radius=52, fill=(37, 99, 235, 255))
    # 挂绳与工牌卡片
    draw.rounded_rectangle((70, 64, 186, 212), radius=18, fill=(255, 255, 255, 255))
    draw.ellipse((116, 78, 140, 102), fill=(37, 99, 235, 255))
    draw.line((128, 58, 128, 82), fill=(255, 255, 255, 255), width=8)
    # 头像与文字线
    draw.ellipse((104, 114, 152, 162), fill=(147, 197, 253, 255))
    draw.rounded_rectangle((88, 174, 168, 184), radius=5, fill=(37, 99, 235, 255))
    draw.rounded_rectangle((100, 194, 156, 202), radius=4, fill=(147, 197, 253, 255))
    # 右下角 NFC 波纹
    draw.arc((168, 170, 208, 210), start=200, end=340, fill=(255, 255, 255, 255), width=6)
    draw.arc((178, 158, 232, 222), start=200, end=340, fill=(255, 255, 255, 255), width=6)
    icon.parent.mkdir(parents=True, exist_ok=True)
    img.save(icon, format="ICO",
             sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)])
    return icon


def run_pyinstaller(args: list[str], label: str) -> None:
    cmd = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", *args]
    print(f"[build] {label} ...", flush=True)
    proc = subprocess.run(cmd, cwd=str(ROOT))
    if proc.returncode != 0:
        raise SystemExit(f"{label} 失败（PyInstaller 退出码 {proc.returncode}）")


def build_helper() -> Path:
    helper_dist = WORK_DIR / "helper-dist"
    helper_work = WORK_DIR / "helper-work"
    run_pyinstaller([
        "--onefile", "--console",
        "--name", HELPER_NAME,
        "--collect-all", "esptool",
        "--distpath", str(helper_dist),
        "--workpath", str(helper_work),
        "--specpath", str(helper_work),
        str(HERE / "esptool_helper.py"),
    ], "构建 esptool 助手")
    helper_exe = helper_dist / f"{HELPER_NAME}.exe"
    if not helper_exe.is_file():
        raise SystemExit(f"未找到 esptool 助手产物: {helper_exe}")
    return helper_exe


def build_app(helper_exe: Path, icon: Path) -> Path:
    app_dist = OUT_DIR
    app_work = WORK_DIR / "app-work"
    # 重新构建前移除旧 exe，避免残留文件干扰
    for old in (OUT_DIR / f"{APP_NAME}.exe", OUT_DIR / "selfcheck.log"):
        if old.exists():
            old.unlink()
    run_pyinstaller([
        "--onefile", "--windowed",
        "--name", APP_NAME,
        "--icon", str(icon),
        "--paths", str(HERE),
        "--add-data", f"{icon};.",
        "--add-binary", f"{helper_exe};.",
        "--hidden-import", "pystray._win32",
        "--hidden-import", "serial.tools.list_ports",
        "--hidden-import", "PIL._tkinter_finder",
        "--hidden-import", "PIL.ImageTk",
        "--collect-submodules", "bleak.backends.winrt",
        "--distpath", str(app_dist),
        "--workpath", str(app_work),
        "--specpath", str(app_work),
        str(HERE / "gui.py"),
    ], "构建主程序")
    exe = OUT_DIR / f"{APP_NAME}.exe"
    if not exe.is_file():
        raise SystemExit(f"未找到主程序产物: {exe}")
    return exe


def main() -> int:
    ensure_pyinstaller()
    icon = ensure_icon()
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    if WORK_DIR.exists():
        shutil.rmtree(WORK_DIR)
    helper_exe = build_helper()
    exe = build_app(helper_exe, icon)
    shutil.copy2(HERE / "config.example.json", OUT_DIR / "config.example.json")
    # 若源码目录已有本机配置（如本地 whisper-cli 识别命令），一并带到 exe 目录，
    # 避免首次运行回退到默认 OpenAI 接口（127.0.0.1:8000 未启动时识别失败）。
    if (HERE / "config.json").is_file():
        shutil.copy2(HERE / "config.json", OUT_DIR / "config.json")
    print(f"[build] 产物: {exe} ({exe.stat().st_size} 字节)")
    print(f"[build] SHA-256: {sha256_file(exe)}")
    # 清理 PyInstaller 中间目录
    shutil.rmtree(WORK_DIR, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
