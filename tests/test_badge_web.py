#!/usr/bin/env python3
"""随身工牌手机编辑网页的离线校验：接口、离线特性、生成资源一致性。"""

from __future__ import annotations

import gzip
import importlib.util
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HTML = ROOT / "assets" / "web" / "badge_editor.html"
ASSET_C = ROOT / "main" / "badge_web_assets.c"


def load_generator():
    spec = importlib.util.spec_from_file_location("gen_badge_web", ROOT / "tools" / "gen_badge_web.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def c_array_bytes(text: str) -> bytes:
    body = text.split("badge_web_html_gz[] = {", 1)[1].split("};", 1)[0]
    return bytes(int(tok, 16) for tok in re.findall(r"0x([0-9A-Fa-f]{2})", body))


class BadgeWebTest(unittest.TestCase):
    def setUp(self) -> None:
        self.html = HTML.read_text(encoding="utf-8")
        self.asset = ASSET_C.read_text(encoding="utf-8")

    def test_contains_all_api_endpoints(self) -> None:
        for ep in ("/api/state", "/api/card", "/api/delete", "/api/select", "/api/settings",
                   "/api/time", "/api/image", "/api/image/begin", "/api/image/chunk",
                   "/api/image/end"):
            self.assertIn(ep, self.html, f"missing endpoint {ep}")

    def test_card_content_changes(self) -> None:
        self.assertIn('id="fOrg"', self.html)
        self.assertIn("部门", self.html)
        self.assertIn('id="fRole"', self.html)
        self.assertIn("岗位", self.html)
        self.assertNotIn("公司 / 职位", self.html)
        self.assertNotIn('id="fUrl"', self.html)
        self.assertIn('<option value="6">联系方式（自定义字段）</option>', self.html)
        self.assertIn('option value="5">图片</option>', self.html)
        self.assertIn('id="fImage"', self.html)
        self.assertIn('id="imgPrev"', self.html)
        self.assertIn('id="imgZoom"', self.html)
        self.assertIn('id="btnImgApply"', self.html)
        self.assertIn('id="btnImgReset"', self.html)
        # 大头照裁剪与联系方式自定义字段
        self.assertIn('id="fAvatar"', self.html)
        self.assertIn('id="avPrev"', self.html)
        self.assertIn('id="avZoom"', self.html)
        self.assertIn('id="btnAvApply"', self.html)
        self.assertIn('id="btnAvReset"', self.html)
        self.assertIn('id="btnAddField"', self.html)
        self.assertIn('AV_W = 96', self.html)
        self.assertIn('AV_H = 128', self.html)
        # 三种字段类型仍保留
        self.assertIn('id="fSsid"', self.html)
        self.assertIn('id="fText"', self.html)
        # 日期时间显示设置
        self.assertIn('id="sShowDate"', self.html)
        self.assertIn('id="sTimeMode"', self.html)
        self.assertIn('id="sShowLunar"', self.html)
        self.assertIn("农历", self.html)
        self.assertIn("/api/time", self.html)

    def test_form_field_names_match_firmware(self) -> None:
        for field in ("index", "type", "title", "name", "org", "role", "tel", "email",
                      "url", "ssid", "pass", "wenc", "text", "timeout", "brightness",
                      "show_date", "time_mode", "show_lunar",
                      "fcount", "flabel_", "fvalue_", "avatar"):
            self.assertIn(field, self.html, f"missing form field {field}")

    def test_no_external_resources(self) -> None:
        # 网页必须完全离线：不能引用外部脚本、样式、字体或图片。
        for pattern in (r"<script[^>]+src\s*=", r"<link[^>]+href\s*=", r"@import",
                        r"fetch\(\s*['\"]https?://"):
            self.assertIsNone(re.search(pattern, self.html, re.IGNORECASE), pattern)

    def test_nfc_hint_and_capacity(self) -> None:
        self.assertIn("137", self.html)
        self.assertIn("NFC", self.html)
        self.assertIn("复制写卡内容", self.html)

    def test_generated_asset_matches_source(self) -> None:
        generator = load_generator()
        self.assertEqual(self.asset, generator.generate(),
                         "main/badge_web_assets.c is stale; run tools/gen_badge_web.py")
        raw = HTML.read_bytes()
        packed = c_array_bytes(self.asset)
        self.assertEqual(gzip.decompress(packed), raw)
        self.assertIn(f"badge_web_html_raw_len = {len(raw)}u", self.asset)
        self.assertIn(f"badge_web_html_gz_len = {len(packed)}u", self.asset)
        self.assertLess(len(packed), 16000)

    def test_exported_symbols(self) -> None:
        self.assertIn("badge_web_html_gz[]", self.asset)
        self.assertIn("badge_web_html_gz_len", self.asset)


if __name__ == "__main__":
    unittest.main()
