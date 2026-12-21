"""Builds a throwaway Postgres on its own port for the test run, then removes it.

It never touches a real server. The database is built from database/apply.sql, and every test gets
a fresh copy, so tests can change data freely. Outside services (Keycloak, object storage, the
extraction service, mail) are replaced by the fakes below; everything past them is real, including
the tablet signatures.
"""

import base64
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient

BIN = Path(os.environ.get("SEASTOCK_PG_BIN", r"C:\Program Files\PostgreSQL\18\bin"))
PORT = os.environ.get("SEASTOCK_TEST_PORT", "55433")
DATABASE = Path(__file__).parents[2] / "database"

CUSTOMER_A = "00000000-0000-0000-0000-000000000c01"
CUSTOMER_B = "00000000-0000-0000-0000-000000000c02"
VESSEL_A = "00000000-0000-0000-0000-000000000a01"
VESSEL_B = "00000000-0000-0000-0000-000000000a02"
ARTICLE = "00000000-0000-0000-0000-00000000b001"
THINNER = "00000000-0000-0000-0000-00000000b002"
MISC = "00000000-0000-0000-0000-00000000b003"
PPG, ALPHA, BETA = "dana@ppg.example", "ingrid@alpha.example", "bo@beta.example"

SEED = f"""
insert into customer (id, customer_code, name, region) values
  ('{CUSTOMER_A}', 'C-1001', 'Alpha Shipping', 'EMEA'), ('{CUSTOMER_B}', 'C-1002', 'Beta Lines', 'APAC');
insert into vessel (id, customer_id, imo_number, name) values
  ('{VESSEL_A}', '{CUSTOMER_A}', '9074729', 'MV Alpha One'), ('{VESSEL_B}', '{CUSTOMER_B}', '9176187', 'MV Beta One');
insert into app_user (role, customer_id, email, full_name, status) values
  ('ppg_admin', null, '{PPG}', 'Dana Whitfield', 'active'),
  ('customer_admin', '{CUSTOMER_A}', '{ALPHA}', 'Ingrid Solberg', 'active'),
  ('customer_admin', '{CUSTOMER_B}', '{BETA}', 'Bo Tan', 'active');
insert into article (id, article_number, product_name, item_class, shade, component_type, unit_volume_liters) values
  ('{ARTICLE}', '179061', 'SIGMACOVER 350', 'paint', 'Grey 5177', 'base', 20),
  ('{THINNER}', '184520', 'SIGMA THINNER 91-92', 'paint', null, 'thinner', 5),
  ('{MISC}', '6001234', 'SCRAPER', 'misc', null, null, null);
"""


def run(tool: str, *args: str, cwd=None) -> None:
    subprocess.run([str(BIN / tool), *args], check=True, capture_output=True, cwd=cwd, stdin=subprocess.DEVNULL, timeout=180)


def psql(database: str, *args: str, cwd=None) -> None:
    run("psql.exe", "-h", "127.0.0.1", "-p", PORT, "-U", "postgres", "-d", database, "-v", "ON_ERROR_STOP=1", "-q", *args, cwd=cwd)


@pytest.fixture(scope="session")
def server():
    folder = Path(tempfile.mkdtemp(prefix="seastock-test-")) / "data"
    run("initdb.exe", "-D", str(folder), "-U", "postgres", "-A", "trust", "-E", "UTF8", "--locale=C")
    # Not run(): the server would hold a captured pipe open, and this call would never return.
    subprocess.run([str(BIN / "pg_ctl.exe"), "-D", str(folder), "-o",
                    f"-p {PORT} -c listen_addresses=127.0.0.1 -c fsync=off -c full_page_writes=off -c synchronous_commit=off",
                    "-w", "-l", str(folder.parent / "log"), "start"],
                   check=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
    try:
        psql("postgres", "-c", "create role seastock_owner login createrole", "-c", "create database seastock_template owner seastock_owner")
        psql("seastock_template", "-c", "set role seastock_owner", "-f", "apply.sql", cwd=DATABASE)
        psql("seastock_template", "-c", SEED, "-c", "alter role seastock_api login")
        yield
    finally:
        run("pg_ctl.exe", "-D", str(folder), "-m", "fast", "-w", "stop")
        shutil.rmtree(folder.parent, ignore_errors=True)


# Fakes for the outside services.
class FakeVerifier:
    """The bearer token is the e-mail; "unverified:<email>" carries email_verified false."""

    def claims(self, token: str) -> dict:
        if token.startswith("unverified:"):
            return {"email": token.split(":", 1)[1], "email_verified": False}
        return {"email": token, "email_verified": True, "auth_time": int(datetime(2026, 11, 10, 8, 0, tzinfo=UTC).timestamp())}


class FakeKeycloak:
    def __init__(self):
        self.users: dict[str, str] = {}
        self.passwords: dict[str, str] = {}

    def ensure_user(self, username, first_name, last_name, email=None):
        return self.users.setdefault(username, f"kc-{len(self.users) + 1}")

    def set_password(self, user_id, password):
        from seastock_api.core import Problem
        if password.startswith("weak"):
            raise Problem(400, "password-policy", "The password does not meet the password rules", "Too weak")
        self.passwords[user_id] = password


class FakeMailer:
    portal_url = "https://portal.example"

    def __init__(self):
        self.sent: list[dict] = []

    def send(self, to, subject, text):
        self.sent.append({"to": to, "subject": subject, "text": text})


class FakeStore:
    def __init__(self):
        self.files: dict[str, bytes] = {}

    def put(self, key, data, content_type):
        self.files[key] = data

    def link(self, key):
        assert key in self.files
        return {"url": f"https://files.example/{key}?signed", "expires_at": "2026-11-10T09:05:00Z"}


class FakeExtractor:
    """Answers each pass with the next queued answer (a JSON object, as the service sends)."""

    def __init__(self):
        self.answers: list[dict] = []
        self.passes: list[int] = []

    def read(self, data, filename, content_type, pass_no):
        from seastock_api.services.extraction import parse
        self.passes.append(pass_no)
        return parse(self.answers.pop(0))


class Services:
    def __init__(self):
        self.keycloak, self.mailer, self.store, self.extractor = FakeKeycloak(), FakeMailer(), FakeStore(), FakeExtractor()


@pytest.fixture
def services():
    return Services()


@pytest.fixture
def client(server, monkeypatch, services):
    name = f"t_{uuid4().hex}"
    psql("postgres", "-c", f"create database {name} template seastock_template")
    monkeypatch.setenv("SEASTOCK_DATABASE_URL", f"host=127.0.0.1 port={PORT} dbname={name} user=seastock_api")
    monkeypatch.setenv("SEASTOCK_CODE_SECRET", "test-secret")
    monkeypatch.setenv("SEASTOCK_INTAKE_KEY", "test-intake-key")
    monkeypatch.setenv("SEASTOCK_SUPPORTED_MODELS", "Samsung Galaxy Tab Active5")

    from seastock_api.config import settings
    from seastock_api.main import app
    from seastock_api.routers.delivery_notes import optional_mailer
    from seastock_api.services import codes, extraction, identity, mailer, storage

    settings.cache_clear()
    codes.enrolment_attempts.clear()
    app.dependency_overrides.update({
        identity.provide_verifier: FakeVerifier,
        identity.provide_keycloak: lambda: services.keycloak,
        mailer.provide_mailer: lambda: services.mailer,
        optional_mailer: lambda: services.mailer,
        storage.provide_storage: lambda: services.store,
        extraction.provide_extractor: lambda: services.extractor,
    })
    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client
    app.dependency_overrides.clear()
    settings.cache_clear()
    psql("postgres", "-c", f"drop database {name} with (force)")


class Caller:
    """Calls the API as one portal user (the bearer is their e-mail) or as nobody."""

    def __init__(self, client: TestClient, email: str | None = None):
        self.client, self.email = client, email

    def __getattr__(self, method: str):
        def call(path: str, **kwargs):
            headers = kwargs.pop("headers", {})
            if self.email:
                headers["Authorization"] = f"Bearer {self.email}"
            if method == "post":
                headers.setdefault("Idempotency-Key", str(uuid4()))
            return getattr(self.client, method)(f"/api/v1{path}", headers=headers, **kwargs)
        return call


class TabletCaller:
    """Signs every call with its P-256 key, as contracts/common.yaml (tabletSignature) says."""

    def __init__(self, client: TestClient, device_id: str, key: ec.EllipticCurvePrivateKey):
        self.client, self.device_id, self.key = client, device_id, key

    def call(self, method: str, path: str, body=None, sign_path: str | None = None, key=None):
        url = f"/api/v1{path}"
        content = b"" if body is None else json.dumps(body).encode()
        stamp = "2026-11-10T09:15:00Z"
        message = "\n".join([method, sign_path or url, stamp, hashlib.sha256(content).hexdigest()]).encode()
        signature = base64.b64encode((key or self.key).sign(message, ec.ECDSA(hashes.SHA256()))).decode()
        headers = {"X-Device-Id": self.device_id, "X-Timestamp": stamp, "X-Signature": signature}
        if body is not None:
            headers["Content-Type"] = "application/json"
        return self.client.request(method, url, content=content, headers=headers)

    def get(self, path: str, **kwargs):
        return self.call("GET", path, **kwargs)

    def post(self, path: str, body, **kwargs):
        return self.call("POST", path, body, **kwargs)


def new_key() -> tuple[ec.EllipticCurvePrivateKey, str]:
    key = ec.generate_private_key(ec.SECP256R1())
    public = key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    return key, base64.b64encode(public).decode()


@pytest.fixture
def ppg(client):
    return Caller(client, PPG)


@pytest.fixture
def alpha(client):
    return Caller(client, ALPHA)


@pytest.fixture
def beta(client):
    return Caller(client, BETA)


@pytest.fixture
def anyone(client):
    return Caller(client)


def enrol(admin: Caller, anyone: Caller, vessel: str = VESSEL_A, install: str | None = None) -> tuple[TabletCaller, dict]:
    """Issues a code and enrols a tablet with a fresh key pair."""
    code = admin.post(f"/vessels/{vessel}/enrolment-codes").json()["code"]
    key, public = new_key()
    body = {"code": code, "install_id": install or uuid4().hex, "public_key": public, "platform": "android",
            "model": "Samsung Galaxy Tab Active5", "os_version": "14", "app_version": "1.0.3"}
    done = anyone.post("/tablet/enrolment", json=body)
    assert done.status_code == 201, done.text
    return TabletCaller(anyone.client, done.json()["device"]["id"], key), done.json()


def new_session(tablet: TabletCaller) -> str:
    started = tablet.post("/tablet/sync-sessions", {"client_sync_id": str(uuid4()), "client_clock_at": "2026-11-10T09:15:00Z",
                                                    "app_version": "1.0.3"})
    assert started.status_code == 201, started.text
    return started.json()["id"]
