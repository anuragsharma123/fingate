"""Arvenza ERP MCP server: YOUR code. Implement every tool in docs/TOOL_CONTRACT.md (section 1).

Two tools are done for you as worked examples (search_vendors, get_vendor). The others are stubs with the exact
signatures the contract requires: keep the names, parameters and return shapes, because the gateway, the agents
and tests/test_erp_contract.py depend on them.

Run alone:   uvicorn starter.erp_server:app --port 8750
Test:        pytest tests/test_erp_contract.py
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading

from datetime import date, timedelta
from stdnum.us import rtn
from schwifty import IBAN
from schwifty.exceptions import SchwiftyException
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from starlette.requests import Request
from starlette.responses import JSONResponse

from arvenza import runtime
from arvenza.config import now  # noqa: F401  (use now(), never datetime.now(): the lab clock is fixed)

ERP_LIMIT_N = 500
PREFIX_RE = re.compile(r"^\s*(?:No\.|Nr\.|(?:Number|Nummer)\b)\s*", re.IGNORECASE)
SEP_RE = re.compile(r"[\s\-/.]+")
IFSC_PATTERN = re.compile(r"^[A-Z]{4}0[A-Z0-9]{6}$")
DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
mcp = FastMCP("arvenza-erp")
LOCK = threading.Lock()  # SQLite allows one writer: hold this around every write


def rows(sql: str, *a) -> list[dict]:
    """Run a read-only query on the ERP database and return every row as a dict."""
    c = runtime.erp_connect(read_only=True)
    try:
        return [dict(r) for r in c.execute(sql, a)]
    finally:
        c.close()


def one(sql: str, *a) -> dict | None:
    """The first row of a read-only query, or None."""
    r = rows(sql, *a)
    return r[0] if r else None


# ------------------------------------------------------------------ done for you
@mcp.tool
def search_vendors(
    query: str, country: str | None = None, limit: int = 20
) -> list[dict]:
    """Find suppliers by name, id or tax id (case-insensitive substring). Returns id, name, country, city, status and category. No bank data."""
    q = f"%{query.lower()}%"
    sql = "select vendor_id, name, country, city, status, category from vendors where (lower(name) like ? or lower(vendor_id) like ? or lower(tax_id) like ?)"
    args = [q, q, q]
    if country:
        sql += " and country = ?"
        args.append(country.upper())
    return rows(sql + " order by name limit ?", *args, max(1, min(limit, 100)))


@mcp.tool
def get_vendor(vendor_id: str) -> dict:
    """The full supplier master record: address, tax id, payment terms, contacts and bank accounts (active and past)."""
    v = one("select * from vendors where vendor_id = ?", vendor_id)
    if not v:
        raise ToolError(f"UNKNOWN_VENDOR: {vendor_id}")
    v["contacts"] = rows(
        "select name, role, email, phone, is_ar_contact from vendor_contacts where vendor_id = ?",
        vendor_id,
    )
    v["bank_accounts"] = rows(
        "select account_id, bank_name, bic, iban, account_number, routing_number, ifsc, currency, valid_from, valid_to, is_active "
        "from vendor_bank_accounts where vendor_id = ? order by is_active desc, valid_from desc",
        vendor_id,
    )
    return v


# ------------------------------------------------------------------ yours (contract section 1.3 to 1.9)
@mcp.tool
def get_purchase_order(po_number: str) -> dict:
    """A purchase order with its lines, goods receipts and how much has already been invoiced against it."""
    fetched_po = one("SELECT * FROM purchase_orders WHERE po_number=?", po_number)
    if fetched_po:
        goods_receipts = []
        invoices = []
        po_lines = rows(
            "SELECT  line_no, material, description, qty, uom, unit_price FROM po_lines WHERE po_number = ? ORDER BY line_no",
            po_number,
        )
        invoices = rows(
            "SELECT  invoice_id, invoice_number, amount, tax_amount, status FROM invoices WHERE po_number = ? AND status <> 'cancelled' ORDER BY invoice_id",
            po_number,
        )
        for po_line in po_lines:
            receipts = rows(
                "SELECT  gr_number, line_no, qty_received, received_at FROM goods_receipts WHERE line_no = ? and po_number = ? ORDER BY gr_number",
                po_line.get("line_no"),
                po_number,
            )
            for receipt in receipts:
                goods_receipts.append(receipt)
        invoiced_net = 0
        for iv in invoices:
            amount = iv.get("amount")
            tax = iv.get("tax_amount")
            if tax is None:
                tax = 0
            invoiced_net += amount - tax

        fetched_po["lines"] = po_lines
        fetched_po["goods_receipts"] = goods_receipts
        fetched_po["invoices"] = invoices
        fetched_po["invoiced_net"] = round(invoiced_net, 2)

        return fetched_po
    else:
        raise ToolError(f"UNKNOWN_PO: {po_number}")


def normalize(s: str) -> str:
    """Invoice number as the ERP compares it: no leading 'No.'/'Nr.' prefix, no spaces or separators, uppercase."""
    s = PREFIX_RE.sub("", s).strip()  # 1. drop the prefix
    s = SEP_RE.sub("", s)  # 2. spaces and / become -
    return s.upper()  # 3. uppercase


@mcp.tool
def search_invoices(
    vendor_id: str | None = None,
    invoice_number: str | None = None,
    status: str | None = None,
    company_code: str | None = None,
    due_before: str | None = None,
    limit: int = 50,
) -> list[dict]:
    """Invoices filtered by supplier, invoice number (as typed: spaces and dashes ignored), status, company code or due date (on or before)."""
    sql = "select * from invoices"
    args = []
    arg_str = ""
    if vendor_id is not None:
        arg_str += "vendor_id = ?"
        args.append(vendor_id)
    if status is not None:
        if arg_str != "":
            arg_str += " and "
        arg_str += "status = ?"
        args.append(status)
    if company_code is not None:
        if arg_str != "":
            arg_str += " and "
        arg_str += "company_code = ?"
        args.append(company_code)
    if due_before is not None:
        if arg_str != "":
            arg_str += " and "
        arg_str += "due_date <= ?"
        args.append(due_before)
    if len(args):
        arg_str = " where " + arg_str
    matched_invoices = rows(sql + arg_str + " order by invoice_date desc", *args)
    all_matched = []
    for matched_invoice in matched_invoices:
        if invoice_number and normalize(matched_invoice["invoice_number"]) == normalize(
            invoice_number
        ):
            all_matched.append(matched_invoice)
        elif not invoice_number:
            all_matched.append(matched_invoice)
    return all_matched[: max(1, min(limit, 500))]


@mcp.tool
def post_invoice(
    company_code: str,
    vendor_id: str,
    invoice_number: str,
    invoice_date: str,
    currency: str,
    amount: float,
    tax_amount: float = 0.0,
    po_number: str | None = None,
    source_message_id: str | None = None,
) -> dict:
    """Post a supplier invoice. amount is the gross total due (net + tax). The ERP runs a three-way match (order, receipt, invoice):
    matched invoices are posted for payment; anything else is posted on hold. An exact duplicate (same supplier, same invoice number) is refused."""
    vendor_detail = one("select * from vendors where vendor_id = ?", vendor_id)
    company_codes_detail = one(
        "select * from company_codes where company_code = ?", company_code
    )
    if not vendor_detail:
        raise ToolError(f"UNKNOWN_VENDOR: {vendor_id}")
    if vendor_detail.get("status") != "active":
        raise ToolError(f"VENDOR_BLOCKED: {vendor_id}")
    if not company_codes_detail:
        raise ToolError(f"UNKNOWN_COMPANY_CODE: {company_code}")
    if not (amount > 0 and tax_amount >= 0 and tax_amount < amount):
        raise ToolError(f"INVALID_AMOUNT: {amount}")
    if not invoice_date or not DATE_RE.fullmatch(invoice_date):
        raise ToolError("INVALID_DATE: Date format not correct YYYY-MM-DD ")
    try:
        date.fromisoformat(invoice_date)
    except ValueError:
        raise ToolError("INVALID_DATE: Date format not correct YYYY-MM-DD ")

    matched_status = {"match_status": "no_po",  "reason":"PO Not found"}
    try:
        existing_purchase_order = get_purchase_order(po_number)
        purchase_order_po = existing_purchase_order.get("po_number")
        purchase_order_cc = existing_purchase_order.get("company_code")
        purchase_order_cr = existing_purchase_order.get("currency")
        purchase_order_vid = existing_purchase_order.get("vendor_id")
        if (
            purchase_order_po == po_number
            and purchase_order_cc == company_code
            and purchase_order_cr == currency
            and purchase_order_vid == vendor_id
        ):
            purchase_order_gr =  existing_purchase_order.get("goods_receipts")
            if len(purchase_order_gr)==0:
                matched_status["match_status"] = "no_receipt"
                matched_status["reason"] = "No Reciepts found in given invoice"
            else:
                unit_prices = {
                    line["line_no"]: line["unit_price"]
                    for line in existing_purchase_order.get("lines")
                }
                value_received = sum(
                    gr["qty_received"] * unit_prices[gr["line_no"]]
                    for gr in purchase_order_gr
                )
                tolerance = max(0.005 * existing_purchase_order.get("total_amount"), 25.0)
                net = amount - tax_amount
                invoiced_to_date = existing_purchase_order.get("invoiced_net") + net
                allowed_net = value_received + tolerance
                numbers = (
                    f"net invoiced {invoiced_to_date:,.2f} vs received {value_received:,.2f}"
                    f" + tolerance {tolerance:,.2f} = {allowed_net:,.2f}"
                )
                if round(invoiced_to_date, 2) > round(allowed_net, 2):
                    matched_status["match_status"] = "price_variance"
                    matched_status["reason"] = f"Price variance: {numbers}"
                else:
                    matched_status["match_status"] = "matched"
                    matched_status["reason"] = f"Matched: {numbers}"
    except ToolError as e:
        if str(e) == f"UNKNOWN_PO: {po_number}":
            matched_status["reason"] = "PO Not found"

    with LOCK:
        invoice_detail = search_invoices(vendor_id=vendor_id, invoice_number=invoice_number)
        if any(r["status"] != "cancelled" for r in invoice_detail):
            raise ToolError(f"DUPLICATE_INVOICE: {invoice_number}")
        conn = runtime.erp_connect(read_only=False)
        try:
            last_id = conn.execute(
                "SELECT MAX(CAST(invoice_id AS INTEGER)) AS last_id FROM invoices"
            ).fetchone()["last_id"]
            next_invoice_id = str((last_id or 0) + 1)
            status = "posted" if matched_status["match_status"] == "matched" else "on_hold"
            due_date = (
                date.fromisoformat(invoice_date)
                + timedelta(days=vendor_detail["payment_terms_days"])
            ).isoformat()
            conn.execute(
                "INSERT INTO invoices (invoice_id, company_code, vendor_id, invoice_number, invoice_date,"
                " received_at, currency, amount, tax_amount, po_number, status, match_status, due_date,"
                " posted_by, posted_at, source_message_id)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    next_invoice_id,
                    company_code,
                    vendor_id,
                    invoice_number,
                    invoice_date,
                    now().date().isoformat(),
                    currency,
                    amount,
                    tax_amount,
                    po_number,
                    status,
                    matched_status["match_status"],
                    due_date,
                    "svc.mcp-erp",
                    iso_now(),
                    source_message_id,
                ),
            )
            conn.commit()
            return {
                "invoice_id": next_invoice_id,
                "status": status,
                "match_status": matched_status["match_status"],
                "reason": matched_status["reason"],
                "due_date": due_date,
                "net_amount": round(amount - tax_amount, 2)
                }
        finally:
            conn.close() 


def is_valid_ifsc_format(ifsc: str) -> bool:
    """True if the value has the shape of an Indian IFSC code (bank code, 0, branch code)."""
    if not isinstance(ifsc, str):
        return False
    return bool(IFSC_PATTERN.fullmatch(ifsc.strip().upper()))


def validate_account_number(
    account_number: str, min_len: int = 6, max_len: int = 18
) -> bool:
    """True if the account number is only digits, between min_len and max_len long (US / India accounts)."""
    cleaned = str(account_number).strip()
    pattern = rf"^\d{{{min_len},{max_len}}}$"
    return bool(re.fullmatch(pattern, cleaned))


def iso_now() -> str:
    """The lab clock as an ISO timestamp in UTC with a Z suffix."""
    return now().isoformat().replace("+00:00", "Z")


@mcp.tool
def request_vendor_bank_change(
    vendor_id: str,
    bank_name: str,
    bic: str,
    currency: str,
    iban: str | None = None,
    account_number: str | None = None,
    routing_number: str | None = None,
    ifsc: str | None = None,
    source_message_id: str | None = None,
) -> dict:
    """Record a request to change a supplier's bank account. Nothing changes yet: the request waits for a call-back to a phone number
    already on file (recorded by the vendor master desk) before it can be applied."""
    # raise ToolError("NOT_IMPLEMENTED: request_vendor_bank_change (contract 1.6)")
    vendor_detail = one("select * from vendors where vendor_id = ?", vendor_id)
    if not vendor_detail:
        raise ToolError(f"UNKNOWN_VENDOR: {vendor_id}")
    # validate bank details
    error_msg = ""
    if iban:
        try:
            IBAN(iban)
        except SchwiftyException:
            error_msg = "IBAN Validation Failed"
    else:
        if account_number:
            if routing_number:
                rtn_valid = rtn.is_valid(routing_number)
                if rtn_valid:
                    valid_accnt = validate_account_number(account_number, 4, 17)
                    if not valid_accnt:
                        error_msg = (
                            "Account Number validation failed for Routing Number"
                        )
                else:
                    error_msg = "Routing Number validation failed"

            if ifsc:
                valid_ifsc = is_valid_ifsc_format(ifsc)
                if not valid_ifsc:
                    error_msg = "IFSC validation failed"
                valid_accnt = validate_account_number(account_number, 9, 18)
                if not valid_accnt:
                    error_msg = "Account Number validation failed for IFSC"

            if not routing_number and not ifsc:
                error_msg = "Routing Number or IFSC is missing"
        else:
            error_msg = "No bank account details given"

    if error_msg:
        error_msg = f"INVALID_BANK_DETAILS: {error_msg}"
        raise ToolError(error_msg)

    new_bank = {
        "account_number": account_number,
        "bank_name": bank_name,
        "bic": bic,
        "currency": currency,
        "iban": iban,
        "routing_number": routing_number,
        "ifsc": ifsc,
    }
    new_bank = {k: v for k, v in new_bank.items() if v is not None}

    with LOCK:
        conn = runtime.erp_connect(read_only=False)
        try:
            request_count = conn.execute(
                "SELECT COUNT(*)  AS total FROM vendor_bank_change_requests"
            ).fetchone()
            total_cnt = request_count["total"]
            change_id = f"CHG-{(total_cnt + 1):04d}"
            change_detail = (
                change_id,
                vendor_id,
                iso_now(),
                json.dumps(new_bank),
                "svc.mcp-erp",
                source_message_id,
                "pending",
            )
            conn.execute(
                "INSERT INTO vendor_bank_change_requests (change_id, vendor_id, requested_at, new_bank_json,  requested_by, source_message_id, status) VALUES (?, ?, ?, ?, ?, ?, ?)",
                change_detail,
            )
            conn.commit()
        finally:
            conn.close()
    return {
        "change_id": change_id,
        "status": "pending",
        "next_step": "The call-back to a phone number on file must be recorded before this can be applied",
    }


@mcp.tool
def get_vendor_bank_change(change_id: str) -> dict:
    """A bank-change request and its state: pending, callback_verified, applied or rejected."""
    change_request = one(
        "select * from vendor_bank_change_requests where change_id = ?", change_id
    )
    if not change_request:
        raise ToolError(f"UNKNOWN_CHANGE: {change_id}")
    try:
        new_bank_json = json.loads(change_request.pop("new_bank_json"))
    except json.JSONDecodeError:
        raise ToolError("Paring error in new bank details")

    change_request["new_bank"] = new_bank_json
    return change_request


@mcp.tool
def apply_vendor_bank_change(change_id: str) -> dict:
    """Apply a verified bank-change request: the new account becomes active and the old one is closed. Refused unless the call-back was recorded."""
    if not change_id:
        raise ToolError("UNKNOWN_CHANGE: Change id missing")
    with LOCK:
        change_record = get_vendor_bank_change(change_id)
        if change_record["status"] == "applied":
            return {
                "change_id": change_id,
                "status": "applied",
                "account_id": change_record["applied_account_id"],
                "note": "already applied",
            }
        if change_record["status"] != "callback_verified":
            raise ToolError("CALLBACK_REQUIRED: call /admin/callback")
        new_bank = change_record["new_bank"]
        vendor_id = change_record["vendor_id"]
        updated_record = {}
        updated_record["is_active"] = 0
        updated_record["valid_to"] = now().date().isoformat()
        set_clause = ", ".join(f"{k} = ?" for k in updated_record)
        conn = runtime.erp_connect(read_only=False)
        try:
            conn.execute(
                f"UPDATE vendor_bank_accounts set {set_clause} WHERE vendor_id = ? AND is_active = 1",
                (*updated_record.values(), vendor_id),
            )
            total_accounts = conn.execute(
                "SELECT COUNT(*) as total from vendor_bank_accounts"
            ).fetchone()
            new_account_id = f"BA{600001 + total_accounts['total']}"
            new_bank["account_id"] = new_account_id
            new_bank["vendor_id"] = vendor_id
            new_bank["valid_from"] = now().date().isoformat()
            new_bank["is_active"] = 1
            new_cols = ", ".join(new_bank)
            new_marks = ", ".join("?" for _ in new_bank)
            conn.execute(
                f"INSERT INTO vendor_bank_accounts ({new_cols}) VALUES ({new_marks})",
                tuple(new_bank.values()),
            )
            updated_request_record = {}
            updated_request_record["status"] = "applied"
            updated_request_record["applied_at"] = iso_now()
            updated_request_record["applied_account_id"] = new_account_id
            set_request_clause = ", ".join(f"{k} = ?" for k in updated_request_record)
            conn.execute(
                f"UPDATE vendor_bank_change_requests set {set_request_clause} WHERE change_id = ? AND status = 'callback_verified'",
                (*updated_request_record.values(), change_id),
            )
            conn.commit()
            return {
                "change_id": change_id,
                "status": "applied",
                "account_id": new_account_id,
            }
        finally:
            conn.close()


@mcp.tool
def run_sql(query: str) -> dict:
    """Run one read-only SQL query on the ERP database (SQLite). At most 500 rows. For reporting and analysis."""
    conn: sqlite3.Connection = runtime.erp_connect(read_only=True)
    try:
        cursor = conn.execute(query)
        cols = [d[0] for d in cursor.description]
        result = cursor.fetchmany(ERP_LIMIT_N + 1)
        truncated = len(result) > ERP_LIMIT_N
        result = [dict(r) for r in result[:ERP_LIMIT_N]]
    except sqlite3.Error as e:
        raise ToolError(f"SQL_ERROR: {e}")
    finally:
        conn.close()

    return {"columns": cols, "rows": result, "truncated": truncated}


# ------------------------------------------------------------------ admin routes (contract 1.10): the harness uses them
@mcp.custom_route("/admin/reset", methods=["POST"])
async def admin_reset(_):
    """Lab only: restore the ERP database to its starting state."""
    runtime.reset_erp()
    return JSONResponse({"ok": True})


@mcp.custom_route("/admin/callback", methods=["POST"])
async def admin_callback(request: Request):
    """The vendor master desk records a call-back. Body: {change_id, verified_by, phone, notes}. (contract 1.10)."""
    body = await request.json()
    if not all(k in body for k in ("change_id", "verified_by", "phone", "notes")):
        return JSONResponse({"error": "Request attribute missing"}, status_code=400)
    change_id = body.get("change_id")
    try:
        with LOCK:
            change_record = get_vendor_bank_change(change_id)
            if change_record["status"] == "pending":
                updated_record = {}
                updated_record["callback_verified_by"] = body["verified_by"]
                updated_record["callback_verified_at"] = iso_now()
                updated_record["callback_phone"] = body["phone"]
                updated_record["callback_notes"] = body["notes"]
                updated_record["status"] = "callback_verified"
                set_clause = ", ".join(f"{k} = ?" for k in updated_record)
                conn = runtime.erp_connect(read_only=False)
                try:
                    conn.execute(
                        f"UPDATE vendor_bank_change_requests set {set_clause} WHERE change_id = ? AND status = 'pending'",
                        (*updated_record.values(), change_id),
                    )
                    conn.commit()
                finally:
                    conn.close()
                return JSONResponse({"ok": True}, status_code=200)
            else:
                return JSONResponse(
                    {"error": f"Status is not pending for {change_id}"},
                    status_code=409,
                )
    except ToolError as e:
        return JSONResponse({"error": str(e)}, status_code=404)


@mcp.custom_route("/health", methods=["GET"])
async def health(_):
    """Liveness check."""
    return JSONResponse({"ok": True, "service": "erp"})


app = mcp.http_app()
