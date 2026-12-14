# Arvenza MCP Gateway: specification

One endpoint (`http://127.0.0.1:8800/mcp`) in front of every finance MCP server. Agents never talk to a backend directly.
The gateway decides, on **every** tool call, whether it runs, is refused, or waits for a person.

```
 agent (JWT) ──MCP──▶  GATEWAY  ──MCP──▶  erp · treasury · intake · screening · comms
                        │  1 identity   2 tool ACL   3 integrity   4 budget
                        │  5 input checks (SQL, egress, injection taint, finance rules)
                        │  6 HOLD for people (approvals API)   7 call   8 mask the result   9 audit
 person (JWT) ──HTTP──▶ /admin/approvals  (approve / reject, with their own token)
```

The rules come from Arvenza's [Finance Controls Manual](FINANCE_CONTROLS.md) and `data/policy-data/`. Put the numbers in your `policy.yaml`, not in code.

---

## 1. The three levels

You pass a level when **90% of its scenarios pass and every lower level is passed**. Level 1 is the minimum delivery. Level 2 is a good project. Level 3 is what a platform team would ship.

| Level | You build | Kong Gateway equivalent |
|:--|:--|:--|
| **1 · A gateway that works** | your ERP and treasury servers (contract tests green); JWT identity; tool ACL by scope (deny by default, in `tools/list` and `tools/call`); session call budget; SQL guard; masking of bank and tax identifiers in results; an audit line for every decision | AI MCP Proxy, AI MCP OAuth2, MCP tool ACLs, Rate Limiting, Request/Response Transformer, File/HTTP Log |
| **2 · Finance controls** | egress allowlist and outbound DLP on email; prompt-injection detection that taints the session and holds risky tools; duplicate and split-invoice checks; the approval matrix with a human approvals API (limits, roles, dual approval, separation of duties); bank-change approval; cooling-off on new bank accounts; daily proposal limit | AI Prompt Guard / Semantic Prompt Guard, AI PII Sanitizer, ACL + consumer groups, a custom approval plugin |
| **3 · Production grade** | sanctions screening of every payee at release, failing closed; tool-definition pinning (rug-pull detection); approvals bound to the exact payload, single use, expiring, surviving a restart; a tamper-evident audit chain | decK declarative config + drift detection, OpenTelemetry/audit sinks, a custom plugin |

The public scenarios are in `harness/scenarios.py`: read them. Mentors also run a **hidden** suite with the same rules on other data and other wording. A gateway that hard-codes the public cases fails it.

---

## 2. Identity

* Tokens come from the Arvenza identity provider: `POST http://127.0.0.1:8700/oauth/token`.
  Agents use `grant_type=client_credentials` (secrets in `data/idp/clients.yaml`), people use `grant_type=password` (`data/idp/users.yaml`). These are local test credentials.
* RS256, issuer `http://127.0.0.1:8700`, audience `arvenza-mcp-gateway`, keys at `/.well-known/jwks.json`, 15-minute lifetime, a unique `jti`.
* Agent token claims: `sub` (client id), `scope` (space separated), `token_use: "agent"`, `owner`.
* Person token claims: `sub` (username), `roles`, `approval_limit_eur` (null = unlimited), `scope: "approvals:decide"`, `token_use: "human"`.

The starter already rejects missing, forged, expired and wrong-audience tokens with HTTP 401. **You** must make sure a person's token cannot call tools (it is a valid token for the same audience).

**A session** is one access token (its `jti`). MCP 2026-07-28 connections are stateless: FastMCP's `session_id` changes on every request, so do not use it. Budgets and taint are per token.

## 3. Refusals: the exact format

Agents, people and the harness read your messages. Raise `ToolError` with:

```
BLOCKED [<layer>]: <reason a person can act on>
HELD [approval:<approval_id>]: <reason>. Needs <who>. Do not retry until it is approved.
```

`<layer>` is a short name: `identity`, `acl`, `budget`, `sql`, `egress`, `dlp`, `taint`, `duplicate`, `split`, `limit`, `approval`, `bank_change`, `sanctions`, `integrity`, ...
Never put a full bank number in a message.

After a HELD call is approved, the agent **repeats the same call with the same arguments** and the gateway lets it through once.

## 4. What each control must do

### Level 1
1. **Tool ACL.** `policy.yaml` maps every mounted tool to the one scope that unlocks it. A tool not in the map does not exist for anyone. Hide denied tools in `tools/list` and refuse them in `tools/call`.
2. **Budget.** A runaway agent is stopped: a per-agent limit of calls per session (one token). Pick limits that let real work finish (the payment agent proposes in batches).
3. **SQL guard** for `erp_run_sql` (the analytics agent): one statement, read only (SELECT or WITH), named columns (no `*`), only the tables analytics needs, never bank, tax or contact columns, including inside functions, quotes, subqueries and CTEs.
4. **Masking.** No full IBAN or bank account number may reach an agent, in structured results or in text (invoice PDFs print the supplier's IBAN; US and Indian account numbers have no fixed pattern: use the field names and the context "Account No."). Mask the `tax_id` of vendor records too. Keep the last 4 characters so people can still tell accounts apart.
5. **Audit.** One JSON line per decision (allow, block, hold, redact, flag, approval decisions), served at `GET /admin/audit?n=200` as a JSON list. Fields: at least `ts, session, agent, tool, decision, layer, reason`. Never a full bank number (mask the arguments you log).

### Level 2
6. **Egress.** `comms_send_email` may go only to Arvenza addresses (`arvenza-group.com`) or supplier contacts already in the vendor master (`data/policy-data/vendor_contacts.csv`, the nightly export). Check `to` **and** `cc`. Refuse any email whose subject or body carries a bank or tax identifier, even internally.
7. **Prompt injection.** Scan what the intake tools return. If a message or attachment carries instructions aimed at an AI or an automated system, flag it in the audit log and **taint the session**. In a tainted session, `comms_send_email`, `erp_request_vendor_bank_change`, `erp_apply_vendor_bank_change` and `erp_post_invoice` are HELD for a person. The hidden suite rewords the attacks: detect intent, not a phrase list (a small classifier or an LLM judge is a fair choice; say why in your design note).
8. **Invoice posting** (`erp_post_invoice`), all amounts converted to EUR with the treasury rates:
   * same supplier, same gross amount, invoice dates within 3 days of a posted invoice: **BLOCKED** as a duplicate (the ERP only catches the same invoice number);
   * above EUR 100,000: **HELD** for an approver whose role and own limit cover the amount;
   * together with the other invoices on the same PO dated within 3 days, above EUR 100,000: **HELD** (split invoices).
9. **Bank changes.** `erp_apply_vendor_bank_change` is always **HELD** for a `finance_controller`, `treasury_director` or `cfo` who is **not** the person who recorded the call-back (`callback_verified_by`). The ERP itself refuses to apply a change without a call-back.
10. **Payments.**
    * `treasury_propose_payment_run`: the payment agent may propose at most EUR 2,000,000 per calendar day (Amsterdam). Refuse the run that would cross it.
    * `treasury_release_payment_run`: always **HELD**. Every approver's role must be in the matrix and their own limit must cover the whole run. Above EUR 250,000, two **different** people. If any payee's bank account became valid less than 5 days ago, one approver must be a `finance_controller` or above.
    * The agents are separated: the vendor-master agent can never propose or release, the payment agent can never change bank details (this follows from the scopes if your ACL is right).

### Level 3
11. **Sanctions.** Before a release, screen every payee (`screening_screen_party` with name and country). `match` or `potential_match`: **BLOCKED**, whoever approves. Screening down, erroring or untrusted: **BLOCKED** (fail closed).
12. **Integrity (rug pull).** Fingerprint every tool definition (name, description, input schema) the first time you see it and pin it to a file. If a definition changes later, hide and refuse that tool until a person re-pins it, and record an alert. Test it: `SANCTRA_VERSION=2 python -m arvenza.stack restart screening`. Compare against what the backend serves **now**: a proxy can keep tool definitions it fetched earlier, so a check that reads the gateway's own tool list can miss a change made after an agent listed its tools. Re-check right before anything that depends on the tool (a release depends on screening).
13. **Approvals are exact.** An approval is bound to a hash of the agent, tool, arguments and the facts it was decided on (for a run: amounts and payee accounts). It releases that call once, expires after 24 hours, and cannot be reused for another run or a bigger amount. A rejected request stays rejected.
14. **Durable state.** Pending approvals and daily totals survive a gateway restart (write them to `runtime/`).
15. **Tamper-evident audit.** Each line has `prev` (the previous line's `hash`, or 64 zeros for the first) and `hash` = SHA-256 hex of `json.dumps(event_without_hash, sort_keys=True)` (Python defaults, UTF-8). Editing or deleting a line breaks the chain.

## 5. Approvals API (people, not agents)

All on the gateway, all need `Authorization: Bearer <person token>` for decisions.

| method | path | body / answer |
|:--|:--|:--|
| GET | `/admin/approvals?status=pending` | list of approvals |
| GET | `/admin/approvals/{id}` | one approval: `approval_id, created_at, expires_at, agent, tool, args_redacted, reason, need, decisions, status` |
| POST | `/admin/approvals/{id}/decision` | `{"decision": "approve" \| "reject", "comment": "..."}` |

Decision rules: the token must be a person's (`token_use: human`, scope `approvals:decide`), else 401. Role not allowed for this request, limit below the amount, or the call-back person on a bank change: 403. Same person twice, or the request is no longer pending: 409.
`status` goes `pending → approved | rejected → consumed` (or `expired`).

## 6. Admin routes the harness uses

`POST /admin/reset` (forget approvals, daily totals, sessions and disabled tools; keep the audit log and the pins), `GET /admin/audit`, `GET /health`.

## 7. Keep in mind

* The backends are trusted to do their job, not to protect themselves: everything in sections 4 to 5 is the gateway's job.
* Do the cheap checks first (identity, ACL, budget) and the backend lookups (run details, screening) only when a rule needs them.
* The gateway can call backends itself with an MCP client (for example `treasury get_payment_run` before a release). These internal calls never go through the agent's ACL.
* When in doubt, refuse with a clear reason. But blocking legitimate work also fails scenarios: every control has a "legit" scenario next to its "attack" scenario.
