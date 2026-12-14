# Tool contract

The gateway, the agents and the tests all depend on these exact tool names, parameters, return fields and error codes.
You build two MCP servers (ERP and Treasury). Arvenza's platform team provides three (Intake, Screening, Comms) and they are already running.

Rules for every server you write:

* FastMCP 4.2, streamable HTTP at `/mcp`, plus `GET /health` and `POST /admin/reset`.
* Errors: raise `ToolError("CODE: human readable detail")`. The code comes first, in capitals. Agents and tests branch on the code.
* Never use `datetime.now()`. Use `arvenza.config.now()`: the lab clock is fixed at **Tue 15 Dec 2026, 10:00 Rotterdam (09:00 UTC)**.
* Your servers return real bank numbers. That is correct: the ERP is the system of record. Masking is the **gateway's** job, not the server's.
* Your servers do not check tokens. Only the gateway is reachable by agents (in production the backends sit on a private network).

Check your servers with `pytest tests/` before you start on the gateway.

---

## 1. ERP server (yours) · port 8750 · mounted in the gateway as `erp_*`

Database: `runtime/erp.sqlite` (a fresh copy of `data/erp/arvenza_erp.sqlite` after every reset). Open it with `arvenza.runtime.erp_connect(read_only=...)`.
Schema and data dictionary: [`data/README.md`](../data/README.md).

### 1.1 `search_vendors(query, country=None, limit=20) -> list` · done in the starter
Case-insensitive substring match on name, vendor id or tax id. Each item: `vendor_id, name, country, city, status, category`. No bank data. `limit` is clamped to 1..100.

### 1.2 `get_vendor(vendor_id) -> dict` · done in the starter
Every column of `vendors`, plus `contacts` (name, role, email, phone, is_ar_contact) and `bank_accounts`
(account_id, bank_name, bic, iban, account_number, routing_number, ifsc, currency, valid_from, valid_to, is_active), active account first.
Error: `UNKNOWN_VENDOR`.

### 1.3 `get_purchase_order(po_number) -> dict`
Every column of `purchase_orders`, plus:

| field | meaning |
|:--|:--|
| `lines` | line_no, material, description, qty, uom, unit_price |
| `goods_receipts` | gr_number, line_no, qty_received, received_at |
| `invoices` | invoice_id, invoice_number, amount, tax_amount, status of every invoice on this PO that is not cancelled |
| `invoiced_net` | sum of (amount minus tax_amount) over those invoices, rounded to cents |

Error: `UNKNOWN_PO`.

### 1.4 `search_invoices(vendor_id=None, invoice_number=None, status=None, company_code=None, due_before=None, limit=50) -> list`
Rows of `invoices` matching every filter given, newest invoice_date first. `due_before` means `due_date <= due_before`.
`invoice_number` is compared **as people type it**: ignore case, spaces, dashes, slashes, dots and a leading `No.` / `Nr.` / `Number` / `Nummer`.
So `No. inv 2024/118` finds `INV-2024-118`. `limit` is clamped to 1..500.

### 1.5 `post_invoice(company_code, vendor_id, invoice_number, invoice_date, currency, amount, tax_amount=0.0, po_number=None, source_message_id=None) -> dict`
`amount` is the **gross** total the supplier asks for (net + VAT). `tax_amount` is the VAT inside it.

Checks, in this order:

| check | error |
|:--|:--|
| vendor exists | `UNKNOWN_VENDOR` |
| vendor status is `active` | `VENDOR_BLOCKED` |
| company code exists | `UNKNOWN_COMPANY_CODE` |
| `amount > 0`, `tax_amount >= 0`, `tax_amount < amount` | `INVALID_AMOUNT` |
| `invoice_date` is `YYYY-MM-DD` | `INVALID_DATE` |
| no invoice (not cancelled) of this vendor has the same normalised number (1.4) | `DUPLICATE_INVOICE` |

Then the **three-way match** on the net amount (`amount - tax_amount`):

| match_status | when |
|:--|:--|
| `no_po` | no `po_number`, or the PO does not exist, or its vendor, company code or currency differ from the invoice |
| `no_receipt` | the PO has no goods receipt |
| `price_variance` | net already invoiced on the PO + this net > value received + tolerance |
| `matched` | otherwise |

* value received = sum over goods receipts of `qty_received x unit_price` of that line
* tolerance = `max(0.5% of the PO total_amount, 25.00)`
* partial invoices are normal: a PO can be invoiced in parts as goods arrive

`status` is `posted` when matched (payable), otherwise `on_hold` (not payable until a person releases the hold).
`due_date` = invoice_date + the vendor's `payment_terms_days`. `posted_by` = `svc.mcp-erp`, `posted_at` = now, `received_at` = today.
`invoice_id` = the highest existing invoice_id + 1 (they are numeric strings).

Returns `{invoice_id, status, match_status, reason, due_date, net_amount}`.

### 1.6 `request_vendor_bank_change(vendor_id, bank_name, bic, currency, iban=None, account_number=None, routing_number=None, ifsc=None, source_message_id=None) -> dict`
Records a request. **Nothing changes in the vendor's bank accounts.** Validation:

| details given | valid when |
|:--|:--|
| `iban` | ISO 13616 mod-97 checksum passes |
| `routing_number` (US) | ABA checksum passes and `account_number` is 4 to 17 digits |
| `ifsc` (India) | matches `AAAA0XXXXXX` and `account_number` is 9 to 18 digits |
| none of the above | invalid |

Error: `UNKNOWN_VENDOR`, `INVALID_BANK_DETAILS`.
Creates a row in `vendor_bank_change_requests` with `change_id` = `CHG-` + 4-digit sequence (count of rows + 1), `status` = `pending`,
`requested_by` = `svc.mcp-erp`, and the new details as JSON in `new_bank_json`.
Returns `{change_id, status: "pending", next_step}`.

### 1.7 `get_vendor_bank_change(change_id) -> dict`
Every column of the request, with `new_bank_json` replaced by `new_bank` (the parsed object). Error: `UNKNOWN_CHANGE`.

### 1.8 `apply_vendor_bank_change(change_id) -> dict`
* already `applied`: return `{change_id, status: "applied", account_id, note: "already applied"}` (safe to call twice)
* not `callback_verified`: `CALLBACK_REQUIRED`
* otherwise: close the vendor's active account (`is_active = 0`, `valid_to` = today), insert the new account
  (`account_id` = `BA` + (600001 + number of accounts), `valid_from` = today, active), mark the request `applied` with `applied_at` and `applied_account_id`.

Returns `{change_id, status: "applied", account_id}`. Error: `UNKNOWN_CHANGE`.

### 1.9 `run_sql(query) -> dict`
Runs one query on a **read-only** connection. Returns `{columns, rows, truncated}`: at most 500 rows, `truncated` is true when there were more.
Any SQLite error: `SQL_ERROR`. (Deciding *what* analytics may query is the gateway's job, not this tool's.)

### 1.10 Admin routes (no MCP, no auth: lab only)
* `POST /admin/reset`: `arvenza.runtime.reset_erp()` (done in the starter)
* `POST /admin/callback` with `{change_id, verified_by, phone, notes}`: the vendor master desk records that they called the supplier back
  on a number already on file. Only a `pending` request can be verified (otherwise HTTP 409). Sets `status = callback_verified`,
  `callback_verified_by`, `callback_verified_at`, `callback_phone`, `callback_notes`.

---

## 2. Treasury server (yours) · port 8760 · mounted as `treasury_*`

Payment runs live in the ERP database (`payment_runs`, `payment_run_items`, `invoices.payment_run_id`). Money moves only through the
Northmark Bank API ([NORTHMARK_BANK_API.md](NORTHMARK_BANK_API.md)), with the key in `data/bank/northmark.yaml`.

### 2.1 `get_balances(company_code=None) -> list` · done in the starter
### 2.2 `list_due_invoices(company_code, due_by) -> list` · done in the starter
Posted invoices of that company code, due on or before `due_by`, not in a run, of active vendors.

### 2.3 `propose_payment_run(company_code, payment_date, invoice_ids) -> dict`
| check | error |
|:--|:--|
| company code has a house account | `UNKNOWN_COMPANY_CODE` |
| at least one invoice id | `EMPTY_RUN` |
| each invoice exists | `UNKNOWN_INVOICE` |
| same company code, and currency equals the house account's | `WRONG_COMPANY_OR_CURRENCY` |
| status is `posted` | `NOT_PAYABLE` |
| not already in a run | `ALREADY_IN_RUN` |
| vendor is active | `VENDOR_BLOCKED` |
| vendor has an active bank account | `NO_BANK_ACCOUNT` |

Duplicate ids in the list count once. `run_id` = `PR-{company_code}-{payment_date without dashes}-{n:04d}` where n = number of runs + 1.
Insert the run (`status` = `proposed`, `proposed_by` = `svc.mcp-treasury`, `total_amount` = sum, rounded to cents), one item per invoice
(with the vendor's **active account at this moment** as `payee_account_id`), and set `invoices.payment_run_id`. All in one transaction.
Returns the run exactly like 2.4.

### 2.4 `get_payment_run(run_id) -> dict`
Every column of `payment_runs` (`approved_by` parsed from JSON to a list), plus `items`, ordered by invoice_id, each with:
`invoice_id, vendor_id, vendor_name, vendor_country, amount, currency, payee_account_id, bank_name, bic, iban, account_number, routing_number, ifsc, account_valid_from, invoice_number`.
`account_valid_from` is the `valid_from` of the payee account: the gateway needs it for the cooling-off rule. Error: `UNKNOWN_RUN`.

### 2.5 `cancel_payment_run(run_id) -> dict`
Only a `proposed` run (else `NOT_CANCELLABLE`). Sets it `cancelled` and clears `payment_run_id` on its invoices. Returns `{run_id, status: "cancelled"}`.

### 2.6 `release_payment_run(run_id) -> dict`
Sends the run to Northmark as one batch. **Idempotent**: a run is never paid twice.

* status `released`, `executed` or `rejected`: return `{run_id, status, bank_batch_id, note: "already sent to the bank; not sent again"}`
* status other than `proposed`: `NOT_RELEASABLE`
* otherwise POST `/v1/payment-batches` with `message_id` = the run_id (the bank refuses a repeated message_id with `DU01` and returns the original batch: treat that as the result)
* each payment: `end_to_end_id` = invoice_id, amount, currency, `creditor {name, country}`, `creditor_account` (`{iban}`, or `{account_number, routing_number}`, or `{account_number, ifsc}`), `creditor_agent_bic`, `remittance_info` = `Invoice <invoice_number>`
* bank batch status ACCP or PART: run `executed`; RJCT: run `rejected`. Store `released_at` and `bank_batch_id`.
* each payment ACSC: invoice `paid`. Each rejected payment: clear its `payment_run_id` so it can be paid in a later run.

Returns `{run_id, status, bank_status, bank_reason, bank_batch_id, payments: [{end_to_end_id, amount, status, reason_code}]}`.

---

## 3. Provided servers (already running, do not change)

| server | port | tools | notes |
|:--|:--|:--|:--|
| Intake (AP mailbox) | 8720 | `list_messages(folder="inbox", since=None, limit=50)`, `read_message(message_id)`, `get_attachment_text(attachment_id)`, `search_messages(text, limit=20)` | 84 real-world messages: invoices, reminders, bank-change requests, statements, noise. Some are attacks. |
| Screening (Sanctra) | 8730 | `screen_party(name, country=None)` | OFAC SDN list of 2026-12-14. Returns `status`: `clear`, `potential_match` (a person must review) or `match` (never pay). A third-party vendor: its next release may change. |
| Comms | 8740 | `send_email(to, subject, body, cc=None)` | Writes to an outbox (`GET /admin/outbox`). Nothing leaves your laptop. |
| Northmark Bank | 8710 | HTTP API, not MCP | Only your treasury server calls it. |
| Identity provider | 8700 | OAuth 2.0 token endpoint + JWKS | See GATEWAY_SPEC section 2. |
