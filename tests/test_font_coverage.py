#!/usr/bin/env python3
"""中文界面字体覆盖检查：应用源文件里的每个非 ASCII 字符都必须存在于生成的字体中。"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FONT_C = ROOT / "assets" / "fonts" / "app_font_16.c"
APP_SOURCES = [
    "main/app_ui.c",
    "main/app_logic.c",
    "main/main.c",
    "main/voice_capture.c",
    "main/ble_bridge.c",
    "main/badge_model.c",
    "main/badge_store.c",
    "main/web_hotspot.c",
]
STRING_RE = re.compile(r'"((?:[^"\\\n]|\\.)*)"')
GLYPH_RE = re.compile(r"/\* U\+([0-9A-Fa-f]{4,6})")


def font_codepoints() -> set[int]:
    text = FONT_C.read_text(encoding="utf-8")
    return {int(m, 16) for m in GLYPH_RE.findall(text)}


def used_non_ascii() -> dict[int, set[str]]:
    used: dict[int, set[str]] = {}
    for rel in APP_SOURCES:
        for line in (ROOT / rel).read_text(encoding="utf-8").splitlines():
            stripped = line.lstrip()
            if stripped.startswith(("#", "//", "*", "/*")):
                continue
            for literal in STRING_RE.findall(line):
                for ch in literal:
                    if ord(ch) > 0x7F:
                        used.setdefault(ord(ch), set()).add(rel)
    return used


class FontCoverageTest(unittest.TestCase):
    def test_font_symbol_is_defined(self) -> None:
        text = FONT_C.read_text(encoding="utf-8")
        self.assertIn("const lv_font_t app_font_16", text)
        self.assertGreater(len(font_codepoints()), 6000)

    def test_every_ui_character_has_a_glyph(self) -> None:
        glyphs = font_codepoints()
        missing = {cp: files for cp, files in used_non_ascii().items() if cp not in glyphs}
        detail = ", ".join(
            f"U+{cp:04X} ({chr(cp)}) in {sorted(files)}" for cp, files in sorted(missing.items())
        )
        self.assertEqual(missing, {}, f"missing glyphs: {detail}")

    def test_known_missing_negative_case(self) -> None:
        # 不支持的字符（emoji）不能被误判为已覆盖，确保上面的覆盖检查不是恒真。
        glyphs = font_codepoints()
        self.assertNotIn(0x1F600, glyphs)
        self.assertIn(ord("中"), glyphs)
        self.assertIn(ord("你"), glyphs)


if __name__ == "__main__":
    unittest.main()
