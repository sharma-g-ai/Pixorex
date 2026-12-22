"""Contracts 1.12, 1.13, 1.15: units and the BU Admins who run them."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Header, Request, Response

from app.auth.context import SignedIn
from app.core.paging import Cursor, Limit
from app.services import business_units, idempotency, mail

router = APIRouter(tags=["Business units"])


class CreatedUnit(business_units.BusinessUnit):
    """Contract 1.13: the unit, and whether its BU Admin's invite email went out."""

    invite_email_sent: bool | None


@router.get("/business-units", operation_id="listBusinessUnits")
async def list_units(
    session: SignedIn, no_bu_admin: bool = False, cursor: Cursor = None, limit: Limit = 25
) -> business_units.UnitPage:
    return await business_units.list_page(
        session, vacant_only=no_bu_admin, cursor=cursor, limit=limit
    )


@router.post(
    "/business-units",
    operation_id="createBusinessUnit",
    status_code=201,
    response_model=CreatedUnit,
)
async def create_unit(
    body: business_units.NewUnit,
    session: SignedIn,
    request: Request,
    idempotency_key: Annotated[UUID, Header()],
) -> Response:
    async def run() -> Response:
        unit, mail_to = await business_units.create(session, body)
        sent = None
        if mail_to:  # sent once: a repeated request returns the stored answer, no new email
            email, token = mail_to
            sent = await mail.send_invite(
                request.app.state.settings, to=email, token=token, role="bu_admin"
            )
        created = CreatedUnit(**unit.model_dump(), invite_email_sent=sent)
        return idempotency.json_response(created, 201)

    return await idempotency.once(session, request, idempotency_key, run)


@router.get("/bu-admins", operation_id="listBuAdmins")
async def list_bu_admins(
    session: SignedIn, cursor: Cursor = None, limit: Limit = 25
) -> business_units.BuAdminPage:
    return await business_units.admins_page(session, cursor=cursor, limit=limit)
