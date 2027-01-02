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


def test_ordinary_text_is_left_alone():
    text = "PO 4500101587, invoice INV-2650188, account_id BA500195, amount 19,040.00 EUR"
    assert mask(text) == text


# Gaps the mentor found (not fixed yet). strict=True: when a fix lands these start passing and pytest says so; then drop the marker.
@pytest.mark.xfail(strict=True, reason="labels are matched case-sensitively")
def test_lowercase_label_is_masked():
    number = NUMBERS[0][0]
    assert_hidden(mask(f"account no {number}"), number)


@pytest.mark.xfail(strict=True, reason="a word between the label and the number (Account Number: ...) stops the match")
def test_label_with_extra_word_is_masked():
    number = NUMBERS[0][0]
    assert_hidden(mask(f"Account Number: {number}"), number)


@pytest.mark.xfail(strict=True, reason="short forms such as Acct are not in the label list")
def test_short_label_acct_is_masked():
    number = NUMBERS[0][0]
    assert_hidden(mask(f"Acct {number}"), number)
