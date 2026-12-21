"""contracts/domain-1-customers-vessels-users.yaml"""

import re

from .conftest import ALPHA, CUSTOMER_A, CUSTOMER_B, PPG, VESSEL_A, VESSEL_B, Caller
from .helpers import XLSX_TYPE, problem, xlsx


# Sign-in
def test_health(anyone):
    assert anyone.get("/health").json() == {"status": "ok"}


def test_portal_needs_a_configured_identity_service(client):
    from seastock_api.main import app
    from seastock_api.services.identity import provide_verifier
    app.dependency_overrides.pop(provide_verifier)
    problem(Caller(client, PPG).get("/me"), 503, "identity-not-configured")


def test_missing_unknown_or_unverified_sign_in_is_401(client, anyone):
    problem(anyone.get("/me"), 401, "unauthorized")
    problem(Caller(client, "nobody@x.example").get("/me"), 401, "unauthorized")
    problem(Caller(client, f"unverified:{PPG}").get("/me"), 401, "unauthorized")


def test_me_and_the_sign_in_time(ppg, alpha):
    me = alpha.get("/me").json()
    assert me["role"] == "customer_admin" and me["customer"]["customer_code"] == "C-1001"
    assert "manage-vessels" in me["permissions"] and "import-vessels" not in me["permissions"]
    assert ppg.get("/me").json()["customer"] is None
    users = ppg.get("/users?q=ingrid").json()["items"]
    assert users[0]["last_sign_in_at"].startswith("2026-11-10T08:00:00")


# Customers
def test_customer_admin_sees_one_customer(alpha, ppg):
    assert [c["customer_code"] for c in alpha.get("/customers").json()["items"]] == ["C-1001"]
    assert len(ppg.get("/customers").json()["items"]) == 2
    assert [c["customer_code"] for c in ppg.get("/customers?region=APAC").json()["items"]] == ["C-1002"]


def test_customer_create_update_and_rules(ppg, alpha):
    body = {"customer_code": "C-9", "name": "Gamma", "region": "USCA"}
    created = ppg.post("/customers", json=body)
    assert created.status_code == 201 and created.json()["vessels"] == 0 and created.json()["region"] == "USCA"
    problem(ppg.post("/customers", json=body), 409, "customer-code-in-use")
    problem(alpha.post("/customers", json=body), 403, "forbidden")
    problem(ppg.post("/customers", json={"customer_code": "C-10", "name": "No region"}), 400, "validation")
    updated = ppg.patch(f"/customers/{created.json()['id']}", json={"status": "inactive", "region": "EMEA"}).json()
    assert updated["status"] == "inactive" and updated["region"] == "EMEA"
    problem(ppg.patch(f"/customers/{created.json()['id']}", json={}), 400, "validation")
    problem(ppg.patch(f"/customers/{created.json()['id']}", json={"name": None}), 400, "validation")


def test_create_customer_needs_an_idempotency_key(client):
    done = client.post("/api/v1/customers", headers={"Authorization": f"Bearer {PPG}"},
                       json={"customer_code": "C-9", "name": "Gamma", "region": "USCA"})
    problem(done, 400, "validation")


# Vessels
def test_vessel_scope(alpha):
    assert [v["name"] for v in alpha.get("/vessels").json()["items"]] == ["MV Alpha One"]
    problem(alpha.get(f"/vessels?customer_id={CUSTOMER_B}"), 403, "forbidden")
    problem(alpha.get(f"/vessels/{VESSEL_B}"), 404, "not-found")


def test_imo_is_stored_clean_and_unique(ppg, alpha):
    created = ppg.post("/vessels", json={"imo_number": "imo 9512 345", "name": "MV New", "customer_id": CUSTOMER_A})
    assert created.status_code == 201, created.text
    assert created.json()["imo_number"] == "9512345" and created.json()["active_device"] is None
    problem(ppg.post("/vessels", json={"imo_number": "IMO-9512345", "name": "Again", "customer_id": CUSTOMER_A}), 409, "imo-in-use")
    problem(ppg.post("/vessels", json={"imo_number": "IMO ", "name": "Blank", "customer_id": CUSTOMER_A}), 400, "imo-required")
    problem(alpha.post("/vessels", json={"imo_number": "9000001", "name": "Other", "customer_id": CUSTOMER_B}), 403, "forbidden")
    assert alpha.post("/vessels", json={"imo_number": "9000001", "name": "Own", "customer_id": CUSTOMER_A}).status_code == 201


def test_only_a_ppg_admin_corrects_an_imo(ppg, alpha):
    problem(alpha.patch(f"/vessels/{VESSEL_A}", json={"imo_number": "9074730"}), 403, "forbidden")
    assert alpha.patch(f"/vessels/{VESSEL_A}", json={"name": "MV Alpha 1"}).json()["name"] == "MV Alpha 1"
    assert ppg.patch(f"/vessels/{VESSEL_A}", json={"imo_number": "IMO 9074730"}).json()["imo_number"] == "9074730"
    problem(ppg.patch(f"/vessels/{VESSEL_A}", json={"imo_number": "9176187"}), 409, "imo-in-use")
    entry = ppg.get(f"/audit-log?vessel_id={VESSEL_A}&category=customers_vessels").json()["items"][0]
    assert entry["details"]["imo_before"] == "9074729" and entry["details"]["imo_after"] == "9074730"


def test_synced_before_lists_late_and_never_synced(ppg):
    names = [v["name"] for v in ppg.get("/vessels?synced_before=2026-11-07T00:00:00Z").json()["items"]]
    assert names == ["MV Alpha One", "MV Beta One"]  # neither has synced
    problem(ppg.get("/vessels?synced_before=2026-11-07T00:00:00"), 400, "validation")  # no time zone


def test_vessel_import_all_or_nothing(ppg, alpha):
    good = xlsx([["Customer_Code", "IMO_Number", "Name"], ["C-1001", "IMO 9300001", "MV Three"], [None, None, None],
                 ["C-1001", "9074729", "MV Alpha One"]])
    preview = ppg.post("/vessels/import?dry_run=true", files={"file": ("v.xlsx", good, XLSX_TYPE)}).json()
    assert preview == {"dry_run": True, "added": 1, "updated": 0, "skipped": []}
    assert len(ppg.get("/vessels").json()["items"]) == 2  # the preview loaded nothing
    assert ppg.post("/vessels/import", files={"file": ("v.xlsx", good, XLSX_TYPE)}).json()["added"] == 1
    bad = "customer_code,imo_number,name\nC-1001,9300002,MV Four\nC-1002,9074729,Taken\n"
    refused = problem(ppg.post("/vessels/import", files={"file": ("v.csv", bad.encode(), "text/csv")}), 422, "import-refused")
    assert refused["errors"] == [{"field": "row 3", "message": "IMO number belongs to another customer"}]
    problem(alpha.post("/vessels/import", files={"file": ("v.csv", bad.encode(), "text/csv")}), 403, "forbidden")
    missing = problem(ppg.post("/vessels/import", files={"file": ("v.csv", b"imo_number,name\n9,X\n", "text/csv")}), 400, "validation")
    assert missing["errors"][0]["field"] == "customer_code"


def test_vessel_password_reset(ppg, alpha, services):
    problem(alpha.post(f"/vessels/{VESSEL_B}/password-reset", json={"new_password": "twelve-chars"}), 404, "not-found")
    problem(alpha.post(f"/vessels/{VESSEL_A}/password-reset", json={"new_password": "short"}), 400, "validation")
    problem(alpha.post(f"/vessels/{VESSEL_A}/password-reset", json={"new_password": "weak-but-long"}), 400, "password-policy")
    assert ppg.get(f"/vessels/{VESSEL_A}").json()["password_changed_at"] is None  # the refused reset rolled back
    assert alpha.post(f"/vessels/{VESSEL_A}/password-reset", json={"new_password": "crew-change-2026"}).status_code == 204
    assert services.keycloak.users == {"vessel-9074729": "kc-1"}
    assert services.keycloak.passwords == {"kc-1": "crew-change-2026"}
    assert ppg.get(f"/vessels/{VESSEL_A}").json()["password_changed_at"] is not None


# Users and invites
def invite_token(services) -> str:
    return re.search(r"#token=(\S+)", services.mailer.sent[-1]["text"]).group(1)


def test_invite_preview_and_accept(ppg, anyone, services):
    created = ppg.post("/users", json={"email": "Nur.Aisyah@Straits.example", "full_name": "Nur Aisyah", "role": "customer_admin",
                                       "customer_id": CUSTOMER_A})
    assert created.status_code == 201, created.text
    user = created.json()
    assert user["email"] == "nur.aisyah@straits.example" and user["status"] == "invited"
    assert user["invite"]["status"] == "pending" and user["invite"]["created_by"]["full_name"] == "Dana Whitfield"
    token = invite_token(services)
    assert "https://portal.example/set-password#token=" in services.mailer.sent[-1]["text"]
    preview = anyone.post("/invites/preview", json={"token": token}).json()
    assert preview["email"] == "nur.aisyah@straits.example" and preview["customer"]["customer_code"] == "C-1001"
    problem(anyone.post("/invites/preview", json={"token": "wrong"}), 404, "invite-unknown")
    problem(anyone.post("/invites/accept", json={"token": token, "password": "weak1234"}), 400, "password-policy")
    assert anyone.post("/invites/accept", json={"token": token, "password": "Str0ng-pass"}).status_code == 204
    assert services.keycloak.passwords == {"kc-1": "Str0ng-pass"}
    problem(anyone.post("/invites/accept", json={"token": token, "password": "Str0ng-pass"}), 409, "invite-already-accepted")
    assert Caller(ppg.client, "nur.aisyah@straits.example").get("/me").status_code == 200


def test_invite_rules(ppg, alpha):
    problem(ppg.post("/users", json={"email": "a@b.example", "full_name": "A", "role": "customer_admin"}), 400, "validation")
    problem(ppg.post("/users", json={"email": "a@b.example", "full_name": "A", "role": "ppg_admin", "customer_id": CUSTOMER_A}),
            400, "validation")
    problem(alpha.post("/users", json={"email": "a@b.example", "full_name": "A", "role": "ppg_admin"}), 403, "forbidden")
    problem(alpha.post("/users", json={"email": "a@b.example", "full_name": "A", "role": "customer_admin",
                                       "customer_id": CUSTOMER_B}), 403, "forbidden")
    problem(ppg.post("/users", json={"email": ALPHA, "full_name": "Again", "role": "customer_admin", "customer_id": CUSTOMER_A}),
            409, "email-in-use")
    problem(ppg.post("/users", json={"email": "not-an-email", "full_name": "A", "role": "ppg_admin"}), 400, "validation")


def test_resend_and_cancel(ppg, anyone, services):
    user = ppg.post("/users", json={"email": "x@y.example", "full_name": "X Y", "role": "ppg_admin"}).json()
    first = invite_token(services)
    again = ppg.post(f"/users/{user['id']}/invite")
    assert again.status_code == 201 and again.json()["status"] == "pending"
    problem(anyone.post("/invites/preview", json={"token": first}), 409, "invite-cancelled")
    assert ppg.delete(f"/users/{user['id']}/invite").status_code == 204
    problem(ppg.delete(f"/users/{user['id']}/invite"), 409, "no-pending-invite")
    problem(ppg.post(f"/users/{ppg.get('/me').json()['id']}/invite"), 409, "invite-already-accepted")


def test_user_edit_rules(ppg, alpha):
    me = ppg.get("/me").json()
    problem(ppg.patch(f"/users/{me['id']}", json={"status": "disabled"}), 403, "forbidden")
    ingrid = alpha.get("/me").json()
    problem(alpha.patch(f"/users/{ingrid['id']}", json={"role": "ppg_admin"}), 403, "forbidden")
    problem(alpha.patch(f"/users/{me['id']}", json={"full_name": "X"}), 404, "not-found")  # outside their customer
    problem(ppg.patch(f"/users/{ingrid['id']}", json={"role": "ppg_admin"}), 400, "validation")  # still has a customer
    promoted = ppg.patch(f"/users/{ingrid['id']}", json={"role": "ppg_admin", "customer_id": None}).json()
    assert promoted["role"] == "ppg_admin" and promoted["customer"] is None
    invited = ppg.post("/users", json={"email": "z@y.example", "full_name": "Z", "role": "ppg_admin"}).json()
    problem(ppg.patch(f"/users/{invited['id']}", json={"status": "active"}), 409, "invite-not-accepted")
    assert ppg.patch(f"/users/{invited['id']}", json={"job_title": None}).status_code == 200
