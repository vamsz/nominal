"""Keycloak Admin REST calls (invite-only accounts). Uses the confidential `pariksha-api` service account."""

import json
import os
import secrets
import urllib.error
import urllib.parse
import urllib.request

BASE = os.environ.get("KEYCLOAK_URL", "http://localhost:8080")
REALM = os.environ.get("KEYCLOAK_REALM", "pariksha")
SECRET = os.environ.get("KEYCLOAK_API_CLIENT_SECRET", "")


class Conflict(Exception):
    pass


def _req(method, path, body=None, token=None, form=None):
    data = urllib.parse.urlencode(form).encode() if form else None if body is None else json.dumps(body).encode()
    headers = {"content-type": "application/x-www-form-urlencoded" if form else "application/json"}
    if token:
        headers["authorization"] = f"Bearer {token}"
    with urllib.request.urlopen(urllib.request.Request(BASE + path, data, headers, method=method), timeout=10) as r:
        raw = r.read()
        return r.headers, json.loads(raw) if raw else None


def invite(email: str, first: str, last: str, role: str, org_slug: str) -> tuple[str, str | None]:
    """Create user in the org group with a realm role. Returns (keycloak_user_id, temp_password or None if emailed)."""
    _, tok = _req("POST", f"/realms/{REALM}/protocol/openid-connect/token",
                  form={"grant_type": "client_credentials", "client_id": "pariksha-api", "client_secret": SECRET})
    t, a = tok["access_token"], f"/admin/realms/{REALM}"
    try:
        h, _ = _req("POST", f"{a}/users", {"username": email, "email": email, "firstName": first, "lastName": last,
                                           "enabled": True, "groups": [f"/orgs/{org_slug}"],
                                           "requiredActions": ["UPDATE_PASSWORD"]}, t)
    except urllib.error.HTTPError as e:
        if e.code == 409:
            raise Conflict from None
        raise
    uid = h["location"].rsplit("/", 1)[1]
    try:
        _, rep = _req("GET", f"{a}/roles/{role}", token=t)
        _req("POST", f"{a}/users/{uid}/role-mappings/realm", [rep], t)
        try:
            _req("PUT", f"{a}/users/{uid}/execute-actions-email?lifespan=259200", ["UPDATE_PASSWORD"], t)
            return uid, None
        except urllib.error.HTTPError:
            # ponytail: no SMTP (typical air-gapped install) → one-time temp password, shown once to the admin;
            # Keycloak forces a new password at first sign-in.
            pw = secrets.token_urlsafe(12)
            _req("PUT", f"{a}/users/{uid}/reset-password", {"type": "password", "value": pw, "temporary": True}, t)
            return uid, pw
    except Exception:
        _req("DELETE", f"{a}/users/{uid}", token=t)  # don't leave a half-created account
        raise
