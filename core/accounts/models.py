from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from ..cookie import CookieJar

if TYPE_CHECKING:
    from .pool import AccountPool

ACTIVE = "active"
COOLDOWN = "cooldown"
INVALID = "invalid"
DISABLED = "disabled"


def secret_fingerprint(secret: dict[str, str]) -> str:
    """用账号凭证生成稳定指纹，用于无法取得平台 uid 时去重。"""
    raw = "&".join(f"{key}={secret[key]}" for key in sorted(secret))
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


@dataclass(slots=True)
class AccountRecord:
    """一个平台账号的持久化信息。"""

    id: str
    platform: str
    secret: dict[str, str] = field(default_factory=dict, repr=False)
    uid: str = ""
    nickname: str = ""
    owner_id: str = ""
    status: str = ACTIVE
    capabilities: dict[str, Any] = field(default_factory=dict)
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    last_used_at: float = 0.0
    last_error: str = ""
    fail_count: int = 0
    success_count: int = 0
    cooldown_until: float = 0.0
    # 仅运行时使用，不落盘
    active_leases: int = 0

    @property
    def display_name(self) -> str:
        return self.nickname or self.uid or self.id

    def is_available(self, now: float | None = None) -> bool:
        now = time.time() if now is None else now
        if self.status in {DISABLED, INVALID}:
            return False
        if self.status == COOLDOWN and self.cooldown_until > now:
            return False
        return True

    def capability_matches(self, required: dict[str, Any] | None) -> bool:
        if not required:
            return True
        return all(self.capabilities.get(key) == value for key, value in required.items())

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "platform": self.platform,
            "secret": dict(self.secret),
            "uid": self.uid,
            "nickname": self.nickname,
            "owner_id": self.owner_id,
            "status": self.status,
            "capabilities": dict(self.capabilities),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "last_used_at": self.last_used_at,
            "last_error": self.last_error,
            "fail_count": self.fail_count,
            "success_count": self.success_count,
            "cooldown_until": self.cooldown_until,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AccountRecord":
        known = {
            "id",
            "platform",
            "secret",
            "uid",
            "nickname",
            "owner_id",
            "status",
            "capabilities",
            "created_at",
            "updated_at",
            "last_used_at",
            "last_error",
            "fail_count",
            "success_count",
            "cooldown_until",
        }
        kwargs = {key: data[key] for key in known if key in data}
        kwargs["secret"] = dict(kwargs.get("secret") or {})
        kwargs["capabilities"] = dict(kwargs.get("capabilities") or {})
        kwargs.setdefault("id", secret_fingerprint(kwargs["secret"]))
        kwargs.setdefault("platform", "")
        return cls(**kwargs)


class AccountLease:
    """一次解析期间独占的账号租约。"""

    def __init__(self, pool: "AccountPool", account: AccountRecord) -> None:
        self.pool = pool
        self.account = account
        self._jars: dict[str, CookieJar] = {}
        self._dirty = False
        self._released = False

    @property
    def platform(self) -> str:
        return self.account.platform

    @property
    def uid(self) -> str:
        return self.account.uid

    @property
    def nickname(self) -> str:
        return self.account.nickname

    @property
    def cookie_header(self) -> str:
        return "; ".join(f"{key}={value}" for key, value in self.account.secret.items())

    @property
    def released(self) -> bool:
        return self._released

    def cookie_jar(self, domain: str) -> CookieJar:
        """按账号凭证构造当前请求使用的 CookieJar。"""
        jar = self._jars.get(domain)
        if jar is None:
            jar = CookieJar.from_cookie_string(domain, self.cookie_header)
            self._jars[domain] = jar
        return jar

    def update_secret(self, secret: dict[str, str]) -> None:
        self.account.secret = {key: value for key, value in secret.items() if value}
        self._jars.clear()
        self._dirty = True

    def update_cookie_jar(self, jar: CookieJar) -> None:
        self.update_secret(jar.to_dict())

    def report_success(self) -> None:
        self.pool.record_success(self.account)
        self._dirty = True

    def report_failure(self, *, auth: bool = False, reason: str = "") -> None:
        self.pool.record_failure(self.account, auth=auth, reason=reason)
        self._dirty = True

    def report_quality_mismatch(self, requested: str, actual: str) -> None:
        self.pool.record_quality_mismatch(self.account, requested, actual)
        self._dirty = True

    def persist(self) -> None:
        self.pool.save(self.account)
        self._dirty = False

    async def release(self) -> None:
        if self._released:
            return
        self._released = True
        await self.pool.release(self, dirty=self._dirty)
