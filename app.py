"""Smart Cow Health Monitoring System - Flask application.

Run on Windows with:  python app.py   (serves http://127.0.0.1:5000)

Sections
--------
1. Configuration & startup (USE_SIMULATOR, LAN IP print, simulator thread)
2. Page routes
3. REST API for the dashboard (summary, cows, readings, charts, alerts)
4. ESP32 ingest endpoint (POST /api/ingest) with validation + accelerometer
   behaviour estimates
5. Device management API + CSV export
"""
from __future__ import annotations

import csv
import hmac
import io
import math
import os
import re
import socket
import sqlite3
import time
from datetime import timedelta

from flask import Flask, Response, jsonify, render_template, request

import database
import health_engine
from database import iso, utcnow
from simulator import Simulator

# --------------------------------------------------------------------------
# 1. Configuration
# --------------------------------------------------------------------------
# USE_SIMULATOR: when True the background simulator generates readings ONLY for
# cows that have no device assigned. Default is False (real sensors only).
# Override without editing code:  set USE_SIMULATOR=1   (PowerShell: $env:USE_SIMULATOR="1")
USE_SIMULATOR = os.environ.get("USE_SIMULATOR", "0").strip().lower() in ("1", "true", "yes", "on")

HOST = "0.0.0.0"  # listen on all interfaces so ESP32 boards on the LAN can reach us
PORT = int(os.environ.get("PORT", "5000"))

# Ingest validation limits (requirement: temp 30-45 C, HR 20-220 bpm).
INGEST_RANGES = {
    "body_temp_c": (30.0, 45.0, "°C"),
    "heart_rate_bpm": (20.0, 220.0, "bpm"),
    "activity_steps_per_hr": (0.0, 5000.0, "steps/hr"),
    "accel_magnitude_g": (0.0, 8.0, "g"),
    "accel_variance": (0.0, 25.0, "g²"),
    "ambient_temp_c": (-20.0, 60.0, "°C"),
    "humidity_pct": (0.0, 100.0, "%"),
    "respiration_rate": (5.0, 120.0, "breaths/min"),
    "rumination_min_per_hr": (0.0, 60.0, "min/hr"),
    "lying_time_hr": (0.0, 24.0, "hr/day"),
    "milk_yield_l": (0.0, 80.0, "L"),
    "battery_pct": (0.0, 100.0, "%"),
}

# Accelerometer thresholds (variance of |accel| in g^2 over one sampling window).
ACCEL_LYING_MAX = 0.008     # below: lying / resting
ACCEL_STANDING_MAX = 0.05   # below: standing still, above: active / walking
CHEW_VAR_MIN = 0.003        # rhythmic, low-energy oscillation = rumination-like chewing
CHEW_VAR_PEAK = 0.012
CHEW_VAR_MAX = 0.03
STEPS_PER_VARIANCE = 2500.0  # fallback steps/hr estimate when the device sends no step count
RUMINATION_FACTOR = 42.0     # minutes/hr at 100% chewing confidence
RUMINATION_PRIOR_CHEW = 2.4  # prior "chew confidence mass" (~0.8/sample) while the window fills up
ACCEL_MIN_SAMPLES = 3        # accel-derived metrics stay NULL until this many samples are in the window

BREEDS = ["Gir", "Sahiwal", "Holstein Friesian", "Jersey", "Tharparkar", "Rathi",
          "Kankrej", "Red Sindhi", "Hariana", "Crossbred (HF x local)"]
DEFAULT_PENS = ["Pen A", "Pen B", "Pen C", "Pen D"]

app = Flask(__name__)
app.json.sort_keys = False
app.config["MAX_CONTENT_LENGTH"] = 64 * 1024  # sensor packets are tiny; reject huge bodies

# Create tables + seed on first start, then start the background simulator.
database.ensure_database()
simulator = Simulator(enabled=USE_SIMULATOR)
simulator.start()


def get_local_ip() -> str:
    """Best-effort LAN IP of this PC (no packet is actually sent)."""
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.settimeout(0.5)
            sock.connect(("8.8.8.8", 80))
            return sock.getsockname()[0]
        finally:
            sock.close()
    except OSError:
        try:
            return socket.gethostbyname(socket.gethostname())
        except OSError:
            return "127.0.0.1"


# --------------------------------------------------------------------------
# Small JSON helpers
# --------------------------------------------------------------------------
def api_error(message: str, status: int, details: dict | None = None):
    """Uniform error payload for every API route."""
    body = {"error": message}
    if details:
        body["details"] = details
    return jsonify(body), status


def _as_number(value) -> float | None:
    """Convert int/float/numeric-string to a finite float, else None."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str):
        try:
            number = float(value.strip())
        except ValueError:
            return None
    else:
        return None
    if math.isnan(number) or math.isinf(number):
        return None
    return number


def _int_arg(name: str, default: int, low: int, high: int) -> int:
    """Read an integer query parameter, clamped to [low, high]."""
    raw = request.args.get(name)
    if raw is None or raw == "":
        return default
    try:
        value = int(raw)
    except ValueError:
        raise ValueError(f"'{name}' must be an integer")
    if not (low <= value <= high):
        raise ValueError(f"'{name}' must be between {low} and {high}")
    return value


def _round_or_none(value, digits: int = 1):
    return None if value is None else round(float(value), digits)


# --------------------------------------------------------------------------
# JSON serialisers
# --------------------------------------------------------------------------
def reading_to_json(row: dict) -> dict:
    """Sensor reading row -> API JSON (missing values stay null)."""
    return {
        "id": row["id"],
        "timestamp": row["timestamp"],
        "body_temp_c": row["body_temp_c"],
        "heart_rate_bpm": row["heart_rate_bpm"],
        "respiration_rate": row["respiration_rate"],
        "rumination_min_per_hr": row["rumination_min_per_hr"],
        "activity_steps_per_hr": row["activity_steps_per_hr"],
        "lying_time_hr": row["lying_time_hr"],
        "milk_yield_l": row["milk_yield_l"],
        "ambient_temp_c": row["ambient_temp_c"],
        "humidity_pct": row["humidity_pct"],
        "accel_magnitude_g": row["accel_magnitude_g"],
        "accel_variance": row["accel_variance"],
        "activity_level": row["activity_level"],
        "hr_signal_quality": row["hr_signal_quality"],
        "hr_valid": bool(row["hr_valid"]) if row["hr_valid"] is not None else True,
        "source": row["source"],
        "device_id": row["device_id"],
    }


def cow_to_json(row: dict) -> dict:
    """Cow row (joined with latest reading) -> API JSON."""
    has_reading = row.get("reading_ts") is not None
    latest = None
    if has_reading:
        latest = {
            "timestamp": row["reading_ts"],
            "body_temp_c": row["body_temp_c"],
            "heart_rate_bpm": row["heart_rate_bpm"],
            "respiration_rate": row["respiration_rate"],
            "rumination_min_per_hr": row["rumination_min_per_hr"],
            "activity_steps_per_hr": row["activity_steps_per_hr"],
            "lying_time_hr": row["lying_time_hr"],
            "milk_yield_l": row["milk_yield_l"],
            "ambient_temp_c": row["ambient_temp_c"],
            "humidity_pct": row["humidity_pct"],
            "activity_level": row["activity_level"],
            "hr_signal_quality": row["hr_signal_quality"],
            "hr_valid": bool(row["hr_valid"]) if row["hr_valid"] is not None else True,
            "source": row["reading_source"],
        }
    return {
        "id": row["id"],
        "tag_number": row["tag_number"],
        "name": row["name"],
        "breed": row["breed"],
        "age_years": row["age_years"],
        "weight_kg": row["weight_kg"],
        "pen": row["pen"],
        "status": row["status"],
        "health_score": row["health_score"],
        "created_at": row["created_at"],
        "status_updated_at": row["status_updated_at"],
        "has_reading": has_reading,
        "reading_ts": row["reading_ts"],
        "latest": latest,
    }


def device_to_json(row: dict) -> dict:
    """Device row -> API JSON including its API key (admin dashboard)."""
    return {
        "id": row["id"],
        "device_id": row["device_id"],
        "cow_id": row["cow_id"],
        "tag_number": row.get("tag_number"),
        "cow_name": row.get("cow_name"),
        "api_key": row["api_key"],
        "last_seen": row["last_seen"],
        "battery_pct": row["battery_pct"],
        "online": bool(row.get("online", False)),
        "created_at": row["created_at"],
    }


def alert_to_json(row: dict) -> dict:
    return {
        "id": row["id"],
        "cow_id": row["cow_id"],
        "tag_number": row["tag_number"],
        "cow_name": row["cow_name"],
        "timestamp": row["timestamp"],
        "severity": row["severity"],
        "type": row["type"],
        "message": row["message"],
        "resolved": bool(row["resolved"]),
    }


# --------------------------------------------------------------------------
# 2. Page routes
# --------------------------------------------------------------------------
@app.route("/")
def dashboard_page():
    return render_template("dashboard.html", active="dashboard", use_simulator=USE_SIMULATOR,
                           page_title="Dashboard")


@app.route("/cows/new")
def add_cow_page():
    return render_template("add_cow.html", active="add_cow", breeds=BREEDS, pens=DEFAULT_PENS,
                           use_simulator=USE_SIMULATOR, page_title="Add Cow")


@app.route("/cows/<int:cow_id>")
def cow_detail_page(cow_id: int):
    cow = database.get_cow(cow_id)
    if not cow:
        return render_template("error.html", code=404, title="Cow not found",
                               message="That cow does not exist or was removed.",
                               active="dashboard"), 404
    return render_template("cow_detail.html", active="dashboard", cow=cow,
                           use_simulator=USE_SIMULATOR,
                           page_title=f"{cow['name']} ({cow['tag_number']})")


@app.route("/alerts")
def alerts_page():
    return render_template("alerts.html", active="alerts", use_simulator=USE_SIMULATOR,
                           page_title="Alerts")


@app.route("/devices")
def devices_page():
    return render_template("devices.html", active="devices", use_simulator=USE_SIMULATOR,
                           page_title="Devices")


# --------------------------------------------------------------------------
# 3. Dashboard REST API
# --------------------------------------------------------------------------
@app.route("/api/summary")
def api_summary():
    """Headline numbers for the six summary cards plus filter metadata."""
    try:
        cows = database.list_cows()
        now = utcnow()
        counts = {label: 0 for label in database.VALID_STATUSES}
        for cow in cows:
            counts[cow["status"]] = counts.get(cow["status"], 0) + 1

        temps = [c["body_temp_c"] for c in cows if c["body_temp_c"] is not None]
        milks = [c["milk_yield_l"] for c in cows if c["milk_yield_l"] is not None]
        fresh_cutoff = iso(now - timedelta(minutes=15))
        reporting = sum(1 for c in cows if c["reading_ts"] and c["reading_ts"] >= fresh_cutoff)

        with database.get_conn() as conn:
            open_alerts = conn.execute(
                "SELECT COUNT(*) FROM alerts WHERE resolved = 0").fetchone()[0]
            critical_alerts = conn.execute(
                "SELECT COUNT(*) FROM alerts WHERE resolved = 0 AND severity = 'critical'"
            ).fetchone()[0]

        devices = database.list_devices()
        last_reading = max((c["reading_ts"] for c in cows if c["reading_ts"]), default=None)
        return jsonify({
            "total_cows": len(cows),
            "healthy_count": counts.get("Healthy", 0),
            "watch_count": counts.get("Watch", 0),
            # "At risk" card counts cows currently in At Risk or Critical status.
            "at_risk_count": counts.get("At Risk", 0) + counts.get("Critical", 0),
            "at_risk_only": counts.get("At Risk", 0),
            "critical_cows": counts.get("Critical", 0),
            "no_data_count": counts.get("No Data", 0),
            "critical_alerts": critical_alerts,
            "open_alerts": open_alerts,
            "avg_body_temp": round(sum(temps) / len(temps), 2) if temps else None,
            # Sum of each cow's latest daily milk-yield reading.
            "total_milk_today": round(sum(milks), 1) if milks else None,
            "cows_reporting": reporting,
            "pens": sorted({c["pen"] for c in cows}),
            "devices_total": len(devices),
            "devices_online": sum(1 for d in devices if d["online"]),
            "last_reading_at": last_reading,
            "server_time": iso(now),
            "use_simulator": USE_SIMULATOR,
        })
    except Exception as exc:  # pragma: no cover - defensive
        app.logger.exception("summary failed")
        return api_error(f"Could not build summary: {exc}", 500)


@app.route("/api/cows")
def api_cows():
    """Herd list with optional server-side filters (the UI also filters locally)."""
    status = request.args.get("status") or None
    pen = request.args.get("pen") or None
    search = (request.args.get("search") or "").strip().lower()
    if status and status not in database.VALID_STATUSES:
        return api_error(f"status must be one of: {', '.join(database.VALID_STATUSES)}", 400)
    try:
        cows = [cow_to_json(c) for c in database.list_cows()]
    except Exception as exc:  # pragma: no cover
        app.logger.exception("cows failed")
        return api_error(f"Could not load cows: {exc}", 500)
    if status:
        cows = [c for c in cows if c["status"] == status]
    if pen:
        cows = [c for c in cows if c["pen"].lower() == pen.lower()]
    if search:
        cows = [c for c in cows if search in " ".join(
            [c["tag_number"], c["name"], c["breed"], c["pen"]]).lower()]
    return jsonify({"cows": cows, "count": len(cows), "server_time": iso(utcnow())})


@app.route("/api/cows/<int:cow_id>")
def api_cow_detail(cow_id: int):
    """Profile + latest reading + live scoring/recommendations for one cow."""
    cow = database.get_cow(cow_id)
    if not cow:
        return api_error(f"Cow {cow_id} was not found", 404)
    try:
        payload = cow_to_json(cow)
        thresholds = health_engine.public_thresholds()
        with database.get_conn() as conn:
            device_row = conn.execute(
                """SELECT device_id, last_seen, battery_pct FROM devices WHERE cow_id = ?""",
                (cow_id,),
            ).fetchone()
            if cow["reading_ts"]:
                reading = {
                    "body_temp_c": cow["body_temp_c"],
                    "heart_rate_bpm": cow["heart_rate_bpm"],
                    "respiration_rate": cow["respiration_rate"],
                    "rumination_min_per_hr": cow["rumination_min_per_hr"],
                    "activity_steps_per_hr": cow["activity_steps_per_hr"],
                    "lying_time_hr": cow["lying_time_hr"],
                    "milk_yield_l": cow["milk_yield_l"],
                    "ambient_temp_c": cow["ambient_temp_c"],
                    "humidity_pct": cow["humidity_pct"],
                    "hr_signal_quality": cow["hr_signal_quality"],
                    "hr_valid": cow["hr_valid"],
                }
                at_ts = cow["reading_ts"]
                baselines = health_engine.compute_baselines(conn, cow_id, at_ts)
                score = health_engine.compute_score(reading, baselines)
                conditions = health_engine.evaluate_conditions(reading, baselines)
                recommendation_list = health_engine.recommendations_for(
                    reading, conditions, score["skipped"])
                evaluation = {
                    "score": score["score"],
                    "status": score["status"],
                    "subscores": score["subscores"],
                    "skipped": score["skipped"],
                    "baselines": {k: _round_or_none(v) for k, v in baselines.items()},
                    "active_conditions": conditions,
                    "recommendations": recommendation_list,
                }
            else:
                evaluation = {
                    "score": None, "status": "No Data", "subscores": {}, "skipped": [],
                    "baselines": {}, "active_conditions": [],
                    "recommendations": [{
                        "severity": "info", "type": "no_data",
                        "text": ("No sensor readings yet. Assign a device on the Devices page "
                                 "and power it on, or enable the simulator with "
                                 "USE_SIMULATOR=1 to generate data for cows without a device."),
                    }],
                }
        payload["evaluation"] = evaluation
        payload["thresholds"] = thresholds
        payload["device"] = dict(device_row) if device_row else None
        return jsonify(payload)
    except Exception as exc:  # pragma: no cover
        app.logger.exception("cow detail failed")
        return api_error(f"Could not load cow {cow_id}: {exc}", 500)


def _downsample(rows: list[dict], max_points: int = 480) -> tuple[list[dict], bool]:
    """Thin out long series for charting while keeping the newest point."""
    if len(rows) <= max_points:
        return rows, False
    step = math.ceil(len(rows) / max_points)
    picked = rows[::step]
    if picked[-1]["id"] != rows[-1]["id"]:
        picked.append(rows[-1])
    return picked, True


@app.route("/api/cows/<int:cow_id>/readings")
def api_cow_readings(cow_id: int):
    """Time series for the cow-detail charts. ?hours=1..168 (default 24)."""
    if not database.get_cow(cow_id):
        return api_error(f"Cow {cow_id} was not found", 404)
    try:
        hours = _int_arg("hours", 24, 1, 168)
    except ValueError as exc:
        return api_error(str(exc), 400)
    try:
        rows = database.get_readings(cow_id, hours=hours)
        rows, thinned = _downsample([reading_to_json(r) for r in rows])
        return jsonify({"cow_id": cow_id, "hours": hours, "count": len(rows),
                        "downsampled": thinned, "readings": rows})
    except Exception as exc:  # pragma: no cover
        app.logger.exception("readings failed")
        return api_error(f"Could not load readings: {exc}", 500)


@app.route("/api/charts/temperature")
def api_chart_temperature():
    """Herd-average body temperature per hour (default last 24h)."""
    try:
        hours = _int_arg("hours", 24, 1, 168)
    except ValueError as exc:
        return api_error(str(exc), 400)
    series = database.herd_temperature_series(hours)
    return jsonify({"unit": "°C", "hours": hours,
                    "labels": [p["bucket"] for p in series],
                    "values": [p["value"] for p in series]})


@app.route("/api/charts/milk")
def api_chart_milk():
    """Herd-average milk yield in 2-hour buckets (default last 24h)."""
    try:
        hours = _int_arg("hours", 24, 1, 168)
        bucket = _int_arg("bucket_hours", 2, 1, 12)
    except ValueError as exc:
        return api_error(str(exc), 400)
    series = database.herd_milk_series(hours, bucket)
    return jsonify({"unit": "L/day", "hours": hours, "bucket_hours": bucket,
                    "labels": [p["bucket"] for p in series],
                    "values": [p["value"] for p in series]})


@app.route("/api/alerts")
def api_alerts():
    """Alerts list. Filters: ?severity=info|warning|critical, ?resolved=0|1, ?cow_id=, ?limit="""
    severity = request.args.get("severity") or None
    resolved_raw = request.args.get("resolved")
    cow_raw = request.args.get("cow_id")
    if severity and severity not in database.VALID_SEVERITIES:
        return api_error("severity must be one of: info, warning, critical", 400)
    try:
        resolved = None
        if resolved_raw not in (None, "", "all"):
            if resolved_raw in ("0", "false", "False"):
                resolved = False
            elif resolved_raw in ("1", "true", "True"):
                resolved = True
            else:
                raise ValueError("resolved must be 0, 1 or all")
        cow_id = int(cow_raw) if cow_raw not in (None, "") else None
        limit = _int_arg("limit", 100, 1, 500)
    except ValueError as exc:
        return api_error(str(exc), 400)
    try:
        rows = database.list_alerts(severity=severity, resolved=resolved, cow_id=cow_id, limit=limit)
        alerts = [alert_to_json(r) for r in rows]
        return jsonify({"alerts": alerts, "count": len(alerts)})
    except Exception as exc:  # pragma: no cover
        app.logger.exception("alerts failed")
        return api_error(f"Could not load alerts: {exc}", 500)


@app.route("/api/alerts/<int:alert_id>/resolve", methods=["POST"])
def api_resolve_alert(alert_id: int):
    """Mark one alert as resolved (idempotent)."""
    try:
        alert = database.resolve_alert(alert_id)
    except Exception as exc:  # pragma: no cover
        app.logger.exception("resolve failed")
        return api_error(f"Could not resolve alert: {exc}", 500)
    if not alert:
        return api_error(f"Alert {alert_id} was not found", 404)
    return jsonify({"success": True, "alert": alert_to_json(alert)})


def validate_cow_payload(payload) -> tuple[dict, dict]:
    """Validate the Add Cow form / POST /api/cows body. Returns (values, errors)."""
    errors: dict[str, str] = {}
    values: dict = {}
    if not isinstance(payload, dict):
        return {}, {"body": "Request body must be a JSON object"}

    def text(field: str, label: str, min_len: int, max_len: int) -> str | None:
        raw = payload.get(field)
        if not isinstance(raw, str) or not raw.strip():
            errors[field] = f"{label} is required"
            return None
        cleaned = " ".join(raw.split())
        if not (min_len <= len(cleaned) <= max_len):
            errors[field] = f"{label} must be {min_len}-{max_len} characters"
            return None
        return cleaned

    tag = text("tag_number", "Tag number", 2, 20)
    if tag:
        tag = tag.upper()
        if not re.fullmatch(r"[A-Z0-9][A-Z0-9 _-]*", tag):
            errors["tag_number"] = "Tag number may only contain letters, digits, spaces, '-' and '_'"
        else:
            values["tag_number"] = tag
    name = text("name", "Name", 1, 40)
    if name:
        values["name"] = name
    breed = text("breed", "Breed", 2, 40)
    if breed:
        values["breed"] = breed
    pen = text("pen", "Pen", 1, 24)
    if pen:
        values["pen"] = pen

    age = _as_number(payload.get("age_years"))
    if age is None:
        errors["age_years"] = "Age is required and must be a number"
    elif not (0.1 <= age <= 25.0):
        errors["age_years"] = "Age must be between 0.1 and 25 years"
    else:
        values["age_years"] = round(age, 1)

    weight = _as_number(payload.get("weight_kg"))
    if weight is None:
        errors["weight_kg"] = "Weight is required and must be a number"
    elif not (25.0 <= weight <= 1500.0):
        errors["weight_kg"] = "Weight must be between 25 and 1500 kg"
    else:
        values["weight_kg"] = round(weight, 1)
    return values, errors


@app.route("/api/cows", methods=["POST"])
def api_create_cow():
    """Add a cow after validating every field."""
    payload = request.get_json(silent=True)
    if payload is None:
        return api_error("Request body must be JSON (send Content-Type: application/json)", 400)
    values, errors = validate_cow_payload(payload)
    if errors:
        return api_error("Please fix the highlighted fields: " + "; ".join(errors.values()),
                         400, errors)
    try:
        cow = database.create_cow(values)
    except sqlite3.IntegrityError:
        return api_error(f"Tag number '{values['tag_number']}' already exists", 409,
                         {"tag_number": "This tag number is already registered"})
    except Exception as exc:  # pragma: no cover
        app.logger.exception("create cow failed")
        return api_error(f"Could not add cow: {exc}", 500)
    return jsonify({"success": True, "cow": cow_to_json(cow)}), 201


# --------------------------------------------------------------------------
# 4. ESP32 ingest: POST /api/ingest
# --------------------------------------------------------------------------
def derive_from_accel(variance: float | None, magnitude_g: float | None) -> dict | None:
    """Convert collar accelerometer statistics into behaviour estimates.

    ``accel_variance`` is the variance of the acceleration magnitude (g^2) over
    the device's sampling window:

    * ``< 0.008``            -> "Lying"    (resting / ruminating while lying)
    * ``0.008 .. 0.05``      -> "Standing" (little locomotion, e.g. at the feed bunk)
    * ``>= 0.05``            -> "Active"   (walking, restlessness, estrus, heat)

    Rumination-like chewing is rhythmic, low-energy oscillation: variance in the
    0.003-0.03 band while |accel| stays near 1 g. It yields a 0-1 confidence
    (triangular curve peaking at 0.012 g^2). Returns None without accel data.
    """
    if variance is None:
        return None
    v = max(0.0, float(variance))
    if v < ACCEL_LYING_MAX:
        level = "Lying"
    elif v < ACCEL_STANDING_MAX:
        level = "Standing"
    else:
        level = "Active"

    chewing = 0.0
    magnitude_ok = magnitude_g is None or 0.85 <= float(magnitude_g) <= 1.15
    if magnitude_ok and CHEW_VAR_MIN <= v <= CHEW_VAR_MAX:
        if v <= CHEW_VAR_PEAK:
            chewing = (v - CHEW_VAR_MIN) / (CHEW_VAR_PEAK - CHEW_VAR_MIN)
        else:
            chewing = 1.0 - (v - CHEW_VAR_PEAK) / (CHEW_VAR_MAX - CHEW_VAR_PEAK)
        chewing = round(max(0.0, min(1.0, chewing)), 2)

    return {
        "activity_level": level,
        "is_lying": v < ACCEL_LYING_MAX,
        "is_standing": ACCEL_LYING_MAX <= v < ACCEL_STANDING_MAX,
        "chewing_confidence": chewing,
    }


def validate_ingest_payload(payload: dict) -> tuple[dict, dict]:
    """Validate sensor fields of an ingest packet. Returns (values, errors).

    * body_temp_c is mandatory and must be 30-45 °C.
    * heart_rate_bpm is mandatory, 20-220 bpm, UNLESS the packet reports a low
      signal quality (hr_signal_quality < 0.5) - then it may be omitted/null.
    * every other field is optional; null/absent values are stored as NULL.
    * hr_signal_quality accepts 0-1 (or 0-100 percent, normalised to 0-1).
    """
    values: dict = {}
    errors: dict[str, str] = {}

    for field, (low, high, unit) in INGEST_RANGES.items():
        raw = payload.get(field)
        if raw is None:
            values[field] = None
            continue
        number = _as_number(raw)
        if number is None:
            errors[field] = f"{field} must be a number (got {raw!r})"
            continue
        if not (low <= number <= high):
            errors[field] = f"{field} must be between {low:g} and {high:g} {unit} (got {number:g})"
            continue
        values[field] = number

    quality = None
    raw_quality = payload.get("hr_signal_quality")
    if raw_quality is not None:
        number = _as_number(raw_quality)
        if number is None or not (0.0 <= number <= 100.0):
            errors["hr_signal_quality"] = (
                f"hr_signal_quality must be between 0 and 1 (or 0-100 percent), got {raw_quality!r}")
        else:
            quality = number / 100.0 if number > 1.0 else number
    values["hr_signal_quality"] = quality

    if payload.get("body_temp_c") is None:
        errors["body_temp_c"] = "body_temp_c is required and must be between 30 and 45 °C"
    low_quality = quality is not None and quality < health_engine.HR_MIN_SIGNAL_QUALITY
    if payload.get("heart_rate_bpm") is None and not low_quality:
        errors["heart_rate_bpm"] = (
            "heart_rate_bpm is required and must be between 20 and 220 bpm "
            "(it may only be omitted when hr_signal_quality is below 0.5)")
    return values, errors


def build_ingest_reading(values: dict, window: list[dict]) -> tuple[dict, dict]:
    """Assemble a sensor_readings row from validated values + device history.

    ``window`` holds the most recent readings already stored for this device
    (newest first). Explicit fields sent by the device always win; estimates
    are made from accelerometer data when present, otherwise the metric stays
    NULL (never faked).
    """
    variance = values["accel_variance"]
    magnitude = values["accel_magnitude_g"]
    accel = derive_from_accel(variance, magnitude)

    # Rolling behaviour window = previous accel samples + the new sample.
    # Estimates are only made once ACCEL_MIN_SAMPLES accel samples are available;
    # before that the metrics stay NULL ("warming up"), never guessed from one packet.
    samples = [{"accel_variance": r["accel_variance"], "accel_magnitude_g": r["accel_magnitude_g"]}
               for r in window]
    samples.append({"accel_variance": variance, "accel_magnitude_g": magnitude})
    derived_samples = [d for d in (derive_from_accel(s["accel_variance"], s["accel_magnitude_g"])
                                   for s in samples) if d is not None]
    n = len(derived_samples)
    est_lying = est_rumination = est_steps = None
    if n >= ACCEL_MIN_SAMPLES:
        lying_count = sum(1 for d in derived_samples if d["is_lying"])
        chew_sum = sum(d["chewing_confidence"] for d in derived_samples)
        variances = [max(0.0, float(s["accel_variance"])) for s in samples
                     if s["accel_variance"] is not None]
        mean_variance = sum(variances) / len(variances) if variances else 0.0
        # Window averages blended with mild priors (3 pseudo-samples: 50% lying,
        # 0.8 chewing confidence) so early estimates do not swing between extremes.
        est_lying = round(24.0 * (lying_count + 1.5) / (n + 3.0), 1)
        est_rumination = round(min(45.0, RUMINATION_FACTOR * (chew_sum + RUMINATION_PRIOR_CHEW) / (n + 3.0)))
        if variance is not None:
            est_steps = int(round(min(600.0, mean_variance * STEPS_PER_VARIANCE)))

    quality = values["hr_signal_quality"]
    hr = values["heart_rate_bpm"]
    hr_valid = hr is not None and (quality is None or quality >= health_engine.HR_MIN_SIGNAL_QUALITY)
    if not hr_valid:
        hr = None  # low-quality heart rate is discarded, never stored as a value

    def given(field: str):
        return values[field] is not None

    reading = {
        "body_temp_c": round(values["body_temp_c"], 2),
        "heart_rate_bpm": round(hr, 1) if hr is not None else None,
        "hr_valid": 1 if hr_valid else 0,
        "hr_signal_quality": quality,
        "respiration_rate": round(values["respiration_rate"], 1) if given("respiration_rate") else None,
        "rumination_min_per_hr": (round(values["rumination_min_per_hr"], 1)
                                  if given("rumination_min_per_hr") else est_rumination),
        "activity_steps_per_hr": (int(round(values["activity_steps_per_hr"]))
                                  if given("activity_steps_per_hr") else est_steps),
        "lying_time_hr": (round(values["lying_time_hr"], 1)
                          if given("lying_time_hr") else est_lying),
        "milk_yield_l": round(values["milk_yield_l"], 1) if given("milk_yield_l") else None,
        "ambient_temp_c": round(values["ambient_temp_c"], 1) if given("ambient_temp_c") else None,
        "humidity_pct": round(values["humidity_pct"]) if given("humidity_pct") else None,
        "accel_magnitude_g": round(magnitude, 3) if magnitude is not None else None,
        "accel_variance": round(variance, 4) if variance is not None else None,
        "activity_level": accel["activity_level"] if accel else None,
        "source": "ingest",
    }
    derived = {
        "activity_level": accel["activity_level"] if accel else None,
        "chewing_confidence": accel["chewing_confidence"] if accel else None,
        "accel_samples_in_window": n,
        "lying_time_hr_estimated": not given("lying_time_hr") and est_lying is not None,
        "rumination_min_per_hr_estimated": (not given("rumination_min_per_hr")
                                             and est_rumination is not None),
        "activity_steps_per_hr_estimated": (not given("activity_steps_per_hr")
                                            and est_steps is not None),
    }
    return reading, derived


@app.route("/api/ingest", methods=["POST"])
def api_ingest():
    """Accept one sensor packet from an ESP32 (or any IoT device).

    Body (JSON):
      {"device_id": "COW-001", "api_key": "...", "body_temp_c": 38.6,
       "heart_rate_bpm": 72, "activity_steps_per_hr": 120,
       "accel_magnitude_g": 1.05, "accel_variance": 0.08,
       "ambient_temp_c": null, "humidity_pct": null, ...optional extras}

    Responses: 201 stored, 400 bad/missing fields, 401 bad API key,
    404 unknown device, 409 device not assigned to a cow.
    """
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return api_error("Request body must be a JSON object (send Content-Type: application/json)", 400)

    # --- Identity first: device_id + api_key --------------------------------
    errors: dict[str, str] = {}
    device_id = payload.get("device_id")
    if not isinstance(device_id, str) or not device_id.strip():
        errors["device_id"] = 'device_id is required (string, e.g. "COW-001")'
    api_key = payload.get("api_key")
    if not isinstance(api_key, str) or not api_key:
        errors["api_key"] = "api_key is required"
    if errors:
        return api_error("Missing required fields: " + "; ".join(errors.values()), 400, errors)
    device_id = device_id.strip()

    try:
        with database.get_conn() as conn:
            device = database.get_device_by_device_id(conn, device_id)
    except Exception as exc:  # pragma: no cover
        app.logger.exception("ingest device lookup failed")
        return api_error(f"Database error: {exc}", 500)
    if device is None:
        return api_error(f"Unknown device_id '{device_id}'. Register the device on the Devices page first.", 404)
    if not hmac.compare_digest(str(device["api_key"]), api_key):
        return api_error("Invalid API key for this device.", 401)

    # --- Sensor field validation --------------------------------------------
    values, errors = validate_ingest_payload(payload)
    if errors:
        return api_error("Validation failed: " + "; ".join(errors.values()), 400, errors)

    if device["cow_id"] is None:
        return api_error(f"Device '{device_id}' is not assigned to a cow yet. Assign it on the Devices page first.", 409)

    # --- Store + evaluate ----------------------------------------------------
    now = utcnow().replace(microsecond=0)
    ts = iso(now)
    try:
        with database.get_conn() as conn:
            cow = conn.execute("SELECT * FROM cows WHERE id = ?", (device["cow_id"],)).fetchone()
            if not cow:
                return api_error(f"Device '{device_id}' points to cow {device['cow_id']}, which no longer exists.", 409)
            # Recent accepted packets from this device = rolling behaviour window.
            window_rows = conn.execute(
                """SELECT accel_variance, accel_magnitude_g FROM sensor_readings
                   WHERE device_id = ? AND source = 'ingest'
                   ORDER BY timestamp DESC, id DESC LIMIT 11""",
                (device_id,),
            ).fetchall()
            window = [dict(r) for r in window_rows]

            reading, derived = build_ingest_reading(values, window)
            reading["device_id"] = device_id
            reading_id = database.insert_reading(conn, cow["id"], ts, reading)
            database.touch_device(conn, device["id"], ts, values["battery_pct"])
            result = health_engine.evaluate_reading(conn, cow["id"], reading, ts)

            # Open alerts for this cow (for the response summary).
            open_alerts = conn.execute(
                "SELECT COUNT(*) FROM alerts WHERE cow_id = ? AND resolved = 0", (cow["id"],)
            ).fetchone()[0]

        return jsonify({
            "status": "ok",
            "reading_id": reading_id,
            "timestamp": ts,
            "device_id": device_id,
            "cow": {"id": cow["id"], "tag_number": cow["tag_number"], "name": cow["name"]},
            "stored": {k: reading[k] for k in (
                "body_temp_c", "heart_rate_bpm", "respiration_rate", "rumination_min_per_hr",
                "activity_steps_per_hr", "lying_time_hr", "milk_yield_l", "ambient_temp_c",
                "humidity_pct", "accel_magnitude_g", "accel_variance", "activity_level")},
            "heart_rate_valid": bool(reading["hr_valid"]),
            "hr_signal_quality": reading["hr_signal_quality"],
            "derived": derived,
            "health": {
                "score": result["score"],
                "status": result["status"],
                "new_alerts": len(result["alert_ids"]),
                "active_conditions": [c["type"] for c in result["conditions"]],
                "open_alerts": open_alerts,
            },
        }), 201
    except Exception as exc:  # pragma: no cover
        app.logger.exception("ingest failed")
        return api_error(f"Could not store reading: {exc}", 500)


# --------------------------------------------------------------------------
# 5. Devices API + CSV export
# --------------------------------------------------------------------------
@app.route("/api/devices")
def api_devices():
    """All devices with online flag (online = data received in the last 120 s)."""
    try:
        devices = [device_to_json(d) for d in database.list_devices()]
        return jsonify({
            "devices": devices,
            "count": len(devices),
            "offline_after_seconds": database.DEVICE_OFFLINE_AFTER_S,
            "server_time": iso(utcnow()),
        })
    except Exception as exc:  # pragma: no cover
        app.logger.exception("devices failed")
        return api_error(f"Could not load devices: {exc}", 500)


@app.route("/api/devices", methods=["POST"])
def api_create_device():
    """Register a new device and generate its API key. Body: {device_id, cow_id?}"""
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return api_error("Request body must be a JSON object", 400)
    raw_id = payload.get("device_id")
    errors: dict[str, str] = {}
    device_id = None
    if not isinstance(raw_id, str) or not raw_id.strip():
        errors["device_id"] = 'device_id is required (e.g. "COW-001")'
    else:
        device_id = raw_id.strip().upper()
        if not re.fullmatch(r"[A-Z0-9][A-Z0-9_-]{2,31}", device_id):
            errors["device_id"] = ("device_id must be 3-32 characters: letters, digits, '-' or '_' "
                                   "(e.g. COW-001)")
    cow_id = payload.get("cow_id")
    if cow_id in ("", None):
        cow_id = None
    else:
        try:
            cow_id = int(cow_id)
        except (TypeError, ValueError):
            errors["cow_id"] = "cow_id must be a cow id number or null"
    if errors:
        return api_error("Validation failed: " + "; ".join(errors.values()), 400, errors)
    if cow_id is not None and not database.get_cow(cow_id):
        return api_error(f"Cow {cow_id} was not found", 400, {"cow_id": "No cow with this id"})
    try:
        if cow_id is not None:
            # One device per cow: release any device currently bound to this cow.
            for existing in database.list_devices():
                if existing["cow_id"] == cow_id:
                    database.assign_device(existing["id"], None)
        device = database.create_device(device_id, cow_id)
    except sqlite3.IntegrityError:
        return api_error(f"Device '{device_id}' already exists", 409,
                         {"device_id": "This device_id is already registered"})
    except Exception as exc:  # pragma: no cover
        app.logger.exception("create device failed")
        return api_error(f"Could not create device: {exc}", 500)
    row = next((d for d in database.list_devices() if d["id"] == device["id"]), device)
    row.setdefault("online", False)
    return jsonify({"success": True, "device": device_to_json(row)}), 201


@app.route("/api/devices/<int:device_pk>/assign", methods=["POST"])
def api_assign_device(device_pk: int):
    """Map a device to a cow (or unassign). Body: {cow_id: <int>|null}"""
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict) or "cow_id" not in payload:
        return api_error('Request body must be {"cow_id": <id or null>}', 400)
    raw = payload.get("cow_id")
    cow_id = None
    if raw not in (None, ""):
        try:
            cow_id = int(raw)
        except (TypeError, ValueError):
            return api_error("cow_id must be a cow id number or null", 400, {"cow_id": "Invalid value"})
        if not database.get_cow(cow_id):
            return api_error(f"Cow {cow_id} was not found", 400, {"cow_id": "No cow with this id"})
    try:
        device = database.assign_device(device_pk, cow_id)
    except Exception as exc:  # pragma: no cover
        app.logger.exception("assign device failed")
        return api_error(f"Could not update device: {exc}", 500)
    if not device:
        return api_error(f"Device {device_pk} was not found", 404)
    row = next((d for d in database.list_devices() if d["id"] == device_pk), device)
    row.setdefault("online", False)
    return jsonify({"success": True, "device": device_to_json(row)})


@app.route("/api/devices/<int:device_pk>/regenerate_key", methods=["POST"])
def api_regenerate_device_key(device_pk: int):
    """Replace a device's API key; the old key stops working immediately."""
    try:
        device = database.regenerate_device_key(device_pk)
    except Exception as exc:  # pragma: no cover
        app.logger.exception("regenerate key failed")
        return api_error(f"Could not regenerate key: {exc}", 500)
    if not device:
        return api_error(f"Device {device_pk} was not found", 404)
    row = next((d for d in database.list_devices() if d["id"] == device_pk), device)
    row["online"] = False
    return jsonify({"success": True, "device": device_to_json(row)})


@app.route("/api/devices/<int:device_pk>", methods=["DELETE"])
def api_delete_device(device_pk: int):
    try:
        deleted = database.delete_device(device_pk)
    except Exception as exc:  # pragma: no cover
        app.logger.exception("delete device failed")
        return api_error(f"Could not delete device: {exc}", 500)
    if not deleted:
        return api_error(f"Device {device_pk} was not found", 404)
    return jsonify({"success": True})


@app.route("/api/cows/<int:cow_id>/export.csv")
def api_export_cow_csv(cow_id: int):
    """Download a cow's readings as CSV (Python csv module). ?hours=1..720 (default 24)."""
    cow = database.get_cow(cow_id)
    if not cow:
        return api_error(f"Cow {cow_id} was not found", 404)
    try:
        hours = _int_arg("hours", 24, 1, 720)
    except ValueError as exc:
        return api_error(str(exc), 400)
    rows = database.get_readings(cow_id, hours=hours)

    columns = ["timestamp", "body_temp_c", "heart_rate_bpm", "hr_valid", "hr_signal_quality",
               "respiration_rate", "rumination_min_per_hr", "activity_steps_per_hr",
               "lying_time_hr", "milk_yield_l", "ambient_temp_c", "humidity_pct",
               "accel_magnitude_g", "accel_variance", "activity_level", "source", "device_id"]
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(["cow_id", "tag_number", "name"] + columns)
    for r in rows:
        writer.writerow([cow["id"], cow["tag_number"], cow["name"]] + [r.get(col) for col in columns])

    filename = f"{cow['tag_number']}_readings_{hours}h_{time.strftime('%Y%m%d-%H%M')}.csv"
    return Response(
        buffer.getvalue(),
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# --------------------------------------------------------------------------
# Error handlers
# --------------------------------------------------------------------------
def _wants_json() -> bool:
    return request.path.startswith("/api/")


@app.errorhandler(400)
def handle_400(err):
    if _wants_json():
        return api_error(getattr(err, "description", "Bad request"), 400)
    return render_template("error.html", code=400, title="Bad request",
                           message=getattr(err, "description", "The request could not be understood."),
                           active=""), 400


@app.errorhandler(404)
def handle_404(err):
    if _wants_json():
        return api_error("Not found: no such API endpoint", 404)
    return render_template("error.html", code=404, title="Page not found",
                           message="The page you are looking for does not exist.",
                           active=""), 404


@app.errorhandler(405)
def handle_405(err):
    if _wants_json():
        return api_error("Method not allowed for this endpoint", 405)
    return render_template("error.html", code=405, title="Method not allowed",
                           message="That action is not supported on this page.", active=""), 405


@app.errorhandler(413)
def handle_413(err):
    if _wants_json():
        return api_error("Request body is too large (limit 64 KB)", 413)
    return render_template("error.html", code=413, title="Request too large",
                           message="The uploaded data is too large.", active=""), 413


@app.errorhandler(500)
def handle_500(err):
    if _wants_json():
        return api_error("Internal server error", 500)
    return render_template("error.html", code=500, title="Server error",
                           message="Something went wrong on the server. Check the console window running app.py.",
                           active=""), 500


# --------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------
def main() -> None:
    local_ip = get_local_ip()
    line = "=" * 66
    print(line)
    print("  Smart Cow Health Monitoring System")
    print(f"  Dashboard on this PC :  http://127.0.0.1:{PORT}")
    print(f"  Dashboard on LAN     :  http://{local_ip}:{PORT}")
    print(f"  ESP32 ingest URL     :  http://{local_ip}:{PORT}/api/ingest")
    print(f"  USE_SIMULATOR        :  {USE_SIMULATOR}"
          + ("  (simulating cows without a device)" if USE_SIMULATOR else "  (real sensor data only)"))
    print(line)
    app.run(host=HOST, port=PORT, debug=False, use_reloader=False, threaded=True)


if __name__ == "__main__":
    main()
