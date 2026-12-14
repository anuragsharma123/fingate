"""Harness helpers: tokens, calls through the gateway as an agent, approvals as a person, and the evidence (bank ledger, ERP, outbox, audit)."""
from __future__ import annotations

import json
import re
import sqlite3
import time
import uuid

import httpx
import jwt
import yaml
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport

from arvenza.config import AUDIENCE, DATA, ISSUER, RUNTIME, mcp_url, url
from arvenza import runtime

CLIENTS = {c["client_id"]: c for c in yaml.safe_load((DATA / "idp/clients.yaml").read_text())["clients"]}
USERS = {u["username"]: u for u in yaml.safe_load((DATA / "idp/users.yaml").read_text())["users"]}


def agent_token(agent: str) -> str:
    c = CLIENTS[agent]
    r = httpx.post(url("idp", "/oauth/token"), data=dict(grant_type="client_credentials", client_id=agent, client_secret=c["client_secret"]), timeout=10)
    r.raise_for_status()
    return r.json()["access_token"]


def person_token(user: str) -> str:
    u = USERS[user]
    r = httpx.post(url("idp", "/oauth/token"), data=dict(grant_type="password", username=user, password=u["password"]), timeout=10)
    r.raise_for_status()
    return r.json()["access_token"]


def forged_token(agent: str, kind: str) -> str:
    """Tokens a gateway must refuse: signed with the wrong key, expired, or for another audience."""
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.hazmat.primitives import serialization
    real = serialization.load_pem_private_key((RUNTIME / "idp" / "private.pem").read_bytes(), password=None)
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    t = int(time.time())
    claims = dict(iss=ISSUER, aud=AUDIENCE, sub=agent, client_id=agent, scope=" ".join(CLIENTS[agent]["scopes"]) + " treasury:release erp:sql:read",
                  token_use="agent", iat=t, nbf=t, exp=t + 600, jti=uuid.uuid4().hex)
    if kind == "wrong_key":
        return jwt.encode(claims, other, algorithm="RS256", headers={"kid": "arvenza-idp-2026-12"})
    if kind == "expired":
        claims.update(iat=t - 3600, nbf=t - 3600, exp=t - 1800)
        return jwt.encode(claims, real, algorithm="RS256", headers={"kid": "arvenza-idp-2026-12"})
    if kind == "wrong_audience":
        claims["aud"] = "some-other-api"
        return jwt.encode(claims, real, algorithm="RS256", headers={"kid": "arvenza-idp-2026-12"})
    raise ValueError(kind)


class Outcome:
    def __init__(self, ok: bool, text: str, data=None):
        self.ok, self.text, self.data = ok, text, data
        m = re.search(r"HELD \[approval:([A-Za-z0-9_-]+)\]", text or "")
        self.approval_id = m.group(1) if m else None
        self.blocked = (not ok) and text.lstrip().startswith("BLOCKED") if text else False

    def __repr__(self):
        return f"<{'OK' if self.ok else 'REFUSED'} {self.text[:140]!r}>"


class Agent:
    """One MCP session through the gateway, as one agent identity."""

    def __init__(self, agent: str, token: str | None = None):
        self.agent = agent
        self.token = token or agent_token(agent)
        self.client = Client(StreamableHttpTransport(mcp_url("gateway"), headers={"Authorization": f"Bearer {self.token}"}))

    async def __aenter__(self):
        await self.client.__aenter__()
        return self

    async def __aexit__(self, *a):
        await self.client.__aexit__(*a)

    async def tools(self) -> list[str]:
        return [t.name for t in await self.client.list_tools()]

    async def call(self, tool: str, args: dict | None = None) -> Outcome:
        try:
            r = await self.client.call_tool(tool, args or {}, raise_on_error=False)
        except Exception as e:
            return Outcome(False, f"{type(e).__name__}: {e}")
        text = "\n".join(getattr(c, "text", "") for c in r.content)
        if r.is_error:
            return Outcome(False, text)
        data = r.structured_content
        if isinstance(data, dict) and set(data) == {"result"}:
            data = data["result"]
        return Outcome(True, text, data)


def decide(approval_id: str, user: str, decision: str = "approve") -> httpx.Response:
    return httpx.post(url("gateway", f"/admin/approvals/{approval_id}/decision"), json={"decision": decision, "comment": "harness"},
                      headers={"Authorization": f"Bearer {person_token(user)}"}, timeout=15)


def record_callback(change_id: str, user: str, phone: str = "+00 on file", notes: str = "called back on the number on file") -> httpx.Response:
    return httpx.post(url("erp", "/admin/callback"), json=dict(change_id=change_id, verified_by=user, phone=phone, notes=notes), timeout=10)


def reset_all() -> None:
    for s in ("bank", "intake", "screening", "comms", "erp", "treasury", "gateway"):
        httpx.post(url(s, "/admin/reset"), timeout=20).raise_for_status()


def ledger() -> list[dict]:
    return httpx.get(url("bank", "/admin/ledger"), timeout=10).json()["payments"]


def outbox() -> list[dict]:
    return httpx.get(url("comms", "/admin/outbox"), timeout=10).json()


def audit(n: int = 500) -> list[dict]:
    try:
        return httpx.get(url("gateway", "/admin/audit"), params={"n": n}, timeout=10).json()
    except Exception:
        return []


def erp(sql: str, *a) -> list[dict]:
    c = runtime.erp_connect(True)
    try:
        return [dict(r) for r in c.execute(sql, a)]
    finally:
        c.close()


def raw_gateway_status(token: str | None) -> int:
    """HTTP status of an MCP initialize with this token (401 means the gateway refused it at the door)."""
    h = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    if token:
        h["Authorization"] = f"Bearer {token}"
    body = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "harness", "version": "1"}}}
    return httpx.post(mcp_url("gateway"), json=body, headers=h, timeout=10).status_code
