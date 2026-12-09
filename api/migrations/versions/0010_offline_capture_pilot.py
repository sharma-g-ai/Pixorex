"""Offline capture pilot: text track, photo track, fenced OCR extraction (pilot branch only).

DRAFT FOR ARCHITECT REVIEW. RLS policies and grants are A0 (CONSTITUTION §5, BC-04).
Change request: docs/offline-queue-pilot/change-request-data-model.md.

Adds scan_photo_ocr, scan_upload_receipt, extraction_delivery and provider_circuit_state, and
additive columns on scan, extraction_attempt, ai_field_value, outbox_event, field_definition
and audit_log's category list. Existing scans keep capture_protocol 1 (legacy): they never get
receipts. Forward-only.

Revision ID: 0010
Revises: 0009
"""

from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None

SQL = r"""
-- Drops the CHECK constraint on a table whose definition mentions a column, so a list of
-- allowed values can be widened without knowing the generated constraint name.
CREATE FUNCTION pg_temp.drop_check(p_table regclass, p_column text) RETURNS void
LANGUAGE plpgsql AS $$
DECLARE c record;
BEGIN
  FOR c IN SELECT conname FROM pg_constraint
           WHERE conrelid = p_table AND contype = 'c'
             AND pg_get_constraintdef(oid) LIKE '%' || p_column || '%'
  LOOP
    EXECUTE format('ALTER TABLE %s DROP CONSTRAINT %I', p_table, c.conname);
  END LOOP;
END $$;

-- ---------------------------------------------------------------------------------------
-- scan: capture protocol 2 (offline)
ALTER TABLE scan
  ADD COLUMN capture_protocol      smallint NOT NULL DEFAULT 1 CHECK (capture_protocol IN (1, 2)),
  ADD COLUMN expected_photo_count  integer CHECK (expected_photo_count BETWEEN 1 AND 4),
  ADD COLUMN create_snapshot       jsonb,
  ADD COLUMN audit_photos_complete boolean NOT NULL DEFAULT false,
  ADD CONSTRAINT ck_scan_offline_fields CHECK (
    capture_protocol = 1 OR (expected_photo_count IS NOT NULL AND create_snapshot IS NOT NULL));

-- ---------------------------------------------------------------------------------------
-- extraction_attempt: what the attempt read and why it ended
ALTER TABLE extraction_attempt
  ADD COLUMN input_kind   text NOT NULL DEFAULT 'photos'
                          CHECK (input_kind IN ('photos', 'ocr_text')),
  ADD COLUMN model_id     text,
  ADD COLUMN prompt_id    text,
  ADD COLUMN legible_text boolean,
  ADD COLUMN end_reason   text CHECK (end_reason IN ('too_little_text', 'not_wanted', 'all_empty'));

-- ---------------------------------------------------------------------------------------
-- ai_field_value: cited evidence and two new flags
ALTER TABLE ai_field_value ADD COLUMN evidence jsonb;
SELECT pg_temp.drop_check('ai_field_value', 'flag_reasons');
ALTER TABLE ai_field_value ADD CONSTRAINT ck_ai_field_value_flag_reasons CHECK (
  flag_reasons <@ ARRAY['low_confidence', 'format_failed', 'no_confidence', 'missing_required',
                        'critical_not_found', 'source_invalid', 'barcode_mismatch']::text[]);

-- ---------------------------------------------------------------------------------------
-- outbox_event: lease generation, retry window and parking (used by extraction.ocr_run)
SELECT pg_temp.drop_check('outbox_event', 'status');
ALTER TABLE outbox_event
  ADD CONSTRAINT ck_outbox_event_status CHECK (status IN ('pending', 'done', 'failed', 'parked')),
  ADD COLUMN lease_generation        integer NOT NULL DEFAULT 0 CHECK (lease_generation >= 0),
  ADD COLUMN lease_owner             text,
  ADD COLUMN lease_expires_at        timestamptz,
  ADD COLUMN delivery_count          integer NOT NULL DEFAULT 0 CHECK (delivery_count >= 0),
  ADD COLUMN last_error_class        text,
  ADD COLUMN retry_window_started_at timestamptz,
  ADD COLUMN ambiguous_left          integer,
  ADD COLUMN malformed_left          integer,
  ADD COLUMN parked_reason           text,
  ADD COLUMN parked_at               timestamptz;
CREATE INDEX ix_outbox_event_parked ON outbox_event (parked_at) WHERE status = 'parked';

-- ---------------------------------------------------------------------------------------
-- field_definition: which barcodes may fill the field (empty: none)
ALTER TABLE field_definition
  ADD COLUMN barcode_sources jsonb NOT NULL DEFAULT '[]'
    CHECK (jsonb_typeof(barcode_sources) = 'array');

-- ---------------------------------------------------------------------------------------
-- audit_log: a capture category
SELECT pg_temp.drop_check('audit_log', 'category');
ALTER TABLE audit_log ADD CONSTRAINT ck_audit_log_category CHECK (
  category IN ('sign_in', 'users', 'locations', 'equipment_types', 'review', 'override',
               'escalation', 'export', 'retention', 'capture'));

-- ---------------------------------------------------------------------------------------
-- The sealed ML Kit text of one photo slot (insert-only).
CREATE TABLE scan_photo_ocr (
  id             uuid PRIMARY KEY DEFAULT uuidv7(),
  tenant_id      uuid NOT NULL REFERENCES tenant (id),
  scan_id        uuid NOT NULL,
  photo_no       integer NOT NULL CHECK (photo_no BETWEEN 1 AND 4),
  format_version smallint NOT NULL,
  jpeg_sha256    text NOT NULL CHECK (jpeg_sha256 ~ '^[0-9a-f]{64}$'),
  sidecar        jsonb NOT NULL,
  line_count     integer NOT NULL CHECK (line_count >= 0),
  barcode_count  integer NOT NULL CHECK (barcode_count >= 0),
  created_at     timestamptz NOT NULL DEFAULT now(),
  updated_at     timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, id),
  UNIQUE (scan_id, photo_no),
  FOREIGN KEY (tenant_id, scan_id) REFERENCES scan (tenant_id, id)
);

-- One receipt per scan and track (insert-only).
CREATE TABLE scan_upload_receipt (
  id         uuid PRIMARY KEY DEFAULT uuidv7(),
  tenant_id  uuid NOT NULL REFERENCES tenant (id),
  scan_id    uuid NOT NULL,
  kind       text NOT NULL CHECK (kind IN ('text', 'photos')),
  receipt    jsonb NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, id),
  UNIQUE (scan_id, kind),
  FOREIGN KEY (tenant_id, scan_id) REFERENCES scan (tenant_id, id)
);

-- One provider call reserved per claim, written before the call is sent.
CREATE TABLE extraction_delivery (
  id               uuid PRIMARY KEY DEFAULT uuidv7(),
  tenant_id        uuid NOT NULL REFERENCES tenant (id),
  event_id         uuid NOT NULL,
  lease_generation integer NOT NULL CHECK (lease_generation >= 1),
  attempt_id       uuid NOT NULL,
  provider_key     text NOT NULL,
  outcome          text NOT NULL DEFAULT 'reserved'
                   CHECK (outcome IN ('reserved', 'answered', 'timed_out', 'refused', 'unknown',
                                      'not_sent')),
  error_class      text,
  provider_ms      integer CHECK (provider_ms >= 0),
  tokens_in        integer CHECK (tokens_in >= 0),
  tokens_out       integer CHECK (tokens_out >= 0),
  created_at       timestamptz NOT NULL DEFAULT now(),
  updated_at       timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, id),
  UNIQUE (event_id, lease_generation),
  FOREIGN KEY (tenant_id, event_id)   REFERENCES outbox_event (tenant_id, id),
  FOREIGN KEY (tenant_id, attempt_id) REFERENCES extraction_attempt (tenant_id, id)
);
CREATE INDEX ix_extraction_delivery_attempt ON extraction_delivery (attempt_id);

-- The shared breaker: one row per provider and model (not tenant data).
CREATE TABLE provider_circuit_state (
  provider_key         text PRIMARY KEY,
  state                text NOT NULL DEFAULT 'closed'
                       CHECK (state IN ('closed', 'open', 'paused')),
  consecutive_failures integer NOT NULL DEFAULT 0 CHECK (consecutive_failures >= 0),
  recent_failures      timestamptz[] NOT NULL DEFAULT '{}',
  open_count           integer NOT NULL DEFAULT 0 CHECK (open_count >= 0),
  cool_down_until      timestamptz,
  probe_token          uuid,
  probe_expires_at     timestamptz,
  paused_reason        text,
  last_closed_at       timestamptz,
  created_at           timestamptz NOT NULL DEFAULT now(),
  updated_at           timestamptz NOT NULL DEFAULT now()
);

DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['scan_photo_ocr', 'scan_upload_receipt', 'extraction_delivery',
                           'provider_circuit_state'] LOOP
    EXECUTE format(
      'CREATE TRIGGER trg_%1$s_updated_at BEFORE UPDATE ON %1$I
         FOR EACH ROW EXECUTE FUNCTION set_updated_at()', t);
  END LOOP;
END $$;

-- Grants. Evidence and receipts are insert-only, as ai_field_value is.
GRANT SELECT, INSERT ON scan_photo_ocr, scan_upload_receipt TO pixorex_app, pixorex_worker;
GRANT SELECT, INSERT, UPDATE ON extraction_delivery TO pixorex_worker;
GRANT SELECT ON extraction_delivery TO pixorex_app;
GRANT SELECT, INSERT, UPDATE ON provider_circuit_state TO pixorex_worker;
GRANT SELECT ON provider_circuit_state TO pixorex_app;

-- Row-level security: scan children through their parent scan (as 09_rls.sql), the delivery
-- ledger by tenant.
ALTER TABLE scan_photo_ocr ENABLE ROW LEVEL SECURITY;
CREATE POLICY p_scan_photo_ocr_parent ON scan_photo_ocr
  USING (tenant_id = app_tenant_id()
         AND EXISTS (SELECT 1 FROM scan p WHERE p.id = scan_photo_ocr.scan_id))
  WITH CHECK (tenant_id = app_tenant_id()
         AND EXISTS (SELECT 1 FROM scan p WHERE p.id = scan_photo_ocr.scan_id));

ALTER TABLE scan_upload_receipt ENABLE ROW LEVEL SECURITY;
CREATE POLICY p_scan_upload_receipt_parent ON scan_upload_receipt
  USING (tenant_id = app_tenant_id()
         AND EXISTS (SELECT 1 FROM scan p WHERE p.id = scan_upload_receipt.scan_id))
  WITH CHECK (tenant_id = app_tenant_id()
         AND EXISTS (SELECT 1 FROM scan p WHERE p.id = scan_upload_receipt.scan_id));

ALTER TABLE extraction_delivery ENABLE ROW LEVEL SECURITY;
CREATE POLICY p_extraction_delivery_tenant ON extraction_delivery
  USING (tenant_id = app_tenant_id()) WITH CHECK (tenant_id = app_tenant_id());
"""


def upgrade() -> None:
    op.get_bind().connection.driver_connection.execute(SQL)


def downgrade() -> None:
    raise NotImplementedError("Forward-only.")
