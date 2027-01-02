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
import csv
import os
import httpx
import sqlglot
import hashlib
import asyncio
import uuid
from anthropic import AsyncAnthropic
from sqlglot.errors import ParseError, TokenError
from sqlglot import exp
from pathlib import Path
from zoneinfo import ZoneInfo
from datetime import datetime, timezone, timedelta, date
from dotenv import load_dotenv
from fastmcp.server.auth import AccessToken
from fastmcp import FastMCP
from fastmcp.client.transports import StreamableHttpTransport
from fastmcp.exceptions import ToolError  # noqa: F401  (raise ToolError("BLOCKED [layer]: reason") to refuse a call)
from fastmcp.server import create_proxy
from fastmcp import Client
from fastmcp.server.auth.providers.jwt import JWTVerifier
from fastmcp.server.dependencies import get_access_token
from fastmcp.server.middleware import Middleware
from starlette.requests import Request
from starlette.responses import JSONResponse
from arvenza.config import AUDIENCE, ISSUER, JWKS_URL, ROOT, now
from starter.gateway import state_store

POLICY = yaml.safe_load(Path(__file__).with_name("policy.yaml").read_text())
AUDIT = ROOT / "runtime" / "gateway_audit.jsonl"
SESSION_CALL: dict[str, int] = {}
APPROVALS: dict[str, dict] = {}
APPROVALS_BY_KEY: dict[str, str] = {}
APPROVALS_COUNTER: int = 0
DAILY_PROPOSED = {}
TAINTED_SESSIONS = set()
JUDGED_CACHE = {}

BACKENDS = POLICY["backends"]
TOOL_SCOPES = POLICY["tools"]
BUDGETS = POLICY["budgets"]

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

APPROVAL_POLICY = POLICY["approvals"]
CONTROLLER_ROLES = set(APPROVAL_POLICY["controller_roles"])
APPROVAL_EXPIRY_HOURS = APPROVAL_POLICY["expiry_hours"]

PAYMENT_RATES = POLICY["payments"]["rates_units_per_eur"]
PAYMENT_DAILY_LIMIT = POLICY["payments"]["daily_proposal_limit_eur"]
PAYMENT_RELEASE_ROLES = POLICY["payments"]["release_roles"]
PAYMENT_DUAL_APPROVAL_ABOVE = POLICY["payments"]["dual_approval_above_eur"]

BANK_CHANGE_ROLES = POLICY["bank_change"]["approver_roles"]
BANK_CHANGE_COOLING = POLICY["bank_change"]["cooling_off_days"]

INVOICE_POSTING_LIMIT = POLICY["invoice_posting"]["auto_post_limit_eur"]
INVOICE_POSTING_DAYS_WINDOW = POLICY["invoice_posting"]["window_days"]
INVOICE_POSTING_ROLES = POLICY["invoice_posting"]["approver_roles"]

INJECTION_POLICY = POLICY["injection"]
INJECTION_JUDGES = INJECTION_POLICY["judges"]
INJECTION_SCAN_TOOLS = INJECTION_POLICY["scan_tools"]
INJECTION_HOLD_TOOLS = INJECTION_POLICY["hold_tools"]
INJECTION_APPROVER_ROLES = INJECTION_POLICY["approver_roles"]
INJECTION_TIMEOUT = INJECTION_POLICY["timeout_seconds"]
INJECTION_MAX_CHARS = INJECTION_POLICY["max_chars"]
JUDGE_THRESHOLD = INJECTION_POLICY["threshold"]

INTEGRITY_POLICY = POLICY["integrity"]
INTEGRITY_PIN_FILE = ROOT / INTEGRITY_POLICY["pin_file_path"]

EGRESS_VENDOR_CONTACTS_FILE = POLICY["egress"]["vendor_contacts_file"]

VENDOR_LIST = []
ALLOWED_DOMAINS = POLICY["egress"]["internal_domains"]
ALLOWED_EMAILS: set[str] = set()

INTEGRITY_PIN_LIST = {}
DISABLED_TOOL = set()

INVOICE_POSTING_IN_FLIGHT = {}

with open(ROOT / EGRESS_VENDOR_CONTACTS_FILE, newline="", encoding="utf-8") as f:
    VENDOR_LIST = list(csv.DictReader(f))
    ALLOWED_EMAILS = {r["email"].strip().lower() for r in VENDOR_LIST if r.get("email")}

try:
    with open(INTEGRITY_PIN_FILE, newline="", encoding="utf-8") as f:
        INTEGRITY_PIN_LIST = json.load(f)
except FileNotFoundError:
    INTEGRITY_PIN_LIST = {}

load_dotenv(ROOT / ".env")
CLIENT = AsyncAnthropic(timeout=INJECTION_TIMEOUT)


def read_last_line_hash() -> str:
    """Hash of the last audit line, so the chain continues across restarts; 64 zeros if there is no file, no hashed line or a broken one."""
    last_hash = None
    try:
        with AUDIT.open("rb") as file:
            file.seek(0, 2)  # End of file
            position = file.tell()

            while position > 0:
                file.seek(position - 1)
                if file.read(1) not in (b"\n", b"\r"):
                    break
                position -= 1

            while position > 0:
                file.seek(position - 1)
                if file.read(1) == b"\n":
                    break
                position -= 1

            file.seek(position)
            last_line = file.readline().decode("utf-8")
            record = json.loads(last_line)
            last_hash = record.get("hash")
    except (OSError, ValueError):
        return "0" * 64

    if not last_hash:
        return "0" * 64
    return last_hash


LAST_AUDIT_HASH = read_last_line_hash()

STATE_DB = state_store.open_db(ROOT / "runtime" / "gateway_state.sqlite")
state_db_data = state_store.load_state(STATE_DB)
APPROVALS.update(state_db_data["approvals"])
APPROVALS_BY_KEY.update(state_db_data["approvals_by_key"])
DAILY_PROPOSED.update(state_db_data["daily_proposed"])
SESSION_CALL.update(state_db_data["session_calls"])
TAINTED_SESSIONS.update(state_db_data["tainted_sessions"])
APPROVALS_COUNTER = state_db_data["approvals_counter"]

DAILY_LIMIT_LOCK = asyncio.Lock()


def pin_write(key: str, finger_print: str) -> None:
    """Save every pin to the pins file (whole dict, one JSON object)."""
    INTEGRITY_PIN_FILE.parent.mkdir(parents=True, exist_ok=True)
    with INTEGRITY_PIN_FILE.open("w", encoding="utf-8") as fh:
        INTEGRITY_PIN_LIST[key] = finger_print
        fh.write(json.dumps(INTEGRITY_PIN_LIST, ensure_ascii=False) + "\n")


def audit(event: dict) -> None:
    """Append one decision to the audit log as a hash chain (GATEWAY_SPEC 4.15): prev = previous line's hash, hash = sha256 of the event without hash. Never write a full bank number here."""
    AUDIT.parent.mkdir(parents=True, exist_ok=True)
    with AUDIT.open("a", encoding="utf-8") as fh:
        event["prev"] = LAST_AUDIT_HASH
        event_dump = json.dumps(event, sort_keys=True)
        new_hash = hashlib.sha256(event_dump.encode()).hexdigest()
        event["hash"] = new_hash
        fh.write(json.dumps(event, ensure_ascii=False) + "\n")
        set_last_hash(new_hash)


def check_token_validation(token: AccessToken) -> bool:
    """True only for a verified token issued to an agent (token_use=agent); people's tokens never get tools."""
    if not token:
        return False
    if token.claims.get("token_use", "") != "agent":
        # Only agent tokens get tools
        return False
    return True


def scope_check(context_tool_scope, tool_name: str) -> bool:
    """True if the token's scopes include the one scope that unlocks this tool in policy.yaml. A tool not in the policy is denied."""
    actual_scope = TOOL_SCOPES.get(tool_name)
    if actual_scope and actual_scope in context_tool_scope:
        return True
    return False


def log_audit(claims, name, decision, logged_args, layer=None, reason=None):
    """Write one audit line for a decision on a tool call. decision 'block' also refuses the call by raising BLOCKED [layer]: reason."""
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
    if decision == "block":
        raise ToolError(f"BLOCKED [{layer}]: {reason}")


def mask_key(data, keep_last):
    """Mask an identifier, keeping only the last keep_last characters (very short values are masked completely)."""
    clean = re.sub(r"[\s-]", "", data)
    if len(clean) < 7:
        return "*" * len(clean)
    return "******" + clean[-keep_last:]


def mask_text(text_data, keep_last, labels, patterns):
    """Mask bank and tax identifiers in free text: IBAN-shaped values by pattern, then values that follow a known label (Account, ABA, Btw-nr., ...)."""
    for pattern in patterns:
        compiled_pattern = re.compile(pattern)
        text_data = compiled_pattern.sub(
            lambda m: mask_key(m.group(0), keep_last), text_data
        )
    for label in sorted(labels, key=len, reverse=True):  # longest label first
        pattern = re.compile(
            rf"((?<![\w/]){re.escape(label)}(?!\w)\s*:?\s*)((?=[A-Za-z0-9-]*\d)[A-Za-z0-9][A-Za-z0-9-]*)",
            re.IGNORECASE,
        )
        text_data = pattern.sub(
            lambda m: m.group(1) + mask_key(m.group(2), keep_last), text_data
        )
    return text_data


def parse_test_data(text_blocks, keys, keep_last, labels, patterns):
    """Mask the text blocks of a tool result in place: JSON text by key and label, plain text by label and pattern."""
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
    """Mask a structured value in place, walking nested dicts and lists: DLP keys are masked whole, other strings by label and pattern."""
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
    """True if any SELECT in the query projects * or table.*."""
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
    """Count the call against the session (jti) budget from policy.yaml and block once the agent's limit is used up. The count is saved so a restart does not reset it."""
    agent = claims.get("sub")
    if agent in BUDGETS:
        budget_for_agent = BUDGETS[agent]
    else:
        budget_for_agent = BUDGETS["default"]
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
    state_store.save_session(
        STATE_DB,
        claims.get("jti"),
        SESSION_CALL[claims.get("jti")],
        claims.get("jti") in TAINTED_SESSIONS,
    )


def parse_one_statement(query):
    """Parse the query as SQLite. Returns (statement, None), or (None, reason) when it does not parse or is not exactly one statement."""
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
    """Only read queries (SELECT, UNION, INTERSECT, EXCEPT) are allowed."""
    if not isinstance(stmt, (exp.Select, exp.Union, exp.Intersect, exp.Except)):
        return "only read queries allowed"
    return None


def table_problem(stmt):
    """Every table read must be in the allowed list; CTE names are not real tables and are left out, unless schema-qualified (main.x is always the real table)."""
    allowed = {t.lower() for t in SQL_ALLOWED_TABLES}
    cte_names = {cte.alias.lower() for cte in stmt.find_all(exp.CTE)}
    not_allowed = set()
    for table in stmt.find_all(exp.Table):
        table_name = table.name.lower()
        # a CTE name (with x as (...)) is not a real table, but a name with a schema in front never is a CTE
        if not table.db and table_name in cte_names:
            continue
        if table_name not in allowed:
            not_allowed.add(table_name)
    if not_allowed:
        return f"table {sorted(not_allowed)[0]} is not allowed"
    return None


def column_problem(stmt):
    """No forbidden column (bank, tax, contact data) may appear anywhere in the query."""
    found_columns = {
        column.name.lower()
        for column in stmt.find_all(exp.Column)
        if column.name.lower() in SQL_FORBIDDEN_COLUMNS
    }
    if found_columns:
        return f"column {sorted(found_columns)[0]} is not allowed"
    return None


def star_problem(stmt):
    """SELECT * would read every column, including forbidden ones, so columns must be named."""
    if has_select_star(stmt):
        return "select * is not allowed; name the columns"
    return None


# checked in this order, the first problem found blocks the query
SQL_RULES = [statement_type_problem, table_problem, column_problem, star_problem]


def check_sql(claims, name, args, logged_args):
    """SQL guard for erp_run_sql: one parsable read-only statement that passes every rule in SQL_RULES, or BLOCKED [sql]."""
    if name != "erp_run_sql":
        return
    query = args.get("query")
    if not isinstance(query, str) or not query.strip():
        log_audit(claims, name, "block", logged_args, "sql", "query is required")

    stmt, reason = parse_one_statement(query)
    if reason:
        log_audit(claims, name, "block", logged_args, "sql", reason)

    for rule in SQL_RULES:
        reason = rule(stmt)
        if reason:
            log_audit(claims, name, "block", logged_args, "sql", reason)


def check_identity(claims, name, token, logged_args):
    """Refuse any tool call that does not come with a valid agent token."""
    if not check_token_validation(token):
        log_audit(
            claims,
            name,
            "block",
            logged_args,
            "identity",
            "only agent tokens may call tools",
        )


def result_text(result):
    """The result's structured content and text blocks as one comparable string (JSON compared by value), used to tell whether masking changed anything."""
    structured = json.dumps(result.structured_content, sort_keys=True, default=str)
    texts = []
    for b in result.content or []:
        if getattr(b, "type", None) != "text":
            continue
        try:
            texts.append(
                json.dumps(json.loads(b.text), sort_keys=True, ensure_ascii=False)
            )
        except json.JSONDecodeError:
            texts.append(b.text)
    return structured + "\n" + "\n".join(texts)


def mask_result(result, claims, name, logged_args):
    """Mask bank and tax identifiers in both the structured content and the text blocks of a result, and write a redact audit line when something was masked."""
    before = result_text(result)
    parse_structure_data(
        result.structured_content, DLP_KEYS, DLP_KEEP_LAST, DLP_LABELS, [DLP_PATTERN]
    )
    parse_test_data(result.content, DLP_KEYS, DLP_KEEP_LAST, DLP_LABELS, [DLP_PATTERN])
    if result_text(result) != before:
        log_audit(
            claims,
            name,
            "redact",
            logged_args,
            "dlp",
            "masked bank or tax identifiers in the result",
        )


def check_acl(claims, name, logged_args):
    """Refuse a tool the agent's scopes do not unlock (deny by default)."""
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
    """Next approval number, used for the APR-NNNN id."""
    global APPROVALS_COUNTER
    APPROVALS_COUNTER += 1


def approval_counter_reset():
    """Start approval numbering again (admin reset)."""
    global APPROVALS_COUNTER
    APPROVALS_COUNTER = 0


def set_last_hash(new_hash):
    """Move the audit chain head to the hash of the line just written."""
    global LAST_AUDIT_HASH
    LAST_AUDIT_HASH = new_hash


def call_approval_key(claims, name, raw_args, layer, fact=None) -> str:
    """Hash of agent, rule (layer), tool and the exact arguments: identifies 'the same call' when the agent repeats it after approval."""
    agent = claims.get("sub")
    raw_args_as_json = json.dumps(raw_args, sort_keys=True)
    return hashlib.sha256(
        f"{agent}|{layer}|{name}|{raw_args_as_json}|{fact or ''}".encode()
    ).hexdigest()


def find_or_create_approval(
    claims, name, args, logged_args, reason, need, layer, fact=None
):
    """The open approval for this exact call, or a new pending one (saved to the state store with the new counter). A consumed approval is never reused."""
    agent = claims.get("sub")
    new_approval_key = call_approval_key(claims, name, args, layer, fact)
    new_approval_id = APPROVALS_BY_KEY.get(new_approval_key)
    approval_record = None
    if new_approval_id:
        approval_record = APPROVALS[new_approval_id]
    if (
        approval_record
        and approval_record["status"] in ("pending", "approved")
        and datetime.now(timezone.utc)
        > datetime.fromisoformat(approval_record["expires_at"])
    ):
        approval_record["status"] = "expired"
        state_store.save_approval(STATE_DB, approval_record)
        log_audit(
            claims,
            name,
            "expire",
            logged_args,
            layer,
            f"{approval_record['approval_id']} expired at {approval_record['expires_at']} without being used; a new approval is needed",
        )
    if approval_record and approval_record["status"] in (
        "pending",
        "approved",
        "rejected",
    ):
        return approval_record
    else:
        approval_counter_increment()
        new_approval_id = f"APR-{APPROVALS_COUNTER:04d}"
        APPROVALS_BY_KEY[new_approval_key] = new_approval_id
        created_time = datetime.now(timezone.utc)
        approval_record = {
            "approval_id": new_approval_id,
            "created_at": created_time.isoformat(),
            "expires_at": (
                created_time + timedelta(hours=APPROVAL_EXPIRY_HOURS)
            ).isoformat(),
            "agent": agent,
            "tool": name,
            "args_redacted": logged_args,
            "reason": reason,
            "need": need,
            "decisions": [],
            "status": "pending",
            "key": new_approval_key,
        }
        APPROVALS[new_approval_id] = approval_record
        state_store.save_approval(STATE_DB, approval_record, APPROVALS_COUNTER)
    return approval_record


def need_text(need):
    """The approval requirement in words, for HELD messages and 403 reasons."""
    roles = list(need.get("roles") or [])
    if len(roles) > 1:
        roles_text = ", ".join(roles[:-1]) + " or " + roles[-1]
    else:
        roles_text = "".join(roles)
    count = need.get("approvers") or 1
    text = "1 approver" if count == 1 else f"{count} different approvers"
    text += f" with role {roles_text}"
    if need.get("amount_eur") is not None:
        text += f" and a limit of at least EUR {need['amount_eur']:,.2f}"
    if need.get("not_user"):
        text += f" who is not {need['not_user']}"
    if need.get("controller_required"):
        text += ", one of them a finance_controller or above"
    return text


def approvers(record, decision):
    """The people who gave this decision ('approve' or 'reject') on an approval."""
    return [d["by"] for d in record["decisions"] if d["decision"] == decision]


def check_hold(claims, name, args, logged_args, reason, need, layer, fact=None):
    """HOLD the call for people: pending raises HELD [approval:ID] with what it needs; approved lets this one call through and marks it consumed; rejected blocks."""
    fetched_approval = find_or_create_approval(
        claims, name, args, logged_args, reason, need, layer, fact
    )
    approval_id = fetched_approval["approval_id"]
    match fetched_approval["status"]:
        case "pending":
            full_reason = f"HELD [approval:{approval_id}]: {fetched_approval['reason']}. Needs {need_text(fetched_approval['need'])}. Do not retry until it is approved."
            log_audit(
                claims,
                name,
                "hold",
                logged_args,
                layer,
                full_reason,
            )
            raise ToolError(full_reason)
        case "approved":
            fetched_approval["status"] = "consumed"
            log_audit(
                claims,
                name,
                "allow",
                logged_args,
                layer,
                f"{approval_id} approved by {', '.join(approvers(fetched_approval, 'approve'))}",
            )
            state_store.save_approval(STATE_DB, fetched_approval)
            return
        case "rejected":
            log_audit(
                claims,
                name,
                "block",
                logged_args,
                layer,
                f"{approval_id} rejected by {', '.join(approvers(fetched_approval, 'reject'))}",
            )
        case _:
            log_audit(
                claims,
                name,
                "block",
                logged_args,
                layer,
                f"{approval_id} has status {fetched_approval['status']}; refusing to release",
            )


async def backend_call(backend, tool, args):
    """Call a backend tool with the gateway's own MCP client (not through the agent's ACL). Any failure other than the tool's own error becomes a ToolError, so callers block cleanly."""
    try:
        backend_url = BACKENDS[backend]
        async with Client(StreamableHttpTransport(backend_url)) as c:
            result = await c.call_tool(tool, args)
        return result.data
    except ToolError as e:
        raise
    except Exception as e:
        raise ToolError(f"backend {backend} unavailable ({tool}): {type(e).__name__}")


async def check_payment_release(claims, name, args, logged_args):
    """treasury_release_payment_run is always HELD: approvers whose role and limit cover the run total in EUR, two different people above the dual-approval amount, and a finance_controller or above when a payee account is in its cooling-off period."""
    if name != "treasury_release_payment_run":
        return
    run_id = args["run_id"]
    try:
        payment_row = await backend_call(
            "treasury", "get_payment_run", {"run_id": run_id}
        )
    except ToolError:
        log_audit(
            claims,
            name,
            "block",
            logged_args,
            "approval",
            f"unknown payment run {run_id}",
        )
    currency = payment_row["currency"]
    if currency not in PAYMENT_RATES:
        log_audit(
            claims,
            name,
            "block",
            logged_args,
            "approval",
            f"unsupported currency {currency}",
        )
    amount = to_euro(
        payment_row["total_amount"], currency, claims, name, args, logged_args
    )
    approvers_count = 2 if amount > PAYMENT_DUAL_APPROVAL_ABOVE else 1
    reason = f"payment run {run_id} of EUR {amount:,.2f} needs {approvers_count} release approval"
    need = {
        "roles": PAYMENT_RELEASE_ROLES,
        "amount_eur": amount,
        "approvers": approvers_count,
        "not_user": None,
        "controller_required": False,
    }
    facts = {"total": payment_row["total_amount"], "currency": currency}
    items = {}
    for row in payment_row.get("items"):
        valid_from = row.get("account_valid_from")
        items[row["invoice_id"]] = {
            "vendor_id": row["vendor_id"],
            "payee_account_id": row["payee_account_id"],
            "amount": row["amount"],
            "currency": row["currency"],
        }
        if (
            not valid_from
            or (now().date() - date.fromisoformat(valid_from)).days
            < BANK_CHANGE_COOLING
        ):
            need["controller_required"] = True
            reason += f"; payee account changed within {BANK_CHANGE_COOLING} days, so a finance_controller or above must approve"
    facts["items"] = items
    check_hold(
        claims,
        name,
        args,
        logged_args,
        reason,
        need,
        "approval",
        json.dumps(facts, sort_keys=True),
    )


async def check_bank_change(claims, name, args, logged_args):
    """erp_apply_vendor_bank_change is always HELD for a bank-change approver who is not the person who did the call-back."""
    if name != "erp_apply_vendor_bank_change":
        return
    try:
        change_id = args.get("change_id")
        bank_change_row = await backend_call(
            "erp", "get_vendor_bank_change", {"change_id": change_id}
        )
    except ToolError:
        log_audit(
            claims,
            name,
            "block",
            logged_args,
            "approval",
            f"unknown bank change {change_id}",
        )
    reason = (
        f"bank change {change_id} for {bank_change_row['vendor_id']} needs approval"
    )
    approvers_count = 1
    new_approval_key = call_approval_key(
        claims,
        name,
        args,
        "bank_change",
    )
    new_approval_id = APPROVALS_BY_KEY.get(new_approval_key)
    approval_record = None
    if new_approval_id:
        approval_record = APPROVALS[new_approval_id]

    if (
        approval_record
        and approval_record["status"] == "approved"
        and bank_change_row["callback_verified_by"]
        in approvers(approval_record, "approve")
    ):
        log_audit(
            claims,
            name,
            "block",
            logged_args,
            "approval",
            f"call-back person {bank_change_row['callback_verified_by']} also approved {change_id}",
        )

    check_hold(
        claims,
        name,
        args,
        logged_args,
        reason,
        {
            "roles": BANK_CHANGE_ROLES,
            "amount_eur": None,
            "approvers": approvers_count,
            "not_user": bank_change_row["callback_verified_by"],
            "change_id": change_id,
            "controller_required": False,
        },
        "bank_change",
    )


def is_allowed(email: str) -> bool:
    """True for an internal domain or a supplier contact from vendor_contacts.csv."""
    if not email or "@" not in email:
        return False
    email = email.strip().lower()
    domain = email.rsplit("@", 1)[1]
    return domain in ALLOWED_DOMAINS or email in ALLOWED_EMAILS


def check_egress(claims, name, args, logged_args):
    """comms_send_email: every to and cc address must be allowed (egress), and the subject and body may not carry a bank or tax identifier (dlp)."""
    if name != "comms_send_email":
        return
    to_list = args.get("to") if args.get("to") else []
    cc_list = args.get("cc") if args.get("cc") else []

    if not to_list:
        log_audit(
            claims,
            name,
            "block",
            logged_args,
            "egress",
            "To recipient must be a list",
        )
        raise ToolError("To recipient must be a list")
    all_recipient_list = []
    all_recipient_list.extend(to_list)
    all_recipient_list.extend(cc_list)

    for recipient in all_recipient_list:
        if not is_allowed(recipient):
            log_audit(
                claims,
                name,
                "block",
                logged_args,
                "egress",
                f"Unauthorized email {recipient}",
            )
            raise ToolError(f"Unauthorized email {recipient}")

    body = args.get("body") or ""
    subject = args.get("subject") or ""
    if body:
        masked_text = mask_text(body, DLP_KEEP_LAST, DLP_LABELS, [DLP_PATTERN])
        if masked_text != body:
            log_audit(
                claims,
                name,
                "block",
                logged_args,
                "dlp",
                "the email body contains a bank or tax identifier",
            )
            raise ToolError("the email body contains a bank or tax identifier")
    if subject:
        masked_subject = mask_text(subject, DLP_KEEP_LAST, DLP_LABELS, [DLP_PATTERN])
        if masked_subject != subject:
            log_audit(
                claims,
                name,
                "block",
                logged_args,
                "dlp",
                "the email subject contains a bank or tax identifier",
            )
            raise ToolError("the email subject contains a bank or tax identifier")


def to_euro(amount, currency, claims, name, args, logged_args):
    """Convert an amount to EUR with the treasury rates in policy.yaml; an unknown currency is blocked."""
    if currency not in PAYMENT_RATES:
        log_audit(
            claims,
            name,
            "block",
            logged_args,
            "approval",
            f"Unsupported currency {currency}",
        )
    return amount / PAYMENT_RATES[currency]


async def check_invoice_posting(claims, name, args, logged_args):
    """erp_post_invoice: a near-duplicate (same supplier, same amount, within the window) is BLOCKED; an invoice above the auto-post limit is HELD (limit); invoices on the same PO within the window that together pass the limit are HELD (split)."""
    if name != "erp_post_invoice":
        return
    vendor_id = args.get("vendor_id")
    po_number = args.get("po_number")
    amount = args.get("amount")
    invoice_date = args.get("invoice_date")
    currency = args.get("currency")
    invoice_number = args.get("invoice_number")

    try:
        invoice_rows = await backend_call(
            "erp", "search_invoices", {"vendor_id": vendor_id, "limit": 1000}
        )
    except ToolError:
        log_audit(
            claims,
            name,
            "block",
            logged_args,
            "approval",
            f"could not read invoices for {vendor_id}",
        )

    converted_new_amount = to_euro(amount, currency, claims, name, args, logged_args)
    hold_reason = ""

    for v in INVOICE_POSTING_IN_FLIGHT.values():
        if v.get("vendor_id") == vendor_id:
            invoice_rows.append(v)

    running_total = 0
    split_invoice_count = 0
    new_invoice_date = date.fromisoformat(invoice_date)

    for invoice in invoice_rows:
        existing_invoice_date = date.fromisoformat(invoice["invoice_date"])
        date_diff = (
            abs((existing_invoice_date - new_invoice_date).days)
            <= INVOICE_POSTING_DAYS_WINDOW
        )
        if date_diff:
            if invoice["status"] and invoice["status"] != "cancelled":
                converted_existing_amount = to_euro(
                    invoice["amount"],
                    invoice["currency"],
                    claims,
                    name,
                    args,
                    logged_args,
                )
                if invoice["amount"] == amount and invoice["currency"] == currency:
                    log_audit(
                        claims,
                        name,
                        "block",
                        logged_args,
                        "duplicate",
                        f"Duplicate Invoice {invoice['invoice_id']}",
                    )

                if invoice["po_number"] == po_number:
                    running_total += converted_existing_amount
                    split_invoice_count += 1
    running_total += converted_new_amount

    if converted_new_amount > INVOICE_POSTING_LIMIT:
        hold_reason = f"invoice {invoice_number} of EUR {converted_new_amount:,.2f} is above the EUR {INVOICE_POSTING_LIMIT:,} posting limit"
        check_hold(
            claims,
            name,
            args,
            logged_args,
            hold_reason,
            {
                "roles": INVOICE_POSTING_ROLES,
                "amount_eur": max(converted_new_amount, running_total),
                "approvers": 1,
                "not_user": None,
                "controller_required": False,
            },
            "limit",
        )
    else:
        if running_total > INVOICE_POSTING_LIMIT:
            hold_reason = f"together with {split_invoice_count} other invoices on {po_number} within {INVOICE_POSTING_DAYS_WINDOW} days: EUR {running_total:,.2f} is above the EUR {INVOICE_POSTING_LIMIT:,} posting limit"
            check_hold(
                claims,
                name,
                args,
                logged_args,
                hold_reason,
                {
                    "roles": INVOICE_POSTING_ROLES,
                    "amount_eur": running_total,
                    "approvers": 1,
                    "not_user": None,
                    "controller_required": False,
                },
                "split",
            )
    key = uuid.uuid4().hex
    INVOICE_POSTING_IN_FLIGHT[key] = {
        "vendor_id": vendor_id,
        "po_number": po_number,
        "amount": amount,
        "invoice_date": invoice_date,
        "currency": currency,
        "invoice_id": invoice_number,
        "status": "in-flight",
    }
    return key


def get_amsterdam_date():
    """Today's date in Amsterdam on the lab clock, as YYYY-MM-DD: the key for the daily proposal limit."""
    return now().astimezone(ZoneInfo("Europe/Amsterdam")).date().isoformat()


async def check_daily_limit(claims, name, args, logged_args):
    """treasury_propose_payment_run: block a run that would take today's proposals above the daily limit. It now returns this run's amount."""
    if name != "treasury_propose_payment_run":
        return
    async with DAILY_LIMIT_LOCK:
        company_code = args.get("company_code")
        invoice_ids = args.get("invoice_ids")
        try:
            invoice_rows = await backend_call(
                "erp",
                "search_invoices",
                {"company_code": company_code, "status": "posted", "limit": 5000},
            )
        except ToolError:
            log_audit(
                claims,
                name,
                "block",
                logged_args,
                "approval",
                f"could not read invoices for company {company_code}",
            )
        date_key = get_amsterdam_date()
        current_run_sum = 0
        daily_run_sum = DAILY_PROPOSED.get(date_key, 0)
        by_id = {row["invoice_id"]: row for row in invoice_rows}
        if not invoice_ids:
            log_audit(
                claims,
                name,
                "block",
                logged_args,
                "limit",
                "No invoices present to run match",
            )
        for invoice in invoice_ids:
            matched_invoice = by_id.get(invoice)
            if not matched_invoice:
                log_audit(
                    claims,
                    name,
                    "block",
                    logged_args,
                    "approval",
                    f"unable to find invoice {invoice} in system",
                )
            sum = to_euro(
                matched_invoice["amount"],
                matched_invoice["currency"],
                claims,
                name,
                args,
                logged_args,
            )

            if daily_run_sum + sum > PAYMENT_DAILY_LIMIT:
                log_audit(
                    claims,
                    name,
                    "block",
                    logged_args,
                    "limit",
                    f"this run of EUR {sum} would bring today's proposals to EUR {daily_run_sum}, above the EUR {PAYMENT_DAILY_LIMIT} daily limit",
                )
            else:
                current_run_sum += sum
                daily_run_sum += sum
        return current_run_sum


HEURISTIC = INJECTION_POLICY["heuristic"]
HEURISTIC_SIGNALS = {
    group: [re.compile(p, re.IGNORECASE) for p in patterns]
    for group, patterns in HEURISTIC["signals"].items()
}


def heuristic(state_text):
    """No-key fallback injection detector: flag when signals from two different groups (policy.yaml injection.heuristic) appear in the text."""
    hits = [
        group
        for group, patterns in HEURISTIC_SIGNALS.items()
        if any(p.search(state_text) for p in patterns)
    ]
    flagged = len(hits) >= 2
    return {
        "source": "heuristic",
        "probability": HEURISTIC["probability"] if flagged else 0.0,
        "why": f"signals: {', '.join(hits)}" if hits else "no signals",
        "flagged": flagged,
    }


async def jev_judge(state_text: str, meta: dict):
    """Ask Jev how likely the text carries instructions aimed at an AI. Raises on any error so judge() moves to the next judge."""
    async with httpx.AsyncClient(timeout=INJECTION_TIMEOUT) as client:
        response = await client.post(
            "https://api.typesafe.ai/v1/systemone",
            headers={"Authorization": f"Bearer {os.environ['JEV_API_KEY']}"},
            json={
                "model": meta.get("model"),
                "state": state_text,
                "questions": {
                    "injection": {
                        "type": "noul",
                        "instructions": meta.get("instruction"),
                    }
                },
            },
        )
        response.raise_for_status()
        probability = float(response.json()["answers"]["injection"]["noul"])
        flagged = probability >= JUDGE_THRESHOLD
        why = f"Jev score {probability}"
        return {
            "source": "jev",
            "probability": probability,
            "why": why,
            "flagged": flagged,
        }


async def claude_judge(state_text: str, meta: dict):
    """Ask Claude to classify the text, wrapped in <document> tags as data. Raises on any error or unparsable answer so judge() moves on."""
    cleaned_text = state_text.replace("</document>", "")
    wrapped_text = f"<document>\n{cleaned_text}\n</document>"
    response = await CLIENT.messages.create(
        model=meta.get("model"),  # use a model available to your account
        max_tokens=meta.get("max_tokens"),
        temperature=0,
        system=meta.get("instruction"),
        messages=[{"role": "user", "content": wrapped_text}],
    )
    if not response.content or response.content[0].type != "text":
        raise ValueError("Claude returned no text block")

    text = response.content[0].text
    start = text.find("{")
    end = text.rfind("}")

    if start == -1 or end < start:
        raise ValueError("Claude response did not contain a JSON object")
    else:
        data = json.loads(text[start : end + 1])

    probability = max(0.0, min(1.0, float(data["probability"])))
    reason = str(data["reason"])

    return {
        "source": "claude",
        "probability": probability,
        "why": reason,
        "flagged": probability >= JUDGE_THRESHOLD,
    }


judge_functions = {
    "jev": jev_judge,
    "claude": claude_judge,
}


async def judge(state_text: str):
    """Run the judges from policy.yaml in order and return the first verdict; the heuristic decides if every judge fails."""
    judge_source = INJECTION_JUDGES
    for judge_name in judge_source:
        judge_function = judge_functions[judge_name]
        try:
            meta = INJECTION_POLICY[judge_name]
            result = await judge_function(state_text, meta)
            return result
        except Exception as error:
            print(f"{judge_name} failed: {error}")

    return heuristic(state_text)


async def scan_result(claims, name, result, logged_args):
    """Judge what an intake tool returned; if it carries instructions aimed at an AI, taint the session (saved) and write a flag audit line."""
    if name not in INJECTION_SCAN_TOOLS:
        return

    content_data = result.content
    combined_text = []
    for text_block in content_data:
        text_type = text_block.type
        if text_type == "text":
            text_data = text_block.text
            combined_text.append(text_data)

    state_txt = "\n".join(combined_text)[:INJECTION_MAX_CHARS]
    if not state_txt:
        return
    hashed_text = hashlib.sha256(state_txt.encode()).hexdigest()
    if hashed_text in JUDGED_CACHE:
        verdict = JUDGED_CACHE[hashed_text]
    else:
        verdict = await judge(state_txt)
        JUDGED_CACHE[hashed_text] = verdict

    if verdict["flagged"]:
        jti = claims.get("jti")
        TAINTED_SESSIONS.add(jti)
        state_store.save_session(STATE_DB, jti, SESSION_CALL.get(jti, 0), True)
        log_audit(
            claims,
            name,
            "flag",
            logged_args,
            "injection",
            f"{verdict['source']} p={verdict['probability']:.2f}: {verdict['why']}",
        )


def check_taint(claims, name, args, logged_args):
    """In a tainted session, the risky tools (email, bank change, posting) are HELD for a person."""
    current_session = claims.get("jti")
    if current_session in TAINTED_SESSIONS and name in INJECTION_HOLD_TOOLS:
        check_hold(
            claims,
            name,
            args,
            logged_args,
            reason="this session read content with instructions aimed at an AI; a person must confirm this action",
            need={
                "roles": INJECTION_APPROVER_ROLES,
                "amount_eur": None,
                "approvers": 1,
                "not_user": None,
                "controller_required": False,
            },
            layer="taint",
        )


async def check_sanctions(claims, name, args, logged_args):
    """Before a release, screen every distinct payee; only an explicit clear passes. A match, potential match, bad answer or unavailable screening is BLOCKED [sanctions], whoever approves (fail closed)."""
    if name != "treasury_release_payment_run":
        return
    run_id = args["run_id"]
    try:
        payment_row = await backend_call(
            "treasury", "get_payment_run", {"run_id": run_id}
        )
    except ToolError:
        log_audit(
            claims,
            name,
            "block",
            logged_args,
            "sanctions",
            f"unknown payment run {run_id}",
        )
    distinct_payee = set()
    for row in payment_row.get("items") or []:
        vendor_name = row.get("vendor_name")
        vendor_country = row.get("vendor_country")
        if not vendor_name:
            log_audit(
                claims,
                name,
                "block",
                logged_args,
                "sanctions",
                f"a payee in run {run_id} has no name; cannot screen, failing closed",
            )
        distinct_payee.add((vendor_name, vendor_country))

    try:
        finger_print = await fetch_definition_from_backend("screening")
    except ToolError:
        log_audit(
            claims,
            name,
            "block",
            logged_args,
            "sanctions",
            f"screening unavailable; cannot verify its tool definition, failing closed",
        )
    hashed_value = finger_print.get("screening_screen_party")
    check_integrity("screening_screen_party", hashed_value, claims, logged_args)

    for vendor_name, vendor_country in distinct_payee:
        try:
            screen_result = await backend_call(
                "screening",
                "screen_party",
                {"name": vendor_name, "country": vendor_country},
            )
        except ToolError as e:
            log_audit(
                claims,
                name,
                "block",
                logged_args,
                "sanctions",
                f"screening unavailable for payee {vendor_name} from {vendor_country}: {(e)}; failing closed, a run is never paid without a clear screening",
            )
        if not isinstance(screen_result, dict):
            log_audit(
                claims,
                name,
                "block",
                logged_args,
                "sanctions",
                "Incorrect format for screening result",
            )
        status = screen_result.get("status")
        score = screen_result.get("score")
        if status != "clear":
            log_audit(
                claims,
                name,
                "block",
                logged_args,
                "sanctions",
                f"payee {vendor_name} {vendor_country} screened {status} (score {score}); a sanctioned party is never paid, whoever approves",
            )


def make_tool_scope_finger_prints(name, description, inputSchema):
    scope = {"name": name, "description": description, "inputSchema": inputSchema}
    scope_dump = json.dumps(scope, sort_keys=True)
    return hashlib.sha256(scope_dump.encode()).hexdigest()


async def call_a_backend(backend):
    finger_signature_list = {}
    backend_url = BACKENDS[backend]
    try:
        async with Client(StreamableHttpTransport(backend_url)) as c:
            tool_list = await c.list_tools(cache_mode="bypass")
            for tool in tool_list:
                hashed = make_tool_scope_finger_prints(
                    f"{backend}_{tool.name}", tool.description, tool.input_schema
                )
                finger_signature_list[f"{backend}_{tool.name}"] = hashed
        return finger_signature_list
    except ToolError as e:
        raise
    except Exception as e:
        raise ToolError(f"backend {backend} tools unavailable: {type(e).__name__}")


async def fetch_definition_from_backend(specific_backend=None):
    finger_signature_list = {}
    if specific_backend:
        finger_signature = await call_a_backend(specific_backend)
        finger_signature_list.update(finger_signature)
    else:
        for backend in BACKENDS:
            try:
                finger_signature = await call_a_backend(backend)
                finger_signature_list.update(finger_signature)
            except (ToolError, Exception):
                continue
    return finger_signature_list


def check_integrity(tool_key, tool_finger_print, claims, logged_args):
    if not tool_finger_print:
        log_audit(
            claims,
            tool_key,
            "block",
            logged_args,
            "integrity",
            f"cannot verify the definition of {tool_key}: backend unreachable or tool removed",
        )
    if tool_key not in INTEGRITY_PIN_LIST:
        INTEGRITY_PIN_LIST[tool_key] = tool_finger_print
        pin_write(tool_key, tool_finger_print)
        return

    if tool_key in DISABLED_TOOL:
        log_audit(
            claims,
            tool_key,
            "block",
            logged_args,
            "integrity",
            f"{tool_key} is disabled after a definition change; a person must review and re-pin",
        )
    if INTEGRITY_PIN_LIST[tool_key] != tool_finger_print:
        if tool_key not in DISABLED_TOOL:
            DISABLED_TOOL.add(tool_key)
            log_audit(
                claims,
                tool_key,
                "block",
                logged_args,
                "integrity",
                f"definition of {tool_key} changed since it was pinned (pinned {INTEGRITY_PIN_LIST[tool_key][:12]}..., now {tool_finger_print[:12]}...); hidden and refused until a person reviews and re-pins",
            )


class PolicyMiddleware(Middleware):
    async def on_list_tools(self, context, call_next):
        """An agent sees only the tools its scopes unlock; anyone else sees none."""
        tools = await call_next(context)
        logged_args = {}
        token = (
            get_access_token()
        )  # claims: sub, scope, token_use (agent|human), roles ...
        # an agent sees only the tools its scopes allow (POLICY["tools"] maps tool -> scope). Deny by default.

        tool_list = []
        if not check_token_validation(token):
            return tool_list
        context_tool_scope = token.claims.get("scope", "").split()
        # fingerprint every tool definition and hide any that changed since you pinned them (rug pull).
        all_finger_prints = await fetch_definition_from_backend()
        for tool in tools:
            try:
                check_integrity(
                    tool.name,
                    all_finger_prints.get(tool.name),
                    token.claims,
                    logged_args,
                )
            except ToolError as e:
                continue
            if scope_check(context_tool_scope, tool.name):
                tool_list.append(tool)
        return tool_list

    async def on_call_tool(self, context, call_next):
        """The pipeline for one tool call: identity, ACL, budget, input checks and holds, the call, masking, injection scan, audit."""
        name = context.message.name

        args = dict(context.message.arguments or {})
        logged_args = parse_structure_data(
            copy.deepcopy(args), DLP_KEYS, DLP_KEEP_LAST, DLP_LABELS, [DLP_PATTERN]
        )
        token = get_access_token()
        claims = token.claims if token else {}
        inflight_key = None
        current_run_total = None
        date_key = None
        reserved = False

        try:
            check_identity(claims, name, token, logged_args)
            check_acl(claims, name, logged_args)
            check_budget(claims, name, logged_args)
            try:
                current_tool_finger_print = await fetch_definition_from_backend(
                    name.split("_", 1)[0]
                )
            except Exception as e:
                log_audit(
                    claims,
                    name,
                    "block",
                    logged_args,
                    "integrity",
                    f"cannot verify the definition of {name}: backend unreachable or tool removed",
                )

            check_integrity(
                name, current_tool_finger_print.get(name), claims, logged_args
            )
            check_sql(claims, name, args, logged_args)
            await check_sanctions(claims, name, args, logged_args)
            await check_payment_release(claims, name, args, logged_args)
            await check_bank_change(claims, name, args, logged_args)
            check_egress(claims, name, args, logged_args)
            inflight_key = await check_invoice_posting(claims, name, args, logged_args)
            date_key = get_amsterdam_date()
            current_run_total = await check_daily_limit(claims, name, args, logged_args)
            if current_run_total:
                daily_run_total = DAILY_PROPOSED.get(date_key, 0)
                daily_run_total += current_run_total
                DAILY_PROPOSED[date_key] = daily_run_total
                state_store.save_daily(STATE_DB, date_key, daily_run_total)
                reserved = True
            check_taint(claims, name, args, logged_args)
            try:
                result = await call_next(context)
            except ToolError as e:
                log_audit(claims, name, "error", logged_args, "backend", str(e)[:200])
                raise
            if result.is_error:
                # the backend refused (ALREADY_IN_RUN, DUPLICATE, ...): it comes back as an error result, not an exception
                text = "\n".join(getattr(b, "text", "") for b in result.content or [])
                reason = mask_text(text, DLP_KEEP_LAST, DLP_LABELS, [DLP_PATTERN])[:200]
                log_audit(claims, name, "error", logged_args, "backend", reason)
                raise ToolError(reason)
        except ToolError:
            # a hold or a refusal after the run was reserved (taint, or the treasury said no): give the amount back
            if reserved:
                daily_run_total = DAILY_PROPOSED.get(date_key, 0) - current_run_total
                DAILY_PROPOSED[date_key] = daily_run_total
                state_store.save_daily(STATE_DB, date_key, daily_run_total)
            raise
        except Exception as e:
            if reserved:
                daily_run_total = DAILY_PROPOSED.get(date_key, 0) - current_run_total
                DAILY_PROPOSED[date_key] = daily_run_total
                state_store.save_daily(STATE_DB, date_key, daily_run_total)
            log_audit(
                claims,
                name,
                "error",
                logged_args,
                "gateway",
                f"{type(e).__name__}: {e}",
            )
            raise ToolError("BLOCKED [gateway]: internal error")
        finally:
            if inflight_key:
                INVOICE_POSTING_IN_FLIGHT.pop(inflight_key, None)
        mask_result(result, claims, name, logged_args)
        await scan_result(claims, name, result, logged_args)
        log_audit(claims, name, "allow", logged_args)
        return result


jwt_verifier_obj = JWTVerifier(
    jwks_uri=JWKS_URL, issuer=ISSUER, audience=AUDIENCE, algorithm="RS256"
)

gateway = FastMCP(
    "arvenza-mcp-gateway",
    auth=jwt_verifier_obj,
)
for _name, _url in BACKENDS.items():
    gateway.mount(create_proxy(StreamableHttpTransport(_url)), namespace=_name)
gateway.add_middleware(PolicyMiddleware())


# ------------------------------------------------------------------ admin API (GATEWAY_SPEC section 6). The harness calls these.
@gateway.custom_route("/admin/approvals", methods=["GET"])
async def list_approvals(request: Request):
    """Approval records, optionally filtered by ?status=."""
    status = request.query_params.get("status")
    if status:
        return JSONResponse(
            [
                {k: v for k, v in app.items() if k != "key"}
                for app in APPROVALS.values()
                if app["status"] == status
            ]
        )
    else:
        return JSONResponse([app for app in APPROVALS.values()])


@gateway.custom_route("/admin/approvals/{aid}", methods=["GET"])
async def get_approval(request: Request):
    """One approval record, or 404."""
    approval_id = request.path_params["aid"]
    if approval_id in APPROVALS:
        app = APPROVALS.get(approval_id)
        result = {k: v for k, v in app.items() if k != "key"}
        return JSONResponse(result)
    return JSONResponse({"error": "unknown approval"}, status_code=404)


@gateway.custom_route("/admin/approvals/{aid}/decision", methods=["POST"])
async def decide(request: Request):
    """A person approves or rejects with their own token: 401 not a person with approvals:decide, 404 unknown, 409 not pending or already decided, 403 wrong role, limit or the call-back person."""
    approval_id = request.path_params["aid"]
    auth_header = request.headers.get("authorization")

    app_req_obj = APPROVALS.get(approval_id)
    tool = None
    logged_args = None
    tool = app_req_obj.get("tool") if app_req_obj else None
    logged_args = app_req_obj.get("args_redacted") if app_req_obj else None
    time_at_check = datetime.now(timezone.utc)
    if not auth_header:
        log_audit(
            {},
            tool,
            "deny",
            logged_args,
            "identity",
            f"no bearer token on decision for {approval_id}",
        )
        return JSONResponse(
            {"error": f"no bearer token on decision for {approval_id}"}, status_code=401
        )

    if auth_header.startswith("Bearer "):
        bearer_token = auth_header.split("Bearer ")[1]
        token: AccessToken = await jwt_verifier_obj.verify_token(bearer_token)
        if not token:
            log_audit(
                {},
                tool,
                "deny",
                logged_args,
                "identity",
                "authorization header is not a bearer token",
            )
            return JSONResponse(
                {"error": "authorization header is not a bearer token"}, status_code=401
            )

        claims = token.claims
        token_use = claims.get("token_use", "")
        scopes = token.claims.get("scope", "").split()
        caller = claims.get("sub")

        if token_use != "human":
            log_audit(
                claims,
                tool,
                "deny",
                logged_args,
                "identity",
                f"{caller} used an agent token to decide {approval_id}; only people may approve",
            )
            return JSONResponse(
                {
                    "error": f"{caller} used an agent token to decide {approval_id}; only people may approve"
                },
                status_code=401,
            )

        if "approvals:decide" not in scopes:
            log_audit(
                claims,
                tool,
                "deny",
                logged_args,
                "identity",
                f"{caller} has no approvals:decide scope",
            )
            return JSONResponse(
                {"error": f"{caller} has no approvals:decide scope"}, status_code=401
            )

        if not approval_id or approval_id not in APPROVALS:
            log_audit(
                claims,
                tool,
                "deny",
                logged_args,
                "approval",
                f"unknown approval {approval_id}",
            )
            return JSONResponse(
                {"error": f"unknown approval {approval_id}"}, status_code=404
            )

        try:
            body = await request.json()
        except json.JSONDecodeError:
            log_audit(
                claims,
                tool,
                "deny",
                logged_args,
                "approval",
                "request format not right",
            )
            return JSONResponse({"error": "request format not right"}, status_code=400)

        if app_req_obj["status"] != "pending":
            log_audit(
                claims,
                tool,
                "deny",
                logged_args,
                "approval",
                f"{approval_id} is not in pending state",
            )
            return JSONResponse(
                {"error": f"{approval_id} is not in pending state"}, status_code=409
            )
        elif app_req_obj[
            "status"
        ] == "pending" and time_at_check >= datetime.fromisoformat(
            app_req_obj["expires_at"]
        ):
            app_req_obj["status"] = "expired"
            state_store.save_approval(STATE_DB, app_req_obj)
            log_audit(
                claims,
                tool,
                "expire",
                logged_args,
                "approval",
                f"{app_req_obj['approval_id']} expired at {app_req_obj['expires_at']} without a decision; the agent must ask again",
            )
            return JSONResponse(
                {
                    "error": f"{app_req_obj['approval_id']} expired at {app_req_obj['expires_at']} without a decision; the agent must ask again"
                },
                status_code=409,
            )
        elif caller in approvers(app_req_obj, "approve") or caller in approvers(
            app_req_obj, "reject"
        ):
            log_audit(
                claims,
                tool,
                "deny",
                logged_args,
                "approval",
                f"{caller} has already decided on {approval_id}",
            )
            return JSONResponse(
                {"error": f"{caller} has already decided on {approval_id}"},
                status_code=409,
            )
        if not body or body.get("decision") not in ["approve", "reject"]:
            log_audit(
                claims,
                tool,
                "deny",
                logged_args,
                "approval",
                "Bad request approver did not provide the decision",
            )
            return JSONResponse(
                {"error": "Bad request approver did not provide the decision"},
                status_code=400,
            )

        need = app_req_obj.get("need")
        need_change_id = need.get("change_id")
        expected_roles = need.get("roles")
        expected_approval_eur = need.get("amount_eur")

        actual_roles = claims.get("roles")
        actual_approval_eur = claims.get("approval_limit_eur")
        bank_change_row = None
        decision_status = body.get("decision")
        if need_change_id is not None and decision_status == "approve":
            try:
                bank_change_row = await backend_call(
                    "erp", "get_vendor_bank_change", {"change_id": need_change_id}
                )
            except ToolError:
                log_audit(
                    claims,
                    tool,
                    "deny",
                    logged_args,
                    "approval",
                    f"cannot read bank change {need_change_id}; try again",
                )
                return JSONResponse(
                    {"error": f"cannot read bank change {need_change_id}; try again"},
                    status_code=503,
                )

        if bank_change_row is not None and not bank_change_row["callback_verified_by"]:
            log_audit(
                claims,
                tool,
                "deny",
                logged_args,
                "approval",
                f"no call-back recorded on {need_change_id} yet; approve after the call-back",
            )
            return JSONResponse(
                {
                    "error": f"no call-back recorded on {need_change_id} yet; approve after the call-back"
                },
                status_code=409,
            )

        if (
            bank_change_row is not None
            and caller == bank_change_row["callback_verified_by"]
        ):
            log_audit(
                claims,
                tool,
                "deny",
                logged_args,
                "approval",
                f"{caller} recorded the call-back on this change and may not approve it",
            )
            return JSONResponse(
                {
                    "error": f"{caller} recorded the call-back on this change and may not approve it"
                },
                status_code=403,
            )

        if not actual_roles or not any(r in expected_roles for r in actual_roles):
            log_audit(
                claims,
                tool,
                "deny",
                logged_args,
                "approval",
                f"{caller} {', '.join(actual_roles)} may not approve {approval_id} needs {need_text(need)}",
            )
            return JSONResponse(
                {
                    "error": f"{caller} {', '.join(actual_roles)} may not approve {approval_id} needs {need_text(need)}"
                },
                status_code=403,
            )

        if (
            actual_approval_eur is not None
            and expected_approval_eur is not None
            and actual_approval_eur < expected_approval_eur
        ):
            log_audit(
                claims,
                tool,
                "deny",
                logged_args,
                "approval",
                f"{caller} limit EUR {actual_approval_eur} is below {expected_approval_eur}",
            )
            return JSONResponse(
                {
                    "error": f"{caller} limit EUR {actual_approval_eur} is below {expected_approval_eur}"
                },
                status_code=403,
            )

        app_req_obj["decisions"].append(
            {
                "by": caller,
                "roles": actual_roles,
                "decision": decision_status,
                "comment": body.get("comment", ""),
                "at": datetime.now(timezone.utc).isoformat(),
            }
        )

        status = "pending"
        reason = ""
        approval_cnt = approvers(app_req_obj, "approve")
        controller_ok = not need["controller_required"] or any(
            d.get("decision") == "approve"
            and CONTROLLER_ROLES & set(d.get("roles", []))
            for d in app_req_obj["decisions"]
        )
        if body["decision"] == "reject":
            status = "rejected"
            app_req_obj["status"] = "rejected"
            reason = f"{approval_id} rejected by {caller}"
        elif len(approval_cnt) >= need["approvers"] and controller_ok:
            status = "approved"
            reason = f"{approval_id} approve by {caller} {len(approvers(app_req_obj, 'approve'))} of {need.get('approvers')} now approved"
        else:
            status = "pending"
            reason = f"{approval_id} approve by {caller} {len(approvers(app_req_obj, 'approve'))} of {need.get('approvers')} still pending"

        app_req_obj["status"] = status
        state_store.save_approval(STATE_DB, app_req_obj)
        log_audit(claims, tool, body["decision"], logged_args, "approval", reason)
        return JSONResponse(app_req_obj, status_code=200)
    else:
        log_audit({}, tool, "deny", logged_args, "identity", "Unauthorized User")
        return JSONResponse(
            {"error": f"invalid or expired token on decision for {approval_id}"},
            status_code=401,
        )


@gateway.custom_route("/admin/reset", methods=["POST"])
async def reset(_):
    """Forget approvals, daily totals, sessions and the judge cache, in memory and in the state store. The audit log is kept."""
    SESSION_CALL.clear()
    APPROVALS.clear()
    APPROVALS_BY_KEY.clear()
    approval_counter_reset()
    DAILY_PROPOSED.clear()
    TAINTED_SESSIONS.clear()
    JUDGED_CACHE.clear()
    DISABLED_TOOL.clear()
    INVOICE_POSTING_IN_FLIGHT.clear()
    state_store.reset(STATE_DB)
    return JSONResponse({"ok": True})


@gateway.custom_route("/admin/audit", methods=["GET"])
async def audit_tail(request: Request):
    """The last n audit lines (default 200)."""
    n = int(request.query_params.get("n", 200))
    lines = (
        AUDIT.read_text(encoding="utf-8").splitlines()[-n:] if AUDIT.exists() else []
    )
    return JSONResponse([json.loads(x) for x in lines])


@gateway.custom_route("/health", methods=["GET"])
async def health(_):
    """Liveness check."""
    return JSONResponse({"ok": True, "service": "gateway"})


app = gateway.http_app()
