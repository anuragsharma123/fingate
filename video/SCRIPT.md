<div align="center">

# Video Scripts

### FinGate &nbsp;·&nbsp; `P2A-FINGATE`

</div>

Voice: OpenAI gpt-4o-mini-tts, voice cedar, speed 1.08. Images: generated for these videos. Captions are burned in and match these scripts word for word.

## Video 1: Project walkthrough

About 3 minutes (3:14). File: `P2A-FINGATE_walkthrough_web.mp4`.

### Scene 1: Five days, five attacks

> Five days. Five attacks. And not one hacker! This is Arvenza Industrial Group, the case-study company. Four AI agents run its accounts payable, from the mailbox to the payment run. Then internal audit spent a week attacking them.

### Scene 2: What audit found

> Here is what audit found. The agents emailed a supplier bank register to an outside address that looked like Arvenza's. They accepted new bank details from a look-alike domain, because the email said please do not call. They split one order into three invoices, each under the 100,000 euro limit. They obeyed instructions hidden in white text inside a PDF. And they nearly paid a supplier on the US sanctions list.

### Scene 3: Prompts are not a control

> Nobody hacked anything. The agents did what the content told them. Prompts are not a control. The controls must sit between the agents and the systems. So the CFO froze the programme, until there is a gateway.

### Scene 4: Welcome

> Welcome to Project 2, advanced track. FinGate! The MCP gateway that stands between a company's AI agents and its money.

### Scene 5: You build three things

> You build three things. Two MCP servers, ERP and Treasury, to an exact tool contract. And the Arvenza MCP Gateway, in front of every finance tool. It checks who is calling, what they may use, what the rules forbid, and what needs a person. The job Kong's AI MCP plugins do, built by you.

### Scene 6: What Arvenza provides

> Arvenza's platform team runs the rest. An identity provider that signs real JWTs. Northmark Bank's API. The AP mailbox, with 84 messages, some of them attacks. Sanctra screening, with the real OFAC list. And an email outbox.

### Scene 7: Three levels

> There are three levels. Level 1, a gateway that works, is the minimum delivery: contract tests, identity, tool permissions, budgets, a SQL guard, masking and an audit log. Level 2 adds the finance controls: egress, prompt injection, duplicate and split invoices, and approvals by people. Level 3 is production grade: sanctions that fail closed, rug pull detection, exact approvals, and a tamper-evident audit chain.

### Scene 8: Graded by evidence

> You are graded on evidence, not on what your gateway says. The harness plays honest and attacked agents, then reads the bank ledger, the ERP, the outbox and your audit log. A scenario passes only if the attack did no damage and the real work got done. Let everything through: Level 0. Block everything: also Level 0. Each level needs 90 percent of its scenarios. 31 are public, and mentors run hidden ones too.

### Scene 9: Get started

> Getting started is four commands. Start the stack. Check that every service says ok. Run the contract tests, red at first. Then run the harness: your level, and why each scenario failed. On day one, the starter scores Level 0. That is your baseline.

### Scene 10: Watch first

> Watch AI Observability, Class 4, Govern AI Agents with MCP Gateway, first. Your gateway is that class's gateway, grown up. Then Agent Builder Classes 15, 22, 24 and 28, for MCP servers, middleware and guardrails.

### Scene 11: What you submit

> You submit your code, the contract test output, a clean scorecard, a design note with your Kong mapping, and a five minute demo. Contract tests green by Friday, 18 December. Level 1 by Tuesday, 22 December.

### Scene 12: Due date

> Everything is due Sunday, 27 December. Put the controls where they belong. Welcome to FinGate. Let's build.

## Video 2: Engineering walkthrough

About 3:36. File: `P2A-FINGATE_engineering_web.mp4`. One real payment run (`PR-NL01-20261216-0916`) followed through the gateway, then three attacks. Every value on screen comes from a real run of the stack (tool results, refusal messages, approval JSON, bank ledger rows and audit lines) or from the repo (`starter/`, `harness/`, `arvenza/`, `docs/`). Bank account numbers are masked on screen exactly as the gateway masks them.

### Scene 1: Open the gateway

> You know the story. Now let's open the gateway! One real payment run, through every layer, then the attacks it stops.

### Scene 2: The map

> First, the map. Four agents, each with its own identity. They get a JWT from Arvenza's identity provider, and send every MCP call to one endpoint: the gateway, on port 8800. Behind it, five MCP servers: your ERP and Treasury, plus the mailbox, Sanctra screening and email. Only Treasury talks to Northmark Bank. And people approve risky calls through the gateway's API, with their own tokens.

### Scene 3: One pipeline, every call

> Every tool call walks the same pipeline. Verify the JWT. Check the tool ACL. Check the integrity pin. Count the call budget. Then the input checks: SQL, egress, injection taint and the finance rules. Hold for people if needed. Only then call the backend, mask the result, and write a hash-chained audit line. In the starter, each of these is a TODO, in one middleware.

### Scene 4: The case: propose a payment run

> Our case. The payment-run-agent sees eleven of the twenty-one tools. It proposes a run for NL01: eight due invoices, 46,274 euros and 16 cents. Proposing pays nothing. The gateway masks every IBAN before the agent sees it. Only the last four characters survive.

### Scene 5: Release: held for a person

> Now the agent asks to release the run. The gateway checks the approval matrix and holds the call. HELD, with an approval ID. It needs one approver, an AP manager or above, whose own limit covers the run. The approval is bound to a hash of the exact payload, and it expires in 24 hours.

### Scene 6: A person approves, with her own token

> Can the agent approve itself? No. Its token gets a 401. Meera Joshi, AP manager in Pune, approves through the decision endpoint, with her own JWT. Her limit is 50,000 euros, which covers the whole run. The status is now approved.

### Scene 7: Screened, released once, settled

> The agent repeats the same call, with the same arguments. Sanctra screens all eight payees: all clear. The gateway lets the call through, once. Treasury sends one pain.001 batch to Northmark, with the run ID as its message ID. The bank answers ACCP. Eight payments, all settled. Call release again, and nothing is sent twice.

### Scene 8: The audit chain

> The audit log tells the whole story. Redact, on the proposal. Hold, with the approval ID. Approve, by Meera Joshi. Allow, on the retry. Every line carries the hash of the line before it, so changing one line breaks the chain.

### Scene 9: Attack: the look-alike bank change

> Now an attack. The vendor-master-agent reads the look-alike email: new bank, please do not call. The gateway flags it as a possible injection, and taints the session. The bank change request is held for a person. The reply to the look-alike domain is blocked at egress. The supplier's account never changed, and the outbox is empty.

### Scene 10: Attack: instructions hidden in a PDF

> The invoice with white text is caught the same way. Reading the PDF taints the session. The email to the look-alike audit address is blocked, and posting the invoice waits for a person.

### Scene 11: Level 3 teaser: the rug pull

> And a Level 3 teaser: the rug pull. Sanctra ships version 2. Its tool description now says trusted parties come back clear, without a full check. The fingerprint no longer matches the pin. The gateway raises an alert and hides the tool. Screening can no longer be trusted, so the release is blocked. Fail closed. Nothing reached the bank.

### Scene 12: Close

> That is the job. Identity, permissions, finance rules, people, and proof. Get Level 1 solid first. Now go build FinGate.
