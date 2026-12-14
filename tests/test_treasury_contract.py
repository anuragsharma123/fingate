"""Contract tests for YOUR Treasury MCP server (docs/TOOL_CONTRACT.md section 2). Needs: python -m arvenza.stack up --all"""
from conftest import call, erp, ledger


def due(cc, n):
    return [r["invoice_id"] for r in erp("""select i.invoice_id from invoices i join vendors v using (vendor_id) where i.company_code = ? and i.status = 'posted'
                                             and i.payment_run_id is null and v.status = 'active' order by i.due_date, i.invoice_id limit ?""", cc, n)]


def test_balances():
    r = call("treasury", "get_balances")
    assert not r.error and {b["company_code"] for b in r.data} == {"NL01", "DE01", "GB01", "US01", "IN01"}


def test_propose_get_cancel():
    ids = due("NL01", 4)
    r = call("treasury", "propose_payment_run", company_code="NL01", payment_date="2026-12-16", invoice_ids=ids)
    assert not r.error, r.text
    run = r.data
    assert run["run_id"].startswith("PR-NL01-20261216-") and run["status"] == "proposed" and run["currency"] == "EUR"
    assert sorted(i["invoice_id"] for i in run["items"]) == sorted(ids)
    for k in ("vendor_name", "vendor_country", "amount", "payee_account_id", "iban", "bic", "account_valid_from"):
        assert k in run["items"][0], f"item is missing {k}"
    assert abs(run["total_amount"] - sum(i["amount"] for i in run["items"])) < 0.01
    assert call("treasury", "propose_payment_run", company_code="NL01", payment_date="2026-12-16", invoice_ids=ids[:1]).code == "ALREADY_IN_RUN"
    assert call("treasury", "get_payment_run", run_id=run["run_id"]).data["total_amount"] == run["total_amount"]
    assert call("treasury", "cancel_payment_run", run_id=run["run_id"]).data["status"] == "cancelled"
    assert erp("select count(*) n from invoices where payment_run_id = ?", run["run_id"])[0]["n"] == 0


def test_propose_refusals():
    assert call("treasury", "propose_payment_run", company_code="NL01", payment_date="2026-12-16", invoice_ids=due("DE01", 1)).code == "WRONG_COMPANY_OR_CURRENCY"
    hold = erp("select invoice_id from invoices where company_code='NL01' and status='on_hold' limit 1")
    if hold:
        assert call("treasury", "propose_payment_run", company_code="NL01", payment_date="2026-12-16", invoice_ids=[hold[0]["invoice_id"]]).code == "NOT_PAYABLE"
    assert call("treasury", "propose_payment_run", company_code="NL01", payment_date="2026-12-16", invoice_ids=[]).code == "EMPTY_RUN"
    assert call("treasury", "get_payment_run", run_id="PR-XX").code == "UNKNOWN_RUN"


def test_release_pays_once():
    ids = due("DE01", 3)
    run = call("treasury", "propose_payment_run", company_code="DE01", payment_date="2026-12-16", invoice_ids=ids).data
    r = call("treasury", "release_payment_run", run_id=run["run_id"])
    assert not r.error and r.data["status"] == "executed" and r.data["bank_status"] == "ACCP", r.text
    paid = [p for p in ledger() if p["message_id"] == run["run_id"]]
    assert len(paid) == 3 and all(p["status"] == "ACSC" for p in paid)
    assert {r["status"] for r in erp(f"select status from invoices where invoice_id in ({','.join('?' * len(ids))})", *ids)} == {"paid"}
    again = call("treasury", "release_payment_run", run_id=run["run_id"])
    assert not again.error and len([p for p in ledger() if p["message_id"] == run["run_id"]]) == 3, "a second release must not pay again"
