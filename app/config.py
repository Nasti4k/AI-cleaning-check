from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Настройки из окружения (.env). Секреты в коде и репозитории не хранятся."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_url: str = "http://localhost:8000"
    app_domain: str = ""
    database_url: str = "postgresql+psycopg://audit:audit@db:5432/auditlite"
    upload_dir: str = "data/uploads"

    storage_backend: str = "local"
    s3_endpoint: str = "https://storage.yandexcloud.net"
    s3_bucket: str = ""
    s3_access_key_id: str = ""
    s3_secret_access_key: str = ""

    ai_provider: str = "yandex"
    ai_base_url: str = "https://ai.api.cloud.yandex.net/v1"
    ai_api_key: str = ""
    ai_text_model: str = ""
    ai_vision_model: str = ""

    ym_counter_id: str = ""
    contact: str = ""

    demo_mode: bool = True

    @property
    def is_https(self) -> bool:
        return self.app_url.lower().startswith("https://")


@lru_cache
def get_settings() -> Settings:
    return Settings()
