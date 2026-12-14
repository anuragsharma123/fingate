"""Arvenza's identity provider (local stand-in for Okta, Entra ID or Keycloak).

    GET  /.well-known/jwks.json             public signing keys (what your gateway verifies tokens with)
    GET  /.well-known/openid-configuration  issuer metadata
    POST /oauth/token                       grant_type=client_credentials (agents) or grant_type=password (people, local lab only)

Agent tokens:  sub=<client_id>, scope="intake:read erp:vendor:read ...", token_use=agent, owner
People tokens: sub=<username>, roles=[...], approval_limit_eur, scope="approvals:decide", token_use=human
RS256, audience "arvenza-mcp-gateway", 15-minute lifetime.
"""
from __future__ import annotations

import json
import time
import uuid

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from arvenza.config import AUDIENCE, ISSUER, RUNTIME, load

KEYS = RUNTIME / "idp"
KID = "arvenza-idp-2026-12"
LIFETIME = 900


def keypair():
    KEYS.mkdir(parents=True, exist_ok=True)
    priv = KEYS / "private.pem"
    if not priv.exists():
        k = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        priv.write_bytes(k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    key = serialization.load_pem_private_key(priv.read_bytes(), password=None)
    return key, key.public_key()


PRIVATE, PUBLIC = keypair()


def jwk() -> dict:
    j = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(PUBLIC))
    j.update(kid=KID, use="sig", alg="RS256")
    return j


def sign(claims: dict, lifetime: int = LIFETIME) -> str:
    t = int(time.time())
    body = dict(iss=ISSUER, aud=AUDIENCE, iat=t, nbf=t, exp=t + lifetime, jti=uuid.uuid4().hex, **claims)
    return jwt.encode(body, PRIVATE, algorithm="RS256", headers={"kid": KID})


async def token(request: Request):
    form = dict(await request.form()) if "form" in request.headers.get("content-type", "") else await request.json()
    grant = form.get("grant_type")
    if grant == "client_credentials":
        c = next((c for c in load("idp/clients.yaml")["clients"] if c["client_id"] == form.get("client_id")), None)
        if not c or c["client_secret"] != form.get("client_secret"):
            return JSONResponse({"error": "invalid_client"}, status_code=401)
        wanted = form.get("scope", "").split() or c["scopes"]
        if not set(wanted) <= set(c["scopes"]):
            return JSONResponse({"error": "invalid_scope", "error_description": f"allowed: {' '.join(c['scopes'])}"}, status_code=400)
        tok = sign(dict(sub=c["client_id"], client_id=c["client_id"], scope=" ".join(wanted), token_use="agent", owner=c["owner"]))
    elif grant == "password":
        u = next((u for u in load("idp/users.yaml")["users"] if u["username"] == form.get("username")), None)
        if not u or u["password"] != form.get("password"):
            return JSONResponse({"error": "invalid_grant"}, status_code=401)
        tok = sign(dict(sub=u["username"], name=u["name"], email=u["email"], roles=u["roles"], approval_limit_eur=u["approval_limit_eur"],
                        scope="approvals:decide", token_use="human"))
    else:
        return JSONResponse({"error": "unsupported_grant_type"}, status_code=400)
    return JSONResponse({"access_token": tok, "token_type": "Bearer", "expires_in": LIFETIME})


async def jwks(_):
    return JSONResponse({"keys": [jwk()]})


async def discovery(_):
    return JSONResponse({"issuer": ISSUER, "jwks_uri": f"{ISSUER}/.well-known/jwks.json", "token_endpoint": f"{ISSUER}/oauth/token",
                         "grant_types_supported": ["client_credentials", "password"], "id_token_signing_alg_values_supported": ["RS256"]})


async def health(_):
    return JSONResponse({"ok": True, "service": "idp"})


app = Starlette(routes=[Route("/oauth/token", token, methods=["POST"]), Route("/.well-known/jwks.json", jwks),
                        Route("/.well-known/openid-configuration", discovery), Route("/health", health)])
