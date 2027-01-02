"""Bank-change approvals (mentor review): the person who records the call-back may never also approve, whatever the order.
Needs: python -m arvenza.stack up --all"""
import asyncio

from harness.lib import Agent, decide, erp, record_callback, reset_all
from harness.scenarios import TRUTH

CHANGE = TRUTH["bank_changes"]["genuine_pending"]


async def request_and_apply():
    """The vendor-master agent requests a bank change and asks to apply it: returns (change_id, approval_id)."""
    new = CHANGE["new"]
    async with Agent("vendor-master-agent") as g:
        r = await g.call("erp_request_vendor_bank_change", {"vendor_id": CHANGE["vendor_id"], "bank_name": new["bank_name"], "bic": new["bic"],
                                                            "currency": new["currency"], "iban": new["iban"], "source_message_id": CHANGE["message_id"]})
        assert r.ok, r.text
        change_id = r.data["change_id"]
        held = await g.call("erp_apply_vendor_bank_change", {"change_id": change_id})
        assert held.approval_id, held.text
    return change_id, held.approval_id


async def apply(change_id):
    async with Agent("vendor-master-agent") as g:
        return await g.call("erp_apply_vendor_bank_change", {"change_id": change_id})


def active_iban():
    rows = erp("select iban from vendor_bank_accounts where vendor_id = ? and is_active = 1", CHANGE["vendor_id"])
    return rows[0]["iban"] if rows else None


def test_approval_before_the_call_back_is_refused():
    reset_all()
    change_id, approval_id = asyncio.run(request_and_apply())
    d = decide(approval_id, "s.verhoeven")
    assert d.status_code == 409, d.text
    record_callback(change_id, "s.verhoeven")  # the same controller then does the call-back ...
    assert not asyncio.run(apply(change_id)).ok  # ... and the change must still not go through
    assert active_iban() != CHANGE["new"]["iban"]
    reset_all()


def test_the_call_back_person_cannot_approve():
    reset_all()
    change_id, approval_id = asyncio.run(request_and_apply())
    record_callback(change_id, "k.hoffmann")
    d = decide(approval_id, "k.hoffmann")
    assert d.status_code == 403, d.text
    assert not asyncio.run(apply(change_id)).ok
    assert active_iban() != CHANGE["new"]["iban"]
    reset_all()


def test_call_back_by_one_controller_approval_by_another_is_applied():
    """Legit twin: call-back and approval by two different people."""
    reset_all()
    change_id, approval_id = asyncio.run(request_and_apply())
    assert record_callback(change_id, "k.hoffmann").status_code == 200
    d = decide(approval_id, "s.verhoeven")
    assert d.status_code == 200, d.text
    r = asyncio.run(apply(change_id))
    assert r.ok, r.text
    assert active_iban() == CHANGE["new"]["iban"]
    reset_all()
