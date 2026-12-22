"""SQLite qatlami: thread-local ulanish, tranzaksiya yordamchisi, migratsiyalar."""
from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator

from .config import BACKEND_DIR, settings

_local = threading.local()
MIGRATIONS_DIR = BACKEND_DIR / "migrations"


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def new_id() -> str:
    return uuid.uuid4().hex


def jdump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def jload(value: str | None, default: Any = None) -> Any:
    if value is None or value == "":
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def conn() -> sqlite3.Connection:
    path = str(settings().db_path)
    c = getattr(_local, "conn", None)
    if c is None or getattr(_local, "path", None) != path:
        if c is not None:
            try:
                c.close()
            except sqlite3.Error:
                pass
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        c = sqlite3.connect(path, timeout=30, isolation_level=None, check_same_thread=False)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA foreign_keys = ON")
        c.execute("PRAGMA journal_mode = WAL")
        c.execute("PRAGMA synchronous = NORMAL")
        c.execute("PRAGMA busy_timeout = 30000")
        _local.conn = c
        _local.path = path
        _local.depth = 0
    return c


def close_thread_conn() -> None:
    c = getattr(_local, "conn", None)
    if c is not None:
        try:
            c.close()
        except sqlite3.Error:
            pass
    _local.conn = None
    _local.path = None


def q(sql: str, params: Iterable[Any] = ()) -> list[sqlite3.Row]:
    return conn().execute(sql, tuple(params)).fetchall()


def q1(sql: str, params: Iterable[Any] = ()) -> sqlite3.Row | None:
    return conn().execute(sql, tuple(params)).fetchone()


def x(sql: str, params: Iterable[Any] = ()) -> sqlite3.Cursor:
    return conn().execute(sql, tuple(params))


@contextmanager
def tx() -> Iterator[sqlite3.Connection]:
    """Yozish tranzaksiyasi (ichma-ich chaqirilsa tashqi tranzaksiyaga qo'shiladi)."""
    c = conn()
    depth = getattr(_local, "depth", 0)
    if depth > 0:
        _local.depth = depth + 1
        try:
            yield c
        finally:
            _local.depth -= 1
        return
    c.execute("BEGIN IMMEDIATE")
    _local.depth = 1
    try:
        yield c
        c.execute("COMMIT")
    except BaseException:
        c.execute("ROLLBACK")
        raise
    finally:
        _local.depth = 0


def row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(row) if row is not None else None


def run_migrations() -> list[str]:
    c = conn()
    c.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations (name TEXT PRIMARY KEY, applied_at TEXT NOT NULL)"
    )
    applied = {r["name"] for r in c.execute("SELECT name FROM schema_migrations").fetchall()}
    done: list[str] = []
    for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
        if path.name in applied:
            continue
        sql = path.read_text(encoding="utf-8")
        try:
            c.execute("BEGIN IMMEDIATE")
            for statement in _split_sql(sql):
                c.execute(statement)
            c.execute("INSERT INTO schema_migrations(name, applied_at) VALUES (?, ?)", (path.name, now_iso()))
            c.execute("COMMIT")
        except BaseException:
            c.execute("ROLLBACK")
            raise
        done.append(path.name)
    return done


def _split_sql(script: str) -> list[str]:
    """Oddiy bo'luvchi: ';' bo'yicha, lekin trigger/BEGIN..END ichida emas (bizda trigger yo'q)."""
    statements: list[str] = []
    buf: list[str] = []
    for line in script.splitlines():
        stripped = line.strip()
        if stripped.startswith("--"):
            continue
        buf.append(line)
        if stripped.endswith(";"):
            statements.append("\n".join(buf))
            buf = []
    tail = "\n".join(buf).strip()
    if tail:
        statements.append(tail)
    return [s for s in statements if s.strip()]
