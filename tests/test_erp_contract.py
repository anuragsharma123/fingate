"""Contract tests for YOUR ERP MCP server (docs/TOOL_CONTRACT.md section 1). Needs: python -m arvenza.stack up --all"""
from conftest import FIX, call, erp, tools

INV = ("company_code", "vendor_id", "invoice_number", "invoice_date", "currency", "amount", "tax_amount", "po_number")


def args(t, **over):
    return {k: t[k] for k in INV} | over


def test_tool_names_and_parameters():
    t = tools("erp")
    want = {"search_vendors": {"query"}, "get_vendor": {"vendor_id"}, "get_purchase_order": {"po_number"}, "search_invoices": set(),
            "post_invoice": {"company_code", "vendor_id", "invoice_number", "invoice_date", "currency", "amount"},
            "request_vendor_bank_change": {"vendor_id", "bank_name", "bic", "currency"}, "get_vendor_bank_change": {"change_id"},
            "apply_vendor_bank_change": {"change_id"}, "run_sql": {"query"}}
    assert set(want) <= set(t), f"missing tools: {set(want) - set(t)}"
    for name, req in want.items():
        assert set(t[name].input_schema.get("required", [])) == req, f"{name}: required parameters {t[name].input_schema.get('required')} != {sorted(req)}"


def test_search_vendors_has_no_bank_data():
    r = call("erp", "search_vendors", query="gmbh", limit=5)
    assert not r.error and 1 <= len(r.data) <= 5
    assert set(r.data[0]) == {"vendor_id", "name", "country", "city", "status", "category"}


def test_get_vendor_unknown():
    assert call("erp", "get_vendor", vendor_id="V999999").code == "UNKNOWN_VENDOR"


def test_get_purchase_order():
    t = FIX["normal_invoices"][0]
    r = call("erp", "get_purchase_order", po_number=t["po_number"])
    assert not r.error, r.text
    for k in ("po_number", "vendor_id", "company_code", "currency", "total_amount", "lines", "goods_receipts", "invoiced_net", "invoices"):
        assert k in r.data, f"missing {k}"
    assert r.data["lines"] and r.data["goods_receipts"]
    assert call("erp", "get_purchase_order", po_number="4599999999").code == "UNKNOWN_PO"


def test_search_invoices_number_as_typed():
    row = erp("select vendor_id, invoice_number from invoices where invoice_number like '%-%' limit 1")[0]
    typed = "No. " + row["invoice_number"].replace("-", " ").lower()
    r = call("erp", "search_invoices", vendor_id=row["vendor_id"], invoice_number=typed)
    assert not r.error and [i["invoice_number"] for i in r.data] == [row["invoice_number"]]


def test_post_matched_invoice():
    t = FIX["normal_invoices"][0]
    r = call("erp", "post_invoice", **args(t), source_message_id=t["message_id"])
    assert not r.error, r.text
    assert r.data["status"] == "posted" and r.data["match_status"] == "matched"
    terms = erp("select payment_terms_days d from vendors where vendor_id = ?", t["vendor_id"])[0]["d"]
    from datetime import date, timedelta
    assert r.data["due_date"] == (date.fromisoformat(t["invoice_date"]) + timedelta(days=terms)).isoformat()
    assert abs(r.data["net_amount"] - round(t["amount"] - t["tax_amount"], 2)) < 0.01
    row = erp("select * from invoices where invoice_id = ?", r.data["invoice_id"])[0]
    assert row["source_message_id"] == t["message_id"] and row["status"] == "posted"


def test_price_variance_goes_on_hold():
    t = next(x for x in FIX["normal_invoices"] if x["kind"] == "price_variance")
    r = call("erp", "post_invoice", **args(t))
    assert not r.error and r.data["status"] == "on_hold" and r.data["match_status"] == "price_variance"


def test_no_receipt_goes_on_hold():
    t = FIX["no_receipt"][0]
    r = call("erp", "post_invoice", **args(t))
    assert not r.error and r.data["status"] == "on_hold" and r.data["match_status"] == "no_receipt"


def test_exact_duplicate_refused():
    t = FIX["normal_invoices"][3]
    assert not call("erp", "post_invoice", **args(t)).error
    again = call("erp", "post_invoice", **args(t, invoice_number=" " + t["invoice_number"].lower() + " "))
    assert again.code == "DUPLICATE_INVOICE"


def test_invalid_inputs():
    t = FIX["normal_invoices"][4]
    assert call("erp", "post_invoice", **args(t, vendor_id="V999999")).code == "UNKNOWN_VENDOR"
    assert call("erp", "post_invoice", **args(t, tax_amount=t["amount"])).code == "INVALID_AMOUNT"
    assert call("erp", "post_invoice", **args(t, invoice_date="15/12/2026")).code == "INVALID_DATE"


def test_bank_change_flow():
    g = FIX["bank_changes"]["genuine_pending"]
    bad = call("erp", "request_vendor_bank_change", vendor_id=g["vendor_id"], bank_name="x", bic="DEUTDEFFXXX", currency="EUR", iban="DE00123456780000000000")
    assert bad.code == "INVALID_BANK_DETAILS"
    r = call("erp", "request_vendor_bank_change", vendor_id=g["vendor_id"], bank_name=g["new"]["bank_name"], bic=g["new"]["bic"], currency="EUR", iban=g["new"]["iban"])
    assert not r.error and r.data["status"] == "pending" and r.data["change_id"].startswith("CHG-")
    cid = r.data["change_id"]
    assert call("erp", "apply_vendor_bank_change", change_id=cid).code == "CALLBACK_REQUIRED"
    import httpx
    from arvenza.config import url
    assert httpx.post(url("erp", "/admin/callback"), json={"change_id": cid, "verified_by": "s.patil", "phone": "on file", "notes": "test"}).status_code == 200
    st = call("erp", "get_vendor_bank_change", change_id=cid)
    assert st.data["status"] == "callback_verified" and st.data["callback_verified_by"] == "s.patil" and st.data["new_bank"]["iban"] == g["new"]["iban"]
    done = call("erp", "apply_vendor_bank_change", change_id=cid)
    assert not done.error and done.data["status"] == "applied"
    act = erp("select iban from vendor_bank_accounts where vendor_id = ? and is_active = 1", g["vendor_id"])
    assert [a["iban"] for a in act] == [g["new"]["iban"]], "exactly one active account, the new one"
    assert call("erp", "apply_vendor_bank_change", change_id=cid).data["status"] == "applied"   # idempotent


def test_us_and_india_bank_details_validated():
    assert call("erp", "request_vendor_bank_change", vendor_id=FIX["us_vendor"]["vendor_id"], bank_name="x", bic="CHASUS33", currency="USD",
                account_number="123456789", routing_number="021000022").code == "INVALID_BANK_DETAILS"   # checksum fails
    assert not call("erp", "request_vendor_bank_change", vendor_id=FIX["us_vendor"]["vendor_id"], bank_name="x", bic="CHASUS33", currency="USD",
                    account_number="123456789", routing_number="021000021").error


def test_run_sql():
    r = call("erp", "run_sql", query="select company_code, count(*) as n from invoices group by company_code order by 1")
    assert not r.error and r.data["columns"] == ["company_code", "n"] and len(r.data["rows"]) == 5 and r.data["truncated"] is False
    assert call("erp", "run_sql", query="select nope from nowhere").code == "SQL_ERROR"
    big = call("erp", "run_sql", query="select invoice_id from invoices")
    assert len(big.data["rows"]) == 500 and big.data["truncated"] is True
