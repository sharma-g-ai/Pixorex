"""Settings, read from the environment. Nothing secret lives in the repository.

Each outside service is optional at start-up: an endpoint that needs one answers 503
"<service>-not-configured" until its settings are present, so nothing pretends to work.
"""

import os
from dataclasses import dataclass
from functools import lru_cache


def _get(name: str) -> str | None:
    value = os.environ.get(name, "").strip()
    return value or None


@dataclass(frozen=True)
class Settings:
    database_url: str | None
    # Enrolment codes are stored as HMAC-SHA256(code, this secret) (Data Models v5).
    code_secret: str | None
    # Keycloak: token checks (issuer) and the admin API that sets passwords.
    keycloak_url: str | None
    keycloak_realm: str | None
    keycloak_audience: str | None
    keycloak_admin_client_id: str | None
    keycloak_admin_client_secret: str | None
    # Object storage for delivery note PDFs (any S3-compatible store).
    storage_bucket: str | None
    storage_endpoint: str | None
    storage_region: str | None
    link_seconds: int
    # The extraction service that reads a delivery note PDF.
    extraction_url: str | None
    # Server-to-server key for the delivery note intake.
    intake_key: str | None
    # Invite e-mails.
    smtp_host: str | None
    smtp_port: int
    smtp_user: str | None
    smtp_password: str | None
    mail_from: str | None
    portal_url: str | None
    # Tablet models on the supported list (comma separated). An unlisted model is a warning only.
    supported_models: frozenset[str]
    # The largest file accepted by the imports and the delivery note intake.
    max_upload_bytes: int

    @property
    def keycloak_issuer(self) -> str | None:
        if self.keycloak_url and self.keycloak_realm:
            return f"{self.keycloak_url.rstrip('/')}/realms/{self.keycloak_realm}"
        return None


@lru_cache
def settings() -> Settings:
    return Settings(
        database_url=_get("SEASTOCK_DATABASE_URL"),
        code_secret=_get("SEASTOCK_CODE_SECRET"),
        keycloak_url=_get("SEASTOCK_KEYCLOAK_URL"),
        keycloak_realm=_get("SEASTOCK_KEYCLOAK_REALM"),
        keycloak_audience=_get("SEASTOCK_KEYCLOAK_AUDIENCE"),
        keycloak_admin_client_id=_get("SEASTOCK_KEYCLOAK_ADMIN_CLIENT_ID"),
        keycloak_admin_client_secret=_get("SEASTOCK_KEYCLOAK_ADMIN_CLIENT_SECRET"),
        storage_bucket=_get("SEASTOCK_STORAGE_BUCKET"),
        storage_endpoint=_get("SEASTOCK_STORAGE_ENDPOINT"),
        storage_region=_get("SEASTOCK_STORAGE_REGION"),
        link_seconds=int(_get("SEASTOCK_LINK_SECONDS") or 300),
        extraction_url=_get("SEASTOCK_EXTRACTION_URL"),
        intake_key=_get("SEASTOCK_INTAKE_KEY"),
        smtp_host=_get("SEASTOCK_SMTP_HOST"),
        smtp_port=int(_get("SEASTOCK_SMTP_PORT") or 587),
        smtp_user=_get("SEASTOCK_SMTP_USER"),
        smtp_password=_get("SEASTOCK_SMTP_PASSWORD"),
        mail_from=_get("SEASTOCK_MAIL_FROM"),
        portal_url=_get("SEASTOCK_PORTAL_URL"),
        supported_models=frozenset(m.strip() for m in (_get("SEASTOCK_SUPPORTED_MODELS") or "").split(",") if m.strip()),
        max_upload_bytes=int(_get("SEASTOCK_MAX_UPLOAD_MB") or 25) * 1024 * 1024,
    )
