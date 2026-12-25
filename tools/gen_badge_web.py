#!/usr/bin/env python3
"""把 assets/web/badge_editor.html 生成为 gzip 压缩的 C 数组（main/badge_web_assets.c）。

用法：python3 tools/gen_badge_web.py
生成的数组随固件常驻 Flash，由 main/web_hotspot.c 以 Content-Encoding: gzip 返回。
"""

from __future__ import annotations

import gzip
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "assets" / "web" / "badge_editor.html"
OUT = ROOT / "main" / "badge_web_assets.c"


def generate() -> str:
    raw = SRC.read_bytes()
    # mtime=0 保证每次生成结果一致（便于仓库检查和对比）。
    packed = gzip.compress(raw, compresslevel=9, mtime=0)
    lines = [
        "// 自动生成文件，请勿手动修改。",
        "// 来源：assets/web/badge_editor.html",
        "// 生成命令：python3 tools/gen_badge_web.py",
        "#include <stddef.h>",
        "#include <stdint.h>",
        "",
        f"const unsigned int badge_web_html_raw_len = {len(raw)}u;",
        f"const unsigned int badge_web_html_gz_len = {len(packed)}u;",
        "const uint8_t badge_web_html_gz[] = {",
    ]
    for i in range(0, len(packed), 16):
        chunk = ", ".join(f"0x{b:02X}" for b in packed[i : i + 16])
        lines.append(f"    {chunk},")
    lines.append("};")
    lines.append("")
    return "\n".join(lines)


def main() -> None:
    OUT.write_text(generate(), encoding="utf-8", newline="\n")
    print(f"generated {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
