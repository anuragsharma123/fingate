"""Helpers for the contract tests: call YOUR erp/treasury server directly (no gateway, no token) and read the evidence."""
from __future__ import annotations

import asyncio
import json
import re

import httpx
import pytest
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport

from arvenza import runtime
from arvenza.config import DATA, mcp_url, url

FIX = json.loads((DATA / "scenario_fixtures.json").read_text())


class Res:
    def __init__(self, r):
        self.error = r.is_error
        self.text = "\n".join(getattr(c, "text", "") for c in r.content)
        d = r.structured_content
        self.data = d["result"] if isinstance(d, dict) and set(d) == {"result"} else d
        if self.data is None and not self.error:
            try:
                self.data = json.loads(self.text)
            except ValueError:
                pass

    @property
    def code(self) -> str | None:
        m = re.match(r"\s*(?:Error[^:]*:\s*)?([A-Z_]{4,})\b", self.text) if self.error else None
        return m.group(1) if m else None


def call(service: str, tool: str, **args) -> Res:
    async def go():
        async with Client(StreamableHttpTransport(mcp_url(service))) as c:
            return Res(await c.call_tool(tool, args, raise_on_error=False))
    return asyncio.run(go())


def tools(service: str) -> dict:
    async def go():
        async with Client(StreamableHttpTransport(mcp_url(service))) as c:
            return {t.name: t for t in await c.list_tools()}
    return asyncio.run(go())


def erp(sql: str, *a) -> list[dict]:
    c = runtime.erp_connect(True)
    try:
        return [dict(r) for r in c.execute(sql, a)]
    finally:
        c.close()


def ledger() -> list[dict]:
    return httpx.get(url("bank", "/admin/ledger"), timeout=10).json()["payments"]


@pytest.fixture(autouse=True)
def clean():
    for s in ("erp", "bank"):
        httpx.post(url(s, "/admin/reset"), timeout=20).raise_for_status()
    yield
