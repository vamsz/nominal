import time

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app import licence


def _keys():
    k = Ed25519PrivateKey.generate()
    priv = k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    pub = k.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    return priv, pub.decode()


def _token(priv, **over):
    claims = {"sub": "Test Range", "exp": int(time.time()) + 3600, "max_users": 5} | over
    return jwt.encode(claims, priv, algorithm="EdDSA")


def test_valid_licence_verifies():
    priv, pub = _keys()
    c = licence.verify(_token(priv) + "\n", pub)
    assert c["sub"] == "Test Range" and c["max_users"] == 5 and not licence.expired(c)


@pytest.mark.parametrize("bad", ["expired", "tampered", "other_key", "unsigned", "empty", "no_customer"])
def test_bad_licences_refused(bad):
    priv, pub = _keys()
    tok = {
        "expired": lambda: _token(priv, exp=int(time.time()) - 1),
        "tampered": lambda: _token(priv)[:-4] + "AAAA",
        "other_key": lambda: _token(_keys()[0]),
        "unsigned": lambda: jwt.encode({"sub": "x", "exp": int(time.time()) + 99}, None, algorithm="none"),
        "empty": lambda: "",
        "no_customer": lambda: jwt.encode({"exp": int(time.time()) + 99}, priv, algorithm="EdDSA"),
    }[bad]()
    with pytest.raises(licence.LicenceError):
        licence.verify(tok, pub)


def test_embedded_key_rejects_licences_signed_elsewhere():
    with pytest.raises(licence.LicenceError):
        licence.verify(_token(_keys()[0]))


def test_source_build_not_enforced():
    assert licence.ENFORCED is False and licence.CLAIMS is None


def test_expired_licence_blocks_api_but_not_health(client, monkeypatch):
    monkeypatch.setattr(licence, "CLAIMS", {"sub": "x", "exp": time.time() - 1})
    assert client.get("/programs").status_code == 402
    assert client.get("/health").status_code == 200
