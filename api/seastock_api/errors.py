"""Turns everything that can fail into application/problem+json (RFC 9457).

The database raises its rules by name (database/migrations); each name maps to the problem type the
contracts give for it. A name that is not listed here is a bug and answers 500.
"""

import logging
import re
from uuid import uuid4

import psycopg
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from .core import Problem

log = logging.getLogger("seastock")

# raise exception '<name>' in database/migrations -> (status, problem type, title).
RAISED = {
    "forbidden": (403, "forbidden", "Not allowed"),
    "device_unknown": (404, "not-found", "Not found"),
    "device_final": (409, "device-not-active", "This tablet has already retired or been revoked"),
    "device_not_active": (401, "device-not-active", "This tablet has retired or been revoked"),
    "device_retire_requested_once": (409, "device-already-retiring", "This tablet is already prepared to retire"),
    "vessel_inactive": (409, "vessel-inactive", "This vessel is inactive"),
    "vessel_customer_fixed": (400, "validation", "A vessel's customer cannot change"),
    "code_final": (409, "code-not-open", "This code has already been used or cancelled"),
    "code_unknown": (409, "code-unknown", "This code is not valid"),
    "code_used": (409, "code-used", "This code has already been used"),
    "code_cancelled": (409, "code-cancelled", "This code was cancelled"),
    "code_expired": (409, "code-expired", "This code has expired"),
    "vessel_has_active_tablet": (409, "vessel-has-active-tablet", "This vessel already has a tablet"),
    "vessel_tablet_retiring": (409, "vessel-tablet-retiring", "The old tablet is waiting for its final sync"),
    "session_finished": (409, "session-finished", "This session has already finished"),
    "sync_final": (409, "session-finished", "This session has already finished"),
    "scan_final": (409, "already-matched", "This scan is already matched"),
    "quarantined_final": (409, "already-closed", "This held event is already closed"),
    "note_checked_in": (409, "note-checked-in", "This note is checked in, so its vessel cannot change"),
    "dn_not_read": (422, "dn-not-read", "The DN number could not be read, so nothing was stored"),
    "dn_number_in_use": (409, "dn-number-in-use", "A note with this DN number is already stored"),
    "article_number_fixed": (400, "validation", "An article number cannot change"),
}

# Unique rules, by constraint name.
UNIQUE = {
    "customer_customer_code_key": (409, "customer-code-in-use", "This customer ID is already used"),
    "vessel_imo_number_key": (409, "imo-in-use", "This IMO number is already used"),
    "app_user_email_key": (409, "email-in-use", "This e-mail is already used"),
    "article_article_number_key": (409, "article-number-in-use", "This article number is already used"),
    "delivery_note_dn_number_key": (409, "dn-number-in-use", "A note with this DN number is already stored"),
    "device_install_id_key": (409, "device-already-enrolled", "This install has already enrolled a tablet"),
    "device_public_key_key": (409, "device-already-enrolled", "This key has already enrolled a tablet"),
}

CHECKS = {
    "vessel_imo_not_blank": (400, "imo-required", "The IMO number is required"),
    "vessel_imo_clean": (400, "imo-required", "The IMO number is required"),
}

ROW = re.compile(r"^Row (\d+): (.*)$")


def respond(request: Request, status: int, code: str, title: str, detail=None, errors=None, headers=None) -> JSONResponse:
    body = {"type": f"/problems/{code}", "title": title, "status": status, "instance": request.url.path,
            "correlation_id": uuid4().hex[:10]}
    if detail:
        body["detail"] = detail
    if errors:
        body["errors"] = errors
    return JSONResponse(body, status, headers=headers, media_type="application/problem+json")


class TooManyAttempts(Problem):
    def __init__(self, retry_after: int):
        super().__init__(429, "too-many-attempts", "Too many attempts", f"Try again in {retry_after} seconds.")
        self.retry_after = retry_after


class ImportRefused(Problem):
    """One bad row refuses the whole file (ImportRefused in contracts/common.yaml)."""

    def __init__(self, row: int, message: str):
        super().__init__(422, "import-refused", "The file was refused; nothing was loaded",
                         errors=[{"field": f"row {row}", "message": message}])


def install(app: FastAPI) -> None:
    @app.exception_handler(Problem)
    def problem(request: Request, error: Problem):
        headers = {"Retry-After": str(error.retry_after)} if isinstance(error, TooManyAttempts) else None
        return respond(request, error.status, error.code, error.title, error.detail, error.errors, headers)

    @app.exception_handler(RequestValidationError)
    def invalid(request: Request, error: RequestValidationError):
        errors = [{"field": ".".join(str(p) for p in e["loc"] if p not in ("body", "query", "path", "header")) or "body",
                   "message": e["msg"]} for e in error.errors()]
        return respond(request, 400, "validation", "Some fields are not valid", errors=errors)

    @app.exception_handler(psycopg.errors.RaiseException)
    def raised(request: Request, error):
        known = RAISED.get(error.diag.message_primary)
        return respond(request, *known) if known else unexpected(request, error)

    @app.exception_handler(psycopg.errors.NoDataFound)
    def no_data(request: Request, error):
        return respond(request, 404, "not-found", "Not found")

    @app.exception_handler(psycopg.errors.UniqueViolation)
    def unique(request: Request, error):
        known = UNIQUE.get(error.diag.constraint_name)
        # Otherwise two requests raced for the same row (for example two codes issued at once).
        return respond(request, *known) if known else respond(request, 409, "conflict", "This changed at the same time; try again")

    @app.exception_handler(psycopg.errors.CheckViolation)
    def check(request: Request, error):
        known = CHECKS.get(error.diag.constraint_name) or (400, "validation", "Some fields are not valid")
        return respond(request, *known)

    @app.exception_handler(psycopg.errors.ForeignKeyViolation)
    def reference(request: Request, error):
        return respond(request, 404, "not-found", "Not found")

    @app.exception_handler(psycopg.Error)
    def unexpected(request: Request, error):
        log.error("Database error", exc_info=error)
        return respond(request, 500, "internal", "Something went wrong")


def import_refusal(error: psycopg.errors.RaiseException, file_rows: list[int]) -> ImportRefused | None:
    """import_refused from the database names the row by its place in the rows sent; this names the
    row in the file the admin opened instead."""
    if error.diag.message_primary != "import_refused":
        return None
    found = ROW.match(error.diag.message_detail or "")
    if not found:
        return None
    place = int(found.group(1))
    return ImportRefused(file_rows[place - 1] if 0 < place <= len(file_rows) else place, found.group(2))
