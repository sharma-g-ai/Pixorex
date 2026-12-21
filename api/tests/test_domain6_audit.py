"""contracts/domain-6-audit.yaml"""

from .conftest import CUSTOMER_B, VESSEL_A, VESSEL_B
from .helpers import problem


def test_customer_admin_sees_only_their_own_vessels(ppg, alpha):
    ppg.patch(f"/vessels/{VESSEL_A}", json={"name": "MV Alpha 1"})
    ppg.patch(f"/vessels/{VESSEL_B}", json={"name": "MV Beta 1"})
    ppg.post("/customers", json={"customer_code": "C-9", "name": "Gamma", "region": "USCA"})
    mine = alpha.get("/audit-log").json()["items"]
    assert [e["vessel"]["id"] for e in mine] == [VESSEL_A]
    assert mine[0]["actor"]["full_name"] == "Dana Whitfield" and mine[0]["customer"]["customer_code"] == "C-1001"
    assert len(ppg.get("/audit-log").json()["items"]) == 3
    problem(alpha.get(f"/audit-log?customer_id={CUSTOMER_B}"), 403, "forbidden")
    problem(alpha.get(f"/audit-log?vessel_id={VESSEL_B}"), 404, "not-found")
    problem(alpha.get("/audit-log?from=2026-11-10&to=2026-11-01"), 400, "validation")
    csv = ppg.get("/audit-log?category=customers_vessels", headers={"Accept": "text/csv"}).text.splitlines()
    assert csv[0].startswith("occurred_at,actor_type,actor") and len(csv) == 4
