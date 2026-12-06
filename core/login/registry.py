from __future__ import annotations

from collections.abc import Iterable

from .base import LoginProvider, LoginStatus


class LoginRegistry:
    """登录平台注册表，负责平台解析与统一状态汇总"""

    def __init__(self, providers: Iterable[LoginProvider]):
        self._providers = list(providers)
        self._selectors: dict[str, LoginProvider] = {}
        for provider in self._providers:
            for selector in provider.selectors:
                self._selectors[selector.casefold()] = provider

    def resolve(self, token: str) -> LoginProvider | None:
        return self._selectors.get(token.strip().casefold())

    @property
    def available_providers(self) -> list[LoginProvider]:
        return [provider for provider in self._providers if provider.available()]

    async def status_entries(
        self,
    ) -> list[tuple[LoginProvider, LoginStatus]]:
        """返回平台与登录状态，查询失败时用错误状态占位。"""
        entries: list[tuple[LoginProvider, LoginStatus]] = []
        for provider in self.available_providers:
            try:
                status = await provider.status()
            except Exception as e:
                status = LoginStatus(
                    platform=provider.key,
                    display_name=provider.display_name,
                    logged_in=False,
                    detail=f"（查询失败：{e}）",
                )
            entries.append((provider, status))
        return entries

    async def status_all(self) -> list[str]:
        entries = await self.status_entries()
        if not entries:
            return ["没有已启用的登录平台"]
        return [status.render() for _, status in entries]

    def help_text(self) -> str:
        available = self.available_providers
        names = "、".join(provider.display_name for provider in available) or "无"
        binding = ["- /解析登录 【平台】 添加  扫码登录并加入号池"]
        if any(provider.key == "ncm" for provider in available):
            binding.extend(
                [
                    "- /解析登录 网易云 手机 【手机号】 【密码】",
                    "- /解析登录 网易云 短信 【手机号】 [验证码]",
                    "- /解析登录 网易云 邮箱 【邮箱】 【密码】",
                ]
            )
        lines = [
            "## 解析登录",
            "",
            "**查看**",
            "",
            "- /解析登录  本帮助",
            "- /解析登录 状态  登录与号池总览",
            "- /解析登录 号池 [平台] [页码]  查看账号池",
            "- /解析登录 【平台】  查看默认凭证状态（管理员）",
            "- /解析登录 【平台】 账号 [页码]  查看号池账号",
            "",
            "**绑定**",
            "",
            *binding,
            "",
            "**管理**",
            "",
            "- /解析登录 【平台】 删除 【序号或uid】",
            "- /解析登录 【平台】 检测  检查号池账号（管理员）",
            "- /解析登录 【平台】 启用|禁用 【序号或uid】",
            "",
            f"可用平台：{names}",
            "提示：号池关闭时，登录仍会写入该平台原有的默认 Cookie。",
        ]
        extras = [provider.help_text().strip() for provider in available]
        extras = [text for text in extras if text]
        if extras:
            lines.extend(["", "**平台专属**", ""])
            for index, text in enumerate(extras):
                if index:
                    lines.append("")
                lines.append(text)
        return "\n".join(lines)
