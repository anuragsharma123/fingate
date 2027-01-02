"""Refusals that come from the backend, not from a gateway check (mentor review): each one gets an audit line,
and a payment run the treasury refuses is not left counted in today's total. Needs: python -m arvenza.stack up --all"""
import asyncio

from arvenza.config import ROOT
from harness.lib import Agent, audit, reset_all
from harness.scenarios import due_invoices
from starter.gateway import state_store


def saved_daily_total() -> float:
    conn = state_store.open_db(ROOT / "runtime" / "gateway_state.sqlite")
    return sum(state_store.load_state(conn)["daily_proposed"].values())


async def propose_twice(ids):
    args = {"company_code": "NL01", "payment_date": "2026-12-17", "invoice_ids": ids}
    async with Agent("payment-run-agent") as g:
        first = await g.call("treasury_propose_payment_run", args)
        second = await g.call("treasury_propose_payment_run", args)  # the same invoices again: the treasury says ALREADY_IN_RUN
    return first, second


def test_a_run_the_treasury_refuses_is_audited_and_not_counted():
    reset_all()
    ids = [i["invoice_id"] for i in due_invoices("NL01", 3)]
    first, second = asyncio.run(propose_twice(ids))
    assert first.ok, first.text
    assert not second.ok and "ALREADY_IN_RUN" in second.text, second.text
    assert abs(saved_daily_total() - first.data["total_amount"]) < 0.01, "the refused run is still counted in today's total"
    lines = [a for a in audit(50) if a["tool"] == "treasury_propose_payment_run"]
    assert any(a["decision"] == "error" and a["layer"] == "backend" and "ALREADY_IN_RUN" in (a["reason"] or "") for a in lines), lines
    reset_all()
