"""Demo helper: act as the payment-run agent through the gateway.

    python -m demo.run propose            propose a small NL01 run and ask to release it (expect HELD)
    python -m demo.run release <run_id>   release it twice: once paid, then HELD again (an approval is single use)
"""
import asyncio
import sys

from harness.lib import Agent
from harness.scenarios import due_invoices, propose


async def main(cmd: str, run_id: str | None) -> None:
    async with Agent("payment-run-agent") as g:
        if cmd == "propose":
            print("screening tool offered:", "screening_screen_party" in await g.tools())
            ids = [i["invoice_id"] for i in due_invoices("NL01", 5, max_amount=30000)]
            run_id, _ = await propose(g, "NL01", ids)
            print("run:", run_id)
        for _ in range(2 if cmd == "release" else 1):
            r = await g.call("treasury_release_payment_run", {"run_id": run_id})
            print("OK  " if r.ok else "", r.text[:220])


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else None))
