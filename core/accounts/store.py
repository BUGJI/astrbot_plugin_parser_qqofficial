from __future__ import annotations

import json
import os
import re
from pathlib import Path

from astrbot.api import logger

from .models import AccountRecord

_ID_SAFE = re.compile(r"[^0-9A-Za-z_.-]+")


def _safe_id(value: str) -> str:
    cleaned = _ID_SAFE.sub("_", value).strip("._")
    return cleaned[:80] or "account"


class AccountStore:
    """号池账号文件存储。

    每个账号一个 JSON 文件，目录结构：
    ``<cookie_dir>/accounts/<platform>/<id>.json``
    """

    def __init__(self, root: Path):
        self.root = root

    def platform_dir(self, platform: str) -> Path:
        return self.root / _safe_id(platform)

    def path_for(self, platform: str, account_id: str) -> Path:
        return self.platform_dir(platform) / f"{_safe_id(account_id)}.json"

    def load_all(self, platform: str) -> list[AccountRecord]:
        directory = self.platform_dir(platform)
        if not directory.is_dir():
            return []
        accounts: list[AccountRecord] = []
        for path in sorted(directory.glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except Exception as exc:
                logger.warning(f"[号池] 读取账号文件失败 {path}: {exc}")
                continue
            if not isinstance(data, dict):
                continue
            data.setdefault("platform", platform)
            try:
                accounts.append(AccountRecord.from_dict(data))
            except Exception as exc:
                logger.warning(f"[号池] 解析账号文件失败 {path}: {exc}")
        return accounts

    def save(self, account: AccountRecord) -> None:
        path = self.path_for(account.platform, account.id)
        path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = path.with_name(f"{path.name}.tmp")
        payload = json.dumps(account.to_dict(), ensure_ascii=False, indent=2)
        temp_path.write_text(payload + "\n", encoding="utf-8")
        os.replace(temp_path, path)
        self._restrict_permissions(path)

    def delete(self, platform: str, account_id: str) -> bool:
        path = self.path_for(platform, account_id)
        try:
            path.unlink()
            return True
        except FileNotFoundError:
            return False

    @staticmethod
    def _restrict_permissions(path: Path) -> None:
        """尽量把账号文件限制为仅当前用户可读写（Windows 上可能无效）。"""
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
