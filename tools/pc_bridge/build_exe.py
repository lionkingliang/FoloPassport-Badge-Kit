#!/usr/bin/env python3
"""把 FoloPassport 语音输入桌面客户端打包成单文件 exe 启动器。

用法：
  .venv\\Scripts\\python.exe tools\\pc_bridge\\build_exe.py

产物：tools/pc_bridge/dist/FoloPassport-Voice.exe
并复制 config.json / config.example.json 到 dist 目录（配置文件与 exe 同目录）。
"""

from __future__ import annotations

import hashlib
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
DIST = HERE / "dist"
WORK = HERE / "pyi-build"
ICON = HERE / "assets" / "app.ico"
EXE_NAME = "FoloPassport-Voice"


def make_icon(path: Path) -> None:
    """生成应用图标（蓝色圆形 + 白色麦克风，与托盘图标一致）。"""
    from PIL import Image, ImageDraw

    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGBA", (256, 256), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.ellipse((4, 4, 252, 252), fill=(37, 99, 235, 255))
    draw.rounded_rectangle((100, 44, 156, 164), radius=28, fill=(255, 255, 255, 255))
    draw.arc((74, 104, 182, 188), start=0, end=180, fill=(255, 255, 255, 255), width=16)
    draw.line((128, 186, 128, 218), fill=(255, 255, 255, 255), width=16)
    draw.line((92, 218, 164, 218), fill=(255, 255, 255, 255), width=16)
    img.save(path, format="ICO", sizes=[
        (16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])


def build() -> int:
    make_icon(ICON)
    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--clean",
        "--onefile", "--windowed",
        "--name", EXE_NAME,
        "--icon", str(ICON),
        "--distpath", str(DIST),
        "--workpath", str(WORK),
        "--specpath", str(WORK),
        "--paths", str(HERE),
        "--collect-all", "esptool",
        "--collect-all", "esp_pylib",
        "--collect-submodules", "serial",
        "--hidden-import", "pystray._win32",
        str(HERE / "gui.py"),
    ]
    print("PyInstaller:", " ".join(cmd), flush=True)
    rc = subprocess.call(cmd)
    if rc != 0:
        print(f"PyInstaller 失败，退出码 {rc}")
        return rc
    exe = DIST / f"{EXE_NAME}.exe"
    if not exe.is_file():
        print(f"未找到产物: {exe}")
        return 1
    for name in ("config.json", "config.example.json"):
        src = HERE / name
        if src.is_file():
            shutil.copy2(src, DIST / name)
    digest = hashlib.sha256(exe.read_bytes()).hexdigest()
    print(f"产物: {exe}")
    print(f"大小: {exe.stat().st_size:,} 字节")
    print(f"SHA-256: {digest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(build())
