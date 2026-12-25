"""识别后文本翻译：双向自动（中文→英文，其他语言→简体中文），复用 polish 的 OpenAI 兼容接口配置。"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request

import asr


class TranslateError(RuntimeError):
    """翻译失败（未配置密钥、网络错误、服务返回错误等）。"""


DEFAULT_BASE_URL = "https://api.deepseek.com/v1"
DEFAULT_MODEL = "deepseek-chat"
_CJK_RE = re.compile(r"[㐀-䶿一-鿿]")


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


def detect_target(text: str) -> str:
    """双向自动：含中文译成英文，否则译成简体中文。"""
    return "英文" if _CJK_RE.search(text or "") else "简体中文"


def build_prompt(text: str, hotwords: str = "") -> str:
    target = detect_target(text)
    prompt = (
        f"你是翻译引擎。请把用户输入翻译成{target}。"
        "只输出译文，不要解释、不要复述原文、不要加引号；保留专有名词、数字和单位；"
        "识别文本如有明显的同音错别字，请按上下文改正后再翻译。"
    )
    hotwords = (hotwords or "").strip()
    if hotwords:
        prompt += f" 专业术语表（译文中请使用这些术语的正确写法）：{hotwords}。"
    return prompt


def translate_text(text: str, cfg: dict, hotwords: str = "") -> str:
    """调用 OpenAI 兼容接口翻译文本；失败抛出 TranslateError。"""
    text = (text or "").strip()
    if not text:
        return text
    base = (cfg.get("base_url") or DEFAULT_BASE_URL).strip().rstrip("/")
    url = base + "/chat/completions"
    key = _api_key(cfg)
    if not key and not _is_local_url(url):
        raise TranslateError(
            "未配置翻译接口 API Key（在设置页或 config.json 的 polish.api_key，"
            "或环境变量 DEEPSEEK_API_KEY / VOICE_BRIDGE_POLISH_API_KEY 中设置）"
        )
    payload = {
        "model": (cfg.get("model") or DEFAULT_MODEL).strip(),
        "messages": [
            {"role": "system", "content": build_prompt(text, hotwords)},
            {"role": "user", "content": text},
        ],
        "temperature": 0.1,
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
        raise TranslateError(f"翻译接口返回 HTTP {exc.code}: {detail}") from exc
    except Exception as exc:  # noqa: BLE001
        raise TranslateError(f"无法连接翻译接口: {exc}") from exc

    try:
        data = json.loads(raw)
        content = data["choices"][0]["message"]["content"]
    except (json.JSONDecodeError, KeyError, IndexError, TypeError) as exc:
        raise TranslateError(f"翻译接口返回格式异常: {raw[:200]}") from exc
    result = asr.normalize_text(str(content or ""))
    quote_pairs = {'"': '"', "'": "'", "“": "”", "‘": "’", "「": "」", "『": "』"}
    if len(result) >= 2 and quote_pairs.get(result[0]) == result[-1]:
        result = result[1:-1].strip()
    if not result:
        raise TranslateError("翻译返回为空")
    return result
