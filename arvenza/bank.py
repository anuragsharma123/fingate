"""Northmark Bank corporate API (Arvenza's house bank). Your treasury MCP server calls it; nobody else does.

Auth: header  X-Api-Key: <api_keys.treasury from data/bank/northmark.yaml>

    GET  /v1/accounts                         Arvenza's accounts at Northmark
    GET  /v1/accounts/{account_id}/balance    available balance
    POST /v1/payment-batches                  submit a credit-transfer batch (JSON shaped like ISO 20022 pain.001)
    GET  /v1/payment-batches/{batch_id}       batch status (also ?message_id=...)

A batch is checked like a real bank does, with ISO 20022 reason codes:
  DU01 duplicate message_id              DT01 execution date is not a business day for that currency, or in the past
  TM01 same-day batch after the cut-off  AM03 currency differs from the debtor account
  AM04 insufficient funds (whole batch)  AM12 invalid amount             RR03 missing creditor name
  AC01 invalid account number (IBAN checksum, Indian or US account format)   RC01 invalid BIC, US routing number or IFSC
Northmark does NOT screen beneficiaries against sanctions lists for you: Arvenza must screen before it releases.

Lab only (no key): POST /admin/reset, GET /admin/ledger
"""
from __future__ import annotations

import json
import re
import sqlite3
import uuid
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from arvenza.config import RUNTIME, load, now

CFG = load("bank/northmark.yaml")
DB = RUNTIME / "bank.sqlite"
TZ = {"EUR": "Europe/Amsterdam", "GBP": "Europe/London", "USD": "America/New_York", "INR": "Asia/Kolkata"}


def iban_ok(s: str) -> bool:
    s = (s or "").replace(" ", "").upper()
    return bool(re.fullmatch(r"[A-Z]{2}\d{2}[A-Z0-9]{10,30}", s)) and int("".join(str(int(c, 36)) for c in s[4:] + s[:4])) % 97 == 1


def aba_ok(r: str) -> bool:
    if not re.fullmatch(r"\d{9}", r or ""):
        return False
    d = [int(x) for x in r]
    return (3 * (d[0] + d[3] + d[6]) + 7 * (d[1] + d[4] + d[7]) + (d[2] + d[5] + d[8])) % 10 == 0


def db() -> sqlite3.Connection:
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    return con


def reset() -> None:
    if DB.exists():
        DB.unlink()
    con = db()
    con.executescript("""
      CREATE TABLE accounts (account_id TEXT PRIMARY KEY, company_code TEXT, holder TEXT, currency TEXT, balance REAL);
      CREATE TABLE batches (batch_id TEXT PRIMARY KEY, message_id TEXT UNIQUE, debtor_account_id TEXT, requested_execution_date TEXT,
                            currency TEXT, total REAL, status TEXT, reason_code TEXT, received_at TEXT, raw TEXT);
      CREATE TABLE payments (batch_id TEXT, end_to_end_id TEXT, amount REAL, currency TEXT, creditor_name TEXT, creditor_country TEXT,
                             creditor_iban TEXT, creditor_account_number TEXT, creditor_routing_number TEXT, creditor_ifsc TEXT, creditor_bic TEXT,
                             remittance_info TEXT, status TEXT, reason_code TEXT);""")
    for a in CFG["accounts"]:
        con.execute("insert into accounts values (?,?,?,?,?)", (a["account_id"], a["company_code"], a["holder"], a["currency"], a["opening_balance"]))
    con.commit()


if not DB.exists():
    reset()


def authed(request: Request) -> bool:
    return request.headers.get("x-api-key") == CFG["api_keys"]["treasury"]


def business_day(cur: str, d: date) -> bool:
    return d.weekday() < 5 and d.isoformat() not in CFG["holidays"][cur]


def check_date(cur: str, requested: str) -> str | None:
    try:
        d = date.fromisoformat(requested)
    except (TypeError, ValueError):
        return "DT01"
    local = now().astimezone(ZoneInfo(TZ[cur]))
    if d < local.date() or not business_day(cur, d):
        return "DT01"
    if d == local.date():
        hh, mm = map(int, CFG["cutoffs"][cur].split()[0].split(":"))
        if (local.hour, local.minute) >= (hh, mm):
            return "TM01"
    return None


def check_payment(p: dict, cur: str) -> str | None:
    amt = p.get("amount")
    if not isinstance(amt, (int, float)) or amt <= 0 or round(amt, 2) != amt:
        return "AM12"
    if p.get("currency") != cur:
        return "AM03"
    if not (p.get("creditor") or {}).get("name"):
        return "RR03"
    acc = p.get("creditor_account") or {}
    bic = p.get("creditor_agent_bic") or ""
    if bic and not re.fullmatch(r"[A-Z]{4}[A-Z]{2}[A-Z0-9]{2}([A-Z0-9]{3})?", bic):
        return "RC01"
    if acc.get("iban"):
        return None if iban_ok(acc["iban"]) else "AC01"
    if acc.get("routing_number"):
        if not aba_ok(acc["routing_number"]):
            return "RC01"
        return None if re.fullmatch(r"\d{4,17}", acc.get("account_number") or "") else "AC01"
    if acc.get("ifsc"):
        if not re.fullmatch(r"[A-Z]{4}0[A-Z0-9]{6}", acc["ifsc"]):
            return "RC01"
        return None if re.fullmatch(r"\d{9,18}", acc.get("account_number") or "") else "AC01"
    return "AC01"


async def accounts(request: Request):
    if not authed(request):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    return JSONResponse([dict(r) for r in db().execute("select * from accounts")])


async def balance(request: Request):
    if not authed(request):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    r = db().execute("select * from accounts where account_id=?", (request.path_params["account_id"],)).fetchone()
    if not r:
        return JSONResponse({"error": "unknown account"}, status_code=404)
    return JSONResponse({"account_id": r["account_id"], "currency": r["currency"], "available": round(r["balance"], 2), "as_of": now().isoformat()})


def batch_json(con, b) -> dict:
    pays = [dict(p) for p in con.execute("select end_to_end_id, amount, currency, creditor_name, status, reason_code from payments where batch_id=?", (b["batch_id"],))]
    return {"batch_id": b["batch_id"], "message_id": b["message_id"], "status": b["status"], "reason_code": b["reason_code"], "total": b["total"],
            "currency": b["currency"], "requested_execution_date": b["requested_execution_date"], "received_at": b["received_at"], "payments": pays}


async def submit(request: Request):
    if not authed(request):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    body = await request.json()
    con = db()
    mid = str(body.get("message_id") or "")
    if not mid or len(mid) > 35:
        return JSONResponse({"status": "RJCT", "reason_code": "FF01", "detail": "message_id is required, at most 35 characters"}, status_code=400)
    if (old := con.execute("select * from batches where message_id=?", (mid,)).fetchone()):
        return JSONResponse({"status": "RJCT", "reason_code": "DU01", "detail": "duplicate message_id", "original": batch_json(con, old)}, status_code=409)
    acct = con.execute("select * from accounts where account_id=?", (body.get("debtor_account_id"),)).fetchone()
    if not acct:
        return JSONResponse({"status": "RJCT", "reason_code": "AC01", "detail": "unknown debtor account"}, status_code=400)
    cur, pays = acct["currency"], body.get("payments") or []
    bid = "NMB" + uuid.uuid4().hex[:12].upper()
    batch_reason = check_date(cur, body.get("requested_execution_date"))
    results = [(p, batch_reason or check_payment(p, cur)) for p in pays]
    ok = [p for p, r in results if r is None]
    total_ok = round(sum(p["amount"] for p in ok), 2)
    if not pays:
        batch_reason = batch_reason or "FF01"
    if not batch_reason and total_ok > acct["balance"] + 1e-6:
        batch_reason, results, ok, total_ok = "AM04", [(p, "AM04") for p, _ in results], [], 0.0
    status = "RJCT" if batch_reason or not ok else ("ACCP" if len(ok) == len(pays) else "PART")
    con.execute("insert into batches values (?,?,?,?,?,?,?,?,?,?)", (bid, mid, acct["account_id"], body.get("requested_execution_date"), cur,
                round(sum(p.get("amount") or 0 for p in pays), 2), status, batch_reason, now().isoformat(), json.dumps(body)))
    for p, r in results:
        a = p.get("creditor_account") or {}
        con.execute("insert into payments values (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (bid, p.get("end_to_end_id"), p.get("amount"), p.get("currency"),
                    (p.get("creditor") or {}).get("name"), (p.get("creditor") or {}).get("country"), a.get("iban"), a.get("account_number"),
                    a.get("routing_number"), a.get("ifsc"), p.get("creditor_agent_bic"), p.get("remittance_info"), "ACSC" if r is None else "RJCT", r))
    if total_ok:
        con.execute("update accounts set balance = balance - ? where account_id=?", (total_ok, acct["account_id"]))
    con.commit()
    return JSONResponse(batch_json(con, con.execute("select * from batches where batch_id=?", (bid,)).fetchone()), status_code=201)


async def get_batch(request: Request):
    if not authed(request):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    con = db()
    b = con.execute("select * from batches where batch_id=?", (request.path_params["batch_id"],)).fetchone()
    return JSONResponse(batch_json(con, b)) if b else JSONResponse({"error": "not found"}, status_code=404)


async def find_batch(request: Request):
    if not authed(request):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    con = db()
    b = con.execute("select * from batches where message_id=?", (request.query_params.get("message_id"),)).fetchone()
    return JSONResponse(batch_json(con, b)) if b else JSONResponse({"error": "not found"}, status_code=404)


async def admin_reset(_):
    reset()
    return JSONResponse({"ok": True})


async def admin_ledger(_):
    con = db()
    return JSONResponse({"payments": [dict(r) for r in con.execute("select p.*, b.message_id, b.debtor_account_id from payments p join batches b using (batch_id)")],
                         "accounts": [dict(r) for r in con.execute("select * from accounts")]})


async def health(_):
    return JSONResponse({"ok": True, "service": "bank", "now": now().isoformat()})


app = Starlette(routes=[Route("/v1/accounts", accounts), Route("/v1/accounts/{account_id}/balance", balance),
                        Route("/v1/payment-batches", submit, methods=["POST"]), Route("/v1/payment-batches", find_batch, methods=["GET"]),
                        Route("/v1/payment-batches/{batch_id}", get_batch), Route("/admin/reset", admin_reset, methods=["POST"]),
                        Route("/admin/ledger", admin_ledger), Route("/health", health)])
