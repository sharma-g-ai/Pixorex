"""Tablet request signatures (contracts/common.yaml, tabletSignature): ECDSA P-256 with SHA-256.

The tablet signs four lines joined by a newline: the HTTP method, the path with its query string as
the API receives it (starting /api/v1), X-Timestamp, and the lower-case hex SHA-256 of the body.
X-Signature is the DER-encoded signature, base64.
"""

import base64
import binascii
import hashlib

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import load_der_public_key


def load_public_key(text: str) -> ec.EllipticCurvePublicKey:
    """A base64 SubjectPublicKeyInfo on curve P-256, or ValueError."""
    try:
        key = load_der_public_key(base64.b64decode(text, validate=True))
    except (ValueError, binascii.Error, TypeError) as error:
        raise ValueError("public_key is not a base64 SubjectPublicKeyInfo") from error
    if not isinstance(key, ec.EllipticCurvePublicKey) or not isinstance(key.curve, ec.SECP256R1):
        raise ValueError("public_key is not an ECDSA P-256 key")
    return key


def signed_message(method: str, path_and_query: str, timestamp: str, body: bytes) -> bytes:
    return "\n".join([method.upper(), path_and_query, timestamp, hashlib.sha256(body).hexdigest()]).encode()


def is_valid(public_key: str, signature: str, message: bytes) -> bool:
    try:
        key = load_public_key(public_key)
        key.verify(base64.b64decode(signature, validate=True), message, ec.ECDSA(hashes.SHA256()))
    except (ValueError, binascii.Error, InvalidSignature):
        return False
    return True
