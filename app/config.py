from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import Field, HttpUrl, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8-sig", env_ignore_empty=True, extra="ignore"
    )

    telegram_token: SecretStr = SecretStr("")
    gigachat_credentials: SecretStr = SecretStr("")
    gigachat_scope: str = "GIGACHAT_API_PERS"
    gigachat_model: str = "GigaChat-2"
    gigachat_ca_bundle_file: str | None = None
    redis_url: str = "redis://127.0.0.1:6379/0"
    app_timezone: ZoneInfo = ZoneInfo("Europe/Moscow")

    mini_app_url: HttpUrl | None = None
    mini_app_host: str = "127.0.0.1"
    mini_app_port: int = Field(default=8001, ge=1, le=65535)

    @field_validator("mini_app_url")
    @classmethod
    def validate_url(cls, value: HttpUrl | None) -> HttpUrl | None:
        if value and (value.scheme != "https" or value.path != "/" or value.query or value.fragment or value.username):
            raise ValueError("MINI_APP_URL должен указывать на корень HTTPS-домена")
        return value

    gigaam_model: Literal["v3_e2e_rnnt", "v3_e2e_ctc"] = "v3_e2e_rnnt"
    gigaam_cache_dir: Path = Path("~/.cache/gigaam")
    silero_model: Literal["v5_ru", "v4_ru"] = "v5_ru"
    silero_speaker: str = "baya"
    silero_cache_dir: Path = Path("~/.cache/silero")
    speech_device: Literal["cpu", "cuda"] = "cpu"
    torch_threads: int = Field(default=2, ge=1)
