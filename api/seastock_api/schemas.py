"""Request bodies, one per contract request schema. Unknown fields are refused (additionalProperties:
false in the contracts). Sync events are not here: each event is checked on its own in
routers/tablets_sync.py, so one bad event never fails the upload."""

from datetime import datetime
from typing import Annotated, Any, ClassVar, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator

Text = Annotated[str, Field(min_length=1)]
Role = Literal["ppg_admin", "customer_admin"]
Region = Literal["EMEA", "APAC", "USCA"]
ActiveStatus = Literal["active", "inactive"]
ItemClass = Literal["paint", "misc"]
ComponentType = Literal["base", "hardener", "thinner", "set", "other"]
ArticleStatus = Literal["active", "retired"]
ArticleNumber = Annotated[str, Field(pattern=r"^[0-9]{5,8}$")]
EnrolmentCode = Annotated[str, Field(pattern=r"^[0-9]{6}$")]
Liters = Annotated[float, Field(gt=0)]
Email = Annotated[str, Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$", max_length=320)]


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Patch(Body):
    """A PATCH body: at least one field (minProperties: 1), and null only where the contract allows it."""

    nullable: ClassVar[frozenset[str]] = frozenset()

    @model_validator(mode="after")
    def check_sent(self):
        if not self.model_fields_set:
            raise ValueError("Send at least one field.")
        for name in self.model_fields_set - self.nullable:
            if getattr(self, name) is None:
                raise ValueError(f"{name} cannot be null.")
        return self


# Domain 1
class InviteCreate(Body):
    email: Email
    full_name: Text
    job_title: str | None = None
    role: Role
    customer_id: UUID | None = None


class UserUpdate(Patch):
    nullable = frozenset({"job_title", "customer_id"})
    full_name: Text | None = None
    job_title: str | None = None
    role: Role | None = None
    customer_id: UUID | None = None
    status: Literal["active", "disabled"] | None = None


class InviteToken(Body):
    token: Text


class InviteAccept(InviteToken):
    password: Annotated[str, Field(min_length=8)]


class CustomerCreate(Body):
    customer_code: Text
    name: Text
    region: Region


class CustomerUpdate(Patch):
    customer_code: Text | None = None
    name: Text | None = None
    region: Region | None = None
    status: ActiveStatus | None = None


class VesselCreate(Body):
    imo_number: Text
    name: Text
    customer_id: UUID


class VesselUpdate(Patch):
    name: Text | None = None
    imo_number: Text | None = None
    status: ActiveStatus | None = None


class PasswordReset(Body):
    new_password: Annotated[str, Field(min_length=12)]


# Domain 2
class Revoke(Body):
    reason: Annotated[str, Field(min_length=1, max_length=500)]


class CodeCheck(Body):
    code: EnrolmentCode
    install_id: Text


class Enrol(CodeCheck):
    public_key: Text
    platform: Literal["android", "ios"]
    model: Text
    os_version: str
    app_version: str


class SyncStart(Body):
    client_sync_id: UUID
    client_clock_at: AwareDatetime
    app_version: str


class Events(Body):
    events: Annotated[list[Any], Field(min_length=1, max_length=200)]


class SyncComplete(Body):
    events_sent: Annotated[int, Field(ge=0)]


class CloseHeldEvent(Body):
    outcome: Literal["resolved", "dismissed"]
    resolution_note: Annotated[str, Field(min_length=1, max_length=1000)]


# Domain 3
class ArticleCreate(Body):
    article_number: ArticleNumber
    product_name: Text
    item_class: ItemClass = "paint"
    shade: str | None = None
    component_type: ComponentType | None = None
    unit_volume_liters: Liters | None = None


class ArticleUpdate(Patch):
    nullable = frozenset({"shade", "component_type", "unit_volume_liters"})
    product_name: Text | None = None
    item_class: ItemClass | None = None
    shade: str | None = None
    component_type: ComponentType | None = None
    unit_volume_liters: Liters | None = None
    status: ArticleStatus | None = None


# Domain 4
class Assign(Body):
    vessel_id: UUID


# Domain 5
class PortalAdjustment(Body):
    article_id: UUID
    quantity_cans: int
    reason: Annotated[str, Field(min_length=1, max_length=500)]
    recorded_at: AwareDatetime | None = None

    @field_validator("quantity_cans")
    @classmethod
    def not_zero(cls, value: int) -> int:
        if value == 0:
            raise ValueError("Must not be 0.")
        return value

    @field_validator("recorded_at")
    @classmethod
    def not_future(cls, value: datetime | None) -> datetime | None:
        from datetime import UTC
        if value is not None and value > datetime.now(UTC):
            raise ValueError("Must not be in the future.")
        return value


class Match(Body):
    article_id: UUID


def sent(body: BaseModel) -> dict:
    """Only the fields the caller sent (PATCH: only the fields sent change)."""
    return body.model_dump(exclude_unset=True)
