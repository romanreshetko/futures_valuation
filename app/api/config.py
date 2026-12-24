from functools import lru_cache

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
    database_url: str = "sqlite:///./history.db"
    jwt_secret: SecretStr = Field(min_length=32)
    admin_password: SecretStr = Field(min_length=12)
    admin_username: str = "admin"


@lru_cache
def settings() -> Settings:
    return Settings()
