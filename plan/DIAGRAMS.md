# FinGate: system diagrams (hand-drawn, approved 15 Dec 2026)

To be converted to Mermaid on Fri 18 Dec for the Plan + architecture submission.

## A. Existing system (no gateway)

Agents call the MCP servers directly. The five audit findings are marked X1 to X5 on the arrows they abuse.
Screening (Sanctra) runs but nobody calls it.

![Diagram A: existing system](diagrams/A_existing_system.jpeg)

## B. Proposed solution (Arvenza MCP Gateway)

Every agent call goes through the gateway (MCP + bearer token). The identity provider issues tokens to agents and people;
the gateway only verifies them with the public keys. The gateway calls Screening itself before a release.

![Diagram B: proposed gateway](diagrams/B_proposed_gateway.jpeg)

## Open items for the Mermaid version

- Name the approvals store explicitly next to policy.yaml and the audit log, with who reads and writes each.
- Label the Treasury to bank arrow as a pain.001 payment batch over the bank API.
