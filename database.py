"""SQLite storage layer for the Smart Cow Health Monitoring System.

Everything is stored in a single SQLite file next to the code (``cow_health.db``
by default, override with the ``COW_DB_PATH`` environment variable).

Timestamps are stored as UTC ISO-8601 strings ("YYYY-MM-DDTHH:MM:SSZ") so they
sort correctly as plain text and can be parsed directly by the browser
(``new Date(timestamp)``).
"""
from __future__ import annotations

import os
import random
import secrets
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("COW_DB_PATH") or os.path.join(BASE_DIR, "cow_health.db")

TS_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
VALID_STATUSES = ("Healthy", "Watch", "At Risk", "Critical", "No Data")
VALID_SEVERITIES = ("info", "warning", "critical")
SEVERITY_RANK = {"info": 1, "warning": 2, "critical": 3}

# A device is "offline" when it has not delivered data for this many seconds.
DEVICE_OFFLINE_AFTER_S = 120

# Columns that insert_reading() accepts (everything else is ignored).
READING_COLUMNS = (
    "body_temp_c", "heart_rate_bpm", "respiration_rate", "rumination_min_per_hr",
    "activity_steps_per_hr", "lying_time_hr", "milk_yield_l", "ambient_temp_c",
    "humidity_pct", "device_id", "source", "accel_magnitude_g", "accel_variance",
    "activity_level", "hr_signal_quality", "hr_valid",
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS cows (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    tag_number        TEXT NOT NULL UNIQUE,
    name              TEXT NOT NULL,
    breed             TEXT NOT NULL,
    age_years         REAL NOT NULL,
    weight_kg         REAL NOT NULL,
    pen               TEXT NOT NULL,
    status            TEXT NOT NULL DEFAULT 'No Data',
    health_score      REAL,
    status_updated_at TEXT,
    created_at        TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sensor_readings (
    id                     INTEGER PRIMARY KEY AUTOINCREMENT,
    cow_id                 INTEGER NOT NULL REFERENCES cows(id) ON DELETE CASCADE,
    timestamp              TEXT NOT NULL,
    body_temp_c            REAL,
    heart_rate_bpm         REAL,
    respiration_rate       REAL,
    rumination_min_per_hr  REAL,
    activity_steps_per_hr  REAL,
    lying_time_hr          REAL,
    milk_yield_l           REAL,
    ambient_temp_c         REAL,
    humidity_pct           REAL,
    -- Extension columns used by the ESP32 ingest pipeline and the simulator.
    device_id              TEXT,
    source                 TEXT NOT NULL DEFAULT 'simulator',
    accel_magnitude_g      REAL,
    accel_variance         REAL,
    activity_level         TEXT,
    hr_signal_quality      REAL,
    hr_valid               INTEGER NOT NULL DEFAULT 1
);

CREATE INDEX IF NOT EXISTS idx_readings_cow_ts
    ON sensor_readings (cow_id, timestamp);

CREATE TABLE IF NOT EXISTS alerts (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    cow_id    INTEGER NOT NULL REFERENCES cows(id) ON DELETE CASCADE,
    timestamp TEXT NOT NULL,
    severity  TEXT NOT NULL CHECK (severity IN ('info', 'warning', 'critical')),
    type      TEXT NOT NULL,
    message   TEXT NOT NULL,
    resolved  INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_alerts_cow_open
    ON alerts (cow_id, resolved, type);

CREATE TABLE IF NOT EXISTS devices (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id   TEXT NOT NULL UNIQUE,
    cow_id      INTEGER UNIQUE REFERENCES cows(id) ON DELETE SET NULL,
    api_key     TEXT NOT NULL UNIQUE,
    last_seen   TEXT,
    battery_pct REAL,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


# --------------------------------------------------------------------------
# Time helpers
# --------------------------------------------------------------------------
def utcnow() -> datetime:
    """Current time as a timezone-aware UTC datetime."""
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    """Format a datetime as the canonical UTC timestamp string."""
    return dt.astimezone(timezone.utc).strftime(TS_FORMAT)


def parse_iso(value: str) -> datetime:
    """Parse a canonical UTC timestamp string back into a datetime."""
    return datetime.strptime(value, TS_FORMAT).replace(tzinfo=timezone.utc)


# --------------------------------------------------------------------------
# Connection handling
# --------------------------------------------------------------------------
@contextmanager
def get_conn():
    """Yield a short-lived connection; commit on success, roll back on error."""
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_schema() -> None:
    """Create all tables/indexes. Enables WAL so readers never block writers."""
    with get_conn() as conn:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.executescript(SCHEMA)


def ensure_database() -> None:
    """Create the schema and seed 12 cows + 24h history on first run."""
    init_schema()
    with get_conn() as conn:
        count = conn.execute("SELECT COUNT(*) FROM cows").fetchone()[0]
    if count == 0:
        # Imported lazily to avoid a circular import (simulator -> database).
        from simulator import generate_history

        seed_cows()
        generate_history()


# --------------------------------------------------------------------------
# Seeding
# --------------------------------------------------------------------------
# (tag_number, name, breed, age_years, weight_kg, pen)
SEED_COWS = [
    ("IN-001", "Gauri", "Gir", 5.5, 410, "Pen A"),
    ("IN-002", "Lakshmi", "Sahiwal", 4.5, 380, "Pen A"),
    ("IN-003", "Nandini", "Gir", 6.0, 430, "Pen A"),
    ("IN-004", "Ganga", "Sahiwal", 5.0, 395, "Pen B"),
    ("IN-005", "Kamdhenu", "Tharparkar", 6.5, 420, "Pen B"),
    ("IN-006", "Bella", "Holstein Friesian", 4.0, 590, "Pen B"),
    ("IN-007", "Daisy", "Jersey", 3.5, 390, "Pen C"),
    ("IN-008", "Rosie", "Jersey", 5.5, 410, "Pen C"),
    ("IN-009", "Shyama", "Rathi", 5.0, 385, "Pen C"),
    ("IN-010", "Kesar", "Kankrej", 7.0, 470, "Pen D"),
    ("IN-011", "Moti", "Red Sindhi", 4.5, 370, "Pen D"),
    ("IN-012", "Surabhi", "Holstein Friesian", 6.0, 620, "Pen D"),
]


def seed_cows() -> None:
    """Insert the 12 demo cows (no readings yet)."""
    rng = random.Random(7)
    now = utcnow()
    with get_conn() as conn:
        for tag, name, breed, age, weight, pen in SEED_COWS:
            created = now - timedelta(days=rng.randint(90, 700), hours=rng.randint(0, 23))
            conn.execute(
                """INSERT INTO cows (tag_number, name, breed, age_years, weight_kg, pen,
                                     status, health_score, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, 'No Data', NULL, ?)""",
                (tag, name, breed, age, weight, pen, iso(created)),
            )


# --------------------------------------------------------------------------
# Cow queries
# --------------------------------------------------------------------------
COW_WITH_LATEST_SQL = """
SELECT c.*,
       r.timestamp             AS reading_ts,
       r.body_temp_c           AS body_temp_c,
       r.heart_rate_bpm        AS heart_rate_bpm,
       r.respiration_rate      AS respiration_rate,
       r.rumination_min_per_hr AS rumination_min_per_hr,
       r.activity_steps_per_hr AS activity_steps_per_hr,
       r.lying_time_hr         AS lying_time_hr,
       r.milk_yield_l          AS milk_yield_l,
       r.ambient_temp_c        AS ambient_temp_c,
       r.humidity_pct          AS humidity_pct,
       r.activity_level        AS activity_level,
       r.accel_variance        AS accel_variance,
       r.hr_signal_quality     AS hr_signal_quality,
       r.hr_valid              AS hr_valid,
       r.source                AS reading_source
FROM cows c
LEFT JOIN sensor_readings r ON r.id = (
    SELECT id FROM sensor_readings
    WHERE cow_id = c.id
    ORDER BY timestamp DESC, id DESC
    LIMIT 1
)
"""


def list_cows() -> list[dict]:
    """All cows joined with their latest sensor reading (may be all-NULL)."""
    with get_conn() as conn:
        rows = conn.execute(COW_WITH_LATEST_SQL + " ORDER BY c.tag_number").fetchall()
    return [dict(r) for r in rows]


def get_cow(cow_id: int) -> dict | None:
    """One cow with its latest reading, or None when the id does not exist."""
    with get_conn() as conn:
        row = conn.execute(COW_WITH_LATEST_SQL + " WHERE c.id = ?", (cow_id,)).fetchone()
    return dict(row) if row else None


def get_cow_by_tag(conn: sqlite3.Connection, tag_number: str) -> dict | None:
    row = conn.execute("SELECT * FROM cows WHERE tag_number = ?", (tag_number,)).fetchone()
    return dict(row) if row else None


def create_cow(data: dict) -> dict:
    """Insert a cow from already-validated data and return the stored row."""
    now = iso(utcnow())
    with get_conn() as conn:
        cur = conn.execute(
            """INSERT INTO cows (tag_number, name, breed, age_years, weight_kg, pen,
                                 status, health_score, created_at)
               VALUES (?, ?, ?, ?, ?, ?, 'No Data', NULL, ?)""",
            (data["tag_number"], data["name"], data["breed"], data["age_years"],
             data["weight_kg"], data["pen"], now),
        )
        cow_id = cur.lastrowid
    return get_cow(cow_id)


def update_cow_status(cow_id: int, status: str, score: float | None, when: str) -> None:
    """Cache the health engine result on the cow row for fast listing."""
    with get_conn() as conn:
        conn.execute(
            "UPDATE cows SET status = ?, health_score = ?, status_updated_at = ? WHERE id = ?",
            (status, score, when, cow_id),
        )


# --------------------------------------------------------------------------
# Sensor reading queries
# --------------------------------------------------------------------------
def insert_reading(conn: sqlite3.Connection, cow_id: int, timestamp: str, data: dict) -> int:
    """Insert one reading. Unknown keys are ignored, missing keys become NULL."""
    cols = ["cow_id", "timestamp"]
    vals = [cow_id, timestamp]
    for col in READING_COLUMNS:
        if col in data:
            cols.append(col)
            vals.append(data[col])
    placeholders = ", ".join("?" for _ in cols)
    cur = conn.execute(
        f"INSERT INTO sensor_readings ({', '.join(cols)}) VALUES ({placeholders})", vals
    )
    return cur.lastrowid


def get_readings(cow_id: int, hours: int = 24, start: str | None = None,
                 end: str | None = None) -> list[dict]:
    """Readings for a cow in ascending time order, optionally bounded."""
    clauses = ["cow_id = ?"]
    params: list = [cow_id]
    if start is None and end is None:
        start = iso(utcnow() - timedelta(hours=hours))
    if start:
        clauses.append("timestamp >= ?")
        params.append(start)
    if end:
        clauses.append("timestamp <= ?")
        params.append(end)
    sql = (
        "SELECT * FROM sensor_readings WHERE " + " AND ".join(clauses)
        + " ORDER BY timestamp ASC, id ASC"
    )
    with get_conn() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [dict(r) for r in rows]


def get_recent_readings(conn: sqlite3.Connection, cow_id: int, before_ts: str,
                        since_ts: str, limit: int = 12) -> list[dict]:
    """Most recent readings for a cow in the window (since_ts, before_ts], newest first."""
    rows = conn.execute(
        """SELECT * FROM sensor_readings
           WHERE cow_id = ? AND timestamp > ? AND timestamp <= ?
           ORDER BY timestamp DESC, id DESC LIMIT ?""",
        (cow_id, since_ts, before_ts, limit),
    ).fetchall()
    return [dict(r) for r in rows]


def median(values: list[float]) -> float | None:
    """Plain median helper (kept dependency-free)."""
    if not values:
        return None
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) / 2.0


def baseline_value(conn: sqlite3.Connection, cow_id: int, column: str, at_ts: str,
                   lookback_hours: int = 48, exclude_recent_min: int = 30,
                   max_rows: int = 600) -> float | None:
    """Robust 'normal' value for a metric: median of older readings.

    Readings from the last ``exclude_recent_min`` minutes are ignored so an
    ongoing illness episode does not contaminate the cow's own baseline.
    """
    at = parse_iso(at_ts)
    lo = iso(at - timedelta(hours=lookback_hours))
    hi = iso(at - timedelta(minutes=exclude_recent_min))
    if column not in READING_COLUMNS:  # guard against SQL injection via column name
        raise ValueError(f"Unknown metric column: {column}")
    rows = conn.execute(
        f"""SELECT {column} AS v FROM sensor_readings
            WHERE cow_id = ? AND {column} IS NOT NULL AND timestamp > ? AND timestamp <= ?
            ORDER BY timestamp DESC, id DESC LIMIT ?""",
        (cow_id, lo, hi, max_rows),
    ).fetchall()
    return median([float(r["v"]) for r in rows])


def count_readings_for_device(conn: sqlite3.Connection, device_id: str) -> int:
    row = conn.execute(
        "SELECT COUNT(*) FROM sensor_readings WHERE device_id = ? AND source = 'ingest'",
        (device_id,),
    ).fetchone()
    return int(row[0])


# --------------------------------------------------------------------------
# Alert queries
# --------------------------------------------------------------------------
def upsert_alert(conn: sqlite3.Connection, cow_id: int, ts: str, severity: str,
                 alert_type: str, message: str) -> int | None:
    """Create an alert unless an unresolved one of the same type already exists.

    Returns the new/escalated alert id, or None when the alert was a duplicate.
    If the same issue is already open with a *lower* severity, the open alert is
    escalated in place instead of creating a second row.
    """
    existing = conn.execute(
        "SELECT id, severity FROM alerts WHERE cow_id = ? AND type = ? AND resolved = 0",
        (cow_id, alert_type),
    ).fetchone()
    if existing:
        if SEVERITY_RANK[severity] > SEVERITY_RANK[existing["severity"]]:
            conn.execute(
                "UPDATE alerts SET severity = ?, message = ?, timestamp = ? WHERE id = ?",
                (severity, message, ts, existing["id"]),
            )
            return existing["id"]
        return None
    cur = conn.execute(
        """INSERT INTO alerts (cow_id, timestamp, severity, type, message, resolved)
           VALUES (?, ?, ?, ?, ?, 0)""",
        (cow_id, ts, severity, alert_type, message),
    )
    return cur.lastrowid


def list_alerts(severity: str | None = None, resolved: bool | None = None,
                cow_id: int | None = None, limit: int = 100) -> list[dict]:
    """List alerts newest first with cow name/tag joined in."""
    clauses, params = [], []
    if severity:
        clauses.append("a.severity = ?")
        params.append(severity)
    if resolved is not None:
        clauses.append("a.resolved = ?")
        params.append(1 if resolved else 0)
    if cow_id is not None:
        clauses.append("a.cow_id = ?")
        params.append(cow_id)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    params.append(limit)
    with get_conn() as conn:
        rows = conn.execute(
            f"""SELECT a.*, c.tag_number, c.name AS cow_name
                FROM alerts a JOIN cows c ON c.id = a.cow_id
                {where}
                ORDER BY a.resolved ASC,
                         CASE a.severity WHEN 'critical' THEN 0 WHEN 'warning' THEN 1 ELSE 2 END,
                         a.timestamp DESC, a.id DESC
                LIMIT ?""",
            params,
        ).fetchall()
    return [dict(r) for r in rows]


def get_alert(alert_id: int) -> dict | None:
    with get_conn() as conn:
        row = conn.execute(
            """SELECT a.*, c.tag_number, c.name AS cow_name
               FROM alerts a JOIN cows c ON c.id = a.cow_id WHERE a.id = ?""",
            (alert_id,),
        ).fetchone()
    return dict(row) if row else None


def resolve_alert(alert_id: int) -> dict | None:
    """Mark an alert resolved. Returns the alert row, or None if it doesn't exist."""
    with get_conn() as conn:
        row = conn.execute("SELECT id FROM alerts WHERE id = ?", (alert_id,)).fetchone()
        if not row:
            return None
        conn.execute("UPDATE alerts SET resolved = 1 WHERE id = ?", (alert_id,))
    return get_alert(alert_id)


# --------------------------------------------------------------------------
# Device queries
# --------------------------------------------------------------------------
def list_devices() -> list[dict]:
    """All devices with the assigned cow's tag/name and an online flag."""
    cutoff = iso(utcnow() - timedelta(seconds=DEVICE_OFFLINE_AFTER_S))
    with get_conn() as conn:
        rows = conn.execute(
            """SELECT d.*, c.tag_number, c.name AS cow_name,
                      CASE WHEN d.last_seen IS NOT NULL AND d.last_seen >= ? THEN 1 ELSE 0 END
                      AS online
               FROM devices d LEFT JOIN cows c ON c.id = d.cow_id
               ORDER BY d.device_id""",
            (cutoff,),
        ).fetchall()
    devices = []
    for r in rows:
        d = dict(r)
        d["online"] = bool(d["online"])
        devices.append(d)
    return devices


def get_device(device_pk: int) -> dict | None:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM devices WHERE id = ?", (device_pk,)).fetchone()
    return dict(row) if row else None


def get_device_by_device_id(conn: sqlite3.Connection, device_id: str) -> dict | None:
    row = conn.execute("SELECT * FROM devices WHERE device_id = ?", (device_id,)).fetchone()
    return dict(row) if row else None


def new_api_key() -> str:
    """Generate a random device API key (URL-safe hex token)."""
    return "cow_" + secrets.token_hex(16)


def create_device(device_id: str, cow_id: int | None = None) -> dict:
    """Register a device with a freshly generated API key."""
    key = new_api_key()
    with get_conn() as conn:
        cur = conn.execute(
            """INSERT INTO devices (device_id, cow_id, api_key, created_at)
               VALUES (?, ?, ?, ?)""",
            (device_id, cow_id, key, iso(utcnow())),
        )
        pk = cur.lastrowid
    return get_device(pk)


def assign_device(device_pk: int, cow_id: int | None) -> dict | None:
    """Map a device to a cow (or unassign with None). One device per cow."""
    with get_conn() as conn:
        if not conn.execute("SELECT 1 FROM devices WHERE id = ?", (device_pk,)).fetchone():
            return None
        if cow_id is not None:
            # A cow can only be bound to one device: release any previous device.
            conn.execute(
                "UPDATE devices SET cow_id = NULL WHERE cow_id = ? AND id != ?",
                (cow_id, device_pk),
            )
        conn.execute("UPDATE devices SET cow_id = ? WHERE id = ?", (cow_id, device_pk))
    return get_device(device_pk)


def regenerate_device_key(device_pk: int) -> dict | None:
    """Issue a new API key for a device (the old key stops working immediately)."""
    key = new_api_key()
    with get_conn() as conn:
        cur = conn.execute("UPDATE devices SET api_key = ? WHERE id = ?", (key, device_pk))
        if cur.rowcount == 0:
            return None
    return get_device(device_pk)


def delete_device(device_pk: int) -> bool:
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM devices WHERE id = ?", (device_pk,))
        return cur.rowcount > 0


def touch_device(conn: sqlite3.Connection, device_pk: int, seen_ts: str,
                 battery_pct: float | None) -> None:
    """Record that a device just delivered data; update battery when provided."""
    if battery_pct is None:
        conn.execute("UPDATE devices SET last_seen = ? WHERE id = ?", (seen_ts, device_pk))
    else:
        conn.execute(
            "UPDATE devices SET last_seen = ?, battery_pct = ? WHERE id = ?",
            (seen_ts, battery_pct, device_pk),
        )


def cows_with_devices(conn: sqlite3.Connection) -> set[int]:
    """Ids of cows that currently have a device assigned (skipped by the simulator)."""
    rows = conn.execute("SELECT cow_id FROM devices WHERE cow_id IS NOT NULL").fetchall()
    return {int(r["cow_id"]) for r in rows}


# --------------------------------------------------------------------------
# Chart aggregates (done in SQL so they stay fast as readings accumulate)
# --------------------------------------------------------------------------
def herd_temperature_series(hours: int = 24) -> list[dict]:
    """Herd-average body temperature per hour for the last ``hours`` hours."""
    since = iso(utcnow() - timedelta(hours=hours))
    with get_conn() as conn:
        rows = conn.execute(
            """SELECT substr(timestamp, 1, 13) AS bucket,
                      AVG(body_temp_c) AS value, COUNT(*) AS n
               FROM sensor_readings
               WHERE timestamp >= ? AND body_temp_c IS NOT NULL
               GROUP BY bucket ORDER BY bucket""",
            (since,),
        ).fetchall()
    return [{"bucket": r["bucket"] + ":00:00Z", "value": round(r["value"], 2),
             "count": r["n"]} for r in rows]


def herd_milk_series(hours: int = 24, bucket_hours: int = 2) -> list[dict]:
    """Herd-average milk yield in fixed-width time buckets (default 2h)."""
    since = iso(utcnow() - timedelta(hours=hours))
    with get_conn() as conn:
        rows = conn.execute(
            """SELECT substr(timestamp, 1, 11) AS day_hour,
                      CAST(substr(timestamp, 12, 2) AS INTEGER) AS hour,
                      AVG(milk_yield_l) AS value, COUNT(*) AS n
               FROM sensor_readings
               WHERE timestamp >= ? AND milk_yield_l IS NOT NULL
               GROUP BY day_hour, hour ORDER BY day_hour, hour""",
            (since,),
        ).fetchall()
    # Fold hourly rows into wider buckets, keyed by the bucket's first hour.
    buckets: dict[str, dict] = {}
    for r in rows:
        b_hour = (r["hour"] // bucket_hours) * bucket_hours
        key = f"{r['day_hour']}{b_hour:02d}:00:00Z"
        agg = buckets.setdefault(key, {"sum": 0.0, "weight": 0, "count": 0})
        agg["sum"] += r["value"] * r["n"]
        agg["weight"] += r["n"]
        agg["count"] += 1
    return [{"bucket": k, "value": round(v["sum"] / v["weight"], 2), "count": v["weight"]}
            for k, v in sorted(buckets.items())]
