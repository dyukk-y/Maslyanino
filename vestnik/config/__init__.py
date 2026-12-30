"""Секреты и параметры запуска из `.env`. Всё, что меняется в работе, живёт в базе (services/settings.py)."""

from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

TZ = ZoneInfo("Asia/Novosibirsk")


class Env(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    bot_token: SecretStr = SecretStr("")
    owner_id: int = 0
    group_id: int = 0

    vk_service_key: SecretStr = SecretStr("")
    vk_api_version: str = "5.199"
    max_bot_token: SecretStr = SecretStr("")

    telegram_api_base: str = ""
    telegram_proxy: str = ""

    llm_api_key: SecretStr = SecretStr("")
    llm_model: str = ""

    telethon_enabled: bool = False
    telethon_api_id: int = 0
    telethon_api_hash: SecretStr = SecretStr("")

    data_dir: Path = Path("data")
    log_level: str = "INFO"

    @field_validator("owner_id", "group_id", "telethon_api_id", mode="before")
    @classmethod
    def _blank_is_zero(cls, value):
        return 0 if value in ("", None) else value

    @property
    def db_path(self) -> Path:
        return self.data_dir / "vestnik.db"

    @property
    def backup_dir(self) -> Path:
        return self.data_dir / "backups"

    def secrets(self) -> list[str]:
        """Значения, которые нельзя показывать в журналах."""
        fields = (
            self.bot_token,
            self.vk_service_key,
            self.max_bot_token,
            self.llm_api_key,
            self.telethon_api_hash,
        )
        return [f.get_secret_value() for f in fields if f.get_secret_value()]


@lru_cache
def env() -> Env:
    return Env()
