"""The worker against PostgreSQL as the pixorex_worker role: scheduled jobs and the outbox."""

import smtplib
import uuid
from typing import Any

from app.workers import jobs, outbox
from app.workers.settings import WorkerSettings
from tests.integration.conftest import Api
from tests.integration.helpers import ERIN


def _key() -> dict[str, str]:
    return {"Idempotency-Key": str(uuid.uuid4())}


def _count(owner_sql: Any, sql: str, *params: Any) -> int:
    return int(owner_sql(sql, params)[0][0])


def _settings(database: dict[str, str]) -> WorkerSettings:
    return WorkerSettings(worker_database_url=database["worker"])  # type: ignore[arg-type]


def _make_due(owner_sql: Any) -> None:
    owner_sql(
        "UPDATE outbox_event SET next_run_at = now() - interval '1 second' WHERE status = 'pending'"
    )


def _invite_expires(api: Api, owner_sql: Any) -> tuple[str, str]:
    """A new unit whose BU Admin invite is past its 24 h: (unit, invited email)."""
    email = f"{uuid.uuid4().hex[:6]}@example.com"
    unit = api.post(
        "/business-units",
        ERIN,
        headers=_key(),
        json={
            "name": f"Plant {uuid.uuid4().hex[:6]}",
            "facility_name": "X",
            "bu_admin": {"invite_email": email},
        },
    ).json()["bu_id"]
    owner_sql(
        "UPDATE invite SET expires_at = now() - interval '1 minute' WHERE bu_id = %s", (unit,)
    )
    return unit, email


async def test_expired_invites_are_marked_and_their_sender_told(
    pool: Any, api: Api, owner_sql: Any
) -> None:
    unit, _ = _invite_expires(api, owner_sql)
    await jobs.run_all(pool)
    await jobs.run_all(pool)
    assert owner_sql("SELECT status FROM invite WHERE bu_id = %s", (unit,))[0][0] == "expired"
    told = (
        "SELECT count(*) FROM notification WHERE kind = 'invite_expired'"
        " AND bu_id = %s AND recipient_user_id = %s"
    )
    assert _count(owner_sql, told, unit, ERIN) == 1


async def test_the_outbox_emails_each_notification_once(
    pool: Any, api: Api, owner_sql: Any, database: dict[str, str]
) -> None:
    unit, email = _invite_expires(api, owner_sql)
    await jobs.run_all(pool)
    note = owner_sql(
        "SELECT id FROM notification WHERE bu_id = %s AND kind = 'invite_expired'", (unit,)
    )[0][0]
    subject = f"The invite to {email} expired"
    sent: list[dict[str, str]] = []

    async def fake_send(settings: Any, *, to: str, subject: str, text: str) -> None:
        sent.append({"to": to, "subject": subject, "text": text})

    _make_due(owner_sql)
    await outbox.run_due(pool, _settings(database), send=fake_send, limit=1000)
    mine = [s for s in sent if s["subject"] == subject]
    assert len(mine) == 1 and mine[0]["to"] == "ea@demo.local"
    assert "Open Pixorex: http://localhost:5173" in mine[0]["text"]
    assert owner_sql("SELECT emailed_at IS NOT NULL FROM notification WHERE id = %s", (note,))[0][0]
    _make_due(owner_sql)
    await outbox.run_due(pool, _settings(database), send=fake_send, limit=1000)
    assert len([s for s in sent if s["subject"] == subject]) == 1


async def test_failed_sends_back_off_then_fail(
    pool: Any, api: Api, owner_sql: Any, database: dict[str, str]
) -> None:
    async def accept(settings: Any, **_: str) -> None:
        return None

    _make_due(owner_sql)
    await outbox.run_due(pool, _settings(database), send=accept, limit=1000)  # empty the queue
    unit, _ = _invite_expires(api, owner_sql)
    await jobs.run_all(pool)

    async def refuse(settings: Any, **_: str) -> None:
        raise smtplib.SMTPAuthenticationError(451, b"Maximum credits exceeded")

    for attempt in range(1, outbox.MAX_ATTEMPTS + 1):
        _make_due(owner_sql)
        await outbox.run_due(pool, _settings(database), send=refuse, limit=1000)
        status, attempts, later = owner_sql(
            "SELECT status, attempts, next_run_at > now() FROM outbox_event"
            " WHERE payload->>'notification_id' = (SELECT id::text FROM notification"
            " WHERE bu_id = %s AND kind = 'invite_expired')",
            (unit,),
        )[0]
        assert attempts == attempt
        assert status == ("failed" if attempt == outbox.MAX_ATTEMPTS else "pending")
        assert later
