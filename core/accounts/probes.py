from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from astrbot.api import logger

from ..cookie import CookieJar
from ..parsers.ncm_login import NCM_DOMAIN, NCMLogin
from ..privacy import safe_log
from .errors import is_auth_error

if TYPE_CHECKING:
    from ..config import PluginConfig


@dataclass(slots=True)
class ProbeResult:
    """账号健康检查结果。

    ``valid`` 为 ``None`` 表示无法判断（例如网络错误），此时不要改动账号状态。
    """

    valid: bool | None = None
    uid: str = ""
    nickname: str = ""
    capabilities: dict[str, Any] | None = None
    secret: dict[str, str] | None = None
    reason: str = ""


async def probe_account(
    config: "PluginConfig", platform: str, secret: dict[str, str]
) -> ProbeResult | None:
    try:
        if platform == "bilibili":
            return await _probe_bilibili(config, secret)
        if platform == "ncm":
            return await _probe_ncm(config, secret)
    except Exception as exc:
        logger.debug(f"[号池] 健康检查异常 ({platform}): {safe_log(exc)}")
    return None


async def _probe_bilibili(
    config: "PluginConfig", secret: dict[str, str]
) -> ProbeResult:
    from ..parsers.bilibili.login import BilibiliLogin

    login = BilibiliLogin(config)
    credential = login.credential_from_secret(secret)
    if credential is None:
        return ProbeResult(valid=False, reason="缺少 SESSDATA")

    try:
        need_refresh = await credential.check_refresh()
    except Exception:
        need_refresh = False
    if (
        need_refresh
        and credential.has_ac_time_value()
        and credential.has_bili_jct()
    ):
        try:
            await credential.refresh()
        except Exception as exc:
            logger.debug(f"[号池] B站凭证刷新失败: {safe_log(exc)}")

    try:
        from bilibili_api import user

        info = await user.get_self_info(credential)
    except Exception as exc:
        if is_auth_error(exc):
            return ProbeResult(valid=False, reason=str(exc)[:200])
        return ProbeResult(reason=str(exc)[:200])

    if not isinstance(info, dict):
        return ProbeResult()
    vip_info = info.get("vip") if isinstance(info.get("vip"), dict) else {}
    vip = bool(vip_info.get("status") or info.get("vipStatus"))
    uid = str(info.get("mid") or credential.dedeuserid or secret.get("DedeUserID") or "")
    nickname = str(info.get("name") or info.get("uname") or "")
    try:
        cookies = {
            name: value for name, value in credential.get_cookies().items() if value
        }
    except Exception:
        cookies = dict(secret)
    return ProbeResult(
        valid=True,
        uid=uid,
        nickname=nickname,
        capabilities={"logged_in": True, "vip": vip},
        secret=cookies,
    )


async def _probe_ncm(
    config: "PluginConfig", secret: dict[str, str]
) -> ProbeResult:
    header = "; ".join(f"{key}={value}" for key, value in secret.items())
    jar = CookieJar.from_cookie_string(NCM_DOMAIN, header)
    login = NCMLogin(config, jar=jar, persist_config=False)
    try:
        data = await login.login_status()
    except Exception as exc:
        if is_auth_error(exc):
            return ProbeResult(valid=False, reason=str(exc)[:200])
        return ProbeResult(reason=str(exc)[:200])
    finally:
        await login.close()

    account = data.get("account") if isinstance(data.get("account"), dict) else {}
    profile = data.get("profile") if isinstance(data.get("profile"), dict) else {}
    if not account or account.get("anonimousUser"):
        return ProbeResult(valid=False, reason="未登录或匿名账号")

    uid = str(account.get("id") or profile.get("userId") or "")
    nickname = str(profile.get("nickname") or account.get("userName") or "")
    try:
        vip_type = int(profile.get("vipType") or 0)
    except (TypeError, ValueError):
        vip_type = 0
    return ProbeResult(
        valid=True,
        uid=uid,
        nickname=nickname,
        capabilities={"logged_in": True, "vip": vip_type > 0},
        secret=jar.to_dict(),
    )
