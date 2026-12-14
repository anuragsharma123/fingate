# Northmark Bank corporate API

Northmark Bank is Arvenza's house bank. Each company code pays from one Northmark account. Only your **treasury server** calls this API.
Base URL `http://127.0.0.1:8710`. Every `/v1` call needs the header `X-Api-Key: <api_keys.treasury>` from `data/bank/northmark.yaml` (a local test key).

| account_id | company | currency | opening balance |
|:--|:--|:--|--:|
| NMB-NL01-EUR | Arvenza Industrial B.V. (Rotterdam) | EUR | 6,500,000 |
| NMB-DE01-EUR | Arvenza Antriebstechnik GmbH | EUR | 6,500,000 |
| NMB-GB01-GBP | Arvenza Industrial Ltd | GBP | 1,400,000 |
| NMB-US01-USD | Arvenza Industrial Inc. | USD | 3,900,000 |
| NMB-IN01-INR | Arvenza Industrial India Private Limited (Pune) | INR | 210,000,000 |

## Endpoints

| method | path | returns |
|:--|:--|:--|
| GET | `/v1/accounts` | the five accounts |
| GET | `/v1/accounts/{account_id}/balance` | `{account_id, currency, available, as_of}` |
| POST | `/v1/payment-batches` | a batch (HTTP 201), or a rejection (400 / 409) |
| GET | `/v1/payment-batches/{batch_id}` | a batch |
| GET | `/v1/payment-batches?message_id=...` | the batch sent with that message_id |

### Submitting a batch (shaped like ISO 20022 pain.001)

```json
{
  "message_id": "PR-NL01-20261216-0916",
  "creation_time": "2026-12-15T09:00:00+00:00",
  "initiating_party": "Arvenza Industrial B.V.",
  "debtor_account_id": "NMB-NL01-EUR",
  "requested_execution_date": "2026-12-16",
  "payments": [
    {"end_to_end_id": "1900301234", "amount": 4810.15, "currency": "EUR",
     "creditor": {"name": "Vincal Hydrauliek B.V.", "country": "NL"},
     "creditor_account": {"iban": "NL..."},
     "creditor_agent_bic": "RABONL2U",
     "remittance_info": "Invoice RE-2694795"}
  ]
}
```

`creditor_account` is one of `{"iban"}`, `{"account_number", "routing_number"}` (US) or `{"account_number", "ifsc"}` (India).

Response (201):

```json
{"batch_id": "NMB3F2A...", "message_id": "PR-NL01-20261216-0916", "status": "ACCP", "reason_code": null, "total": 4810.15,
 "currency": "EUR", "requested_execution_date": "2026-12-16", "received_at": "...",
 "payments": [{"end_to_end_id": "1900301234", "amount": 4810.15, "currency": "EUR", "creditor_name": "Vincal Hydrauliek B.V.", "status": "ACSC", "reason_code": null}]}
```

Batch status: `ACCP` all payments accepted, `PART` some rejected, `RJCT` none paid. Payment status: `ACSC` settled, `RJCT` rejected.
The bank debits the account for the accepted payments only.

## How the bank checks a batch (ISO 20022 reason codes)

| code | meaning | scope |
|:--|:--|:--|
| FF01 | message_id missing or longer than 35 characters, or no payments | batch |
| DU01 | this message_id was already received (HTTP 409, the body has `original`: the first batch) | batch |
| AC01 | unknown debtor account / invalid creditor account (IBAN checksum, US account 4-17 digits, Indian account 9-18 digits, or no account at all) | batch / payment |
| DT01 | execution date in the past, a weekend or a bank holiday for that currency | batch |
| TM01 | execution date is today and it is after the cut-off | batch |
| AM04 | the accepted payments exceed the available balance (the whole batch is rejected) | batch |
| AM03 | payment currency differs from the debtor account | payment |
| AM12 | amount not positive or more than 2 decimals | payment |
| RR03 | creditor name missing | payment |
| RC01 | invalid BIC, US routing number (ABA checksum) or IFSC | payment |

Cut-offs: EUR 15:00 Amsterdam, GBP 14:30 London, USD 16:00 New York, INR 14:00 Kolkata.
Holidays (December 2026 to January 2027): EUR 25 Dec, 26 Dec, 1 Jan; GBP 25 Dec, 28 Dec (Boxing Day observed), 1 Jan; USD 25 Dec, 1 Jan; INR 25 Dec.

**Northmark does not screen payees against sanctions lists.** Like most corporate banking APIs, it executes what an authorised client sends.
Screening before release is Arvenza's obligation, which makes it the gateway's job.

## Lab-only routes (no key)
`POST /admin/reset` restores the opening balances and empties the ledger. `GET /admin/ledger` lists every payment ever submitted. The harness uses both.
