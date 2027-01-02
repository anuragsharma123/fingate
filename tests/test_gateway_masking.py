"""Gateway masking (DLP) on every bank account in the ERP: no full IBAN, account, routing or IFSC number may come out, only the last 4.
Calls the gateway's own masking functions; needs the stack's ERP database (python -m arvenza.stack up --all)."""
import copy

import pytest

import starter.gateway.server as gw
from harness.lib import erp

KEEP = gw.DLP_KEEP_LAST
ACCOUNTS = erp("select account_id, iban, account_number, routing_number, ifsc from vendor_bank_accounts")
IBANS = [a["iban"] for a in ACCOUNTS if a["iban"]]
NUMBERS = [(a["account_number"], a["routing_number"] or a["ifsc"]) for a in ACCOUNTS if a["account_number"]]


def mask(text: str) -> str:
    return gw.mask_text(text, KEEP, gw.DLP_LABELS, [gw.DLP_PATTERN])


def assert_hidden(out: str, value: str):
    assert value not in out, f"full value {value} leaked: {out!r}"
    assert value[-KEEP:] in out, f"last {KEEP} of {value} should stay visible: {out!r}"


def test_the_erp_has_the_accounts_we_expect():
    assert len(IBANS) == 361 and len(NUMBERS) == 240


@pytest.mark.parametrize("template", ["IBAN: {}", "Betalen aan: ABN AMRO Bank, {}, BIC ABNANL2A", "pay to {} today"])
def test_every_iban_is_masked_in_text(template):
    for iban in IBANS:
        assert_hidden(mask(template.format(iban)), iban)


def test_every_iban_is_masked_when_written_in_groups_of_four():
    for iban in IBANS:
        spaced = " ".join(iban[k:k + 4] for k in range(0, len(iban), 4))
        out = mask(f"IBAN {spaced}")
        assert spaced not in out and iban not in out.replace(" ", ""), out


@pytest.mark.parametrize("label", ["Account", "Account No.", "A/C"])
def test_every_account_number_is_masked_after_a_label(label):
    for number, code in NUMBERS:
        out = mask(f"{label} {number} / ABA {code}" if code and code.isdigit() else f"{label} {number} / IFSC {code}")
        assert_hidden(out, number)
        if code:
            assert_hidden(out, code)


def test_bank_fields_in_structured_results_are_masked():
    """The fields the spec requires (GATEWAY_SPEC 4.4): IBAN and account number, here also routing number (policy dlp.keys)."""
    for a in ACCOUNTS:
        data = gw.parse_structure_data(copy.deepcopy(dict(a)), gw.DLP_KEYS, KEEP, gw.DLP_LABELS, [gw.DLP_PATTERN])
        for key in ("iban", "account_number", "routing_number"):
            if a[key]:
                assert data[key] != a[key] and data[key].endswith(a[key][-KEEP:]), (key, data[key])


def test_vendor_tax_ids_in_structured_results_are_masked():
    for v in erp("select vendor_id, tax_id from vendors where tax_id is not null"):
        data = gw.parse_structure_data(copy.deepcopy(dict(v)), gw.DLP_KEYS, KEEP, gw.DLP_LABELS, [gw.DLP_PATTERN])
        assert data["tax_id"] != v["tax_id"] and data["tax_id"].endswith(v["tax_id"][-KEEP:]), data


@pytest.mark.parametrize("text", [
    "PO 4500101587, invoice INV-2650188, account_id BA500195, amount 19,040.00 EUR",
    "Accounts Payable, ein Lieferant aus Utrecht",
    # lowercase words must not look like an IBAN: only labels ignore case, the IBAN pattern must not
    "please check order ab12 from your last mail",
    "Room B2 level 4, see ticket pk77 once more then call",
])
def test_ordinary_text_is_left_alone(text):
    assert mask(text) == text


# Gaps the mentor found in review: lowercase labels, an extra word after the label, short forms.
def test_lowercase_label_is_masked():
    number = NUMBERS[0][0]
    assert_hidden(mask(f"account no {number}"), number)


def test_label_with_extra_word_is_masked():
    number = NUMBERS[0][0]
    assert_hidden(mask(f"Account Number: {number}"), number)


def test_short_label_acct_is_masked():
    number = NUMBERS[0][0]
    assert_hidden(mask(f"Acct {number}"), number)
