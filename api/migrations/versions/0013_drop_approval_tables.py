"""Approval, delegation and escalation are gone (change request of 14 Dec 2026,
docs/proposals/change-request-inventory-and-no-approval-dec-2026.md, sections 2.2 and 2.3).

Drops review_decision, review_batch, review_assignment and escalation (their indexes, triggers,
RLS policies and grants go with them), the function block_self_decision() that only served
review_decision, user_unit_role.is_trusted_reviewer and revision.resubmit_to_user_id. Deletes
the bell notifications of kinds that can no longer happen, and stops allowing them.
32 tables become 28.

DATA LOSS: every approve/reject decision, override, batch and escalation is deleted. What
happened stays readable in audit_log, which is untouched. No CASCADE: if anything else still
depends on these objects, the migration fails instead of taking it along. Forward-only.

Revision ID: 0013
Revises: 0012
"""

from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None

SQL = """
DROP TABLE escalation;
DROP TABLE review_assignment;
DROP TABLE review_decision;
DROP TABLE review_batch;
DROP FUNCTION block_self_decision();

ALTER TABLE user_unit_role DROP COLUMN is_trusted_reviewer;
ALTER TABLE revision DROP COLUMN resubmit_to_user_id;

DELETE FROM notification
  WHERE kind NOT IN ('unit_no_bu_admin', 'invite_expired', 'export_ready');
ALTER TABLE notification
  DROP CONSTRAINT notification_kind_check,
  ADD CONSTRAINT notification_kind_check
    CHECK (kind IN ('unit_no_bu_admin', 'invite_expired', 'export_ready'));
"""


def upgrade() -> None:
    op.get_bind().connection.driver_connection.execute(SQL)


def downgrade() -> None:
    raise NotImplementedError("Forward-only.")
