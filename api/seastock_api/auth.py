"""Who is calling (contracts/common.yaml): a portal user, an enrolled tablet, or the delivery note intake."""

import hmac
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from fastapi import Depends, Header, Request

from .config import settings
from .core import Conn, Problem, forbidden, not_configured
from .services import signatures
from .services.identity import TokenVerifier, provide_verifier, unauthorized


def bearer(authorization: Annotated[str | None, Header()] = None) -> str:
    if not authorization or not authorization.lower().startswith("bearer ") or not authorization[7:].strip():
        raise unauthorized()
    return authorization[7:].strip()


Verifier = Annotated[TokenVerifier, Depends(provide_verifier)]


def portal_user(conn: Conn, verifier: Verifier, token: Annotated[str, Depends(bearer)]) -> dict:
    """The active app_user whose e-mail the token carries (v5: matched by e-mail, lower case).

    Only a verified e-mail counts, so an account that merely claims an address gets nothing. The
    token's auth_time (when the person signed in to Keycloak) is kept as last_sign_in_at.
    """
    claims = verifier.claims(token)
    email = claims.get("email")
    if not isinstance(email, str) or not email.strip() or claims.get("email_verified") is not True:
        raise unauthorized()
    user = conn.execute("select * from app_user where email = %s and status = 'active'", (email.strip().lower(),)).fetchone()
    if user is None:
        raise unauthorized()
    signed_in = claims.get("auth_time")
    if isinstance(signed_in, int | float) and not isinstance(signed_in, bool):
        at = datetime.fromtimestamp(signed_in, UTC)
        if user["last_sign_in_at"] is None or user["last_sign_in_at"] < at:
            conn.execute("update app_user set last_sign_in_at = %s where id = %s", (at, user["id"]))
            user["last_sign_in_at"] = at
    return user


User = Annotated[dict, Depends(portal_user)]


def ppg_admin(user: User) -> dict:
    if user["role"] != "ppg_admin":
        raise forbidden()
    return user


PpgAdmin = Annotated[dict, Depends(ppg_admin)]


@dataclass(frozen=True)
class Signed:
    """What a tablet call carries for its signature check."""
    device_id: str | None
    timestamp: str | None
    signature: str | None
    message: bytes | None


async def signed_request(request: Request, x_device_id: Annotated[str | None, Header()] = None,
                         x_timestamp: Annotated[str | None, Header()] = None,
                         x_signature: Annotated[str | None, Header()] = None) -> Signed:
    """Reads the body once (FastAPI keeps it for the endpoint) and builds the signed message."""
    if not (x_device_id and x_timestamp and x_signature):
        return Signed(None, None, None, None)
    path = request.scope.get("raw_path", request.url.path.encode()).decode("latin-1")
    query = request.scope.get("query_string", b"").decode("latin-1")
    message = signatures.signed_message(request.method, f"{path}?{query}" if query else path, x_timestamp, await request.body())
    return Signed(x_device_id, x_timestamp, x_signature, message)


def tablet(conn: Conn, signed: Annotated[Signed, Depends(signed_request)]) -> dict:
    """An active tablet whose signature verifies with its enrolled public key. The request then runs
    as seastock_tablet for that device, so row-level security keeps it to its own vessel."""
    if signed.message is None:
        raise Problem(401, "unauthorized", "Signed tablet call required")
    try:
        device_id = UUID(signed.device_id)
        datetime.fromisoformat(signed.timestamp.replace("Z", "+00:00"))
    except ValueError as error:
        raise Problem(401, "unauthorized", "Signed tablet call required") from error
    device = conn.execute("select id, vessel_id, status, public_key, retire_requested_at from device where id = %s",
                          (device_id,)).fetchone()
    if device is None or not signatures.is_valid(device["public_key"], signed.signature, signed.message):
        raise Problem(401, "unauthorized", "The signature is not valid")
    if device["status"] != "active":
        raise Problem(401, "device-not-active", "This tablet has retired or been revoked")
    act_as_tablet(conn, device["id"])
    return device


def act_as_tablet(conn, device_id: UUID) -> None:
    conn.execute("select set_config('seastock.device_id', %s, true)", (str(device_id),))
    conn.execute("set local role seastock_tablet")


def act_as_api(conn) -> None:
    """Back to seastock_api inside the same transaction: for the actions only the API may call, and
    for tablet reads, which reuse the portal queries filtered to the tablet's own vessel."""
    conn.execute("reset role")


Tablet = Annotated[dict, Depends(tablet)]


def intake(x_intake_key: Annotated[str | None, Header()] = None) -> None:
    """The ERP side's server-to-server key (intakeKey). Compared in constant time."""
    expected = settings().intake_key
    if not expected:
        raise not_configured("intake")
    if not x_intake_key or not hmac.compare_digest(x_intake_key.encode(), expected.encode()):
        raise Problem(401, "unauthorized", "Intake key required")


Intake = Annotated[None, Depends(intake)]
