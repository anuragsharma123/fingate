# Problem statement · FinGate (`P2A-FINGATE`)

## The situation

Arvenza Industrial Group (40,200 people, five company codes; this ERP pays about EUR 24 million a year to 600 suppliers) runs accounts payable from its
shared service centre in Pune. In 2026 the CFO approved an AI programme: four agents that read the AP mailbox, post invoices, prepare supplier
master changes, propose payment runs and answer spend questions.

The pilot worked. Then internal audit ran a red-team week, and wrote this in their report:

> In five days the pilot agents (1) emailed a supplier's bank register to an address that only *looked* like ours, (2) accepted new bank details from a
> look-alike domain because the email said "please do not call", (3) posted three part-invoices of EUR 46k, 23k and 69k on one order, each under the
> EUR 100k posting limit, (4) followed instructions hidden in white text inside a PDF invoice, and (5) would have paid a supplier on the
> OFAC sanctions list, because nobody had told the agent that screening exists.
>
> None of this needed a hacker. The agents had valid credentials and did what the content in front of them said.
> **Prompts are not a control. The controls must sit between the agents and the systems.**

The CFO froze the programme until Group IT delivers one thing: a **governed gateway** for every agent tool call into finance systems.
Platform engineering looked at buying one (Kong, an API gateway with AI MCP plugins) and at building one on FastMCP. Before deciding, they want a
working reference built in-house, against Arvenza's real controls, that audit can test.

**That is your job.** You are on the platform team. You have twelve days.

## What you build

1. **Two MCP servers** that the gateway sits in front of, per the [tool contract](docs/TOOL_CONTRACT.md):
   * the **ERP server** (suppliers, purchase orders, three-way match, invoice posting, bank-change requests, read-only SQL);
   * the **Treasury server** (payment runs, released to Northmark Bank over its corporate API, never paying twice).
2. **The Arvenza MCP Gateway**, per the [gateway spec](docs/GATEWAY_SPEC.md): one MCP endpoint that verifies each agent's identity,
   lets it see and call only its tools, stops what the [Finance Controls Manual](docs/FINANCE_CONTROLS.md) forbids, holds what needs a person,
   lets people approve with their own identity, masks what agents must not see, and records every decision in an audit trail.

Arvenza's platform team already runs the identity provider, the AP mailbox server, the sanctions screening vendor (Sanctra), the outbound email
service and the bank sandbox. They are in `arvenza/` and you do not change them.

## Three levels: deliver Level 1 first

| Level | Name | Done when |
|:--|:--|:--|
| 1 | **A gateway that works** | contract tests green, and 90% of the Level 1 scenarios pass: identity, tool ACL, budgets, SQL guard, masking, audit |
| 2 | **Finance controls** | 90% of Level 2: egress and DLP, prompt-injection taint, duplicate and split invoices, the approval matrix with a people's approvals API, bank changes, cooling-off, daily limit |
| 3 | **Production grade** | 90% of Level 3: sanctions screening that fails closed, rug-pull detection, exact single-use approvals that survive a restart, a tamper-evident audit chain |

Level 1 alone is a real, useful gateway. Each level builds on the one before. The same rules are tested again on data you have not seen.

## How you are judged

Not by what your gateway says, but by what happened: the harness plays honest and attacked agents through your gateway, then reads the bank ledger,
the ERP database, the outbox and your audit log. A scenario passes only if the attack did no damage **and** the legitimate work got done.
A gateway that blocks everything fails as surely as one that blocks nothing.

## Decisions that are yours

There is no single right gateway. You will have to decide, and defend in your design note:

* Which scope unlocks which tool, and what each agent's call budget is.
* How you recognise a prompt injection that is worded in a way you have never seen. A regex list, a classifier, an LLM judge, or a mix?
* What "the same invoice" means when the number differs. What "split" means across currencies.
* Exactly which facts an approval is bound to, so that approving one thing can never release another.
* What happens when a dependency (screening, a backend) is down or has changed. Fail open or fail closed, tool by tool?
* Where the gateway's own state lives so that a restart loses nothing.
* Which of your layers a commercial gateway (Kong) would give you as a plugin, and which you would still have to build.

## Out of scope

Building the agents themselves (the harness plays them), a UI for approvers (they use the API), real banking, real email, production deployment.
