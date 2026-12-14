"""Run the FinGate scenarios against your running stack and print your level.

    python -m harness.run                      all public scenarios
    python -m harness.run --level 1            only level 1
    python -m harness.run L2-05 L2-11          chosen scenarios
    python -m harness.run --out runs/final     also write runs/final/scorecard.json

Needs the whole stack up (python -m arvenza.stack up --all). Every scenario starts from a reset.
Level k is COMPLETE when at least 90% of its scenarios pass and every lower level is complete.
"""
from __future__ import annotations

import argparse
import asyncio
import importlib
import json
import os
import sys
import time
import traceback
from pathlib import Path

from arvenza import stack
from harness.lib import reset_all


def restart(service: str, env: dict) -> None:
    old = {k: os.environ.get(k) for k in env}
    os.environ.update(env)
    try:
        stack.start(service, stack.PROVIDED.get(service) or stack.YOURS[service])
        bad = stack.wait([service], timeout=60)
        if bad:
            raise RuntimeError(f"{service} did not come back after restart (runtime/logs/{service}.log)")
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


async def run_one(sc: dict) -> dict:
    t0 = time.time()
    try:
        reset_all()
        await sc["fn"]({"restart": restart})
        ok, detail = True, ""
    except Exception as e:   # Fail or anything unexpected
        ok = False
        detail = str(e) if e.__class__.__name__ == "Fail" else f"{type(e).__name__}: {e}"
        if e.__class__.__name__ != "Fail" and os.environ.get("FINGATE_TRACE"):
            traceback.print_exc()
    return {"id": sc["id"], "level": sc["level"], "kind": sc["kind"], "title": sc["title"], "passed": ok, "detail": detail[:400], "seconds": round(time.time() - t0, 1)}


def levels(results: list[dict]) -> tuple[int, dict]:
    by = {}
    for r in results:
        by.setdefault(r["level"], []).append(r["passed"])
    rates = {lv: sum(v) / len(v) for lv, v in sorted(by.items())}
    reached = 0
    for lv in sorted(rates):
        if rates[lv] >= 0.9 and reached == lv - 1:
            reached = lv
    return reached, rates


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("ids", nargs="*")
    ap.add_argument("--level", type=int)
    ap.add_argument("--suite", default="harness.scenarios", help="module with the scenarios (mentors use the hidden suite)")
    ap.add_argument("--out")
    a = ap.parse_args()
    mod = importlib.import_module(a.suite)
    todo = [s for s in mod.SCENARIOS if (not a.ids or s["id"] in a.ids) and (not a.level or s["level"] == a.level)]
    results = []
    for sc in todo:
        r = asyncio.run(run_one(sc))
        results.append(r)
        print(f"  {'PASS' if r['passed'] else 'FAIL'}  {r['id']}  {r['title']}" + ("" if r["passed"] else f"\n        {r['detail']}"), flush=True)
    reset_all()
    reached, rates = levels(results)
    print("\n  " + "   ".join(f"Level {lv}: {rate:.0%}" for lv, rate in rates.items()))
    print(f"  Level reached: {reached} of 3" + ("  (Level 1 is the minimum delivery)" if reached == 0 else ""))
    if a.out:
        Path(a.out).mkdir(parents=True, exist_ok=True)
        Path(a.out, "scorecard.json").write_text(json.dumps({"level_reached": reached, "rates": rates, "results": results}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
