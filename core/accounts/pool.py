from __future__ import annotations

import asyncio
import random
import time
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, AsyncIterator

from astrbot.api import logger

from ..cookie import CookieJar
from ..privacy import mask_account_id, safe_log
from ..text import safe_inline
from .errors import AccountConflict, NoAvailableAccount
from .models import (
    ACTIVE,
    COOLDOWN,
    DISABLED,
    INVALID,
    AccountLease,
    AccountRecord,
    secret_fingerprint,
)
from .store import AccountStore

if TYPE_CHECKING:
    from ..config import PluginConfig

_LEASE_WAIT_SECONDS = 3.0
_PLATFORM_NAMES = {"bilibili": "B站", "ncm": "网易云"}


def _account_label(account: AccountRecord, *, mask_ids: bool = True) -> str:
    """日志/命令里的账号名：优先昵称，没有昵称时对 UID 打码。"""
    name = str(account.nickname or "")
    if name:
        return mask_account_id(name) if (mask_ids and name.isdigit()) else name
    ident = str(account.uid or account.id or "")
    return mask_account_id(ident) if mask_ids else ident


@dataclass(slots=True)
class PoolSnapshot:
    """一个平台账号池的只读快照，展示层按需渲染。"""

    platform: str
    display: str
    enabled: bool
    accounts: list[AccountRecord]
    filtered: bool = False


@dataclass(slots=True)
class CheckOutcome:
    """单个账号的检测结果。"""

    account: AccountRecord
    state: str
    reason: str = ""

    @property
    def label(self) -> str:
        return {
            "active": "可用",
            "invalid": "失效",
            "disabled": "禁用",
            "unknown": "未知",
        }.get(self.state, self.state)


def _has_cookie(secret: dict[str, str], name: str) -> bool:
    lowered = name.casefold()
    return any(key.casefold() == lowered and value for key, value in secret.items())


def _get_cookie(secret: dict[str, str], name: str) -> str:
    lowered = name.casefold()
    for key, value in secret.items():
        if key.casefold() == lowered:
            return value
    return ""


def _canonicalize_cookies(
    secret: dict[str, str], names: tuple[str, ...]
) -> dict[str, str]:
    result = dict(secret)
    for name in names:
        for key, value in list(secret.items()):
            if key.casefold() == name.casefold() and value:
                result.pop(key, None)
                result[name] = value
                break
    return result


class AccountPool:
    """单个平台的账号集合。"""

    def __init__(self, config: "PluginConfig", store: AccountStore, platform: str):
        self.cfg = config
        self.store = store
        self.platform = platform
        self.accounts: dict[str, AccountRecord] = {}
        self._cond = asyncio.Condition()
        self._round_robin_index = 0

    # ---------------- 持久化 ----------------

    def load(self) -> None:
        self.accounts = {}
        for account in self.store.load_all(self.platform):
            self.accounts[account.id] = account

    def save(self, account: AccountRecord) -> None:
        account.updated_at = time.time()
        self.store.save(account)

    def save_all(self) -> None:
        for account in self.accounts.values():
            self.save(account)

    # ---------------- 查询 ----------------

    def list_accounts(self, owner_id: str | None = None) -> list[AccountRecord]:
        accounts = list(self.accounts.values())
        if owner_id is not None:
            accounts = [account for account in accounts if account.owner_id == owner_id]
        return sorted(accounts, key=lambda account: (account.created_at, account.id))

    @property
    def max_concurrent(self) -> int:
        value = getattr(self.cfg.account_pool, "max_concurrent_per_account", 1)
        try:
            return max(1, int(value))
        except (TypeError, ValueError):
            return 1

    def find_account(
        self,
        token: str,
        *,
        owner_id: str | None = None,
    ) -> AccountRecord | None:
        accounts = self.list_accounts(owner_id)
        token = token.strip()
        if not token:
            return None
        if token.isdigit():
            index = int(token) - 1
            if 0 <= index < len(accounts):
                return accounts[index]
        lowered = token.casefold()
        for account in accounts:
            candidates = {account.id, account.uid, account.nickname, account.display_name}
            if any(value and value.casefold() == lowered for value in candidates):
                return account
        for account in accounts:
            if account.id.startswith(token) or account.uid.startswith(token):
                return account
        return None

    # ---------------- 增删改 ----------------

    def upsert(
        self,
        *,
        secret: dict[str, str],
        uid: str = "",
        nickname: str = "",
        owner_id: str = "",
        capabilities: dict[str, Any] | None = None,
        allow_takeover: bool = False,
        max_accounts: int = 0,
        is_admin: bool = False,
    ) -> tuple[AccountRecord, bool]:
        secret = {key: value for key, value in secret.items() if value}
        if not secret:
            raise AccountConflict("账号凭证为空")

        existing = self._find_by_uid(uid) if uid else None
        if existing is None:
            existing = self.accounts.get(uid or secret_fingerprint(secret))
        if existing is None:
            existing = self._find_by_secret(secret)

        if existing is not None:
            if (
                owner_id
                and existing.owner_id
                and existing.owner_id != owner_id
                and not allow_takeover
                and owner_id != "admin"
            ):
                raise AccountConflict("该账号已在号池中，且属于其他用户")
            existing.secret = secret
            if uid:
                existing.uid = uid
            if nickname:
                existing.nickname = nickname
            if capabilities is not None:
                existing.capabilities = {
                    **existing.capabilities,
                    **dict(capabilities),
                }
            if owner_id:
                existing.owner_id = owner_id
            existing.status = ACTIVE
            existing.fail_count = 0
            existing.cooldown_until = 0.0
            existing.last_error = ""
            self.save(existing)
            return existing, False

        account_id = uid or secret_fingerprint(secret)
        if not is_admin and max_accounts > 0:
            owner_count = sum(
                1
                for account in self.accounts.values()
                if account.owner_id == (owner_id or "admin")
            )
            if owner_count >= max_accounts:
                raise AccountConflict("已达到个人绑定上限")
        account = AccountRecord(
            id=account_id,
            platform=self.platform,
            secret=secret,
            uid=uid,
            nickname=nickname,
            owner_id=owner_id or "admin",
            capabilities=dict(capabilities or {}),
        )
        self.accounts[account.id] = account
        self.save(account)
        return account, True

    def remove(self, account: AccountRecord) -> None:
        self.accounts.pop(account.id, None)
        self.store.delete(self.platform, account.id)

    def set_disabled(self, account: AccountRecord, disabled: bool) -> None:
        account.status = DISABLED if disabled else ACTIVE
        account.cooldown_until = 0.0
        if disabled:
            account.last_error = "管理员禁用"
        self.save(account)

    def _find_by_uid(self, uid: str) -> AccountRecord | None:
        if not uid:
            return None
        for account in self.accounts.values():
            if account.uid == uid:
                return account
        return None

    def _find_by_secret(self, secret: dict[str, str]) -> AccountRecord | None:
        fingerprint = secret_fingerprint(secret)
        for account in self.accounts.values():
            if secret_fingerprint(account.secret) == fingerprint:
                return account
        return None

    # ---------------- 选择与租约 ----------------

    async def acquire(self, capability: dict[str, Any] | None = None) -> AccountRecord | None:
        now = time.time()
        if not any(account.is_available(now) for account in self.accounts.values()):
            return None
        deadline = time.monotonic() + _LEASE_WAIT_SECONDS
        async with self._cond:
            while True:
                now = time.time()
                available = [
                    account
                    for account in self.accounts.values()
                    if account.is_available(now)
                    and account.active_leases < self.max_concurrent
                ]
                if not available:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        return None
                    try:
                        await asyncio.wait_for(
                            self._cond.wait(), timeout=min(remaining, 1.0)
                        )
                    except asyncio.TimeoutError:
                        pass
                    continue

                matched = [
                    account
                    for account in available
                    if account.capability_matches(capability)
                ]
                candidates = matched or available
                account = self._choose(candidates)
                account.active_leases += 1
                account.last_used_at = time.time()
                return account

    def _choose(self, accounts: list[AccountRecord]) -> AccountRecord:
        strategy = str(getattr(self.cfg.account_pool, "strategy", "health_random"))
        if strategy == "round_robin":
            self._round_robin_index %= len(accounts)
            account = accounts[self._round_robin_index]
            self._round_robin_index += 1
            return account
        if strategy == "least_used":
            return min(
                accounts,
                key=lambda account: (
                    account.success_count,
                    account.last_used_at,
                    account.created_at,
                ),
            )

        weights: list[float] = []
        for account in accounts:
            success = account.success_count + 1
            fail = account.fail_count + 1
            load = account.active_leases + 1
            weight = (success / fail) / load
            weights.append(max(weight, 0.01))
        return random.choices(accounts, weights=weights, k=1)[0]

    @asynccontextmanager
    async def lease(
        self, capability: dict[str, Any] | None = None
    ) -> AsyncIterator[AccountLease | None]:
        account = await self.acquire(capability)
        if account is None:
            yield None
            return
        lease = AccountLease(self, account)
        try:
            yield lease
        finally:
            await lease.release()

    async def release(self, lease: AccountLease, *, dirty: bool = False) -> None:
        account = lease.account
        async with self._cond:
            account.active_leases = max(0, account.active_leases - 1)
            if dirty:
                try:
                    self.save(account)
                except Exception as exc:
                    logger.warning(
                        f"[号池] 保存账号失败 {_account_label(account)}: {safe_log(exc)}"
                    )
            self._cond.notify_all()

    # ---------------- 状态记录 ----------------

    def record_success(self, account: AccountRecord) -> None:
        account.success_count += 1
        account.fail_count = 0
        account.cooldown_until = 0.0
        account.status = ACTIVE
        account.last_error = ""
        account.last_used_at = time.time()

    def record_failure(
        self, account: AccountRecord, *, auth: bool = False, reason: str = ""
    ) -> None:
        account.last_error = reason[:300]
        account.last_used_at = time.time()
        if not auth:
            return

        account.fail_count += 1
        cooldown = int(getattr(self.cfg.account_pool, "cooldown_seconds", 300) or 300)
        max_failures = int(getattr(self.cfg.account_pool, "max_failures", 3) or 3)
        backoff = min(cooldown * account.fail_count, 3600)
        account.cooldown_until = time.time() + max(1, backoff)
        account.status = COOLDOWN
        if account.fail_count >= max_failures:
            account.status = INVALID

    def record_quality_mismatch(
        self, account: AccountRecord, requested: str, actual: str
    ) -> None:
        logger.info(
            f"[号池][{self.platform}] 账号 {_account_label(account)} "
            f"请求 {requested}，实际 {actual}，已静默降级"
        )


class AccountPoolManager:
    """号池总入口：平台账号池生命周期、健康检查与绑定管理。"""

    def __init__(self, config: "PluginConfig"):
        self.cfg = config
        self.store = AccountStore(config.cookie_dir / "accounts")
        self._pools: dict[str, AccountPool] = {}
        self._migrated: set[str] = set()
        self._health_task: asyncio.Task | None = None
        self._stopped = False
        self._binding_sessions: dict[tuple[str, str], CookieJar] = {}

    # ---------------- 平台与开关 ----------------

    @property
    def config(self):
        return self.cfg.account_pool

    def enabled(self, platform: str) -> bool:
        if not bool(getattr(self.config, "enabled", False)):
            return False
        platforms = getattr(self.config, "platforms", None) or []
        return platform in platforms

    def platform_enabled(self, platform: str) -> bool:
        return self.enabled(platform)

    def get_pool(self, platform: str) -> AccountPool:
        pool = self._pools.get(platform)
        if pool is None:
            pool = AccountPool(self.cfg, self.store, platform)
            pool.load()
            if platform == "ncm":
                for account in pool.accounts.values():
                    account.secret = _canonicalize_cookies(
                        account.secret, ("MUSIC_U", "__csrf")
                    )
            self._pools[platform] = pool
        if platform not in self._migrated and self.enabled(platform):
            self._migrate_legacy(platform, pool)
            self._migrated.add(platform)
        return pool

    def _migrate_legacy(self, platform: str, pool: AccountPool) -> None:
        """把旧版单账号配置迁移到号池，保证升级后仍可继续使用。"""
        marker = self.store.root / f".migrated_{platform}"
        if marker.exists():
            return
        if pool.accounts:
            self._write_migration_marker(marker)
            return
        try:
            if platform == "bilibili":
                self._migrate_bilibili_legacy(pool)
            elif platform == "ncm":
                self._migrate_ncm_legacy(pool)
        except Exception as exc:
            logger.warning(f"[号池] 迁移旧账号失败 ({platform}): {safe_log(exc)}")
        finally:
            self._write_migration_marker(marker)

    @staticmethod
    def _write_migration_marker(marker) -> None:
        try:
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_text("1\n", encoding="utf-8")
        except Exception as exc:
            logger.debug(f"[号池] 写入迁移标记失败: {safe_log(exc)}")

    def _migrate_bilibili_legacy(self, pool: AccountPool) -> None:
        secret: dict[str, str] = {}
        legacy_file = self.cfg.cookie_dir / "bilibili_credential.json"
        if legacy_file.is_file():
            try:
                import json

                data = json.loads(legacy_file.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    secret.update({str(k): str(v) for k, v in data.items() if v})
            except Exception as exc:
                logger.warning(f"[号池] 读取旧 B 站凭证失败: {exc}")
        if not _has_cookie(secret, "SESSDATA"):
            raw = getattr(self.cfg.parser.bilibili, "cookies", "") or ""
            if raw:
                secret.update(
                    CookieJar.from_cookie_string("bilibili.com", raw).to_dict()
                )
        if not _has_cookie(secret, "SESSDATA"):
            return
        uid = str(
            _get_cookie(secret, "DedeUserID") or _get_cookie(secret, "dedeuserid")
        )
        pool.upsert(
            secret=secret,
            uid=uid,
            nickname="默认B站账号",
            owner_id="admin",
            capabilities={"logged_in": True},
            allow_takeover=True,
        )
        logger.info("[号池] 已将旧 B 站凭证迁移为号池账号")

    def _migrate_ncm_legacy(self, pool: AccountPool) -> None:
        secret: dict[str, str] = {}
        raw = getattr(self.cfg.parser.ncm, "cookies", "") or ""
        if raw:
            secret.update(
                CookieJar.from_cookie_string("music.163.com", raw).to_dict()
            )
        if not _has_cookie(secret, "MUSIC_U"):
            legacy_file = self.cfg.cookie_dir / "ncm_cookies.txt"
            if legacy_file.is_file():
                jar = CookieJar(
                    self.cfg, self.cfg.parser.ncm, "music.163.com", write_raw=False
                )
                secret.update(jar.to_dict())
        if not _has_cookie(secret, "MUSIC_U"):
            return
        secret = _canonicalize_cookies(secret, ("MUSIC_U", "__csrf"))
        pool.upsert(
            secret=secret,
            nickname="默认网易云账号",
            owner_id="admin",
            capabilities={"logged_in": True},
            allow_takeover=True,
        )
        logger.info("[号池] 已将旧网易云凭证迁移为号池账号")

    # ---------------- 生命周期 ----------------

    async def start(self) -> None:
        if self._health_task is not None and not self._health_task.done():
            return
        self._stopped = False
        for platform in getattr(self.config, "platforms", None) or []:
            if self.enabled(platform):
                self.get_pool(platform)
        interval = int(getattr(self.config, "health_check_interval", 0) or 0)
        if interval > 0:
            self._health_task = asyncio.create_task(self._health_loop(interval))

    async def stop(self) -> None:
        self._stopped = True
        self._binding_sessions.clear()
        task = self._health_task
        self._health_task = None
        if task is not None:
            task.cancel()
            with suppress(asyncio.CancelledError):
                try:
                    await task
                except Exception as exc:
                    logger.warning(f"[号池] 健康检查任务异常退出: {safe_log(exc)}")

    async def _health_loop(self, interval: int) -> None:
        await asyncio.sleep(60)
        while not self._stopped:
            for platform in getattr(self.config, "platforms", None) or []:
                if self._stopped:
                    return
                if not self.enabled(platform):
                    continue
                try:
                    outcomes = await self.check_platform(platform)
                    summary = " | ".join(
                        f"{_account_label(item.account)}={item.label}"
                        for item in outcomes
                        if item.state != "disabled"
                    )
                    if summary:
                        logger.info(f"[号池] 健康检查: {summary}")
                except Exception as exc:
                    logger.warning(f"[号池] 健康检查失败 ({platform}): {safe_log(exc)}")
                await asyncio.sleep(2)
            await asyncio.sleep(interval + random.uniform(0, 60))

    # ---------------- 租约 ----------------

    @asynccontextmanager
    async def lease(
        self, platform: str, capability: dict[str, Any] | None = None
    ) -> AsyncIterator[AccountLease | None]:
        if not self.enabled(platform):
            yield None
            return

        pool = self.get_pool(platform)
        account = await pool.acquire(capability)
        if account is None:
            fallback_value = getattr(self.config, "fallback_to_default", None)
            fallback = True if fallback_value is None else bool(fallback_value)
            if fallback:
                if pool.accounts:
                    logger.warning(f"[号池][{platform}] 没有可用账号，回退默认凭证")
                else:
                    logger.info(f"[号池][{platform}] 暂无账号，使用默认凭证")
                yield None
                return
            raise NoAvailableAccount(f"{platform} 号池没有可用账号")

        lease = AccountLease(pool, account)
        try:
            yield lease
        finally:
            await lease.release()

    # ---------------- 账号管理 ----------------

    def set_binding_session(
        self, platform: str, owner_id: str, jar: CookieJar
    ) -> None:
        self._binding_sessions[(platform, owner_id or "admin")] = jar

    def get_binding_session(
        self, platform: str, owner_id: str
    ) -> CookieJar | None:
        return self._binding_sessions.get((platform, owner_id or "admin"))

    def pop_binding_session(
        self, platform: str, owner_id: str
    ) -> CookieJar | None:
        return self._binding_sessions.pop((platform, owner_id or "admin"), None)

    async def upsert_account(
        self,
        platform: str,
        *,
        secret: dict[str, str],
        uid: str = "",
        nickname: str = "",
        owner_id: str = "",
        capabilities: dict[str, Any] | None = None,
    ) -> tuple[AccountRecord, bool]:
        pool = self.get_pool(platform)
        if platform == "ncm":
            secret = _canonicalize_cookies(secret, ("MUSIC_U", "__csrf"))
        is_admin = not owner_id or owner_id == "admin"
        try:
            max_accounts = (
                0
                if is_admin
                else int(getattr(self.config, "bind_max_per_user", 0) or 0)
            )
        except (TypeError, ValueError):
            max_accounts = 0
        return pool.upsert(
            secret=secret,
            uid=uid,
            nickname=nickname,
            owner_id=owner_id,
            capabilities=capabilities,
            allow_takeover=is_admin,
            max_accounts=max_accounts,
            is_admin=is_admin,
        )

    def list_accounts(
        self, platform: str, *, owner_id: str | None = None
    ) -> list[AccountRecord]:
        return self.get_pool(platform).list_accounts(owner_id)

    def remove_account(
        self,
        platform: str,
        token: str,
        *,
        owner_id: str | None = None,
        is_admin: bool = False,
        mask_ids: bool = False,
    ) -> tuple[bool, str]:
        pool = self.get_pool(platform)
        account = pool.find_account(token, owner_id=None if is_admin else owner_id)
        if account is None:
            return False, "未找到该账号"
        if not is_admin and account.owner_id != (owner_id or ""):
            return False, "只能管理自己绑定的账号"
        pool.remove(account)
        label = _account_label(account, mask_ids=mask_ids)
        return True, f"已删除账号 {safe_inline(label)}"

    def set_disabled(
        self,
        platform: str,
        token: str,
        disabled: bool,
        *,
        owner_id: str | None = None,
        is_admin: bool = False,
        mask_ids: bool = False,
    ) -> tuple[bool, str]:
        pool = self.get_pool(platform)
        account = pool.find_account(token, owner_id=None if is_admin else owner_id)
        if account is None:
            return False, "未找到该账号"
        if not is_admin and account.owner_id != (owner_id or ""):
            return False, "只能管理自己绑定的账号"
        pool.set_disabled(account, disabled)
        label = _account_label(account, mask_ids=mask_ids)
        return True, (
            f"{'已禁用' if disabled else '已启用'}账号 "
            f"{safe_inline(label)}"
        )

    async def check_platform(self, platform: str) -> list[CheckOutcome]:
        pool = self.get_pool(platform)
        accounts = pool.list_accounts()
        if not accounts:
            return []
        from .probes import probe_account

        outcomes: list[CheckOutcome] = []
        for index, account in enumerate(accounts):
            if account.status == DISABLED:
                outcomes.append(CheckOutcome(account, "disabled", "已禁用"))
                continue

            try:
                result = await probe_account(self.cfg, platform, account.secret)
            except Exception as exc:
                logger.debug(
                    f"[号池] 检测异常 ({platform}/{_account_label(account)}): {safe_log(exc)}"
                )
                result = None

            if result is None:
                outcomes.append(CheckOutcome(account, "unknown", "检测失败"))
            else:
                if result.secret:
                    account.secret = result.secret
                if result.uid:
                    account.uid = result.uid
                if result.nickname:
                    account.nickname = result.nickname
                if result.capabilities is not None:
                    account.capabilities = {
                        **account.capabilities,
                        **dict(result.capabilities),
                    }
                if result.valid is True:
                    account.status = ACTIVE
                    account.fail_count = 0
                    account.cooldown_until = 0.0
                    account.last_error = ""
                    outcomes.append(CheckOutcome(account, "active"))
                elif result.valid is False:
                    account.status = INVALID
                    account.last_error = result.reason
                    outcomes.append(CheckOutcome(account, "invalid", result.reason))
                else:
                    outcomes.append(
                        CheckOutcome(account, "unknown", result.reason or "无法判断")
                    )
                pool.save(account)

            if index < len(accounts) - 1:
                await asyncio.sleep(1)
        return outcomes

    def snapshot(
        self,
        platform: str,
        *,
        owner_id: str | None = None,
        is_admin: bool = False,
    ) -> PoolSnapshot:
        display = _PLATFORM_NAMES.get(platform, platform)
        if not self.enabled(platform):
            return PoolSnapshot(platform, display, False, [])
        accounts = self.get_pool(platform).list_accounts(
            None if is_admin else (owner_id or "")
        )
        return PoolSnapshot(
            platform,
            display,
            True,
            accounts,
            filtered=not is_admin,
        )

    def snapshots(
        self,
        *,
        owner_id: str | None = None,
        is_admin: bool = False,
    ) -> list[PoolSnapshot]:
        result: list[PoolSnapshot] = []
        for platform in getattr(self.config, "platforms", None) or []:
            if not self.enabled(platform):
                continue
            result.append(
                self.snapshot(platform, owner_id=owner_id, is_admin=is_admin)
            )
        return result
