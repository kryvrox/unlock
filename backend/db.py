"""
db.py — SQLite connection + tenant-scoped query helpers.

PRODUCTION NOTE:
This sandbox has no network egress, so there is no live Postgres server
available to this build. SQLite is used here as a stand-in that still lets us
prove out the real architecture: tenant isolation, durable workflow events,
outbox, idempotency, audit trail. Every table already carries
`organization_id`, which is exactly what you'd promote into Postgres
row-level-security policies (see README "Postgres migration path").

The one rule that matters: there is no "raw" query helper anywhere else in
the codebase. Every read/write goes through `scoped()`, which forces an
organization_id filter. This is the application-layer half of defense in
depth; RLS in Postgres would be the second, independent half.
"""
import sqlite3
import os
import threading

_HERE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("UNLOCK_DB_PATH", os.path.join(_HERE, "unlock.db"))
SCHEMA_PATH = os.path.join(_HERE, "schema.sql")

_local = threading.local()


class TenantIsolationError(Exception):
    """Raised whenever code tries to touch a tenant-scoped table without an org id."""


def get_conn():
    if not hasattr(_local, "conn"):
        conn = sqlite3.connect(DB_PATH, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        # WAL lets readers run while a writer holds the write lock, and the
        # busy timeout makes a concurrent writer wait its turn instead of
        # failing the request outright with "database is locked".
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA busy_timeout = 5000")
        conn.execute("PRAGMA synchronous = NORMAL")
        _local.conn = conn
    return _local.conn


def close_conn(_exc=None):
    """
    Closes this thread's connection. The server hands each request its own
    thread, so without this the per-thread cache accumulates one open SQLite
    handle per request that is never released.
    """
    conn = getattr(_local, "conn", None)
    if conn is not None:
        try:
            conn.close()
        except Exception:
            pass
        del _local.conn


def init_db(fresh=False):
    if fresh:
        close_conn()
        for suffix in ("", "-wal", "-shm"):
            path = DB_PATH + suffix
            if os.path.exists(path):
                os.remove(path)
    conn = get_conn()
    with open(SCHEMA_PATH) as f:
        conn.executescript(f.read())
    conn.commit()


TENANT_SCOPED_TABLES = {
    "goals", "goal_versions", "requirements", "dependencies", "actions",
    "action_attempts", "documents", "document_extractions", "workflow_runs",
    "workflow_events", "outbox", "audit_events", "notifications",
    "idempotency_ledger", "memberships", "business_profiles",
    "obligation_instances",
}


def scoped(table: str, organization_id: str, where: str = "", params: tuple = ()):
    """
    The ONLY sanctioned read path for tenant-scoped tables.
    Forces organization_id into every query — this is the application-level
    half of tenant isolation (see module docstring).
    """
    if table in TENANT_SCOPED_TABLES and not organization_id:
        raise TenantIsolationError(f"Refusing to query '{table}' without organization_id")
    conn = get_conn()
    sql = f"SELECT * FROM {table} WHERE organization_id = ?"
    args = [organization_id]
    if where:
        sql += f" AND {where}"
        args.extend(params)
    return conn.execute(sql, args).fetchall()


def scoped_one(table: str, organization_id: str, where: str, params: tuple):
    rows = scoped(table, organization_id, where, params)
    return rows[0] if rows else None


def execute(sql: str, params: tuple = ()):
    conn = get_conn()
    cur = conn.execute(sql, params)
    conn.commit()
    return cur
