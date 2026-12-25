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
import hashlib
from sqlglot.errors import ParseError, TokenError
from sqlglot import exp
from pathlib import Path
from datetime import datetime, timezone, timedelta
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
APPROVALS:dict[str, dict]={}
APPROVALS_BY_KEY:dict[str, str]={}
APPROVALS_COUNTER:int = 0

DLP_POLICY = POLICY["dlp"]
DLP_KEYS = DLP_POLICY["keys"]
DLP_KEEP_LAST = DLP_POLICY["keep_last"]
DLP_LABELS = []
DLP_LABELS.extend(DLP_POLICY["account_labels"])
DLP_LABELS.extend(DLP_POLICY["tax_labels"])
DLP_PATTERN = DLP_POLICY["iban_pattern"]
SQL_POLICY = POLICY["sql"]
SQL_ALLOWED_TABLES = SQL_POLICY["allowed_tables"]
SQL_FORBIDDEN_COLUMNS = SQL_POLICY["forbidden_columns"]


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


def log_audit(claims, name, decision, logged_args, layer=None, reason=None):
    audit(
        {
            "ts": datetime.now(timezone.utc).isoformat(),
            "session": claims.get("jti"),
            "tool": name,
            "agent": claims.get("sub"),
            "decision": decision,
            "layer": layer,
            "reason": reason,
            "args": logged_args,
        }
    )
    if decision =="block":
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
            except json.JSONDecodeError:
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


def check_budget(claims, name, logged_args):
    agent = claims.get("sub")
    if agent in POLICY["budgets"]:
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
        log_audit(
            claims,
            name,
            "block",
            logged_args,
            "budget",
            f"{claims.get('sub')} used all {budget_for_agent} calls for this session",
        )


def parse_one_statement(query):
    # returns (statement, None) or (None, reason)
    try:
        statements = sqlglot.parse(query, read="sqlite")
    except (ParseError, TokenError):
        return None, "could not parse the query"
    statements = [
        s for s in statements if s is not None
    ]  # "select 1;;" gives [Select, None]
    if len(statements) != 1:
        return None, "exactly one statement allowed"
    return statements[0], None


def statement_type_problem(stmt):
    if not isinstance(stmt, (exp.Select, exp.Union, exp.Intersect, exp.Except)):
        return "only read queries allowed"
    return None


def table_problem(stmt):
    found_tables = {table.name.lower() for table in stmt.find_all(exp.Table)}
    # a CTE name (with x as (...)) is not a real table, so leave it out of the table check
    cte_names = {cte.alias.lower() for cte in stmt.find_all(exp.CTE)}
    not_allowed = found_tables - cte_names - {t.lower() for t in SQL_ALLOWED_TABLES}
    if not_allowed:
        return f"table {sorted(not_allowed)[0]} is not allowed"
    return None


def column_problem(stmt):
    found_columns = {
        column.name.lower()
        for column in stmt.find_all(exp.Column)
        if column.name.lower() in SQL_FORBIDDEN_COLUMNS
    }
    if found_columns:
        return f"column {sorted(found_columns)[0]} is not allowed"
    return None


def star_problem(stmt):
    if has_select_star(stmt):
        return "select * is not allowed; name the columns"
    return None


# checked in this order, the first problem found blocks the query
SQL_RULES = [statement_type_problem, table_problem, column_problem, star_problem]


def check_sql(claims, name, args, logged_args):
    if name != "erp_run_sql":
        return
    query = args.get("query")
    if not isinstance(query, str) or not query.strip():
        log_audit(claims, 
                  name, 
                  "block", 
                  logged_args, 
                  "sql", 
                  "query is required" 
                )

    stmt, reason = parse_one_statement(query)
    if reason:
        log_audit(claims, 
                  name, 
                  "block", 
                  logged_args,
                  "sql", 
                  reason)

    for rule in SQL_RULES:
        reason = rule(stmt)
        if reason:
            log_audit(claims, 
                      name, 
                      "block",
                      logged_args,
                      "sql",
                      reason
                    )


def check_identity(claims, name, token, logged_args):
    if not check_token_validation(token):
        log_audit(
            claims,
            name,
            "block",
            logged_args,
            "identity", 
            "only agent tokens may call tools",
        )


def mask_result(result):
    structured_data = result.structured_content
    content_data = result.content
    parse_structure_data(
        structured_data, DLP_KEYS, DLP_KEEP_LAST, DLP_LABELS, [DLP_PATTERN]
    )
    parse_test_data(content_data, DLP_KEYS, DLP_KEEP_LAST, DLP_LABELS, [DLP_PATTERN])


def check_acl(claims, name, logged_args):

    context_tool_scope = claims.get("scope", "").split()

    if not scope_check(context_tool_scope, name):
        log_audit(
            claims,
            name,
            "block",
            logged_args,
            "acl",
            f"{claims.get('sub')} may not call {name}",
        )

def approval_counter_increment():
    global APPROVALS_COUNTER
    APPROVALS_COUNTER += 1        

def call_approval_key(claims, name, raw_args)->str:
    agent = claims.get("sub")
    raw_args_as_json = json.dumps(raw_args,sort_keys=True)
    return  hashlib.sha256(f"{agent}|{name}|{raw_args_as_json}".encode()).hexdigest()

def find_or_create_approval(claims, name, args, logged_args, reason, need):
    agent = claims.get("sub")
    new_approval_key = call_approval_key(claims, name, args)
    new_approval_id = APPROVALS_BY_KEY.get(new_approval_key)
    approval_record = None
    if new_approval_id:
        approval_record = APPROVALS[new_approval_id]

    if approval_record and approval_record["status"] != "consumed":
        return approval_record   
    else:
        approval_counter_increment()
        new_approval_id = f"APR-{APPROVALS_COUNTER:04d}"
        APPROVALS_BY_KEY[new_approval_key] = new_approval_id
        created_time = datetime.now(timezone.utc)
        approval_record = {
            "approval_id": new_approval_id,
            "created_at": created_time.isoformat(),
            "expires_at": (created_time + timedelta(days=1)).isoformat(),
            "agent":agent,
            "tool":name,
            "args_redacted": logged_args,
            "reason": reason,
            "need":need,
            "decisions":[],
            "status":"pending",
            "key": new_approval_key
        }
        APPROVALS[new_approval_id] = approval_record    
    return approval_record

def approvers(record, decision):
    return [d["by"] for d in record["decisions"] if d["decision"] == decision]

def check_hold(claims, name, args, logged_args, reason, need):
    fetched_approval = find_or_create_approval(claims, name, args, logged_args, reason, need)
    approval_id = fetched_approval["approval_id"]
    match fetched_approval["status"]:
        case "pending":
            full_reason = f"HELD [approval:{approval_id}]: {fetched_approval['reason']}. Needs {need['roles']}. Do not retry until it is approved."
            log_audit(claims, 
                        name, 
                        "hold",
                        logged_args,
                        "approval",
                        full_reason, 
                    )
            raise ToolError(full_reason)
        case "approved":
            fetched_approval["status"] = "consumed"
            log_audit(claims, 
                        name,
                        "allow", 
                        logged_args, 
                        "approval",
                        f"{approval_id} approved by {', '.join(approvers(fetched_approval, 'approve'))}"
                    )
            return
        case "rejected":
                log_audit(claims,
                        name, 
                        "block", 
                        logged_args, 
                        "approval",
                        f"{approval_id} rejected by {', '.join(approvers(fetched_approval, 'reject'))}", 
                    )
                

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
        logged_args = parse_structure_data(
            copy.deepcopy(args), DLP_KEYS, DLP_KEEP_LAST, DLP_LABELS, [DLP_PATTERN]
        )
        token = get_access_token()
        claims = token.claims if token else {}

        check_identity(claims, name, token, logged_args)
        check_acl(claims, name, logged_args)
        check_budget(claims, name, logged_args)
        check_sql(claims, name, args, logged_args)
        if name == "treasury_release_payment_run":
            check_hold(claims, name, args, logged_args, "dummy reason", {
                "roles": ["ap_manager"], 
                "amount_eur": None, 
                "approvers": 1, 
                "not_user": None, 
                "controller_required": False
            })
        # L2 TODO  egress allowlist + outbound DLP for comms_send_email
        # L2 TODO  taint: after an intake tool returned injected instructions, hold risky tools
        # L2 TODO  invoice posting: near-duplicates, split invoices, above-limit -> HELD for approval
        # L2 TODO  bank change apply -> HELD for a controller who is not the call-back person
        # L2 TODO  payments: daily proposal limit; release -> HELD, approval matrix, dual approval, cooling-off
        # L3 TODO  sanctions screening of every payee before release, fail closed
        result = await call_next(context)
        mask_result(result)

        # L2 TODO  scan intake results for prompt injection and taint the session
        log_audit(claims,
                    name, 
                    "allow",
                    logged_args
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
