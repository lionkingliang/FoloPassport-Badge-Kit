#!/usr/bin/env python3
"""随身工牌电脑端：卡片模型、NFC 写卡内容生成、设备热点 HTTP 接口与本地 JSON 存取。

纯标准库实现，不依赖 tkinter，可单独单元测试。
字段容量、NFC 写卡内容与 NDEF 容量估算规则与固件 main/badge_model.c、
手机网页 assets/web/badge_editor.html 保持一致。
"""

from __future__ import annotations

import base64
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

BADGE_MAX_CARDS = 12
NTAG213_NDEF_CAPACITY = 137
BADGE_IMAGE_SIZE = 176
BADGE_IMAGE_SLOTS = 32
BADGE_IMAGE_SLOT_BYTES = BADGE_IMAGE_SIZE * BADGE_IMAGE_SIZE * 2
BADGE_AVATAR_SIZE_W = 96
BADGE_AVATAR_SIZE_H = 128
BADGE_AVATAR_BYTES = BADGE_AVATAR_SIZE_W * BADGE_AVATAR_SIZE_H * 2
# 设备工牌主界面的屏幕渐变与媒体圆角（与固件 main/app_ui.c 保持一致）。
# 上传时把圆角外的像素烘成屏幕背景渐变色，设备端无需 LVGL 圆角裁剪图层（避免大块内存分配）。
BADGE_SCREEN_W = 240
BADGE_SCREEN_H = 320
BADGE_BG_TOP = 0x101826
BADGE_BG_BOT = 0x061815
BADGE_IMAGE_X, BADGE_IMAGE_Y, BADGE_IMAGE_RADIUS = 32, 96, 22
BADGE_AVATAR_X, BADGE_AVATAR_Y, BADGE_AVATAR_RADIUS = 16, 118, 16
CONTACT_MAX_FIELDS = 6
CONTACT_LABEL_MAX = 24
CONTACT_VALUE_MAX = 64

# 字段最大字节数（不含结尾 NUL），与固件字段缓冲区一致。
FIELD_LIMITS = {
    "title": 36,
    "name": 36,
    "org": 60,
    "role": 32,
    "tel": 32,
    "email": 48,
    "url": 96,
    "ssid": 32,
    "pass": 64,
    "text": 160,
}
FIELD_ORDER = ("title", "name", "org", "role", "tel", "email", "url", "ssid", "pass", "text")
MULTILINE_FIELDS = ("text",)

TYPE_NAMES = ["名片", "网址", "电话", "WiFi", "文本", "图片", "联系方式"]
TYPE_CARD, TYPE_URL, TYPE_TEL, TYPE_WIFI, TYPE_TEXT, TYPE_IMAGE, TYPE_CONTACT = range(7)
# 界面中类型下拉的展示顺序：个人名片、联系方式、图片、网址、电话、WiFi、文本。
TYPE_DISPLAY_ORDER = [TYPE_CARD, TYPE_CONTACT, TYPE_IMAGE, TYPE_URL, TYPE_TEL, TYPE_WIFI, TYPE_TEXT]
DEFAULT_TITLES = {
    TYPE_CARD: "个人名片",
    TYPE_CONTACT: "联系方式",
    TYPE_URL: "网址",
    TYPE_TEL: "电话",
    TYPE_WIFI: "WiFi",
    TYPE_TEXT: "文本",
    TYPE_IMAGE: "图片",
}
WIFI_ENC_NAMES = ["WPA/WPA2", "WEP", "无密码"]

NFC_TYPE_NAMES = ["vCard 记录", "URL 记录", "电话 URI 记录", "Wi-Fi 记录", "文本记录", "图片", "vCard 记录"]
NFC_HINTS = [
    "在 NFC 写卡工具选择「vCard / 联系人」或「文本」记录，粘贴整段内容。",
    "在 NFC 写卡工具选择「URL / 网址」记录，粘贴网址。",
    "在 NFC 写卡工具选择「电话 / URI」记录，粘贴 tel: 开头的内容。",
    "在 NFC 写卡工具选择「Wi-Fi」记录，按下面字段填入网络名称、密码与加密方式。",
    "在 NFC 写卡工具选择「文本」记录，粘贴内容。",
    "图片卡片不能写入 NFC 标签，轻碰设备即可查看图片。",
    "在 NFC 写卡工具选择「vCard / 联系人」或「文本」记录，粘贴整段内容。",
]

TIMEOUT_OPTIONS = [15, 30, 60, 120, 300, 0]
TIMEOUT_LABELS = {
    15: "15 秒",
    30: "30 秒",
    60: "1 分钟",
    120: "2 分钟",
    300: "5 分钟",
    0: "永不熄屏",
}
BRIGHTNESS_OPTIONS = [10, 20, 30, 40, 50, 60, 70, 80, 90, 100]
DEFAULT_TIMEOUT = 30
DEFAULT_BRIGHTNESS = 80
DEFAULT_DEVICE_URL = "http://192.168.4.1"

# 工牌左上角日期时间显示选项
TIME_MODE_OFF = 0
TIME_MODE_24H = 1
TIME_MODE_12H = 2
TIME_MODE_OPTIONS = [TIME_MODE_OFF, TIME_MODE_24H, TIME_MODE_12H]
TIME_MODE_LABELS = {TIME_MODE_OFF: "关闭", TIME_MODE_24H: "24 小时", TIME_MODE_12H: "12 小时"}
DEFAULT_SHOW_DATE = True
DEFAULT_TIME_MODE = TIME_MODE_24H
DEFAULT_SHOW_LUNAR = True


class BadgeApiError(Exception):
    """与设备热点通信失败或设备返回错误时的异常。"""


# ---------- 字段与卡片模型 ----------

def _clip(value, limit: int, allow_newline: bool = False) -> str:
    text = "" if value is None else str(value)
    out: list[str] = []
    used = 0
    for ch in text:
        if ch == "\r":
            continue
        if ch == "\n":
            if allow_newline:
                if used + 1 > limit:
                    break
                out.append(ch)
                used += 1
            elif out and out[-1] != " " and used + 1 <= limit:
                out.append(" ")
                used += 1
            continue
        if ch == "\t":
            if out and out[-1] != " " and used + 1 <= limit:
                out.append(" ")
                used += 1
            continue
        code = ord(ch)
        if code < 0x20 or code == 0x7F:
            continue
        size = len(ch.encode("utf-8"))
        if used + size > limit:
            break
        out.append(ch)
        used += size
    return "".join(out)


def clip_field(value, field: str) -> str:
    """按固件 badge_copy_field 规则截断字段：按 UTF-8 字节保留完整字符。"""
    limit = FIELD_LIMITS.get(field, 160)
    allow_newline = field in MULTILINE_FIELDS
    return _clip(value, limit, allow_newline)


def _slot_from_value(value) -> int:
    raw = str(value or "").strip()
    if not raw.isdigit():
        return -1
    slot = int(raw)
    return slot if 0 <= slot < BADGE_IMAGE_SLOTS else -1


def normalize_contact_fields(raw_fields) -> list[dict]:
    """把联系方式卡片的自定义字段归一化为 [{label, value}]（最多 6 项）。"""
    result: list[dict] = []
    if not isinstance(raw_fields, (list, tuple)):
        return result
    for item in raw_fields:
        if len(result) >= CONTACT_MAX_FIELDS:
            break
        if isinstance(item, dict):
            label = item.get("label", item.get("name", ""))
            value = item.get("value", "")
        elif isinstance(item, (list, tuple)) and len(item) >= 2:
            label, value = item[0], item[1]
        else:
            continue
        label = _clip(label, CONTACT_LABEL_MAX, False)
        value = _clip(value, CONTACT_VALUE_MAX, False)
        if not value:
            continue
        if not label:
            label = "字段"
        result.append({"label": label, "value": value})
    return result


def normalize_card(card, fill_title: bool = True) -> dict:
    """把任意来源的卡片数据归一化为与设备一致的字段集合。"""
    src = card if isinstance(card, dict) else {}
    try:
        card_type = int(src.get("type", 0))
    except (TypeError, ValueError):
        card_type = 0
    if not 0 <= card_type < len(TYPE_NAMES):
        card_type = TYPE_CARD
    try:
        wenc = int(src.get("wenc", 0))
    except (TypeError, ValueError):
        wenc = 0
    if not 0 <= wenc < len(WIFI_ENC_NAMES):
        wenc = 0
    out = {"type": card_type, "wenc": wenc}
    for field in FIELD_ORDER:
        out[field] = clip_field(src.get(field, ""), field)
    out["fields"] = []
    if card_type == TYPE_CONTACT:
        out["fields"] = normalize_contact_fields(src.get("fields", src.get("contact")))
    if fill_title and not out["title"]:
        out["title"] = DEFAULT_TITLES.get(card_type, TYPE_NAMES[card_type])
    if card_type == TYPE_IMAGE:
        slot = _slot_from_value(out["url"])
        out["url"] = str(slot) if slot >= 0 else ""
    elif card_type == TYPE_CARD:
        slot = _slot_from_value(out["url"])
        out["url"] = str(slot) if slot >= 0 else ""
    return out


def empty_card(card_type: int = TYPE_CARD) -> dict:
    return normalize_card({"type": card_type, "title": ""})


def default_cards() -> list[dict]:
    """与固件 badge_store_set_defaults 一致的默认 4 张卡片。"""
    return [
        normalize_card({
            "type": TYPE_CARD, "title": "个人名片", "name": "你的名字",
            "org": "部门", "role": "岗位", "url": "",
        }),
        normalize_card({
            "type": TYPE_CONTACT, "title": "联系方式",
            "fields": [
                {"label": "电话", "value": "138 0000 0000"},
                {"label": "邮箱", "value": "name@example.com"},
            ],
        }),
        normalize_card({
            "type": TYPE_WIFI, "title": "家中 WiFi",
            "ssid": "MyHomeWiFi", "pass": "12345678", "wenc": 0,
        }),
        normalize_card({
            "type": TYPE_TEXT, "title": "备注", "text": "轻碰设备背面可读取这张卡片。",
        }),
    ]


def default_state() -> dict:
    return {
        "selected": 0,
        "timeout": DEFAULT_TIMEOUT,
        "brightness": DEFAULT_BRIGHTNESS,
        "show_date": DEFAULT_SHOW_DATE,
        "time_mode": DEFAULT_TIME_MODE,
        "show_lunar": DEFAULT_SHOW_LUNAR,
        "cards": default_cards(),
    }


def _state_bool(value, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, str):
        low = value.strip().lower()
        if low in ("0", "false", "off", "no", ""):
            return False
        if low in ("1", "true", "on", "yes"):
            return True
        return default
    return bool(value)


def _normalize_brightness(value) -> int:
    try:
        pct = int(value)
    except (TypeError, ValueError):
        pct = DEFAULT_BRIGHTNESS
    pct = min(100, max(10, int(round(pct / 10.0)) * 10))
    return pct


def normalize_state(state) -> dict:
    """归一化状态：卡片数组 + selected + timeout + brightness。"""
    src = state if isinstance(state, dict) else {}
    raw_cards = src.get("cards") if isinstance(src.get("cards"), list) else []
    cards = [normalize_card(c) for c in raw_cards[:BADGE_MAX_CARDS]]
    if not cards:
        cards = default_cards()
    try:
        selected = int(src.get("selected", 0))
    except (TypeError, ValueError):
        selected = 0
    selected = max(0, min(selected, len(cards) - 1))
    try:
        timeout = int(src.get("timeout", DEFAULT_TIMEOUT))
    except (TypeError, ValueError):
        timeout = DEFAULT_TIMEOUT
    if timeout not in TIMEOUT_OPTIONS:
        timeout = DEFAULT_TIMEOUT
    brightness = _normalize_brightness(src.get("brightness", DEFAULT_BRIGHTNESS))
    show_date = _state_bool(src.get("show_date"), DEFAULT_SHOW_DATE)
    show_lunar = _state_bool(src.get("show_lunar"), DEFAULT_SHOW_LUNAR)
    try:
        time_mode = int(src.get("time_mode", DEFAULT_TIME_MODE))
    except (TypeError, ValueError):
        time_mode = DEFAULT_TIME_MODE
    if time_mode not in TIME_MODE_OPTIONS:
        time_mode = DEFAULT_TIME_MODE
    return {
        "selected": selected,
        "timeout": timeout,
        "brightness": brightness,
        "show_date": show_date,
        "time_mode": time_mode,
        "show_lunar": show_lunar,
        "cards": cards,
    }


# ---------- 图片卡片 ----------

def image_slot(card) -> int:
    """读取图片卡片槽位（存在 url 字段，0..31）；无效返回 -1。"""
    if not isinstance(card, dict):
        return -1
    try:
        card_type = int(card.get("type", 0))
    except (TypeError, ValueError):
        return -1
    if card_type != TYPE_IMAGE:
        return -1
    return _slot_from_value(card.get("url", ""))


def avatar_slot(card) -> int:
    """读取个人名片大头照槽位（存在 url 字段，0..31）；无效返回 -1。"""
    if not isinstance(card, dict):
        return -1
    try:
        card_type = int(card.get("type", 0))
    except (TypeError, ValueError):
        return -1
    if card_type != TYPE_CARD:
        return -1
    return _slot_from_value(card.get("url", ""))


def fit_image_rect(img, width: int, height: int, zoom: float = 1.0,
                   center: tuple[float, float] = (0.5, 0.5)):
    """按“铺满 + 可缩放/可平移”规则把图片裁剪为 width×height。"""
    from PIL import Image

    if img.mode != "RGB":
        img = img.convert("RGB")
    w, h = img.size
    if w <= 0 or h <= 0 or width <= 0 or height <= 0:
        raise ValueError("图片尺寸无效")
    base_scale = max(width / w, height / h)
    scale = base_scale * max(1.0, float(zoom))
    crop_w = width / scale
    crop_h = height / scale
    range_x = max(0.0, w - crop_w)
    range_y = max(0.0, h - crop_h)
    cx = min(1.0, max(0.0, float(center[0])))
    cy = min(1.0, max(0.0, float(center[1])))
    left_f = cx * range_x
    top_f = cy * range_y
    left = max(0, min(w - 1, int(round(left_f))))
    top = max(0, min(h - 1, int(round(top_f))))
    right = min(w, max(left + 1, int(round(left_f + crop_w))))
    bottom = min(h, max(top + 1, int(round(top_f + crop_h))))
    return img.crop((left, top, right, bottom)).resize(
        (width, height), Image.Resampling.LANCZOS)


def fit_image(img, size: int = BADGE_IMAGE_SIZE, zoom: float = 1.0,
              center: tuple[float, float] = (0.5, 0.5)):
    """按“铺满 + 可缩放/可平移”的规则把图片裁剪为 size×size。"""
    return fit_image_rect(img, size, size, zoom, center)


def image_to_rgb565_rect(img, width: int, height: int) -> bytes:
    """把 PIL 图片转换为 width×height 的 RGB565 小端字节流。"""
    if img.mode != "RGB":
        img = img.convert("RGB")
    if img.size != (width, height):
        img = img.resize((width, height))
    pixels = img.load()
    out = bytearray(width * height * 2)
    i = 0
    for y in range(height):
        for x in range(width):
            r, g, b = pixels[x, y]
            value = ((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3)
            out[i] = value & 0xFF
            out[i + 1] = (value >> 8) & 0xFF
            i += 2
    return bytes(out)


def badge_bg_rgb_at_y(y: int) -> tuple[int, int, int]:
    """设备工牌主界面背景垂直渐变在屏幕行 y 处的 RGB 值。"""
    t = min(1.0, max(0.0, float(y) / float(BADGE_SCREEN_H - 1)))
    out = []
    for shift in (16, 8, 0):
        top = (BADGE_BG_TOP >> shift) & 0xFF
        bot = (BADGE_BG_BOT >> shift) & 0xFF
        out.append(int(round(top + (bot - top) * t)))
    return (out[0], out[1], out[2])


def bake_round_corners(img, radius: int, abs_x: int, abs_y: int):
    """把圆角矩形外的像素替换成设备屏幕背景渐变色（烘进 RGB565 图片像素）。

    abs_x/abs_y 为图片在设备 240×320 屏幕上的左上角坐标，用于取对应行的渐变背景色。
    """
    from PIL import Image

    if img.mode != "RGB":
        img = img.convert("RGB")
    w, h = img.size
    r = max(0, min(int(radius), w // 2, h // 2))
    if r <= 0:
        return img
    out = img.copy()
    px = out.load()
    r2 = r * r
    corners = (
        (0, 0, r, r),
        (w - r, 0, w - r, r),
        (0, h - r, r, h - r),
        (w - r, h - r, w - r, h - r),
    )
    for x0, y0, cx, cy in corners:
        for y in range(y0, y0 + r):
            bg = badge_bg_rgb_at_y(abs_y + y)
            for x in range(x0, x0 + r):
                dx = x + 0.5 - cx
                dy = y + 0.5 - cy
                if dx * dx + dy * dy > r2:
                    px[x, y] = bg
    return out


def image_to_rgb565(img, size: int = BADGE_IMAGE_SIZE) -> bytes:
    """把已裁剪为 size×size 的 PIL 图片转换为 RGB565 小端字节流（默认烘入设备圆角）。"""
    if size == BADGE_IMAGE_SIZE:
        img = bake_round_corners(img, BADGE_IMAGE_RADIUS, BADGE_IMAGE_X, BADGE_IMAGE_Y)
    return image_to_rgb565_rect(img, size, size)


def avatar_to_rgb565(img) -> bytes:
    """把已裁剪为 96×128 的 PIL 图片转换为大头照 RGB565 字节流（烘入设备圆角）。"""
    img = bake_round_corners(img, BADGE_AVATAR_RADIUS, BADGE_AVATAR_X, BADGE_AVATAR_Y)
    return image_to_rgb565_rect(img, BADGE_AVATAR_SIZE_W, BADGE_AVATAR_SIZE_H)


def process_image(source, size: int = BADGE_IMAGE_SIZE, zoom: float = 1.0,
                  center: tuple[float, float] = (0.5, 0.5)) -> bytes:
    """打开任意图片，按缩放/位置裁剪为 176x176 并转为 RGB565 字节流。"""
    from PIL import Image

    with Image.open(source) as src:
        img = src.convert("RGB")
    return image_to_rgb565(fit_image(img, size, zoom, center), size)


def process_avatar(source, zoom: float = 1.0,
                   center: tuple[float, float] = (0.5, 0.5)) -> bytes:
    """打开任意图片，按缩放/位置裁剪为 96×128 大头照并转为 RGB565。"""
    from PIL import Image

    with Image.open(source) as src:
        img = src.convert("RGB")
    return avatar_to_rgb565(
        fit_image_rect(img, BADGE_AVATAR_SIZE_W, BADGE_AVATAR_SIZE_H, zoom, center))


def rgb565_to_image_rect(data: bytes, width: int, height: int):
    """把 width×height 的 RGB565 小端字节流转为 PIL 图像。"""
    from PIL import Image

    if len(data) != width * height * 2:
        raise ValueError("RGB565 数据长度不正确")
    img = Image.new("RGB", (width, height))
    pixels = img.load()
    i = 0
    for y in range(height):
        for x in range(width):
            value = data[i] | (data[i + 1] << 8)
            pixels[x, y] = (
                ((value >> 11) & 0x1F) * 255 // 31,
                ((value >> 5) & 0x3F) * 255 // 63,
                (value & 0x1F) * 255 // 31,
            )
            i += 2
    return img


def rgb565_to_image(data: bytes, size: int = BADGE_IMAGE_SIZE):
    """把 RGB565 小端字节流转为 PIL 图像（用于界面预览）。"""
    return rgb565_to_image_rect(data, size, size)


def avatar_rgb565_to_image(data: bytes):
    return rgb565_to_image_rect(data, BADGE_AVATAR_SIZE_W, BADGE_AVATAR_SIZE_H)


# ---------- NFC 写卡内容 ----------

def _wifi_escape(text: str) -> str:
    out = []
    for ch in text:
        if ch in '\\;,:"':
            out.append("\\")
        out.append(ch)
    return "".join(out)


def _vcard_escape(text: str) -> str:
    out = []
    for ch in text:
        if ch == "\r":
            continue
        if ch == "\n":
            out.append("\\n")
        elif ch in "\\;,":
            out.append("\\" + ch)
        else:
            out.append(ch)
    return "".join(out)


def _contact_label_kind(label: str) -> str:
    low = (label or "").lower()
    if any(k in label for k in ("电话", "手机", "座机")) or any(k in low for k in ("tel", "phone")):
        return "tel"
    if any(k in label for k in ("邮箱", "邮件")) or any(k in low for k in ("email", "mail")):
        return "email"
    if any(k in label for k in ("网址", "官网", "网站", "主页")) or any(k in low for k in ("url", "web", "site")):
        return "url"
    return "note"


def build_nfc(card) -> dict:
    """按卡片生成 NFC 写卡内容、NDEF 容量估算、提示与可复制的单字段。

    规则与固件 badge_nfc_payload / badge_ndef_estimate 及手机网页一致。
    """
    c = normalize_card(card, fill_title=False)
    card_type = c["type"]
    payload = ""

    if card_type == TYPE_CARD:
        if c["name"] or c["org"] or c["role"]:
            lines = ["BEGIN:VCARD", "VERSION:3.0"]
            if c["name"]:
                lines.append("FN:" + _vcard_escape(c["name"]))
            if c["org"]:
                lines.append("ORG:" + _vcard_escape(c["org"]))      # 部门
            if c["role"]:
                lines.append("TITLE:" + _vcard_escape(c["role"]))   # 岗位
            lines.append("END:VCARD")
            payload = "\r\n".join(lines)
    elif card_type == TYPE_CONTACT:
        items = [(f["label"], f["value"]) for f in c["fields"] if f["label"] and f["value"]]
        if items:
            lines = ["BEGIN:VCARD", "VERSION:3.0",
                     "FN:" + _vcard_escape(c["title"] or "联系方式")]
            notes: list[str] = []
            for label, value in items:
                kind = _contact_label_kind(label)
                if kind == "tel":
                    lines.append("TEL:" + _vcard_escape(value))
                elif kind == "email":
                    lines.append("EMAIL:" + _vcard_escape(value))
                elif kind == "url":
                    lines.append("URL:" + _vcard_escape(value))
                else:
                    notes.append(_vcard_escape(label) + ": " + _vcard_escape(value))
            if notes:
                lines.append("NOTE:" + "\\n".join(notes))
            lines.append("END:VCARD")
            payload = "\r\n".join(lines)
    elif card_type == TYPE_IMAGE:
        payload = ""  # 图片卡片不支持写入 NFC 标签
    elif card_type == TYPE_URL:
        if c["url"]:
            url = c["url"]
            payload = url if re.match(r"(?i)^https?://", url) else "https://" + url
    elif card_type == TYPE_TEL:
        if c["tel"]:
            tel = c["tel"]
            payload = ("" if tel.startswith("tel:") else "tel:") + re.sub(r"[ \-]", "", tel)
    elif card_type == TYPE_WIFI:
        if c["ssid"]:
            if c["wenc"] == 2:
                payload = "WIFI:T:nopass;S:" + _wifi_escape(c["ssid"]) + ";;"
            else:
                enc = "WEP" if c["wenc"] == 1 else "WPA"
                payload = (
                    "WIFI:T:" + enc + ";S:" + _wifi_escape(c["ssid"])
                    + ";P:" + _wifi_escape(c["pass"]) + ";;"
                )
    else:
        payload = c["text"]

    if payload:
        nbytes = len(payload.encode("utf-8"))
        long_hdr = 3 if nbytes > 255 else 0
        if card_type in (TYPE_CARD, TYPE_CONTACT):
            size = 3 + long_hdr + 10 + nbytes
        elif card_type in (TYPE_URL, TYPE_TEL):
            size = 3 + long_hdr + 2 + nbytes
        elif card_type == TYPE_WIFI:
            size = (
                3 + long_hdr + 23 + 35
                + len(c["ssid"].encode("utf-8"))
                + (0 if c["wenc"] == 2 else len(c["pass"].encode("utf-8")))
            )
        else:
            size = 3 + long_hdr + 4 + nbytes
    else:
        size = 0

    fields: list[tuple[str, str]] = []
    if card_type == TYPE_CARD:
        fields = [("姓名", c["name"]), ("部门", c["org"]), ("岗位", c["role"])]
    elif card_type == TYPE_CONTACT:
        fields = [(f["label"], f["value"]) for f in c["fields"]]
    elif card_type == TYPE_URL:
        fields = [("网址", c["url"])]
    elif card_type == TYPE_TEL:
        fields = [("电话", c["tel"])]
    elif card_type == TYPE_IMAGE:
        slot = image_slot(c)
        fields = [("图片槽位", str(slot))] if slot >= 0 else []
    elif card_type == TYPE_WIFI:
        fields = [
            ("网络名称", c["ssid"]), ("密码", c["pass"]),
            ("加密方式", WIFI_ENC_NAMES[c["wenc"]]),
        ]
    else:
        fields = [("文本", c["text"])]

    return {
        "payload": payload,
        "size": size,
        "over": size > NTAG213_NDEF_CAPACITY,
        "type_name": NFC_TYPE_NAMES[card_type],
        "hint": NFC_HINTS[card_type],
        "fields": [(k, v) for k, v in fields if v],
    }


# ---------- 设备热点 HTTP 接口 ----------

def normalize_base_url(base_url: str | None) -> str:
    url = (base_url or "").strip() or DEFAULT_DEVICE_URL
    if not re.match(r"(?i)^https?://", url):
        url = "http://" + url
    return url.rstrip("/")


# 设备在自身热点内经 192.168.4.1 直连；显式禁用系统/环境变量代理，
# 否则 Windows 系统代理或 VPN 会把请求转给代理导致超时。
_DEVICE_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _connect_error_detail(exc: BaseException) -> str:
    reason = getattr(exc, "reason", None) or exc
    text = str(reason).strip() or type(reason).__name__
    low = text.lower()
    if isinstance(reason, TimeoutError) or "timed out" in low:
        return "连接超时"
    if "refused" in low:
        return "连接被拒绝"
    if "unreachable" in low:
        return "网络不可达"
    return text[:80]


def _connect_error_message(exc: BaseException) -> str:
    return (
        "无法连接设备（" + _connect_error_detail(exc) + "）：请确认设备已进入「热点模式」，"
        "电脑已连接 Wi-Fi 热点 FoloBadge；若电脑没有无线网卡，请改用手机浏览器访问 "
        "http://192.168.4.1 编辑"
    )


def _request(base_url: str, path: str, fields: dict | None = None,
             timeout: float = 3.0) -> dict:
    url = normalize_base_url(base_url) + path
    data = None
    headers = {}
    if fields is not None:
        data = urllib.parse.urlencode(fields).encode("utf-8")
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    req = urllib.request.Request(
        url, data=data, headers=headers, method="POST" if fields is not None else "GET"
    )
    try:
        with _DEVICE_OPENER.open(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        message = f"设备返回错误（HTTP {exc.code}）"
        try:
            body = exc.read().decode("utf-8", errors="replace")
            obj = json.loads(body)
            if isinstance(obj, dict) and obj.get("error"):
                message = str(obj["error"])
        except Exception:  # noqa: BLE001
            pass
        raise BadgeApiError(message) from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise BadgeApiError(_connect_error_message(exc)) from exc
    try:
        obj = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise BadgeApiError("设备返回内容无法解析") from exc
    if isinstance(obj, dict) and obj.get("ok") is False:
        raise BadgeApiError(str(obj.get("error") or "设备返回错误"))
    return obj if isinstance(obj, dict) else {}


def fetch_state(base_url: str = DEFAULT_DEVICE_URL, timeout: float = 3.0) -> dict:
    """读取设备当前卡片与设置。"""
    return normalize_state(_request(base_url, "/api/state", timeout=timeout))


def card_form_fields(card, index: int = -1) -> dict:
    c = normalize_card(card)
    fields = {
        "index": int(index),
        "type": c["type"],
        "wenc": c["wenc"],
    }
    for field in FIELD_ORDER:
        fields[field] = c[field]
    fields["fcount"] = len(c["fields"])
    for i, item in enumerate(c["fields"]):
        fields[f"flabel_{i}"] = item["label"]
        fields[f"fvalue_{i}"] = item["value"]
    return fields


def save_card(base_url: str, card, index: int = -1, timeout: float = 3.0) -> int:
    """新增（index=-1）或更新设备上的一张卡片，返回保存后的索引。"""
    result = _request(base_url, "/api/card", card_form_fields(card, index), timeout=timeout)
    try:
        return int(result.get("index", index))
    except (TypeError, ValueError):
        return index


def delete_card(base_url: str, index: int, timeout: float = 3.0) -> None:
    _request(base_url, "/api/delete", {"index": int(index)}, timeout=timeout)


def select_card(base_url: str, index: int, timeout: float = 3.0) -> None:
    _request(base_url, "/api/select", {"index": int(index)}, timeout=timeout)


def settings_form_fields(timeout_s: int | None = None,
                         brightness_pct: int | None = None,
                         show_date: bool | None = None,
                         time_mode: int | None = None,
                         show_lunar: bool | None = None) -> dict:
    """构建设备设置表单字段（热点 HTTP 与蓝牙同步共用）。"""
    fields: dict = {}
    if timeout_s is not None:
        fields["timeout"] = int(timeout_s)
    if brightness_pct is not None:
        fields["brightness"] = int(brightness_pct)
    if show_date is not None:
        fields["show_date"] = 1 if show_date else 0
    if time_mode is not None:
        if int(time_mode) not in TIME_MODE_OPTIONS:
            raise ValueError("时间制式无效")
        fields["time_mode"] = int(time_mode)
    if show_lunar is not None:
        fields["show_lunar"] = 1 if show_lunar else 0
    return fields


def save_settings(base_url: str, timeout_s: int | None = None,
                  brightness_pct: int | None = None,
                  show_date: bool | None = None,
                  time_mode: int | None = None,
                  show_lunar: bool | None = None,
                  timeout: float = 3.0) -> None:
    fields = settings_form_fields(timeout_s, brightness_pct, show_date, time_mode, show_lunar)
    if not fields:
        return
    _request(base_url, "/api/settings", fields, timeout=timeout)


def sync_time(base_url: str, epoch: int | None = None, timeout: float = 3.0) -> None:
    """把电脑当前时间（Unix 秒）同步到设备，用于工牌左上角日期时间显示。"""
    value = int(time.time() if epoch is None else epoch)
    _request(base_url, "/api/time", {"epoch": value}, timeout=timeout)


def _request_raw(url: str, data: bytes | None = None,
                 content_type: str | None = None, timeout: float = 5.0) -> bytes:
    headers = {}
    if content_type:
        headers["Content-Type"] = content_type
    req = urllib.request.Request(
        url, data=data, headers=headers, method="POST" if data is not None else "GET"
    )
    try:
        with _DEVICE_OPENER.open(req, timeout=timeout) as resp:
            return resp.read()
    except urllib.error.HTTPError as exc:
        message = f"设备返回错误（HTTP {exc.code}）"
        try:
            obj = json.loads(exc.read().decode("utf-8", errors="replace"))
            if isinstance(obj, dict) and obj.get("error"):
                message = str(obj["error"])
        except Exception:  # noqa: BLE001
            pass
        raise BadgeApiError(message) from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise BadgeApiError(_connect_error_message(exc)) from exc


def _image_bytes_for_kind(kind: str) -> int:
    return BADGE_AVATAR_BYTES if kind == "avatar" else BADGE_IMAGE_SLOT_BYTES


def fetch_image(base_url: str, slot: int, timeout: float = 5.0,
                kind: str = "image") -> bytes:
    """从设备读取图片槽位的 RGB565 数据（图片 176x176 或大头照 96x128）。"""
    if not 0 <= int(slot) < BADGE_IMAGE_SLOTS:
        raise BadgeApiError("图片槽位无效")
    expected = _image_bytes_for_kind(kind)
    url = f"{normalize_base_url(base_url)}/api/image?slot={int(slot)}"
    raw = _request_raw(url, timeout=timeout)
    if len(raw) != expected:
        raise BadgeApiError("设备返回的图片数据长度不正确")
    return raw


def upload_image(base_url: str, slot: int | None, data: bytes,
                 timeout: float = 5.0, kind: str = "image") -> int:
    """分块上传 RGB565 图片（图片 176x176 或大头照 96x128）到设备，返回实际槽位。"""
    expected = _image_bytes_for_kind(kind)
    if len(data) != expected:
        if kind == "avatar":
            raise ValueError("大头照数据必须为 96x128 RGB565（24576 字节）")
        raise ValueError("图片数据必须为 176x176 RGB565（61952 字节）")
    begin = {"slot": "" if slot is None or int(slot) < 0 else str(int(slot))}
    if kind == "avatar":
        begin["kind"] = "avatar"
    result = _request(base_url, "/api/image/begin", begin, timeout=timeout)
    try:
        use_slot = int(result.get("slot", -1))
    except (TypeError, ValueError):
        use_slot = -1
    if not 0 <= use_slot < BADGE_IMAGE_SLOTS:
        raise BadgeApiError("设备未返回有效的图片槽位")
    base = normalize_base_url(base_url)
    offset = 0
    while offset < len(data):
        chunk = data[offset:offset + 2048]
        url = f"{base}/api/image/chunk?slot={use_slot}&offset={offset}"
        try:
            _request_raw(url, data=chunk, content_type="application/octet-stream",
                         timeout=timeout)
        except BadgeApiError:
            raise
        offset += len(chunk)
    _request(base_url, "/api/image/end", {"slot": str(use_slot)}, timeout=timeout)
    return use_slot


def sync_state_to_device(base_url: str, state, timeout: float = 3.0) -> dict:
    """把本地完整状态（卡片、当前选中、熄屏时间、亮度）写入设备，返回设备最新状态。"""
    st = normalize_state(state)
    device = fetch_state(base_url, timeout=timeout)
    device_count = len(device["cards"])
    for i, card in enumerate(st["cards"]):
        save_card(base_url, card, index=i if i < device_count else -1, timeout=timeout)
    for i in range(device_count - 1, len(st["cards"]) - 1, -1):
        delete_card(base_url, i, timeout=timeout)
    select_card(base_url, min(st["selected"], len(st["cards"]) - 1), timeout=timeout)
    save_settings(base_url, timeout_s=st["timeout"], brightness_pct=st["brightness"],
                  show_date=st["show_date"], time_mode=st["time_mode"],
                  show_lunar=st["show_lunar"], timeout=timeout)
    try:
        sync_time(base_url, timeout=timeout)
    except BadgeApiError:
        pass  # 老固件可能没有 /api/time，不影响卡片同步
    return fetch_state(base_url, timeout=timeout)


# ---------- 备份与恢复（卡片、设置，可选含图片） ----------

BACKUP_FORMAT = "folopassport-badge-backup"
BACKUP_VERSION = 1


def _card_image_slots(state: dict) -> list[tuple[int, str]]:
    """返回状态中引用的图片槽位及类型：[(slot, 'image'|'avatar')]。"""
    st = normalize_state(state)
    seen: set[int] = set()
    result: list[tuple[int, str]] = []
    for card in st["cards"]:
        kind = None
        slot = -1
        if card["type"] == TYPE_IMAGE:
            slot = image_slot(card)
            kind = "image"
        elif card["type"] == TYPE_CARD:
            slot = avatar_slot(card)
            kind = "avatar"
        if kind and slot >= 0 and slot not in seen:
            seen.add(slot)
            result.append((slot, kind))
    return result


def make_backup(state, images: dict | None = None) -> dict:
    """生成备份数据：卡片与设置 + 引用到的图片/大头照槽位（base64）。"""
    st = normalize_state(state)
    img_map: dict[str, str] = {}
    images = images or {}
    for slot, kind in _card_image_slots(st):
        if slot in images:
            data = images[slot]
            if len(data) == _image_bytes_for_kind(kind):
                img_map[str(slot)] = base64.b64encode(data).decode("ascii")
    return {
        "format": BACKUP_FORMAT,
        "version": BACKUP_VERSION,
        "created": time.strftime("%Y-%m-%d %H:%M:%S"),
        "state": st,
        "images": img_map,
    }


def save_backup_file(path, state, images: dict | None = None) -> None:
    p = Path(path)
    payload = make_backup(state, images)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                 encoding="utf-8")


def load_backup_file(path) -> dict:
    """读取备份文件，返回 {"state": 状态, "images": {slot: bytes}}。"""
    p = Path(path)
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"备份文件读取失败: {exc}") from exc
    if not isinstance(raw, dict) or raw.get("format") != BACKUP_FORMAT:
        raise ValueError("不是随身工牌备份文件")
    if int(raw.get("version", 0)) > BACKUP_VERSION:
        raise ValueError("备份文件版本高于当前客户端支持的版本")
    images: dict[int, bytes] = {}
    raw_images = raw.get("images") if isinstance(raw.get("images"), dict) else {}
    for key, encoded in raw_images.items():
        try:
            slot = int(key)
        except (TypeError, ValueError):
            continue
        if not 0 <= slot < BADGE_IMAGE_SLOTS or not isinstance(encoded, str):
            continue
        try:
            data = base64.b64decode(encoded.encode("ascii"), validate=True)
        except Exception:  # noqa: BLE001
            continue
        if len(data) in (BADGE_IMAGE_SLOT_BYTES, BADGE_AVATAR_BYTES):
            images[slot] = data
    return {"state": normalize_state(raw.get("state")), "images": images}


def collect_backup_images(base_url: str, state, timeout: float = 5.0) -> dict[int, bytes]:
    """从设备下载状态中引用的图片与头像槽位；读取失败的槽位跳过。"""
    images: dict[int, bytes] = {}
    for slot, kind in _card_image_slots(state):
        if slot in images:
            continue
        try:
            images[slot] = fetch_image(base_url, slot, timeout=timeout, kind=kind)
        except BadgeApiError:
            continue
    return images


def restore_backup_to_device(base_url: str, backup: dict, timeout: float = 10.0) -> dict:
    """把备份恢复到设备：先上传备份内图片/头像，再同步卡片/设置，返回设备最新状态。"""
    state = normalize_state(backup.get("state"))
    images = backup.get("images") or {}
    kind_map = {slot: kind for slot, kind in _card_image_slots(state)}
    for slot, data in images.items():
        kind = kind_map.get(int(slot), "image")
        if len(data) != _image_bytes_for_kind(kind):
            continue
        upload_image(base_url, int(slot), data, timeout=timeout, kind=kind)
    return sync_state_to_device(base_url, state, timeout=min(timeout, 8.0))


# ---------- 本地 JSON 存取 ----------

def load_local_state(path) -> dict | None:
    """读取本地卡片文件；文件不存在返回 None，格式错误抛出 ValueError。"""
    p = Path(path)
    if not p.exists():
        return None
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"本地卡片文件读取失败: {exc}") from exc
    if not isinstance(raw, dict):
        raise ValueError("本地卡片文件格式不正确")
    return normalize_state(raw)


def save_local_state(path, state) -> None:
    p = Path(path)
    st = normalize_state(state)
    payload = {
        "selected": st["selected"],
        "timeout": st["timeout"],
        "brightness": st["brightness"],
        "show_date": st["show_date"],
        "time_mode": st["time_mode"],
        "show_lunar": st["show_lunar"],
        "cards": st["cards"],
    }
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
