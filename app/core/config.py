from functools import lru_cache

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_PLACEHOLDER_SECRETS = {
    "",
    "change-me-in-production",
    "changeme",
    "secret",
    "password",
    "jwt-secret",
}

_ALLOWED_JWT_ALGORITHMS = {"HS256", "HS384", "HS512"}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "eventhub"
    debug: bool = False
    environment: str = "development"
    api_prefix: str = "/api/v1"

    database_url: str = "postgresql+psycopg://eventhub:eventhub@localhost:5432/eventhub"

    celery_broker_url: str = "redis://localhost:6379/0"
    celery_result_backend: str = "redis://localhost:6379/1"

    jwt_secret_key: str = "change-me-in-production"
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 15
    refresh_token_expire_days: int = 7

    booking_expiration_minutes: int = 15
    booking_expiration_sweep_interval: int = 60
    idempotency_key_ttl_hours: int = 24

    # Rate limiting (Redis fixed-window counters)
    rate_limit_enabled: bool = True
    rate_limit_fail_open: bool = True
    rate_limit_redis_url: str = "redis://localhost:6379/0"
    rate_limit_auth_limit: int = 20
    rate_limit_auth_window_seconds: int = 60
    rate_limit_booking_limit: int = 30
    rate_limit_booking_window_seconds: int = 60

    # Security middleware
    max_request_body_bytes: int = 1_048_576
    hsts_max_age_seconds: int = 0
    trust_proxy_headers: bool = False

    # CORS — comma-separated allowlist, empty disables CORS headers
    cors_allowed_origins: str = ""
    cors_allow_credentials: bool = True
    cors_allowed_methods: str = "GET,POST,PATCH,DELETE,OPTIONS"
    cors_allowed_headers: str = "Authorization,Content-Type,Idempotency-Key"

    # API docs
    api_docs_enabled: bool = True

    @property
    def cors_origins(self) -> list[str]:
        return [o.strip() for o in self.cors_allowed_origins.split(",") if o.strip()]

    @property
    def cors_methods(self) -> list[str]:
        return [m.strip() for m in self.cors_allowed_methods.split(",") if m.strip()]

    @property
    def cors_headers(self) -> list[str]:
        return [h.strip() for h in self.cors_allowed_headers.split(",") if h.strip()]

    @field_validator("jwt_algorithm")
    @classmethod
    def _check_jwt_algorithm(cls, v: str) -> str:
        if v not in _ALLOWED_JWT_ALGORITHMS:
            raise ValueError(
                f"jwt_algorithm must be one of {sorted(_ALLOWED_JWT_ALGORITHMS)}"
            )
        return v

    @model_validator(mode="after")
    def _enforce_production(self) -> "Settings":
        if self.environment == "production":
            if self.debug:
                raise ValueError("DEBUG must be disabled when ENVIRONMENT=production")
            if (
                self.jwt_secret_key in _PLACEHOLDER_SECRETS
                or len(self.jwt_secret_key) < 32
            ):
                raise ValueError(
                    "JWT_SECRET_KEY must be a strong secret (>=32 chars, not a "
                    "placeholder) when ENVIRONMENT=production"
                )
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
