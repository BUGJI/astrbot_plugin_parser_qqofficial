"""群聊隐私脱敏工具。

只处理「展示给群成员」的正文与账号标识，以及写进日志的 URL / 敏感键值；
解析用的公开链接（``ParseResult.url``）、媒体直链和按钮回调保持原样。
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import parse_qsl, urlsplit, urlunsplit

from .data import GraphicsContent, ParseResult, TextContent

_URL_RE = re.compile(
    r"https?://[A-Za-z0-9\-._~:/?#\[\]@!$&'()*+,;=%]+",
    re.IGNORECASE,
)

_PHONE_RE = re.compile(r"(?<!\d)(1[3-9]\d{9})(?!\d)")
_EMAIL_RE = re.compile(
    r"(?<![\w.+-])([A-Za-z0-9._%+-]+)@([A-Za-z0-9.-]+\.[A-Za-z]{2,})(?![\w.-])"
)
_ID_CARD_RE = re.compile(r"(?<!\d)(\d{17}[\dXx])(?!\d)")
_QQ_RE = re.compile(r"(?i)(QQ|扣扣|企鹅|q号)\s*[:：]?\s*([1-9]\d{4,10})(?!\d)")
_WECHAT_RE = re.compile(
    r"(?i)(?<![A-Za-z])(微信|wechat|vx|v信|weixin)(?![A-Za-z])"
    r"\s*[:：]?\s*([A-Za-z][-_A-Za-z0-9]{5,19})(?![-_A-Za-z0-9])"
)

_ID_CARD_WEIGHTS = (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)
_ID_CARD_CHECK = "10X98765432"

_SECRET_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9_])"
    r"([\"']?)(token|access_token|refresh_token|cookie|set-cookie|secret|password|"
    r"passwd|sessionid|session_id|sessdata|music_u|authorization|api_key|apikey|"
    r"sign|signature|mstoken|ttwid|odin_tt|openid|unionid|uid|uin|key|bili_jct|"
    r"dedeuserid|csrf|s_id|sid|ltuid|ltoken|web_session|a1)"
    r"([\"']?\s*[:=]\s*)"
    r"(\"[^\"]*\"|'[^']*'|[^&\s,;}]+)"
)

_LOG_REDACTION = True


def configure_log_redaction(enabled: bool) -> None:
    """由插件配置控制是否在日志里做脱敏。"""
    global _LOG_REDACTION
    _LOG_REDACTION = bool(enabled)


def _flag(cfg: Any, key: str, default: bool = True) -> bool:
    if cfg is None:
        return default
    return bool(getattr(cfg, key, default))


def enabled_for_scene(cfg: Any, scene: str) -> bool:
    """正文脱敏是否对当前场景生效。"""
    if cfg is None or not _flag(cfg, "enabled"):
        return False
    if _flag(cfg, "group_only", True) and scene != "group":
        return False
    return True


def account_ids_for_scene(cfg: Any, scene: str) -> bool:
    """号池 UID 是否需要在当前场景打码。"""
    if cfg is None or not _flag(cfg, "mask_account_ids"):
        return False
    return scene == "group"


def _truncate(text: str, limit: int) -> str:
    if limit <= 0 or len(text) <= limit:
        return text
    return text[: max(0, limit - 1)] + "…"


def _mask_value(value: str, head: int, tail: int) -> str:
    value = str(value or "")
    if not value:
        return value
    if len(value) <= head + tail:
        return f"{value[:1]}***"
    return f"{value[:head]}***{value[-tail:]}"


def mask_account_id(value: Any) -> str:
    """账号 UID / id 中段打码，例如 ``123***678``。"""
    text = str(value or "")
    if not text:
        return text
    if len(text) <= 4:
        return f"{text[:1]}***"
    if len(text) <= 8:
        return f"{text[:2]}***{text[-2:]}"
    return f"{text[:3]}***{text[-3:]}"


def _mask_phone(value: str) -> str:
    return f"{value[:3]}****{value[-4:]}"


def _mask_email(local: str, domain: str) -> str:
    if len(local) <= 2:
        masked = f"{local[:1]}***"
    else:
        masked = f"{local[:2]}***"
    return f"{masked}@{domain}"


def _valid_id_card(value: str) -> bool:
    if len(value) != 18:
        return False
    try:
        total = sum(int(value[index]) * _ID_CARD_WEIGHTS[index] for index in range(17))
    except (TypeError, ValueError):
        return False
    return _ID_CARD_CHECK[total % 11].upper() == value[-1].upper()


def _mask_id_card(value: str) -> str:
    return f"{value[:6]}{'*' * 8}{value[-4:]}"


def _mask_plain_text(text: str, cfg: Any) -> str:
    if _flag(cfg, "mask_id_card"):
        text = _ID_CARD_RE.sub(
            lambda match: (
                _mask_id_card(match.group(1))
                if _valid_id_card(match.group(1))
                else match.group(0)
            ),
            text,
        )
    if _flag(cfg, "mask_email"):
        text = _EMAIL_RE.sub(
            lambda match: _mask_email(match.group(1), match.group(2)),
            text,
        )
    if _flag(cfg, "mask_phone"):
        text = _PHONE_RE.sub(lambda match: _mask_phone(match.group(1)), text)
    if _flag(cfg, "mask_qq"):
        text = _QQ_RE.sub(
            lambda match: (
                f"{match.group(1)} {_mask_value(match.group(2), 2, 2)}"
            ),
            text,
        )
    if _flag(cfg, "mask_wechat"):
        text = _WECHAT_RE.sub(
            lambda match: (
                f"{match.group(1)} {_mask_value(match.group(2), 2, 2)}"
            ),
            text,
        )
    return text


def mask_pii(text: Any, cfg: Any = None) -> Any:
    """对正文做 PII 打码；文本里的 URL 原样保留，避免破坏链接。"""
    if not isinstance(text, str) or not text:
        return text

    pieces: list[str] = []
    last = 0
    for match in _URL_RE.finditer(text):
        pieces.append(_mask_plain_text(text[last : match.start()], cfg))
        pieces.append(match.group(0))
        last = match.end()
    pieces.append(_mask_plain_text(text[last:], cfg))
    return "".join(pieces)


def _mask_content(content: Any, cfg: Any, seen: set[int]) -> None:
    if content is None or id(content) in seen:
        return
    seen.add(id(content))
    if isinstance(content, TextContent):
        content.text = mask_pii(content.text, cfg)
    elif isinstance(content, GraphicsContent):
        content.text = mask_pii(content.text, cfg)
        content.alt = mask_pii(content.alt, cfg)


def redact_parse_result(result: ParseResult | None, cfg: Any = None) -> None:
    """就地脱敏解析结果的展示文本；不修改 url、媒体 URL 或作者昵称。"""
    if result is None:
        return
    _redact_result(result, cfg, set())


def _redact_result(
    result: ParseResult,
    cfg: Any,
    seen: set[int],
) -> None:
    result.title = mask_pii(result.title, cfg)
    result.text = mask_pii(result.text, cfg)
    if isinstance(result.extra, dict):
        info = result.extra.get("info")
        if isinstance(info, str):
            result.extra["info"] = mask_pii(info, cfg)

    for content in result.contents:
        _mask_content(content, cfg, seen)
    for group in result.send_groups:
        for content in group.contents:
            _mask_content(content, cfg, seen)
    if result.repost is not None:
        _redact_result(result.repost, cfg, seen)


def safe_url(url: Any, *, keep_path: bool = True, limit: int = 300) -> str:
    """日志用 URL：去掉 fragment，query 只保留参数名，值统一打码。"""
    value = str(url or "").strip()
    if not value:
        return value
    try:
        parts = urlsplit(value)
        if not parts.scheme or not parts.netloc:
            return _truncate(value, limit)

        netloc = parts.netloc
        if "@" in netloc:
            netloc = f"***@{netloc.rsplit('@', 1)[1]}"

        path = parts.path
        if not keep_path:
            path = "/…"
        elif len(path) > 80:
            path = f"{path[:77]}…"

        if parts.query:
            keys = dict.fromkeys(
                key for key, _ in parse_qsl(parts.query, keep_blank_values=True) if key
            )
            query = "&".join(f"{key}=***" for key in keys)
        else:
            query = ""

        return _truncate(
            urlunsplit((parts.scheme, netloc, path, query, "")),
            limit,
        )
    except Exception:
        return _truncate(value, limit)


def redact_urls(text: str, *, keep_path: bool = True, limit: int = 300) -> str:
    return _URL_RE.sub(
        lambda match: safe_url(match.group(0), keep_path=keep_path, limit=limit),
        text,
    )


def _redact_secrets(text: str) -> str:
    def replace(match: re.Match[str]) -> str:
        value = match.group(4)
        quote = '"' if value.startswith('"') else "'" if value.startswith("'") else ""
        return f"{match.group(1)}{match.group(2)}{match.group(3)}{quote}***{quote}"

    return _SECRET_RE.sub(replace, text)


def safe_log(
    value: Any,
    *,
    limit: int = 200,
    keep_path: bool = True,
) -> str:
    """把任意日志值转成可安全外发的文本：脱 URL、脱敏感键值、脱 PII。"""
    try:
        text = value if isinstance(value, str) else repr(value)
    except Exception:
        text = str(value)
    if not _LOG_REDACTION:
        return _truncate(text, limit)
    return safe_display(text, limit=limit, keep_path=keep_path)


def safe_display(
    value: Any,
    *,
    limit: int = 200,
    keep_path: bool = True,
) -> str:
    """群聊里展示错误信息等动态文本时使用的脱敏版本。"""
    try:
        text = value if isinstance(value, str) else str(value)
    except Exception:
        text = ""
    text = redact_urls(text, keep_path=keep_path, limit=max(limit, 80))
    text = _redact_secrets(text)
    text = mask_pii(text, None)
    return _truncate(text, limit)
