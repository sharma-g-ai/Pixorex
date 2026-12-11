"""Worker settings, checked at start. TODO (A0, PX-10-T03): secrets from Vault."""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from psycopg.conninfo import conninfo_to_dict
from pydantic import AnyHttpUrl, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class WorkerSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PIXOREX_", frozen=True, extra="ignore")

    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    worker_database_url: SecretStr  # the pixorex_worker role
    # all: every job. extraction: AI extraction of scans only. general: everything else
    # (emails, exports, scheduled jobs, Keycloak re-read).
    worker_role: Literal["all", "extraction", "general"] = "all"
    worker_tick_s: float = 15.0  # how often the outbox is checked (Compose sets 1 for extraction)
    # Extraction role: claim loops per container, so AI calls open at once per container. Keep
    # containers times this within what the OpenAI account accepts at the same time.
    extraction_concurrency: int = Field(default=4, ge=1, le=32)
    worker_jobs_every_s: float = 60.0  # how often the scheduled jobs run
    worker_keycloak_every_s: float = 300.0  # how often Keycloak's stored events are re-read

    # Keycloak admin access, to re-read stored sign-in events (docs/keycloak.md 8.4).
    # Unset secret: the reconciliation job doesn't run.
    keycloak_realm_url: str = "http://localhost:8080/realms/pixorex"
    keycloak_admin_client_id: str = "pixorex-api-admin"
    keycloak_admin_secret: SecretStr | None = None

    minio_url: AnyHttpUrl = AnyHttpUrl("http://localhost:9000")
    minio_access_key: str | None = None
    minio_secret_key: SecretStr | None = None
    minio_bucket: str = "pixorex"

    # AI Inference Proxy (OpenAI, direct), for scan extraction. Unset key: extraction waits
    # and retries, then the attempt fails.
    openai_url: AnyHttpUrl = AnyHttpUrl("https://api.openai.com/v1")
    openai_api_key: SecretStr | None = None
    openai_model: str = "gpt-5.6-terra"
    ai_timeout_s: float = 60.0

    # Offline capture pilot: text-only extraction (docs/offline-queue-pilot/ai-provider.md).
    # Its own provider settings: the V1 openai_* values above are never used for it.
    ocr_ai_provider: Literal["stub", "openai_compatible"] = "stub"
    ocr_ai_url: str = ""
    ocr_ai_api_key: SecretStr | None = None
    ocr_ai_model: str = "stub-v1"
    ocr_ai_reasoning_effort: str | None = None
    ocr_ai_json_mode: bool = True
    ocr_ai_timeout_s: float = 60.0
    ocr_ai_stub_log: Path | None = None  # JSON Lines request log of the stub (Gate 1)
    ocr_ai_stub_faults: Path | None = None  # one-shot fault switches for the stub (Gate 2)
    ocr_text_format: Literal["layout", "flat"] = "layout"
    ocr_include_barcodes: bool = True
    ocr_lease_margin_s: float = 30.0  # the lease is the AI timeout plus this
    ocr_retry_rule: Literal["hold", "deadline"] = "hold"  # O-20 / P-12, compared in Gate 2
    ocr_backoff_initial_s: float = 2.0
    ocr_backoff_max_s: float = 30.0
    ocr_retry_horizon_s: float = 4 * 3600.0  # hold: park after this
    ocr_deadline_s: float = 180.0  # production's rule: the attempt ends (and counts) after this
    ocr_config_retry_s: float = 60.0  # jobs wait this long while a configuration is paused
    ocr_breaker_consecutive: int = 3
    ocr_breaker_window_failures: int = 5
    ocr_breaker_window_s: float = 60.0
    ocr_breaker_cool_down_s: float = 30.0
    ocr_breaker_cool_down_max_s: float = 300.0
    ocr_auto_redrive_per_tick: int = 5

    invite_base_url: AnyHttpUrl = AnyHttpUrl("http://localhost:5173")  # the web app
    smtp_host: str = "localhost"
    smtp_port: int = 1025
    smtp_user: str | None = None
    smtp_password: SecretStr | None = None
    smtp_starttls: bool = False
    smtp_from: str = "no-reply@pixorex.local"
    smtp_from_name: str = "Pixorex"
    local_smtp_host: str = "mailpit"
    local_smtp_port: int = 1025

    @field_validator(
        "smtp_password",
        "smtp_user",
        "minio_access_key",
        "minio_secret_key",
        "openai_api_key",
        "ocr_ai_api_key",
        "keycloak_admin_secret",
        mode="before",
    )
    @classmethod
    def _empty_is_unset(cls, value: object) -> object:
        return None if value == "" else value

    @field_validator("worker_database_url")
    @classmethod
    def _worker_role(cls, value: SecretStr) -> SecretStr:
        if conninfo_to_dict(value.get_secret_value()).get("user") != "pixorex_worker":
            raise ValueError("worker_database_url must name the pixorex_worker role")
        return value


@lru_cache
def get_worker_settings() -> WorkerSettings:
    return WorkerSettings()  # values come from the environment
