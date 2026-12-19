#!/usr/bin/env python3
"""再生成本应用使用的中文 LVGL 字体子集。

字符集：可打印 ASCII + GB2312 双字节区（6763 个汉字与符号）+ 通用中文标点与全角符号。
使用方法（仓库根目录，需已安装 Node.js 与 lv_font_conv 1.5.2，如 npx lv_font_conv@1.5.2 --help 可运行）：
    python3 tools/gen_cjk_font.py
输出：assets/fonts/app_font_16.c（16 px、4 bpp、不压缩）

实现说明：Windows 命令行对非 ASCII 参数有编码限制，这里通过临时的 Node 脚本直接调用
lv_font_conv 的 JS API（run(argv)），符号表经 UTF-8 JSON 文件传递，不依赖 shell 编码。
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FONT = ROOT / "assets" / "fonts" / "NotoSansSC-Regular.otf"
OUT = ROOT / "assets" / "fonts" / "app_font_16.c"
CHARSET_FILE = ROOT / "assets" / "fonts" / "charset_gb2312.txt"


def collect_charset() -> str:
    chars: set[str] = set()
    for cp in range(0x20, 0x7F):
        chars.add(chr(cp))
    # GB2312 双字节区（符号区 + 6763 个汉字）
    for hi in range(0xA1, 0xF8):
        for lo in range(0xA1, 0xFF):
            try:
                ch = bytes((hi, lo)).decode("gb2312")
            except UnicodeDecodeError:
                continue
            chars.add(ch)
    # 通用标点与全角符号（不在 GB2312 中的常见字符）
    for start, end in ((0x2010, 0x2028), (0x2030, 0x203B), (0x3000, 0x3040), (0xFF00, 0xFFF0)):
        for cp in range(start, end):
            chars.add(chr(cp))
    chars.discard("\x7f")
    return "".join(sorted(chars))


def find_lv_font_conv_cli() -> Path | None:
    """定位已缓存的 lv_font_conv/lib/cli.js（npx 缓存或全局安装）。"""
    home = Path.home()
    patterns = [
        home / "AppData" / "Local" / "npm-cache" / "_npx" / "*" / "node_modules" / "lv_font_conv" / "lib" / "cli.js",
        Path("/usr/local/lib/node_modules/lv_font_conv/lib/cli.js"),
        Path("/usr/lib/node_modules/lv_font_conv/lib/cli.js"),
    ]
    for pattern in patterns:
        for candidate in pattern.parent.parent.parent.glob(pattern.name) if "*" in str(pattern) else []:
            pass
    # 简单 glob
    import glob
    for pattern in patterns:
        for match in glob.glob(str(pattern)):
            return Path(match)
    # 用 npm root -g 查找
    try:
        out = subprocess.check_output(["npm", "root", "-g"], text=True, shell=(os.name == "nt"))
        candidate = Path(out.strip()) / "lv_font_conv" / "lib" / "cli.js"
        if candidate.is_file():
            return candidate
    except Exception:
        pass
    return None


def ensure_cli() -> Path:
    cli = find_lv_font_conv_cli()
    if cli is not None:
        return cli
    prefix = Path(tempfile.gettempdir()) / "ai-passport-lvfc"
    prefix.mkdir(parents=True, exist_ok=True)
    print(f"installing lv_font_conv@1.5.2 into {prefix} ...")
    subprocess.run(
        ["npm", "install", "--no-save", "--prefix", str(prefix), "lv_font_conv@1.5.2"],
        check=True, shell=(os.name == "nt"),
    )
    cli = prefix / "node_modules" / "lv_font_conv" / "lib" / "cli.js"
    if not cli.is_file():
        raise FileNotFoundError(f"lv_font_conv cli not found: {cli}")
    return cli


def main() -> int:
    if not FONT.is_file():
        print(f"missing font: {FONT}", file=sys.stderr)
        return 1
    symbols = collect_charset()
    CHARSET_FILE.write_text(
        "# 字符集清单：可打印 ASCII + GB2312 双字节区 + 通用中文标点/全角符号\n"
        f"# 字符数: {len(symbols)}\n" + symbols + "\n",
        encoding="utf-8",
    )
    cli = ensure_cli()
    args = [
        "--font", str(FONT),
        "--symbols", symbols,
        "--size", "16",
        "--bpp", "4",
        "--format", "lvgl",
        "--no-compress",
        "--lv-include", "lvgl.h",
        "--output", str(OUT),
    ]
    with tempfile.TemporaryDirectory(prefix="lvfc-") as tmp:
        tmp_path = Path(tmp)
        args_file = tmp_path / "args.json"
        args_file.write_text(json.dumps(args, ensure_ascii=False), encoding="utf-8")
        wrapper = tmp_path / "run.js"
        wrapper.write_text(
            "const fs = require('fs');\n"
            "const cli = require(process.argv[2]);\n"
            "const argv = JSON.parse(fs.readFileSync(process.argv[3], 'utf8'));\n"
            "cli.run(argv).catch(e => { console.error(e && e.message ? e.message : e); process.exit(1); });\n",
            encoding="utf-8",
        )
        print(f"generating {OUT.name} with {len(symbols)} symbols ...")
        subprocess.run(
            ["node", str(wrapper), str(cli).replace("\\", "/"), str(args_file)],
            check=True, cwd=ROOT,
        )
    normalize_line_metrics(OUT)
    print(f"done: {OUT} ({OUT.stat().st_size} bytes)")
    return 0


def normalize_line_metrics(path: Path) -> None:
    """把 16 px 字库的行高度量收敛到适合 240x320 小屏的 21 px / base_line 5。

    Noto Sans SC 的 CFF FontBBox 行高约 1.94 em，生成出的行高是 31 px，会挤压
    对话气泡和按键提示的两行文案；这里在生成后统一改写（字符位图本身不变）。
    """
    text = path.read_text(encoding="utf-8")
    text = re.sub(r"(\.line_height\s*=\s*)-?\d+(,)", r"\g<1>21\2", text, count=1)
    text = re.sub(r"(\.base_line\s*=\s*)-?\d+(,)", r"\g<1>5\2", text, count=1)
    path.write_text(text, encoding="utf-8")


if __name__ == "__main__":
    raise SystemExit(main())
