"""Application settings, loaded from environment (see /etc/solarx-api.env at deploy)."""

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="", extra="ignore")

    # Read-only database access for the API
    solarx_ro_db_user: str = "solarx_ro"
    solarx_ro_db_password: str = ""
    solarx_db: str = "solarx"
    db_host: str = "localhost"
    db_port: int = 3306

    # Auth
    dash_username: str = "hantaro88"
    dash_password_hash: str = ""  # argon2 hash; never store plaintext
    jwt_secret: str = ""
    jwt_ttl_hours: int = 12

    # Login brute-force protection
    login_max_attempts: int = 5
    login_window_minutes: int = 15

    # Physical system spec — used to compute the Performance Ratio (kWh / (kWp x POA)).
    system_kwp: float = 3.6

    # AI assistant: host-side chat runner (wraps the Claude Code CLI) + abuse limits.
    chat_runner_url: str = "http://127.0.0.1:8002"
    chat_max_messages: int = 20
    chat_window_minutes: int = 60


def get_settings() -> Settings:
    return Settings()
