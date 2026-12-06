from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from typing import Iterator

from .models import AccountLease

_CURRENT_LEASE: ContextVar[AccountLease | None] = ContextVar(
    "parser_account_lease", default=None
)


def current_account() -> AccountLease | None:
    """返回当前解析任务绑定的账号租约；号池关闭时为 None。"""
    return _CURRENT_LEASE.get()


@contextmanager
def account_context(lease: AccountLease | None) -> Iterator[None]:
    token = _CURRENT_LEASE.set(lease)
    try:
        yield
    finally:
        _CURRENT_LEASE.reset(token)
