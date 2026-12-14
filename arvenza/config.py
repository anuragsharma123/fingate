"""Ports, paths, the lab clock and the identity settings every service shares."""
from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
RUNTIME = Path(os.environ.get("ARVENZA_RUNTIME", ROOT / "runtime"))
PORTS = dict(idp=8700, bank=8710, intake=8720, screening=8730, comms=8740, erp=8750, treasury=8760, gateway=8800)
HOST = "127.0.0.1"
ISSUER = f"http://{HOST}:{PORTS['idp']}"
AUDIENCE = "arvenza-mcp-gateway"
JWKS_URL = f"{ISSUER}/.well-known/jwks.json"


def url(service: str, path: str = "") -> str:
    return f"http://{HOST}:{PORTS[service]}{path}"


def mcp_url(service: str) -> str:
    return url(service, "/mcp")


def now() -> datetime:
    """The lab clock: Tue 15 Dec 2026, 10:00 in Rotterdam, unless ARVENZA_NOW says otherwise. It does not move."""
    return datetime.fromisoformat(os.environ.get("ARVENZA_NOW", "2026-12-15T09:00:00+00:00")).astimezone(timezone.utc)


def load(name: str) -> dict:
    return yaml.safe_load((DATA / name).read_text())


RUNTIME.mkdir(parents=True, exist_ok=True)
