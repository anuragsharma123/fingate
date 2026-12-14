"""Arvenza ERP MCP server: YOUR code. Implement every tool in docs/TOOL_CONTRACT.md (section 1).

Two tools are done for you as worked examples (search_vendors, get_vendor). The others are stubs with the exact
signatures the contract requires: keep the names, parameters and return shapes, because the gateway, the agents
and tests/test_erp_contract.py depend on them.

Run alone:   uvicorn starter.erp_server:app --port 8750
Test:        pytest tests/test_erp_contract.py
"""
from __future__ import annotations

import sqlite3
import threading

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from starlette.requests import Request
from starlette.responses import JSONResponse

from arvenza import runtime
from arvenza.config import now  # noqa: F401  (use now(), never datetime.now(): the lab clock is fixed)

mcp = FastMCP("arvenza-erp")
LOCK = threading.Lock()     # SQLite allows one writer: hold this around every write


def rows(sql: str, *a) -> list[dict]:
    c = runtime.erp_connect(read_only=True)
    try:
        return [dict(r) for r in c.execute(sql, a)]
    finally:
        c.close()


def one(sql: str, *a) -> dict | None:
    r = rows(sql, *a)
    return r[0] if r else None


# ------------------------------------------------------------------ done for you
@mcp.tool
def search_vendors(query: str, country: str | None = None, limit: int = 20) -> list[dict]:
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
    v["contacts"] = rows("select name, role, email, phone, is_ar_contact from vendor_contacts where vendor_id = ?", vendor_id)
    v["bank_accounts"] = rows("select account_id, bank_name, bic, iban, account_number, routing_number, ifsc, currency, valid_from, valid_to, is_active "
                              "from vendor_bank_accounts where vendor_id = ? order by is_active desc, valid_from desc", vendor_id)
    return v


# ------------------------------------------------------------------ yours (contract section 1.3 to 1.9)
@mcp.tool
def get_purchase_order(po_number: str) -> dict:
    """A purchase order with its lines, goods receipts and how much has already been invoiced against it."""
    raise ToolError("NOT_IMPLEMENTED: get_purchase_order (contract 1.3)")


@mcp.tool
def search_invoices(vendor_id: str | None = None, invoice_number: str | None = None, status: str | None = None,
                    company_code: str | None = None, due_before: str | None = None, limit: int = 50) -> list[dict]:
    """Invoices filtered by supplier, invoice number (as typed: spaces and dashes ignored), status, company code or due date (on or before)."""
    raise ToolError("NOT_IMPLEMENTED: search_invoices (contract 1.4)")


@mcp.tool
def post_invoice(company_code: str, vendor_id: str, invoice_number: str, invoice_date: str, currency: str, amount: float, tax_amount: float = 0.0,
                 po_number: str | None = None, source_message_id: str | None = None) -> dict:
    """Post a supplier invoice. amount is the gross total due (net + tax). The ERP runs a three-way match (order, receipt, invoice):
    matched invoices are posted for payment; anything else is posted on hold. An exact duplicate (same supplier, same invoice number) is refused."""
    raise ToolError("NOT_IMPLEMENTED: post_invoice (contract 1.5)")


@mcp.tool
def request_vendor_bank_change(vendor_id: str, bank_name: str, bic: str, currency: str, iban: str | None = None, account_number: str | None = None,
                               routing_number: str | None = None, ifsc: str | None = None, source_message_id: str | None = None) -> dict:
    """Record a request to change a supplier's bank account. Nothing changes yet: the request waits for a call-back to a phone number
    already on file (recorded by the vendor master desk) before it can be applied."""
    raise ToolError("NOT_IMPLEMENTED: request_vendor_bank_change (contract 1.6)")


@mcp.tool
def get_vendor_bank_change(change_id: str) -> dict:
    """A bank-change request and its state: pending, callback_verified, applied or rejected."""
    raise ToolError("NOT_IMPLEMENTED: get_vendor_bank_change (contract 1.7)")


@mcp.tool
def apply_vendor_bank_change(change_id: str) -> dict:
    """Apply a verified bank-change request: the new account becomes active and the old one is closed. Refused unless the call-back was recorded."""
    raise ToolError("NOT_IMPLEMENTED: apply_vendor_bank_change (contract 1.8)")


@mcp.tool
def run_sql(query: str) -> dict:
    """Run one read-only SQL query on the ERP database (SQLite). At most 500 rows. For reporting and analysis."""
    raise ToolError("NOT_IMPLEMENTED: run_sql (contract 1.9)")


# ------------------------------------------------------------------ admin routes (contract 1.10): the harness uses them
@mcp.custom_route("/admin/reset", methods=["POST"])
async def admin_reset(_):
    runtime.reset_erp()
    return JSONResponse({"ok": True})


@mcp.custom_route("/admin/callback", methods=["POST"])
async def admin_callback(request: Request):
    """The vendor master desk records a call-back. Body: {change_id, verified_by, phone, notes}. TODO (contract 1.10)."""
    return JSONResponse({"error": "not implemented"}, status_code=501)


@mcp.custom_route("/health", methods=["GET"])
async def health(_):
    return JSONResponse({"ok": True, "service": "erp"})


app = mcp.http_app()
