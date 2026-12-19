"""SQLite storage: health policies, medical claims, chat history and agent events.

SQLite keeps the project easy to run. For production, swap it for Amazon RDS / Aurora PostgreSQL
or DynamoDB; the functions below are the only place that talks to the database.
"""
import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone

from .config import settings

SCHEMA = """
CREATE TABLE IF NOT EXISTS policies (
    policy_number TEXT PRIMARY KEY, holder TEXT, type TEXT, sum_insured_inr INTEGER,
    deductible_inr INTEGER, copay_percent INTEGER, status TEXT, valid_until TEXT);
CREATE TABLE IF NOT EXISTS claims (
    id TEXT PRIMARY KEY, thread_id TEXT, policy_number TEXT, claim_type TEXT, hospital_name TEXT, amount_inr INTEGER,
    incident_date TEXT, description TEXT, status TEXT, decided_by TEXT, created_at TEXT, decided_at TEXT);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT, thread_id TEXT, role TEXT, content TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT, thread_id TEXT, kind TEXT, data TEXT, created_at TEXT);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@contextmanager
def connect():
    conn = sqlite3.connect(settings.db_path)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db() -> None:
    """Create tables and load demo data (safe to run many times)."""
    seed = json.loads(settings.seed_file.read_text(encoding="utf-8"))
    with connect() as c:
        c.executescript(SCHEMA)
        for p in seed["policies"]:
            c.execute("INSERT OR IGNORE INTO policies VALUES (?,?,?,?,?,?,?,?)",
                      (p["policy_number"], p["holder"], p["type"], p["sum_insured_inr"],
                       p["deductible_inr"], p["copay_percent"], p["status"], p["valid_until"]))
        for cl in seed["claims"]:
            c.execute("INSERT OR IGNORE INTO claims VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                      (cl["id"], None, cl["policy_number"], cl["claim_type"], cl["hospital_name"], cl["amount_inr"],
                       cl["incident_date"], cl["description"], cl["status"], None, now(), None))


# ---------- policies ----------
def get_policy(policy_number: str) -> dict | None:
    with connect() as c:
        row = c.execute("SELECT * FROM policies WHERE policy_number=?", (policy_number,)).fetchone()
    return dict(row) if row else None


def list_policies() -> list[dict]:
    with connect() as c:
        return [dict(r) for r in c.execute("SELECT * FROM policies ORDER BY policy_number")]


# ---------- claims ----------
def create_claim(thread_id: str, policy_number: str, claim_type: str, hospital_name: str, amount_inr: int,
                 incident_date: str, description: str, status: str) -> dict:
    claim_id = f"CLM-{uuid.uuid4().hex[:6].upper()}"
    with connect() as c:
        c.execute("INSERT INTO claims VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                  (claim_id, thread_id, policy_number, claim_type, hospital_name, amount_inr, incident_date,
                   description, status, None, now(), None))
    return get_claim(claim_id)


def get_claim(claim_id: str) -> dict | None:
    with connect() as c:
        row = c.execute("SELECT * FROM claims WHERE id=?", (claim_id,)).fetchone()
    return dict(row) if row else None


def list_claims(policy_number: str | None = None, status: str | None = None) -> list[dict]:
    query, args = "SELECT * FROM claims WHERE 1=1", []
    if policy_number:
        query, args = query + " AND policy_number=?", args + [policy_number]
    if status:
        query, args = query + " AND status=?", args + [status]
    with connect() as c:
        return [dict(r) for r in c.execute(query + " ORDER BY created_at DESC", args)]


def decide_claim(claim_id: str, approved: bool, reviewer: str) -> dict | None:
    """Adjuster decision on a claim in review, applied exactly once."""
    with connect() as c:
        row = c.execute("SELECT status FROM claims WHERE id=?", (claim_id,)).fetchone()
        if row is None:
            return None
        if row["status"] == "pending_review":
            c.execute("UPDATE claims SET status=?, decided_by=?, decided_at=? WHERE id=?",
                      ("approved" if approved else "rejected", reviewer, now(), claim_id))
    return get_claim(claim_id)


# ---------- chat history and events ----------
def add_message(thread_id: str, role: str, content: str) -> None:
    with connect() as c:
        c.execute("INSERT INTO messages (thread_id, role, content, created_at) VALUES (?,?,?,?)",
                  (thread_id, role, content, now()))


def recent_messages(thread_id: str, limit: int) -> list[dict]:
    with connect() as c:
        rows = c.execute("SELECT role, content FROM messages WHERE thread_id=? "
                         "ORDER BY id DESC LIMIT ?", (thread_id, limit)).fetchall()
    return [dict(r) for r in reversed(rows)]


def log_event(thread_id: str, kind: str, data: dict) -> None:
    with connect() as c:
        c.execute("INSERT INTO events (thread_id, kind, data, created_at) VALUES (?,?,?,?)",
                  (thread_id, kind, json.dumps(data, default=str), now()))


def list_events(thread_id: str) -> list[dict]:
    with connect() as c:
        rows = c.execute("SELECT kind, data, created_at FROM events WHERE thread_id=? ORDER BY id",
                         (thread_id,))
        return [{"kind": r["kind"], "data": json.loads(r["data"]), "at": r["created_at"]} for r in rows]
