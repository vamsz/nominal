import time
import uuid
from types import SimpleNamespace

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from app import auth
from app.db import Base, engine
from app.main import app

_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)


class _TestJWKS:
    """Stands in for Keycloak's JWKS endpoint: same verification path, our test signing key."""

    def get_signing_key_from_jwt(self, token):
        return SimpleNamespace(key=_key.public_key())


auth.jwks = _TestJWKS()
if engine.dialect.name == "sqlite":
    Base.metadata.create_all(engine)  # Postgres in CI is built by `alembic upgrade head`


def token(sub, email, org, roles=(), **over):
    claims = {"iss": auth.ISSUER, "aud": auth.AUDIENCE, "sub": sub, "email": email, "name": email.split("@")[0],
              "groups": [f"/orgs/{org}"], "realm_access": {"roles": list(roles)},
              "exp": int(time.time()) + 300, **over}
    return jwt.encode(claims, _key, algorithm="RS256")


@pytest.fixture
def client():
    return TestClient(app)


@pytest.fixture
def org():
    """Unique org per test (audit_log is append-only, so we never clean tables)."""
    return f"org-{uuid.uuid4().hex[:8]}"


@pytest.fixture
def as_user(client):
    def make(org, name, *roles):
        h = {"authorization": f"Bearer {token(f'{org}-{name}', f'{name}@{org}.in', org, roles)}"}
        client.get("/me", headers=h)  # first call provisions the user
        return h
    return make
