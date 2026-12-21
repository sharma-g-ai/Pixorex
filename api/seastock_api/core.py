"""What every router shares: the connection, errors, scope, paging, CSV and the JSON fragments."""

import base64
import csv
import io
from collections.abc import Sequence
from datetime import date
from typing import Annotated
from uuid import UUID

import psycopg
from fastapi import Depends, Query, Request
from fastapi.responses import Response
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .config import settings

Limit = Annotated[int, Query(ge=1, le=100)]
Cursor = Annotated[str | None, Query()]


class Problem(Exception):
    """An RFC 9457 error. code becomes the type URI, /problems/<code>."""

    def __init__(self, status: int, code: str, title: str, detail: str | None = None, errors: list | None = None):
        super().__init__(title)
        self.status, self.code, self.title, self.detail, self.errors = status, code, title, detail, errors


def not_found() -> Problem:
    return Problem(404, "not-found", "Not found")


def forbidden() -> Problem:
    return Problem(403, "forbidden", "Not allowed")


def not_configured(service: str) -> Problem:
    """An outside service the endpoint needs has no settings yet. Nothing is recorded."""
    return Problem(503, f"{service}-not-configured", f"{service.capitalize()} is not configured yet")


def get_conn():
    """One connection and one transaction per request; it rolls back if anything raises."""
    dsn = settings().database_url
    if not dsn:
        raise not_configured("database")
    with psycopg.connect(dsn, row_factory=dict_row, options="-c timezone=UTC") as conn:
        yield conn


Conn = Annotated[psycopg.Connection, Depends(get_conn, scope="function")]


def one(conn, sql: str, *params) -> dict:
    """The row, or 404."""
    row = conn.execute(sql, params).fetchone()
    if row is None:
        raise not_found()
    return row


class Where:
    """Builds a WHERE clause and its parameters together."""

    def __init__(self):
        self.clauses, self.params = ["true"], []

    def add(self, clause: str, *params):
        self.clauses.append(clause)
        self.params.extend(params)

    def when(self, value, clause: str, *params):
        """Adds the clause only when a filter was given."""
        if value is not None:
            self.add(clause, *(params or (value,)))

    def __str__(self):
        return " and ".join(self.clauses)

    def dates(self, column: str, first: date | None, last: date | None):
        if first and last and last < first:
            raise Problem(400, "validation", "The last day is before the first day")
        day = f"({column} at time zone 'UTC')::date"
        self.when(first, f"{day} >= %s")
        self.when(last, f"{day} <= %s")

    def search(self, q: str | None, *columns: str):
        if q:
            term = f"%{q}%"
            self.add("(" + " or ".join(f"{c} ilike %s" for c in columns) + ")", *[term] * len(columns))


def scope(where: Where, conn, user: dict, customer_id: UUID | None = None, vessel_id: UUID | None = None):
    """Limits a query joined to vessel v and customer c. Scope comes from the caller, never the request:
    another customer in a filter is 403, another customer's vessel is 404."""
    own = user["customer_id"]
    if own and customer_id and customer_id != own:
        raise forbidden()
    where.when(own or customer_id, "c.id = %s")
    if vessel_id:
        vessel_in_scope(conn, user, vessel_id)
        where.add("v.id = %s", vessel_id)


def vessel_in_scope(conn, user: dict, vessel_id: UUID) -> None:
    """404 for a vessel outside the caller's customer."""
    own = user["customer_id"]
    one(conn, "select 1 from vessel where id = %s and (%s::uuid is null or customer_id = %s)", vessel_id, own, own)


def paged(conn, sql: str, params: list, cursor: str | None, limit: int) -> tuple[list[dict], dict]:
    """Runs a query one row past the limit to learn whether another page exists."""
    try:
        start = int(base64.urlsafe_b64decode(cursor).decode()) if cursor else 0
    except ValueError as error:
        raise Problem(400, "validation", "The cursor is not valid") from error
    rows = conn.execute(f"{sql} limit %s offset %s", [*params, limit + 1, start]).fetchall()
    more = len(rows) > limit
    next_cursor = base64.urlsafe_b64encode(str(start + limit).encode()).decode() if more else None
    return rows[:limit], {"next_cursor": next_cursor}


def wants_csv(request: Request) -> bool:
    """Accept: text/csv on a list or roll-up endpoint returns the same rows as CSV, unpaged (SD-6)."""
    return "text/csv" in request.headers.get("accept", "")


def _pick(row: dict, path: str):
    value = row
    for key in path.split("."):
        if not isinstance(value, dict):
            return None
        value = value.get(key)
    return value


def csv_response(rows: Sequence[dict], columns: Sequence[tuple[str, str]], filename: str) -> Response:
    """columns: (header, dotted path into the row)."""
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow([header for header, _ in columns])
    for row in rows:
        writer.writerow(["" if (v := _pick(row, path)) is None else v for _, path in columns])
    return Response(out.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="{filename}.csv"'})


def audit(conn, actor: dict, category: str, action: str, entity_type: str, entity_id: UUID, summary: str,
          vessel_id: UUID | None = None, customer_id: UUID | None = None, details: dict | None = None) -> None:
    """An admin action's audit row, through the database's write_audit()."""
    conn.execute(
        "select write_audit('user', %s, null, %s, %s, %s, %s, %s, %s, %s, %s)",
        (actor["id"], vessel_id, category, action, entity_type, entity_id, summary, Jsonb(details or {}), customer_id),
    )


# JSON fragments for the *Ref shapes in contracts/common.yaml. Each takes its table alias.
def customer_ref(c: str = "c") -> str:
    return f"jsonb_build_object('id', {c}.id, 'customer_code', {c}.customer_code, 'name', {c}.name)"


def vessel_ref(v: str = "v", c: str = "c") -> str:
    return f"jsonb_build_object('id', {v}.id, 'imo_number', {v}.imo_number, 'name', {v}.name, 'customer', {customer_ref(c)})"


def article_ref(a: str = "a") -> str:
    return (f"jsonb_build_object('id', {a}.id, 'article_number', {a}.article_number, 'product_name', {a}.product_name, "
            f"'item_class', {a}.item_class, 'shade', {a}.shade, 'component_type', {a}.component_type, "
            f"'unit_volume_liters', {a}.unit_volume_liters, 'status', {a}.status)")


def device_ref(d: str = "d") -> str:
    return f"jsonb_build_object('id', {d}.id, 'tablet_code', {d}.tablet_code, 'platform', {d}.platform, 'model', {d}.model)"


def user_ref(u: str = "u") -> str:
    return f"jsonb_build_object('id', {u}.id, 'full_name', {u}.full_name, 'role', {u}.role)"


def if_set(key: str, fragment: str) -> str:
    """Null when the left-joined row is missing, instead of an object of nulls."""
    return f"case when {key} is null then null else {fragment} end"


VESSEL_JOIN = "join vessel v on v.id = {0}.vessel_id join customer c on c.id = v.customer_id"

# The vessel's active tablet (ActiveDevice in the domain-2 contract).
ACTIVE_DEVICE = f"""(select {device_ref('ad')} || jsonb_build_object('app_version', ad.app_version,
                            'enrolled_at', ad.enrolled_at, 'retire_requested_at', ad.retire_requested_at)
                       from device ad where ad.vessel_id = v.id and ad.status = 'active')"""

# device.status, with retiring = active and prepared to retire after its next succeeded sync.
DEVICE_STATUS = "case when {0}.status = 'active' and {0}.retire_requested_at is not null then 'retiring' else {0}.status end"
