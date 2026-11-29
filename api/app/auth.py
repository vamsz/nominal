"""Keycloak JWT validation + request context (who, which org, roles, IP)."""

import os
from dataclasses import dataclass

import jwt
from fastapi import Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from .db import get_db
from .models import AuditLog, Org, User

ISSUER = os.environ.get("OIDC_ISSUER", "http://localhost:8080/realms/redline")
AUDIENCE = os.environ.get("OIDC_AUDIENCE", "redline-api")
# The API reaches Keycloak on the internal network; the token's issuer is the browser-facing URL.
JWKS_URL = os.environ.get("OIDC_JWKS_URL", f"{ISSUER}/protocol/openid-connect/certs")

ORG_ROLES = {"org_admin", "program_lead", "test_engineer", "analyst", "external_viewer"}

jwks = jwt.PyJWKClient(JWKS_URL, cache_keys=True)


@dataclass
class Ctx:
    user: User
    org: Org
    roles: set[str]
    ip: str

    def audit(self, db: Session, action: str, target_type: str = "", target_id="", **detail):
        db.add(AuditLog(org_id=self.org.id, actor_sub=self.user.sub, actor_email=self.user.email, action=action,
                        target_type=target_type, target_id=str(target_id), ip=self.ip, detail=detail))

    def require(self, *roles: str):
        if not self.roles & set(roles):
            raise HTTPException(403, "insufficient role")


def _claims(hdr: str) -> dict:
    if not hdr.lower().startswith("bearer "):
        raise HTTPException(401, "missing bearer token")
    token = hdr[7:]
    try:
        key = jwks.get_signing_key_from_jwt(token).key
        return jwt.decode(token, key, algorithms=["RS256"], audience=AUDIENCE, issuer=ISSUER)
    except jwt.PyJWTError as e:
        raise HTTPException(401, f"invalid token: {e}") from None


def ctx(request: Request, db: Session = Depends(get_db)) -> Ctx:
    return resolve(request.headers.get("authorization", ""), request.client.host if request.client else "", db)


def resolve(hdr: str, ip: str, db: Session) -> Ctx:
    """Bearer header → caller context. Shared by HTTP routes and WebSockets (token sent as first message)."""
    if hdr[:11].lower() == "bearer rlk_":
        from .connections import resolve_api_key  # lazy: connections imports this module

        found = resolve_api_key(db, hdr[7:].strip())
        if found is None:
            raise HTTPException(401, "invalid, expired or revoked API key")
        key, svc = found
        return Ctx(user=svc, org=db.get(Org, key.org_id), roles={key.role}, ip=ip)
    c = _claims(hdr)
    # Org = Keycloak group /orgs/<slug>. Exactly one, or no access.
    orgs = {g.split("/")[2] for g in c.get("groups", []) if g.startswith("/orgs/") and g.count("/") == 2}
    if len(orgs) != 1:
        raise HTTPException(403, "user must belong to exactly one org group (/orgs/<slug>)")
    slug = orgs.pop()

    org = db.scalar(select(Org).where(Org.slug == slug))
    if org is None:  # JIT provisioning: only a Keycloak admin can put a user in an org group
        org = Org(slug=slug)
        db.add(org)
        db.flush()
    user = db.scalar(select(User).where(User.sub == c["sub"]))
    if user is None:
        user = User(org_id=org.id, sub=c["sub"], email=c.get("email", ""), name=c.get("name", ""))
        db.add(user)
        db.flush()
        db.add(AuditLog(org_id=org.id, actor_sub=user.sub, actor_email=user.email, action="user.provisioned",
                        target_type="user", target_id=str(user.id), ip=ip, detail={"org": slug}))
        db.commit()
    elif user.org_id != org.id:
        raise HTTPException(403, "user org changed; contact admin")

    roles = set(c.get("realm_access", {}).get("roles", [])) & ORG_ROLES
    return Ctx(user=user, org=org, roles=roles, ip=ip)
