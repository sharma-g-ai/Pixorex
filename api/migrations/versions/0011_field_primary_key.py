"""A type can count its scans by one field (change request of 14 Dec 2026: Inventory key,
docs/proposals/change-request-inventory-and-no-approval-dec-2026.md, section 2.1).

field_definition.is_primary_key marks the field Inventory groups a type's scans by (for
example Batch No B-1023: 12 cans). The value may repeat across scans; uniqueness stays the
separate is_unique_in_unit. Rules:
- at most one per type version, or none (partial unique index);
- only a required text or number field (check constraint).
Existing fields stay false. The field freeze trigger fires on row changes, not on ALTER
TABLE, so published types are untouched and stay locked. No grant or RLS change
(table-level grants, existing policy). Forward-only.

Revision ID: 0011
Revises: 0010
"""

from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None

SQL = """
ALTER TABLE field_definition
  ADD COLUMN is_primary_key boolean NOT NULL DEFAULT false,
  ADD CONSTRAINT ck_field_definition_primary_key
    CHECK (NOT is_primary_key OR (is_required AND data_type IN ('text', 'number')));

CREATE UNIQUE INDEX uq_field_definition_primary_key
  ON field_definition (type_version_id) WHERE is_primary_key;
"""


def upgrade() -> None:
    op.get_bind().connection.driver_connection.execute(SQL)
