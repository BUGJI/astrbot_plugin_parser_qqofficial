"""登录 / 账号池的 Markdown 展示层。

只负责把结构化数据渲染成紧凑文本，不直接发送消息。
"""

from __future__ import annotations

import time
from dataclasses import dataclass

from ..accounts.models import DISABLED, INVALID, AccountRecord
from ..accounts.pool import CheckOutcome, PoolSnapshot
from ..privacy import mask_account_id, mask_pii, redact_urls
from ..text import clip_display, safe_inline
from .base import LoginStatus

PAGE_SIZE = 10
"""账号列表每页数量。"""

_MAX_NAME_WIDTH = 18
_MAX_UID_WIDTH = 16
_MAX_REASON_WIDTH = 36
_MAX_STATUS_PROBLEMS = 3
_MAX_CHECK_PROBLEMS = 10

_STATE_META = {
    "active": ("🟢", "可用"),
    "cooldown": ("🟡", "冷却"),
    "invalid": ("🔴", "失效"),
    "disabled": ("⚪", "已禁用"),
}
_COUNT_ORDER = ("active", "cooldown", "invalid", "disabled")


@dataclass(slots=True)
class StatusSection:
    """一个平台的登录状态与号池快照。"""

    display: str
    login: LoginStatus | None
    pool: PoolSnapshot | None


def _one_line(text: object | None) -> str:
    return safe_inline(" ".join(str(text or "").split()))


def _safe_detail(text: object | None, limit: int) -> str:
    value = redact_urls(_one_line(text), limit=max(limit, 80))
    return clip_display(mask_pii(value, None), limit)


def _account_state(account: AccountRecord, now: float) -> tuple[str, str, str]:
    if account.status == INVALID:
        return "invalid", "🔴", "失效"
    if account.status == DISABLED:
        return "disabled", "⚪", "已禁用"
    if account.cooldown_until > now:
        remaining = max(1, int(account.cooldown_until - now))
        return "cooldown", "🟡", f"冷却 {remaining}s"
    return "active", "🟢", "可用"


def _count_states(accounts: list[AccountRecord], now: float) -> dict[str, int]:
    counts = {key: 0 for key in _COUNT_ORDER}
    for account in accounts:
        state, _, _ = _account_state(account, now)
        counts[state] = counts.get(state, 0) + 1
    return counts


def _counts_line(counts: dict[str, int], *, include_zero: bool = False) -> str:
    parts: list[str] = []
    for key in _COUNT_ORDER:
        count = counts.get(key, 0)
        if not count and not include_zero:
            continue
        icon, label = _STATE_META[key]
        parts.append(f"{icon} {label} {count}")
    return " ｜ ".join(parts) or "🟢 可用 0"


def _identity(account: AccountRecord, *, mask_ids: bool = False) -> str:
    uid_raw = str(account.uid or account.id or "")
    name_raw = str(account.nickname or "")
    if not name_raw:
        name_raw = mask_account_id(uid_raw) if mask_ids else uid_raw
    elif mask_ids and name_raw.isdigit():
        name_raw = mask_account_id(name_raw)
    uid = mask_account_id(uid_raw) if mask_ids else uid_raw
    name = clip_display(_one_line(name_raw), _MAX_NAME_WIDTH)
    uid = clip_display(_one_line(uid), _MAX_UID_WIDTH)
    if name == uid:
        return f"**{name}**"
    return f"**{name}**（{uid}）"


def _vip_mark(account: AccountRecord) -> str:
    return " 👑" if account.capabilities.get("vip") else ""


def _account_line(
    index: int,
    account: AccountRecord,
    now: float,
    *,
    mask_ids: bool = False,
) -> str:
    _, icon, label = _account_state(account, now)
    return (
        f"{index}. {_identity(account, mask_ids=mask_ids)}{_vip_mark(account)}"
        f" · {icon} {label} · ✓{account.success_count} ✗{account.fail_count}"
    )


def _problem_line(
    index: int,
    account: AccountRecord,
    now: float,
    *,
    mask_ids: bool = False,
) -> str:
    _, icon, label = _account_state(account, now)
    return (
        f"- {_identity(account, mask_ids=mask_ids)}{_vip_mark(account)}"
        f" · {icon} {label}"
    )


def _page_command(command: str, page: int) -> str:
    return f"{command} {page}" if page > 1 else command


def format_pool(
    snapshot: PoolSnapshot,
    *,
    page: int = 1,
    page_size: int = PAGE_SIZE,
    level: int = 2,
    command: str | None = None,
    now: float | None = None,
    mask_ids: bool = False,
) -> str:
    """渲染一个平台的账号池列表。"""
    heading = "#" * max(1, level)
    display = snapshot.display
    title = f"{heading} {display}号池"

    if not snapshot.enabled:
        return (
            f"{title}\n\n号池未启用。\n\n"
            "> 管理员可在配置 → 账号池中开启。"
        )
    if not snapshot.accounts:
        return (
            f"{title}\n\n暂无账号。\n\n"
            f"> 绑定：/解析登录 {display} 添加"
        )

    now = time.time() if now is None else now
    total = len(snapshot.accounts)
    page_size = max(1, int(page_size))
    pages = max(1, (total + page_size - 1) // page_size)
    page = min(max(1, int(page)), pages)
    start = (page - 1) * page_size
    visible = snapshot.accounts[start : start + page_size]

    lines = [
        f"{title} · {total} 个账号",
        _counts_line(_count_states(snapshot.accounts, now)),
    ]
    if snapshot.filtered:
        lines.extend(["", "> 仅显示你绑定的账号。"])
    lines.append("")
    lines.extend(
        _account_line(start + offset, account, now, mask_ids=mask_ids)
        for offset, account in enumerate(visible, start=1)
    )

    hints: list[str] = []
    if pages > 1:
        command = command or f"/解析登录 {display} 账号"
        nav = f"第 {page}/{pages} 页"
        if page > 1:
            nav += f" · 上一页：{_page_command(command, page - 1)}"
        if page < pages:
            nav += f" · 下一页：{_page_command(command, page + 1)}"
        hints.append(nav)
    example_index = start + 1
    hints.append(
        f"删除第 {example_index} 个：/解析登录 {display} 删除 {example_index}"
    )

    lines.append("")
    lines.extend(f"> {hint}" for hint in hints)
    return "\n".join(lines)


def format_pool_all(
    snapshots: list[PoolSnapshot],
    *,
    page: int = 1,
    page_size: int = PAGE_SIZE,
    now: float | None = None,
    mask_ids: bool = False,
) -> str:
    """渲染所有已启用平台的账号池总览。"""
    enabled = [snapshot for snapshot in snapshots if snapshot.enabled]
    if not enabled:
        return (
            "## 账号池\n\n号池未启用。\n\n"
            "> 管理员可在配置 → 账号池中开启。"
        )
    sections = [
        format_pool(
            snapshot,
            page=page,
            page_size=page_size,
            level=3,
            now=now,
            mask_ids=mask_ids,
        )
        for snapshot in enabled
    ]
    return "## 账号池\n\n" + "\n\n".join(sections)


def format_status(
    sections: list[StatusSection],
    *,
    is_admin: bool,
    now: float | None = None,
    mask_ids: bool = False,
) -> str:
    """渲染登录与号池总览，只展开异常账号。"""
    if not sections:
        if is_admin:
            return "## 登录状态\n\n没有已启用的登录平台。"
        return (
            "## 登录状态\n\n号池未启用。\n\n"
            "> 管理员可在配置 → 账号池中开启。"
        )

    now = time.time() if now is None else now
    lines = ["## 登录状态"]
    has_pool = False

    for section in sections:
        lines.extend(["", f"### {section.display}"])

        if section.login is not None:
            detail = _safe_detail(section.login.detail, 60)
            if section.login.logged_in:
                account_text = _one_line(section.login.account or "未知账号")
                if mask_ids and account_text.isdigit():
                    account_text = mask_account_id(account_text)
                account = clip_display(account_text, _MAX_NAME_WIDTH)
                lines.append(f"默认凭证：已登录（{account}）{detail}")
            else:
                lines.append(f"默认凭证：未登录{detail}")

        pool = section.pool
        if pool is None:
            continue
        has_pool = has_pool or pool.enabled
        if not pool.enabled:
            lines.append("号池：未启用")
            continue
        if not pool.accounts:
            lines.append("号池：暂无账号")
            continue

        counts = _count_states(pool.accounts, now)
        summary = (
            f"号池：{len(pool.accounts)} 个账号 · "
            f"{_counts_line(counts)}"
        )
        if pool.filtered:
            summary += "（仅显示你绑定的账号）"
        lines.append(summary)

        problems = [
            (index, account)
            for index, account in enumerate(pool.accounts, start=1)
            if _account_state(account, now)[0] != "active"
        ]
        if problems:
            lines.append("")
        for index, account in problems[:_MAX_STATUS_PROBLEMS]:
            lines.append(_problem_line(index, account, now, mask_ids=mask_ids))
        if len(problems) > _MAX_STATUS_PROBLEMS:
            lines.append(
                f"- …另有 {len(problems) - _MAX_STATUS_PROBLEMS} 个异常账号"
            )

    if has_pool:
        lines.extend(["", "> 查看完整列表：/解析登录 号池"])
    return "\n".join(lines)


def format_check(
    snapshot: PoolSnapshot,
    outcomes: list[CheckOutcome],
    *,
    now: float | None = None,
    mask_ids: bool = False,
) -> str:
    """渲染一次账号检测结果，只展开失效 / 无法判断的账号。"""
    display = snapshot.display
    title = f"## {display}账号检测"
    if not snapshot.enabled:
        return f"{title}\n\n号池未启用。"
    if not snapshot.accounts:
        return f"{title}\n\n暂无账号。"

    now = time.time() if now is None else now
    counts = {"active": 0, "invalid": 0, "disabled": 0, "unknown": 0}
    for outcome in outcomes:
        counts[outcome.state] = counts.get(outcome.state, 0) + 1

    total = len(snapshot.accounts)
    if counts["active"] == total:
        return f"{title}\n\n✅ 全部 {total} 个账号可用。"

    parts = [f"✅ 可用 {counts['active']}"]
    if counts["invalid"]:
        parts.append(f"❌ 失效 {counts['invalid']}")
    if counts["disabled"]:
        parts.append(f"⏭️ 跳过 {counts['disabled']}")
    if counts["unknown"]:
        parts.append(f"🟠 未知 {counts['unknown']}")

    lines = [title, " ｜ ".join(parts)]

    index_by_id = {
        account.id: index
        for index, account in enumerate(snapshot.accounts, start=1)
    }
    problems = [
        outcome
        for outcome in outcomes
        if outcome.state in {"invalid", "unknown"}
    ]
    if problems:
        lines.append("")
        for outcome in problems[:_MAX_CHECK_PROBLEMS]:
            icon, label = (
                ("🔴", "失效")
                if outcome.state == "invalid"
                else ("🟠", "未知")
            )
            reason = _safe_detail(outcome.reason, _MAX_REASON_WIDTH)
            line = f"- {_identity(outcome.account, mask_ids=mask_ids)} · {icon} {label}"
            if reason:
                line += f" · {reason}"
            lines.append(line)
        if len(problems) > _MAX_CHECK_PROBLEMS:
            lines.append(
                f"- …另有 {len(problems) - _MAX_CHECK_PROBLEMS} 个异常账号"
            )

    first_invalid = next(
        (
            index_by_id.get(outcome.account.id)
            for outcome in problems
            if outcome.state == "invalid"
        ),
        None,
    )
    if first_invalid is not None:
        lines.extend(
            [
                "",
                f"> 删除失效账号：/解析登录 {display} 删除 {first_invalid}",
            ]
        )
    return "\n".join(lines)
