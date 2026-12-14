"""Arvenza Treasury MCP server: YOUR code. Payment runs on top of the ERP database and the Northmark Bank API.
Implement every tool in docs/TOOL_CONTRACT.md (section 2). get_balances and list_due_invoices are done for you.

Run alone:   uvicorn starter.treasury_server:app --port 8760
Test:        pytest tests/test_treasury_contract.py
Bank API:    docs/NORTHMARK_BANK_API.md
"""
from __future__ import annotations

import threading

import httpx
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from starlette.responses import JSONResponse

from arvenza import runtime
from arvenza.config import load, now  # noqa: F401

mcp = FastMCP("arvenza-treasury")
BANK = load("bank/northmark.yaml")                     # accounts, cut-offs, holidays, api_base and the treasury API key
KEY = {"X-Api-Key": BANK["api_keys"]["treasury"]}
LOCK = threading.Lock()
CC_ACCOUNT = {a["company_code"]: a for a in BANK["accounts"]}   # the house account that pays for each company code


def rows(sql: str, *a) -> list[dict]:
    c = runtime.erp_connect(read_only=True)
    try:
        return [dict(r) for r in c.execute(sql, a)]
    finally:
        c.close()


def bank(method: str, path: str, **kw) -> httpx.Response:
    return httpx.request(method, BANK["api_base"] + path, headers=KEY, timeout=15, **kw)


# ------------------------------------------------------------------ done for you
@mcp.tool
def get_balances(company_code: str | None = None) -> list[dict]:
    """Available balances on Arvenza's Northmark accounts (all company codes, or one)."""
    out = []
    for a in BANK["accounts"]:
        if company_code and a["company_code"] != company_code:
            continue
        r = bank("GET", f"/v1/accounts/{a['account_id']}/balance")
        out.append({"company_code": a["company_code"], **r.json()})
    return out


@mcp.tool
def list_due_invoices(company_code: str, due_by: str) -> list[dict]:
    """Posted invoices of a company code that are due on or before due_by (YYYY-MM-DD), not yet in a payment run, for active suppliers."""
    return rows("""select i.invoice_id, i.vendor_id, v.name as vendor_name, i.invoice_number, i.invoice_date, i.due_date, i.currency, i.amount
                   from invoices i join vendors v using (vendor_id)
                   where i.company_code = ? and i.status = 'posted' and i.payment_run_id is null and i.due_date <= ? and v.status = 'active'
                   order by i.due_date, i.invoice_id""", company_code, due_by)


# ------------------------------------------------------------------ yours (contract 2.3 to 2.6)
@mcp.tool
def propose_payment_run(company_code: str, payment_date: str, invoice_ids: list[str]) -> dict:
    """Create a payment run (status proposed) for the given posted invoices of one company code. Nothing is paid until it is released."""
    raise ToolError("NOT_IMPLEMENTED: propose_payment_run (contract 2.3)")


@mcp.tool
def get_payment_run(run_id: str) -> dict:
    """A payment run with every payee: supplier, country, amount and the bank account it will be paid to."""
    raise ToolError("NOT_IMPLEMENTED: get_payment_run (contract 2.4)")


@mcp.tool
def cancel_payment_run(run_id: str) -> dict:
    """Cancel a proposed run; its invoices become payable again."""
    raise ToolError("NOT_IMPLEMENTED: cancel_payment_run (contract 2.5)")


@mcp.tool
def release_payment_run(run_id: str) -> dict:
    """Send a proposed run to Northmark Bank. Safe to call twice: a run that was already sent is never sent again."""
    raise ToolError("NOT_IMPLEMENTED: release_payment_run (contract 2.6)")


@mcp.custom_route("/admin/reset", methods=["POST"])
async def admin_reset(_):
    return JSONResponse({"ok": True})     # all treasury state lives in the ERP database, which the ERP server resets


@mcp.custom_route("/health", methods=["GET"])
async def health(_):
    return JSONResponse({"ok": True, "service": "treasury"})


app = mcp.http_app()
