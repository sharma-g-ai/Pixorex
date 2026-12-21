"""contracts/domain-1-customers-vessels-users.yaml: the signed-in user, users and invites, customers,
vessels, the vessel import and the vessel password reset."""

from datetime import timedelta
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, File, Header, Query, Response, UploadFile
from pydantic import AwareDatetime

from ..auth import PpgAdmin, User
from ..core import (ACTIVE_DEVICE, Conn, Cursor, Limit, Problem, Where, audit, customer_ref, forbidden, if_set, one,
                    paged, scope, user_ref, vessel_in_scope, vessel_ref)
from ..schemas import (CustomerCreate, CustomerUpdate, InviteAccept, InviteCreate, InviteToken, PasswordReset, Region,
                       Role, UserUpdate, VesselCreate, VesselUpdate, sent)
from ..services import codes
from ..services.identity import KeycloakAdmin, provide_keycloak, split_name
from ..services.mailer import Mailer, provide_mailer
from ..services.uploads import read_upload, run_import, sheet_rows

router = APIRouter()

Secret = Annotated[str, Depends(codes.provide_secret)]
Mail = Annotated[Mailer, Depends(provide_mailer)]
Keycloak = Annotated[KeycloakAdmin, Depends(provide_keycloak)]

# 5 Nov screens: an invite lasts 7 days.
INVITE_DAYS = 7

# What each role may do: the same lists as the portal's Roles & permissions tab (web/src/data/roles.ts).
PERMISSIONS = {
    "ppg_admin": ["view-stock", "export", "view-review", "adjust-stock", "match-scans", "close-held-events",
                  "manage-customers", "manage-vessels", "import-vessels", "manage-tablets", "reset-vessel-password",
                  "manage-users", "manage-items", "view-audit"],
    "customer_admin": ["view-stock", "export", "view-review", "adjust-stock", "manage-vessels", "manage-tablets",
                       "reset-vessel-password", "manage-users", "view-audit"],
}

# The latest invite. A pending invite past its expiry is shown as expired.
LATEST_INVITE = f"""(select jsonb_build_object(
      'status', case when i.status = 'pending' and i.expires_at <= now() then 'expired' else i.status end,
      'sent_at', i.created_at, 'expires_at', i.expires_at, 'accepted_at', i.accepted_at,
      'created_by', {if_set('ib.id', user_ref('ib'))})
    from invite i left join app_user ib on ib.id = i.created_by
   where i.user_id = u.id order by i.created_at desc limit 1)"""

USER_SELECT = f"""
  select jsonb_build_object('id', u.id, 'email', u.email, 'full_name', u.full_name, 'job_title', u.job_title,
           'role', u.role, 'customer', {if_set('c.id', customer_ref())}, 'status', u.status,
           'last_sign_in_at', u.last_sign_in_at, 'invite', {LATEST_INVITE}) as row
    from app_user u left join customer c on c.id = u.customer_id"""

CUSTOMER_SELECT = f"""
  select {customer_ref()} || jsonb_build_object(
           'region', c.region, 'status', c.status, 'created_at', c.created_at,
           'vessels', (select count(*) from vessel cv where cv.customer_id = c.id),
           'customer_admins', (select count(*) from app_user cu where cu.customer_id = c.id and cu.role = 'customer_admin')) as row
    from customer c"""

OPEN_CODE = f"""(select jsonb_build_object('id', e.id, 'issued_by', {user_ref('eu')}, 'issued_at', e.issued_at,
                                        'expires_at', e.expires_at)
                   from device_enrolment_code e join app_user eu on eu.id = e.issued_by
                  where e.vessel_id = v.id and e.status = 'issued' and e.expires_at > now())"""

VESSEL_SELECT = f"""
  select {vessel_ref()} || jsonb_build_object(
           'status', v.status, 'baseline_captured_at', v.baseline_captured_at, 'last_synced_at', v.last_synced_at,
           'password_changed_at', v.password_changed_at, 'last_sign_in_at', v.last_sign_in_at,
           'active_device', {ACTIVE_DEVICE}, 'open_enrolment_code', {OPEN_CODE}) as row
    from vessel v join customer c on c.id = v.customer_id"""


def items(found: list[dict]) -> list[dict]:
    return [r["row"] for r in found]


# Me, users and invites
def get_user(conn, caller: dict, user_id: UUID) -> dict:
    """A user the caller manages, or 404: a Customer Admin manages their own customer's users only."""
    own = caller["customer_id"]
    return one(conn, f"{USER_SELECT} where u.id = %s and (%s::uuid is null or u.customer_id = %s)", user_id, own, own)["row"]


def invite_link(mailer: Mailer, token: str) -> str:
    """The token rides in the fragment, which browsers never send to a server, so it stays out of logs."""
    return f"{mailer.portal_url}/set-password#token={token}"


def send_invite(conn, mailer: Mailer, secret: str, user: dict, by: dict) -> dict:
    """Replaces any pending invite (one pending per user), stores only the keyed hash, and e-mails the
    link. The e-mail goes last, so a refused request never sends one."""
    conn.execute("""update invite set status = case when expires_at <= now() then 'expired' else 'cancelled' end
                     where user_id = %s and status = 'pending'""", (user["id"],))
    token = codes.new_invite_token()
    conn.execute("insert into invite (user_id, token_hash, expires_at, created_by) values (%s, %s, now() + %s, %s)",
                 (user["id"], codes.keyed_hash(secret, token), timedelta(days=INVITE_DAYS), by["id"]))
    mailer.send([user["email"]], "Your SeaStock invite",
                f"Hello {user['full_name']},\n\n{by['full_name']} has invited you to SeaStock.\n"
                f"Set your password here. The link works for {INVITE_DAYS} days:\n\n{invite_link(mailer, token)}\n")
    return get_user(conn, by, user["id"])["invite"]


@router.get("/me", operation_id="getMe")
def get_me(conn: Conn, user: User):
    row = one(conn, f"{USER_SELECT} where u.id = %s", user["id"])["row"]
    return {k: row[k] for k in ("id", "full_name", "email", "role", "customer")} | {"permissions": PERMISSIONS[user["role"]]}


@router.get("/users", operation_id="listUsers")
def list_users(conn: Conn, user: User, role: Role | None = None,
               status: Annotated[str | None, Query(pattern="^(invited|active|disabled)$")] = None,
               customer_id: UUID | None = None, q: str | None = None, cursor: Cursor = None, limit: Limit = 25):
    own = user["customer_id"]
    if own and customer_id and customer_id != own:
        raise forbidden()
    where = Where()
    where.when(own or customer_id, "u.customer_id = %s")
    where.when(role, "u.role = %s")
    where.when(status, "u.status = %s")
    where.search(q, "u.full_name", "u.email")
    found, page = paged(conn, f"{USER_SELECT} where {where} order by u.full_name, u.id", where.params, cursor, limit)
    return {"items": items(found), "page": page}


@router.post("/users", operation_id="inviteUser", status_code=201)
def invite_user(body: InviteCreate, conn: Conn, user: User, mailer: Mail, secret: Secret,
                idempotency_key: Annotated[UUID, Header()]):
    if body.role == "customer_admin" and body.customer_id is None:
        raise Problem(400, "validation", "Some fields are not valid",
                      errors=[{"field": "customer_id", "message": "Required for a Customer Admin."}])
    if body.role == "ppg_admin" and body.customer_id is not None:
        raise Problem(400, "validation", "Some fields are not valid",
                      errors=[{"field": "customer_id", "message": "Not allowed for a PPG Admin."}])
    own = user["customer_id"]
    if own and (body.role != "customer_admin" or body.customer_id != own):
        raise forbidden()
    if body.customer_id:
        one(conn, "select 1 from customer where id = %s", body.customer_id)
    created = conn.execute(
        """insert into app_user (role, customer_id, email, full_name, job_title) values (%s, %s, %s, %s, %s)
           returning id, email, full_name, customer_id""",
        (body.role, body.customer_id, body.email.strip().lower(), body.full_name.strip(), body.job_title),
    ).fetchone()
    audit(conn, user, "users", "user_invited", "app_user", created["id"],
          f"{user['full_name']} invited {created['full_name']}.", customer_id=created["customer_id"])
    send_invite(conn, mailer, secret, created, user)
    return get_user(conn, user, created["id"])


@router.patch("/users/{user_id}", operation_id="updateUser")
def update_user(user_id: UUID, body: UserUpdate, conn: Conn, user: User):
    target = get_user(conn, user, user_id)
    changes = sent(body)
    if user["customer_id"] and ({"role", "customer_id"} & changes.keys()):
        raise forbidden()
    if user_id == user["id"] and ({"role", "status"} & changes.keys()):
        raise forbidden()
    if "status" in changes and target["status"] == "invited":
        raise Problem(409, "invite-not-accepted", "This user has not accepted their invite")
    role = changes.get("role", target["role"])
    customer = changes["customer_id"] if "customer_id" in changes else (target["customer"] or {}).get("id")
    if (role == "ppg_admin") != (customer is None):
        raise Problem(400, "validation", "Some fields are not valid",
                      errors=[{"field": "customer_id", "message": "A Customer Admin needs a customer; a PPG Admin has none."}])
    if changes.get("customer_id"):
        one(conn, "select 1 from customer where id = %s", changes["customer_id"])
    assignments = ", ".join(f"{field} = %s" for field in changes)
    conn.execute(f"update app_user set {assignments} where id = %s", [*changes.values(), user_id])
    audit(conn, user, "users", "user_updated", "app_user", user_id, f"{user['full_name']} updated {target['full_name']}.",
          customer_id=customer, details={"fields": sorted(changes)})
    return get_user(conn, user, user_id)


@router.post("/users/{user_id}/invite", operation_id="resendInvite", status_code=201)
def resend_invite(user_id: UUID, conn: Conn, user: User, mailer: Mail, secret: Secret,
                  idempotency_key: Annotated[UUID, Header()]):
    target = get_user(conn, user, user_id)
    if target["status"] != "invited":
        raise Problem(409, "invite-already-accepted", "This user has already accepted")
    audit(conn, user, "users", "invite_resent", "app_user", user_id, f"{user['full_name']} resent the invite to {target['full_name']}.",
          customer_id=(target["customer"] or {}).get("id"))
    return send_invite(conn, mailer, secret, target, user)


@router.delete("/users/{user_id}/invite", operation_id="cancelInvite", status_code=204)
def cancel_invite(user_id: UUID, conn: Conn, user: User):
    target = get_user(conn, user, user_id)
    cancelled = conn.execute("""update invite set status = 'cancelled'
                                 where user_id = %s and status = 'pending' and expires_at > now() returning id""",
                             (user_id,)).fetchone()
    if cancelled is None:
        raise Problem(409, "no-pending-invite", "There is no pending invite")
    audit(conn, user, "users", "invite_cancelled", "app_user", user_id,
          f"{user['full_name']} cancelled the invite to {target['full_name']}.", customer_id=(target["customer"] or {}).get("id"))
    return Response(status_code=204)


def pending_invite(conn, secret: str, token: str) -> dict:
    """The invite for this token, if it can still be accepted."""
    invite = conn.execute(
        f"""select i.id, i.status, i.expires_at, i.expires_at <= now() as past, u.id as user_id, u.email, u.full_name,
                   u.role, u.customer_id, {if_set('c.id', customer_ref())} as customer
              from invite i join app_user u on u.id = i.user_id left join customer c on c.id = u.customer_id
             where i.token_hash = %s""", (codes.keyed_hash(secret, token),)).fetchone()
    if invite is None:
        raise Problem(404, "invite-unknown", "This invite link is not valid")
    if invite["status"] == "accepted":
        raise Problem(409, "invite-already-accepted", "This invite has already been accepted")
    if invite["status"] == "cancelled":
        raise Problem(409, "invite-cancelled", "This invite was cancelled")
    if invite["status"] == "expired" or invite["past"]:
        raise Problem(409, "invite-expired", "This invite has expired")
    return invite


@router.post("/invites/preview", operation_id="previewInvite")
def preview_invite(body: InviteToken, conn: Conn, secret: Secret):
    invite = pending_invite(conn, secret, body.token)
    return {k: invite[k] for k in ("email", "full_name", "role", "customer", "expires_at")}


@router.post("/invites/accept", operation_id="acceptInvite", status_code=204)
def accept_invite(body: InviteAccept, conn: Conn, secret: Secret, keycloak: Keycloak):
    invite = pending_invite(conn, secret, body.token)
    conn.execute("update invite set status = 'accepted', accepted_at = now() where id = %s", (invite["id"],))
    conn.execute("update app_user set status = 'active' where id = %s", (invite["user_id"],))
    audit(conn, {"id": invite["user_id"]}, "users", "invite_accepted", "app_user", invite["user_id"],
          f"{invite['full_name']} accepted the invite.", customer_id=invite["customer_id"])
    # Keycloak last: a refused password (policy) raises, and the whole acceptance rolls back.
    subject = keycloak.ensure_user(invite["email"], *split_name(invite["full_name"]), email=invite["email"])
    keycloak.set_password(subject, body.password)
    return Response(status_code=204)


# Customers
def get_customer(conn, customer_id: UUID) -> dict:
    return one(conn, f"{CUSTOMER_SELECT} where c.id = %s", customer_id)["row"]


@router.get("/customers", operation_id="listCustomers")
def list_customers(conn: Conn, user: User, status: Annotated[str | None, Query(pattern="^(active|inactive)$")] = None,
                   region: Region | None = None, q: str | None = None, cursor: Cursor = None, limit: Limit = 25):
    where = Where()
    where.when(user["customer_id"], "c.id = %s")
    where.when(status, "c.status = %s")
    where.when(region, "c.region = %s")
    where.search(q, "c.name", "c.customer_code")
    found, page = paged(conn, f"{CUSTOMER_SELECT} where {where} order by c.name, c.id", where.params, cursor, limit)
    return {"items": items(found), "page": page}


@router.post("/customers", operation_id="createCustomer", status_code=201)
def create_customer(body: CustomerCreate, conn: Conn, user: PpgAdmin, idempotency_key: Annotated[UUID, Header()]):
    created = conn.execute("insert into customer (customer_code, name, region) values (%s, %s, %s) returning id",
                           (body.customer_code.strip(), body.name.strip(), body.region)).fetchone()
    audit(conn, user, "customers_vessels", "customer_created", "customer", created["id"],
          f"{user['full_name']} added customer {body.name.strip()}.", customer_id=created["id"])
    return get_customer(conn, created["id"])


@router.patch("/customers/{customer_id}", operation_id="updateCustomer")
def update_customer(customer_id: UUID, body: CustomerUpdate, conn: Conn, user: PpgAdmin):
    existing = get_customer(conn, customer_id)
    changes = {k: v.strip() if isinstance(v, str) and k in ("customer_code", "name") else v for k, v in sent(body).items()}
    assignments = ", ".join(f"{field} = %s" for field in changes)
    conn.execute(f"update customer set {assignments} where id = %s", [*changes.values(), customer_id])
    audit(conn, user, "customers_vessels", "customer_updated", "customer", customer_id,
          f"{user['full_name']} updated customer {existing['name']}.", customer_id=customer_id, details={"fields": sorted(changes)})
    return get_customer(conn, customer_id)


# Vessels
def get_vessel_row(conn, vessel_id: UUID) -> dict:
    return one(conn, f"{VESSEL_SELECT} where v.id = %s", vessel_id)["row"]


def clean_imo(conn, value: str, field: str = "imo_number") -> str:
    """The one IMO rule is the database's clean_imo(); blank after cleaning is refused."""
    imo = conn.execute("select clean_imo(%s) as imo", (value,)).fetchone()["imo"]
    if not imo:
        raise Problem(400, "imo-required", "The IMO number is required",
                      errors=[{"field": field, "message": "Blank after removing spaces, punctuation and the IMO prefix."}])
    return imo


@router.get("/vessels", operation_id="listVessels")
def list_vessels(conn: Conn, user: User, customer_id: UUID | None = None,
                 status: Annotated[str | None, Query(pattern="^(active|inactive)$")] = None,
                 synced_before: AwareDatetime | None = None, q: str | None = None,
                 cursor: Cursor = None, limit: Limit = 25):
    where = Where()
    scope(where, conn, user, customer_id)
    where.when(status, "v.status = %s")
    where.when(synced_before, "(v.last_synced_at is null or v.last_synced_at < %s)")
    where.search(q, "v.name", "v.imo_number")
    found, page = paged(conn, f"{VESSEL_SELECT} where {where} order by v.name, v.id", where.params, cursor, limit)
    return {"items": items(found), "page": page}


@router.post("/vessels", operation_id="createVessel", status_code=201)
def create_vessel(body: VesselCreate, conn: Conn, user: User, idempotency_key: Annotated[UUID, Header()]):
    if user["customer_id"] and body.customer_id != user["customer_id"]:
        raise forbidden()
    one(conn, "select 1 from customer where id = %s", body.customer_id)
    imo = clean_imo(conn, body.imo_number)
    created = conn.execute("insert into vessel (customer_id, imo_number, name) values (%s, %s, %s) returning id",
                           (body.customer_id, imo, body.name.strip())).fetchone()
    audit(conn, user, "customers_vessels", "vessel_created", "vessel", created["id"],
          f"{user['full_name']} added vessel {body.name.strip()} (IMO {imo}).", vessel_id=created["id"])
    return get_vessel_row(conn, created["id"])


VESSEL_COLUMNS = {"customer_code": "customer_code", "imo_number": "imo_number", "name": "name"}


@router.post("/vessels/import", operation_id="importVessels")
def import_vessels(conn: Conn, user: PpgAdmin, file: Annotated[UploadFile, File()], dry_run: bool = False):
    rows = sheet_rows(read_upload(file), VESSEL_COLUMNS)
    return run_import(conn, "import_vessels", rows, user, dry_run)


@router.get("/vessels/{vessel_id}", operation_id="getVessel")
def get_vessel(vessel_id: UUID, conn: Conn, user: User):
    vessel_in_scope(conn, user, vessel_id)
    return get_vessel_row(conn, vessel_id)


@router.patch("/vessels/{vessel_id}", operation_id="updateVessel")
def update_vessel(vessel_id: UUID, body: VesselUpdate, conn: Conn, user: User):
    vessel_in_scope(conn, user, vessel_id)
    existing = get_vessel_row(conn, vessel_id)
    changes = sent(body)
    if "imo_number" in changes:
        if user["role"] != "ppg_admin":
            raise forbidden()
        changes["imo_number"] = clean_imo(conn, changes["imo_number"])
    if "name" in changes:
        changes["name"] = changes["name"].strip()
    assignments = ", ".join(f"{field} = %s" for field in changes)
    conn.execute(f"update vessel set {assignments} where id = %s", [*changes.values(), vessel_id])
    details = {"fields": sorted(changes)}
    if "imo_number" in changes and changes["imo_number"] != existing["imo_number"]:
        details |= {"imo_before": existing["imo_number"], "imo_after": changes["imo_number"]}
    audit(conn, user, "customers_vessels", "vessel_updated", "vessel", vessel_id,
          f"{user['full_name']} updated vessel {existing['name']}.", vessel_id=vessel_id, details=details)
    return get_vessel_row(conn, vessel_id)


def vessel_username(imo: str) -> str:
    """The vessel's sign-in name in Keycloak. Data Models v5 does not name it; set here, to confirm."""
    return f"vessel-{imo.lower()}"


@router.post("/vessels/{vessel_id}/password-reset", operation_id="recordVesselPasswordReset", status_code=204)
def reset_vessel_password(vessel_id: UUID, body: PasswordReset, conn: Conn, user: User, keycloak: Keycloak):
    vessel_in_scope(conn, user, vessel_id)
    conn.execute("select record_vessel_password_reset(%s, %s)", (vessel_id, user["id"]))
    vessel = one(conn, "select imo_number, name, auth_subject from vessel where id = %s", vessel_id)
    subject = vessel["auth_subject"]
    if subject is None:
        subject = keycloak.ensure_user(vessel_username(vessel["imo_number"]), vessel["name"], vessel["imo_number"])
        conn.execute("update vessel set auth_subject = %s where id = %s", (subject, vessel_id))
    # Keycloak last: if it refuses the password, the recorded reset rolls back with the request.
    keycloak.set_password(subject, body.new_password)
    return Response(status_code=204)
