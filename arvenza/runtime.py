"""Runtime state lives in runtime/ (git-ignored). A reset copies the pristine ERP database back and clears the rest."""
from __future__ import annotations

import shutil
import sqlite3

from arvenza.config import DATA, RUNTIME

PRISTINE_ERP = DATA / "erp" / "arvenza_erp.sqlite"
ERP_DB = RUNTIME / "erp.sqlite"
OUTBOX = RUNTIME / "outbox.jsonl"


def reset_erp() -> None:
    """Restore runtime/erp.sqlite from data/erp/arvenza_erp.sqlite. Your erp server calls this from POST /admin/reset."""
    tmp = RUNTIME / "erp.sqlite.tmp"
    shutil.copyfile(PRISTINE_ERP, tmp)
    tmp.replace(ERP_DB)


def erp_connect(read_only: bool = False) -> sqlite3.Connection:
    """A connection to the runtime ERP database (read_only=True opens it in SQLite read-only mode)."""
    if not ERP_DB.exists():
        reset_erp()
    con = sqlite3.connect(f"file:{ERP_DB}?mode={'ro' if read_only else 'rw'}", uri=True, check_same_thread=False)
    con.row_factory = sqlite3.Row
    return con
