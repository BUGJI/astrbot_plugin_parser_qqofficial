"""纯文本 / Markdown 辅助函数，不依赖 AstrBot。"""

from __future__ import annotations

import re
import unicodedata

MAX_MESSAGE_CHARS = 1800
"""单条 Markdown 文本的保守长度上限。"""

_SAFE_INLINE = str.maketrans(
    {
        "\\": "＼",
        "`": "＇",
        "*": "＊",
        "_": "＿",
        "~": "～",
        "[": "［",
        "]": "］",
        "<": "＜",
        ">": "＞",
        "#": "＃",
    }
)

_MD_LINK = re.compile(r"!?\[([^\]]*)\]\(([^)]+)\)")
_MD_BOLD = re.compile(r"\*\*(.+?)\*\*|__(.+?)__")
_MD_HEADING = re.compile(r"^#{1,6}\s*", re.MULTILINE)
_MD_QUOTE = re.compile(r"^>\s?", re.MULTILINE)
_MD_HR = re.compile(r"^\s*[-*_]{3,}\s*$", re.MULTILINE)
_MD_BULLET = re.compile(r"^(\s*)[-*+]\s+", re.MULTILINE)


def safe_inline(text: object | None) -> str:
    """把可能破坏 Markdown 的字符替换成全角近似字符。"""
    return str(text or "").translate(_SAFE_INLINE)


def display_width(text: str) -> int:
    """按终端显示宽度估算字符串宽度，中文/全角字符记 2。"""
    width = 0
    for char in text:
        width += 2 if unicodedata.east_asian_width(char) in {"W", "F"} else 1
    return width


def clip_display(text: str, limit: int) -> str:
    """按显示宽度截断，超出部分用省略号代替。"""
    if limit <= 0:
        return ""
    if display_width(text) <= limit:
        return text
    result: list[str] = []
    width = 0
    for char in text:
        char_width = 2 if unicodedata.east_asian_width(char) in {"W", "F"} else 1
        if width + char_width > max(1, limit - 1):
            break
        result.append(char)
        width += char_width
    return "".join(result) + "…"


def strip_markdown(text: str) -> str:
    """把常用的 Markdown 标记转成纯文本，用于发送失败时回退。"""
    value = _MD_LINK.sub(lambda match: match.group(1) or match.group(2), text)
    value = _MD_BOLD.sub(lambda match: match.group(1) or match.group(2), value)
    value = _MD_HEADING.sub("", value)
    value = _MD_QUOTE.sub("", value)
    value = _MD_HR.sub("——", value)
    value = _MD_BULLET.sub(lambda match: f"{match.group(1)}· ", value)
    return value.replace("`", "").strip()
