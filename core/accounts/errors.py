from __future__ import annotations


class AccountPoolError(Exception):
    """号池相关异常基类。"""


class NoAvailableAccount(AccountPoolError):
    """号池已启用，但没有可用账号且不允许回退默认凭证。"""


class AccountConflict(AccountPoolError):
    """账号已存在，或当前用户无权修改该账号。"""


def _as_int(value: object) -> int | None:
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def is_auth_error(exc: BaseException) -> bool:
    """判断异常是否属于账号/登录态问题，只有这类错误才值得换号重试。"""
    code = _as_int(getattr(exc, "code", None))
    if code in {-101, -352, -403, -412}:
        return True

    status = _as_int(getattr(exc, "status", None))
    if status in {401, 403, 412}:
        return True

    text = str(exc).casefold()
    keywords = (
        "not login",
        "not logged",
        "未登录",
        "登录失效",
        "登录态",
        "凭证失效",
        "风控",
        "risk control",
        "access denied",
        "forbidden",
        "unauthorized",
        "precondition failed",
        "too many requests",
        "rate limit",
        "sessdata",
    )
    return any(keyword in text for keyword in keywords)
