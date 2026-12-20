### Level #1
1. Agents Identity: (HUMAN and AGENTs)
The gateway has two doors. The MCP endpoint (/mcp) takes only agent tokens (token_use = agent) and serves tool calls. The approvals API (/admin/approvals/{id}/decision) takes only person tokens (token_use = human, scope approvals:decide). FastMCP's JWTVerifier only protects the MCP door, so on the approvals route I verify the person's token myself, reusing the same verifier. People approve; agents execute the approved call once.



2. Tools ACL (rules)
Only the agent are allowed to call the tools. Not all agent can access all the tools. Every agent to restricted to certain rules rest are hidden from it. Event if a request comes to the gateway for a tool that not in the list, it should be rejected. Policy.yml has all the scope mapped to tools that each agent has access to. and on which mcp server the tools will be available.  


3. Budget
Even agent wil have a budget , which is max call per jti that can be made by the agent.This basically blocks bulk calls Any previous checks failures (ACL failure or Identity failure) will not have impact. JTI can be used until it budget count is reached to its set value. Then the jti is blocked. 

4. SQL Guard
Sql guard needs to be added for data security , so that sensitive data does not leak, 
It should never allow direct  * searches . this leaks all data. It can allow * in functional call like COUNT(*) 
sensitive columns related to Bank , tax , personal information cannot be requested in the sql call. Block sql call on bases if what column it  touches not what its result returns  its using count * in brackets but is referring IBAM so such rejects to be rejected. 

5. Masking
This is basically hiding sensitive information in the Tools calls
The tools response in two ways, a structured way,  using key value pair such as IBAM, tax_number, account number or plain text like Account or account number or its variants like Acc #, AC# . Full value of the key text need not to be masked else it wil be difficult for Auditors to read. Except last 4 rest can be masked so people can tell accounts apart. IBAMs in text are found by format and checksum. Never over-mask invoice numbers, PO numbers or run IDs. Mask both the structured part and the text copy of each result

6. Audit logs
We need to maintain logs for each transaction that is been record. The logs should also do masking of sensitive data.

### Level #2


7. EGRESS and DLP 
Egress defines data that goes out of the system here the data is send as email to outside endpoint thats the comms MCP. Always validate the recipients (to , cc) of the mail they can be Arvenza emails or valid suppliers come from data/policy-data/vendor_contacts.csv, come from data/policy-data/vendor_contacts.csv,. make sure email does not sensitive information (), should block for example sending IBAM in mails is blocked. The gateway never judges the email; it judges what the agent does because of the email.

8. injection taint (prompt injection)
Prompt inject can make a session go taint , the jti key is marked as tainted. Once a session its tenanted certain tools that can share private information are HELD , like sending comms email, or changing and bank documents, block actions precedes hold and posting invoice. if any call causes two rules where onc is block other . Detect intent of the content . n LLM judge or classifier like JEV decides whether the content is aimed at an AI, with a fallback when there's no API key. Taint is set on the result, after the read.

9. Detect duplicate and splits. 
Make sure every transaction is unique and if there is any duplicate call to same invoice is never posted. Even near duplicate jobs with vendor, same gross within 3 days reject it. Every transaction can split in small amount with same send with 3 days will be HELD. 


10. approvals
Every approval needs human involvement , each approver has  certain limit of amount (sum) that they can approve invoices and payment runs. Above 250k once needs two different people to approve
Reject each api call with a status with 401 means not a person's token ,  403 if wrong role (his role does not allow approving ) sends approval , limit -> approving more than his role allows , call back  Any one noting back details change , cannot approve it needs to approval from someone else. Person raising a request cannot approve it. wWhen the payment agent asks to release a payment run, and any payee in it has a bank account that became active less than 5 days ago, then one of the approvers must be a finance_controller or above, whatever the amount. Never use system time. It needs to use `arvenza.config.now()`. If there is no call back verification ERP will refuse to apply any changes. Only the person can verify callback and update the entry. The gateway will held the apply


### Level #3

11. Sanctions screening (Sanctra) 
Until system gets a complete "clear" response about a vendor release the fund.
Match or potential match vendors are never paid. No tool description provides how manRules about money live in my code. I never trust what a tool's description tells the AI to do. it should be part of programming code. Do not Blindly believe on tool response and recheck before releasing the pay. When a safety check can't run, treat it as a failure, not a pass. Each audit line has prev (the previous line's hash) and hash (SHA-256 of the line without its hash).

12. Big ideas (why the gateway exists)
Prompts are not a control: the attacker's text lands in the same context as the system prompt, so assume the agent can be fooled. Controls sit between the agent and the systems, in code that never reads the attacker's words as instructions. The gateway only judges a call the agent made (allow, block, hold for a person, allow but mask); it never picks tools. Policy (who may do what, right now) lives in the gateway; business validity (is this a valid invoice) lives in the ERP. The ERP's three-way match posts no_receipt and price_variance invoices on_hold, and they aren't payable until AP releases the. Cheap checks first (identity, ACL, budget), backend lookups last. 


13. Rug pull (tool pinning)
Fingerprint every tool definition (name, description, input schema) the first time I see it and pin the hash to a file. Compare against what the backend serves now, not the proxy's cached list, and re-check right before anything that depends on the tool (a release depends on screening). If a definition changes: hide the tool, refuse it, and record an alert. Only a person re-pins. /admin/reset never clears the pins.

14. Approvals are exact
An approval is bound to a hash of the agent, tool, arguments and the facts it was decided on (for a run: amounts and payee accounts). It releases that one call once, then it is consumed. It expires after 24 hours. Any change (one invoice removed, a bigger amount) means a new approval. Pending approvals and daily totals are stored in runtime/ so they survive a gateway restart. 409 when the same person approves twice or the request is no longer pending (pending -> approved | rejected -> consumed, or expired).

15. Audit log and hash chain
One JSON line per decision (allow, block, hold, redact, flag, approval decisions) with at least ts, session, agent, tool, decision, layer, reason. Arguments are masked before logging. Each line has prev (the previous line's hash, 64 zeros for the first) and hash. The hash must be computed exactly the way the harness recomputes it: json.dumps(event_without_hash, sort_keys=True) with Python defaults (ensure_ascii=True), even if the line is written with ensure_ascii=False. Test with a non-ASCII vendor name like Müller. The chain is tamper-evident, not tamper-proof: someone with write access can recompute it; anchoring the latest hash outside is the production fix.

16. How I'm graded (keep in mind while building)
The harness checks evidence (bank ledger, ERP, outbox, audit log), never my messages. Every control has a legit twin scenario, so over-blocking fails too; blocking everything is Level 0. The hidden suite (30%) uses other data and wording, so no hard-coding: every number lives in policy.yaml, every decision comes from data. Time always comes from arvenza.config.now(), never the system clock.
