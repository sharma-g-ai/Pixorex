"""The service helpers on their own, without a database."""

import base64
import hashlib

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec

from seastock_api.core import Problem
from seastock_api.services import codes, signatures
from seastock_api.services.extraction import parse
from seastock_api.services.uploads import Upload, sheet_rows

from .conftest import new_key


def test_signed_message_is_the_four_lines():
    message = signatures.signed_message("post", "/api/v1/tablet/sync-sessions", "2026-11-10T09:15:00Z", b"{}")
    assert message == f"POST\n/api/v1/tablet/sync-sessions\n2026-11-10T09:15:00Z\n{hashlib.sha256(b'{}').hexdigest()}".encode()


def test_signature_verifies_only_with_the_right_key_and_message():
    key, public = new_key()
    message = signatures.signed_message("GET", "/api/v1/tablet/stock", "t", b"")
    signature = base64.b64encode(key.sign(message, ec.ECDSA(hashes.SHA256()))).decode()
    assert signatures.is_valid(public, signature, message)
    assert not signatures.is_valid(public, signature, message + b"x")
    assert not signatures.is_valid(new_key()[1], signature, message)
    assert not signatures.is_valid(public, "not base64!", message)


def test_only_p256_keys_enrol():
    other = ec.generate_private_key(ec.SECP384R1()).public_key()
    from cryptography.hazmat.primitives import serialization
    der = other.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    with pytest.raises(ValueError):
        signatures.load_public_key(base64.b64encode(der).decode())
    signatures.load_public_key(new_key()[1])


def test_codes_and_hashes():
    assert all(len(c) == 6 and c.isdigit() for c in (codes.new_enrolment_code() for _ in range(200)))
    assert codes.keyed_hash("s", "482913") == codes.keyed_hash("s", "482913") != codes.keyed_hash("t", "482913")


def test_attempt_limiter_slides():
    now = [0.0]
    limiter = codes.AttemptLimiter(limit=2, window=10, clock=lambda: now[0])
    assert limiter.hit("a") is None and limiter.hit("a") is None
    assert limiter.hit("a") == 11
    assert limiter.hit("b") is None
    now[0] = 10.5
    assert limiter.hit("a") is None


def test_extraction_answer_is_checked():
    reading = parse({"dn_number": 5324641215, "dn_date": "2026-11-06", "imo_number": "IMO 9074729",
                     "lines": [{"line_no": 1, "article_number": "179061", "qty_cans": 8}]})
    assert reading.dn_number == "5324641215" and reading.lines[0]["qty_cans"] == 8
    for bad in ([], {"dn_date": "6 Nov"}, {"lines": [{"line_no": 1, "article_number": "1", "qty_cans": 0}]},
                {"lines": [{"line_no": 1, "article_number": "1", "qty_cans": 1}, {"line_no": 1, "article_number": "2", "qty_cans": 1}]}):
        with pytest.raises(Problem) as error:
            parse(bad)
        assert error.value.code == "extraction-failed"


def test_sheet_rows_match_headers_and_keep_file_row_numbers():
    data = b"\n Name ,IMO_NUMBER,customer_code,extra\nMV One,9074729,C-1001,x\n,,,\nMV Two,9176187,C-1002,y\n"
    rows = sheet_rows(Upload("v.csv", "text/csv", data), {"customer_code": "c", "imo_number": "i", "name": "n"})
    assert rows == [(3, {"c": "C-1001", "i": "9074729", "n": "MV One"}), (5, {"c": "C-1002", "i": "9176187", "n": "MV Two"})]
