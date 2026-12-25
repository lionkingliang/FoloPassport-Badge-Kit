#!/usr/bin/env python3
"""电脑端工具的协议、ASR 与配置测试（不需要蓝牙硬件）。"""

from __future__ import annotations

import http.server
import io
import json
import os
import struct
import sys
import tempfile
import threading
import unittest
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOL_DIR = ROOT / "tools" / "pc_bridge"
if str(TOOL_DIR) not in sys.path:
    sys.path.insert(0, str(TOOL_DIR))

import asr  # noqa: E402
import flash  # noqa: E402
import inject  # noqa: E402
import polish  # noqa: E402
import protocol  # noqa: E402
import voice_bridge  # noqa: E402


def _encode_adpcm(samples: list[int]) -> bytes:
    """与固件一致的 IMA ADPCM 编码（仅测试用参考实现）。"""
    index = 0
    predictor = 0
    out = bytearray()

    def nibble(sample: int) -> int:
        nonlocal index, predictor
        step = protocol._STEP_TABLE[index]
        diff = sample - predictor
        code = 0
        if diff < 0:
            code = 8
            diff = -diff
        if diff >= step:
            code |= 4
            diff -= step
        if diff >= (step >> 1):
            code |= 2
            diff -= step >> 1
        if diff >= (step >> 2):
            code |= 1
        vpdiff = step >> 3
        if code & 4:
            vpdiff += step
        if code & 2:
            vpdiff += step >> 1
        if code & 1:
            vpdiff += step >> 2
        predictor = max(-32768, min(32767, predictor - vpdiff if code & 8 else predictor + vpdiff))
        index = max(0, min(88, index + protocol._INDEX_TABLE[code]))
        return code

    i = 0
    while i < len(samples):
        lo = nibble(samples[i])
        hi = nibble(samples[i + 1]) if i + 1 < len(samples) else 0
        out.append((hi << 4) | lo)
        i += 2
    return bytes(out)


class ProtocolTest(unittest.TestCase):
    def test_adpcm_matches_firmware_vector(self) -> None:
        # 与 tests/test_app_logic.c 中同一组输入/期望字节，保证跨语言实现一致。
        samples = [0, 1000, 2000, 4000, 8000, -4000, -8000, -16000,
                   300, -300, 12000, 24000, 0, 0, 32000, -32000]
        expected = bytes.fromhex("7077f7ff96778cf7")
        self.assertEqual(_encode_adpcm(samples), expected)

        decoder = protocol.AdpcmDecoder()
        pcm = decoder.decode(expected)
        values = list(struct.unpack("<16h", pcm))
        self.assertEqual(
            values,
            [0, 11, 41, 104, 240, -53, -684, -2041,
             481, -549, 4135, 14180, 1258, -479, 23210, -27575],
        )

    def test_frame_parse(self) -> None:
        frame = bytes([protocol.FRAME_AUDIO, 0x34, 0x12, 0x11, 0x22, 0x33])
        self.assertEqual(protocol.parse_audio_frame(frame), ("audio", 0x1234, b"\x11\x22\x33"))
        end = bytes([protocol.FRAME_END]) + struct.pack("<I", 0x00123456) + bytes([1])
        self.assertEqual(protocol.parse_audio_frame(end), ("end", 0x00123456, 1))
        kind, ftype, _ = protocol.parse_audio_frame(b"\x99\x00\x00\x01")
        self.assertEqual((kind, ftype), ("unknown", 0x99))
        self.assertEqual(protocol.parse_audio_frame(b"\xA1")[0], "unknown")

    def test_voice_session_builds_wav(self) -> None:
        samples = [int((i % 36 - 18) * 600) for i in range(640)]
        adpcm = _encode_adpcm(samples)
        session = protocol.VoiceSession()
        session.start()
        # 按小 MTU 切成两帧（序号递增）
        chunk = len(adpcm) // 2
        self.assertIsNone(session.feed(bytes([protocol.FRAME_AUDIO, 0, 0]) + adpcm[:chunk]))
        self.assertIsNone(session.feed(bytes([protocol.FRAME_AUDIO, 1, 0]) + adpcm[chunk:]))
        end = bytes([protocol.FRAME_END]) + struct.pack("<I", len(samples)) + bytes([0])
        wav = session.feed(end)
        self.assertIsNotNone(wav)
        with wave.open(io.BytesIO(wav), "rb") as w:
            self.assertEqual(w.getnchannels(), 1)
            self.assertEqual(w.getsampwidth(), 2)
            self.assertEqual(w.getframerate(), 16000)
            self.assertEqual(w.getnframes(), len(samples))
        self.assertEqual(session.samples, 640)
        self.assertEqual(session.dropped, 0)
        self.assertFalse(session.active)
        # 非活动会话的结束帧被忽略
        self.assertIsNone(session.feed(end))

    def test_voice_session_detects_dropped_frames(self) -> None:
        session = protocol.VoiceSession()
        session.start()
        session.feed(bytes([protocol.FRAME_AUDIO, 0, 0, 0x70]))
        session.feed(bytes([protocol.FRAME_AUDIO, 2, 0, 0x11]))
        self.assertEqual(session.dropped, 1)

    def test_truncate_utf8(self) -> None:
        self.assertEqual(protocol.truncate_utf8("你好", 6), "你好")
        self.assertEqual(protocol.truncate_utf8("你好", 5), "你")
        self.assertEqual(protocol.truncate_utf8("你好", 2), "")
        self.assertEqual(protocol.truncate_utf8("abc", 10), "abc")


class FlashTest(unittest.TestCase):
    @staticmethod
    def _merged() -> bytes:
        data = bytearray(0x10010)
        data[0x8000:0x8002] = b"\xaa\x50"
        return bytes(data)

    def test_validate_merged_image(self) -> None:
        flash.validate_merged_image(self._merged())
        with self.assertRaises(ValueError):
            flash.validate_merged_image(b"\x00" * 1024)
        bad = bytearray(self._merged())
        bad[0x8000:0x8002] = b"\x00\x00"
        with self.assertRaises(ValueError):
            flash.validate_merged_image(bytes(bad))

    def test_validate_firmware_file(self) -> None:
        import hashlib

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "full.bin"
            data = self._merged()
            path.write_bytes(data)
            size, digest = flash.validate_firmware_file(path)
            self.assertEqual(size, len(data))
            self.assertEqual(digest, hashlib.sha256(data).hexdigest())
            with self.assertRaises(ValueError):
                flash.validate_firmware_file(Path(tmp) / "missing.bin")

    def test_flash_command(self) -> None:
        cmd = flash.build_flash_command("COM7", r"D:\fw\full.bin", python_exe="py")
        self.assertEqual(cmd[:3], ["py", "-m", "esptool"])
        self.assertIn("esp32c3", cmd)
        self.assertIn("COM7", cmd)
        self.assertEqual(cmd[cmd.index("write_flash") + 1], "0x0")
        self.assertEqual(cmd[cmd.index("write_flash") + 2], r"D:\fw\full.bin")

    def test_default_firmware_path(self) -> None:
        self.assertEqual(flash.default_firmware_path().name,
                         "FoloToy-AI-Passport-full.bin")

    def test_frozen_paths(self) -> None:
        """打包成 exe 后：配置/日志基准目录与固件搜索以 exe 所在目录为准。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            exe = root / "tools" / "pc_bridge" / "dist" / "FoloPassport-Voice.exe"
            exe.parent.mkdir(parents=True)
            exe.write_bytes(b"")
            fw = root / "build" / "FoloToy-AI-Passport-full.bin"
            fw.parent.mkdir(parents=True)
            fw.write_bytes(self._merged())
            old_exe = sys.executable
            had_frozen = hasattr(sys, "frozen")
            old_frozen = getattr(sys, "frozen", None)
            sys.frozen = True
            sys.executable = str(exe)
            try:
                self.assertEqual(flash.default_firmware_path().resolve(), fw.resolve())
                self.assertEqual(voice_bridge.app_dir().resolve(), exe.parent.resolve())
                self.assertEqual(voice_bridge.default_config_path().resolve(),
                                 (exe.parent / "config.json").resolve())
            finally:
                sys.executable = old_exe
                if had_frozen:
                    sys.frozen = old_frozen
                else:
                    del sys.frozen

    def test_flash_inprocess_bad_port(self) -> None:
        """打包 exe 内直接调用 esptool：打不开的端口返回非 0 并把错误带给日志回调。"""
        try:
            import esptool  # noqa: F401
        except Exception:
            self.skipTest("esptool 未安装")
        if any(p["device"].upper() == "COM99" for p in flash.list_serial_ports()):
            self.skipTest("COM99 存在，跳过错误端口测试")
        lines: list[str] = []
        with tempfile.TemporaryDirectory() as tmp:
            fw = Path(tmp) / "full.bin"
            fw.write_bytes(self._merged())
            rc = flash._flash_inprocess("COM99", fw, on_log=lines.append)
        self.assertNotEqual(rc, 0)
        self.assertTrue(any("COM99" in line for line in lines), lines)

    def test_list_serial_ports(self) -> None:
        try:
            ports = flash.list_serial_ports()
        except RuntimeError:
            self.skipTest("pyserial 未安装")
        self.assertIsInstance(ports, list)
        for p in ports:
            self.assertIn("device", p)
            self.assertIn("label", p)


class _StubAsrHandler(http.server.BaseHTTPRequestHandler):
    received: dict = {}

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length)
        _StubAsrHandler.received = {
            "path": self.path,
            "auth": self.headers.get("Authorization"),
            "content_type": self.headers.get("Content-Type", ""),
            "body": body,
        }
        payload = json.dumps({"text": "  你好 世界\n"}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args) -> None:  # noqa: D401
        return


class AsrTest(unittest.TestCase):
    def test_openai_compatible_request(self) -> None:
        server = http.server.HTTPServer(("127.0.0.1", 0), _StubAsrHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            port = server.server_address[1]
            wav = protocol.build_wav(b"\x00\x00" * 10)
            cfg = {
                "engine": "openai",
                "base_url": f"http://127.0.0.1:{port}/v1",
                "api_key": "sk-test",
                "model": "whisper-1",
                "language": "zh",
            }
            text = asr.transcribe(wav, cfg)
            self.assertEqual(text, "你好 世界")
            got = _StubAsrHandler.received
            self.assertEqual(got["path"], "/v1/audio/transcriptions")
            self.assertEqual(got["auth"], "Bearer sk-test")
            self.assertIn("multipart/form-data; boundary=", got["content_type"])
            self.assertIn(b'name="model"', got["body"])
            self.assertIn(b"whisper-1", got["body"])
            self.assertIn(b'name="language"', got["body"])
            self.assertIn(b'filename="audio.wav"', got["body"])
            self.assertIn(wav, got["body"])
        finally:
            server.shutdown()
            server.server_close()

    def test_openai_requires_key_for_remote(self) -> None:
        cfg = {"engine": "openai", "base_url": "https://example.com/v1", "api_key": ""}
        with self.assertRaises(asr.AsrError):
            asr.transcribe(b"RIFF", cfg)

    def test_command_engine(self) -> None:
        code = (
            "import sys, wave\n"
            "sys.stdout.reconfigure(encoding='utf-8')\n"
            "w = wave.open(sys.argv[1], 'rb')\n"
            "print('识别帧数', w.getnframes(), w.getframerate())\n"
        )
        wav = protocol.build_wav(b"\x00\x00" * 8)
        cfg = {"engine": "command", "command": [sys.executable, "-c", code, "{wav}"]}
        text = asr.transcribe(wav, cfg)
        self.assertEqual(text, "识别帧数 8 16000")

    def test_command_failure(self) -> None:
        cfg = {"engine": "command",
               "command": [sys.executable, "-c", "import sys; sys.stderr.write('boom'); sys.exit(3)"]}
        with self.assertRaises(asr.AsrError) as ctx:
            asr.transcribe(b"RIFF", cfg)
        self.assertIn("boom", str(ctx.exception))

    def test_unknown_engine(self) -> None:
        with self.assertRaises(asr.AsrError):
            asr.transcribe(b"RIFF", {"engine": "nope"})

    def test_effective_timeout_scales_with_wav_duration(self) -> None:
        wav = protocol.build_wav(b"\x00\x00" * 16000)  # 1 秒
        self.assertAlmostEqual(asr.wav_duration_s(wav), 1.0, places=2)
        self.assertEqual(asr.effective_timeout(wav, {"timeout_s": 120}), 120.0)
        long_wav = protocol.build_wav(b"\x00\x00" * (16000 * 100))  # 100 秒
        self.assertAlmostEqual(asr.effective_timeout(long_wav, {"timeout_s": 120}),
                               430.0, places=0)

    def test_traditional_to_simplified(self) -> None:
        converted = asr.to_simplified("這是一個測試")
        try:
            import opencc  # noqa: F401
        except ImportError:
            self.assertEqual(converted, "這是一個測試")
        else:
            self.assertEqual(converted, "这是一个测试")

    def test_command_result_converted_by_default(self) -> None:
        try:
            import opencc  # noqa: F401
        except ImportError:
            self.skipTest("opencc 未安装")
        code = "import sys; sys.stdout.reconfigure(encoding='utf-8'); print('這是一個測試')"
        cfg = {"engine": "command", "command": [sys.executable, "-c", code]}
        self.assertEqual(asr.transcribe(b"RIFF", cfg), "这是一个测试")
        cfg["to_simplified"] = False
        self.assertEqual(asr.transcribe(b"RIFF", cfg), "這是一個測試")


class InjectTest(unittest.TestCase):
    def test_non_windows_is_unsupported(self) -> None:
        if sys.platform == "win32":
            self.skipTest("Windows 平台执行真实剪贴板测试")
        self.assertEqual(inject.deliver_text("abc", True), "unsupported")

    @unittest.skipUnless(sys.platform == "win32", "仅 Windows 支持剪贴板测试")
    def test_windows_clipboard_roundtrip(self) -> None:
        try:
            inject.copy_to_clipboard("语音输入测试123")
            self.assertEqual(inject.get_clipboard_text(), "语音输入测试123")
        except OSError as exc:
            self.skipTest(f"当前会话无法访问剪贴板: {exc}")

    def test_undo_last_non_windows_unsupported(self) -> None:
        if sys.platform == "win32":
            self.skipTest("Windows 平台不下发真实 Ctrl+Z")
        with self.assertRaises(OSError):
            inject.undo_last()

    def test_send_enter_non_windows_unsupported(self) -> None:
        if sys.platform == "win32":
            self.skipTest("Windows 平台不下发真实回车")
        with self.assertRaises(OSError):
            inject.send_enter()


class ConfigTest(unittest.TestCase):
    def test_load_config_with_cli_override(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(
                json.dumps({"_说明": "x", "auto_paste": False,
                            "asr": {"engine": "command", "command": ["echo", "{wav}"]}}),
                encoding="utf-8",
            )
            cfg = voice_bridge.load_config(str(path))
            self.assertFalse(cfg["auto_paste"])
            self.assertEqual(cfg["asr"]["engine"], "command")
            # 未覆盖的默认值保留
            self.assertEqual(cfg["device_name"], protocol.DEFAULT_DEVICE_NAME)
            self.assertEqual(cfg["asr"]["language"], "zh")

            args = voice_bridge.build_parser().parse_args(
                ["--engine", "openai", "--device", "MicX", "--no-paste"]
            )
            voice_bridge.apply_args(cfg, args)
            self.assertEqual(cfg["asr"]["engine"], "openai")
            self.assertEqual(cfg["device_name"], "MicX")
            self.assertFalse(cfg["auto_paste"])

    def test_example_config_valid(self) -> None:
        example = TOOL_DIR / "config.example.json"
        data = json.loads(example.read_text(encoding="utf-8"))
        self.assertEqual(data["device_name"], protocol.DEFAULT_DEVICE_NAME)
        self.assertEqual(data["service_uuid"], protocol.SERVICE_UUID)
        self.assertIn("polish", data)
        self.assertEqual(data["polish"]["base_url"], "https://api.deepseek.com/v1")


class SettingsFormTest(unittest.TestCase):
    def test_form_roundtrip_and_save_preserves_comments(self) -> None:
        import settings as bridge_settings

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(
                json.dumps({"_说明": "keep", "device_name": "Old",
                            "asr": {"engine": "openai", "timeout_s": 30, "_extra": 1}}),
                encoding="utf-8",
            )
            cfg = voice_bridge.load_config(str(path))
            form = bridge_settings.cfg_to_form(cfg)
            self.assertEqual(form["engine"], "openai")
            self.assertEqual(form["timeout_s"], "30")
            form.update({
                "engine": "command",
                "command": '"whisper-cli" -m ggml-small.bin -f {wav}',
                "timeout_s": "bad",
                "auto_paste": False,
                "device_name": "  Mic2  ",
                "hotwords": " 烧录, 固件 ",
            })
            new_cfg = bridge_settings.form_to_cfg(form, cfg)
            self.assertEqual(new_cfg["device_name"], "Mic2")
            self.assertFalse(new_cfg["auto_paste"])
            self.assertEqual(new_cfg["hotwords"], "烧录, 固件")
            self.assertEqual(new_cfg["asr"]["engine"], "command")
            self.assertEqual(new_cfg["asr"]["timeout_s"], 30)
            self.assertEqual(new_cfg["asr"]["command"], form["command"])
            bridge_settings.save_config_file(new_cfg, path)
            raw = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(raw["_说明"], "keep")
            self.assertEqual(raw["asr"]["_extra"], 1)
            again = bridge_settings.cfg_to_form(voice_bridge.load_config(str(path)))
            self.assertEqual(again["command"], form["command"])
            self.assertEqual(again["timeout_s"], "30")
            self.assertEqual(again["hotwords"], "烧录, 固件")

    def test_command_list_conversion(self) -> None:
        import settings as bridge_settings

        text = bridge_settings.command_to_text(
            ["whisper-cli", "-m", "my model.bin", "-f", "{wav}"]
        )
        self.assertIn("{wav}", text)
        self.assertEqual(bridge_settings.command_to_text([]), "")
        self.assertEqual(bridge_settings.text_to_command("   "), [])
        self.assertEqual(bridge_settings.text_to_command("echo hi"), "echo hi")
        cfg = bridge_settings.form_to_cfg({"device_name": "", "engine": "weird"}, {"asr": {}})
        self.assertEqual(cfg["asr"]["engine"], "openai")
        self.assertEqual(cfg["device_name"], "FoloPassport-Mic")

    def test_polish_settings_roundtrip(self) -> None:
        import settings as bridge_settings

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(
                json.dumps({"_说明": "keep", "polish": {"_extra": 1}}), encoding="utf-8"
            )
            cfg = bridge_settings.form_to_cfg(
                {
                    "device_name": "Mic",
                    "engine": "command",
                    "polish_enabled": True,
                    "polish_base_url": "https://api.deepseek.com/v1",
                    "polish_api_key": " sk-xxx ",
                    "polish_model": "deepseek-chat",
                    "polish_timeout_s": "15",
                    "polish_prompt": " 只改错别字 ",
                },
                {"polish": {}},
            )
            self.assertTrue(cfg["polish"]["enabled"])
            self.assertEqual(cfg["polish"]["api_key"], "sk-xxx")
            self.assertEqual(cfg["polish"]["timeout_s"], 15)
            self.assertEqual(cfg["polish"]["prompt"], "只改错别字")
            bridge_settings.save_config_file(cfg, path)
            raw = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(raw["_说明"], "keep")
            self.assertEqual(raw["polish"]["_extra"], 1)
            again = bridge_settings.cfg_to_form(voice_bridge.load_config(str(path)))
            self.assertTrue(again["polish_enabled"])
            self.assertEqual(again["polish_api_key"], "sk-xxx")
            self.assertEqual(again["polish_prompt"], "只改错别字")
            self.assertEqual(again["polish_timeout_s"], "15")
            cleaned = bridge_settings.form_to_cfg({"polish_api_key": "api:sk-abc"}, {})
            self.assertEqual(cleaned["polish"]["api_key"], "sk-abc")


class _StubPolishHandler(http.server.BaseHTTPRequestHandler):
    received: dict = {}
    reply = "  你好，世界！ \n"
    status = 200

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length)
        _StubPolishHandler.received = {
            "path": self.path,
            "auth": self.headers.get("Authorization"),
            "content_type": self.headers.get("Content-Type", ""),
            "body": body,
        }
        if self.status == 200:
            payload = json.dumps(
                {"choices": [{"message": {"content": self.reply}}]}
            ).encode("utf-8")
        else:
            payload = b'{"error": {"message": "invalid key"}}'
        self.send_response(self.status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args) -> None:  # noqa: D401
        return


class PolishTest(unittest.TestCase):
    def _serve(self):
        _StubPolishHandler.status = 200
        _StubPolishHandler.reply = "  你好，世界！ \n"
        server = http.server.HTTPServer(("127.0.0.1", 0), _StubPolishHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        return server, server.server_address[1]

    def test_openai_compatible_request(self) -> None:
        server, port = self._serve()
        try:
            cfg = {
                "enabled": True,
                "base_url": f"http://127.0.0.1:{port}/v1",
                "api_key": "sk-polish",
                "model": "deepseek-chat",
                "prompt": "只改错别字",
            }
            text = polish.polish_text("嗯 今天 天气 怎摸样", cfg)
            self.assertEqual(text, "你好，世界！")
            got = _StubPolishHandler.received
            self.assertEqual(got["path"], "/v1/chat/completions")
            self.assertEqual(got["auth"], "Bearer sk-polish")
            self.assertIn("application/json", got["content_type"])
            body = json.loads(got["body"].decode("utf-8"))
            self.assertEqual(body["model"], "deepseek-chat")
            self.assertFalse(body["stream"])
            self.assertEqual(body["messages"][0]["role"], "system")
            self.assertEqual(body["messages"][0]["content"], "只改错别字")
            self.assertEqual(body["messages"][1], {"role": "user", "content": "嗯 今天 天气 怎摸样"})
        finally:
            server.shutdown()
            server.server_close()

    def test_strips_wrapping_quotes(self) -> None:
        server, port = self._serve()
        try:
            _StubPolishHandler.reply = "“今天天气怎么样？”"
            cfg = {"base_url": f"http://127.0.0.1:{port}/v1", "api_key": "k"}
            self.assertEqual(polish.polish_text("今天天气怎么样", cfg), "今天天气怎么样？")
        finally:
            server.shutdown()
            server.server_close()

    def test_requires_key_for_remote(self) -> None:
        cfg = {"base_url": "https://api.deepseek.com/v1", "api_key": ""}
        orig = {k: os.environ.pop(k, None) for k in
                ("VOICE_BRIDGE_POLISH_API_KEY", "DEEPSEEK_API_KEY", "OPENAI_API_KEY")}
        try:
            with self.assertRaises(polish.PolishError):
                polish.polish_text("你好", cfg)
        finally:
            for k, v in orig.items():
                if v is not None:
                    os.environ[k] = v

    def test_http_error(self) -> None:
        server, port = self._serve()
        try:
            _StubPolishHandler.status = 401
            cfg = {"base_url": f"http://127.0.0.1:{port}/v1", "api_key": "bad"}
            with self.assertRaises(polish.PolishError) as ctx:
                polish.polish_text("你好", cfg)
            self.assertIn("401", str(ctx.exception))
        finally:
            server.shutdown()
            server.server_close()

    def test_empty_text_passthrough(self) -> None:
        self.assertEqual(polish.polish_text("   ", {"base_url": "https://x.invalid/v1"}), "")


class BridgeEventTest(unittest.TestCase):
    def _run_bridge(self, transcribe_result):
        import asyncio
        import copy

        events: list[dict] = []
        cfg = copy.deepcopy(voice_bridge.DEFAULT_CONFIG)
        bridge = voice_bridge.Bridge(cfg, on_event=events.append)
        orig_tr, orig_deliver = asr.transcribe, inject.deliver_text
        if isinstance(transcribe_result, Exception):
            def fake_tr(_wav, _cfg):
                raise transcribe_result
        else:
            def fake_tr(_wav, _cfg):
                return transcribe_result
        asr.transcribe = fake_tr
        inject.deliver_text = lambda _text, _auto: "clipboard+paste"
        try:
            async def scenario():
                bridge.on_ctrl(None, b"REC_START 16000 16 1 adpcm")
                bridge.on_audio(None, bytes([protocol.FRAME_AUDIO, 0, 0, 0x70]))
                end = bytes([protocol.FRAME_END]) + struct.pack("<I", 2) + bytes([0])
                bridge.on_audio(None, end)
                await asyncio.sleep(0.1)
            asyncio.run(scenario())
        finally:
            asr.transcribe, inject.deliver_text = orig_tr, orig_deliver
        return bridge, events

    def test_recording_processing_result_events(self) -> None:
        _bridge, events = self._run_bridge("你好，世界")
        rec = [e for e in events if e["type"] == "recording"]
        self.assertTrue(rec[0]["active"])
        self.assertFalse(rec[-1]["active"])
        proc = [e for e in events if e["type"] == "processing"]
        self.assertTrue(proc[0]["active"])
        self.assertAlmostEqual(proc[0]["seconds"], 2 / protocol.AUDIO_SAMPLE_RATE)
        self.assertFalse(proc[-1]["active"])
        result = [e for e in events if e["type"] == "result"]
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["text"], "你好，世界")
        self.assertEqual(result[0]["delivery"], "clipboard+paste")
        self.assertIn("log", [e["type"] for e in events])

    def test_error_event(self) -> None:
        bridge, events = self._run_bridge(asr.AsrError("服务不可用"))
        errs = [e for e in events if e["type"] == "error"]
        self.assertEqual(len(errs), 1)
        self.assertIn("服务不可用", errs[0]["message"])
        self.assertFalse([e for e in events if e["type"] == "processing"][-1]["active"])
        self.assertIsNotNone(bridge.last_wav)

    def test_retry_last_reuses_wav(self) -> None:
        import asyncio
        import copy

        events: list[dict] = []
        bridge = voice_bridge.Bridge(
            copy.deepcopy(voice_bridge.DEFAULT_CONFIG), on_event=events.append
        )
        calls: list[bytes] = []
        orig_tr, orig_deliver = asr.transcribe, inject.deliver_text

        def fake_tr(wav, _cfg):
            calls.append(wav)
            return "重试文本"

        asr.transcribe = fake_tr
        inject.deliver_text = lambda _text, _auto: "clipboard"
        try:
            async def scenario():
                bridge.on_ctrl(None, b"REC_START 16000 16 1 adpcm")
                bridge.on_audio(None, bytes([protocol.FRAME_AUDIO, 0, 0, 0x70]))
                bridge.on_audio(
                    None,
                    bytes([protocol.FRAME_END]) + struct.pack("<I", 2) + bytes([0]),
                )
                await asyncio.sleep(0.05)
                await bridge.retry_last()
            asyncio.run(scenario())
        finally:
            asr.transcribe, inject.deliver_text = orig_tr, orig_deliver
        results = [e for e in events if e["type"] == "result"]
        self.assertEqual([r["text"] for r in results], ["重试文本", "重试文本"])
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0], calls[1])

    def _run_bridge_polish(self, fake_polish):
        import asyncio
        import copy

        events: list[dict] = []
        cfg = copy.deepcopy(voice_bridge.DEFAULT_CONFIG)
        cfg["polish"].update({"enabled": True, "api_key": "sk-test"})
        bridge = voice_bridge.Bridge(cfg, on_event=events.append)
        delivered: list[str] = []
        orig_tr, orig_deliver, orig_polish = (
            asr.transcribe, inject.deliver_text, polish.polish_text
        )
        asr.transcribe = lambda _wav, _cfg: "嗯 今天 天气 怎摸样"
        inject.deliver_text = lambda text, _auto: (delivered.append(text), "clipboard")[1]
        polish.polish_text = fake_polish
        try:
            async def scenario():
                bridge.on_ctrl(None, b"REC_START 16000 16 1 adpcm")
                bridge.on_audio(None, bytes([protocol.FRAME_AUDIO, 0, 0, 0x70]))
                bridge.on_audio(
                    None,
                    bytes([protocol.FRAME_END]) + struct.pack("<I", 2) + bytes([0]),
                )
                await asyncio.sleep(0.1)
            asyncio.run(scenario())
        finally:
            asr.transcribe, inject.deliver_text, polish.polish_text = (
                orig_tr, orig_deliver, orig_polish
            )
        return events, delivered

    def test_polish_applied_to_result(self) -> None:
        events, delivered = self._run_bridge_polish(
            lambda _text, _cfg: "今天天气怎么样？"
        )
        result = [e for e in events if e["type"] == "result"]
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["text"], "今天天气怎么样？")
        self.assertTrue(result[0].get("polished"))
        self.assertEqual(result[0].get("raw_text"), "嗯 今天 天气 怎摸样")
        self.assertEqual(delivered, ["今天天气怎么样？"])
        logs = "\n".join(e.get("message", "") for e in events if e["type"] == "log")
        self.assertIn("润色结果", logs)
        self.assertIn("识别原文", logs)
        stages = [e.get("stage") for e in events
                  if e["type"] == "processing" and e.get("stage")]
        self.assertIn("polish", stages)

    def test_polish_failure_keeps_raw_text(self) -> None:
        def boom(_text, _cfg):
            raise polish.PolishError("未配置润色 API Key")

        events, delivered = self._run_bridge_polish(boom)
        result = [e for e in events if e["type"] == "result"]
        self.assertEqual(result[0]["text"], "嗯 今天 天气 怎摸样")
        self.assertFalse(result[0].get("polished"))
        self.assertEqual(delivered, ["嗯 今天 天气 怎摸样"])
        logs = "\n".join(e.get("message", "") for e in events if e["type"] == "log")
        self.assertIn("润色失败", logs)

    def test_send_command_invokes_enter(self) -> None:
        import asyncio
        import copy

        events: list[dict] = []
        bridge = voice_bridge.Bridge(
            copy.deepcopy(voice_bridge.DEFAULT_CONFIG), on_event=events.append
        )
        bridge.last_delivery = "clipboard+paste"
        sends: list[bool] = []
        statuses: list[str] = []
        orig_send, orig_notify = inject.send_enter, bridge.notify_ctrl
        inject.send_enter = lambda: sends.append(True)

        async def fake_notify(text):
            statuses.append(text)

        bridge.notify_ctrl = fake_notify
        try:
            async def scenario():
                bridge.on_ctrl(None, b"SEND")
                await asyncio.sleep(0.1)
            asyncio.run(scenario())
        finally:
            inject.send_enter = orig_send
            bridge.notify_ctrl = orig_notify
        self.assertEqual(sends, [True])
        self.assertEqual(statuses, ["STATUS:已发送"])
        self.assertEqual(bridge.last_delivery, "")
        logs = "\n".join(e.get("message", "") for e in events if e["type"] == "log")
        self.assertIn("已按回车发送", logs)
        hints = [e.get("message") for e in events if e["type"] == "hint"]
        self.assertIn("已按回车发送消息", hints)

    def test_hotwords_appended_to_polish_prompt(self) -> None:
        import asyncio
        import copy

        events: list[dict] = []
        cfg = copy.deepcopy(voice_bridge.DEFAULT_CONFIG)
        cfg["hotwords"] = "烧录, 固件"
        cfg["polish"].update({"enabled": True, "api_key": "k"})
        bridge = voice_bridge.Bridge(cfg, on_event=events.append)
        seen: dict[str, str] = {}
        orig_tr, orig_deliver, orig_polish = (
            asr.transcribe, inject.deliver_text, polish.polish_text
        )
        asr.transcribe = lambda _wav, _cfg: "烧乌测试"
        inject.deliver_text = lambda _text, _auto: "clipboard"

        def fake_polish(text, pcfg):
            seen["prompt"] = str(pcfg.get("prompt", ""))
            return "烧录测试"

        polish.polish_text = fake_polish
        try:
            async def scenario():
                bridge.on_ctrl(None, b"REC_START 16000 16 1 adpcm")
                bridge.on_audio(None, bytes([protocol.FRAME_AUDIO, 0, 0, 0x70]))
                bridge.on_audio(
                    None,
                    bytes([protocol.FRAME_END]) + struct.pack("<I", 2) + bytes([0]),
                )
                await asyncio.sleep(0.1)
            asyncio.run(scenario())
        finally:
            asr.transcribe, inject.deliver_text, polish.polish_text = (
                orig_tr, orig_deliver, orig_polish
            )
        self.assertIn("烧录, 固件", seen.get("prompt", ""))
        self.assertIn("专业术语表", seen.get("prompt", ""))
        result = [e for e in events if e["type"] == "result"]
        self.assertEqual(result[0]["text"], "烧录测试")

    def test_send_text_chunks_to_device(self) -> None:
        import asyncio
        import copy

        class FakeClient:
            def __init__(self) -> None:
                self.is_connected = True
                self.writes: list[bytes] = []

            async def write_gatt_char(self, _uuid, data, response=True) -> None:
                self.writes.append(bytes(data))

        bridge = voice_bridge.Bridge(copy.deepcopy(voice_bridge.DEFAULT_CONFIG))
        client = FakeClient()
        bridge.client = client
        text = "（长文本）" + "今天天气很好。" * 40  # 855 字节，需要多片
        asyncio.run(bridge.send_text(text))
        self.assertGreaterEqual(len(client.writes), 2)
        self.assertTrue(client.writes[0].startswith(b"TEXT:"))
        for w in client.writes[1:]:
            self.assertTrue(w.startswith(b"MORE:"))
        self.assertTrue(all(len(w) <= 240 for w in client.writes))
        joined = b"".join(w[5:] for w in client.writes).decode("utf-8")
        self.assertEqual(joined, text)

        # 超出设备上限（1000 字节）时按 UTF-8 边界截断
        client.writes.clear()
        asyncio.run(bridge.send_text("字" * 500))
        joined = b"".join(w[5:] for w in client.writes).decode("utf-8")
        self.assertEqual(len(joined.encode("utf-8")), 999)
        self.assertEqual(len(joined), 333)

    def test_undo_command(self) -> None:
        import asyncio
        import copy

        events: list[dict] = []
        bridge = voice_bridge.Bridge(
            copy.deepcopy(voice_bridge.DEFAULT_CONFIG), on_event=events.append
        )
        bridge.last_delivery = "clipboard+paste"
        undos: list[bool] = []
        statuses: list[str] = []
        orig_undo, orig_notify = inject.undo_last, bridge.notify_ctrl
        inject.undo_last = lambda: undos.append(True)

        async def fake_notify(text):
            statuses.append(text)

        bridge.notify_ctrl = fake_notify
        try:
            async def scenario():
                bridge.on_ctrl(None, b"UNDO")
                await asyncio.sleep(0.1)
            asyncio.run(scenario())
        finally:
            inject.undo_last = orig_undo
            bridge.notify_ctrl = orig_notify
        self.assertEqual(undos, [True])
        self.assertEqual(statuses, ["STATUS:已撤销"])
        self.assertEqual(bridge.last_delivery, "")
        logs = "\n".join(e.get("message", "") for e in events if e["type"] == "log")
        self.assertIn("已撤销", logs)
        hints = [e.get("message") for e in events if e["type"] == "hint"]
        self.assertIn("已撤销电脑上最近一次粘贴", hints)

    def test_undo_without_paste(self) -> None:
        import asyncio
        import copy

        events: list[dict] = []
        bridge = voice_bridge.Bridge(
            copy.deepcopy(voice_bridge.DEFAULT_CONFIG), on_event=events.append
        )
        undos: list[bool] = []
        statuses: list[str] = []
        orig_undo, orig_notify = inject.undo_last, bridge.notify_ctrl
        inject.undo_last = lambda: undos.append(True)

        async def fake_notify(text):
            statuses.append(text)

        bridge.notify_ctrl = fake_notify
        try:
            async def scenario():
                bridge.on_ctrl(None, b"UNDO")
                await asyncio.sleep(0.1)
            asyncio.run(scenario())
        finally:
            inject.undo_last = orig_undo
            bridge.notify_ctrl = orig_notify
        self.assertEqual(undos, [])
        self.assertEqual(statuses, ["STATUS:没有可撤销的粘贴"])
        hints = [e.get("message") for e in events if e["type"] == "hint"]
        self.assertIn("没有可撤销的粘贴内容", hints)

    def test_save_audio_dir(self) -> None:
        import asyncio
        import copy

        events: list[dict] = []
        cfg = copy.deepcopy(voice_bridge.DEFAULT_CONFIG)
        orig_tr, orig_deliver = asr.transcribe, inject.deliver_text
        asr.transcribe = lambda _wav, _cfg: "文本"
        inject.deliver_text = lambda _text, _auto: "clipboard"
        try:
            with tempfile.TemporaryDirectory() as tmp:
                cfg["save_audio_dir"] = tmp
                bridge = voice_bridge.Bridge(cfg, on_event=events.append)
                try:
                    async def scenario():
                        bridge.on_ctrl(None, b"REC_START 16000 16 1 adpcm")
                        bridge.on_audio(None, bytes([protocol.FRAME_AUDIO, 0, 0, 0x70]))
                        bridge.on_audio(
                            None,
                            bytes([protocol.FRAME_END]) + struct.pack("<I", 2) + bytes([0]),
                        )
                        await asyncio.sleep(0.1)
                    asyncio.run(scenario())
                finally:
                    asr.transcribe, inject.deliver_text = orig_tr, orig_deliver
                files = list(Path(tmp).glob("*.wav"))
                self.assertEqual(len(files), 1)
                self.assertGreater(files[0].stat().st_size, 44)
        finally:
            asr.transcribe, inject.deliver_text = orig_tr, orig_deliver


class GuiSmokeTest(unittest.TestCase):
    def test_gui_flow_without_bluetooth(self) -> None:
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
            config_path = Path(tmp) / "config.json"
            app = gui.App(root, config_path)
            try:
                root.update()
                self.assertEqual(app.state_label.cget("text"), "未启动")
                app._handle_event({"type": "state", "state": "connected", "detail": "Mic"})
                app._handle_event({"type": "recording", "active": True})
                self.assertEqual(app.state_label.cget("text"), "正在聆听…")
                app._handle_event({"type": "recording", "active": False})
                app._handle_event({"type": "processing", "active": True, "seconds": 1.5})
                self.assertEqual(app.state_label.cget("text"), "正在识别…")
                app._handle_event({"type": "processing", "active": True, "stage": "polish"})
                self.assertEqual(app.state_label.cget("text"), "正在润色…")
                app._handle_event({"type": "processing", "active": False})
                app._handle_event({"type": "result", "text": "测试成功", "elapsed": 0.5,
                                   "delivery": "clipboard", "polished": True})
                app._handle_event({"type": "hint", "message": "已撤销电脑上最近一次粘贴"})
                self.assertEqual(app.hint_label.cget("text"), "已撤销电脑上最近一次粘贴")
                root.update()
                self.assertEqual(app.last_text, "测试成功")
                self.assertEqual(len(app.tree.get_children()), 1)
                self.assertEqual(app.state_label.cget("text"), "已连接")
                app._on_devices([{"name": "FoloPassport-Mic", "address": "AA",
                                  "rssi": -40, "match": True}])
                self.assertEqual(app.var_device.get(), "FoloPassport-Mic")
                app.var_model.set("my-model")
                app.var_engine.set("command")
                app.var_command.set("whisper-cli -f {wav}")
                app.var_polish_enabled.set(True)
                app.var_polish_api_key.set("sk-test")
                app._on_polish_change()
                app._save_settings()
                saved = voice_bridge.load_config(str(config_path))
                self.assertEqual(saved["asr"]["engine"], "command")
                self.assertEqual(saved["asr"]["command"], "whisper-cli -f {wav}")
                self.assertEqual(saved["asr"]["model"], "my-model")
                self.assertTrue(saved["polish"]["enabled"])
                self.assertEqual(saved["polish"]["api_key"], "sk-test")
                self.assertTrue(hasattr(app, "flash_btn"))
                default_fw = flash.default_firmware_path()
                if default_fw.is_file():
                    self.assertEqual(app.var_flash_fw.get(), str(default_fw))
                app._clear_history()
                self.assertEqual(len(app.tree.get_children()), 0)
                app._copy_text("abc", "测试")
                if sys.platform == "win32":
                    try:
                        self.assertEqual(root.clipboard_get(), "abc")
                    except tk.TclError:
                        pass
            finally:
                try:
                    root.destroy()
                except Exception:  # noqa: BLE001
                    pass


if __name__ == "__main__":
    unittest.main(verbosity=2)
