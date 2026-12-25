#!/usr/bin/env python3
"""FoloPassport 工牌与语音电脑端工具。

设备按住 OK 说话 → BLE GATT 传来 ADPCM 音频 → 本工具解码为 WAV →
调用本地模型或云端 API 识别 → 写入剪贴板并自动粘贴到当前窗口，
同时把识别文本回传到设备屏幕显示。

用法示例：
  python voice_bridge.py --list
  python voice_bridge.py
  python voice_bridge.py --engine openai --base-url https://api.openai.com/v1 --model whisper-1
  python voice_bridge.py --engine command --command "whisper-cli -m ggml-small.bin -l zh -nt -f {wav}"
"""

from __future__ import annotations

import argparse
import asyncio
import copy
import json
import sys
import threading
import time
from pathlib import Path

if getattr(sys, "frozen", False):
    HERE = Path(sys.executable).resolve().parent
else:
    HERE = Path(__file__).resolve().parent
    if str(HERE) not in sys.path:
        sys.path.insert(0, str(HERE))

import asr  # noqa: E402
import inject  # noqa: E402
import polish  # noqa: E402
import protocol  # noqa: E402
import translate  # noqa: E402

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # noqa: BLE001
    pass

DEFAULT_CONFIG = {
    "device_name": protocol.DEFAULT_DEVICE_NAME,
    # 绑定的设备蓝牙地址（为空表示未绑定，多台同名设备时按名称/服务 UUID 匹配）。
    "device_address": "",
    "service_uuid": protocol.SERVICE_UUID,
    "auto_paste": True,
    "hotwords": "",
    "asr": {
        "engine": "openai",
        # 默认指向本地 OpenAI 兼容 whisper 服务；云端改为 https://api.openai.com/v1 并配置密钥。
        "base_url": "http://127.0.0.1:8000/v1",
        "api_key": "",
        "model": "whisper-1",
        "language": "zh",
        "timeout_s": 60,
        "command": [],
        # 识别结果中的繁体统一转为简体（需安装 opencc-python-reimplemented）。
        "to_simplified": True,
    },
    "polish": {
        # 识别后可选润色：调用 DeepSeek / OpenAI 兼容 /chat/completions。
        "enabled": False,
        "base_url": "https://api.deepseek.com/v1",
        "api_key": "",
        "model": "deepseek-chat",
        "timeout_s": 20,
        "prompt": "",
    },
    "translate": {
        # 翻译模式（仅输出译文）：双向自动（中文→英文，其他→简体中文）。
        # engine=ai 复用 polish 接口；engine=whisper 为 Whisper 离线翻译（仅译成英文）。
        "enabled": False,
        "engine": "ai",
    },
}


def log(msg: str) -> None:
    print(time.strftime("[%H:%M:%S] ") + msg, flush=True)


def load_config(path: str | None) -> dict:
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    config_path = Path(path) if path else HERE / "config.json"
    if path and not config_path.exists():
        raise SystemExit(f"配置文件不存在: {config_path}")
    if config_path.exists():
        try:
            data = json.loads(config_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise SystemExit(f"配置文件解析失败: {config_path}: {exc}") from exc
        for key, value in data.items():
            if key.startswith("_"):
                continue
            if key in ("asr", "polish", "translate") and isinstance(value, dict):
                cfg[key].update(value)
            else:
                cfg[key] = value
    return cfg


def apply_args(cfg: dict, args: argparse.Namespace) -> None:
    if args.device:
        cfg["device_name"] = args.device
    if args.engine:
        cfg["asr"]["engine"] = args.engine
    if args.base_url:
        cfg["asr"]["base_url"] = args.base_url
    if args.api_key:
        cfg["asr"]["api_key"] = args.api_key
    if args.model:
        cfg["asr"]["model"] = args.model
    if args.language:
        cfg["asr"]["language"] = args.language
    if args.command:
        cfg["asr"]["command"] = args.command
    if args.polish:
        cfg["polish"]["enabled"] = True
    if args.polish_base_url:
        cfg["polish"]["base_url"] = args.polish_base_url
    if args.polish_model:
        cfg["polish"]["model"] = args.polish_model
    if args.no_paste:
        cfg["auto_paste"] = False
    if getattr(args, "translate", False):
        cfg.setdefault("translate", {})["enabled"] = True
    if getattr(args, "translate_engine", None):
        cfg.setdefault("translate", {})["engine"] = args.translate_engine


async def scan_devices(cfg: dict, timeout: float = 5.0):
    from bleak import BleakScanner

    discovered = await BleakScanner.discover(timeout=timeout, return_adv=True)
    items = []
    for addr, pair in discovered.items():
        if isinstance(pair, tuple) and len(pair) == 2:
            dev, adv = pair
        else:  # 兼容旧版 bleak
            dev, adv = pair, None
        items.append((dev, adv))
    return items


def match_device(dev, adv, cfg: dict) -> bool:
    bound = str(cfg.get("device_address") or "").strip().lower()
    if bound:
        # 已绑定设备地址：只认这一台，避免多台同名设备时连错。
        return str(getattr(dev, "address", "") or "").lower() == bound
    if dev.name and dev.name == cfg["device_name"]:
        return True
    uuids = [str(u).lower() for u in (getattr(adv, "service_uuids", None) or [])]
    return cfg["service_uuid"].lower() in uuids


async def find_device(cfg: dict, timeout: float = 5.0):
    for dev, adv in await scan_devices(cfg, timeout):
        if match_device(dev, adv, cfg):
            return dev
    return None


async def list_devices(cfg: dict) -> None:
    log("正在扫描 BLE 设备（约 6 秒）...")
    items = await scan_devices(cfg, timeout=6.0)
    if not items:
        log("未发现任何 BLE 设备")
        return
    for dev, adv in sorted(items, key=lambda x: str(x[0].address)):
        rssi = getattr(adv, "rssi", None)
        uuids = list(getattr(adv, "service_uuids", None) or [])
        tag = "  <== 目标设备" if match_device(dev, adv, cfg) else ""
        log(f"{dev.address}  名称={dev.name!r}  RSSI={rssi}  UUID={uuids}{tag}")


class Bridge:
    def __init__(self, cfg: dict, on_event=None) -> None:
        self.cfg = cfg
        self.on_event = on_event
        self.session = protocol.VoiceSession()
        self.client = None
        self.loop = None
        self.tasks = set()
        self._stop = asyncio.Event()
        self.last_wav: bytes | None = None
        self.last_seconds = 0.0
        self.last_delivery = ""
        # 设备端上键双击切换的翻译开关（None 表示跟随 config.json 的 translate.enabled）。
        self.translate_override: bool | None = None
        asr.set_log_callback(self.info)

    def translate_cfg(self) -> dict:
        cfg = self.cfg.get("translate")
        return cfg if isinstance(cfg, dict) else {}

    @property
    def translate_on(self) -> bool:
        if self.translate_override is not None:
            return self.translate_override
        return bool(self.translate_cfg().get("enabled", False))

    @property
    def translate_engine(self) -> str:
        engine = str(self.translate_cfg().get("engine") or "ai").strip().lower()
        return engine if engine in ("ai", "whisper") else "ai"

    def emit(self, kind: str, **data) -> None:
        if self.on_event is None:
            return
        event = dict(data)
        event["type"] = kind
        try:
            self.on_event(event)
        except Exception as exc:  # noqa: BLE001
            log(f"事件回调异常: {exc}")

    def info(self, msg: str) -> None:
        log(msg)
        self.emit("log", message=msg)

    def request_stop(self) -> None:
        self._stop.set()

    async def _wait(self, timeout: float) -> None:
        try:
            await asyncio.wait_for(self._stop.wait(), timeout)
        except asyncio.TimeoutError:
            pass

    async def notify_ctrl(self, text: str) -> None:
        client = self.client
        if client is None or not client.is_connected:
            return
        payload = protocol.truncate_utf8(text, protocol.CTRL_MAX_TEXT_BYTES)
        try:
            await client.write_gatt_char(
                protocol.CTRL_CHAR_UUID, payload.encode("utf-8"), response=True
            )
        except Exception as exc:  # noqa: BLE001
            self.info(f"回传设备失败: {exc}")

    async def send_text(self, text: str) -> None:
        """把识别文本写到设备显示：首片 TEXT:，后续 MORE: 分片（固件拼接并本地分页）。"""
        client = self.client
        if client is None or not client.is_connected:
            return
        data = protocol.truncate_utf8(text, protocol.DEVICE_TEXT_MAX_BYTES)
        chunks: list[str] = []
        while data:
            raw = data.encode("utf-8")
            if len(raw) <= protocol.TEXT_CHUNK_BYTES:
                chunks.append(data)
                break
            piece = raw[:protocol.TEXT_CHUNK_BYTES].decode("utf-8", errors="ignore")
            if not piece:
                piece = data[:1]
            chunks.append(piece)
            data = data[len(piece):]
        if not chunks:
            return
        for i, chunk in enumerate(chunks):
            payload = ("TEXT:" if i == 0 else "MORE:") + chunk
            try:
                await client.write_gatt_char(
                    protocol.CTRL_CHAR_UUID, payload.encode("utf-8"), response=True
                )
            except Exception as exc:  # noqa: BLE001
                self.info(f"回传设备失败: {exc}")
                return
        if len(chunks) > 1:
            self.info(f"回传设备 {len(chunks)} 片（共 {len(text)} 字）")

    def on_ctrl(self, _sender, data: bytearray) -> None:
        text = bytes(data).decode("utf-8", errors="replace").strip()
        self.info(f"设备消息: {text}")
        if text.startswith("REC_START"):
            self.session.start()
            self.info("设备开始录音（松开 OK 键后发送）...")
            self.emit("recording", active=True)
        elif text.startswith("REC_ABORT"):
            self.session.active = False
            self.info("设备取消了本次录音")
            self.emit("recording", active=False, aborted=True)
        elif text.startswith("REC_END"):
            self.emit("recording", active=False, aborted=False)
        elif text == "SEND":
            task = asyncio.create_task(self.send_enter())
            self.tasks.add(task)
            task.add_done_callback(self.tasks.discard)
        elif text == "UNDO":
            task = asyncio.create_task(self.undo())
            self.tasks.add(task)
            task.add_done_callback(self.tasks.discard)
        elif text.startswith("TRANS:"):
            enabled = text.split(":", 1)[1].strip() == "1"
            self.translate_override = enabled
            self.info(
                "设备切换为：" + ("翻译模式（仅输出译文）" if enabled else "转写模式")
            )
            self.emit("mode", translate=enabled)

    def on_audio(self, _sender, data: bytearray) -> None:
        try:
            wav = self.session.feed(bytes(data))
        except Exception as exc:  # noqa: BLE001
            self.info(f"解析音频帧失败: {exc}")
            return
        if wav is not None:
            seconds = self.session.samples / protocol.AUDIO_SAMPLE_RATE
            dropped = self.session.dropped
            self.info(f"收到录音 {seconds:.2f}s（丢帧 {dropped}），开始识别...")
            self.emit("recording", active=False, aborted=False)
            self.emit("processing", active=True, seconds=seconds, dropped=dropped, retry=False)
            task = asyncio.create_task(self.process(wav))
            self.tasks.add(task)
            task.add_done_callback(self.tasks.discard)

    async def process(self, wav: bytes) -> None:
        self.last_wav = wav
        save_dir = self.cfg.get("save_audio_dir")
        if save_dir:
            try:
                folder = Path(str(save_dir))
                folder.mkdir(parents=True, exist_ok=True)
                path = folder / time.strftime("rec_%Y%m%d_%H%M%S.wav")
                path.write_bytes(wav)
                self.info(f"录音已保存: {path}")
            except Exception as exc:  # noqa: BLE001
                self.info(f"保存录音失败: {exc}")
        if self.session.samples:
            self.last_seconds = self.session.samples / protocol.AUDIO_SAMPLE_RATE
        translate_on = self.translate_on
        translate_engine = self.translate_engine
        await self.notify_ctrl("STATUS:正在翻译..." if translate_on else "STATUS:正在识别...")
        t0 = time.monotonic()
        loop = asyncio.get_running_loop()
        text = ""
        raw_text = ""
        asr_elapsed = 0.0
        polished = False
        polish_elapsed = 0.0
        translated = False
        if translate_on and translate_engine == "whisper":
            t1 = time.monotonic()
            try:
                text = await loop.run_in_executor(
                    None, asr.transcribe, wav, self.cfg["asr"], True
                )
                asr_elapsed = time.monotonic() - t1
                raw_text = text
                translated = True
                if text:
                    self.info(f"离线翻译结果（{asr_elapsed:.1f}s）: {text}")
            except Exception as exc:  # noqa: BLE001
                asr_elapsed = time.monotonic() - t1
                self.info(f"Whisper 离线翻译失败: {exc}")
                translate_engine = "ai"
        if not text:
            t1 = time.monotonic()
            try:
                text = await loop.run_in_executor(None, asr.transcribe, wav, self.cfg["asr"])
            except Exception as exc:  # noqa: BLE001
                self.info(f"识别失败: {exc}")
                await self.notify_ctrl("STATUS:ERR:识别失败")
                self.emit("processing", active=False)
                self.emit("error", message=f"识别失败: {exc}")
                return
            asr_elapsed = time.monotonic() - t1
            raw_text = text
            if text:
                self.info(f"识别原文（{asr_elapsed:.1f}s）: {raw_text}")
        hotwords = str(self.cfg.get("hotwords") or "").strip()
        polish_cfg = dict(self.cfg.get("polish") or {})
        if text and translate_on and not translated:
            # AI 翻译（也用于离线翻译失败后的回退）：双向自动，仅输出译文。
            await self.notify_ctrl("STATUS:正在翻译...")
            self.emit("processing", active=True, stage="translate")
            tt = time.monotonic()
            try:
                translated_text = await loop.run_in_executor(
                    None, translate.translate_text, text, polish_cfg, hotwords
                )
                translate_elapsed = time.monotonic() - tt
                if translated_text:
                    self.info(f"翻译结果（{translate_elapsed:.1f}s）: {translated_text}")
                    text = translated_text
                    translated = True
            except Exception as exc:  # noqa: BLE001
                translate_elapsed = time.monotonic() - tt
                self.info(f"翻译失败（{translate_elapsed:.1f}s），输出识别原文: {exc}")
        elif text and not translated:
            if polish_cfg.get("enabled"):
                if hotwords:
                    base_prompt = (
                        str(polish_cfg.get("prompt") or "").strip() or polish.DEFAULT_PROMPT
                    )
                    polish_cfg["prompt"] = (
                        base_prompt
                        + " 专业术语表（语音识别结果中读音相近的错词请直接替换为下列正确写法）："
                        + hotwords + "。"
                    )
                await self.notify_ctrl("STATUS:正在润色...")
                self.emit("processing", active=True, stage="polish")
                tp = time.monotonic()
                try:
                    polished_text = await loop.run_in_executor(
                        None, polish.polish_text, text, polish_cfg
                    )
                    polish_elapsed = time.monotonic() - tp
                    if polished_text and polished_text != text:
                        self.info(f"润色结果（{polish_elapsed:.1f}s）: {polished_text}")
                    elif polished_text:
                        self.info(f"润色完成（{polish_elapsed:.1f}s）：与原文相同")
                    text = polished_text or text
                    polished = True
                except Exception as exc:  # noqa: BLE001
                    polish_elapsed = time.monotonic() - tp
                    self.info(f"润色失败（{polish_elapsed:.1f}s），使用原始识别结果: {exc}")
            else:
                self.info("文本润色未启用，直接使用识别原文")
        elapsed = time.monotonic() - t0
        if not text:
            self.info("未识别到文字")
            await self.notify_ctrl("STATUS:未识别到文字")
            self.emit("processing", active=False)
            self.emit("result", text="", elapsed=elapsed, delivery="empty",
                      polished=False, translated=False)
            return
        state_text = "已翻译" if translated else ("已润色" if polished else "未润色")
        self.info(f"最终文本（{elapsed:.1f}s，{state_text}）: {text}")
        auto_paste = bool(self.cfg.get("auto_paste", True))
        try:
            result = await loop.run_in_executor(None, inject.deliver_text, text, auto_paste)
        except Exception as exc:  # noqa: BLE001
            self.info(f"写入剪贴板/粘贴失败: {exc}")
            result = "failed"
        self.last_delivery = result
        if result == "clipboard+paste":
            self.info("已写入剪贴板并粘贴到当前窗口")
        elif result == "clipboard":
            self.info("已写入剪贴板（未自动粘贴）")
        elif result == "unsupported":
            self.info("当前系统不支持剪贴板/自动粘贴，仅输出文本")
        self.emit("processing", active=False)
        self.emit("result", text=text, elapsed=elapsed, delivery=result,
                  polished=polished, translated=translated, raw_text=raw_text,
                  asr_elapsed=asr_elapsed, polish_elapsed=polish_elapsed)
        await self.send_text(text)

    async def retry_last(self) -> None:
        if not self.last_wav:
            self.emit("error", message="没有可重新识别的录音")
            return
        self.emit("processing", active=True, seconds=self.last_seconds, dropped=0, retry=True)
        await self.process(self.last_wav)

    async def send_enter(self) -> None:
        """设备上键单击：模拟回车键，发送当前窗口中的消息。"""
        loop = asyncio.get_running_loop()
        try:
            await loop.run_in_executor(None, inject.send_enter)
        except Exception as exc:  # noqa: BLE001
            msg = f"发送失败: {exc}"
            self.info(msg)
            self.emit("hint", message=msg)
            await self.notify_ctrl("STATUS:ERR:发送失败")
            return
        self.last_delivery = ""
        msg = "已按回车发送消息"
        self.info(msg)
        self.emit("hint", message=msg)
        await self.notify_ctrl("STATUS:已发送")

    async def undo(self) -> None:
        """设备长按下键：撤销电脑上最近一次自动粘贴的文本（Ctrl+Z）。"""
        if self.last_delivery != "clipboard+paste":
            msg = "没有可撤销的粘贴内容"
            self.info(msg)
            self.emit("hint", message=msg)
            await self.notify_ctrl("STATUS:没有可撤销的粘贴")
            return
        loop = asyncio.get_running_loop()
        try:
            await loop.run_in_executor(None, inject.undo_last)
        except Exception as exc:  # noqa: BLE001
            msg = f"撤销失败: {exc}"
            self.info(msg)
            self.emit("hint", message=msg)
            await self.notify_ctrl("STATUS:ERR:撤销失败")
            return
        self.last_delivery = ""
        msg = "已撤销电脑上最近一次粘贴"
        self.info(msg)
        self.emit("hint", message=msg)
        await self.notify_ctrl("STATUS:已撤销")

    async def run_session(self, dev) -> None:
        from bleak import BleakClient

        async with BleakClient(dev, timeout=20.0) as client:
            self.client = client
            self.info("BLE 已连接，等待设备录音（按住设备上的 OK 键说话）")
            self.emit("state", state="connected", detail=f"{dev.name} ({dev.address})")
            await client.start_notify(protocol.CTRL_CHAR_UUID, self.on_ctrl)
            await client.start_notify(protocol.AUDIO_CHAR_UUID, self.on_audio)
            try:
                await client.write_gatt_char(
                    protocol.CTRL_CHAR_UUID, b"PING", response=True
                )
            except Exception as exc:  # noqa: BLE001
                self.info(f"PING 发送失败（不影响使用）: {exc}")
            # 把客户端当前的翻译开关同步给设备，保证设备界面与客户端配置一致。
            await self.notify_ctrl("TRANS:" + ("1" if self.translate_on else "0"))
            while client.is_connected and not self._stop.is_set():
                await asyncio.sleep(0.3)
            if self._stop.is_set():
                try:
                    await client.disconnect()
                except Exception:  # noqa: BLE001
                    pass
            self.info("BLE 连接已断开")

    async def run(self) -> None:
        try:
            import bleak  # noqa: F401
        except ImportError:
            msg = ("未安装 bleak，无法访问蓝牙。请运行: "
                   "pip install -r tools/pc_badge/requirements.txt")
            self.info(msg)
            self.emit("fatal", message=msg)
            return
        self.loop = asyncio.get_running_loop()
        while not self._stop.is_set():
            target = f"「{self.cfg['device_name']}」"
            if self.cfg.get("device_address"):
                target = f"「{self.cfg['device_name']}（{self.cfg['device_address']}）」"
            self.emit("state", state="scanning", detail=f"正在查找{target}...")
            try:
                dev = await find_device(self.cfg)
            except Exception as exc:  # noqa: BLE001
                self.info(f"扫描 BLE 失败: {exc}")
                self.emit("state", state="error", detail=str(exc))
                await self._wait(3)
                continue
            if self._stop.is_set():
                break
            if dev is None:
                self.emit(
                    "state",
                    state="searching",
                    detail=f"未找到设备{target}，3 秒后重试...",
                )
                await self._wait(3)
                continue
            self.info(f"发现设备: {dev.name} ({dev.address})，正在连接...")
            self.emit("state", state="connecting", detail=f"{dev.name} ({dev.address})")
            try:
                await self.run_session(dev)
            except Exception as exc:  # noqa: BLE001
                self.info(f"连接失败/异常: {exc}")
                self.emit("state", state="error", detail=str(exc))
                await self._wait(2)
            finally:
                self.client = None
                self.translate_override = None
                self.session.active = False
                self.emit("recording", active=False, aborted=True)
        self.emit("state", state="stopped", detail="")


class BridgeRunner:
    """在后台线程运行 Bridge；事件回调在该线程中调用（供 GUI 投递到队列）。"""

    def __init__(self, on_event=None) -> None:
        self.on_event = on_event
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._bridge: Bridge | None = None
        self._ready = threading.Event()

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def _emit(self, event: dict) -> None:
        if self.on_event is None:
            return
        try:
            self.on_event(event)
        except Exception:  # noqa: BLE001
            pass

    def start(self, cfg: dict) -> None:
        if self.running:
            return
        self._ready.clear()
        self._thread = threading.Thread(
            target=self._thread_main, args=(cfg,), name="voice-bridge", daemon=True
        )
        self._thread.start()
        self._ready.wait(timeout=5)

    def _thread_main(self, cfg: dict) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        bridge = Bridge(cfg, on_event=self._emit)
        self._bridge = bridge
        self._ready.set()
        try:
            loop.run_until_complete(bridge.run())
        except Exception as exc:  # noqa: BLE001
            self._emit({"type": "error", "message": f"后台运行异常: {exc}"})
        finally:
            try:
                pending = [t for t in asyncio.all_tasks(loop) if not t.done()]
                for task in pending:
                    task.cancel()
                if pending:
                    loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            except Exception:  # noqa: BLE001
                pass
            loop.close()
            self._loop = None
            self._bridge = None

    def stop(self, timeout: float = 5.0) -> None:
        bridge, loop = self._bridge, self._loop
        if bridge is not None and loop is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(bridge.request_stop)
            except RuntimeError:
                pass
        thread = self._thread
        if thread is not None:
            thread.join(timeout=timeout)
        if not (thread and thread.is_alive()):
            self._thread = None

    def retry_last(self) -> bool:
        bridge, loop = self._bridge, self._loop
        if bridge is None or loop is None or loop.is_closed():
            return False
        try:
            asyncio.run_coroutine_threadsafe(bridge.retry_last(), loop)
        except RuntimeError:
            return False
        return True

    def scan(self, cfg: dict, timeout: float = 5.0):
        """扫描 BLE 设备（阻塞直到完成或超时）。可从任意线程调用。"""
        bridge, loop = self._bridge, self._loop
        if self.running and bridge is not None and loop is not None and not loop.is_closed():
            fut = asyncio.run_coroutine_threadsafe(scan_devices(cfg, timeout), loop)
            return fut.result(timeout=timeout + 10)
        return asyncio.run(scan_devices(cfg, timeout))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="FoloPassport BLE 语音输入电脑端工具：接收设备音频→识别→写剪贴板并粘贴。",
    )
    parser.add_argument("--config", help="配置文件路径（默认: 脚本目录 config.json）")
    parser.add_argument("--device", help="BLE 设备名（默认 FoloPassport-Mic）")
    parser.add_argument("--list", action="store_true", help="扫描并列出 BLE 设备后退出")
    parser.add_argument("--engine", choices=["openai", "command"],
                        help="ASR 引擎：openai=OpenAI 兼容接口，command=本地命令")
    parser.add_argument("--base-url", help="OpenAI 兼容接口 Base URL")
    parser.add_argument("--api-key", help="API Key（也可用环境变量 VOICE_BRIDGE_API_KEY）")
    parser.add_argument("--model", help="识别模型名（如 whisper-1）")
    parser.add_argument("--language", help="识别语言（如 zh）")
    parser.add_argument("--command", help="本地识别命令，{wav} 代表临时 WAV 路径")
    parser.add_argument("--polish", action="store_true",
                        help="启用识别后文本润色（DeepSeek 等 OpenAI 兼容接口）")
    parser.add_argument("--polish-base-url", help="润色接口 Base URL（默认 https://api.deepseek.com/v1）")
    parser.add_argument("--polish-model", help="润色模型名（默认 deepseek-chat）")
    parser.add_argument("--no-paste", action="store_true", help="只写剪贴板，不自动粘贴")
    parser.add_argument("--translate", action="store_true",
                        help="启用翻译模式（双向自动，仅输出译文）")
    parser.add_argument("--translate-engine", choices=["ai", "whisper"],
                        help="翻译引擎：ai=复用润色接口，whisper=本地离线翻译（仅英）")
    parser.add_argument("--gui", action="store_true", help="打开图形界面（推荐给普通用户）")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    if args.gui:
        import gui

        return gui.main(config_path=args.config)
    cfg = load_config(args.config)
    apply_args(cfg, args)
    if args.list:
        try:
            asyncio.run(list_devices(cfg))
        except KeyboardInterrupt:
            pass
        return 0
    log(
        f"设备名: {cfg['device_name']} | ASR: {cfg['asr'].get('engine')} | "
        f"自动粘贴: {'开' if cfg.get('auto_paste') else '关'}"
    )
    try:
        asyncio.run(Bridge(cfg).run())
    except KeyboardInterrupt:
        log("已退出")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
