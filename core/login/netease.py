from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING

from astrbot.api import logger

from ..cookie import CookieJar
from ..parsers.ncm_login import (
    NCM_DOMAIN,
    NCMLogin,
    QR_RISK_CONTROL_CODES,
    QR_STATUS_EXPIRED,
    QR_STATUS_SCANNED,
    QR_STATUS_SUCCESS,
    QR_STATUS_WAITING,
)
from ..privacy import mask_account_id, safe_display, safe_log
from ..text import safe_inline
from . import presenter
from .base import LoginMessage, LoginProvider, LoginQRCode, LoginStatus

if TYPE_CHECKING:
    from ..config import PluginConfig
    from ..parsers.ncm import NCMParser


class NeteaseLoginProvider(LoginProvider):
    """网易云音乐登录适配器"""

    key = "ncm"
    display_name = "网易云"
    aliases = frozenset({"网易云音乐", "netease", "163"})
    default_action = "状态"

    def __init__(
        self,
        config: PluginConfig,
        *,
        enabled: bool,
        parser: NCMParser | None = None,
        pool=None,
    ):
        super().__init__(config, pool=pool)
        self._enabled = enabled
        self._parser = parser
        self._sms_jars: dict[str, CookieJar] = {}

    def available(self) -> bool:
        return self._enabled

    def _pool_enabled(self) -> bool:
        return bool(self.pool is not None and self.pool.enabled(self.key))

    def _get_sms_jar(self, owner_id: str) -> CookieJar | None:
        if self.pool is not None:
            return self.pool.get_binding_session(self.key, owner_id)
        return self._sms_jars.get(owner_id)

    def _set_sms_jar(self, owner_id: str, jar: CookieJar) -> None:
        if self.pool is not None:
            self.pool.set_binding_session(self.key, owner_id, jar)
        else:
            self._sms_jars[owner_id] = jar

    def _pop_sms_jar(self, owner_id: str) -> None:
        if self.pool is not None:
            self.pool.pop_binding_session(self.key, owner_id)
        else:
            self._sms_jars.pop(owner_id, None)

    def _make_login(
        self, *, for_binding: bool = False, jar: CookieJar | None = None
    ) -> NCMLogin:
        if jar is not None:
            proxy = (
                self.cfg.proxy
                if getattr(self.cfg.parser.ncm, "use_proxy", False)
                else None
            )
            return NCMLogin(
                self.cfg, jar=jar, proxy=proxy, persist_config=False
            )
        if for_binding:
            jar = CookieJar.empty(NCM_DOMAIN)
            proxy = (
                self.cfg.proxy
                if getattr(self.cfg.parser.ncm, "use_proxy", False)
                else None
            )
            return NCMLogin(
                self.cfg,
                jar=jar,
                proxy=proxy,
                persist_config=False,
            )
        if self._parser is not None:
            return NCMLogin(
                self.cfg,
                jar=self._parser.cookiejar,
                proxy=self._parser.proxy,
            )

        parser_cfg = self.cfg.parser.ncm
        jar = CookieJar(self.cfg, parser_cfg, NCM_DOMAIN, write_raw=False)
        proxy = self.cfg.proxy if getattr(parser_cfg, "use_proxy", False) else None
        return NCMLogin(self.cfg, jar=jar, proxy=proxy)

    def _reload_parser(self) -> None:
        if self._parser is None or self._pool_enabled():
            return
        try:
            self._parser.reload_cookie()
        except Exception as e:
            logger.warning(f"[NCM] 重载 Cookie 失败: {safe_log(e)}")

    async def status(self) -> LoginStatus:
        login = self._make_login()
        try:
            return await self._status_from(login)
        finally:
            await login.close()

    async def _status_from(self, login: NCMLogin) -> LoginStatus:
        try:
            data = await login.login_status()
        except Exception as e:
            logger.warning(f"[NCM] 查询登录状态失败: {safe_log(e)}")
            return LoginStatus(
                platform=self.key,
                display_name=self.display_name,
                logged_in=False,
                detail=f"（查询失败：{e}）",
            )

        account = data.get("account") if isinstance(data.get("account"), dict) else {}
        profile = data.get("profile") if isinstance(data.get("profile"), dict) else {}

        if not account:
            return LoginStatus(
                platform=self.key,
                display_name=self.display_name,
                logged_in=False,
            )
        if account.get("anonimousUser"):
            return LoginStatus(
                platform=self.key,
                display_name=self.display_name,
                logged_in=True,
                account="游客",
                detail="（无 VIP 权益）",
            )

        name = profile.get("nickname") or account.get("userName") or account.get("id")
        vip_type = profile.get("vipType")
        detail = f"，VIP 类型 {vip_type}" if vip_type else ""
        return LoginStatus(
            platform=self.key,
            display_name=self.display_name,
            logged_in=True,
            account=str(name or ""),
            detail=detail,
        )

    async def run(
        self, action: str, args: list[str], *, owner_id: str = ""
    ) -> AsyncGenerator[LoginMessage, None]:
        act = action.strip().casefold()
        if act in {"帮助", "help", "用法", "-h", "--help"}:
            yield self.help_text()
            return

        binding = act in {
            "扫码",
            "qr",
            "qrcode",
            "登录",
            "login",
            "添加",
            "add",
            "手机",
            "phone",
            "短信",
            "sms",
            "邮箱",
            "email",
        }
        login = self._make_login(for_binding=binding and self._pool_enabled())
        try:
            if act in {"扫码", "qr", "qrcode", "登录", "login", "添加", "add"}:
                async for item in self._run_qr(login, owner_id):
                    yield item
            elif act in {"手机", "phone"}:
                if len(args) < 2:
                    yield "用法：/解析登录 网易云 手机 【手机号】 【密码】"
                else:
                    ok, info, _ = await login.login_cellphone(args[0], password=args[1])
                    yield await self._login_result(login, ok, info, owner_id)
            elif act in {"短信", "sms"}:
                if len(args) < 1:
                    yield "用法：/解析登录 网易云 短信 【手机号】 [验证码]"
                elif len(args) == 1:
                    if self._pool_enabled():
                        login = self._make_login(
                            for_binding=True, jar=self._get_sms_jar(owner_id)
                        )
                    ok, info = await login.send_captcha(args[0])
                    if ok and self._pool_enabled():
                        self._set_sms_jar(owner_id, login.jar)
                    yield f"验证码已发送：{info}" if ok else f"验证码发送失败：{info}"
                else:
                    if self._pool_enabled():
                        jar = self._get_sms_jar(owner_id)
                        if jar is None:
                            yield "验证码会话已过期，请重新发送验证码"
                            return
                        login = self._make_login(for_binding=True, jar=jar)
                    ok, info, _ = await login.login_cellphone(args[0], captcha=args[1])
                    result = await self._login_result(login, ok, info, owner_id)
                    if ok and self._pool_enabled():
                        self._pop_sms_jar(owner_id)
                    yield result
            elif act in {"邮箱", "email"}:
                if len(args) < 2:
                    yield "用法：/解析登录 网易云 邮箱 【邮箱】 【密码】"
                else:
                    ok, info, _ = await login.login_email(args[0], args[1])
                    yield await self._login_result(login, ok, info, owner_id)
            elif act in {"状态", "status"}:
                yield (await self._status_from(login)).render()
            elif act in {"刷新", "refresh"}:
                if self.pool is not None and self.pool.enabled(self.key):
                    snapshot = self.pool.snapshot(self.key, is_admin=True)
                    outcomes = await self.pool.check_platform(self.key)
                    yield presenter.format_check(snapshot, outcomes)
                else:
                    ok, info = await login.refresh(force=True)
                    if ok:
                        self._reload_parser()
                    yield info
            else:
                yield f"{self.help_text()}\n\n> 发送 /解析登录 查看完整帮助"
        finally:
            await login.close()

    async def _run_qr(
        self, login: NCMLogin, owner_id: str = ""
    ) -> AsyncGenerator[LoginMessage, None]:
        try:
            key, png = await login.create_qr()
        except Exception as e:
            yield f"获取网易云二维码失败：{safe_display(e)}"
            return

        yield LoginQRCode(png)
        yield "请使用网易云音乐 App 扫码登录（2 分钟内有效）"

        scanned = False
        failures = 0
        unknown = 0
        for _ in range(60):
            await asyncio.sleep(2)
            try:
                code, message = await login.check_qr(key)
            except Exception as e:
                failures += 1
                logger.warning(f"[NCM] 查询扫码状态失败: {safe_log(e)}")
                if failures >= 5:
                    yield (
                        f"查询网易云扫码状态连续失败：{safe_display(e)}\n"
                        "> 已停止轮询，请稍后重新执行登录命令。"
                    )
                    return
                continue
            failures = 0

            if code == QR_STATUS_SUCCESS:
                if not login.has_login():
                    yield ("扫码成功，但未获取到 MUSIC_U，请重试或改用手机/邮箱登录")
                    return
                if self._pool_enabled():
                    yield await self._save_pool_account(login, owner_id)
                else:
                    self._reload_parser()
                    yield "网易云扫码登录成功，Cookie 已保存"
                return
            if code == QR_STATUS_EXPIRED:
                yield "二维码已过期，请重新执行登录命令"
                return
            if code == QR_STATUS_SCANNED:
                if not scanned:
                    scanned = True
                    yield "已扫码，请在手机上确认登录"
                unknown = 0
                continue
            if code == QR_STATUS_WAITING:
                unknown = 0
                continue
            if code in QR_RISK_CONTROL_CODES:
                reason = safe_display(message) if message else "网易云风控拦截"
                logger.warning(
                    f"[NCM] 扫码登录被风控: code={code} message={safe_log(message)}"
                )
                yield (
                    f"网易云拒绝了扫码登录（code={code}）：{reason}\n"
                    "> 请更换网络后重试，或改用手机号 / 邮箱登录。"
                )
                return

            unknown += 1
            logger.warning(
                f"[NCM] 扫码返回未知状态: code={code} message={safe_log(message)}"
            )
            if unknown < 3:
                continue
            reason = safe_display(message) if message else "无返回消息"
            yield (
                f"网易云扫码返回未知状态（code={code}）：{reason}\n"
                "> 已停止轮询，请重新执行登录命令。"
            )
            return

        yield "二维码登录超时，请重新执行登录命令"

    async def _login_result(
        self, login: NCMLogin, ok: bool, info: str, owner_id: str = ""
    ) -> str:
        if not ok:
            return f"网易云登录失败：{info}"
        suffix = f"（{info}）" if info else ""
        if self._pool_enabled():
            account_message = await self._save_pool_account(login, owner_id)
            return f"网易云登录成功{suffix}；{account_message}"
        self._reload_parser()
        return f"网易云登录成功{suffix}，Cookie 已保存"

    async def _save_pool_account(self, login: NCMLogin, owner_id: str) -> str:
        if self.pool is None or not self.pool.enabled(self.key):
            return "号池不可用"
        if not login.has_login():
            return "未获取到 MUSIC_U，未写入号池"
        try:
            data = await login.login_status()
            account = data.get("account") if isinstance(data.get("account"), dict) else {}
            profile = data.get("profile") if isinstance(data.get("profile"), dict) else {}
            uid = str(account.get("id") or profile.get("userId") or "")
            nickname = str(profile.get("nickname") or account.get("userName") or "")
            try:
                vip_type = int(profile.get("vipType") or 0)
            except (TypeError, ValueError):
                vip_type = 0
            capabilities = {"logged_in": True}
            if profile:
                capabilities["vip"] = vip_type > 0
            saved, created = await self.pool.upsert_account(
                self.key,
                secret=login.jar.to_dict(),
                uid=uid,
                nickname=nickname,
                owner_id=owner_id or "admin",
                capabilities=capabilities,
            )
        except Exception as exc:
            logger.warning(f"[NCM] 写入号池失败: {safe_log(exc)}")
            return f"登录成功，但写入号池失败：{safe_display(exc)}"
        action = "已加入号池" if created else "已更新号池账号"
        label = saved.nickname or mask_account_id(saved.uid or saved.id)
        return f"{action}：{safe_inline(label)}"

    def help_text(self) -> str:
        return (
            "**网易云**\n\n"
            "- /解析登录 网易云 扫码  扫码登录\n"
            "- /解析登录 网易云 手机 【手机号】 【密码】\n"
            "- /解析登录 网易云 短信 【手机号】 [验证码]\n"
            "- /解析登录 网易云 邮箱 【邮箱】 【密码】\n"
            "- /解析登录 网易云 刷新  刷新默认登录 Cookie\n"
            "\n"
            "提示：扫码 Cookie 无法通过刷新接口保活，"
            "长期会话请使用手机/邮箱登录。"
        )
