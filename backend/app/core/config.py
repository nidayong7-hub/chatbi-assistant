"""Application configuration via pydantic-settings."""

from __future__ import annotations

import base64
import binascii
from functools import lru_cache
from typing import Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

AppEnv = Literal["development", "test", "staging", "production"]
SameSitePolicy = Literal["lax", "strict", "none"]
EgressMode = Literal["strict", "summary", "approved"]
EmbeddingProviderName = Literal[
    "disabled",
    "local_openai_compatible",
    "ollama",
    "siliconflow",
    "openai_compatible",
]

_PLACEHOLDER_PREFIX = "replace_with_"


class Settings(BaseSettings):
    """Strongly typed runtime settings loaded from environment / .env."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Runtime
    app_name: str = "chatbi-assistant"
    app_env: AppEnv = "development"
    app_debug: bool = False
    log_level: str = "INFO"
    api_v1_prefix: str = "/api/v1"
    cors_origins: list[str] = Field(
        default_factory=lambda: ["http://localhost:3000", "http://127.0.0.1:3000"]
    )

    # Database (PostgreSQL 16 + pgvector + pg_trgm)
    database_url: str = "postgresql+asyncpg://chatbi:chatbi@localhost:5432/chatbi"
    database_echo: bool = False
    database_pool_size: int = 10
    database_max_overflow: int = 20

    # Redis & ARQ
    dashboard_redis_url: str | None = None  # Dedicated, non-persistent aggregate cache
    redis_url: str = "redis://localhost:6379/0"
    arq_queue_name: str = "chatbi:default"

    # Auth & JWT
    jwt_secret_key: str = Field(
        default="dev-only-insecure-jwt-secret-key-change-in-production-0001",
        min_length=32,
    )
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = Field(default=15, ge=1, le=120)
    refresh_token_expire_days: int = Field(default=7, ge=1, le=90)
    refresh_cookie_name: str = "chatbi_refresh_token"
    refresh_cookie_secure: bool = False
    refresh_cookie_samesite: SameSitePolicy = "lax"
    refresh_cookie_path: str = "/api/v1/auth"
    refresh_cookie_domain: str | None = None

    # AES-256-GCM credentials encryption master key (base64 encoded 32 bytes)
    credentials_master_key: str = Field(
        default="",
        description=(
            "Base64-encoded 32-byte key for AES-256-GCM encryption of datasource credentials."
        ),
    )
    credentials_key_version: str = "v1"

    # DuckDB managed file sandbox (Excel / CSV uploads only)
    duckdb_storage_dir: str = "./data/duckdb"
    max_upload_file_mb: int = Field(default=50, ge=1, le=500)

    # Datasource outbound network safety (SSRF protection; keep False unless intranet deployment)
    allow_private_datasource_hosts: bool = False

    # External LLM Egress Gateway
    llm_egress_mode: EgressMode = "strict"
    llm_provider: str = "openai_compatible"
    llm_api_base_url: str = "https://api.example.com/v1"
    llm_api_key: str = ""
    llm_model_sql: str = ""
    llm_model_summary: str = ""
    llm_request_timeout_seconds: int = Field(default=60, ge=5, le=300)

    # Local-first configurable Embedding service (isolated from LLM credentials & legacy 1536)
    embedding_provider: EmbeddingProviderName = "disabled"
    embedding_api_base_url: str = ""
    embedding_api_key: str = ""
    # Dedicated backend-only credential for SiliconFlow; never falls back to LLM_API_KEY
    siliconflow_api_key: str = ""
    embedding_model: str = ""
    embedding_model_version: str = "v1"
    embedding_dim: int = Field(default=1024, ge=1, le=8192)
    embedding_send_dimensions_param: bool = True
    # Fail-closed: external embedding endpoints are blocked unless explicitly authorized
    embedding_allow_external: bool = False
    embedding_allowed_local_hosts: list[str] = Field(
        default_factory=lambda: ["localhost", "127.0.0.1", "::1"]
    )
    embedding_timeout_seconds: float = Field(default=10.0, gt=0.1, le=120.0)
    embedding_batch_size: int = Field(default=32, ge=1, le=256)
    embedding_max_retries: int = Field(default=1, ge=0, le=3)

    # Calibrated hybrid retrieval floors & two-stage table catalog selection thresholds
    embedding_keyword_floor: float = Field(default=0.15, ge=0.0, le=1.0)
    embedding_fuzzy_floor: float = Field(default=0.22, ge=0.0, le=1.0)
    embedding_vector_floor: float = Field(default=0.45, ge=0.0, le=1.0)
    embedding_reliable_vector_threshold: float = Field(default=0.62, ge=0.0, le=1.0)
    table_catalog_top_k: int = Field(default=8, ge=1, le=20)
    table_catalog_scoped_dataset_limit: int = Field(default=5, ge=1, le=15)

    # Bounded LLM-assisted table selection (only for complex, close-score compliant candidates)
    table_arbitration_conflict_margin: float = Field(default=0.10, ge=0.0, le=1.0)
    table_selector_llm_enabled: bool = True
    table_selector_llm_margin: float = Field(default=0.10, ge=0.0, le=0.5)
    table_selector_llm_min_score: float = Field(default=0.15, ge=0.0, le=1.0)
    table_selector_llm_max_candidates: int = Field(default=5, ge=2, le=10)
    table_selector_llm_min_confidence: float = Field(default=0.70, ge=0.5, le=1.0)

    @field_validator("refresh_cookie_domain", mode="before")
    @classmethod
    def _empty_domain_to_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("jwt_algorithm")
    @classmethod
    def _validate_jwt_algorithm(cls, value: str) -> str:
        allowed = {"HS256", "HS384", "HS512"}
        if value not in allowed:
            raise ValueError(f"Unsupported jwt_algorithm '{value}'; allowed: {sorted(allowed)}")
        return value

    @field_validator("credentials_master_key")
    @classmethod
    def _validate_master_key_format(cls, value: str) -> str:
        if not value:
            return value
        if value.startswith(_PLACEHOLDER_PREFIX):
            raise ValueError("CREDENTIALS_MASTER_KEY still contains a placeholder value")
        try:
            raw = base64.b64decode(value, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ValueError("CREDENTIALS_MASTER_KEY must be valid base64") from exc
        if len(raw) != 32:
            raise ValueError(
                f"CREDENTIALS_MASTER_KEY must decode to exactly 32 bytes, got {len(raw)}"
            )
        return value

    @model_validator(mode="after")
    def _validate_production_security(self) -> Settings:
        if self.app_env in {"staging", "production"}:
            if self.jwt_secret_key.startswith("dev-only-") or self.jwt_secret_key.startswith(
                _PLACEHOLDER_PREFIX
            ):
                raise ValueError(
                    "JWT_SECRET_KEY must be set to a strong random secret in staging/production"
                )
            if not self.credentials_master_key:
                raise ValueError("CREDENTIALS_MASTER_KEY is required in staging/production")
            if not self.refresh_cookie_secure:
                raise ValueError("REFRESH_COOKIE_SECURE must be true in staging/production")
        if self.refresh_cookie_samesite == "none" and not self.refresh_cookie_secure:
            raise ValueError("REFRESH_COOKIE_SECURE must be true when SameSite=none")
        return self

    @property
    def is_production(self) -> bool:
        return self.app_env == "production"

    @property
    def docs_enabled(self) -> bool:
        return not self.is_production

    def get_credentials_key_bytes(self) -> bytes:
        """Return raw 32-byte AES-256-GCM key, raising ValueError if unset."""
        if not self.credentials_master_key:
            raise ValueError("CREDENTIALS_MASTER_KEY is not configured")
        return base64.b64decode(self.credentials_master_key, validate=True)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached singleton Settings instance."""
    return Settings()
