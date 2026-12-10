"""SQLite society database. It is created from the seed file and only read or changed through tools.py."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

SCHEMA = """
CREATE TABLE flats (
    flat_id TEXT PRIMARY KEY, tower TEXT NOT NULL, bhk INTEGER NOT NULL, monthly_maintenance_inr INTEGER NOT NULL);
CREATE TABLE residents (
    resident_id TEXT PRIMARY KEY, name TEXT NOT NULL, flat_id TEXT NOT NULL UNIQUE REFERENCES flats(flat_id),
    type TEXT NOT NULL, email TEXT NOT NULL);
CREATE TABLE amenities (
    amenity_id TEXT PRIMARY KEY, name TEXT NOT NULL, capacity_people INTEGER, paid INTEGER NOT NULL,
    fee_inr INTEGER NOT NULL, fee_unit TEXT, booking_window_days INTEGER NOT NULL, cancel_cutoff_hours INTEGER NOT NULL,
    monthly_cap_per_flat INTEGER);
CREATE TABLE amenity_slots (
    amenity_id TEXT NOT NULL REFERENCES amenities(amenity_id), code TEXT NOT NULL, start TEXT NOT NULL,
    end TEXT NOT NULL, PRIMARY KEY (amenity_id, code));
CREATE TABLE bills (
    bill_id TEXT PRIMARY KEY, flat_id TEXT NOT NULL REFERENCES flats(flat_id), period TEXT NOT NULL,
    amount_inr INTEGER NOT NULL, issued_on TEXT NOT NULL, due_date TEXT NOT NULL, status TEXT NOT NULL, paid_on TEXT);
CREATE TABLE bookings (
    booking_id TEXT PRIMARY KEY, resident_id TEXT NOT NULL REFERENCES residents(resident_id),
    flat_id TEXT NOT NULL REFERENCES flats(flat_id), amenity TEXT NOT NULL REFERENCES amenities(amenity_id),
    date TEXT NOT NULL, slot TEXT NOT NULL, status TEXT NOT NULL, fee_inr INTEGER NOT NULL, created_at TEXT NOT NULL,
    cancelled_at TEXT);
CREATE UNIQUE INDEX one_live_booking_per_slot ON bookings(amenity, date, slot) WHERE status <> 'CANCELLED';
CREATE TABLE complaints (
    complaint_id TEXT PRIMARY KEY, resident_id TEXT NOT NULL REFERENCES residents(resident_id),
    flat_id TEXT NOT NULL REFERENCES flats(flat_id), category TEXT NOT NULL, location TEXT, description TEXT NOT NULL,
    status TEXT NOT NULL, created_at TEXT NOT NULL, sla_hours INTEGER NOT NULL, visit_by TEXT, assigned_to TEXT,
    updates_json TEXT NOT NULL DEFAULT '[]', next_visit TEXT, resolved_at TEXT, resolution_note TEXT);
CREATE TABLE idempotency (
    key TEXT PRIMARY KEY, tool TEXT NOT NULL, resident_id TEXT NOT NULL, args_json TEXT NOT NULL,
    result_json TEXT NOT NULL, created_at TEXT NOT NULL);
"""


def connect(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def create_database(db_path: Path, seed_path: Path, rules: dict) -> None:
    """(Re)build the society database from the synthetic seed file."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        db_path.unlink()
    seed = json.loads(Path(seed_path).read_text(encoding="utf-8"))
    sla = rules["complaint_sla_hours"]
    conn = connect(db_path)
    with conn:
        conn.executescript(SCHEMA)
        conn.executemany("INSERT INTO flats VALUES (:flat_id, :tower, :bhk, :monthly_maintenance_inr)", seed["flats"])
        conn.executemany("INSERT INTO residents VALUES (:resident_id, :name, :flat_id, :type, :email)",
                         seed["residents"])
        for a in seed["amenities"]:
            conn.execute("INSERT INTO amenities VALUES (?,?,?,?,?,?,?,?,?)",
                         (a["amenity_id"], a["name"], a["capacity_people"], int(a["paid"]), a["fee_inr"],
                          a["fee_unit"], a["booking_window_days"], a["cancel_cutoff_hours"],
                          a["monthly_cap_per_flat"]))
            conn.executemany("INSERT INTO amenity_slots VALUES (?,?,?,?)",
                             [(a["amenity_id"], s["code"], s["start"], s["end"]) for s in a["slots"]])
        conn.executemany("INSERT INTO bills VALUES (:bill_id, :flat_id, :period, :amount_inr, :issued_on, :due_date,"
                         " :status, :paid_on)", seed["bills"])
        for b in seed["bookings"]:
            conn.execute("INSERT INTO bookings VALUES (?,?,?,?,?,?,?,?,?,NULL)",
                         (b["booking_id"], b["resident_id"], b["flat_id"], b["amenity"], b["date"], b["slot"],
                          b["status"], b["fee_inr"], b["created_at"]))
        for c in seed["complaints"]:
            hours = c.get("sla_hours") or sla[c["category"]]
            visit_by = (datetime.fromisoformat(c["created_at"]) + timedelta(hours=hours)).isoformat(timespec="minutes")
            conn.execute("INSERT INTO complaints VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                         (c["complaint_id"], c["resident_id"], c["flat_id"], c["category"], c["location"],
                          c["description"], c["status"], c["created_at"], hours, visit_by, c.get("assigned_to"),
                          json.dumps(c.get("updates", [])), c.get("next_visit"), c.get("resolved_at"),
                          c.get("resolution_note")))
    conn.close()


def next_id(conn: sqlite3.Connection, table: str, column: str, prefix: str, width: int = 4) -> str:
    rows = conn.execute(f"SELECT {column} FROM {table} WHERE {column} LIKE ?", (f"{prefix}%",)).fetchall()
    numbers = [int(r[0][len(prefix):]) for r in rows if r[0][len(prefix):].isdigit()]
    return f"{prefix}{(max(numbers) + 1 if numbers else 1):0{width}d}"
