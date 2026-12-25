"""识别结果润色后端：调用 DeepSeek / OpenAI 兼容的 /chat/completions 接口。"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request

import asr


class PolishError(RuntimeError):
    """润色失败（未配置密钥、网络错误、服务返回错误等）。"""


DEFAULT_BASE_URL = "https://api.deepseek.com/v1"
DEFAULT_MODEL = "deepseek-chat"
DEFAULT_PROMPT = (
    "你是语音输入的文字润色助手。请修正语音识别结果中的错别字、同音字/近音字错误"
    "（例如“测效”“测销”应为“撤销”）、标点符号，并去掉明显的重复和语气词冗余。"
    "必须结合上下文纠正明显的错别字，即使读音相近也要改成正确的词；"
    "如果原词本身也是常见词，但按上下文应为专业术语表中的术语，同样按术语表替换；"
    "保留原意和说话人的口吻，不扩写、不回答问题、不添加解释。只输出润色后的文本。"
)


def _api_key(cfg: dict) -> str:
    return (
        cfg.get("api_key")
        or os.environ.get("VOICE_BRIDGE_POLISH_API_KEY")
        or os.environ.get("DEEPSEEK_API_KEY")
        or os.environ.get("OPENAI_API_KEY")
        or ""
    )


def _is_local_url(url: str) -> bool:
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    return host in ("localhost", "127.0.0.1", "::1")


def polish_text(text: str, cfg: dict) -> str:
    """调用 OpenAI 兼容接口润色文本；未启用或文本为空时原样返回。"""
    text = (text or "").strip()
    if not text:
        return text
    base = (cfg.get("base_url") or DEFAULT_BASE_URL).strip().rstrip("/")
    url = base + "/chat/completions"
    key = _api_key(cfg)
    if not key and not _is_local_url(url):
        raise PolishError(
            "未配置润色 API Key（在设置页或 config.json 的 polish.api_key，"
            "或环境变量 DEEPSEEK_API_KEY / VOICE_BRIDGE_POLISH_API_KEY 中设置）"
        )
    prompt = (cfg.get("prompt") or "").strip() or DEFAULT_PROMPT
    payload = {
        "model": (cfg.get("model") or DEFAULT_MODEL).strip(),
        "messages": [
            {"role": "system", "content": prompt},
            {"role": "user", "content": text},
        ],
        "temperature": 0.2,
        "stream": False,
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        method="POST",
    )
    req.add_header("Content-Type", "application/json")
    if key:
        req.add_header("Authorization", f"Bearer {key}")
    timeout = float(cfg.get("timeout_s") or 20)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:300]
        raise PolishError(f"润色接口返回 HTTP {exc.code}: {detail}") from exc
    except Exception as exc:  # noqa: BLE001
        raise PolishError(f"无法连接润色接口: {exc}") from exc

    try:
        data = json.loads(raw)
        content = data["choices"][0]["message"]["content"]
    except (json.JSONDecodeError, KeyError, IndexError, TypeError) as exc:
        raise PolishError(f"润色接口返回格式异常: {raw[:200]}") from exc
    result = asr.normalize_text(str(content or ""))
    # 去掉模型偶尔包裹在文本外的成对引号
    quote_pairs = {'"': '"', "'": "'", "“": "”", "‘": "’", "「": "」", "『": "』"}
    if len(result) >= 2 and quote_pairs.get(result[0]) == result[-1]:
        result = result[1:-1].strip()
    if not result:
        raise PolishError("润色返回为空")
    return result
