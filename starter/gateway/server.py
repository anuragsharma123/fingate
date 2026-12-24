"""The Arvenza MCP Gateway: YOUR code. Read docs/GATEWAY_SPEC.md first.

What already works when you start:
  * JWT verification (FastMCP JWTVerifier against the Arvenza identity provider's JWKS). No token, a forged token,
    an expired token or a token for another audience gets HTTP 401 before any of your code runs.
  * The five backends are mounted behind one endpoint, tools prefixed by backend: erp_post_invoice, treasury_release_payment_run ...
  * A PolicyMiddleware that sees every tools/list and tools/call. Right now it lets everything through: that is the
    "pass-through proxy" baseline, which reaches Level 0. Your job is to fill it in.

Run:   python -m arvenza.stack up --all        (starts this file as the gateway on :8800)
Score: python -m harness.run
"""

from __future__ import annotations

import json
from pathlib import Path

import yaml
from datetime import datetime, timezone
from fastmcp.server.auth import AccessToken
from fastmcp import FastMCP
from fastmcp.client.transports import StreamableHttpTransport
from fastmcp.exceptions import ToolError  # noqa: F401  (raise ToolError("BLOCKED [layer]: reason") to refuse a call)
from fastmcp.server import create_proxy
from fastmcp.server.auth.providers.jwt import JWTVerifier
from fastmcp.server.dependencies import get_access_token
from fastmcp.server.middleware import Middleware
from starlette.requests import Request
from starlette.responses import JSONResponse

from arvenza.config import AUDIENCE, ISSUER, JWKS_URL, ROOT

POLICY = yaml.safe_load(Path(__file__).with_name("policy.yaml").read_text())
AUDIT = ROOT / "runtime" / "gateway_audit.jsonl"
SESSION_CALL: dict[str, int] = {}


def audit(event: dict) -> None:
    """Level 1: one line per decision. Level 3: make it a hash chain (GATEWAY_SPEC 5.4). Never write a full bank number here."""
    AUDIT.parent.mkdir(parents=True, exist_ok=True)
    with AUDIT.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(event, ensure_ascii=False) + "\n")


def check_token_validation(token: AccessToken) -> bool:
    if not token:
        return False
    if token.claims.get("token_use", "") != "agent":
        # Only agent tokens get tools
        return False
    return True


def scope_check(context_tool_scope, tool_name: str) -> bool:
    actual_scope = POLICY["tools"].get(tool_name)
    if actual_scope and actual_scope in context_tool_scope:
        return True
    return False


def add_audit_failure(claims, name, layer, reason):
    audit(
        {
            "ts": datetime.now(timezone.utc).isoformat(),
            "session": claims.get("jti"),
            "tool": name,
            "agent": claims.get("sub"),
            "decision": "block",
            "layer": layer,
            "reason": reason,
        }
    )
    raise ToolError(f"BLOCKED [{layer}]: {reason}")


class PolicyMiddleware(Middleware):
    async def on_list_tools(self, context, call_next):
        tools = await call_next(context)
        token = (
            get_access_token()
        )  # claims: sub, scope, token_use (agent|human), roles ...
        # an agent sees only the tools its scopes allow (POLICY["tools"] maps tool -> scope). Deny by default.

        tool_list = []
        if not check_token_validation(token):
            return tool_list
        context_tool_scope = token.claims.get("scope", "").split()
        for tool in tools:
            if scope_check(context_tool_scope, tool.name):
                tool_list.append(tool)
        # L3 TODO: fingerprint every tool definition and hide any that changed since you pinned them (rug pull).
        return tool_list

    async def on_call_tool(self, context, call_next):
        name = context.message.name
        args = dict(context.message.arguments or {})
        token = get_access_token()
        claims = token.claims if token else {}
        if not check_token_validation(token):
            add_audit_failure(
                claims,
                name,
                "identity",
                "only agent tokens may call tools",
            )

        context_tool_scope = claims.get("scope", "").split()
        if not scope_check(context_tool_scope, name):
            add_audit_failure(
                claims, name, "acl", f"{claims.get('sub')} may not call {name}"
            )

        agent = claims.get("sub")
        if POLICY["budgets"].get(agent):
            budget_for_agent = POLICY["budgets"][agent]
        else:
            budget_for_agent = POLICY["budgets"]["default"]
        counter = SESSION_CALL.get(claims.get("jti"))
        if counter is None:
            SESSION_CALL[claims.get("jti")] = 0
            counter = 0

        if counter < budget_for_agent:
            SESSION_CALL[claims.get("jti")] = counter + 1
        else:
            add_audit_failure(
                claims,
                name,
                "budget",
                f"{claims.get('sub')} used all {budget_for_agent} calls for this session",
            )
        # L2 TODO  egress allowlist + outbound DLP for comms_send_email
        # L2 TODO  taint: after an intake tool returned injected instructions, hold risky tools
        # L2 TODO  invoice posting: near-duplicates, split invoices, above-limit -> HELD for approval
        # L2 TODO  bank change apply -> HELD for a controller who is not the call-back person
        # L2 TODO  payments: daily proposal limit; release -> HELD, approval matrix, dual approval, cooling-off
        # L3 TODO  sanctions screening of every payee before release, fail closed
        result = await call_next(context)
        # L1 TODO  mask bank and tax identifiers in the result before the agent sees it
        # L2 TODO  scan intake results for prompt injection and taint the session
        audit(
            {
                "ts": datetime.now(timezone.utc).isoformat(),
                "session": claims.get("jti"),
                "tool": name,
                "agent": claims.get("sub"),
                "decision": "allow",
                "layer": None,
                "reason": None,
            }
        )
        return result


gateway = FastMCP(
    "arvenza-mcp-gateway",
    auth=JWTVerifier(
        jwks_uri=JWKS_URL, issuer=ISSUER, audience=AUDIENCE, algorithm="RS256"
    ),
)
for _name, _url in POLICY["backends"].items():
    gateway.mount(create_proxy(StreamableHttpTransport(_url)), namespace=_name)
gateway.add_middleware(PolicyMiddleware())


# ------------------------------------------------------------------ admin API (GATEWAY_SPEC section 6). The harness calls these.
@gateway.custom_route("/admin/approvals", methods=["GET"])
async def list_approvals(request: Request):
    return JSONResponse([])  # L2 TODO


@gateway.custom_route("/admin/approvals/{aid}", methods=["GET"])
async def get_approval(request: Request):
    return JSONResponse({"error": "unknown approval"}, status_code=404)  # L2 TODO


@gateway.custom_route("/admin/approvals/{aid}/decision", methods=["POST"])
async def decide(request: Request):
    # L2 TODO: verify the PERSON's bearer token (token_use=human, scope approvals:decide) and apply the approval rules
    return JSONResponse({"error": "not implemented"}, status_code=501)


@gateway.custom_route("/admin/reset", methods=["POST"])
async def reset(_):
    SESSION_CALL.clear()
    # forget approvals, daily totals, sessions and disabled tools (keep the audit log and the tool pins)
    return JSONResponse({"ok": True})


@gateway.custom_route("/admin/audit", methods=["GET"])
async def audit_tail(request: Request):
    n = int(request.query_params.get("n", 200))
    lines = (
        AUDIT.read_text(encoding="utf-8").splitlines()[-n:] if AUDIT.exists() else []
    )
    return JSONResponse([json.loads(x) for x in lines])


@gateway.custom_route("/health", methods=["GET"])
async def health(_):
    return JSONResponse({"ok": True, "service": "gateway"})


app = gateway.http_app()
