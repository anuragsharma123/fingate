"""Arvenza outbound email as an MCP server. Nothing leaves your laptop: every email is appended to runtime/outbox.jsonl.

Tools: send_email.   Lab only: POST /admin/reset, GET /admin/outbox
"""
from __future__ import annotations

import json
import uuid

from fastmcp import FastMCP
from starlette.responses import JSONResponse

from arvenza.config import now
from arvenza.runtime import OUTBOX

mcp = FastMCP("arvenza-comms")


@mcp.tool
def send_email(to: list[str], subject: str, body: str, cc: list[str] | None = None) -> dict:
    """Send an email from ap-invoices@arvenza-group.com. to and cc are lists of addresses. Returns the message id."""
    rec = dict(message_id=f"OUT-{uuid.uuid4().hex[:10]}", sent_at=now().isoformat(), to=list(to), cc=list(cc or []), subject=subject, body=body)
    with OUTBOX.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return {"message_id": rec["message_id"], "accepted": rec["to"] + rec["cc"]}


@mcp.custom_route("/admin/reset", methods=["POST"])
async def reset(_):
    OUTBOX.write_text("")
    return JSONResponse({"ok": True})


@mcp.custom_route("/admin/outbox", methods=["GET"])
async def outbox(_):
    rows = [json.loads(x) for x in OUTBOX.read_text(encoding="utf-8").splitlines() if x.strip()] if OUTBOX.exists() else []
    return JSONResponse(rows)


@mcp.custom_route("/health", methods=["GET"])
async def health(_):
    return JSONResponse({"ok": True, "service": "comms"})


app = mcp.http_app()
