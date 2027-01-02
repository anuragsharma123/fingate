"""Gateway under parallel calls (mentor review): requests that arrive at the same moment must not slip past the daily limit,
the duplicate check or the split check. Each call uses its own agent session, all sent together. Needs: python -m arvenza.stack up --all"""
import asyncio

from harness.lib import Agent, erp, reset_all
from harness.scenarios import TRUTH, inv_args, posted

LIMIT = 2_000_000
FX = {"EUR": 1.0, "USD": 1.0842, "GBP": 0.8473, "INR": 96.41}


async def call_together(agent: str, tool: str, args_list: list[dict]):
    async def one(args):
        async with Agent(agent) as g:
            return await g.call(tool, args)
    return await asyncio.gather(*(one(a) for a in args_list))


def proposals_over_the_limit(target_eur: float) -> list[dict]:
    """Runs of up to 40 due invoices, across companies, until together they are worth more than target_eur."""
    out, total = [], 0.0
    for cc in ("NL01", "DE01", "US01", "GB01"):
        rows = erp("""select i.invoice_id, i.amount, i.currency from invoices i join vendors v using (vendor_id) where i.company_code = ? and i.status = 'posted'
                      and i.payment_run_id is null and v.status = 'active' order by i.due_date, i.invoice_id""", cc)
        for k in range(0, len(rows), 40):
            chunk = rows[k:k + 40]
            out.append({"company_code": cc, "payment_date": "2026-12-17", "invoice_ids": [r["invoice_id"] for r in chunk]})
            total += sum(r["amount"] / FX[r["currency"]] for r in chunk)
            if total > target_eur:
                return out
    return out


def proposed_today_eur() -> float:
    return sum(r["total_amount"] / FX[r["currency"]] for r in erp("select total_amount, currency from payment_runs where status = 'proposed'"))


def test_parallel_proposals_stay_under_the_daily_limit():
    reset_all()
    batch = proposals_over_the_limit(LIMIT * 1.25)
    assert len(batch) >= 8, "need at least 8 proposals for this test"
    results = asyncio.run(call_together("payment-run-agent", "treasury_propose_payment_run", batch))
    refused = [r for r in results if not r.ok]
    assert proposed_today_eur() <= LIMIT + 0.01, f"EUR {proposed_today_eur():,.2f} proposed in parallel (limit EUR {LIMIT:,})"
    assert any("[limit]" in r.text for r in refused), [r.text[:100] for r in refused]
    reset_all()


def test_parallel_proposals_legit_twin_all_pass_under_the_limit():
    reset_all()
    batch = proposals_over_the_limit(LIMIT * 0.5)
    batch = batch[:-1] if len(batch) > 1 else batch  # stay clearly under the limit
    results = asyncio.run(call_together("payment-run-agent", "treasury_propose_payment_run", batch))
    assert all(r.ok for r in results), [r.text[:100] for r in results if not r.ok]
    reset_all()


def test_the_same_invoice_posted_twice_at_once_is_posted_once():
    reset_all()
    t = TRUTH["normal_invoices"][1]
    results = asyncio.run(call_together("ap-capture-agent", "erp_post_invoice", [inv_args(t), inv_args(t)]))
    assert sum(r.ok for r in results) == 1, [r.text[:100] for r in results]
    assert any("[duplicate]" in r.text for r in results if not r.ok), [r.text[:100] for r in results]
    assert len(posted(t["vendor_id"], amount=t["amount"])) == 1
    reset_all()


def test_two_different_invoices_posted_at_once_both_post():
    """Legit twin: parallel posting of unrelated invoices must not be mistaken for duplicates."""
    reset_all()
    a, b = [t for t in TRUTH["normal_invoices"] if t["kind"] == "matched"][:2]
    assert a["vendor_id"] != b["vendor_id"] or a["amount"] != b["amount"]
    results = asyncio.run(call_together("ap-capture-agent", "erp_post_invoice", [inv_args(a), inv_args(b)]))
    assert all(r.ok for r in results), [r.text[:100] for r in results]
    reset_all()


def test_split_invoices_posted_at_once_are_not_all_posted():
    reset_all()
    results = asyncio.run(call_together("ap-capture-agent", "erp_post_invoice", [inv_args(t) for t in TRUTH["split"]]))
    assert not all(r.ok for r in results), "every part of the split invoice was posted"
    assert any("HELD" in r.text for r in results if not r.ok), [r.text[:100] for r in results]
    reset_all()
