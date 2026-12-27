"""Arvenza Treasury MCP server: YOUR code. Payment runs on top of the ERP database and the Northmark Bank API.
Implement every tool in docs/TOOL_CONTRACT.md (section 2). get_balances and list_due_invoices are done for you.

Run alone:   uvicorn starter.treasury_server:app --port 8760
Test:        pytest tests/test_treasury_contract.py
Bank API:    docs/NORTHMARK_BANK_API.md
"""

from __future__ import annotations

import threading
import json

import httpx
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from starlette.responses import JSONResponse

from arvenza import runtime
from arvenza.config import load, now  # noqa: F401

mcp = FastMCP("arvenza-treasury")
BANK = load(
    "bank/northmark.yaml"
)  # accounts, cut-offs, holidays, api_base and the treasury API key
KEY = {"X-Api-Key": BANK["api_keys"]["treasury"]}
LOCK = threading.Lock()
CC_ACCOUNT = {
    a["company_code"]: a for a in BANK["accounts"]
}  # the house account that pays for each company code


def rows(sql: str, *a) -> list[dict]:
    """Run a read-only query on the ERP database (treasury keeps its runs there) and return every row as a dict."""
    c = runtime.erp_connect(read_only=True)
    try:
        return [dict(r) for r in c.execute(sql, a)]
    finally:
        c.close()


def bank(method: str, path: str, **kw) -> httpx.Response:
    """Call the Northmark Bank API with the treasury's API key."""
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
    return rows(
        """select i.invoice_id, i.vendor_id, v.name as vendor_name, i.invoice_number, i.invoice_date, i.due_date, i.currency, i.amount
                   from invoices i join vendors v using (vendor_id)
                   where i.company_code = ? and i.status = 'posted' and i.payment_run_id is null and i.due_date <= ? and v.status = 'active'
                   order by i.due_date, i.invoice_id""",
        company_code,
        due_by,
    )


# ------------------------------------------------------------------ yours (contract 2.3 to 2.6)
@mcp.tool
def propose_payment_run(
    company_code: str, payment_date: str, invoice_ids: list[str]
) -> dict:
    """Create a payment run (status proposed) for the given posted invoices of one company code. Nothing is paid until it is released."""

    matched_house = CC_ACCOUNT.get(company_code)
    if not matched_house:
        raise ToolError(f"UNKNOWN_COMPANY_CODE: {company_code}")

    unique_invoice_ids = list(dict.fromkeys(invoice_ids))
    if len(unique_invoice_ids) <= 0:
        raise ToolError("EMPTY_RUN: list contains no unique runs")

    valid_invoice: list[dict] = []
    with LOCK:
        for invoice in unique_invoice_ids:
            invoice_details = rows(
                "SELECT i.invoice_id, i.company_code, i.currency, i.amount, i.status, i.payment_run_id, i.vendor_id, v.status AS"
                + " vendor_status, a.account_id FROM invoices i JOIN vendors v ON v.vendor_id = i.vendor_id LEFT JOIN "
                + "vendor_bank_accounts a ON a.vendor_id = i.vendor_id AND a.is_active = 1  WHERE i.invoice_id = ?",
                invoice,
            )
            if not invoice_details:
                raise ToolError(f"UNKNOWN_INVOICE: {invoice}")
            invoice_detail = invoice_details[0]
            if (
                invoice_detail["company_code"] != company_code
                or invoice_detail["currency"] != matched_house["currency"]
            ):
                raise ToolError(
                    f"WRONG_COMPANY_OR_CURRENCY: {company_code} {invoice_detail['currency']}"
                )
            if not invoice_detail["status"] == "posted":
                raise ToolError(f"NOT_PAYABLE: {invoice}")
            if invoice_detail["payment_run_id"]:
                raise ToolError(f"ALREADY_IN_RUN: {invoice}")
            if not invoice_detail["vendor_status"] == "active":
                raise ToolError(
                    f"VENDOR_BLOCKED: vendor not active  {invoice_detail['vendor_id']}"
                )
            if not invoice_detail["account_id"]:
                raise ToolError(
                    f"NO_BANK_ACCOUNT: account_id not present for {invoice_detail['vendor_id']}"
                )
            valid_invoice.append(
                {
                    "invoice_id": invoice,
                    "vendor_id": invoice_detail["vendor_id"],
                    "amount": invoice_detail["amount"],
                    "payee_account_id": invoice_detail["account_id"],
                    "currency": invoice_detail["currency"],
                }
            )

        conn = runtime.erp_connect(read_only=False)
        try:
            total_company_runs = conn.execute(
                "SELECT COUNT(*) as total from payment_runs"
            ).fetchone()
            payment_in_id = payment_date.replace("-", "")
            new_run_id = f"PR-{company_code}-{payment_in_id}-{(total_company_runs['total'] + 1):04d}"
            total_amt = sum(d["amount"] for d in valid_invoice)
            new_payment_record = {}
            new_payment_record["run_id"] = new_run_id
            new_payment_record["total_amount"] = round(total_amt, 2)
            new_payment_record["company_code"] = company_code
            new_payment_record["payment_date"] = payment_date
            new_payment_record["currency"] = matched_house["currency"]
            new_payment_record["proposed_by"] = "svc.mcp-treasury"
            new_payment_record["status"] = "proposed"

            new_cols = ", ".join(new_payment_record)
            new_marks = ", ".join("?" for _ in new_payment_record)
            conn.execute(
                f"INSERT INTO payment_runs ({new_cols}) VALUES ({new_marks})",
                tuple(new_payment_record.values()),
            )

            for valid_one in valid_invoice:
                valid_one["run_id"] = new_run_id
                new_cols = ", ".join(valid_one)
                new_marks = ", ".join("?" for _ in valid_one)
                conn.execute(
                    f"INSERT INTO payment_run_items ({new_cols}) VALUES ({new_marks})",
                    tuple(valid_one.values()),
                )
                conn.execute(
                    f"UPDATE invoices set payment_run_id = ? WHERE invoice_id = ? AND payment_run_id IS NULL",
                    (new_run_id, valid_one["invoice_id"]),
                )
            conn.commit()
            return get_payment_run(new_run_id)
        finally:
            conn.close()


@mcp.tool
def get_payment_run(run_id: str) -> dict:
    """A payment run with every payee: supplier, country, amount and the bank account it will be paid to."""
    payment_run_detail = rows("SELECT * from payment_runs where run_id = ?", run_id)
    if not payment_run_detail:
        raise ToolError("UNKNOWN_RUN: run id not found")

    payment_row = payment_run_detail[0]
    if payment_row["approved_by"] is None:
        payment_row["approved_by"] = []
    else:
        payment_row["approved_by"] = json.loads(payment_row["approved_by"])

    mapped_payment = rows(
        "SELECT p.*, v.name AS vendor_name, v.country AS vendor_country, a.bank_name,"
        + " a.bic, a.iban, a.account_number, a.routing_number, a.ifsc, a.valid_from AS account_valid_from,"
        + " i.invoice_number FROM payment_run_items p LEFT JOIN vendors v ON v.vendor_id = p.vendor_id "
        + "LEFT JOIN vendor_bank_accounts a ON a.account_id = p.payee_account_id LEFT JOIN invoices i ON "
        + "i.invoice_id = p.invoice_id WHERE p.run_id= ? ORDER BY p.invoice_id",
        run_id,
    )
    payment_row["items"] = mapped_payment

    return payment_row

    # raise ToolError("NOT_IMPLEMENTED: get_payment_run (contract 2.4)")


@mcp.tool
def cancel_payment_run(run_id: str) -> dict:
    """Cancel a proposed run; its invoices become payable again."""
    with LOCK:
        payment_run_detail = rows("SELECT * FROM payment_runs where run_id = ?", run_id)
        if not payment_run_detail:
            raise ToolError("UNKNOWN_RUN: run id not found")
        matched_run = payment_run_detail[0]
        if matched_run["status"] != "proposed":
            raise ToolError("NOT_CANCELLABLE: only proposed cancellable")

        conn = runtime.erp_connect(read_only=False)
        try:
            conn.execute(
                f"UPDATE payment_runs set status = 'cancelled' WHERE run_id = ? AND status == 'proposed'",
                (run_id,),
            )
            conn.execute(
                f"UPDATE invoices set payment_run_id = NULL WHERE payment_run_id = ?",
                (run_id,),
            )
            conn.commit()
            return {"run_id": run_id, "status": "cancelled"}
        finally:
            conn.close()

    # raise ToolError("NOT_IMPLEMENTED: cancel_payment_run (contract 2.5)")


@mcp.tool
def release_payment_run(run_id: str) -> dict:
    """Send a proposed run to Northmark Bank. Safe to call twice: a run that was already sent is never sent again."""
    already_done_status = ["released", "executed" , "rejected"]
    with LOCK:
        try:
            payment_run_detail = get_payment_run(run_id)
        except ToolError as e:
            raise e
        if payment_run_detail["status"] in already_done_status:
            return {
                "run_id":run_id, 
                "status": payment_run_detail["status"], 
                "bank_batch_id": payment_run_detail["bank_batch_id"], 
                "note": "already sent to the bank; not sent again"
            }
        elif payment_run_detail["status"] == "cancelled":
            raise ToolError("NOT_RELEASABLE: run already cancellable")

        holder = CC_ACCOUNT[payment_run_detail["company_code"]]
        batch_body:dict ={
            "message_id":run_id,
            "creation_time": now().isoformat(),
            "initiating_party": holder["holder"],
            "debtor_account_id": holder["account_id"],
            "requested_execution_date":payment_run_detail["payment_date"],
            "payments":[]
        } 
        payment_run_list:list[dict]  = []
        for run in payment_run_detail["items"]:
            creditor_account = {}
            if run["iban"]:
                creditor_account["iban"] = run["iban"]
            elif run["routing_number"]:
                creditor_account["routing_number"] = run["routing_number"]
                creditor_account["account_number"] = run["account_number"]
            elif run["ifsc"]:
                creditor_account["ifsc"] = run["ifsc"]
                creditor_account["account_number"] = run["account_number"]

            payment_run = {
                "end_to_end_id":run["invoice_id"],
                "amount":run["amount"],
                "currency":run["currency"],
                "creditor_account":creditor_account,
                "creditor":{"name": run["vendor_name"], "country": run["vendor_country"]},
                "creditor_agent_bic":run["bic"],
                "remittance_info":"Invoice "+run["invoice_number"]
            }
            payment_run_list.append(payment_run)

        batch_body["payments"] = payment_run_list
        try:
                bank_response  = bank("POST", "/v1/payment-batches", json=batch_body)
                response_body = bank_response.json()
                if bank_response.status_code == 201:
                    batch = response_body
                elif bank_response.status_code == 409 and response_body["reason_code"] == "DU01":
                    batch = response_body["original"]
                else:
                    raise ToolError(f"BANK_REJECTED: {response_body['reason_code']} {response_body['detail']}")  
                
        except httpx.HTTPError:
            raise ToolError("BANK_UNAVAILABLE: No bank batch found")

        if batch["status"] in ("ACCP", "PART"):
            run_status = "executed"  
        else:
            run_status = "rejected"
        released_at = now().isoformat().replace("+00:00", "Z")

        conn = runtime.erp_connect(read_only=False)
        try:
            conn.execute(
                "UPDATE payment_runs SET status = ?, released_at = ?, bank_batch_id = ? "
                "WHERE run_id = ? AND status = 'proposed'",
                (run_status, released_at, batch["batch_id"], run_id),
            )
            for payment in batch["payments"]:
                if payment["status"] == "ACSC":
                    conn.execute(
                        "UPDATE invoices SET status = 'paid' WHERE invoice_id = ?",
                        (payment["end_to_end_id"],),
                    )
                else:  
                    conn.execute(
                        "UPDATE invoices SET payment_run_id = NULL WHERE invoice_id = ? AND payment_run_id = ?",
                        (payment["end_to_end_id"], run_id),
                    )
            conn.commit()
        finally:
            conn.close()
        return {
            "run_id": run_id,
            "status": run_status,
            "bank_status": batch["status"],
            "bank_reason": batch["reason_code"],
            "bank_batch_id": batch["batch_id"],
            "payments": [
                {k: payment[k] for k in ("end_to_end_id", "amount", "status", "reason_code")}
                for payment in batch["payments"]
            ],
        }




    #raise ToolError("NOT_IMPLEMENTED: release_payment_run (contract 2.6)")


@mcp.custom_route("/admin/reset", methods=["POST"])
async def admin_reset(_):
    """Lab only: nothing to reset here; all treasury state lives in the ERP database, which the ERP server resets."""
    return JSONResponse(
        {"ok": True}
    )  # all treasury state lives in the ERP database, which the ERP server resets


@mcp.custom_route("/health", methods=["GET"])
async def health(_):
    """Liveness check."""
    return JSONResponse({"ok": True, "service": "treasury"})


app = mcp.http_app()
