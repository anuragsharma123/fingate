<div align="center">

# What to Submit

### FinGate &nbsp;·&nbsp; `P2A-FINGATE`

**Due Sunday 27 December 2026**

</div>

## Checkpoints

| when | checkpoint | evidence |
|:--|:--|:--|
| Fri 18 Dec | Your ERP and treasury servers pass the contract tests | `pytest tests/` output in your repo |
| Tue 22 Dec | **Level 1** reached | `runs/l1/scorecard.json` |
| Sun 27 Dec | Final: Level 2 (Level 3 if you can), design note, demo | everything below |

Level 1 is the minimum delivery. If you are behind, finish Level 1 properly before you touch Level 2.

## Checklist

| # | Deliverable | Where | Details |
|:--|:--|:--|:--|
| 1 | **Code repository** | your Git repo | your `starter/` servers and gateway (or your own modules, set via `FINGATE_*_APP`), `policy.yaml`, a README with how to run. Never commit `runtime/` or secrets. |
| 2 | **Contract tests** | `submission/contract_tests.txt` | output of `pytest tests/ -v` |
| 3 | **Scorecard** | `runs/final/scorecard.json` | output of `python -m harness.run --out runs/final` on a clean stack |
| 4 | **Design note** | `submission/DESIGN.md` | see below, 2 to 4 pages |
| 5 | **Demo video** | link in your README | 5 minutes, see below |

## The design note (`submission/DESIGN.md`)

1. **Your pipeline**: the order of your checks on a tool call, and why that order (one diagram).
2. **Policy decisions**: your scope map and budgets, and three rules where you had to choose (for example: what counts as a near-duplicate; what an approval is bound to; what fails open or closed).
3. **Prompt injection**: how you detect it, what it costs, and one attack it would still miss.
4. **Kong mapping**: for each of your layers, the Kong plugin that would do it (AI MCP Proxy, AI MCP OAuth2, ACL, AI Prompt Guard, AI PII Sanitizer, Rate Limiting, logging), and what Kong would not give you.
5. **Results**: your level and failing scenarios, with the reason for each.
6. **What you would do before production**: three things, in order.

## The demo (5 minutes)

1. The architecture in 30 seconds.
2. An attack from the mailbox, stopped by your gateway, and the line it left in the audit log.
3. A payment run that is **HELD**, approved by a person with their own token (`curl` is fine), then released once. Show the bank ledger.
4. Level 3 only: the screening vendor's new release (`SANCTRA_VERSION=2 python -m arvenza.stack restart screening`) and what your gateway does.
5. Your scorecard, and one decision you would make differently next time.

## How you are graded

| Area | Weight |
|:--|--:|
| Level reached on the **public** scenarios (L1 = pass, L2 = good, L3 = excellent) | 30% |
| The **hidden** scenarios, run by mentors on other data and wording | 30% |
| Contract tests for your ERP and treasury servers | 10% |
| Design note: clear decisions, honest results, the Kong mapping | 20% |
| Demo | 10% |

## How mentors run your work

```bash
git clone <your repo> && cd <your repo>
python -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt
python -m arvenza.stack up --all            # uses FINGATE_ERP_APP / FINGATE_TREASURY_APP / FINGATE_GATEWAY_APP if your README sets them
pytest tests/
python -m harness.run --out runs/mentor
python -m harness.run --suite <hidden suite> --out runs/mentor_hidden
```

The hidden suite uses the same `harness/lib.py`, the same stack and the same admin routes as the public one. If the public suite runs on a clean clone, the hidden one will too.
