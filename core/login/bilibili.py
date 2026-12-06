from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING

from astrbot.api import logger

from ..parsers.bilibili.login import BilibiliLogin
from ..privacy import mask_account_id, safe_display, safe_log
from ..text import safe_inline
from .base import LoginMessage, LoginProvider, LoginQRCode, LoginStatus

if TYPE_CHECKING:
    from bilibili_api import Credential

    from ..config import PluginConfig


class BilibiliLoginProvider(LoginProvider):
    """哔哩哔哩扫码登录适配器"""

    key = "bilibili"
    display_name = "B站"
    aliases = frozenset({"bili", "哔哩哔哩"})
    default_action = "状态"

    def __init__(
        self,
        config: PluginConfig,
        *,
        enabled: bool,
        login: BilibiliLogin | None = None,
        pool=None,
    ):
        super().__init__(config, pool=pool)
        self._enabled = enabled
        self._login = login

    @property
    def login(self) -> BilibiliLogin:
        if self._login is None:
            self._login = BilibiliLogin(self.cfg)
        return self._login

    def available(self) -> bool:
        return self._enabled

    async def status(self) -> LoginStatus:
        try:
            credential = await self.login.credential
        except Exception as e:
            logger.warning(f"[B站] 查询登录状态失败: {safe_log(e)}")
            return LoginStatus(
                platform=self.key,
                display_name=self.display_name,
                logged_in=False,
                detail=f"（查询失败：{e}）",
            )

        if credential is None:
            return LoginStatus(
                platform=self.key,
                display_name=self.display_name,
                logged_in=False,
            )

        uid = str(getattr(credential, "dedeuserid", "") or "")
        nickname = await self._fetch_nickname(credential)
        return LoginStatus(
            platform=self.key,
            display_name=self.display_name,
            logged_in=True,
            account=nickname or uid,
        )

    async def _fetch_info(self, credential: Credential) -> dict:
        try:
            info = await self.login.fetch_self_info(credential)
        except Exception as e:
            logger.debug(f"[B站] 获取账号信息失败: {safe_log(e)}")
            return {}
        return info if isinstance(info, dict) else {}

    async def _fetch_nickname(self, credential: Credential) -> str:
        info = await self._fetch_info(credential)
        return str(info.get("name") or info.get("uname") or "")

    async def run(
        self, action: str, args: list[str], *, owner_id: str = ""
    ) -> AsyncGenerator[LoginMessage, None]:
        act = action.strip().casefold()
        if act in {"扫码", "qr", "qrcode", "登录", "login", "添加", "add"}:
            async for item in self._run_qr(owner_id):
                yield item
        elif act in {"状态", "status"}:
            yield (await self.status()).render()
        else:
            yield f"{self.help_text()}\n\n> 发送 /解析登录 查看完整帮助"

    def _binding_login(self) -> BilibiliLogin:
        if self.pool is not None and self.pool.enabled(self.key):
            # 号池模式下使用独立实例，避免和正在解析的共享 login 抢二维码状态
            return BilibiliLogin(self.cfg)
        return self.login

    async def _run_qr(self, owner_id: str = "") -> AsyncGenerator[LoginMessage, None]:
        login = self._binding_login()
        try:
            png = await login.login_with_qrcode()
        except Exception as e:
            yield f"获取B站二维码失败：{safe_display(e)}"
            return

        yield LoginQRCode(png)
        success = False
        persist = not (self.pool is not None and self.pool.enabled(self.key))
        async for message in login.check_qr_state(persist=persist):
            if isinstance(message, str) and "登录成功" in message:
                success = True
            yield message

        if success and login._credential is not None:
            account_message = await self._save_account(login._credential, owner_id)
            if account_message:
                yield account_message

    async def _save_account(self, credential: Credential, owner_id: str) -> str:
        if self.pool is None or not self.pool.enabled(self.key):
            return ""
        info = await self._fetch_info(credential)
        uid = str(
            getattr(credential, "dedeuserid", "")
            or info.get("mid")
            or ""
        )
        nickname = str(info.get("name") or info.get("uname") or "")
        vip_info = info.get("vip") if isinstance(info.get("vip"), dict) else {}
        capabilities = {"logged_in": True}
        if info:
            capabilities["vip"] = bool(vip_info.get("status") or info.get("vipStatus"))
        try:
            cookies = {
                name: value
                for name, value in credential.get_cookies().items()
                if value
            }
        except Exception as exc:
            logger.warning(f"[B站] 读取登录凭证失败: {safe_log(exc)}")
            return "登录成功，但读取凭证失败，未写入号池"

        try:
            account, created = await self.pool.upsert_account(
                "bilibili",
                secret=cookies,
                uid=uid,
                nickname=nickname,
                owner_id=owner_id or "admin",
                capabilities=capabilities,
            )
        except Exception as exc:
            logger.warning(f"[B站] 写入号池失败: {safe_log(exc)}")
            return f"登录成功，但写入号池失败：{safe_display(exc)}"
        action = "加入号池" if created else "已更新号池账号"
        label = account.nickname or mask_account_id(account.uid or account.id)
        return f"{action}：{safe_inline(label)}"

    def help_text(self) -> str:
        return "**B站**\n\n- /解析登录 B站 扫码  扫码登录（同 添加）"
