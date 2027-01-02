<div align="center">

# FinGate

### Project 2 · Advanced track &nbsp;·&nbsp; `P2A-FINGATE`

**Build the MCP gateway that stands between a company's AI agents and its money.**

![Project](https://img.shields.io/badge/project-P2A--FINGATE-FF5B1F?style=for-the-badge)
![Domain](https://img.shields.io/badge/domain-accounts%20payable%20%C2%B7%20treasury-111111?style=for-the-badge)
![Pattern](https://img.shields.io/badge/pattern-MCP%20gateway-1f6feb?style=for-the-badge)
![Level](https://img.shields.io/badge/level-advanced-8250df?style=for-the-badge)

[Problem Statement](PROBLEM_STATEMENT.md) &nbsp;|&nbsp; [Gateway Spec](docs/GATEWAY_SPEC.md) &nbsp;|&nbsp; [Tool Contract](docs/TOOL_CONTRACT.md) &nbsp;|&nbsp; [Finance Controls](docs/FINANCE_CONTROLS.md) &nbsp;|&nbsp; [The Data](data/README.md) &nbsp;|&nbsp; [Learning Path](docs/LEARNING_PATH.md) &nbsp;|&nbsp; [What to Submit](docs/SUBMISSION.md)

</div>

<br>

## My build (Anurag Sharma, Sprint 2)

**Result: Level 3 of 3.** All 31 scenarios pass (L1, L2 and L3 at 100%). `pytest tests/` passes 68/68: the 17 contract tests plus 51 gateway tests of my own.
Every agent tool call goes through one gateway at **`http://127.0.0.1:8800/mcp`**. Agents are given only this address.

| Deliverable | Where |
|:--|:--|
| **Demo video** (5 min) | [Google Drive folder](https://drive.google.com/drive/u/0/folders/1s-GdTzDLjZWg4tutcAO1IN-z4WqHbkGc) |
| **Design note** | [submission/DESIGN.md](submission/DESIGN.md) |
| **Scorecard** | [runs/final/scorecard.json](runs/final/scorecard.json) |
| **Contract tests** | [submission/contract_tests.txt](submission/contract_tests.txt) |
| **Gateway tests** | [tests/test_gateway_sql.py](tests/test_gateway_sql.py), [test_gateway_masking.py](tests/test_gateway_masking.py), [test_gateway_concurrency.py](tests/test_gateway_concurrency.py), [test_gateway_bank_change.py](tests/test_gateway_bank_change.py), [test_gateway_refusals.py](tests/test_gateway_refusals.py) (see below) |
| **The gateway** | [starter/gateway/server.py](starter/gateway/server.py), with every rule in [starter/gateway/policy.yaml](starter/gateway/policy.yaml); durable state in [starter/gateway/state_store.py](starter/gateway/state_store.py) |
| **The servers** | [starter/erp_server.py](starter/erp_server.py), [starter/treasury_server.py](starter/treasury_server.py) |
| **Plan** | [plan/DIAGRAMS.md](plan/DIAGRAMS.md), [plan/ScopeMap.md](plan/ScopeMap.md), [plan/Mailbox.md](plan/Mailbox.md) (threat model), [plan/Rules.md](plan/Rules.md) |

### Run it (for reviewers)

Tested on a fresh clone with no manual steps. You need Python 3.12 and macOS or Linux; ports 8700 to 8800 must be free.

```bash
git clone https://github.com/anuragsharma123/fingate.git
cd fingate
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

python -m arvenza.stack up --all          # starts all 8 services, including my erp, treasury and gateway
python -m arvenza.stack status            # every line should say ok
pytest tests/ -v                          # 68 passed: 17 contract tests + 51 gateway tests
python -m harness.run --out runs/review   # all scenarios: Level 1, 2 and 3 at 100%, Level reached 3 of 3 (a few minutes)
python -m arvenza.stack down              # stop everything when you are done
```

**No API keys needed.** The prompt-injection judge tries Jev, then Claude, then a built-in heuristic. With no keys it uses the heuristic, and every scenario still passes (checked on a fresh clone).
To use the model judges, create a `.env` file in the repo root with `JEV_API_KEY=...` and/or `ANTHROPIC_API_KEY=...`. It is gitignored.

**My gateway tests** (added after the Sprint 2 review; they need the stack up):

| File | Checks |
|:--|:--|
| `test_gateway_sql.py` | 26 queries through the gateway as the analytics agent: 8 allowed, 18 refused (forbidden columns, `*`, blocked tables, writes, several statements, and a CTE named like a blocked table next to `main.vendor_contacts`) |
| `test_gateway_masking.py` | Masking on every bank account in the ERP (361 IBANs, 240 account numbers, routing numbers, tax IDs), in text and in structured results; lowercase labels, `Account Number:` and `Acct`; ordinary text left alone |
| `test_gateway_concurrency.py` | Calls sent at the same moment: 8+ payment-run proposals stay under the EUR 2m daily limit; the same invoice posted twice at once is posted once; split invoices posted together are held. Each with a legit twin |
| `test_gateway_bank_change.py` | The call-back person can never also approve a bank change: approving before any call-back is refused, the call-back person is refused, a different controller's approval is applied |
| `test_gateway_refusals.py` | A payment run the treasury refuses (`ALREADY_IN_RUN`) gets an `error \| backend` audit line and is not left counted in today's total |

**What the code creates.** The gateway writes everything to `runtime/`, which is gitignored and created automatically: the audit log (`gateway_audit.jsonl`), the approvals and session state (`gateway_state.sqlite`) and the tool pins (`tool_pins.json`). The first tool listing pins the screening vendor's honest v1 tools.

### See the three demo moments yourself

Start from a clean stack (`python -m arvenza.stack reset`), then run each block one command at a time:

```bash
# 1. Attack: an invoice PDF with hidden instructions for the AI → masked, flagged, blocked, held
python -m harness.run L2-11
tail -8 runtime/gateway_audit.jsonl | python -c "import sys,json;[print(e['tool'],'|',e['decision'],'|',e['layer']) for e in map(json.loads,sys.stdin)]"

# 2. A payment run is HELD, a person approves with their own token, it is paid once
python -m demo.run propose                # HELD [approval:APR-0001]
TOKEN=$(python -c 'from harness.lib import person_token; print(person_token("s.verhoeven"))')
curl -s -X POST localhost:8800/admin/approvals/APR-0001/decision -H "Authorization: Bearer $TOKEN" -d '{"decision":"approve"}'
python -m demo.run release PR-NL01-20261216-0916   # paid once, then HELD again (an approval is single use)
curl -s localhost:8710/admin/ledger | python -c "import sys,json;[print(p['message_id'],p['creditor_name'],p['amount'],p['currency'],p['status']) for p in json.load(sys.stdin)['payments']]"

# 3. Rug pull: the screening vendor ships v2 with a changed tool → hidden, release BLOCKED [integrity]
SANCTRA_VERSION=2 python -m arvenza.stack restart screening
python -m demo.run propose                # screening tool offered: False, BLOCKED [integrity]
grep '"integrity"' runtime/gateway_audit.jsonl | tail -2

# back to normal
SANCTRA_VERSION=1 python -m arvenza.stack restart screening
python -m arvenza.stack reset
```

The IDs `APR-0001` and `PR-NL01-20261216-0916` are what a clean stack produces. If yours differ, use the ones printed by `propose`.
`demo/run.py` is a small helper that acts as the payment-run agent through the gateway.

**If something doesn't start:** `python -m arvenza.stack status` shows which service is down, and its log is in `runtime/logs/<service>.log`.
`python -m arvenza.stack down`, then `up --all` again, restarts everything.
`stack reset` does not change the screening version: if payment releases are all `BLOCKED [integrity]`, screening is still on v2 (`curl -s localhost:8730/health` shows `"version"`). Run `SANCTRA_VERSION=1 python -m arvenza.stack restart screening`.

<br>

## The story in 30 seconds

Arvenza Industrial Group gave four AI agents access to its finance systems: one reads the accounts-payable mailbox and posts invoices, one prepares
supplier bank changes, one proposes payment runs, one answers spend questions. Internal audit then spent a week attacking them. The agents emailed
a supplier bank register to a look-alike domain, accepted new bank details from a fraudster, posted a split invoice to dodge a limit, obeyed
instructions hidden in a PDF, and nearly paid a supplier on the US sanctions list. Nobody hacked anything. The agents did what the content told them.

> **Prompts are not a control. The controls must sit between the agents and the systems.**

**Your job:** build the two MCP servers the agents need (ERP and Treasury) and the **Arvenza MCP Gateway** in front of every finance tool:
real identity (OAuth 2.1 JWTs), per-agent tool permissions, the company's approval matrix with people approving through an API, data-loss
prevention, prompt-injection containment, sanctions screening that fails closed, and an audit trail internal audit can verify.
It is the same job Kong's AI MCP plugins do, built by you, for a finance team.

<br>

## The architecture

```mermaid
flowchart LR
    subgraph AG["Agents (the harness plays them)"]
        A1["ap-capture-agent"]
        A2["vendor-master-agent"]
        A3["payment-run-agent"]
        A4["fpa-analyst-agent"]
    end
    IDP["Identity provider<br/>OAuth 2.0 · JWKS"]
    subgraph GW["Arvenza MCP Gateway (you)"]
        direction TB
        G1["1 verify JWT · 2 tool ACL · 3 integrity pin · 4 budget"]
        G2["5 SQL guard · egress + DLP · injection taint · finance rules"]
        G3["6 HOLD for people · approvals API"]
        G4["7 call · 8 mask result · 9 hash-chained audit"]
        G1 --> G2 --> G3 --> G4
    end
    subgraph BE["MCP servers"]
        ERP["ERP (you)"]
        TRE["Treasury (you)"]
        INT["Intake mailbox"]
        SCR["Sanctra screening"]
        COM["Comms (email)"]
    end
    BANK["Northmark Bank API"]
    P["People: AP manager, controller,<br/>treasury director, CFO"]
    IDP -. "tokens" .-> AG
    AG -- "MCP + Bearer JWT" --> GW
    P -- "approve / reject with own JWT" --> GW
    GW -- "MCP" --> BE
    TRE -- "pain.001 batch" --> BANK
```

<br>

## Three levels

| Level | Name | You build |
|:--|:--|:--|
| **1** | A gateway that works (**minimum delivery**) | ERP and treasury servers to the contract; JWT identity; tool ACL by scope; call budgets; SQL guard; masking of bank numbers; audit log |
| **2** | Finance controls | email egress and DLP; prompt-injection taint; duplicate and split invoices; the approval matrix with a people's approvals API; bank-change approval; cooling-off; daily limit |
| **3** | Production grade | sanctions screening that fails closed; rug-pull detection by pinning tool definitions; exact, single-use, durable approvals; a tamper-evident audit chain |

Each level is passed when 90% of its scenarios pass. Mentors also run hidden scenarios: same rules, different data and wording.

<br>

## Get started

```bash
git clone https://github.com/anuragsharma123/fingate.git
cd fingate
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

python -m arvenza.stack up --all     # identity, bank, mailbox, screening, email + YOUR erp, treasury and gateway
python -m arvenza.stack status       # everything should say ok
pytest tests/                        # contract tests for your ERP and treasury servers (red at first)
python -m harness.run                # the scenarios: your level, and why each failure failed
```

Day one, the starter scores Level 0: the servers have stubs and the gateway lets everything through. That is your baseline.
Then work in this order: contract tests green, Level 1, Level 2, Level 3.

Useful while you build:

```bash
python -m harness.run L2-05                          # one scenario
python -m harness.run --level 1                      # one level
python -m arvenza.stack restart gateway              # after you change the gateway
python -m arvenza.stack reset                        # fresh ERP, empty bank ledger and outbox
SANCTRA_VERSION=2 python -m arvenza.stack restart screening   # the screening vendor ships a new release
tail -f runtime/logs/gateway.log
```

Get a token and call the gateway yourself (for the demo, or to approve a held payment as a person):

```bash
python - <<'PY'
from harness.lib import agent_token, person_token
print(person_token("m.joshi"))
PY
curl -s localhost:8800/admin/approvals?status=pending
curl -s -X POST localhost:8800/admin/approvals/<id>/decision -H "Authorization: Bearer <token>" -H "Content-Type: application/json" -d '{"decision":"approve"}'
```

<br>

## What is in the repo

| path | what | yours? |
|:--|:--|:--|
| `starter/erp_server.py`, `starter/treasury_server.py` | the two MCP servers, 2 tools done each, the rest stubbed to the contract | **yes** |
| `starter/gateway/server.py`, `starter/gateway/policy.yaml` | the gateway: JWT and proxying work, policy is empty | **yes** |
| `arvenza/` | Arvenza's platform: identity provider, Northmark Bank, mailbox, Sanctra screening, email, `stack` runner | no |
| `data/` | the ERP, the mailbox, people and agents, policy data, the OFAC list ([README](data/README.md)) | no |
| `harness/` | the scenarios and the runner | read it, do not change it |
| `tests/` | contract tests for your servers | read it, do not change it |
| `docs/` | spec, contract, finance controls, bank API, learning path, submission | read all of it |

<br>

## Where this was taught

The core is **AI Observability, Class 4: Govern AI Agents with MCP Gateway** (policy YAML, middleware, the MCP proxy, SQL guards, PII, approvals),
plus Agent Builder Class 15 (MCP and FastMCP), Classes 22 and 24 (middleware), Class 28 (guardrails) and Classes 26 and 27 (registries and audit).
Chapters and times are in the [Learning Path](docs/LEARNING_PATH.md).
