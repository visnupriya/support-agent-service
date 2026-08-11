from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    anthropic_api_key: str
    anthropic_model: str = "claude-sonnet-5"

    database_url: str
    redis_url: str = "redis://redis:6379/0"

    celery_broker_url: str = "redis://redis:6379/1"
    celery_result_backend: str = "redis://redis:6379/2"

    seed_clients: str = ""  # client_id|api_key|origin,client_id|api_key|origin
    jwt_secret: str = "dev-secret"

    support_ticket_webhook_url: str = ""
    slack_webhook_url: str = ""

    session_ttl_seconds: int = 60 * 60 * 24  # 24h idle session expiry
    max_history_messages: int = 20  # messages kept in context window per conversation

    escalation_keywords: str = "refund,cancel my account,speak to a human,talk to a person,legal,lawsuit,angry,furious"


@lru_cache
def get_settings() -> Settings:
    return Settings()
