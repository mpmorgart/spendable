"""Application settings, loaded from environment variables (prefix FT_)."""
from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="FT_", env_file=None, extra="ignore")

    app_name: str = "Finance Tracker"
    base_url: str = "http://localhost:8000"
    database_url: str = "postgresql+psycopg://financetracker:financetracker@db:5432/financetracker"

    # Base64-encoded 32-byte master key. Generate with: python -m app.cli genkey
    encryption_key: str = Field(default="", repr=False)
    # Comma-separated list of previous master keys, kept only to decrypt during rotation.
    old_encryption_keys: str = Field(default="", repr=False)

    # Cookies / sessions
    secure_cookies: bool = True
    session_idle_minutes: int = 30
    session_absolute_hours: int = 12

    # Login protection
    max_failed_logins: int = 5
    lockout_minutes: int = 15
    password_min_length: int = 12
    require_2fa_for_all: bool = False

    # Trust X-Forwarded-For only when running behind your own reverse proxy.
    trust_proxy_headers: bool = False

    # SMTP
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: str = Field(default="", repr=False)
    smtp_security: str = "starttls"  # starttls | ssl | none
    smtp_from: str = ""
    smtp_timeout: int = 30

    # Scheduler
    email_check_interval_minutes: int = 5


@lru_cache
def get_settings() -> Settings:
    return Settings()
