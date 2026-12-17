"""A scan is submitted, not approved (change request of 14 Dec 2026,
docs/proposals/change-request-inventory-and-no-approval-dec-2026.md, sections 2.3-2.5).

1. scan.review_status is empty (null) until the technician submits; then submitted, closed or
   discarded. Existing rows move once: waiting_for_approval and approved -> submitted; draft
   and rejected -> empty (the technician checks and sends a rejected scan again).
2. revision.origin may be admin_edit: an admin's change of values is a new revision.
3. ix_audit_log_object: the scan timeline looks audit rows up by the scan.

The approval tables go in 0013. The new revision check is NOT
VALID on purpose: revision is insert-only evidence, so older rejection_fix rows stay exactly
as they were written, while new rows can only be technician_review or admin_edit. Forward-only.

Revision ID: 0012
Revises: 0011
"""

from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None

SQL = """
ALTER TABLE scan
  DROP CONSTRAINT scan_review_status_check,
  DROP CONSTRAINT ck_scan_type_set_before_review,
  ALTER COLUMN review_status DROP DEFAULT,
  ALTER COLUMN review_status DROP NOT NULL;

-- A bulk status rename is not activity: updated_at (the order of My Scans) stays as it was.
ALTER TABLE scan DISABLE TRIGGER trg_scan_updated_at;
UPDATE scan SET review_status = CASE
    WHEN review_status IN ('waiting_for_approval', 'approved') THEN 'submitted'
  END
  WHERE review_status IN ('draft', 'waiting_for_approval', 'approved', 'rejected');
ALTER TABLE scan ENABLE TRIGGER trg_scan_updated_at;

ALTER TABLE scan
  ADD CONSTRAINT scan_review_status_check
    CHECK (review_status IN ('submitted', 'closed', 'discarded')),
  -- Only a scan not submitted yet, or one thrown away or replaced, may have no type (0010).
  ADD CONSTRAINT ck_scan_type_set_before_submit
    CHECK (equipment_type_id IS NOT NULL OR review_status IS DISTINCT FROM 'submitted');

ALTER TABLE revision
  DROP CONSTRAINT revision_origin_check,
  ADD CONSTRAINT revision_origin_check
    CHECK (origin IN ('technician_review', 'admin_edit')) NOT VALID;

CREATE INDEX ix_audit_log_object ON audit_log (object_type, object_id, occurred_at);
"""


def upgrade() -> None:
    op.get_bind().connection.driver_connection.execute(SQL)


def downgrade() -> None:
    raise NotImplementedError("Forward-only.")
