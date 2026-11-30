"""
storage.py
SQLite persistence for the Civic Grievance & Authority Dispatch Portal.

Exports:
  init_db, save_ticket, get_ticket, list_tickets, get_stats,
  dispatch_ticket, resolve_ticket, clear_tickets

Note: if an older complaints.db with a different `tickets` schema exists, it is
automatically renamed to tickets_legacy_<timestamp> and a fresh table is made.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone

from prompts import CATEGORIES, URGENCY_LEVELS, VALIDITY_STATUSES

__all__ = [
    "init_db",
    "save_ticket",
    "get_ticket",
    "list_tickets",
    "get_stats",
    "dispatch_ticket",
    "resolve_ticket",
    "clear_tickets",
    "STATUSES",
]

DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "complaints.db")

STATUSES = ["Pending", "In Progress", "Solved"]

_SCHEMA = """
CREATE TABLE IF NOT EXISTS tickets (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at         TEXT NOT NULL,
    citizen_name       TEXT NOT NULL,
    citizen_contact    TEXT NOT NULL,
    location           TEXT NOT NULL,
    complaint_text     TEXT NOT NULL,
    media_filename     TEXT NOT NULL DEFAULT '',
    media_type         TEXT NOT NULL DEFAULT 'none',
    validity_status    TEXT NOT NULL,
    evidence_note      TEXT NOT NULL,
    category           TEXT NOT NULL,
    urgency            TEXT NOT NULL,
    authority_name     TEXT NOT NULL,
    authority_email    TEXT NOT NULL,
    summary            TEXT NOT NULL,
    formal_notice      TEXT NOT NULL,
    action_steps_json  TEXT NOT NULL,
    confidence_reason  TEXT NOT NULL,
    mode               TEXT NOT NULL,
    status             TEXT NOT NULL DEFAULT 'Pending',
    resolution_note    TEXT NOT NULL DEFAULT '',
    resolved_at        TEXT
);
"""

_REQUIRED_COLUMNS = {
    "id", "created_at", "citizen_name", "citizen_contact", "location",
    "complaint_text", "media_filename", "media_type", "validity_status",
    "evidence_note", "category", "urgency", "authority_name",
    "authority_email", "summary", "formal_notice", "action_steps_json",
    "confidence_reason", "mode", "status", "resolution_note", "resolved_at",
}

_INIT_LOCK = threading.Lock()
_init_done = False


@contextmanager
def _db():
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _coerce(value, allowed: list[str], default: str) -> str:
    if isinstance(value, str):
        wanted = value.strip().lower()
        for item in allowed:
            if item.lower() == wanted:
                return item
    return default


def _row_to_dict(row: sqlite3.Row) -> dict:
    try:
        steps = json.loads(row["action_steps_json"])
        if not isinstance(steps, list):
            steps = []
    except (TypeError, ValueError):
        steps = []
    return {
        "id": row["id"],
        "created_at": row["created_at"],
        "citizen_name": row["citizen_name"],
        "citizen_contact": row["citizen_contact"],
        "location": row["location"],
        "complaint_text": row["complaint_text"],
        "media_filename": row["media_filename"],
        "media_type": row["media_type"],
        "validity_status": row["validity_status"],
        "evidence_note": row["evidence_note"],
        "category": row["category"],
        "urgency": row["urgency"],
        "authority_name": row["authority_name"],
        "authority_email": row["authority_email"],
        "summary": row["summary"],
        "formal_notice": row["formal_notice"],
        "action_steps": steps,
        "confidence_reason": row["confidence_reason"],
        "mode": row["mode"],
        "status": row["status"],
        "resolution_note": row["resolution_note"],
        "resolved_at": row["resolved_at"],
    }


# --------------------------------------------------------------------------
# Setup
# --------------------------------------------------------------------------
def init_db() -> None:
    """Create the tickets table (migrating an incompatible legacy one)."""
    global _init_done
    with _INIT_LOCK:
        with _db() as conn:
            existing = {r["name"] for r in conn.execute("PRAGMA table_info(tickets)")}
            if existing and not _REQUIRED_COLUMNS.issubset(existing):
                legacy = "tickets_legacy_" + datetime.now().strftime("%Y%m%d%H%M%S")
                conn.execute(f"ALTER TABLE tickets RENAME TO {legacy}")
            conn.execute(_SCHEMA)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_tickets_status ON tickets(status)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_tickets_urgency ON tickets(urgency)")
        _init_done = True


def _ensure_db() -> None:
    if not _init_done:
        init_db()


# --------------------------------------------------------------------------
# Create / read
# --------------------------------------------------------------------------
def save_ticket(citizen_name: str, citizen_contact: str, location: str,
                complaint_text: str, media_filename: str, media_type: str,
                triage: dict, mode: str) -> dict:
    """Insert a ticket (status Pending) and return it as a dict."""
    _ensure_db()
    media_type = media_type if media_type in ("image", "video") else "none"
    if media_type == "none":
        media_filename = ""
    steps = triage.get("action_steps", [])
    if not isinstance(steps, list):
        steps = []

    with _db() as conn:
        cur = conn.execute(
            """
            INSERT INTO tickets (
                created_at, citizen_name, citizen_contact, location,
                complaint_text, media_filename, media_type, validity_status,
                evidence_note, category, urgency, authority_name,
                authority_email, summary, formal_notice, action_steps_json,
                confidence_reason, mode, status, resolution_note, resolved_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                      'Pending', '', NULL)
            """,
            (
                _now(),
                str(citizen_name),
                str(citizen_contact),
                str(location),
                str(complaint_text),
                str(media_filename or ""),
                media_type,
                _coerce(triage.get("validity_status"), VALIDITY_STATUSES, "Needs Manual Review"),
                str(triage.get("evidence_note", "")),
                _coerce(triage.get("category"), CATEGORIES, "Other"),
                _coerce(triage.get("urgency"), URGENCY_LEVELS, "Medium"),
                str(triage.get("authority_name", "")),
                str(triage.get("authority_email", "")),
                str(triage.get("summary", "")),
                str(triage.get("formal_notice", "")),
                json.dumps(steps, ensure_ascii=False),
                str(triage.get("confidence_reason", "")),
                str(mode),
            ),
        )
        row = conn.execute("SELECT * FROM tickets WHERE id = ?", (cur.lastrowid,)).fetchone()
    return _row_to_dict(row)


def get_ticket(ticket_id: int) -> dict | None:
    _ensure_db()
    with _db() as conn:
        row = conn.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
    return _row_to_dict(row) if row else None


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def list_tickets(urgency: str | None = None, status: str | None = None,
                 category: str | None = None, search: str | None = None) -> list[dict]:
    """Newest-first. Empty / 'All' filters are ignored; filters are
    case-insensitive. `search` matches text fields and (if numeric) the id."""
    _ensure_db()
    clauses: list[str] = []
    params: list = []

    for column, value in (("urgency", urgency), ("status", status), ("category", category)):
        if value and value.strip() and value.strip().lower() != "all":
            clauses.append(f"LOWER({column}) = ?")
            params.append(value.strip().lower())

    if search and search.strip():
        term = search.strip()
        like = f"%{_escape_like(term)}%"
        fields = ["complaint_text", "summary", "location", "citizen_name",
                  "authority_name", "category", "formal_notice"]
        parts = [f"{f} LIKE ? ESCAPE '\\'" for f in fields]
        params.extend([like] * len(fields))
        digits = term.lstrip("#")
        if digits.isdigit():
            parts.append("id = ?")
            params.append(int(digits))
        clauses.append("(" + " OR ".join(parts) + ")")

    query = "SELECT * FROM tickets"
    if clauses:
        query += " WHERE " + " AND ".join(clauses)
    query += " ORDER BY id DESC"

    with _db() as conn:
        rows = conn.execute(query, params).fetchall()
    return [_row_to_dict(r) for r in rows]


def get_stats() -> dict:
    """Global dashboard counters (not affected by list filters)."""
    _ensure_db()

    def grouped(conn, column: str, keys: list[str]) -> dict:
        counts = {k: 0 for k in keys}
        for row in conn.execute(f"SELECT {column} AS k, COUNT(*) AS c FROM tickets GROUP BY {column}"):
            counts[row["k"]] = row["c"]
        return counts

    with _db() as conn:
        total = conn.execute("SELECT COUNT(*) FROM tickets").fetchone()[0]
        by_status = grouped(conn, "status", STATUSES)
        by_urgency = grouped(conn, "urgency", URGENCY_LEVELS)
        by_category = grouped(conn, "category", CATEGORIES)
        by_validity = grouped(conn, "validity_status", VALIDITY_STATUSES)
        critical_open = conn.execute(
            "SELECT COUNT(*) FROM tickets WHERE urgency = 'Critical' AND status != 'Solved'"
        ).fetchone()[0]

    solved = by_status.get("Solved", 0)
    return {
        "total": total,
        "pending": by_status.get("Pending", 0),
        "in_progress": by_status.get("In Progress", 0),
        "solved": solved,
        "critical_open": critical_open,
        "resolution_rate": round(solved * 100.0 / total, 1) if total else 0.0,
        "by_status": by_status,
        "by_urgency": by_urgency,
        "by_category": by_category,
        "by_validity": by_validity,
    }


# --------------------------------------------------------------------------
# Workflow
# --------------------------------------------------------------------------
def dispatch_ticket(ticket_id: int) -> dict | None:
    """Pending -> In Progress. Returns None if not found; raises ValueError if
    the ticket is already Solved. Re-dispatching an In Progress ticket is a no-op."""
    _ensure_db()
    with _db() as conn:
        row = conn.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
        if row is None:
            return None
        if row["status"] == "Solved":
            raise ValueError("Ticket is already solved.")
        if row["status"] == "Pending":
            conn.execute("UPDATE tickets SET status = 'In Progress' WHERE id = ?", (ticket_id,))
            row = conn.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
        return _row_to_dict(row)


def resolve_ticket(ticket_id: int, resolution_note: str) -> dict | None:
    """-> Solved with note and timestamp. None if not found; ValueError if
    already Solved."""
    _ensure_db()
    note = (resolution_note or "").strip() or "Resolved by the concerned authority."
    with _db() as conn:
        row = conn.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
        if row is None:
            return None
        if row["status"] == "Solved":
            raise ValueError("Ticket is already solved.")
        conn.execute(
            "UPDATE tickets SET status = 'Solved', resolution_note = ?, resolved_at = ? WHERE id = ?",
            (note, _now(), ticket_id),
        )
        row = conn.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
        return _row_to_dict(row)


def clear_tickets() -> None:
    """Delete all tickets and reset the id counter."""
    _ensure_db()
    with _db() as conn:
        conn.execute("DELETE FROM tickets")
        try:
            conn.execute("DELETE FROM sqlite_sequence WHERE name = 'tickets'")
        except sqlite3.OperationalError:
            pass


if __name__ == "__main__":
    # Self-test on a temporary database (does NOT touch complaints.db).
    import tempfile

    DB_PATH = os.path.join(tempfile.mkdtemp(), "test.db")
    init_db()
    t = save_ticket(
        "Asha", "9876543210", "Sector 12", "Garbage not collected", "", "none",
        {
            "validity_status": "Valid", "evidence_note": "No media.",
            "category": "Sanitation", "urgency": "Medium",
            "authority_name": "Municipal Sanitation Department",
            "authority_email": "sanitation.grievance@civicgov.in",
            "summary": "Garbage uncollected.", "formal_notice": "a\nb\nc",
            "action_steps": ["one", "two"], "confidence_reason": "test",
        },
        "fallback",
    )
    print("Saved:", t["id"], t["status"])
    print("Search 'garbage':", len(list_tickets(search="garbage")))
    print("Dispatch:", dispatch_ticket(t["id"])["status"])
    print("Resolve:", resolve_ticket(t["id"], "Cleared the lane.")["status"])
    print("Stats:", get_stats()["by_status"])
    clear_tickets()
    print("After clear:", len(list_tickets()))