"""SeaStock API: contracts/*.yaml (Data Models v5, 54 operations), over the database in database/."""

import logging

from fastapi import APIRouter, FastAPI

from . import errors
from .core import Conn
from .routers import articles, audit_log, customers_vessels_users, delivery_notes, stock_ledger, tablets_sync

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")

app = FastAPI(title="SeaStock API", version="0.3.0", docs_url="/api/v1/docs", openapi_url="/api/v1/openapi.json")
errors.install(app)

api = APIRouter(prefix="/api/v1")


@api.get("/health", operation_id="getHealth")
def get_health(conn: Conn):
    conn.execute("select 1")
    return {"status": "ok"}


# One router per contract domain file.
for router in (customers_vessels_users, tablets_sync, articles, delivery_notes, stock_ledger, audit_log):
    api.include_router(router.router)
app.include_router(api)
