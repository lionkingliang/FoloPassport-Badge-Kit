#!/usr/bin/env python3
"""随身工牌 BLE 同步通道（与固件 main/badge_sync.c 协议配套，不依赖 Wi-Fi 热点）。

帧格式（CTRL 特征）：
  请求分片（电脑 → 设备）：@Q:<id>:<total>:<offset>:<payload>
  响应分片（设备 → 电脑）：@A:<id>:<offset>:<payload>
  响应结束：              @Z:<id>

请求负载为 `GET /api/state` 或 `POST /api/<path>\\n<urlencoded body>`，
设备内部语义与热点 HTTP 接口一致；图片/大头照上传仍只支持热点模式。
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import json
import threading
import time
import urllib.parse
from contextlib import asynccontextmanager

import badge_api
import protocol

DEVICE_NAME = protocol.DEFAULT_DEVICE_NAME
SERVICE_UUID = protocol.SERVICE_UUID
CTRL_CHAR_UUID = protocol.CTRL_CHAR_UUID

SCAN_TIMEOUT = 8.0
CONNECT_TIMEOUT = 20.0
REQUEST_TIMEOUT = 15.0
SYNC_TIMEOUT = 90.0
MAX_WRITE_FRAME = 240          # 固件 CTRL 特征写入缓冲 240 字节
MAX_CHUNK_PAYLOAD = 170        # 帧头最长约 26 字节，预留后保证单帧 <= 240
_PACE_S = 0.012                # 分片间隔：给设备 app_task 留出处理时间


def build_request_frames(req_id: int, payload: bytes,
                         chunk_payload: int = MAX_CHUNK_PAYLOAD) -> list[bytes]:
    """把一个请求负载拆成若干 @Q 分片帧（纯函数，便于测试）。"""
    total = len(payload)
    frames: list[bytes] = []
    offset = 0
    while offset < total:
        chunk = payload[offset:offset + max(1, int(chunk_payload))]
        header = f"@Q:{int(req_id)}:{total}:{offset}:".encode("ascii")
        frames.append(header + chunk)
        offset += len(chunk)
    return frames


def parse_response_frame(raw: bytes):
    """解析通知帧，返回 (kind, req_id, offset, payload)；未知帧返回 None。"""
    if raw.startswith(b"@A:"):
        body = raw[3:]
        c1 = body.find(b":")
        c2 = body.find(b":", c1 + 1)
        if c1 < 0 or c2 < 0:
            return None
        try:
            req_id = int(body[:c1])
            offset = int(body[c1 + 1:c2])
        except ValueError:
            return None
        return "A", req_id, offset, body[c2 + 1:]
    if raw.startswith(b"@Z:"):
        try:
            return "Z", int(raw[3:]), 0, b""
        except ValueError:
            return None
    return None


class _BleSession:
    def __init__(self, client) -> None:
        self.client = client
        self._next_id = 0
        self._buf = bytearray()
        self._resp_id: int | None = None
        self._event: asyncio.Event | None = None

    def _on_notify(self, _sender, data: bytearray) -> None:
        parsed = parse_response_frame(bytes(data))
        if parsed is None or self._resp_id is None:
            return
        kind, req_id, offset, payload = parsed
        if req_id != self._resp_id:
            return
        if kind == "A":
            if offset != len(self._buf):
                return  # 乱序帧，忽略；最终会因缺少数据/超时暴露
            self._buf.extend(payload)
        elif kind == "Z" and self._event is not None:
            self._event.set()

    def _chunk_size(self) -> int:
        try:
            mtu = int(getattr(self.client, "mtu_size", 0) or 0)
        except (TypeError, ValueError):
            mtu = 0
        if mtu >= 23:
            max_frame = min(MAX_WRITE_FRAME, mtu - 3)
            return max(1, max_frame - 26)
        return MAX_CHUNK_PAYLOAD

    async def request(self, path: str, fields: dict | None = None,
                      timeout: float = REQUEST_TIMEOUT) -> dict:
        if fields is None:
            text = f"GET {path}"
        else:
            body = urllib.parse.urlencode(fields)
            text = f"POST {path}\n{body}"
        payload = text.encode("utf-8")
        if not payload or len(payload) > 4096:
            raise badge_api.BadgeApiError("蓝牙请求内容过长")

        self._next_id += 1
        req_id = self._next_id
        self._resp_id = req_id
        self._buf = bytearray()
        self._event = asyncio.Event()
        for frame in build_request_frames(req_id, payload, self._chunk_size()):
            if len(frame) > MAX_WRITE_FRAME:
                raise badge_api.BadgeApiError("蓝牙单帧过长（设备 MTU 过小）")
            await self.client.write_gatt_char(CTRL_CHAR_UUID, frame, response=True)
            await asyncio.sleep(_PACE_S)
        try:
            await asyncio.wait_for(self._event.wait(), timeout=timeout)
        except asyncio.TimeoutError as exc:
            raise badge_api.BadgeApiError(
                "蓝牙同步超时：请确认设备停在工牌/功能/设置界面、靠近电脑，且未被其他蓝牙程序占用"
            ) from exc
        raw = bytes(self._buf)
        self._buf = bytearray()
        self._event = None
        try:
            obj = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise badge_api.BadgeApiError("设备蓝牙返回内容无法解析") from exc
        if isinstance(obj, dict) and obj.get("ok") is False:
            raise badge_api.BadgeApiError(str(obj.get("error") or "设备返回错误"))
        return obj if isinstance(obj, dict) else {}


def _is_candidate(dev, adv) -> bool:
    name = getattr(dev, "name", None) or ""
    uuids = [str(u).lower() for u in (getattr(adv, "service_uuids", None) or [])]
    return name == DEVICE_NAME or SERVICE_UUID.lower() in uuids


async def _discover(timeout: float) -> list[tuple[object, object]]:
    """扫描附近 BLE 设备，返回 [(device, advertisement)]。"""
    from bleak import BleakScanner

    discovered = await BleakScanner.discover(timeout=timeout, return_adv=True)
    items: list[tuple[object, object]] = []
    for _addr, pair in discovered.items():
        if isinstance(pair, tuple) and len(pair) == 2:
            dev, adv = pair
        else:  # 兼容旧版 bleak
            dev, adv = pair, None
        items.append((dev, adv))
    return items


async def _find_device(timeout: float = SCAN_TIMEOUT, address: str | None = None):
    want = str(address or "").strip().lower()
    best = None
    for dev, adv in await _discover(timeout):
        addr = str(getattr(dev, "address", "") or "").lower()
        if want:
            if addr == want:
                return dev
            continue
        if not _is_candidate(dev, adv):
            continue
        rssi = getattr(adv, "rssi", -100) if adv is not None else -100
        if best is None or rssi > best[1]:
            best = (dev, rssi)
    return best[0] if best else None


def scan_devices(timeout: float = SCAN_TIMEOUT) -> list[dict]:
    """扫描附近所有 FoloPassport 设备，按信号由强到弱返回
    [{"address", "name", "rssi"}]（用于多设备选择与绑定）。"""
    async def run():
        best: dict[str, dict] = {}
        for dev, adv in await _discover(timeout):
            if not _is_candidate(dev, adv):
                continue
            addr = str(getattr(dev, "address", "") or "")
            rssi = getattr(adv, "rssi", -100) if adv is not None else -100
            try:
                rssi = int(rssi)
            except (TypeError, ValueError):
                rssi = -100
            key = (addr or str(getattr(dev, "name", ""))).lower()
            item = {"address": addr, "name": str(getattr(dev, "name", "") or ""),
                    "rssi": rssi}
            if key not in best or rssi > best[key]["rssi"]:
                best[key] = item
        return sorted(best.values(), key=lambda d: d["rssi"], reverse=True)
    return _run(run(), timeout=timeout + 10.0)


@asynccontextmanager
async def _session(scan_timeout: float = SCAN_TIMEOUT, address: str | None = None):
    try:
        from bleak import BleakClient
    except ImportError as exc:
        raise badge_api.BadgeApiError("未安装 bleak，无法使用蓝牙同步") from exc
    dev = (await _find_device(scan_timeout, address) if address
           else await _find_device(scan_timeout))
    if dev is None:
        if address:
            raise badge_api.BadgeApiError(
                f"未找到已绑定设备（{address}）：请确认该设备已开机并停在工牌/功能/设置界面"
                "（热点模式下蓝牙会暂停）、电脑蓝牙已打开且靠近设备；可在工牌页点「更换设备」重新选择"
            )
        raise badge_api.BadgeApiError(
            "未找到设备蓝牙广播：请确认设备已开机并停在工牌/功能/设置界面（热点模式下蓝牙会暂停），"
            "电脑蓝牙已打开且靠近设备"
        )
    client = BleakClient(dev, timeout=CONNECT_TIMEOUT)
    try:
        await client.connect()
    except Exception as exc:  # noqa: BLE001
        raise badge_api.BadgeApiError(f"蓝牙连接失败：{exc}") from exc
    sess = _BleSession(client)
    try:
        await client.start_notify(CTRL_CHAR_UUID, sess._on_notify)
        yield sess
    except badge_api.BadgeApiError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise badge_api.BadgeApiError(f"蓝牙通信失败：{exc}") from exc
    finally:
        try:
            await client.disconnect()
        except Exception:  # noqa: BLE001
            pass


async def _timed(coro, timeout: float):
    return await asyncio.wait_for(coro, timeout=timeout)


def _run(coro, timeout: float = SYNC_TIMEOUT):
    return asyncio.run(_timed(coro, timeout))


class BleLink:
    """持久蓝牙连接：后台线程运行 asyncio 事件循环，保持一个 BleakClient 会话。

    点击客户端「连接设备」后建立并保持连接，后续读取/同步/保存直接复用；
    断线或主动断开通过 on_state(connected, detail) 通知调用方。
    """

    def __init__(self, on_state=None) -> None:
        self._on_state = on_state
        self._lock = threading.RLock()
        self._loop = None
        self._thread = None
        self._client = None
        self._sess = None
        self._connected = False
        self._address = ""

    @property
    def connected(self) -> bool:
        return self._connected

    @property
    def address(self) -> str:
        return self._address

    def _ensure_loop(self) -> asyncio.AbstractEventLoop:
        if self._loop is not None and self._thread is not None and self._thread.is_alive():
            return self._loop
        loop = asyncio.new_event_loop()
        ready = threading.Event()

        def runner() -> None:
            asyncio.set_event_loop(loop)
            ready.set()
            loop.run_forever()

        thread = threading.Thread(target=runner, name="badge-ble-link", daemon=True)
        thread.start()
        ready.wait(2.0)
        self._loop = loop
        self._thread = thread
        return loop

    def _notify(self, connected: bool, detail: str) -> None:
        cb = self._on_state
        if cb is None:
            return
        try:
            cb(connected, detail)
        except Exception:  # noqa: BLE001
            pass

    async def _connect_async(self, scan_timeout: float,
                             address: str | None = None) -> None:
        from bleak import BleakClient

        dev = (await _find_device(scan_timeout, address) if address
               else await _find_device(scan_timeout))
        if dev is None:
            if address:
                raise badge_api.BadgeApiError(
                    f"未找到已绑定设备（{address}）：请确认该设备已开机并停在工牌/功能/设置界面"
                    "（热点模式下蓝牙会暂停）、电脑蓝牙已打开且靠近设备；"
                    "可在工牌页点「更换设备」重新选择或「解除绑定」"
                )
            raise badge_api.BadgeApiError(
                "未找到设备蓝牙广播：请确认设备已开机并停在工牌/功能/设置界面"
                "（热点模式下蓝牙会暂停），电脑蓝牙已打开且靠近设备；"
                "若语音监听或另一个客户端正在占用，请先停止"
            )
        client = BleakClient(dev, timeout=CONNECT_TIMEOUT,
                             disconnected_callback=self._on_disconnected)
        try:
            await client.connect()
        except Exception as exc:  # noqa: BLE001
            raise badge_api.BadgeApiError(f"蓝牙连接失败：{exc}") from exc
        sess = _BleSession(client)
        try:
            await client.start_notify(CTRL_CHAR_UUID, sess._on_notify)
            # 读一次状态确认同步协议可用，避免表面已连接但实际不可用。
            await sess.request("/api/state", timeout=REQUEST_TIMEOUT)
            # 连接建立后立即校时，点击「连接设备」后设备即刷新日期时间。
            try:
                await sess.request("/api/time", {"epoch": int(time.time())},
                                   timeout=REQUEST_TIMEOUT)
            except badge_api.BadgeApiError:
                pass
        except Exception as exc:  # noqa: BLE001
            self._sess = None
            self._client = None
            try:
                await client.disconnect()
            except Exception:  # noqa: BLE001
                pass
            if isinstance(exc, badge_api.BadgeApiError):
                raise badge_api.BadgeApiError(f"蓝牙已连接但同步失败：{exc}") from exc
            raise badge_api.BadgeApiError(f"蓝牙服务不可用：{exc}") from exc
        self._client = client
        self._sess = sess
        self._address = str(address or getattr(dev, "address", "") or "")

    def _on_disconnected(self, _client) -> None:
        # 运行在 bleak 事件循环线程；仅在非主动断开时通知。
        was = self._connected
        self._connected = False
        self._client = None
        self._sess = None
        if was:
            self._notify(False, "设备蓝牙已断开")

    def connect(self, scan_timeout: float = SCAN_TIMEOUT,
                timeout: float | None = None, address: str | None = None) -> None:
        with self._lock:
            if self._connected:
                return
            loop = self._ensure_loop()
        wait = (timeout if timeout is not None
                else scan_timeout + CONNECT_TIMEOUT + REQUEST_TIMEOUT + 5.0)
        fut = asyncio.run_coroutine_threadsafe(
            self._connect_async(scan_timeout, address), loop)
        try:
            fut.result(timeout=wait)
        except concurrent.futures.TimeoutError as exc:
            fut.cancel()
            raise badge_api.BadgeApiError(
                "蓝牙连接超时：请靠近设备并确认未被语音监听或其他客户端占用"
            ) from exc
        self._connected = True
        self._notify(True, "已连接")

    async def _disconnect_async(self) -> None:
        client = self._client
        self._sess = None
        self._client = None
        if client is not None:
            try:
                await client.disconnect()
            except Exception:  # noqa: BLE001
                pass

    def disconnect(self, timeout: float = 5.0) -> None:
        with self._lock:
            loop = self._loop
            was = self._connected
            self._connected = False
        if loop is not None:
            try:
                fut = asyncio.run_coroutine_threadsafe(self._disconnect_async(), loop)
                fut.result(timeout=timeout)
            except Exception:  # noqa: BLE001
                pass
        if was:
            self._notify(False, "已断开连接")

    def close(self) -> None:
        self.disconnect()
        loop, thread = self._loop, self._thread
        self._loop = None
        self._thread = None
        if loop is not None:
            try:
                loop.call_soon_threadsafe(loop.stop)
            except Exception:  # noqa: BLE001
                pass
        if thread is not None:
            thread.join(timeout=2.0)

    def request(self, path: str, fields: dict | None = None,
                timeout: float = REQUEST_TIMEOUT) -> dict:
        with self._lock:
            loop = self._loop
            sess = self._sess
            ok = self._connected
        if loop is None or sess is None or not ok:
            raise badge_api.BadgeApiError("蓝牙未连接，请先点击「连接设备」")
        fut = asyncio.run_coroutine_threadsafe(sess.request(path, fields, timeout), loop)
        try:
            return fut.result(timeout=timeout + 5.0)
        except concurrent.futures.TimeoutError as exc:
            fut.cancel()
            raise badge_api.BadgeApiError("蓝牙请求超时") from exc
        except badge_api.BadgeApiError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise badge_api.BadgeApiError(f"蓝牙通信失败：{exc}") from exc


def _use_link(link) -> bool:
    return link is not None and bool(getattr(link, "connected", False))


def fetch_state(sync_time: bool = True, scan_timeout: float = SCAN_TIMEOUT,
                link: BleLink | None = None, address: str | None = None) -> dict:
    """蓝牙读取设备卡片与设置；可选顺带把电脑时间同步到设备。"""
    if _use_link(link):
        state = badge_api.normalize_state(link.request("/api/state"))
        if sync_time:
            try:
                link.request("/api/time", {"epoch": int(time.time())})
            except badge_api.BadgeApiError:
                pass
        return state

    async def run():
        async with _session(scan_timeout, address) as sess:
            obj = await sess.request("/api/state")
            state = badge_api.normalize_state(obj)
            if sync_time:
                try:
                    await sess.request("/api/time", {"epoch": int(time.time())})
                except badge_api.BadgeApiError:
                    pass
            return state
    return _run(run())


def save_card(card, index: int = -1, link: BleLink | None = None,
              address: str | None = None) -> int:
    fields = badge_api.card_form_fields(card, index)
    if _use_link(link):
        res = link.request("/api/card", fields)
        try:
            return int(res.get("index", index))
        except (TypeError, ValueError):
            return index

    async def run():
        async with _session(address=address) as sess:
            res = await sess.request("/api/card", fields)
            try:
                return int(res.get("index", index))
            except (TypeError, ValueError):
                return index
    return _run(run())


def delete_card(index: int, link: BleLink | None = None,
                address: str | None = None) -> None:
    if _use_link(link):
        link.request("/api/delete", {"index": int(index)})
        return

    async def run():
        async with _session(address=address) as sess:
            await sess.request("/api/delete", {"index": int(index)})
    _run(run())


def select_card(index: int, link: BleLink | None = None,
                address: str | None = None) -> None:
    if _use_link(link):
        link.request("/api/select", {"index": int(index)})
        return

    async def run():
        async with _session(address=address) as sess:
            await sess.request("/api/select", {"index": int(index)})
    _run(run())


def apply_settings(timeout_s: int | None = None, brightness_pct: int | None = None,
                   show_date: bool | None = None, time_mode: int | None = None,
                   show_lunar: bool | None = None, sync_time: bool = True,
                   link: BleLink | None = None, address: str | None = None) -> None:
    fields = badge_api.settings_form_fields(
        timeout_s, brightness_pct, show_date, time_mode, show_lunar)
    if _use_link(link):
        if fields:
            link.request("/api/settings", fields)
        if sync_time:
            try:
                link.request("/api/time", {"epoch": int(time.time())})
            except badge_api.BadgeApiError:
                pass
        return

    async def run():
        async with _session(address=address) as sess:
            if fields:
                await sess.request("/api/settings", fields)
            if sync_time:
                try:
                    await sess.request("/api/time", {"epoch": int(time.time())})
                except badge_api.BadgeApiError:
                    pass
    _run(run())


def sync_time(epoch: int | None = None, link: BleLink | None = None,
              address: str | None = None) -> None:
    value = int(time.time() if epoch is None else epoch)
    if _use_link(link):
        link.request("/api/time", {"epoch": value})
        return

    async def run():
        async with _session(address=address) as sess:
            await sess.request("/api/time", {"epoch": value})
    _run(run())


def sync_state_to_device(state, link: BleLink | None = None,
                         address: str | None = None) -> dict:
    """蓝牙完整同步：卡片、当前显示、设备设置与电脑时间（不改动设备上的图片槽位数据）。"""
    st = badge_api.normalize_state(state)
    if _use_link(link):
        device = badge_api.normalize_state(link.request("/api/state"))
        device_count = len(device["cards"])
        for i, card in enumerate(st["cards"]):
            link.request(
                "/api/card", badge_api.card_form_fields(card, i if i < device_count else -1))
        for i in range(device_count - 1, len(st["cards"]) - 1, -1):
            link.request("/api/delete", {"index": i})
        link.request("/api/select", {
            "index": min(st["selected"], len(st["cards"]) - 1)})
        fields = badge_api.settings_form_fields(
            timeout_s=st["timeout"], brightness_pct=st["brightness"],
            show_date=st["show_date"], time_mode=st["time_mode"],
            show_lunar=st["show_lunar"])
        link.request("/api/settings", fields)
        try:
            link.request("/api/time", {"epoch": int(time.time())})
        except badge_api.BadgeApiError:
            pass
        return badge_api.normalize_state(link.request("/api/state"))

    async def run():
        async with _session(address=address) as sess:
            device = badge_api.normalize_state(await sess.request("/api/state"))
            device_count = len(device["cards"])
            for i, card in enumerate(st["cards"]):
                await sess.request(
                    "/api/card", badge_api.card_form_fields(card, i if i < device_count else -1))
            for i in range(device_count - 1, len(st["cards"]) - 1, -1):
                await sess.request("/api/delete", {"index": i})
            await sess.request("/api/select", {
                "index": min(st["selected"], len(st["cards"]) - 1)})
            fields = badge_api.settings_form_fields(
                timeout_s=st["timeout"], brightness_pct=st["brightness"],
                show_date=st["show_date"], time_mode=st["time_mode"],
                show_lunar=st["show_lunar"])
            await sess.request("/api/settings", fields)
            try:
                await sess.request("/api/time", {"epoch": int(time.time())})
            except badge_api.BadgeApiError:
                pass
            return badge_api.normalize_state(await sess.request("/api/state"))
    return _run(run())
