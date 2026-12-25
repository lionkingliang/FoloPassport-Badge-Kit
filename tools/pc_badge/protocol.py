"""FoloPassport BLE 语音输入协议（纯标准库，可单独单元测试）。

与固件 main/app_logic.c 保持一致：
  - 服务/特征 UUID
  - 音频通知帧：[type=0xA1][seq u16 LE][IMA ADPCM 数据...]
  - 结束帧：  [type=0xA2][总采样数 u32 LE][原因 u8]
  - 控制命令：TEXT:<识别文本首片> / MORE:<后续分片> / STATUS:<状态> / STATUS:ERR:<错误>
  - 设备 → 电脑 通知文本：REC_START 16000 16 1 adpcm / REC_END <采样数> / REC_ABORT / SEND / UNDO
"""

from __future__ import annotations

import io
import struct
import wave

SERVICE_UUID = "5a1b0001-7c3e-4f2a-9b6d-1a2b3c4d5e6f"
CTRL_CHAR_UUID = "5a1b0002-7c3e-4f2a-9b6d-1a2b3c4d5e6f"
AUDIO_CHAR_UUID = "5a1b0003-7c3e-4f2a-9b6d-1a2b3c4d5e6f"
DEFAULT_DEVICE_NAME = "FoloPassport-Mic"

AUDIO_SAMPLE_RATE = 16000
AUDIO_CHANNELS = 1
AUDIO_SAMPLE_WIDTH = 2

FRAME_AUDIO = 0xA1
FRAME_END = 0xA2
FRAME_HEADER = 3
END_FRAME_LEN = 6
CTRL_MAX_TEXT_BYTES = 180
DEVICE_TEXT_MAX_BYTES = 1000   # 回传设备的完整文本上限（固件 result 缓冲 1024 字节）
TEXT_CHUNK_BYTES = 180         # 每片原始 UTF-8 字节上限（消息总长 ≤185，适配 ATT MTU 256）

_INDEX_TABLE = (-1, -1, -1, -1, 2, 4, 6, 8, -1, -1, -1, -1, 2, 4, 6, 8)
_STEP_TABLE = (
    7, 8, 9, 10, 11, 12, 13, 14, 16, 17,
    19, 21, 23, 25, 28, 31, 34, 37, 41, 45,
    50, 55, 60, 66, 73, 80, 88, 97, 107, 118,
    130, 143, 157, 173, 190, 209, 230, 253, 279, 307,
    337, 371, 408, 449, 494, 544, 598, 658, 724, 796,
    876, 963, 1060, 1166, 1282, 1411, 1552, 1707, 1878, 2066,
    2272, 2499, 2749, 3024, 3327, 3660, 4026, 4428, 4871, 5358,
    5894, 6484, 7132, 7845, 8630, 9493, 10442, 11487, 12635, 13899,
    15289, 16818, 18500, 20350, 22385, 24623, 27086, 29794, 32767,
)


class AdpcmDecoder:
    """IMA ADPCM 解码器（state 跨音频帧连续）。"""

    def __init__(self) -> None:
        self.predictor = 0
        self.index = 0

    def reset(self) -> None:
        self.predictor = 0
        self.index = 0

    def decode(self, data: bytes) -> bytes:
        out = bytearray(len(data) * 4)
        pos = 0
        predictor = self.predictor
        index = self.index
        for byte in data:
            for nibble in (byte & 0x0F, (byte >> 4) & 0x0F):
                step = _STEP_TABLE[index]
                vpdiff = step >> 3
                if nibble & 4:
                    vpdiff += step
                if nibble & 2:
                    vpdiff += step >> 1
                if nibble & 1:
                    vpdiff += step >> 2
                predictor += -vpdiff if nibble & 8 else vpdiff
                if predictor > 32767:
                    predictor = 32767
                elif predictor < -32768:
                    predictor = -32768
                index += _INDEX_TABLE[nibble]
                if index < 0:
                    index = 0
                elif index > 88:
                    index = 88
                struct.pack_into("<h", out, pos, predictor)
                pos += 2
        self.predictor = predictor
        self.index = index
        return bytes(out)


def parse_audio_frame(frame: bytes) -> tuple[str, int, object]:
    """解析一帧音频通知。

    返回 (kind, a, b)：
      - ("audio", seq, payload: bytes)
      - ("end", total_samples, reason)
      - ("unknown", frame_type, payload: bytes)
    """
    if len(frame) < FRAME_HEADER:
        return ("unknown", -1, b"")
    ftype = frame[0]
    seq = frame[1] | (frame[2] << 8)
    payload = bytes(frame[FRAME_HEADER:])
    if ftype == FRAME_AUDIO:
        return ("audio", seq, payload)
    if ftype == FRAME_END and len(frame) >= END_FRAME_LEN:
        samples = struct.unpack_from("<I", frame, 1)[0]
        return ("end", samples, frame[5])
    return ("unknown", ftype, payload)


def build_wav(pcm: bytes, rate: int = AUDIO_SAMPLE_RATE, channels: int = AUDIO_CHANNELS,
              sample_width: int = AUDIO_SAMPLE_WIDTH) -> bytes:
    """把 16-bit 小端单声道 PCM 封装为 WAV 字节串。"""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav:
        wav.setnchannels(channels)
        wav.setsampwidth(sample_width)
        wav.setframerate(rate)
        wav.writeframes(pcm)
    return buf.getvalue()


def truncate_utf8(text: str, max_bytes: int) -> str:
    """按 UTF-8 字符边界截断到不超过 max_bytes 字节。"""
    raw = text.encode("utf-8")
    if len(raw) <= max_bytes:
        return text
    return raw[:max_bytes].decode("utf-8", errors="ignore")


class VoiceSession:
    """把连续的通知帧组装成一次录音会话；结束帧到达时返回完整 WAV。"""

    def __init__(self) -> None:
        self.decoder = AdpcmDecoder()
        self.pcm = bytearray()
        self.samples = 0
        self.active = False
        self.last_seq: int | None = None
        self.dropped = 0

    def start(self) -> None:
        self.decoder.reset()
        self.pcm.clear()
        self.samples = 0
        self.active = True
        self.last_seq = None
        self.dropped = 0

    def feed(self, frame: bytes) -> bytes | None:
        kind, a, b = parse_audio_frame(frame)
        if kind == "audio":
            if not self.active:
                self.start()
            seq = int(a)
            payload = b if isinstance(b, bytes) else b""
            if self.last_seq is not None and seq != ((self.last_seq + 1) & 0xFFFF):
                self.dropped += 1
            self.last_seq = seq
            self.pcm.extend(self.decoder.decode(payload))
            self.samples += len(payload) * 2
            return None
        if kind == "end":
            if not self.active:
                return None
            wav = build_wav(bytes(self.pcm))
            self.active = False
            return wav
        return None
