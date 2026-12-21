"""Reading uploaded files: the size limit, and the rows of an Excel or CSV import."""

import csv
import io
from dataclasses import dataclass
from datetime import date, datetime

import psycopg
from fastapi import UploadFile
from openpyxl import load_workbook
from psycopg.types.json import Jsonb

from ..config import settings
from ..core import Problem
from ..errors import import_refusal

XLSX = {"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}
CSV = {"text/csv", "application/csv", "application/vnd.ms-excel"}


@dataclass(frozen=True)
class Upload:
    filename: str
    content_type: str
    data: bytes


def read_upload(file: UploadFile) -> Upload:
    """The whole file, refused past the size limit (413) or when empty (400). Sync, like the
    endpoints, so the database work never runs on the event loop."""
    limit = settings().max_upload_bytes
    file.file.seek(0)
    data = file.file.read(limit + 1)
    if len(data) > limit:
        raise Problem(413, "file-too-large", "The file is too large", f"The limit is {limit // (1024 * 1024)} MB.")
    if not data:
        raise Problem(400, "validation", "The file is empty", errors=[{"field": "file", "message": "Empty file."}])
    return Upload(file.filename or "", (file.content_type or "").split(";")[0].strip().lower(), data)


def _cell(value) -> str | None:
    """Every cell as text, as typed: 179061 stays "179061", 20.0 becomes "20", blanks become None."""
    if value is None:
        return None
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, datetime | date):
        return value.isoformat()
    text = str(value).strip()
    return text or None


def _table(upload: Upload) -> list[list[str | None]]:
    name = upload.filename.lower()
    if name.endswith(".xls"):
        raise Problem(400, "validation", "Save the file as .xlsx or .csv",
                      errors=[{"field": "file", "message": "The old .xls format is not read."}])
    if name.endswith(".xlsx") or upload.content_type in XLSX:
        try:
            book = load_workbook(io.BytesIO(upload.data), read_only=True, data_only=True)
        except Exception as error:  # openpyxl raises several unrelated types for a bad file
            raise Problem(400, "validation", "The file is not a readable Excel file") from error
        try:
            return [[_cell(v) for v in row] for row in book.worksheets[0].iter_rows(values_only=True)]
        finally:
            book.close()
    if name.endswith(".csv") or upload.content_type in CSV:
        try:
            text = upload.data.decode("utf-8-sig")
        except UnicodeDecodeError as error:
            raise Problem(400, "validation", "The CSV file is not UTF-8") from error
        return [[_cell(v) for v in row] for row in csv.reader(io.StringIO(text))]
    raise Problem(400, "validation", "Send an Excel (.xlsx) or CSV file",
                  errors=[{"field": "file", "message": "Only .xlsx and .csv files are read."}])


def sheet_rows(upload: Upload, columns: dict[str, str]) -> list[tuple[int, dict]]:
    """The data rows as (row number in the file, {key: text}). columns maps a header, matched
    without regard to case or surrounding spaces, to the key the database function reads. Fully
    blank rows are left out; the first non-blank row is the header."""
    table = _table(upload)
    start = next((i for i, row in enumerate(table) if any(row)), None)
    if start is None:
        raise Problem(400, "validation", "The file has no rows")
    header = [(h or "").lower() for h in table[start]]
    wanted = {name.lower(): key for name, key in columns.items()}
    missing = [name for name in columns if name.lower() not in header]
    if missing:
        raise Problem(400, "validation", "Some columns are missing",
                      errors=[{"field": name, "message": "Column not found in the header row."} for name in missing])
    where = {key: header.index(name) for name, key in wanted.items()}
    rows = []
    for index, row in enumerate(table[start + 1:], start=start + 2):
        if any(row):
            rows.append((index, {key: row[i] if i < len(row) else None for key, i in where.items()}))
    if not rows:
        raise Problem(400, "validation", "The file has no data rows")
    return rows


def run_import(conn, function: str, rows: list[tuple[int, dict]], user: dict, dry_run: bool) -> dict:
    """Runs an all-or-nothing import function. A dry run loads inside a savepoint and rolls it back,
    so the preview is exactly what loading would do."""
    payload = Jsonb([row for _, row in rows])
    try:
        with conn.transaction(force_rollback=dry_run):
            added = conn.execute(f"select {function}(%s, %s) as added", (payload, user["id"])).fetchone()["added"]
    except psycopg.errors.RaiseException as error:
        refusal = import_refusal(error, [number for number, _ in rows])
        if refusal:
            raise refusal from error
        raise
    return {"dry_run": dry_run, "added": added, "updated": 0, "skipped": []}
