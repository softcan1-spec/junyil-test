"""Application settings loaded from environment variables or a local .env file."""

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    sec_user_agent: str = Field(
        default="investment-agents/0.1 contact@example.com",
        description="SEC requires an identifiable application and contact in User-Agent.",
    )
    dart_api_key: str | None = None
    fred_api_key: str | None = None
    market_data_api_key: str | None = None
    nhplug_app_key: str | None = None
    nhplug_app_secret: str | None = None
    nhplug_base_url: str = "https://api.nhplug.com:8443"
    nhplug_enable_trading: bool = False
    database_url: str = "sqlite:///./investment_agents.db"


settings = Settings()
