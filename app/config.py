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
    upload_dir: str = "/data/uploads"

    ai_provider: str = "openrouter"
    openrouter_api_key: str = ""
    ai_text_model: str = ""
    ai_vision_model: str = ""

    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    ym_counter_id: str = ""

    demo_mode: bool = True

    @property
    def is_https(self) -> bool:
        return self.app_url.lower().startswith("https://")


@lru_cache
def get_settings() -> Settings:
    return Settings()
