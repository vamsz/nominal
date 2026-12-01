import pytest
from conftest import token
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.db import engine


def test_health(client):
    assert client.get("/health").json() == {"status": "ok"}
    assert client.get("/health/ready").json() == {"status": "ready", "licence": None}  # source build: not licensed


def test_auth_rejects_missing_bad_and_expired_tokens(client, org):
    assert client.get("/me").status_code == 401
    assert client.get("/me", headers={"authorization": "Bearer junk"}).status_code == 401
    expired = token("x", "x@x.in", org, exp=1)
    assert client.get("/me", headers={"authorization": f"Bearer {expired}"}).status_code == 401
    wrong_aud = token("x", "x@x.in", org, aud="other")
    assert client.get("/me", headers={"authorization": f"Bearer {wrong_aud}"}).status_code == 401


def test_user_without_org_group_denied(client, org):
    t = token("noorg", "n@x.in", org, groups=[])
    assert client.get("/me", headers={"authorization": f"Bearer {t}"}).status_code == 403


def test_p0_flow_create_program_add_member_all_audited(client, as_user, org):
    admin = as_user(org, "admin", "org_admin")
    lead = as_user(org, "lead", "program_lead")
    analyst = as_user(org, "ana", "analyst")

    r = client.post("/programs", json={"name": "UAS-7 Flight Test"}, headers=lead)
    assert r.status_code == 201, r.text
    pid = r.json()["id"]
    assert client.post("/programs", json={"name": "UAS-7 Flight Test"}, headers=lead).status_code == 409

    # analyst can't see it until added
    assert client.get("/programs", headers=analyst).json() == []
    assert client.get(f"/programs/{pid}", headers=analyst).status_code == 404

    r = client.post(f"/programs/{pid}/members", json={"email": f"ana@{org}.in", "role": "analyst"}, headers=lead)
    assert r.status_code == 201, r.text
    assert [p["id"] for p in client.get("/programs", headers=analyst).json()] == [pid]

    # analyst can't manage members or create programs
    assert client.post(f"/programs/{pid}/members", json={"email": f"lead@{org}.in", "role": "analyst"},
                       headers=analyst).status_code == 403
    assert client.post("/programs", json={"name": "x"}, headers=analyst).status_code == 403

    # admin sees everything and the audit trail
    assert len(client.get("/programs", headers=admin).json()) == 1
    actions = [a["action"] for a in client.get("/audit", headers=admin).json()]
    assert "program.create" in actions and "program.member.set" in actions and actions.count("user.provisioned") == 3
    assert client.get("/audit", headers=lead).status_code == 403

    csv = client.get("/audit/export.csv", headers=admin)
    assert csv.status_code == 200 and "program.create" in csv.text
    assert client.get("/audit", headers=admin).json()[0]["action"] == "audit.export"

    uid = r.json()["user_id"]
    assert client.delete(f"/programs/{pid}/members/{uid}", headers=lead).status_code == 204
    assert client.get("/programs", headers=analyst).json() == []


def test_login_is_audited(client, as_user, org):
    admin = as_user(org, "admin", "org_admin")
    assert client.post("/me/login", headers=admin).status_code == 204
    assert client.get("/audit", headers=admin).json()[0]["action"] == "auth.login"


def test_tenant_isolation(client, as_user, org):
    lead_a = as_user(org, "lead", "program_lead")
    admin_b = as_user(org + "-b", "admin", "org_admin")
    pid = client.post("/programs", json={"name": "Secret"}, headers=lead_a).json()["id"]

    assert client.get("/programs", headers=admin_b).json() == []
    assert client.get(f"/programs/{pid}", headers=admin_b).status_code == 404
    assert client.get(f"/programs/{pid}/members", headers=admin_b).status_code == 404
    # can't add a user from another org
    r = client.post("/programs", json={"name": "B"}, headers=admin_b).json()
    assert client.post(f"/programs/{r['id']}/members", json={"email": f"lead@{org}.in", "role": "analyst"},
                       headers=admin_b).status_code == 404
    assert all(a["actor_sub"].startswith(org + "-b") for a in client.get("/audit", headers=admin_b).json())


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="trigger lives in Postgres migration")
def test_audit_log_is_append_only_in_db(client, as_user, org):
    as_user(org, "admin", "org_admin")
    for sql in ("UPDATE audit_log SET action='x'", "DELETE FROM audit_log", "TRUNCATE audit_log"):
        with engine.connect() as c, pytest.raises(DBAPIError, match="append-only"):
            c.execute(text(sql))


def test_invite_only_accounts(client, as_user, org, monkeypatch):
    from app import keycloak
    calls = []

    def fake_invite(email, first, last, role, org_slug):  # real Keycloak path is covered by deploy/smoke.py
        calls.append((email, role, org_slug))
        if email == "taken@x.in":
            raise keycloak.Conflict
        return f"kc-{org}-new", "temp-pw-123"

    monkeypatch.setattr(keycloak, "invite", fake_invite)
    admin = as_user(org, "admin", "org_admin")
    lead = as_user(org, "lead", "program_lead")
    body = {"email": "New.Person@X.in", "first_name": "New", "last_name": "Person", "role": "analyst"}

    assert client.post("/users/invite", json=body, headers=lead).status_code == 403
    assert client.get("/users", headers=lead).status_code == 403

    r = client.post("/users/invite", json=body, headers=admin)
    assert r.status_code == 201, r.text
    assert r.json()["temporary_password"] == "temp-pw-123"
    assert calls == [("new.person@x.in", "analyst", org)]  # invited into caller's org only
    assert "new.person@x.in" in [u["email"] for u in client.get("/users", headers=admin).json()]

    # invited user can be added to a program before ever signing in
    pid = client.post("/programs", json={"name": "P"}, headers=lead).json()["id"]
    assert client.post(f"/programs/{pid}/members", json={"email": "new.person@x.in", "role": "analyst"},
                       headers=lead).status_code == 201

    # on first sign-in (sub = Keycloak id) they land on the same user row
    t = token(f"kc-{org}-new", "new.person@x.in", org, ["analyst"])
    assert [p["id"] for p in client.get("/programs", headers={"authorization": f"Bearer {t}"}).json()] == [pid]

    assert client.post("/users/invite", json={**body, "email": "taken@x.in"}, headers=admin).status_code == 409
    assert client.post("/users/invite", json={**body, "role": "superuser"}, headers=admin).status_code == 422
    audit = client.get("/audit", headers=admin).json()
    assert any(a["action"] == "user.invite" and a["detail"]["email"] == "new.person@x.in" for a in audit)


def test_system_status_reports_every_service_and_is_admin_only(client, as_user, org):
    admin = as_user(org, "admin", "org_admin")
    assert client.get("/system/status", headers=as_user(org, "ana", "analyst")).status_code == 403
    r = client.get("/system/status", headers=admin)
    assert r.status_code == 200
    svcs = {s["name"]: s for s in r.json()["services"]}
    assert set(svcs) == {"PostgreSQL", "Keycloak", "ClickHouse", "MinIO", "Redis"}
    assert svcs["PostgreSQL"]["ok"] is True  # others may be down in unit tests; they must report, not crash


def test_request_id_echoed(client):
    assert len(client.get("/health").headers["x-request-id"]) == 32
    assert client.get("/health", headers={"x-request-id": "abc"}).headers["x-request-id"] == "abc"


def test_metrics_exposition(client):
    client.get("/health")
    body = client.get("/metrics").text
    assert 'redline_http_requests_total{method="GET",status="200"}' in body
    assert "redline_http_request_duration_seconds_count" in body


def test_foreign_keys_enforced_in_tests_too():
    import uuid

    import pytest
    from sqlalchemy.exc import IntegrityError

    from app.db import SessionLocal
    from app.models import ProgramMember

    with SessionLocal() as db, pytest.raises(IntegrityError):
        db.add(ProgramMember(program_id=uuid.uuid4(), user_id=uuid.uuid4(), role="analyst"))
        db.commit()
