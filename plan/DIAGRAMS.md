# FinGate: system diagrams (hand-drawn, approved 15 Dec 2026)

Right now all designs are on paper (photos under diagram) . Mermaid versions: optional, after the checkpoint

## A. Existing system (no gateway)

Agents call the MCP servers directly. The five audit findings are marked X1 to X5 on the arrows they abuse.
Screening (Sanctra) runs but nobody calls it.

![Diagram A: existing system](diagrams/A_existing_system.jpeg)

## B. Proposed solution (Arvenza MCP Gateway)

Every agent call goes through the gateway (MCP + bearer token). The identity provider issues tokens to agents and people;
the gateway only verifies them with the public keys. The gateway calls Screening itself before a release.

![Diagram B: proposed gateway](diagrams/B_proposed_gateway.jpeg)

## C. Gateway pipeline (one tool call, inside the gateway)

Every `tools/call` takes the same path. Request checks run before the backend, cheapest first: identity (agent tokens only),
ACL (the tool's scope must be in the token), integrity (the tool's pinned fingerprint is unchanged), budget (calls per session `jti`),
then the input checks (SQL guard, egress, DLP, taint, finance rules). A block beats a hold, so the hold comes last: a call that needs
a person creates an approval for that exact payload, and the agent's retry passes once after it is approved.
After the backend runs, the result is masked, scanned for prompt injection (which taints the session for its next calls),
and every decision, blocks and holds included, is written to the audit log.
`tools/list` has its own short path: the ACL filter, then hide any tool whose definition changed.
People use a separate door, `/admin/approvals/{id}/decision`, with a human token; it does not go through the agent pipeline.

![Diagram C: gateway pipeline](diagrams/C_pipeline.jpeg)

## Open items for the Mermaid version

- Name the approvals store explicitly next to policy.yaml and the audit log, with who reads and writes each.
- Label the Treasury to bank arrow as a pain.001 payment batch over the bank API.
