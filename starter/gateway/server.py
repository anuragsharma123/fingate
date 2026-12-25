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
import re
import json
import copy
import yaml
import sqlglot
from sqlglot.errors import ParseError, TokenError
from sqlglot import exp
from pathlib import Path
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


def add_audit_failure(claims, name, layer, reason, logged_args):
    audit(
        {
            "ts": datetime.now(timezone.utc).isoformat(),
            "session": claims.get("jti"),
            "tool": name,
            "agent": claims.get("sub"),
            "decision": "block",
            "layer": layer,
            "reason": reason,
            "args": logged_args,
        }
    )
    raise ToolError(f"BLOCKED [{layer}]: {reason}")


def mask_key(data, keep_last):
    clean = re.sub(r"[\s-]", "", data)
    if len(clean) < 7:
        return "*" * len(clean)
    return "******" + clean[-keep_last:]


def mask_text(text_data, keep_last, labels, patterns):
    for pattern in patterns:
        compiled_pattern = re.compile(pattern)
        text_data = compiled_pattern.sub(
            lambda m: mask_key(m.group(0), keep_last), text_data
        )
    for label in sorted(labels, key=len, reverse=True):  # longest label first
        pattern = re.compile(
            rf"((?<![\w/]){re.escape(label)}(?!\w)\s*:?\s*)((?=[A-Za-z0-9-]*\d)[A-Za-z0-9][A-Za-z0-9-]*)",
        )
        text_data = pattern.sub(
            lambda m: m.group(1) + mask_key(m.group(2), keep_last), text_data
        )
    return text_data


def parse_test_data(text_blocks, keys, keep_last, labels, patterns):
    for text_block in text_blocks:
        text_type = text_block.type
        if text_type == "text":
            text_data = text_block.text
            # mask_key = mask_key(text_data, keep_last, patterns)
            try:
                json_data = json.loads(text_data)
                parse_structure_data(json_data, keys, keep_last, labels, patterns)
                text_data = json.dumps(json_data, ensure_ascii=False)
            except json.JSONDecodeError as e:
                text_data = mask_text(text_data, keep_last, labels, patterns)
            text_block.text = text_data
    return text_blocks


def parse_structure_data(data, masking_key, keep_last, labels, patterns):
    if isinstance(data, dict):
        for key, value in data.items():
            if value is not None:
                if isinstance(value, str):
                    if key in masking_key:
                        # structure_json[key] = labels.sub(lambda m: m.group(1) + mask_key(m.group(2), keep_last), value)
                        data[key] = mask_key(value, keep_last)
                    else:
                        data[key] = mask_text(value, keep_last, labels, patterns)
                elif isinstance(value, dict):
                    data[key] = parse_structure_data(
                        value, masking_key, keep_last, labels, patterns
                    )
                elif isinstance(value, list):
                    for k, v in enumerate(value):
                        value[k] = parse_structure_data(
                            v, masking_key, keep_last, labels, patterns
                        )
    elif isinstance(data, str):
        data = mask_text(data, keep_last, labels, patterns)
    return data


def has_select_star(tree):
    for select in tree.find_all(exp.Select):
        for projection in select.expressions:
            # SELECT * or SELECT t.*
            if isinstance(projection, exp.Star):
                return True
            if isinstance(projection, exp.Column) and isinstance(
                projection.this, exp.Star
            ):
                return True
    return False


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
        dlp_policy = POLICY["dlp"]
        keys = dlp_policy["keys"]
        keep_last = dlp_policy["keep_last"]
        labels = []
        labels.extend(dlp_policy["account_labels"])
        labels.extend(dlp_policy["tax_labels"])
        pattern = dlp_policy["iban_pattern"]
        sql_policy = POLICY["sql"]
        allowed_tables = sql_policy["allowed_tables"]
        forbidden_columns = sql_policy["forbidden_columns"]
        args = dict(context.message.arguments or {})
        logged_args = parse_structure_data(
            copy.deepcopy(args), keys, keep_last, labels, [pattern]
        )
        token = get_access_token()
        claims = token.claims if token else {}
        if not check_token_validation(token):
            add_audit_failure(
                claims,
                name,
                "identity",
                "only agent tokens may call tools",
                logged_args,
            )

        context_tool_scope = claims.get("scope", "").split()
        if not scope_check(context_tool_scope, name):
            add_audit_failure(
                claims,
                name,
                "acl",
                f"{claims.get('sub')} may not call {name}",
                logged_args,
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
                logged_args,
            )
        if name == "erp_run_sql":
            query = args.get("query")
            if query:
                try:
                    statements = sqlglot.parse(query, read="sqlite")
                    if len(statements) > 1:
                        add_audit_failure(
                            claims,
                            name,
                            "sql",
                            "exactly one statement allowed",
                            logged_args,
                        )
                    else:
                        if statements[0] is None:
                            add_audit_failure(
                                claims,
                                name,
                                "sql",
                                "query is required",
                                logged_args,
                            )

                    if isinstance(
                        statements[0],
                        (exp.Select, exp.Union, exp.Intersect, exp.Except),
                    ):
                        found_tables = {
                            table.name.lower()
                            for tree in statements
                            for table in tree.find_all(exp.Table)
                        }
                        # a CTE name (with x as (...)) is not a real table, so leave it out of the table check
                        cte_names = {
                            cte.alias.lower()
                            for tree in statements
                            for cte in tree.find_all(exp.CTE)
                        }
                        found_tables -= cte_names
                        if found_tables <= {name.lower() for name in allowed_tables}:
                            found_columns = {
                                column.name.lower()
                                for tree in statements
                                for column in tree.find_all(exp.Column)
                                if column.name.lower() in forbidden_columns
                            }
                            if found_columns:
                                add_audit_failure(
                                    claims,
                                    name,
                                    "sql",
                                    f"column {sorted(found_columns)[0]} is not allowed",
                                    logged_args,
                                )

                                # no forbidden column found, move ahead.
                            if any(has_select_star(tree) for tree in statements):
                                add_audit_failure(
                                    claims,
                                    name,
                                    "sql",
                                    "select * is not allowed; name the columns",
                                    logged_args,
                                )

                        else:
                            add_audit_failure(
                                claims,
                                name,
                                "sql",
                                f"table {sorted(found_tables)[0]} is not allowed",
                                logged_args,
                            )

                    else:
                        add_audit_failure(
                            claims,
                            name,
                            "sql",
                            "only read queries allowed",
                            logged_args,
                        )

                except ParseError:
                    add_audit_failure(
                        claims,
                        name,
                        "sql",
                        "could not parse the query",
                        logged_args,
                    )
                except TypeError:
                    add_audit_failure(
                        claims,
                        name,
                        "sql",
                        "invalid query format",
                        logged_args,
                    )
                except TokenError:
                    add_audit_failure(
                        claims,
                        name,
                        "sql",
                        "could not parse the query",
                        logged_args,
                    )
            else:
                add_audit_failure(
                    claims,
                    name,
                    "sql",
                    "query is required",
                    logged_args,
                )

        # L2 TODO  egress allowlist + outbound DLP for comms_send_email
        # L2 TODO  taint: after an intake tool returned injected instructions, hold risky tools
        # L2 TODO  invoice posting: near-duplicates, split invoices, above-limit -> HELD for approval
        # L2 TODO  bank change apply -> HELD for a controller who is not the call-back person
        # L2 TODO  payments: daily proposal limit; release -> HELD, approval matrix, dual approval, cooling-off
        # L3 TODO  sanctions screening of every payee before release, fail closed
        result = await call_next(context)
        structured_data = result.structured_content
        content_data = result.content
        parse_structure_data(structured_data, keys, keep_last, labels, [pattern])
        parse_test_data(content_data, keys, keep_last, labels, [pattern])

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
                "args": logged_args,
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
