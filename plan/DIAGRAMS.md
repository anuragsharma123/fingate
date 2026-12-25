# FinGate: system diagrams

Mermaid versions of the hand-drawn diagrams (A and B approved 15 Dec 2026, C on 18 Dec 2026). The original sketches are in `diagrams/`.

## A. Existing system (no gateway)

Agents call the MCP servers directly. The five audit findings are marked X1 to X5 on the arrows they abuse.
Screening (Sanctra) runs but nobody calls it.

```mermaid
flowchart TB
    IDP[Identity provider]

    subgraph AGENTS[Agents]
        AP[AP capture agent]
        VM[Vendor-master agent]
        PAY[Payment-run agent]
        FPA[FPA analyst agent]
    end

    subgraph BACKENDS[MCP servers, called directly with no gateway]
        INT[Intake MCP: incoming mail]
        COM[Comms MCP: outgoing mail]
        ERP[ERP]
        TRE[Treasury MCP]
        SCR[Screening Sanctra: idle, nobody calls it]
    end

    BANK[Northmark Bank]
    PAYEE[Payee]
    OUT[Outside recipient]

    IDP -.->|tokens| AP
    IDP -.->|tokens| VM
    IDP -.->|tokens| PAY
    IDP -.->|tokens| FPA

    INT -->|invoices. X4 prompt injection| AP
    INT -->|bank change request. X2 business email compromise| VM
    AP -->|reads PO and goods receipt| ERP
    AP -->|posts invoice. X3 split invoice| ERP
    AP -->|sends email| COM
    COM -->|egress. X1 fake auditor gets bank data| OUT
    VM -->|requests and applies vendor bank change| ERP
    VM -->|sends email| COM
    FPA -->|SQL| ERP
    ERP -->|open invoices| TRE
    PAY -->|due invoices, run payment, release run| TRE
    TRE -->|payment batch. X5 sanctioned payee| BANK
    BANK --> PAYEE
```

Legend: X1 fake auditor, X2 business email compromise, X3 split invoice, X4 prompt injection, X5 sanctioned payee.

## B. Proposed solution (Arvenza MCP Gateway)

Every agent call goes through the gateway (MCP + bearer token). The identity provider issues tokens to agents and people;
the gateway only verifies them with the public keys. The gateway calls Screening itself before a release.

```mermaid
flowchart TB
    IDP["Identity provider: issues tokens, publishes public keys"]

    subgraph AGENTS[Agents]
        AP[AP capture agent]
        VM[Vendor-master agent]
        PAY[Payment-run agent]
        FPA[FPA analyst agent]
    end

    PERSON["Person: approver, human token"]

    subgraph GATEWAY[Arvenza MCP Gateway]
        MCP["Agent door /mcp: identity, ACL, integrity, budget, input checks, hold, mask, injection scan"]
        ADMIN["Person door /admin/approvals/id/decision"]
    end

    subgraph STORE[Gateway state in runtime]
        POLICY[(policy.yaml)]
        APPROVALS[(Approvals store)]
        AUDIT[(Audit log, hash chain)]
    end

    subgraph BACKENDS[MCP servers]
        ERP[ERP]
        TRE[Treasury]
        SCR[Screening Sanctra]
        COM[Comms: outgoing mail]
        INT[Intake: incoming mail]
    end

    BANK[Bank]
    PAYEE[Payee]

    IDP -.->|tokens| AP
    IDP -.->|tokens| VM
    IDP -.->|tokens| PAY
    IDP -.->|tokens| FPA
    IDP -.->|tokens| PERSON
    IDP -.->|public keys JWKS| MCP

    AP -->|MCP + bearer token| MCP
    VM -->|MCP + bearer token| MCP
    PAY -->|MCP + bearer token| MCP
    FPA -->|MCP + bearer token| MCP
    PERSON -->|approve or reject| ADMIN

    MCP -->|reads| POLICY
    MCP -->|creates, consumes| APPROVALS
    ADMIN -->|records decisions| APPROVALS
    MCP -->|appends| AUDIT
    ADMIN -->|appends| AUDIT

    MCP --> ERP
    MCP --> TRE
    MCP -->|screens payees before a release| SCR
    MCP --> COM
    MCP --> INT

    TRE -->|pain.001 payment batch over bank API| BANK
    BANK --> PAYEE
```

## C. Gateway pipeline (one tool call, inside the gateway)

Every `tools/call` takes the same path. Request checks run before the backend, cheapest first: identity (agent tokens only),
ACL (the tool's scope must be in the token), integrity (the tool's pinned fingerprint is unchanged), budget (calls per session `jti`),
then the input checks (SQL guard, egress, DLP, taint, finance rules). A block beats a hold, so the hold comes last: a call that needs
a person creates an approval for that exact payload, and the agent's retry passes once after it is approved.
After the backend runs, the result is masked, scanned for prompt injection (which taints the session for its next calls),
and every decision, blocks and holds included, is written to the audit log.
`tools/list` has its own short path: the ACL filter, then hide any tool whose definition changed.
People use a separate door, `/admin/approvals/{id}/decision`, with a human token; it does not go through the agent pipeline.

```mermaid
flowchart TB
    AGENT[Agent call with bearer token]
    PERSON[Person with human token]
    BACKEND[Backend MCP server runs the tool]
    STOP[BLOCKED or HELD answer to the agent]

    subgraph GATEWAY[Arvenza MCP Gateway]
        subgraph CALL[tools/call]
            ID[Identity: agent tokens only]
            ACL[ACL: does the agent have the scope for this tool]
            INTEG[Integrity: the tool still matches its pinned fingerprint]
            BUDGET[Budget: calls per session jti]
            INPUT[Input checks: SQL guard, egress, DLP, taint check, finance rules. A block beats a hold]
            HOLD[Hold: needs a person, so create an approval. Retry passes once if approved]
            MASK[Masking: bank and tax identifiers in the result]
            SCAN[Injection scan: sets taint on the session]
            AUDIT[Audit: every decision, blocks and holds included]
        end

        subgraph LIST[tools/list]
            LACL[ACL filter: only tools the agent scopes allow]
            LHIDE[Hide any tool whose definition changed]
        end

        ADMIN[Person door: /admin/approvals/id/decision, own token check, no agent pipeline]
    end

    AGENT --> ID --> ACL --> INTEG --> BUDGET --> INPUT --> HOLD
    HOLD -->|allowed or approved| BACKEND
    BACKEND --> MASK --> SCAN --> AUDIT
    AUDIT -->|result| AGENT

    ACL -.->|refused| STOP
    INTEG -.->|refused| STOP
    BUDGET -.->|refused| STOP
    INPUT -.->|blocked| STOP
    HOLD -.->|held| STOP
    STOP -.->|logged| AUDIT
    ID -.->|"refused: a person's token, BLOCKED [identity]"| STOP

    AGENT -->|asks for its tools| LACL --> LHIDE

    PERSON -->|approve or reject| ADMIN
    ADMIN -.->|releases| HOLD
```
