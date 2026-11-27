"""Let a scan start without an equipment type (change request of 27 Nov 2026: auto schema
selection, Pixorex standup 26 Nov 2026).

The technician no longer picks a type. The phone creates the scan with no type and sends the
label's OCR text with upload-complete; one AI call in the worker picks a published type (or
creates one) and fills its fields, then sets scan.equipment_type_id and contract_id and the
attempt's contract_id. So these three columns may be null until that call succeeds:
- scan: type and contract are set together, and only a draft may have none (a scan sent
  for review always has its type);
- extraction_attempt.contract_id: null while the AI is still to pick the type.
Decision in STATE.md (2026-11-27). Forward-only.

Revision ID: 0010
Revises: 0009
"""

from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None

SQL = """
ALTER TABLE scan
  ALTER COLUMN equipment_type_id DROP NOT NULL,
  ALTER COLUMN contract_id DROP NOT NULL,
  ADD CONSTRAINT ck_scan_type_and_contract_together
    CHECK ((equipment_type_id IS NULL) = (contract_id IS NULL)),
  ADD CONSTRAINT ck_scan_type_set_before_review
    CHECK (equipment_type_id IS NOT NULL OR review_status IN ('draft', 'discarded', 'closed'));

ALTER TABLE extraction_attempt
  ALTER COLUMN contract_id DROP NOT NULL;
"""


def upgrade() -> None:
    op.get_bind().connection.driver_connection.execute(SQL)
