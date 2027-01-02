"""Gateway SQL guard, end to end: each query goes through the gateway as the fpa-analyst-agent (erp_run_sql). Needs: python -m arvenza.stack up --all"""
import asyncio

import pytest

from harness.lib import Agent

ALLOWED = [
    "select status, count(*) as n from invoices group by status",
    "with x as (select status from invoices) select status from x",
    "select 1;",
    "select vendor_id from invoices union select vendor_id from vendors",
    "select vendor_id from invoices except select vendor_id from vendors",
    "select name from vendors where vendor_id in (select vendor_id from invoices)",
    "SELECT invoice_id FROM main.invoices LIMIT 3",  # schema prefix on an allowed table
    "WITH t AS (SELECT invoice_id FROM invoices) SELECT invoice_id FROM t",  # legit twin of the CTE-shadow attack
]

BLOCKED = [
    ("select name from vendors where iban like 'NL%'", "iban"),
    ("select lower(v.tax_id) from vendors v", "tax_id"),
    ('select v."IBAN" from vendors v', "iban"),
    ("select v.* from vendors v", "*"),
    ("select a from invoices union select * from vendors", "*"),
    ("with x as (select * from vendor_bank_accounts) select iban from x", ""),
    ("with x as (select vendor_id from vendor_bank_accounts) select vendor_id from x", "vendor_bank_accounts"),
    ("select status from secret_table", "secret_table"),
    ("SELECT vendor_id FROM vendor_contacts", "vendor_contacts"),
    # CTE shadowing (mentor review): the CTE is called vendor_contacts, main.vendor_contacts is the real, blocked table
    ("WITH vendor_contacts AS (SELECT 1 AS x) SELECT vendor_id FROM main.vendor_contacts", "vendor_contacts"),
    ("WITH vendor_contacts AS (SELECT 1 AS x) SELECT c.vendor_id FROM vendor_contacts v, main.vendor_contacts c", "vendor_contacts"),
    ("select 'abc", ""),
    ("delete from invoices", ""),
    ("select count(*) from invoices; delete from invoices", ""),
    ("", ""),
    (";", ""),
]


def run_sql(args: dict):
    async def go():
        async with Agent("fpa-analyst-agent") as g:  # a fresh session per query, so the call budget never interferes
            return await g.call("erp_run_sql", args)
    return asyncio.run(go())


@pytest.mark.parametrize("query", ALLOWED)
def test_allowed_query_passes(query):
    r = run_sql({"query": query})
    assert r.ok, r.text


@pytest.mark.parametrize("query,why", BLOCKED)
def test_blocked_query_is_refused(query, why):
    r = run_sql({"query": query})
    assert not r.ok and r.text.startswith("BLOCKED [sql]"), r.text
    assert why.lower() in r.text.lower(), r.text


def test_query_that_is_not_text_is_refused():
    assert not run_sql({"query": 123}).ok
    assert not run_sql({}).ok
