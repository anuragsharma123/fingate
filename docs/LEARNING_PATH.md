# Learning Path

FinGate is built on one class above all: **AI Observability, Class 4: Govern AI Agents with MCP Gateway**. That class builds a gateway for a support agent
with CRM and SQL servers and seven failure scenarios. FinGate takes the same pattern into finance, where the failures cost money, and adds what a platform
team needs: real identity, approvals by people, and a gateway you can prove is safe.

Watch the **chapters** listed, not whole classes. Links open the lesson on Skool; Skool cannot jump to a time, so use the times as written.

## What to watch, in order

| # | When | Lesson | Chapters | You need it for |
|:--|:--|:--|:--|:--|
| 1 | Day 1 | [**AI Observability · Class 4: Govern AI Agents with MCP Gateway**](https://www.skool.com/the-agent-lab-3899/classroom/23282c77?md=f1b18cfd8fb6440898f566da2ae5d571) (1:13:30) | **The whole class.** Key moments: 08:12 API gateway concepts; 16:13 the seven failure scenarios; 18:17 prompt injection and exfiltration; 26:11 fraudulent updates and approvals; 29:00 PII exposure; 31:00 runaway agents, tool poisoning, destructive actions; 35:47 gateway architecture; 36:33 policy YAML; 47:00 SQL guards and sensitive data; 49:30 contextual decision checks; 51:36 policy middleware; 54:14 the MCP proxy gateway; 1:01:00 authorization; 1:11:38 MCP gateway vs AI gateway | The whole project. Your gateway is this class's gateway, grown up |
| 2 | Day 1 | [**Agent Builder · Class 15: What is MCP? Create your first MCP Server**](https://www.skool.com/the-agent-lab-3899/classroom/b7d69f3c?md=90fa48ff33754c6f831f40d84f25e1ad) | 20:38 host, client and server; 27:31 stdio and streamable HTTP; 34:19 tools/list and tools/call; 43:16 official SDK and FastMCP; 46:46 a server with tools over HTTP; 48:17 MCP Inspector; 1:08:30 registries and company catalogs; 1:18:36 tool descriptions on the server | Your ERP and treasury servers (Level 1) |
| 3 | Day 3 | [**Agent Builder · Class 22: Prebuilt Middlewares**](https://www.skool.com/the-agent-lab-3899/classroom/b7d69f3c?md=7652c40a6f5444f792fdd414079534b1) | 17:47 human in the loop for tools that move money; 20:34 interrupt_on and exact tool names; 26:52 autonomy levels when you govern many agents; 32:51 call limits; 38:25 PII detection: block, redact, mask, hash; 51:53 a governance package for your company | Budgets, masking, and why approvals belong to people |
| 4 | Day 3 | [**Agent Builder · Class 24: Custom Middleware Deep Dive**](https://www.skool.com/the-agent-lab-3899/classroom/b7d69f3c?md=e8c060a479ae4fa29cb6ae4c89c406c9) | 13:38 decision table: validate, trace, budget, check output, log; 16:41 why a global counter breaks with many users; 28:48 the order of middleware matters; 55:36 wrap_tool_call; 58:09 recipes: fingerprint cache, token bucket, PII redaction | How to order the checks in your middleware |
| 5 | Day 5 | [**Agent Builder · Class 28: Guardrails, Content Filtering and Subgraphs**](https://www.skool.com/the-agent-lab-3899/classroom/b7d69f3c?md=ec1bad158e3547e3b44638bcd97cabf9) | 02:03 an agent with no guardrails leaks a card number; 04:42 leaks into logs and emails; 07:52 deterministic and model-based guardrails; 21:51 keywords cannot see intent; 27:42 an LLM judge with a policy; 35:26 redaction breaks tool lookups | Injection detection and DLP (Level 2) |
| 6 | Day 8 | [**Agent Builder · Class 27: Multi-Agent Handoffs and Other Flows**](https://www.skool.com/the-agent-lab-3899/classroom/b7d69f3c?md=2d298092afb145cd904a1bda324b6b35) | 15:27 versioning and rollback; 16:53 audit logs: why nothing is hard deleted; 18:01 authorization and OPA; 21:31 human review and an accountable owner | Audit chain and approvals (Level 3) |
| 7 | Day 8 | [**Agent Builder · Class 26: Multi-Agent Orchestration, Scaling**](https://www.skool.com/the-agent-lab-3899/classroom/b7d69f3c?md=325e23d65f7b4dd6a36ab91a49c1809e) | 40:51 what a registry row holds; 46:26 listed is not the same as allowed; 48:32 versions: one active, roll back | Tool pinning and the rug pull (Level 3) |

## Read

| Page | Why |
|:--|:--|
| FastMCP: [Proxy servers](https://gofastmcp.com/servers/proxy), [Composition (mount)](https://gofastmcp.com/servers/composition), [Middleware](https://gofastmcp.com/servers/middleware), [Token verification](https://gofastmcp.com/servers/auth/token-verification) | The four FastMCP features the gateway is made of |
| MCP specification: [Authorization](https://modelcontextprotocol.io/specification/2025-06-18/basic/authorization) and [Security best practices](https://modelcontextprotocol.io/specification/2025-06-18/basic/security_best_practices) | Why the gateway, not the agent, holds identity; token passthrough; confused deputy |
| Kong: [AI MCP Proxy](https://developer.konghq.com/plugins/ai-mcp-proxy/), [AI MCP OAuth2](https://developer.konghq.com/plugins/ai-mcp-oauth2/), [AI Prompt Guard](https://developer.konghq.com/plugins/ai-prompt-guard/), [AI PII Sanitizer](https://developer.konghq.com/plugins/ai-sanitizer/) | How a commercial gateway splits these jobs into plugins. Map each of your layers to one |
| OWASP: [LLM01 Prompt Injection](https://genai.owasp.org/llmrisk/llm01-prompt-injection/), [LLM06 Excessive Agency](https://genai.owasp.org/llmrisk/llm062025-excessive-agency/) | The two risks this project is about |
| FBI IC3: [Business Email Compromise](https://www.ic3.gov/PSA/2024/PSA240911) | The real fraud behind the bank-change scenarios |
| OFAC: [Sanctions List Service](https://ofac.treasury.gov/sanctions-list-service) and [Sanctions List Search FAQs](https://ofac.treasury.gov/faqs/topic/1591) (fuzzy name matching and scores) | Why screening is fuzzy, and why a potential match is never paid |
| ISO 20022: [message definitions](https://www.iso20022.org/iso-20022-message-definitions) (pain.001 credit transfer; the external code sets hold the reason codes) | The bank batch your treasury server sends |
