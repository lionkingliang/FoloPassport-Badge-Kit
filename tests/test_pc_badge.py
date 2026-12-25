#!/usr/bin/env python3
"""随身工牌电脑端（tools/pc_badge）的卡片模型、NFC、HTTP 接口与 GUI 冒烟测试。"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import http.server
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
TOOL_DIR = ROOT / "tools" / "pc_badge"
if str(TOOL_DIR) not in sys.path:
    sys.path.insert(0, str(TOOL_DIR))

import badge_api  # noqa: E402
import badge_ble  # noqa: E402


class FakeBadgeDevice:
    """按固件 web_hotspot.c 规则实现的模拟设备状态。"""

    def __init__(self) -> None:
        self.state = badge_api.default_state()
        self.calls: list[tuple[str, str, dict]] = []
        self.time_epoch: int | None = None
        self.images: dict[int, bytes] = {}
        self.upload_slot: int | None = None
        self.upload_kind = "image"
        self.upload_expected = badge_api.BADGE_IMAGE_SLOT_BYTES
        self.upload_buf: bytearray | None = None
        self.upload_bytes = 0

    def handle(self, method: str, path: str, form: dict):
        self.calls.append((method, path, dict(form)))
        if method == "GET" and path == "/api/state":
            return 200, self.state
        if method == "POST" and path == "/api/card":
            try:
                index = int(form.get("index", "-1"))
                card_type = int(form.get("type", "-1"))
            except (TypeError, ValueError):
                return 400, {"ok": False, "error": "卡片参数错误"}
            if not 0 <= card_type < len(badge_api.TYPE_NAMES):
                return 400, {"ok": False, "error": "卡片参数错误"}
            data = dict(form)
            try:
                fcount = int(data.get("fcount", "0") or "0")
            except (TypeError, ValueError):
                fcount = 0
            data["fields"] = [
                {"label": form.get(f"flabel_{i}", ""), "value": form.get(f"fvalue_{i}", "")}
                for i in range(max(0, fcount))
            ]
            card = badge_api.normalize_card(data)
            cards = self.state["cards"]
            if index >= 0:
                if index >= len(cards):
                    return 400, {"ok": False, "error": "卡片已满或索引无效"}
                cards[index] = card
                saved = index
            else:
                if len(cards) >= badge_api.BADGE_MAX_CARDS:
                    return 400, {"ok": False, "error": "卡片已满或索引无效"}
                cards.append(card)
                saved = len(cards) - 1
            return 200, {"ok": True, "index": saved}
        if method == "POST" and path == "/api/delete":
            try:
                index = int(form.get("index", "-1"))
            except (TypeError, ValueError):
                return 400, {"ok": False, "error": "缺少卡片索引"}
            cards = self.state["cards"]
            if not 0 <= index < len(cards) or len(cards) <= 1:
                return 400, {"ok": False, "error": "不能删除最后一张卡片"}
            del cards[index]
            if self.state["selected"] == index:
                self.state["selected"] = min(index, len(cards) - 1)
            elif self.state["selected"] > index:
                self.state["selected"] -= 1
            return 200, {"ok": True}
        if method == "POST" and path == "/api/select":
            try:
                index = int(form.get("index", "-1"))
            except (TypeError, ValueError):
                return 400, {"ok": False, "error": "缺少卡片索引"}
            if not 0 <= index < len(self.state["cards"]):
                return 400, {"ok": False, "error": "卡片不存在"}
            self.state["selected"] = index
            return 200, {"ok": True}
        if method == "POST" and path == "/api/settings":
            if "timeout" in form:
                try:
                    timeout = int(form["timeout"])
                except ValueError:
                    timeout = -1
                if timeout not in badge_api.TIMEOUT_OPTIONS:
                    return 400, {"ok": False, "error": "熄屏时间无效"}
                self.state["timeout"] = timeout
            if "brightness" in form:
                try:
                    brightness = int(form["brightness"])
                except ValueError:
                    brightness = -1
                if brightness < 10 or brightness > 100 or brightness % 10 != 0:
                    return 400, {"ok": False, "error": "亮度无效"}
                self.state["brightness"] = brightness
            if "show_date" in form:
                if str(form["show_date"]) not in ("0", "1"):
                    return 400, {"ok": False, "error": "日期显示设置无效"}
                self.state["show_date"] = str(form["show_date"]) == "1"
            if "time_mode" in form:
                try:
                    mode = int(form["time_mode"])
                except (TypeError, ValueError):
                    mode = -1
                if mode not in (0, 1, 2):
                    return 400, {"ok": False, "error": "时间制式无效"}
                self.state["time_mode"] = mode
            if "show_lunar" in form:
                if str(form["show_lunar"]) not in ("0", "1"):
                    return 400, {"ok": False, "error": "农历显示设置无效"}
                self.state["show_lunar"] = str(form["show_lunar"]) == "1"
            return 200, {"ok": True}
        if method == "POST" and path == "/api/time":
            try:
                epoch = int(form.get("epoch", "0"))
            except (TypeError, ValueError):
                epoch = -1
            if epoch < 1704067200 or epoch > 4102444800:
                return 400, {"ok": False, "error": "时间无效"}
            self.time_epoch = epoch
            return 200, {"ok": True}
        if method == "POST" and path == "/api/image/begin":
            raw = str(form.get("slot", "") or "").strip()
            slot = int(raw) if raw.isdigit() else -1
            kind = "avatar" if str(form.get("kind", "")) == "avatar" else "image"
            expected = (badge_api.BADGE_AVATAR_BYTES if kind == "avatar"
                        else badge_api.BADGE_IMAGE_SLOT_BYTES)
            if slot < 0:
                used = set()
                for c in self.state["cards"]:
                    if c.get("type") == badge_api.TYPE_IMAGE:
                        s = badge_api.image_slot(c)
                    elif c.get("type") == badge_api.TYPE_CARD:
                        s = badge_api.avatar_slot(c)
                    else:
                        s = -1
                    if s >= 0:
                        used.add(s)
                slot = next((i for i in range(badge_api.BADGE_IMAGE_SLOTS) if i not in used), -1)
                if slot < 0:
                    return 400, {"ok": False, "error": "图片槽位已满（最多 32 张）"}
            if not 0 <= slot < badge_api.BADGE_IMAGE_SLOTS:
                return 400, {"ok": False, "error": "图片槽位无效"}
            self.upload_slot = slot
            self.upload_kind = kind
            self.upload_expected = expected
            self.upload_buf = bytearray(expected)
            self.upload_bytes = 0
            return 200, {"ok": True, "slot": slot}
        if method == "POST" and path == "/api/image/end":
            raw = str(form.get("slot", "") or "").strip()
            slot = int(raw) if raw.isdigit() else -1
            if slot != self.upload_slot or self.upload_bytes != self.upload_expected:
                return 400, {"ok": False, "error": "图片未上传完整"}
            assert self.upload_buf is not None
            self.images[slot] = bytes(self.upload_buf)
            self.upload_slot = None
            return 200, {"ok": True}
        return 404, {"ok": False, "error": "not found"}


def _make_handler(device: FakeBadgeDevice):
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):  # noqa: D401
            return

        def _send(self, code: int, obj: dict) -> None:
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _send_raw(self, code: int, body: bytes) -> None:
            self.send_response(code)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):  # noqa: N802
            if self.path.startswith("/api/image"):
                query = urllib.parse.parse_qs(self.path.split("?", 1)[1]) if "?" in self.path else {}
                try:
                    slot = int(query.get("slot", ["-1"])[0])
                except ValueError:
                    slot = -1
                if slot not in device.images:
                    self._send(400, {"ok": False, "error": "该槽位没有图片"})
                    return
                self._send_raw(200, device.images[slot])
                return
            code, obj = device.handle("GET", self.path, {})
            self._send(code, obj)

        def do_POST(self):  # noqa: N802
            length = int(self.headers.get("Content-Length") or 0)
            raw_bytes = self.rfile.read(length)
            if self.path.startswith("/api/image/chunk"):
                query = urllib.parse.parse_qs(self.path.split("?", 1)[1])
                try:
                    slot = int(query.get("slot", ["-1"])[0])
                    offset = int(query.get("offset", ["-1"])[0])
                except ValueError:
                    slot, offset = -1, -1
                if (device.upload_slot != slot or device.upload_buf is None or offset < 0
                        or offset + len(raw_bytes) > device.upload_expected
                        or len(raw_bytes) % 4 != 0):
                    self._send(400, {"ok": False, "error": "写入图片数据失败"})
                    return
                device.upload_buf[offset:offset + len(raw_bytes)] = raw_bytes
                device.upload_bytes = offset + len(raw_bytes)
                self._send(200, {"ok": True, "slot": slot,
                                 "offset": offset + len(raw_bytes)})
                return
            raw = raw_bytes.decode("utf-8")
            parsed = urllib.parse.parse_qs(raw, keep_blank_values=True)
            form = {k: v[0] for k, v in parsed.items()}
            code, obj = device.handle("POST", self.path, form)
            self._send(code, obj)

    return Handler


class BadgeModelTest(unittest.TestCase):
    def test_clip_field_utf8_and_control_chars(self) -> None:
        self.assertEqual(badge_api.clip_field("abc", "title"), "abc")
        # 36 字节上限：12 个中文字符（每个 3 字节）= 36 字节
        text = "一" * 20
        clipped = badge_api.clip_field(text, "title")
        self.assertEqual(len(clipped.encode("utf-8")), 36)
        self.assertEqual(clipped, "一" * 12)
        # 单行字段把换行/制表符替换为空格
        self.assertEqual(badge_api.clip_field("a\nb\tc", "name"), "a b c")
        # 多行字段保留换行
        self.assertEqual(badge_api.clip_field("a\r\nb", "text"), "a\nb")
        # 超长文本按字节截断
        long_text = "x" * 300
        self.assertEqual(len(badge_api.clip_field(long_text, "text").encode()), 160)

    def test_normalize_card_defaults(self) -> None:
        card = badge_api.normalize_card({"type": 99, "wenc": 9})
        self.assertEqual(card["type"], 0)
        self.assertEqual(card["wenc"], 0)
        self.assertEqual(card["title"], "个人名片")
        self.assertEqual(card["name"], "")
        self.assertEqual(card["fields"], [])
        self.assertEqual(badge_api.normalize_card({"type": 1}).get("title"), "网址")
        contact = badge_api.normalize_card({
            "type": 6,
            "fields": [
                {"label": "微信", "value": "wx_id"},
                {"label": "", "value": ""},
                {"label": "备注", "value": "x" * 100},
            ],
        })
        self.assertEqual(contact["title"], "联系方式")
        self.assertEqual(contact["fields"][0], {"label": "微信", "value": "wx_id"})
        self.assertEqual(len(contact["fields"]), 2)
        self.assertEqual(len(contact["fields"][1]["value"].encode("utf-8")), 64)

    def test_default_state_matches_firmware(self) -> None:
        state = badge_api.default_state()
        self.assertEqual(state["selected"], 0)
        self.assertEqual(state["timeout"], 30)
        self.assertEqual(state["brightness"], 80)
        self.assertTrue(state["show_date"])
        self.assertEqual(state["time_mode"], badge_api.TIME_MODE_24H)
        self.assertTrue(state["show_lunar"])
        self.assertEqual(len(state["cards"]), 4)
        self.assertEqual(state["cards"][0]["title"], "个人名片")
        self.assertEqual(state["cards"][0]["name"], "你的名字")
        self.assertEqual(state["cards"][0]["org"], "部门")
        self.assertEqual(state["cards"][0]["role"], "岗位")
        self.assertEqual(state["cards"][0]["url"], "")
        self.assertEqual(state["cards"][1]["title"], "联系方式")
        self.assertEqual(state["cards"][1]["type"], badge_api.TYPE_CONTACT)
        self.assertEqual(state["cards"][1]["fields"], [
            {"label": "电话", "value": "138 0000 0000"},
            {"label": "邮箱", "value": "name@example.com"},
        ])
        self.assertEqual(state["cards"][2]["type"], 3)
        self.assertEqual(state["cards"][2]["ssid"], "MyHomeWiFi")
        self.assertEqual(state["cards"][3]["text"], "轻碰设备背面可读取这张卡片。")

    def test_normalize_state_clamps(self) -> None:
        state = badge_api.normalize_state({
            "selected": 99, "timeout": 7, "brightness": 55,
            "cards": [{"type": 4, "text": "hello"}],
        })
        self.assertEqual(state["selected"], 0)
        self.assertEqual(state["timeout"], 30)
        self.assertEqual(state["brightness"], 60)
        self.assertEqual(state["cards"][0]["title"], "文本")
        self.assertTrue(state["show_date"])
        self.assertEqual(state["time_mode"], badge_api.TIME_MODE_24H)
        self.assertTrue(state["show_lunar"])
        custom = badge_api.normalize_state({
            "show_date": 0, "time_mode": 2, "show_lunar": False, "cards": [],
        })
        self.assertFalse(custom["show_date"])
        self.assertEqual(custom["time_mode"], badge_api.TIME_MODE_12H)
        self.assertFalse(custom["show_lunar"])
        bad_mode = badge_api.normalize_state({"time_mode": 99, "cards": []})
        self.assertEqual(bad_mode["time_mode"], badge_api.TIME_MODE_24H)
        empty = badge_api.normalize_state({"cards": []})
        self.assertEqual(len(empty["cards"]), 4)

    def test_build_nfc_vcard(self) -> None:
        card = badge_api.normalize_card({
            "type": 0, "name": "张三", "org": "产品部", "role": "产品经理", "url": "5",
        })
        res = badge_api.build_nfc(card)
        expected = (
            "BEGIN:VCARD\r\nVERSION:3.0\r\nFN:张三\r\nORG:产品部\r\n"
            "TITLE:产品经理\r\nEND:VCARD"
        )
        self.assertEqual(res["payload"], expected)
        self.assertEqual(res["type_name"], "vCard 记录")
        nbytes = len(expected.encode("utf-8"))
        self.assertEqual(res["size"], 3 + 10 + nbytes)
        self.assertFalse(res["over"])
        self.assertEqual(res["fields"], [("姓名", "张三"), ("部门", "产品部"), ("岗位", "产品经理")])
        self.assertNotIn("TEL:", res["payload"])
        self.assertEqual(badge_api.avatar_slot(card), 5)

        contact = badge_api.normalize_card({
            "type": badge_api.TYPE_CONTACT,
            "fields": [
                {"label": "电话", "value": "138 0000 0000"},
                {"label": "邮箱", "value": "a@b.com"},
                {"label": "官网", "value": "example.com"},
                {"label": "微信", "value": "wx_id"},
            ],
        })
        cres = badge_api.build_nfc(contact)
        self.assertIn("FN:联系方式\r\n", cres["payload"])
        self.assertIn("TEL:138 0000 0000\r\n", cres["payload"])
        self.assertIn("EMAIL:a@b.com\r\n", cres["payload"])
        self.assertIn("URL:example.com\r\n", cres["payload"])
        self.assertIn("NOTE:微信: wx_id\r\n", cres["payload"])
        self.assertEqual(cres["type_name"], "vCard 记录")
        self.assertEqual(len(cres["fields"]), 4)
        self.assertEqual(len(badge_api.build_nfc(
            badge_api.normalize_card({"type": badge_api.TYPE_CONTACT, "fields": []}))["payload"]), 0)

    def test_build_nfc_vcard_escaping(self) -> None:
        card = badge_api.normalize_card({
            "type": 0, "name": "张;三,四", "org": "A\\B", "role": "R;1", "url": "",
        })
        res = badge_api.build_nfc(card)
        self.assertIn("FN:张\\;三\\,四\r\n", res["payload"])
        self.assertIn("ORG:A\\\\B\r\n", res["payload"])
        self.assertIn("TITLE:R\\;1\r\n", res["payload"])

    def test_image_card_model_and_nfc(self) -> None:
        card = badge_api.normalize_card({"type": 5, "title": "照片", "url": "7"})
        self.assertEqual(card["type"], badge_api.TYPE_IMAGE)
        self.assertEqual(badge_api.image_slot(card), 7)
        res = badge_api.build_nfc(card)
        self.assertEqual(res["payload"], "")
        self.assertEqual(res["size"], 0)
        self.assertEqual(res["type_name"], "图片")
        self.assertIn("NFC", res["hint"])
        self.assertEqual(badge_api.image_slot({"type": 5, "url": "32"}), -1)
        self.assertEqual(badge_api.image_slot({"type": 5, "url": "abc"}), -1)
        self.assertEqual(badge_api.image_slot({"type": 1, "url": "7"}), -1)
        bad = badge_api.normalize_card({"type": 5, "title": "照片", "url": "bad"})
        self.assertEqual(bad["url"], "")

    def test_image_process_and_preview(self) -> None:
        from PIL import Image
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "src.png"
            Image.new("RGB", (300, 200), (255, 0, 0)).save(src)
            data = badge_api.process_image(src)
        self.assertEqual(len(data), badge_api.BADGE_IMAGE_SLOT_BYTES)
        preview = badge_api.rgb565_to_image(data)
        self.assertEqual(preview.size, (176, 176))
        r, g, b = preview.getpixel((88, 88))
        self.assertGreater(r, 240)
        self.assertLess(g, 20)
        self.assertLess(b, 20)
        # 圆角外像素已烘成设备屏幕背景渐变色（不再是红色）。
        corner = preview.getpixel((0, 0))
        self.assertLess(corner[0], 60)
        self.assertGreater(corner[2], 15)
        self.assertEqual(badge_api.badge_bg_rgb_at_y(0), (0x10, 0x18, 0x26))
        self.assertEqual(badge_api.badge_bg_rgb_at_y(319), (0x06, 0x18, 0x15))
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "avatar.png"
            Image.new("RGB", (300, 300), (0, 200, 0)).save(src)
            avatar = badge_api.process_avatar(src)
        self.assertEqual(len(avatar), badge_api.BADGE_AVATAR_BYTES)
        av_img = badge_api.avatar_rgb565_to_image(avatar)
        self.assertEqual(av_img.size, (96, 128))
        ar, ag, ab = av_img.getpixel((48, 64))
        self.assertLess(ar, 20)
        self.assertGreater(ag, 180)
        self.assertLess(ab, 20)
        av_corner = av_img.getpixel((0, 0))
        self.assertLess(av_corner[1], 60)
        self.assertGreater(av_corner[2], 15)

    def test_bake_round_corners_matches_device_gradient(self) -> None:
        from PIL import Image

        img = Image.new("RGB", (176, 176), (255, 0, 0))
        baked = badge_api.bake_round_corners(
            img, badge_api.BADGE_IMAGE_RADIUS, badge_api.BADGE_IMAGE_X, badge_api.BADGE_IMAGE_Y
        )
        self.assertEqual(baked.getpixel((0, 0)), badge_api.badge_bg_rgb_at_y(96))
        self.assertEqual(baked.getpixel((2, 2)), badge_api.badge_bg_rgb_at_y(98))
        self.assertEqual(baked.getpixel((88, 88)), (255, 0, 0))
        self.assertEqual(baked.getpixel((22, 0)), (255, 0, 0))
        # 原图不被修改
        self.assertEqual(img.getpixel((0, 0)), (255, 0, 0))

    def test_image_fit_zoom_and_center(self) -> None:
        from PIL import Image
        img = Image.new("RGB", (352, 176), (255, 0, 0))
        for x in range(176, 352):
            for y in range(176):
                img.putpixel((x, y), (0, 0, 255))
        left = badge_api.fit_image(img, 176, zoom=1.0, center=(0.0, 0.5))
        right = badge_api.fit_image(img, 176, zoom=1.0, center=(1.0, 0.5))
        mid = badge_api.fit_image(img, 176, zoom=1.0, center=(0.5, 0.5))
        self.assertGreater(left.getpixel((88, 88))[0], 240)
        self.assertGreater(right.getpixel((88, 88))[2], 240)
        self.assertEqual(mid.size, (176, 176))
        zoomed = badge_api.fit_image(img, 176, zoom=2.0, center=(0.5, 0.5))
        self.assertEqual(zoomed.size, (176, 176))
        data = badge_api.image_to_rgb565(zoomed)
        self.assertEqual(len(data), badge_api.BADGE_IMAGE_SLOT_BYTES)

    def test_build_nfc_url_tel_text(self) -> None:
        url_card = badge_api.normalize_card({"type": 1, "url": "example.com"})
        res = badge_api.build_nfc(url_card)
        self.assertEqual(res["payload"], "https://example.com")
        self.assertEqual(res["size"], 3 + 2 + len("https://example.com"))
        http_card = badge_api.normalize_card({"type": 1, "url": "http://a.cn"})
        self.assertEqual(badge_api.build_nfc(http_card)["payload"], "http://a.cn")

        tel_card = badge_api.normalize_card({"type": 2, "tel": "138-0000 0000"})
        res = badge_api.build_nfc(tel_card)
        self.assertEqual(res["payload"], "tel:13800000000")
        self.assertEqual(res["size"], 3 + 2 + len("tel:13800000000"))
        tel2 = badge_api.normalize_card({"type": 2, "tel": "tel:123 456"})
        self.assertEqual(badge_api.build_nfc(tel2)["payload"], "tel:123456")

        text_card = badge_api.normalize_card({"type": 4, "text": "你好"})
        res = badge_api.build_nfc(text_card)
        self.assertEqual(res["payload"], "你好")
        self.assertEqual(res["size"], 3 + 4 + 6)
        self.assertEqual(res["fields"], [("文本", "你好")])

        empty = badge_api.build_nfc(badge_api.normalize_card({"type": 4}))
        self.assertEqual(empty["payload"], "")
        self.assertEqual(empty["size"], 0)
        self.assertFalse(empty["over"])

    def test_build_nfc_wifi(self) -> None:
        card = badge_api.normalize_card({
            "type": 3, "ssid": "MyHomeWiFi", "pass": "12345678", "wenc": 0,
        })
        res = badge_api.build_nfc(card)
        self.assertEqual(res["payload"], "WIFI:T:WPA;S:MyHomeWiFi;P:12345678;;")
        self.assertEqual(res["size"], 3 + 23 + 35 + 10 + 8)
        self.assertEqual(res["type_name"], "Wi-Fi 记录")
        self.assertEqual(
            res["fields"],
            [("网络名称", "MyHomeWiFi"), ("密码", "12345678"), ("加密方式", "WPA/WPA2")],
        )
        nopass = badge_api.build_nfc(badge_api.normalize_card({
            "type": 3, "ssid": "Free;Wi:fi", "wenc": 2,
        }))
        self.assertEqual(nopass["payload"], "WIFI:T:nopass;S:Free\\;Wi\\:fi;;")
        wep = badge_api.build_nfc(badge_api.normalize_card({
            "type": 3, "ssid": "Old", "pass": 'p"w,d', "wenc": 1,
        }))
        self.assertEqual(wep["payload"], 'WIFI:T:WEP;S:Old;P:p\\"w\\,d;;')

    def test_build_nfc_over_capacity(self) -> None:
        card = badge_api.normalize_card({"type": 4, "text": "x" * 160})
        res = badge_api.build_nfc(card)
        self.assertTrue(res["over"])
        self.assertGreater(res["size"], badge_api.NTAG213_NDEF_CAPACITY)

    def test_local_state_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "badge_cards.json"
            self.assertIsNone(badge_api.load_local_state(path))
            state = badge_api.default_state()
            state["cards"][0]["name"] = "王五"
            state["selected"] = 2
            state["timeout"] = 60
            state["brightness"] = 50
            state["show_date"] = False
            state["time_mode"] = badge_api.TIME_MODE_12H
            state["show_lunar"] = False
            badge_api.save_local_state(path, state)
            loaded = badge_api.load_local_state(path)
            self.assertEqual(loaded["selected"], 2)
            self.assertEqual(loaded["timeout"], 60)
            self.assertEqual(loaded["brightness"], 50)
            self.assertFalse(loaded["show_date"])
            self.assertEqual(loaded["time_mode"], badge_api.TIME_MODE_12H)
            self.assertFalse(loaded["show_lunar"])
            self.assertEqual(loaded["cards"][0]["name"], "王五")
            path.write_text("{bad json", encoding="utf-8")
            with self.assertRaises(ValueError):
                badge_api.load_local_state(path)

    def test_normalize_base_url(self) -> None:
        self.assertEqual(badge_api.normalize_base_url("192.168.4.1"), "http://192.168.4.1")
        self.assertEqual(badge_api.normalize_base_url("http://192.168.4.1/"),
                         "http://192.168.4.1")
        self.assertEqual(badge_api.normalize_base_url(""), "http://192.168.4.1")


    def test_backup_file_roundtrip(self) -> None:
        state = badge_api.default_state()
        state["cards"][0]["url"] = "4"
        state["cards"].append(
            badge_api.normalize_card({"type": 5, "title": "照片", "url": "3"}))
        img = bytes((i * 3) % 256 for i in range(badge_api.BADGE_IMAGE_SLOT_BYTES))
        avatar = bytes((i * 5) % 256 for i in range(badge_api.BADGE_AVATAR_BYTES))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "backup.json"
            badge_api.save_backup_file(path, state, {3: img, 4: avatar})
            loaded = badge_api.load_backup_file(path)
            self.assertEqual([c["title"] for c in loaded["state"]["cards"]],
                             ["个人名片", "联系方式", "家中 WiFi", "备注", "照片"])
            self.assertEqual(loaded["images"][3], img)
            self.assertEqual(loaded["images"][4], avatar)
            bad = Path(tmp) / "bad.json"
            bad.write_text("{}", encoding="utf-8")
            with self.assertRaises(ValueError):
                badge_api.load_backup_file(bad)


class FrozenModeTest(unittest.TestCase):
    """打包（PyInstaller 冻结）模式下的路径与烧录助手选择。"""

    def test_frozen_flash_command_uses_helper(self) -> None:
        from unittest import mock

        import flash
        with tempfile.TemporaryDirectory() as tmp:
            helper = Path(tmp) / "FoloPassport-esptool.exe"
            helper.write_bytes(b"")
            exe = Path(tmp) / "FoloPassport-Badge.exe"
            with mock.patch.object(sys, "frozen", True, create=True), \
                 mock.patch.object(sys, "_MEIPASS", tmp, create=True), \
                 mock.patch.object(sys, "executable", str(exe)):
                self.assertEqual(flash.esptool_helper_path(), helper)
                self.assertEqual(flash.dependencies_status(), "")
                cmd = flash.build_flash_command("COM3", "fw.bin")
                self.assertEqual(cmd[0], str(helper))
                self.assertEqual(cmd[1:3], ["--chip", "esp32c3"])
                self.assertIn("write-flash", cmd)
                expected = (Path(tmp) / "FoloToy-AI-Passport-full.bin").resolve()
                self.assertEqual(flash.default_firmware_path().resolve(), expected)
                expected.write_bytes(b"x")
                self.assertEqual(flash.default_firmware_path().resolve(), expected)

    def test_frozen_without_helper_fails_clearly(self) -> None:
        from unittest import mock

        import flash
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "FoloPassport-Badge.exe"
            with mock.patch.object(sys, "frozen", True, create=True), \
                 mock.patch.object(sys, "_MEIPASS", tmp, create=True), \
                 mock.patch.object(sys, "executable", str(exe)):
                self.assertIsNone(flash.esptool_helper_path())
                self.assertIn("esptool", flash.dependencies_status())
                with self.assertRaises(RuntimeError):
                    flash.build_flash_command("COM3", "fw.bin")

    def test_source_mode_paths_unchanged(self) -> None:
        import flash
        self.assertFalse(getattr(sys, "frozen", False))
        cmd = flash.build_flash_command("COM3", "fw.bin")
        self.assertEqual(cmd[:3], [sys.executable, "-m", "esptool"])
        self.assertEqual(flash.default_firmware_path(),
                         ROOT / "build" / "pc_badge" / "FoloToy-AI-Passport-full.bin")


class FlashPortSelectTest(unittest.TestCase):
    def test_refresh_prefers_esp32_port(self) -> None:
        try:
            import tkinter as tk
        except ImportError:
            self.skipTest("tkinter 不可用")
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"图形显示不可用: {exc}")
        root.withdraw()
        try:
            import gui
        except Exception as exc:  # noqa: BLE001
            root.destroy()
            self.skipTest(f"gui 模块不可用: {exc}")
        from unittest import mock

        ports = [
            {"device": "COM1", "label": "COM1  通信端口", "is_esp": False, "is_usb": False},
            {"device": "COM3", "label": "COM3  USB 串行设备  [ESP32 USB]",
             "is_esp": True, "is_usb": True},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(gui.bridge_flash, "list_serial_ports", return_value=ports):
                app = gui.App(root, Path(tmp) / "config.json")
                try:
                    root.update()
                    # 初始化时存在 ESP32 端口 → 自动选中 COM3
                    self.assertIn("COM3", app.var_flash_port.get())
                    self.assertEqual(app._flash_selected_port(), "COM3")
                    # 用户手动选了普通串口：普通刷新保持选择
                    app.var_flash_port.set("COM1  通信端口")
                    app._flash_refresh_ports()
                    self.assertEqual(app.var_flash_port.get(), "COM1  通信端口")
                    # 刷新/进入烧录页（prefer_esp）：自动切回 ESP32 端口
                    app._flash_refresh_ports(prefer_esp=True)
                    self.assertIn("COM3", app.var_flash_port.get())
                    # 当前选择已不在列表（设备换端口）→ 自动选 ESP32 端口
                    app.var_flash_port.set("COM1  通信端口")
                    with mock.patch.object(gui.bridge_flash, "list_serial_ports",
                                           return_value=[ports[1]]):
                        app._flash_refresh_ports()
                    self.assertIn("COM3", app.var_flash_port.get())
                finally:
                    try:
                        root.destroy()
                    except Exception:  # noqa: BLE001
                        pass


class BadgeHttpTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.device = FakeBadgeDevice()
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0),
                                                     _make_handler(cls.device))
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self) -> None:
        self.device.state = badge_api.default_state()
        self.device.calls.clear()
        self.device.time_epoch = None
        self.device.images.clear()
        self.device.upload_slot = None
        self.device.upload_kind = "image"
        self.device.upload_expected = badge_api.BADGE_IMAGE_SLOT_BYTES
        self.device.upload_buf = None
        self.device.upload_bytes = 0

    def test_fetch_state(self) -> None:
        state = badge_api.fetch_state(self.base, timeout=3.0)
        self.assertEqual(len(state["cards"]), 4)
        self.assertEqual(state["cards"][0]["title"], "个人名片")
        self.assertEqual(self.device.calls[0][1], "/api/state")

    def test_save_select_delete_settings(self) -> None:
        card = badge_api.normalize_card({"type": 4, "title": "新备注", "text": "hello"})
        idx = badge_api.save_card(self.base, card, index=-1, timeout=3.0)
        self.assertEqual(idx, 4)
        self.assertEqual(len(self.device.state["cards"]), 5)
        self.assertEqual(self.device.state["cards"][4]["title"], "新备注")

        updated = badge_api.normalize_card({"type": 1, "title": "官网", "url": "a.cn"})
        self.assertEqual(badge_api.save_card(self.base, updated, index=1, timeout=3.0), 1)
        self.assertEqual(self.device.state["cards"][1]["url"], "a.cn")

        badge_api.select_card(self.base, 3, timeout=3.0)
        self.assertEqual(self.device.state["selected"], 3)

        badge_api.save_settings(self.base, timeout_s=120, brightness_pct=40,
                                show_date=False, time_mode=2, show_lunar=False,
                                timeout=3.0)
        self.assertEqual(self.device.state["timeout"], 120)
        self.assertEqual(self.device.state["brightness"], 40)
        self.assertFalse(self.device.state["show_date"])
        self.assertEqual(self.device.state["time_mode"], 2)
        self.assertFalse(self.device.state["show_lunar"])
        with self.assertRaises(ValueError):
            badge_api.save_settings(self.base, time_mode=9, timeout=3.0)
        badge_api.sync_time(self.base, epoch=1797767708, timeout=3.0)
        self.assertEqual(self.device.time_epoch, 1797767708)
        with self.assertRaises(badge_api.BadgeApiError):
            badge_api.sync_time(self.base, epoch=100, timeout=3.0)

        badge_api.delete_card(self.base, 4, timeout=3.0)
        self.assertEqual(len(self.device.state["cards"]), 4)

    def test_device_error_message(self) -> None:
        with self.assertRaises(badge_api.BadgeApiError) as ctx:
            badge_api.delete_card(self.base, 99, timeout=3.0)
        self.assertIn("不能删除最后一张卡片", str(ctx.exception))
        with self.assertRaises(badge_api.BadgeApiError) as ctx2:
            badge_api.save_card(self.base, badge_api.default_state()["cards"][0], index=99,
                                timeout=3.0)
        self.assertIn("卡片已满或索引无效", str(ctx2.exception))

    def test_image_upload_and_fetch(self) -> None:
        data = bytes((i * 7) % 256 for i in range(badge_api.BADGE_IMAGE_SLOT_BYTES))
        slot = badge_api.upload_image(self.base, None, data, timeout=5.0)
        self.assertGreaterEqual(slot, 0)
        self.assertEqual(self.device.images[slot], data)
        self.assertEqual(badge_api.fetch_image(self.base, slot, timeout=5.0), data)
        data2 = bytes((255 - (i % 256)) for i in range(badge_api.BADGE_IMAGE_SLOT_BYTES))
        self.assertEqual(badge_api.upload_image(self.base, slot, data2, timeout=5.0), slot)
        self.assertEqual(self.device.images[slot], data2)
        with self.assertRaises(badge_api.BadgeApiError):
            badge_api.fetch_image(self.base, 31, timeout=5.0)

        avatar = bytes((i * 11) % 256 for i in range(badge_api.BADGE_AVATAR_BYTES))
        aslot = badge_api.upload_image(self.base, 1, avatar, timeout=5.0, kind="avatar")
        self.assertEqual(aslot, 1)
        self.assertEqual(self.device.images[aslot], avatar)
        self.assertEqual(badge_api.fetch_image(self.base, aslot, timeout=5.0, kind="avatar"),
                         avatar)
        with self.assertRaises(ValueError):
            badge_api.upload_image(self.base, aslot, avatar, timeout=5.0, kind="image")
        with self.assertRaises(badge_api.BadgeApiError):
            badge_api.fetch_image(self.base, aslot, timeout=5.0, kind="image")

    def test_backup_restore_to_device(self) -> None:
        state = badge_api.normalize_state(self.device.state)
        state["cards"][0]["title"] = "恢复名片"
        state["cards"][0]["url"] = "5"
        state["cards"].append(
            badge_api.normalize_card({"type": 5, "title": "恢复图片", "url": "2"}))
        img = bytes((i * 5) % 256 for i in range(badge_api.BADGE_IMAGE_SLOT_BYTES))
        avatar = bytes((i * 13) % 256 for i in range(badge_api.BADGE_AVATAR_BYTES))
        self.device.images[2] = img
        self.device.images[5] = avatar
        imgs = badge_api.collect_backup_images(self.base, state, timeout=5.0)
        self.assertEqual(imgs[2], img)
        self.assertEqual(imgs[5], avatar)
        result = badge_api.restore_backup_to_device(
            self.base, {"state": state, "images": {2: img, 5: avatar}}, timeout=5.0)
        self.assertEqual(len(self.device.state["cards"]), 5)
        self.assertEqual(self.device.state["cards"][0]["title"], "恢复名片")
        self.assertEqual(self.device.state["cards"][0]["url"], "5")
        self.assertEqual(self.device.images[2], img)
        self.assertEqual(self.device.images[5], avatar)
        self.assertEqual(len(result["cards"]), 5)

    def test_connection_error(self) -> None:
        with self.assertRaises(badge_api.BadgeApiError) as ctx:
            badge_api.fetch_state("http://127.0.0.1:1", timeout=0.5)
        self.assertIn("无法连接设备", str(ctx.exception))

    def test_sync_state_to_device(self) -> None:
        local = badge_api.default_state()
        local["cards"] = [
            badge_api.normalize_card({"type": 4, "title": "卡片一", "text": "1"}),
            badge_api.normalize_card({"type": 1, "title": "卡片二", "url": "example.com"}),
            badge_api.normalize_card({"type": 2, "title": "卡片三", "tel": "10086"}),
        ]
        local["selected"] = 1
        local["timeout"] = 60
        local["brightness"] = 50
        local["show_date"] = False
        local["time_mode"] = badge_api.TIME_MODE_12H
        local["show_lunar"] = False
        result = badge_api.sync_state_to_device(self.base, local, timeout=3.0)
        self.assertEqual(len(self.device.state["cards"]), 3)
        self.assertEqual([c["title"] for c in self.device.state["cards"]],
                         ["卡片一", "卡片二", "卡片三"])
        self.assertEqual(self.device.state["cards"][1]["url"], "example.com")
        self.assertEqual(self.device.state["selected"], 1)
        self.assertEqual(self.device.state["timeout"], 60)
        self.assertEqual(self.device.state["brightness"], 50)
        self.assertFalse(self.device.state["show_date"])
        self.assertEqual(self.device.state["time_mode"], badge_api.TIME_MODE_12H)
        self.assertFalse(self.device.state["show_lunar"])
        self.assertIsNotNone(self.device.time_epoch)
        self.assertEqual(len(result["cards"]), 3)

        # 本地卡片比设备多时通过新增补齐
        self.device.state = badge_api.default_state()  # 4 张
        local2 = badge_api.default_state()
        for i in range(7):
            local2["cards"].append(
                badge_api.normalize_card({"type": 4, "title": f"附加{i}", "text": str(i)}))
        self.assertEqual(len(local2["cards"]), 11)
        badge_api.sync_state_to_device(self.base, local2, timeout=3.0)
        self.assertEqual(len(self.device.state["cards"]), 11)
        self.assertEqual(self.device.state["cards"][10]["title"], "附加6")


class FakeBleTransportClient:
    """模拟 GATT 写入：收集 @Q 分片，重组后按 @A/@Z 分片回包。"""

    def __init__(self, responder) -> None:
        self.responder = responder
        self.writes: list[bytes] = []
        self.requests: list[str] = []
        self.session = None
        self._buf = bytearray()
        self._total = 0
        self._id = 0
        self.mtu_size = 247

    async def write_gatt_char(self, _uuid, data, response: bool = True) -> None:
        frame = bytes(data)
        self.writes.append(frame)
        if not frame.startswith(b"@Q:"):
            raise AssertionError(frame[:20])
        parts = frame[3:].split(b":", 3)
        self._id = int(parts[0])
        self._total = int(parts[1])
        offset = int(parts[2])
        payload = parts[3]
        if offset == 0:
            self._buf = bytearray()
        self._buf.extend(payload)
        if len(self._buf) == self._total:
            text = self._buf.decode("utf-8")
            self.requests.append(text)
            raw = self.responder(text).encode("utf-8")
            offset = 0
            while offset < len(raw):
                chunk = raw[offset:offset + 37]
                note = (f"@A:{self._id}:{offset}:".encode("ascii") + chunk)
                self.session._on_notify(None, bytearray(note))
                offset += len(chunk)
            self.session._on_notify(None, bytearray(f"@Z:{self._id}".encode("ascii")))


class FakeBleSyncDevice:
    """模拟固件 badge_sync 的请求语义（内存状态）。"""

    def __init__(self) -> None:
        self.state = badge_api.default_state()
        self.time_epoch: float | None = None
        self.paths: list[str] = []

    async def request(self, path: str, fields: dict | None = None) -> dict:
        self.paths.append(path)
        fields = dict(fields or {})
        if path == "/api/state":
            return copy.deepcopy(self.state)
        if path == "/api/card":
            index = int(fields.pop("index", -1))
            card_fields = {k: fields.get(k, "") for k in (
                "title", "name", "org", "role", "tel", "email", "url", "ssid", "pass", "text")}
            card_fields["type"] = int(fields.get("type", 0))
            card_fields["wenc"] = int(fields.get("wenc", 0))
            card_fields["fields"] = []
            for i in range(int(fields.get("fcount", 0))):
                card_fields["fields"].append({
                    "label": fields.get(f"flabel_{i}", ""),
                    "value": fields.get(f"fvalue_{i}", ""),
                })
            card = badge_api.normalize_card(card_fields)
            cards = self.state["cards"]
            if index >= 0 and index < len(cards):
                cards[index] = card
            else:
                cards.append(card)
                index = len(cards) - 1
            return {"ok": True, "index": index}
        if path == "/api/delete":
            index = int(fields["index"])
            if len(self.state["cards"]) <= 1:
                return {"ok": False, "error": "不能删除最后一张卡片"}
            del self.state["cards"][index]
            return {"ok": True}
        if path == "/api/select":
            self.state["selected"] = int(fields["index"])
            return {"ok": True}
        if path == "/api/settings":
            if "timeout" in fields:
                self.state["timeout"] = int(fields["timeout"])
            if "brightness" in fields:
                self.state["brightness"] = int(fields["brightness"])
            if "show_date" in fields:
                self.state["show_date"] = bool(int(fields["show_date"]))
            if "time_mode" in fields:
                self.state["time_mode"] = int(fields["time_mode"])
            if "show_lunar" in fields:
                self.state["show_lunar"] = bool(int(fields["show_lunar"]))
            return {"ok": True}
        if path == "/api/time":
            self.time_epoch = float(fields["epoch"])
            return {"ok": True}
        return {"ok": False, "error": "未知接口"}


class _FakeSessionCM:
    def __init__(self, dev: FakeBleSyncDevice) -> None:
        self.dev = dev

    async def __aenter__(self):
        return self.dev

    async def __aexit__(self, *_exc) -> bool:
        return False


class BadgeBleTest(unittest.TestCase):
    def test_request_frames_and_response_frames(self) -> None:
        payload = ("POST /api/card\n" + "x" * 400).encode("utf-8")
        frames = badge_ble.build_request_frames(7, payload, 170)
        self.assertEqual(len(frames), 3)
        self.assertTrue(all(len(f) <= 240 for f in frames))
        joined = bytearray()
        for frame in frames:
            self.assertTrue(frame.startswith(b"@Q:7:415:"))
            joined.extend(frame.split(b":", 4)[4])
        self.assertEqual(bytes(joined), payload)

        parsed = badge_ble.parse_response_frame(b'@A:3:12:{"ok":true}')
        self.assertEqual(parsed, ("A", 3, 12, b'{"ok":true}'))
        self.assertEqual(badge_ble.parse_response_frame(b"@Z:3"), ("Z", 3, 0, b""))
        self.assertIsNone(badge_ble.parse_response_frame(b"PONG"))

    def test_session_request_reassembles_multi_chunk_response(self) -> None:
        def responder(text: str) -> str:
            if text == "POST /api/time\nepoch=1797767708":
                return json.dumps({"ok": True, "pad": "中" * 40}, ensure_ascii=False)
            return json.dumps({"ok": False, "error": "未知接口"}, ensure_ascii=False)

        client = FakeBleTransportClient(responder)
        sess = badge_ble._BleSession(client)
        client.session = sess
        with mock.patch.object(badge_ble, "_PACE_S", 0):
            result = asyncio.run(sess.request("/api/time", {"epoch": 1797767708}))
            self.assertTrue(result["ok"])
            self.assertEqual(len(result["pad"]), 40)
            with self.assertRaises(badge_api.BadgeApiError) as ctx:
                asyncio.run(sess.request("/api/unknown"))
            self.assertIn("未知接口", str(ctx.exception))
        self.assertEqual(client.requests[0], "POST /api/time\nepoch=1797767708")
        self.assertEqual(client.requests[1], "GET /api/unknown")
        self.assertTrue(all(len(f) <= 240 for f in client.writes))

    def test_session_returns_async_context_manager(self) -> None:
        cm = badge_ble._session(address="AA:BB:CC:DD:EE:01")
        self.assertTrue(hasattr(cm, "__aenter__"))
        self.assertTrue(hasattr(cm, "__aexit__"))

    def test_persistent_link_reuses_connection(self) -> None:
        state = badge_api.default_state()
        created = []

        class FakeBleakClient:
            def __init__(self, _dev, timeout=0, disconnected_callback=None):
                self.timeout = timeout
                self.disconnected_callback = disconnected_callback
                self.connected = False
                self.requests: list[str] = []
                self._buf = bytearray()
                self._cb = None
                self.mtu_size = 247
                created.append(self)

            async def connect(self):
                self.connected = True

            async def disconnect(self):
                self.connected = False
                if self.disconnected_callback is not None:
                    self.disconnected_callback(self)

            async def start_notify(self, _uuid, cb):
                self._cb = cb

            async def write_gatt_char(self, _uuid, data, response=True):
                frame = bytes(data)
                parts = frame[3:].split(b":", 3)
                req_id = int(parts[0])
                total = int(parts[1])
                offset = int(parts[2])
                if offset == 0:
                    self._buf = bytearray()
                self._buf.extend(parts[3])
                if len(self._buf) != total:
                    return
                text = self._buf.decode("utf-8")
                self.requests.append(text)
                if text == "GET /api/state":
                    out = json.dumps(state, ensure_ascii=False)
                elif text.startswith("POST /api/time\n"):
                    out = json.dumps({"ok": True})
                elif text.startswith("POST /api/card\n"):
                    out = json.dumps({"ok": True, "index": 0})
                elif text.startswith(("POST /api/select\n", "POST /api/delete\n",
                                      "POST /api/settings\n")):
                    out = json.dumps({"ok": True})
                else:
                    out = json.dumps({"ok": False, "error": "未知接口"}, ensure_ascii=False)
                raw = out.encode("utf-8")
                for off in range(0, len(raw), 80):
                    chunk = raw[off:off + 80]
                    self._cb(None, bytearray(f"@A:{req_id}:{off}:".encode("ascii") + chunk))
                self._cb(None, bytearray(f"@Z:{req_id}".encode("ascii")))

        fake_dev = type("Dev", (), {"address": "AA:BB:CC:DD:EE:FF",
                                    "name": badge_ble.DEVICE_NAME})()
        find_calls = []

        async def fake_find(_timeout=0, address=None):
            find_calls.append(address)
            if address and address.lower() != fake_dev.address.lower():
                return None
            return fake_dev

        states: list[tuple[bool, str]] = []
        link = badge_ble.BleLink(on_state=lambda c, d: states.append((bool(c), str(d))))
        try:
            with mock.patch.object(badge_ble, "_find_device", fake_find), \
                    mock.patch("bleak.BleakClient", FakeBleakClient), \
                    mock.patch.object(badge_ble, "_PACE_S", 0):
                link.connect(scan_timeout=0.1)
                self.assertTrue(link.connected)
                self.assertEqual(link.address, "AA:BB:CC:DD:EE:FF")
                self.assertEqual(len(created), 1)
                # 仅建立连接就应完成校时，无需再点读取/同步。
                self.assertTrue(any(r.startswith("POST /api/time\n")
                                    for r in created[0].requests))
                fetched = badge_ble.fetch_state(sync_time=True, link=link)
                self.assertEqual(len(fetched["cards"]), 4)
                badge_ble.save_card(fetched["cards"][0], 0, link=link)
                badge_ble.select_card(1, link=link)
                self.assertEqual(len(created), 1)  # 后续操作复用同一连接
                reqs = created[0].requests
                self.assertIn("GET /api/state", reqs)
                self.assertTrue(any(r.startswith("POST /api/time\n") for r in reqs))
                self.assertTrue(any(r.startswith("POST /api/card\n") for r in reqs))
                self.assertTrue(any(r.startswith("POST /api/select\n") for r in reqs))
                self.assertTrue(states[0][0])
                link.disconnect()
                self.assertFalse(link.connected)
                self.assertFalse(states[-1][0])
        finally:
            link.close()

    def test_scan_devices_and_address_binding(self) -> None:
        class Dev:
            def __init__(self, name, address):
                self.name = name
                self.address = address

        class Adv:
            def __init__(self, rssi, uuids=()):
                self.rssi = rssi
                self.service_uuids = list(uuids)

        dev_a = Dev("FoloPassport-Mic", "AA:00:00:00:00:01")
        dev_b = Dev(None, "BB:00:00:00:00:02")
        dev_other = Dev("OtherDevice", "CC:00:00:00:00:03")
        discover_list = [
            (dev_a, Adv(-70)),
            (dev_b, Adv(-45, [badge_ble.SERVICE_UUID])),
            (dev_other, Adv(-20)),
            (Dev("FoloPassport-Mic", "AA:00:00:00:00:01"), Adv(-50)),  # 同地址去重取更强
        ]

        async def fake_discover(_timeout=0):
            return discover_list

        with mock.patch.object(badge_ble, "_discover", fake_discover):
            devices = badge_ble.scan_devices(timeout=0.01)
            self.assertEqual([d["address"] for d in devices],
                             ["BB:00:00:00:00:02", "AA:00:00:00:00:01"])
            self.assertEqual(devices[0]["rssi"], -45)
            self.assertEqual(devices[-1]["rssi"], -50)
            self.assertTrue(all(d["address"] != "CC:00:00:00:00:03" for d in devices))

            found = asyncio.run(badge_ble._find_device(0.01))
            self.assertIs(found, dev_b)  # 未绑定地址时取信号最强
            found_by_addr = asyncio.run(
                badge_ble._find_device(0.01, "aa:00:00:00:00:01"))
            self.assertEqual(found_by_addr.address, "AA:00:00:00:00:01")
            self.assertIsNone(asyncio.run(
                badge_ble._find_device(0.01, "DD:00:00:00:00:09")))

    def test_device_binding_shared_with_voice_and_config(self) -> None:
        import settings as badge_settings
        import voice_bridge

        class Dev:
            def __init__(self, name, address):
                self.name = name
                self.address = address

        class Adv:
            service_uuids = []

        cfg = copy.deepcopy(voice_bridge.DEFAULT_CONFIG)
        cfg["device_address"] = ""
        self.assertTrue(voice_bridge.match_device(
            Dev("FoloPassport-Mic", "AA:BB:CC:DD:EE:FF"), Adv(), cfg))
        cfg["device_address"] = "11:22:33:44:55:66"
        # 绑定地址后只认该设备，同名其它设备不匹配。
        self.assertFalse(voice_bridge.match_device(
            Dev("FoloPassport-Mic", "AA:BB:CC:DD:EE:FF"), Adv(), cfg))
        self.assertTrue(voice_bridge.match_device(
            Dev("FoloPassport-Mic", "11:22:33:44:55:66"), Adv(), cfg))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            badge_settings.save_config_file(cfg, path)
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(data.get("device_address"), "11:22:33:44:55:66")

    def test_sync_state_to_device_over_ble(self) -> None:
        dev = FakeBleSyncDevice()
        local = badge_api.default_state()
        local["cards"] = [
            badge_api.normalize_card({"type": 4, "title": "卡片一", "text": "1"}),
            badge_api.normalize_card({"type": 0, "title": "个人名片",
                                      "name": "张三", "org": "研发部", "role": "工程师",
                                      "url": "3"}),
            badge_api.normalize_card({"type": 6, "title": "联系方式", "fields": [
                {"label": "电话", "value": "138 0000 0000"},
                {"label": "微信", "value": "wx_id"}]}),
        ]
        local["selected"] = 1
        local["timeout"] = 60
        local["brightness"] = 50
        local["show_date"] = False
        local["time_mode"] = badge_api.TIME_MODE_12H
        local["show_lunar"] = False
        with mock.patch.object(badge_ble, "_session",
                               lambda *a, **k: _FakeSessionCM(dev)), \
                mock.patch.object(badge_ble, "_PACE_S", 0):
            result = badge_ble.sync_state_to_device(local)
            self.assertIsNotNone(dev.time_epoch)
            self.assertEqual(len(result["cards"]), 3)
            self.assertEqual(result["cards"][0]["text"], "1")
            self.assertEqual(result["cards"][1]["name"], "张三")
            self.assertEqual(result["cards"][1]["org"], "研发部")
            self.assertEqual(result["cards"][1]["role"], "工程师")
            self.assertEqual(result["cards"][1]["url"], "3")
            self.assertEqual(result["cards"][2]["fields"][1]["label"], "微信")
            self.assertEqual(result["cards"][2]["fields"][1]["value"], "wx_id")
            self.assertEqual(result["selected"], 1)
            self.assertEqual(dev.state["timeout"], 60)
            self.assertEqual(dev.state["brightness"], 50)
            self.assertFalse(dev.state["show_date"])
            self.assertEqual(dev.state["time_mode"], badge_api.TIME_MODE_12H)
            self.assertFalse(dev.state["show_lunar"])
            self.assertIn("/api/time", dev.paths)

            dev.state = badge_api.default_state()
            fetched = badge_ble.fetch_state(sync_time=False)
            self.assertEqual(len(fetched["cards"]), 4)


class TranslateTest(unittest.TestCase):
    def test_settings_translate_roundtrip(self) -> None:
        import settings as bridge_settings

        base = {
            "device_name": "FoloPassport-Mic",
            "asr": {"engine": "command", "command": ""},
            "polish": {"api_key": "k"},
        }
        form = bridge_settings.cfg_to_form(base)
        self.assertFalse(form["translate_enabled"])
        self.assertEqual(form["translate_engine"], "ai")
        cfg = bridge_settings.form_to_cfg(
            {**form, "translate_enabled": True, "translate_engine": "whisper"}, base
        )
        self.assertEqual(cfg["translate"], {"enabled": True, "engine": "whisper"})
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "config.json"
            bridge_settings.save_config_file(cfg, path)
            raw = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(raw["translate"], {"enabled": True, "engine": "whisper"})
            loaded = bridge_settings.cfg_to_form(raw)
            self.assertTrue(loaded["translate_enabled"])
            self.assertEqual(loaded["translate_engine"], "whisper")

    def test_translate_command_switches_turbo_model_and_adds_tr(self) -> None:
        import asr

        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            turbo = d / "ggml-large-v3-turbo-q5_0.bin"
            small = d / "ggml-small-q5_1.bin"
            turbo.write_bytes(b"x")
            small.write_bytes(b"x")
            cmd = (
                f'"D:/whisper/cuda/Release/whisper-cli.exe" -m "{turbo}" '
                '-l zh -nt -np -f {wav} --prompt "以下是普通话语音，请用简体中文转写。"'
            )
            argv, note = asr._resolve_translate_command(cmd)
            joined = " ".join(argv)
            self.assertIn("ggml-small-q5_1.bin", joined)
            self.assertIn("-tr", argv)
            self.assertNotIn("--prompt", argv)
            self.assertNotIn("以下是普通话语音", joined)
            self.assertIn("ggml-small-q5_1.bin", note)
            # 没有非 turbo 模型时给出明确提示。
            turbo.unlink()
            small.unlink()
            turbo.write_bytes(b"x")
            with self.assertRaises(asr.AsrError):
                asr._resolve_translate_command(cmd)

    def test_resident_server_translate_request(self) -> None:
        import asr

        with tempfile.TemporaryDirectory() as td:
            cli = Path(td) / "whisper-cli.exe"
            (Path(td) / "whisper-server.exe").write_bytes(b"x")
            cli.write_bytes(b"x")
            cfg = {
                "command": f'"{cli}" -m model.bin -l zh -f {{wav}} --prompt "中文提示"',
                "server": {"enabled": True, "idle_timeout_s": 60},
            }
            sig_a, argv_a, _lang, prompt_a, _idle = asr._build_server_plan(cfg, cfg["server"], False)
            sig_t, argv_t, _lang2, prompt_t, _idle2 = asr._build_server_plan(cfg, cfg["server"], True)
        self.assertEqual(prompt_t, "")
        self.assertIn("中文", prompt_a)
        self.assertNotEqual(sig_a, sig_t)
        self.assertEqual(argv_a, argv_t)

        srv = asr._ResidentServer(("sig",), ["whisper-server.exe"], "zh", "中文提示", 60, True)
        srv.port = 9
        captured: dict = {}

        class _Resp:
            def read(self) -> bytes:
                return b'{"text":"Order ready"}'

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def fake_urlopen(req, timeout=0):
            captured["body"] = req.data
            return _Resp()

        with mock.patch.object(asr, "_audio_ctx_for", return_value=256), mock.patch(
            "urllib.request.urlopen", fake_urlopen
        ):
            text = srv._post(b"wav", 5.0)
        body = captured["body"]
        self.assertEqual(text, "Order ready")
        self.assertIn(b'name="translate"', body)
        self.assertIn(b"\r\n\r\ntrue\r\n", body)
        self.assertNotIn(b'name="prompt"', body)

    def test_translate_module_target_detection_and_request(self) -> None:
        import translate

        self.assertEqual(translate.detect_target("今天天气怎么样"), "英文")
        self.assertEqual(translate.detect_target("hello world"), "简体中文")
        self.assertIn("英文", translate.build_prompt("你好"))
        self.assertIn("简体中文", translate.build_prompt("hello"))
        captured: dict = {}

        class _Resp:
            def read(self) -> bytes:
                return json.dumps(
                    {"choices": [{"message": {"content": '"The order is ready."'}}]}
                ).encode("utf-8")

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def fake_urlopen(req, timeout=0):
            captured["payload"] = json.loads(req.data.decode("utf-8"))
            return _Resp()

        with mock.patch("urllib.request.urlopen", fake_urlopen):
            out = translate.translate_text(
                "订单已准备好", {"api_key": "k", "model": "deepseek-chat"}, "工牌, 固件"
            )
        self.assertEqual(out, "The order is ready.")
        system = captured["payload"]["messages"][0]["content"]
        self.assertIn("英文", system)
        self.assertIn("工牌, 固件", system)
        self.assertEqual(captured["payload"]["messages"][1]["content"], "订单已准备好")

    def test_device_translate_toggle_and_ai_whisper_routing(self) -> None:
        import asyncio
        import voice_bridge

        cfg = copy.deepcopy(voice_bridge.DEFAULT_CONFIG)
        bridge = voice_bridge.Bridge(cfg)
        self.assertFalse(bridge.translate_on)
        bridge.on_ctrl(None, bytearray(b"TRANS:1"))
        self.assertTrue(bridge.translate_on)
        bridge.on_ctrl(None, bytearray(b"TRANS:0"))
        self.assertFalse(bridge.translate_on)

        # AI 翻译：仅输出译文，不回显原文。
        cfg_ai = copy.deepcopy(voice_bridge.DEFAULT_CONFIG)
        cfg_ai["translate"] = {"enabled": True, "engine": "ai"}
        b_ai = voice_bridge.Bridge(cfg_ai)
        delivered: list[str] = []
        sent: list[str] = []

        async def fake_notify(_text):
            return None

        async def fake_send(text):
            sent.append(text)

        b_ai.notify_ctrl = fake_notify
        b_ai.send_text = fake_send
        with mock.patch.object(
            voice_bridge.asr, "transcribe", return_value="采购单已经做好了"
        ), mock.patch.object(
            voice_bridge.translate, "translate_text", return_value="The purchase order is ready"
        ) as tr, mock.patch.object(
            voice_bridge.inject,
            "deliver_text",
            side_effect=lambda text, auto: (delivered.append(text) or "clipboard"),
        ):
            asyncio.run(b_ai.process(b"RIFF"))
        tr.assert_called_once()
        self.assertEqual(delivered, ["The purchase order is ready"])
        self.assertEqual(sent, ["The purchase order is ready"])

        # Whisper 离线翻译：ASR 直接以 translate=True 调用，跳过 AI 翻译与润色。
        cfg_wh = copy.deepcopy(voice_bridge.DEFAULT_CONFIG)
        cfg_wh["translate"] = {"enabled": True, "engine": "whisper"}
        cfg_wh["polish"] = {"enabled": True}
        b_wh = voice_bridge.Bridge(cfg_wh)
        delivered.clear()
        sent.clear()
        b_wh.notify_ctrl = fake_notify
        b_wh.send_text = fake_send
        with mock.patch.object(
            voice_bridge.asr, "transcribe", return_value="Order ready"
        ) as asr_tr, mock.patch.object(
            voice_bridge.translate, "translate_text"
        ) as tr_never, mock.patch.object(
            voice_bridge.polish, "polish_text"
        ) as polish_never, mock.patch.object(
            voice_bridge.inject,
            "deliver_text",
            side_effect=lambda text, auto: (delivered.append(text) or "clipboard"),
        ):
            asyncio.run(b_wh.process(b"RIFF"))
        tr_never.assert_not_called()
        polish_never.assert_not_called()
        self.assertEqual(asr_tr.call_args.args[2], True)
        self.assertEqual(delivered, ["Order ready"])
        self.assertEqual(sent, ["Order ready"])


class AsrPromptTest(unittest.TestCase):
    def test_legacy_english_prompt_is_replaced_for_resident_server(self) -> None:
        import asr

        with tempfile.TemporaryDirectory() as td:
            cli = Path(td) / "whisper-cli.exe"
            (Path(td) / "whisper-server.exe").write_bytes(b"x")
            cli.write_bytes(b"x")
            cfg = {
                "command": (
                    f'"{cli}" -m model.bin -l zh -nt -np -f {{wav}} '
                    '--prompt "The following is Mandarin Chinese speech, transcribed in Simplified Chinese."'
                ),
                "server": {"enabled": True, "idle_timeout_s": 60},
            }
            _sig, argv, language, prompt, _idle = asr._build_server_plan(cfg, cfg["server"])
        self.assertEqual(language, "zh")
        self.assertEqual(prompt, asr.DEFAULT_ZH_PROMPT)
        self.assertNotIn("--prompt", argv)
        self.assertIn("中文", prompt)

    def test_resident_server_post_sends_prompt_and_language(self) -> None:
        import asr

        srv = asr._ResidentServer(
            ("sig",), ["whisper-server.exe"], "zh", asr.DEFAULT_ZH_PROMPT, 60
        )
        srv.port = 9
        captured: dict = {}

        class _Resp:
            def read(self) -> bytes:
                return b'{"text":"\\u6d4b\\u8bd5"}'

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def fake_urlopen(req, timeout=0):
            captured["body"] = req.data
            return _Resp()

        with mock.patch.object(asr, "_audio_ctx_for", return_value=256), mock.patch(
            "urllib.request.urlopen", fake_urlopen
        ):
            text = srv._post(b"wav", 5.0)
        body = captured["body"]
        self.assertEqual(text, "测试")
        self.assertIn(b'name="language"', body)
        self.assertIn(b"\r\n\r\nzh\r\n", body)
        self.assertIn(b'name="prompt"', body)
        self.assertIn("以下是普通话语音".encode("utf-8"), body)


class AsrSettingsTest(unittest.TestCase):
    def test_server_fields_roundtrip_and_save(self) -> None:
        import settings as badge_settings
        import voice_bridge

        cfg = copy.deepcopy(voice_bridge.DEFAULT_CONFIG)
        cfg["asr"]["server"] = {"enabled": True, "idle_timeout_s": 60}
        form = badge_settings.cfg_to_form(cfg)
        self.assertTrue(form["server_enabled"])
        self.assertEqual(form["server_idle_timeout_s"], "60")

        form["engine"] = "command"
        form["command"] = 'whisper-cli -m model.bin -f {wav}'
        form["server_enabled"] = False
        form["server_idle_timeout_s"] = "45"
        updated = badge_settings.form_to_cfg(form, cfg)
        self.assertEqual(updated["asr"]["server"], {"enabled": False, "idle_timeout_s": 45})
        self.assertEqual(updated["asr"]["command"], 'whisper-cli -m model.bin -f {wav}')

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(
                json.dumps({"_说明": "keep", "asr": {"to_simplified": True}}),
                encoding="utf-8",
            )
            badge_settings.save_config_file(updated, path)
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(data["_说明"], "keep")
            self.assertEqual(data["asr"]["server"], {"enabled": False, "idle_timeout_s": 45})
            self.assertTrue(data["asr"]["to_simplified"])

        # 表单不含 server 字段时保留原配置（向后兼容旧调用方）
        legacy_form = {"engine": "command", "command": "x {wav}"}
        kept = badge_settings.form_to_cfg(legacy_form, cfg)
        self.assertEqual(kept["asr"]["server"], {"enabled": True, "idle_timeout_s": 60})

    def test_detect_local_asr_gpu_and_cpu(self) -> None:
        import asr
        import settings as badge_settings

        exe = ".exe" if sys.platform == "win32" else ""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            whisper = root / "whisper"
            for sub in ("cuda/Release", "bin/Release", "models"):
                (whisper / sub).mkdir(parents=True)
            for sub in ("cuda/Release", "bin/Release"):
                (whisper / sub / f"whisper-cli{exe}").write_bytes(b"stub")
                (whisper / sub / f"whisper-server{exe}").write_bytes(b"stub")
            (whisper / "models" / "ggml-large-v3-turbo-q5_0.bin").write_bytes(b"m")
            (whisper / "models" / "ggml-small-q5_1.bin").write_bytes(b"m")

            gpu = badge_settings.detect_local_asr(search_roots=[root], gpu_available=True)
            self.assertTrue(gpu["found"])
            self.assertEqual(gpu["variant"], "cuda")
            self.assertIn("ggml-large-v3-turbo-q5_0.bin", gpu["command"])
            self.assertIn("{wav}", gpu["command"])
            self.assertTrue(gpu["server_exe"].endswith(f"whisper-server{exe}"))
            self.assertIn("常驻服务", gpu["message"])
            argv = asr._command_argv(gpu["command"])
            self.assertEqual(Path(argv[0]), Path(gpu["cli"]))
            self.assertEqual(argv[argv.index("-m") + 1], gpu["model"])

            cpu = badge_settings.detect_local_asr(search_roots=[root], gpu_available=False)
            self.assertTrue(cpu["found"])
            self.assertEqual(cpu["variant"], "cpu")
            self.assertIn("ggml-small-q5_1.bin", cpu["command"])
            self.assertIn("-bs 1", cpu["command"])

            with mock.patch.object(badge_settings, "_candidate_tool_dirs", return_value=[]):
                missing = badge_settings.detect_local_asr(gpu_available=False)
            self.assertFalse(missing["found"])
            self.assertIn("未找到", missing["message"])

    def test_make_test_wav_and_find(self) -> None:
        import asr
        import settings as badge_settings

        wav = badge_settings.make_test_wav(0.2)
        self.assertEqual(wav[:4], b"RIFF")
        self.assertAlmostEqual(asr.wav_duration_s(wav), 0.2, places=2)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            wav_path = root / "whisper" / "test_tts.wav"
            wav_path.parent.mkdir(parents=True)
            wav_path.write_bytes(wav)
            self.assertEqual(badge_settings.find_test_wav([root]), wav_path)


class BadgeGuiSmokeTest(unittest.TestCase):
    def test_badge_tab_flow_offline(self) -> None:
        try:
            import tkinter as tk
        except ImportError:
            self.skipTest("tkinter 不可用")
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"图形显示不可用: {exc}")
        root.withdraw()
        try:
            import gui
        except Exception as exc:  # noqa: BLE001
            root.destroy()
            self.skipTest(f"gui 模块不可用: {exc}")
        with tempfile.TemporaryDirectory() as tmp:
            app = gui.App(root, Path(tmp) / "config.json")
            try:
                root.update()
                app.badge_file = Path(tmp) / "badge_cards.json"
                app.badge_state = badge_api.default_state()
                app.badge_is_new = False
                app._badge_load_settings_form()
                app._badge_refresh_list()
                app._badge_load_form(0)
                root.update()
                self.assertEqual(len(app.badge_state["cards"]), 4)
                self.assertEqual(app.badge_list.size(), 4)
                self.assertIn("[名片]", app.badge_list.get(0))
                self.assertIn("● 显示中", app.badge_list.get(0))
                self.assertIn("BEGIN:VCARD", app.badge_nfc_text.get("1.0", "end-1c"))
                self.assertIn("FN:你的名字", app.badge_nfc_text.get("1.0", "end-1c"))
                self.assertIn("ORG:部门", app.badge_nfc_text.get("1.0", "end-1c"))
                self.assertIn("TITLE:岗位", app.badge_nfc_text.get("1.0", "end-1c"))
                self.assertEqual(app.badge_nfc_type.cget("text"), "vCard 记录")
                self.assertEqual(app.badge_field_widgets["org"][1].cget("text"), "部门")
                self.assertEqual(app.badge_field_widgets["role"][1].cget("text"), "岗位")
                self.assertEqual(app.badge_field_widgets["url"][1].cget("text"), "网址")
                # 个人名片不显示网址与标题字段；显示大头照
                self.assertEqual(app.badge_field_widgets["url"][2].grid_info(), {})
                self.assertEqual(app.badge_title_entry.grid_info(), {})
                self.assertNotEqual(app.badge_field_widgets["image"][2].grid_info(), {})
                self.assertEqual(app.badge_contact_frame.grid_info(), {})

                # 修改字段 → NFC 预览实时更新并标记未保存
                app.var_badge_name.set("张三")
                app.var_badge_role.set("经理")
                root.update()
                nfc_text = app.badge_nfc_text.get("1.0", "end-1c")
                self.assertIn("FN:张三", nfc_text)
                self.assertIn("TITLE:经理", nfc_text)
                self.assertNotIn("EMAIL:", nfc_text)
                self.assertIn("预计", app.badge_nfc_size.cget("text"))
                self.assertIn("未保存", app.badge_form_state.cget("text"))

                # 离线保存到本地缓存
                app.badge_online = False
                app._badge_save_card()
                root.update()
                loaded = badge_api.load_local_state(app.badge_file)
                self.assertEqual(loaded["cards"][0]["title"], "个人名片")
                self.assertEqual(loaded["cards"][0]["name"], "张三")
                self.assertEqual(loaded["cards"][0]["role"], "经理")
                self.assertEqual(app.badge_state["cards"][0]["name"], "张三")
                self.assertIn("[名片] 个人名片", app.badge_list.get(0))

                # 联系方式卡片：自定义字段编辑与保存
                app.badge_edit_index = 1
                app._badge_load_form(1)
                root.update()
                self.assertEqual(len(app.badge_contact_rows), 2)
                self.assertNotEqual(app.badge_contact_frame.grid_info(), {})
                self.assertEqual(app.badge_field_widgets["name"][2].grid_info(), {})
                self.assertEqual(app.badge_contact_rows[0]["label_var"].get(), "电话")
                app.badge_contact_rows[1]["label_var"].set("微信")
                app.badge_contact_rows[1]["value_var"].set("wx_id")
                app._badge_contact_add_row("官网", "folotoy.com")
                root.update()
                contact_nfc = app.badge_nfc_text.get("1.0", "end-1c")
                self.assertIn("TEL:138 0000 0000", contact_nfc)
                self.assertIn("URL:folotoy.com", contact_nfc)
                self.assertIn("NOTE:微信: wx_id\r\n", contact_nfc)
                app._badge_save_card()
                root.update()
                loaded = badge_api.load_local_state(app.badge_file)
                self.assertEqual(loaded["cards"][1]["type"], badge_api.TYPE_CONTACT)
                self.assertEqual([f["label"] for f in loaded["cards"][1]["fields"]],
                                 ["电话", "微信", "官网"])
                self.assertEqual(loaded["cards"][1]["fields"][1]["value"], "wx_id")

                # 切换到 WiFi 卡片：类型相关控件与 NFC 内容
                app.badge_edit_index = 2
                app._badge_load_form(2)
                root.update()
                self.assertEqual(app.var_badge_wenc.get(), "WPA/WPA2")
                wifi_nfc = app.badge_nfc_text.get("1.0", "end-1c")
                self.assertEqual(wifi_nfc, "WIFI:T:WPA;S:MyHomeWiFi;P:12345678;;")
                self.assertEqual(app.badge_nfc_type.cget("text"), "Wi-Fi 记录")

                # 类型切到文本 → 文本内容参与 NFC 预览
                app.var_badge_type.set("文本")
                app.badge_text.delete("1.0", "end")
                app.badge_text.insert("1.0", "随身卡片盒")
                root.update()
                app._badge_on_text_modified()
                root.update()
                nfc_text = app.badge_nfc_text.get("1.0", "end-1c")
                self.assertEqual(nfc_text, "随身卡片盒")
                self.assertEqual(app.badge_nfc_type.cget("text"), "文本记录")

                # 新增卡片：空内容、删除/显示按钮禁用
                app._badge_new_card()
                root.update()
                self.assertTrue(app.badge_is_new)
                self.assertEqual(str(app.badge_del_btn.cget("state")), "disabled")
                self.assertEqual(str(app.badge_show_btn.cget("state")), "disabled")
                self.assertEqual(app.badge_nfc_size.cget("text"), "内容为空")

                # 离线设为显示
                app.badge_is_new = False
                app.badge_edit_index = 1
                app._badge_load_form(1)
                app._badge_select_card()
                root.update()
                self.assertEqual(app.badge_state["selected"], 1)
                loaded = badge_api.load_local_state(app.badge_file)
                self.assertEqual(loaded["selected"], 1)

                # 图片卡片：类型切换、槽位与 NFC 提示
                app.badge_edit_index = 0
                app._badge_load_form(0)
                app.var_badge_type.set("图片")
                root.update()
                self.assertEqual(str(app.badge_field_widgets["image"][2].grid_info().get("row")),
                                 str(app.badge_field_widgets["image"][0]))
                self.assertEqual(app.badge_nfc_size.cget("text"), "不支持 NFC")
                app.badge_image_slot = 5
                root.update()
                card = app._badge_current_form_card()
                self.assertEqual(badge_api.image_slot(card), 5)
                empty = badge_api.normalize_card(app._badge_current_form_card())
                self.assertEqual(empty["url"], "5")

                # 设置控件回填
                app.badge_state["timeout"] = 60
                app.badge_state["brightness"] = 50
                app.badge_state["show_date"] = False
                app.badge_state["time_mode"] = badge_api.TIME_MODE_12H
                app.badge_state["show_lunar"] = True
                app._badge_load_settings_form()
                self.assertEqual(app.var_badge_timeout.get(), "1 分钟")
                self.assertEqual(app.var_badge_brightness.get(), "50%")
                self.assertEqual(app._badge_selected_timeout(), 60)
                self.assertEqual(app._badge_selected_brightness(), 50)
                self.assertFalse(app.var_badge_show_date.get())
                self.assertEqual(app._badge_selected_time_mode(), badge_api.TIME_MODE_12H)
                self.assertTrue(app.var_badge_show_lunar.get())
                # 离线保存日期时间显示选项到本地
                app.badge_online = False
                app.var_badge_show_date.set(True)
                app.var_badge_time_mode.set("24 小时")
                app._badge_save_settings()
                root.update()
                saved = badge_api.load_local_state(app.badge_file)
                self.assertTrue(saved["show_date"])
                self.assertEqual(saved["time_mode"], badge_api.TIME_MODE_24H)
                self.assertEqual(saved["timeout"], 60)
                # 连接方式切换：默认蓝牙（地址框禁用），切到热点后启用地址框
                self.assertTrue(app._badge_use_ble())
                self.assertEqual(str(app.badge_url_entry.cget("state")), "disabled")
                app.var_badge_link_mode.set(gui.BADGE_LINK_HTTP)
                app._badge_on_link_changed()
                self.assertFalse(app._badge_use_ble())
                self.assertEqual(str(app.badge_url_entry.cget("state")), "normal")
                app.var_badge_link_mode.set(gui.BADGE_LINK_BLE)
                app._badge_on_link_changed()
                self.assertEqual(str(app.badge_url_entry.cget("state")), "disabled")

                # 主动连接按钮文案与窗口宽度自适应布局
                self.assertEqual(app.badge_connect_btn.cget("text"), "连接设备")
                app.var_badge_link_mode.set(gui.BADGE_LINK_HTTP)
                app._badge_on_link_changed()
                self.assertEqual(app.badge_connect_btn.cget("text"), "连接热点")
                app.var_badge_link_mode.set(gui.BADGE_LINK_BLE)
                app._badge_on_link_changed()
                self.assertEqual(app.badge_connect_btn.cget("text"), "连接设备")
                app._badge_relayout(700)
                root.update()
                self.assertEqual(int(app._badge_left.grid_info()["column"]), 0)
                self.assertEqual(int(app._badge_edit.grid_info()["row"]), 1)
                self.assertEqual(int(app._badge_edit.grid_info()["column"]), 0)
                self.assertEqual(int(app._badge_nfc.grid_info()["row"]), 2)
                app._badge_relayout(1200)
                root.update()
                self.assertEqual(int(app._badge_edit.grid_info()["column"]), 1)
                self.assertEqual(int(app._badge_nfc.grid_info()["column"]), 2)

                # 设备绑定：单台自动记住、多台弹窗选择、已绑定在线直连、取消保持
                app._badge_set_device_address("")
                root.update()
                self.assertEqual(app._badge_bound_address(), "")
                self.assertIn("未绑定", app.badge_bind_label.cget("text"))
                self.assertEqual(str(app.badge_unbind_btn.cget("state")), "disabled")
                dev_a = {"address": "AA:BB:CC:DD:EE:01",
                         "name": "FoloPassport-Mic", "rssi": -60}
                dev_b = {"address": "AA:BB:CC:DD:EE:02",
                         "name": "FoloPassport-Mic", "rssi": -40}
                dev_c = {"address": "AA:BB:CC:DD:EE:03",
                         "name": "FoloPassport-Mic", "rssi": -50}
                self.assertEqual(app._badge_pick_device([dev_a]), "AA:BB:CC:DD:EE:01")
                self.assertEqual(app._badge_bound_address(), "AA:BB:CC:DD:EE:01")
                self.assertIn("AA:BB:CC:DD:EE:01", app.badge_bind_label.cget("text"))
                self.assertEqual(str(app.badge_unbind_btn.cget("state")), "normal")
                saved_cfg = json.loads(app.config_path.read_text(encoding="utf-8"))
                self.assertEqual(saved_cfg.get("device_address"), "AA:BB:CC:DD:EE:01")
                with mock.patch.object(app, "_badge_choose_device_dialog",
                                       side_effect=AssertionError("不应弹窗")):
                    self.assertEqual(app._badge_pick_device([dev_b, dev_a]),
                                     "AA:BB:CC:DD:EE:01")
                # 多台设备且绑定设备不在线 → 弹窗选择并更新绑定
                with mock.patch.object(app, "_badge_choose_device_dialog",
                                       return_value="AA:BB:CC:DD:EE:02") as dlg:
                    self.assertEqual(app._badge_pick_device([dev_b, dev_c]),
                                     "AA:BB:CC:DD:EE:02")
                    dlg.assert_called_once()
                self.assertEqual(app._badge_bound_address(), "AA:BB:CC:DD:EE:02")
                # 取消选择保持原绑定
                with mock.patch.object(app, "_badge_choose_device_dialog",
                                       return_value=None):
                    self.assertIsNone(app._badge_pick_device([dev_a, dev_c]))
                self.assertEqual(app._badge_bound_address(), "AA:BB:CC:DD:EE:02")
                app._badge_unbind_device()
                root.update()
                self.assertEqual(app._badge_bound_address(), "")
                self.assertIn("未绑定", app.badge_bind_label.cget("text"))
                self.assertEqual(str(app.badge_unbind_btn.cget("state")), "disabled")

                # 开始语音聆听前自动释放工牌蓝牙连接，避免与语音蓝牙互抢
                calls: list[str] = []

                class FakeLink:
                    connected = True

                    def disconnect(self) -> None:
                        calls.append("disconnect")
                        self.connected = False

                class FakeRunner:
                    running = False

                    def start(self, _cfg) -> None:
                        calls.append("start")

                def sync_async(work, on_done) -> None:
                    work()
                    on_done(None, None)

                app.badge_link = FakeLink()
                app.runner = FakeRunner()
                with mock.patch.object(app, "_badge_run_async", side_effect=sync_async):
                    app._start_listen()
                self.assertEqual(calls, ["disconnect", "start"])
                self.assertFalse(app._listen_pending)
                # 工牌蓝牙未连接时直接启动监听，不执行断开
                calls.clear()
                app.badge_link.connected = False
                with mock.patch.object(app, "_badge_run_async", side_effect=sync_async):
                    app._start_listen()
                self.assertEqual(calls, ["start"])
            finally:
                try:
                    root.destroy()
                except Exception:  # noqa: BLE001
                    pass


class AsrAssetManagerTest(unittest.TestCase):
    """识别引擎的模型/CUDA 资产下载、校验、解压与复用（独立单元测试）。"""

    def _serve_payload(self, payload: bytes, support_range: bool = True):
        hits: list = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                rng = self.headers.get("Range")
                hits.append(rng)
                start = 0
                if rng and support_range and rng.startswith("bytes="):
                    try:
                        start = int(rng.split("=", 1)[1].split("-", 1)[0])
                    except ValueError:
                        start = 0
                    if start >= len(payload):
                        self.send_response(416)
                        self.end_headers()
                        return
                    body = payload[start:]
                    self.send_response(206)
                    self.send_header(
                        "Content-Range", f"bytes {start}-{len(payload) - 1}/{len(payload)}"
                    )
                else:
                    body = payload
                    self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        url = f"http://127.0.0.1:{server.server_address[1]}/file.bin"
        return server, url, hits

    def test_catalog_metadata(self) -> None:
        import asr_assets

        self.assertEqual(len(asr_assets.MODELS), 2)
        for entry in asr_assets.MODELS:
            self.assertEqual(len(entry["sha256"]), 64)
            self.assertGreater(entry["size"], 100 * 1024 * 1024)
            self.assertTrue(entry["sources"])
            self.assertTrue(all(src.startswith("https://") for src in entry["sources"]))
        cuda = asr_assets.CUDA_COMPONENT
        self.assertEqual(len(cuda["sha256"]), 64)
        self.assertTrue(cuda["urls"][0].startswith("https://github.com/"))
        self.assertIn("cuda-12.4.0-x64.zip", cuda["filename"])
        self.assertEqual(asr_assets.model_entry("ggml-small-q5_1.bin")["id"], "small-q5_1")
        self.assertIn("MB", asr_assets.format_size(190085487))

    def test_download_resume_verify_and_errors(self) -> None:
        import asr_manager

        payload = bytes(range(256)) * 20
        digest = hashlib.sha256(payload).hexdigest()
        server, url, hits = self._serve_payload(payload)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                dest = Path(tmp) / "models" / "demo.bin"
                dest.parent.mkdir(parents=True)
                part = dest.with_name(dest.name + ".part")
                part.write_bytes(payload[:1000])
                events: list = []
                result = asr_manager.download_file(
                    [url], dest, digest, len(payload),
                    progress=lambda d, t, st: events.append((st, d, t)),
                    retry_delay=0,
                )
                self.assertEqual(dest.read_bytes(), payload)
                self.assertEqual(hits[0], "bytes=1000-")
                self.assertEqual(result["sha256"], digest)
                self.assertFalse(part.exists())
                stages = {stage for stage, _d, _t in events}
                self.assertIn("download", stages)
                self.assertIn("verify", stages)

                # SHA-256 不匹配：报错并清理 .part
                dest2 = Path(tmp) / "bad.bin"
                with self.assertRaises(asr_manager.AsrManagerError):
                    asr_manager.download_file([url], dest2, "0" * 64, len(payload), retry_delay=0)
                self.assertFalse(dest2.exists())
                self.assertFalse(dest2.with_name(dest2.name + ".part").exists())

                # 用户取消：保留 .part 以便断点续传
                dest3 = Path(tmp) / "cancel.bin"
                part3 = dest3.with_name(dest3.name + ".part")
                part3.write_bytes(payload[:10])
                cancel = threading.Event()
                cancel.set()
                with self.assertRaises(asr_manager.DownloadCancelled):
                    asr_manager.download_file(
                        [url], dest3, digest, len(payload),
                        cancel_event=cancel, retry_delay=0,
                    )
                self.assertEqual(part3.read_bytes(), payload[:10])
        finally:
            server.shutdown()
            server.server_close()

        # 服务端不支持 Range：自动从头下载
        server2, url2, hits2 = self._serve_payload(payload, support_range=False)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                dest = Path(tmp) / "restart.bin"
                part = dest.with_name(dest.name + ".part")
                part.write_bytes(payload[:1000])
                asr_manager.download_file([url2], dest, digest, len(payload), retry_delay=0)
                self.assertEqual(dest.read_bytes(), payload)
                self.assertEqual(hits2[0], "bytes=1000-")
        finally:
            server2.shutdown()
            server2.server_close()

    def test_cuda_zip_extract_and_local_install(self) -> None:
        import asr_manager

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            zip_path = root / "cuda-pack.zip"
            base = "whisper-bin-win-cuda-12.4.0-x64/"
            with zipfile.ZipFile(zip_path, "w") as zf:
                zf.writestr(base + "whisper-cli.exe", b"cli")
                zf.writestr(base + "whisper-server.exe", b"srv")
                zf.writestr(base + "ggml-cuda.dll", b"cuda")
                zf.writestr(base + "README.md", b"doc")
                zf.writestr("other/evil.txt", b"skip")
            extracted = asr_manager.extract_cuda_zip(zip_path, root / "raw" / "cuda" / "Release")
            target = root / "raw" / "cuda" / "Release"
            self.assertTrue((target / "whisper-cli.exe").is_file())
            self.assertTrue((target / "ggml-cuda.dll").is_file())
            self.assertFalse((root / "other" / "evil.txt").exists())
            self.assertEqual(
                set(extracted),
                {"whisper-cli.exe", "whisper-server.exe", "ggml-cuda.dll", "README.md"},
            )

            # 用自定义组件条目验证本地 ZIP 安装流程与状态
            data = zip_path.read_bytes()
            component = {
                "id": "cuda-test",
                "version": "test-version",
                "release": "test",
                "filename": "cuda-pack.zip",
                "size": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
                "urls": [],
            }
            wd = root / "engine"
            result = asr_manager.install_cuda(wd, local_zip=zip_path, component=component)
            self.assertTrue((wd / "cuda" / "Release" / "whisper-cli.exe").is_file())
            self.assertTrue((wd / "cuda" / "component.json").is_file())
            status = asr_manager.cuda_status(wd)
            self.assertTrue(status["installed"])
            self.assertEqual(status["version"], "test-version")
            self.assertEqual(Path(result["cli"]), wd / "cuda" / "Release" / "whisper-cli.exe")

            bad = dict(component, size=len(data) + 1)
            with self.assertRaises(asr_manager.AsrManagerError):
                asr_manager.install_cuda(root / "engine2", local_zip=zip_path, component=bad)
            bad_sha = dict(component, sha256="0" * 64)
            with self.assertRaises(asr_manager.AsrManagerError):
                asr_manager.install_cuda(root / "engine3", local_zip=zip_path, component=bad_sha)

    def test_model_status_select_import_delete(self) -> None:
        import asr_manager

        exe = ".exe" if sys.platform == "win32" else ""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            wd = root / "ASR"
            for sub in ("bin/Release", "cuda/Release", "models"):
                (wd / sub).mkdir(parents=True)
            for sub in ("bin/Release", "cuda/Release"):
                (wd / sub / f"whisper-cli{exe}").write_bytes(b"stub")
                (wd / sub / f"whisper-server{exe}").write_bytes(b"stub")
            model = wd / "models" / "ggml-small-q5_1.bin"
            model.write_bytes(b"fake-model")
            statuses = asr_manager.model_statuses(wd, include_system_dirs=False)
            small = next(x for x in statuses if x["id"] == "small-q5_1")
            large = next(x for x in statuses if x["id"] == "large-v3-turbo-q5_0")
            self.assertTrue(small["installed"])
            self.assertTrue(small["in_engine_dir"])
            self.assertFalse(small["size_ok"])
            self.assertFalse(large["installed"])

            gpu = asr_manager.select_command(wd, model, prefer_gpu=True, gpu_available=True)
            self.assertEqual(gpu["variant"], "cuda")
            self.assertIn("cuda", gpu["command"])
            cpu = asr_manager.select_command(wd, model, prefer_gpu=False, gpu_available=False)
            self.assertEqual(cpu["variant"], "cpu")
            self.assertIn("-bs 1", cpu["command"])
            self.assertEqual(Path(asr_manager.active_model_path(cpu["command"])), model)

            src = root / "incoming" / "ggml-extra.bin"
            src.parent.mkdir()
            src.write_bytes(b"abc" * 100)
            out = asr_manager.import_model(src, wd)
            self.assertTrue(Path(out["path"]).is_file())
            self.assertFalse(out["skipped"])
            again = asr_manager.import_model(src, wd)
            self.assertTrue(again["skipped"])
            self.assertTrue(asr_manager.delete_model(wd, out["path"]))

            outside = root / "shared.bin"
            outside.write_bytes(b"z")
            with self.assertRaises(asr_manager.AsrManagerError):
                asr_manager.delete_model(wd, outside)
            self.assertTrue(outside.is_file())

    def test_detect_installer_default_dir(self) -> None:
        import asr_assets
        import settings as badge_settings

        exe = ".exe" if sys.platform == "win32" else ""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            inst = root / "FoloPassport" / "ASR"
            (inst / "bin" / "Release").mkdir(parents=True)
            (inst / "models").mkdir(parents=True)
            (inst / "bin" / "Release" / f"whisper-cli{exe}").write_bytes(b"stub")
            (inst / "bin" / "Release" / f"whisper-server{exe}").write_bytes(b"stub")
            (inst / "models" / "ggml-small-q5_1.bin").write_bytes(b"m")
            empty = root / "empty"
            empty.mkdir()
            with mock.patch.dict(os.environ, {"LOCALAPPDATA": str(root)}, clear=False), \
                    mock.patch.object(asr_assets, "registry_install_dirs", return_value=[]), \
                    mock.patch.dict(os.environ, {"WHISPER_DIR": ""}, clear=False):
                result = badge_settings.detect_local_asr(
                    search_roots=[empty], gpu_available=False
                )
            self.assertTrue(result["found"])
            self.assertEqual(Path(result["whisper_dir"]), inst)
            self.assertEqual(result["variant"], "cpu")
            self.assertIn("ggml-small-q5_1.bin", result["command"])


class AsrAssetsGuiSmokeTest(unittest.TestCase):
    def test_settings_assets_card(self) -> None:
        try:
            import tkinter as tk
        except ImportError:
            self.skipTest("tkinter 不可用")
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"图形显示不可用: {exc}")
        root.withdraw()
        try:
            import gui
            import asr_assets
        except Exception as exc:  # noqa: BLE001
            root.destroy()
            self.skipTest(f"gui 模块不可用: {exc}")
        try:
            with tempfile.TemporaryDirectory() as tmp:
                app = gui.App(root, Path(tmp) / "config.json")
                root.update()
                self.assertIn("small-q5_1", app.asr_model_rows)
                self.assertIn("large-v3-turbo-q5_0", app.asr_model_rows)
                self.assertTrue(hasattr(app, "asr_cuda_btn"))
                self.assertTrue(hasattr(app, "asr_asset_progress"))
                statuses = []
                for entry in asr_assets.MODELS:
                    item = dict(entry)
                    item.update({
                        "installed": False, "path": "", "size_ok": False,
                        "in_engine_dir": False, "active": False,
                    })
                    statuses.append(item)
                cuda_info = {
                    "installed": False, "dir": "", "cli": "", "version": "",
                    "title": asr_assets.CUDA_COMPONENT["title"],
                    "size": asr_assets.CUDA_COMPONENT["size"],
                    "note": asr_assets.CUDA_COMPONENT["note"],
                }
                with mock.patch.object(app, "_asr_whisper_dir", return_value=Path(tmp) / "ASR"), \
                        mock.patch.object(gui.asr_manager, "model_statuses", return_value=statuses), \
                        mock.patch.object(gui.asr_manager, "cuda_status", return_value=cuda_info), \
                        mock.patch.object(gui.asr_manager, "engine_installed", return_value=False):
                    app._asr_refresh_assets_ui()
                    root.update()
                    self.assertIn("未安装", app.asr_model_rows["small-q5_1"]["status"].cget("text"))
                    self.assertEqual(
                        str(app.asr_model_rows["small-q5_1"]["download"].cget("state")), "normal"
                    )
                    self.assertIn("未安装", app.asr_cuda_status.cget("text"))

                    app.asr_asset_busy = True
                    app._on_asr_asset_progress({
                        "type": "asr_asset_progress", "done": 50, "total": 100, "stage": "download",
                    })
                    self.assertAlmostEqual(
                        float(app.asr_asset_progress.cget("value")), 50.0, places=1
                    )
                    app._on_asr_asset_done({
                        "type": "asr_asset_done", "ok": False, "cancelled": True,
                        "kind": "model", "payload": {"model_id": "small-q5_1"}, "message": "已取消",
                    })
                    self.assertFalse(app.asr_asset_busy)
                    self.assertIn("已取消", app.asr_asset_hint.cget("text"))
        finally:
            try:
                root.destroy()
            except Exception:  # noqa: BLE001
                pass


if __name__ == "__main__":
    unittest.main(verbosity=2)
