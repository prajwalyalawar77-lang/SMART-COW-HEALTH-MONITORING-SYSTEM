"""Health scoring and alert rules for the Smart Cow Health Monitoring System.

Overview
--------
* Every metric has a normal band (score 100) that falls to 50 at its "warn"
  limit and to 0 at its "fail" limit (piecewise linear, see ``band_score``).
* Milk yield and activity are additionally compared with the cow's own recent
  baseline (median of older readings) so a 35% milk drop or a lame cow are
  caught even when the absolute value is still inside the population range.
* The 0-100 health score is the weighted average of the metric sub-scores,
  multiplied by a safeguard (0.6 - 1.0) so that one severely abnormal metric
  pulls the cow out of "Healthy" on its own.
* Alert rules turn the same deviations into plain-language alerts with a
  suggested action. ``database.upsert_alert`` de-duplicates open alerts.

Heart rate with a signal quality below ``HR_MIN_SIGNAL_QUALITY`` is treated as
invalid: it is ignored by the score and never triggers an alert.
"""
from __future__ import annotations

import sqlite3

import database

# A heart-rate sample needs at least this signal quality (0-1) to be trusted.
HR_MIN_SIGNAL_QUALITY = 0.5

# Scoring bands per metric. All limits are inclusive for the normal band.
#   low..high       -> sub-score 100
#   warn_low..low   -> 50..100 (below warn_low it falls towards fail_low -> 0)
#   high..warn_high -> 100..50 (above warn_high it falls towards fail_high -> 0)
METRICS: dict[str, dict] = {
    "body_temp_c": {
        "label": "Body temperature", "unit": "°C", "weight": 0.22,
        "low": 38.0, "high": 39.3, "warn_low": 37.7, "fail_low": 37.0,
        "warn_high": 39.5, "fail_high": 40.3,
    },
    "heart_rate_bpm": {
        "label": "Heart rate", "unit": "bpm", "weight": 0.12,
        "low": 48, "high": 84, "warn_low": 42, "fail_low": 30,
        "warn_high": 95, "fail_high": 125,
    },
    "respiration_rate": {
        "label": "Respiration", "unit": "breaths/min", "weight": 0.12,
        "low": 18, "high": 40, "warn_low": 14, "fail_low": 8,
        "warn_high": 50, "fail_high": 80,
    },
    "rumination_min_per_hr": {
        "label": "Rumination", "unit": "min/hr", "weight": 0.18,
        "low": 25, "high": 40, "warn_low": 20, "fail_low": 10,
        "warn_high": 48, "fail_high": 65,
    },
    "activity_steps_per_hr": {
        "label": "Activity", "unit": "steps/hr", "weight": 0.12,
        "low": 40, "high": 200, "warn_low": 25, "fail_low": 10,
        "warn_high": 300, "fail_high": 450,
    },
    "lying_time_hr": {
        "label": "Lying time", "unit": "hr/day", "weight": 0.08,
        "low": 8, "high": 14, "warn_low": 6, "fail_low": 3,
        "warn_high": 16, "fail_high": 19,
    },
    "milk_yield_l": {
        "label": "Milk yield", "unit": "L/day", "weight": 0.16,
        "low": 18, "high": 30, "warn_low": 15, "fail_low": 8,
        "warn_high": 36, "fail_high": 45,
    },
}

# Status thresholds (lower bound inclusive).
STATUS_BANDS = ((80, "Healthy"), (60, "Watch"), (40, "At Risk"), (0, "Critical"))

# Metrics whose score also considers the cow's own baseline.
BASELINE_METRICS = ("milk_yield_l", "activity_steps_per_hr")


def status_for_score(score: float | None) -> str:
    """Map a 0-100 score to its status label."""
    if score is None:
        return "No Data"
    for lower, label in STATUS_BANDS:
        if score >= lower:
            return label
    return "Critical"


def public_thresholds() -> dict:
    """Threshold table with weights/labels, safe to send to the browser."""
    return {k: dict(v) for k, v in METRICS.items()}


# --------------------------------------------------------------------------
# Sub-scores
# --------------------------------------------------------------------------
def band_score(value: float, spec: dict) -> float:
    """Piecewise-linear sub-score (0-100) for one metric value."""
    if spec["low"] <= value <= spec["high"]:
        return 100.0
    if value < spec["low"]:
        span = spec["warn_low"] - spec["fail_low"]
        return max(0.0, min(50.0, 50.0 * (value - spec["fail_low"]) / span))
    span = spec["fail_high"] - spec["warn_high"]
    return max(0.0, min(50.0, 50.0 * (spec["fail_high"] - value) / span))


def relative_cap(metric: str, value: float, baseline: float | None) -> float | None:
    """Upper limit on a sub-score imposed by deviation from the cow's baseline.

    Returns None when there is no baseline or no relative deviation.
    """
    if not baseline or baseline <= 0:
        return None
    ratio = value / baseline
    if metric == "milk_yield_l":
        # 25% drop -> no cap; 40% drop -> 50; 55%+ drop -> 0.
        if ratio < 0.75:
            return max(0.0, min(100.0, 100.0 * (ratio - 0.45) / 0.30))
        return None
    if metric == "activity_steps_per_hr":
        # Activity collapse: 45%+ drop -> no cap; 65% drop -> 50; 85%+ drop -> 0.
        if ratio < 0.55:
            return max(0.0, min(100.0, 100.0 * (ratio - 0.15) / 0.40))
        # Activity spike (restlessness / estrus): 2x normal -> no cap, falling 70 per extra x.
        if ratio > 2.0:
            return max(0.0, 100.0 - (ratio - 2.0) * 70.0)
    return None


def is_hr_valid(reading: dict) -> bool:
    """True only when a heart-rate sample exists and its signal quality is trusted."""
    if reading.get("heart_rate_bpm") is None:
        return False
    if reading.get("hr_valid") is not None and not reading.get("hr_valid"):
        return False
    quality = reading.get("hr_signal_quality")
    if quality is not None and float(quality) < HR_MIN_SIGNAL_QUALITY:
        return False
    return True


def compute_baselines(conn: sqlite3.Connection, cow_id: int, at_ts: str) -> dict:
    """Baseline (median of older readings) for the baseline-relative metrics."""
    return {
        metric: database.baseline_value(conn, cow_id, metric, at_ts)
        for metric in BASELINE_METRICS
    }


def compute_score(reading: dict, baselines: dict) -> dict:
    """Weighted 0-100 health score from the deviations of all available metrics.

    Missing metrics (NULL) and invalid heart-rate samples are skipped and their
    weight is redistributed over the remaining metrics.
    """
    subscores: dict[str, float] = {}
    skipped: list[str] = []
    for metric, spec in METRICS.items():
        value = reading.get(metric)
        if value is None:
            skipped.append(metric)
            continue
        if metric == "heart_rate_bpm" and not is_hr_valid(reading):
            skipped.append(metric)
            continue
        score = band_score(float(value), spec)
        if metric in BASELINE_METRICS:
            cap = relative_cap(metric, float(value), baselines.get(metric))
            if cap is not None:
                score = min(score, cap)
        subscores[metric] = round(score, 1)

    if not subscores:
        return {"score": None, "status": "No Data", "subscores": {}, "skipped": skipped,
                "weighted_average": None, "safeguard": None}

    total_weight = sum(METRICS[m]["weight"] for m in subscores)
    weighted = sum(METRICS[m]["weight"] * s for m, s in subscores.items()) / total_weight
    worst = min(subscores.values())
    # One severely abnormal metric caps the total score at 60% of the weighted
    # average; when every metric is fine the safeguard is 1.0 (no effect).
    safeguard = 0.6 + 0.4 * (worst / 100.0)
    score = round(max(0.0, min(100.0, weighted * safeguard)), 1)
    return {
        "score": score,
        "status": status_for_score(score),
        "subscores": subscores,
        "skipped": skipped,
        "weighted_average": round(weighted, 1),
        "safeguard": round(safeguard, 3),
    }


# --------------------------------------------------------------------------
# Alert rules
# --------------------------------------------------------------------------
def evaluate_conditions(reading: dict, baselines: dict) -> list[dict]:
    """Apply the alert rules to one reading.

    Each returned dict has: type, severity (info/warning/critical), message
    (what is wrong + suggested action) and action (short recommendation used
    on the cow detail page).
    """
    conditions: list[dict] = []
    temp = reading.get("body_temp_c")
    hr = reading.get("heart_rate_bpm")
    resp = reading.get("respiration_rate")
    rum = reading.get("rumination_min_per_hr")
    act = reading.get("activity_steps_per_hr")
    lying = reading.get("lying_time_hr")
    milk = reading.get("milk_yield_l")
    ambient = reading.get("ambient_temp_c")
    base_milk = baselines.get("milk_yield_l")
    base_act = baselines.get("activity_steps_per_hr")

    # --- Mastitis: sharp milk drop together with a slight fever -------------
    # Checked before the fever rule so a mastitis case raises one specific
    # alert ("possible mastitis ...") instead of a second generic fever alert.
    mastitis = None
    if milk is not None and base_milk and temp is not None:
        ratio = float(milk) / float(base_milk)
        if ratio <= 0.75 and temp >= 39.3:
            drop_pct = round((1 - ratio) * 100)
            severe = ratio <= 0.60 or temp >= 39.8
            mastitis = {
                "type": "mastitis",
                "severity": "critical" if severe else "warning",
                "message": (f"Possible mastitis: milk down {drop_pct}% ({milk:.1f} L vs "
                            f"{base_milk:.1f} L normal) with a slight fever ({temp:.1f} °C). "
                            "Strip-test all quarters, isolate the cow and call the vet."),
                "action": "Strip-test each quarter for clots, discard abnormal milk, isolate the cow and start vet-prescribed treatment.",
            }
            conditions.append(mastitis)

    # --- Fever / hypothermia ------------------------------------------------
    if temp is not None:
        if mastitis is None and temp >= 40.2:
            conditions.append({
                "type": "fever", "severity": "critical",
                "message": (f"Possible severe fever ({temp:.1f} °C, normal 38.0-39.3). "
                            "Isolate the cow, start cooling and call the vet now."),
                "action": "Isolate the cow, cool her with lukewarm water, offer fluids and call the vet immediately.",
            })
        elif mastitis is None and temp >= 39.5:
            conditions.append({
                "type": "fever", "severity": "warning",
                "message": (f"Possible fever ({temp:.1f} °C, normal 38.0-39.3). "
                            "Isolate the cow and call the vet if it stays high for 2 readings."),
                "action": "Isolate the cow, recheck temperature in 30 minutes and call the vet if it remains above 39.5 °C.",
            })
        elif temp < 37.5:
            conditions.append({
                "type": "low_temperature", "severity": "warning",
                "message": (f"Low body temperature ({temp:.1f} °C, normal 38.0-39.3). "
                            "Check for hypothermia or shock; keep the cow warm and consult the vet."),
                "action": "Move the cow to a dry, draft-free pen, provide warm water and consult the vet.",
            })

    # --- Lameness: activity collapse (vs. own baseline), more lying time ----
    if act is not None and base_act:
        ratio = float(act) / float(base_act)
        if (ratio <= 0.40 and base_act - act >= 15) or act < 20:
            drop_pct = round((1 - ratio) * 100)
            severe = ratio <= 0.20 or act < 12
            lying_note = f" and lying time up to {lying:.1f} h/day" if lying and lying >= 13 else ""
            conditions.append({
                "type": "lameness",
                "severity": "critical" if severe else "warning",
                "message": (f"Possible lameness: activity down {drop_pct}% ({act:.0f} vs "
                            f"{base_act:.0f} steps/hr){lying_note}. Check gait and hooves, "
                            "move to a soft-bedded pen and call the vet or hoof trimmer."),
                "action": "Observe gait, examine hooves for heat/swelling, move to a soft-bedded hospital pen and arrange a vet or trimmer visit.",
            })

    # --- Heat stress: panting + hot environment -----------------------------
    if resp is not None:
        hot_ambient = ambient is not None and ambient >= 28
        hot_alone = ambient is None and resp >= 55  # no ambient sensor: rely on respiration
        if resp >= 50 and (hot_ambient or (hot_alone and resp >= 55)):
            severe = resp >= 70 or (ambient is not None and ambient >= 38)
            env = f" at {ambient:.0f} °C ambient" if ambient is not None else ""
            conditions.append({
                "type": "heat_stress",
                "severity": "critical" if severe else "warning",
                "message": (f"Heat stress: respiration {resp:.0f}/min{env} (normal 18-40). "
                            "Move the cow to shade, use fans/sprinklers and provide cool water."),
                "action": "Move the cow to shade, switch on fans or sprinklers, give unlimited cool water and offer electrolytes.",
            })

    # --- Estrus: clear activity spike with normal temperature ---------------
    if act is not None and base_act:
        ratio = float(act) / float(base_act)
        if ratio >= 2.0 and act >= 250 and (temp is None or temp < 39.5):
            conditions.append({
                "type": "estrus", "severity": "info",
                "message": (f"Possible estrus: activity {ratio:.1f}x normal ({act:.0f} vs "
                            f"{base_act:.0f} steps/hr). Watch for standing heat and note "
                            "the time for AI."),
                "action": "Watch for standing heat, record the onset time and plan insemination (best around 12-18 h after onset).",
            })

    # --- Low rumination: digestive upset ------------------------------------
    if rum is not None:
        if rum < 12:
            conditions.append({
                "type": "low_rumination", "severity": "critical",
                "message": (f"Low rumination ({rum:.0f} min/hr, normal 25-40). Possible "
                            "digestive upset (acidosis/indigestion). Call the vet, review "
                            "the ration and offer long fibre."),
                "action": "Call the vet, remove the concentrate feed, offer long fibre and fresh water, and monitor rumination closely.",
            })
        elif rum < 20:
            conditions.append({
                "type": "low_rumination", "severity": "warning",
                "message": (f"Low rumination ({rum:.0f} min/hr, normal 25-40). Watch for "
                            "digestive upset; check feed intake and add fibre."),
                "action": "Check feed intake and dung consistency, add long fibre to the ration and recheck rumination in a few hours.",
            })

    # --- Heart rate (valid samples only) ------------------------------------
    if is_hr_valid(reading):
        quality = reading.get("hr_signal_quality")
        q_note = f", signal quality {float(quality):.2f}" if quality is not None else ""
        if hr > 120:
            conditions.append({
                "type": "heart_rate", "severity": "critical",
                "message": (f"Very high heart rate ({hr:.0f} bpm{q_note}, normal 48-84). "
                            "Check for fever, pain or heat stress and call the vet."),
                "action": "Recheck the cow for fever, pain or heat stress, keep her calm and call the vet.",
            })
        elif hr > 100:
            conditions.append({
                "type": "heart_rate", "severity": "warning",
                "message": (f"Elevated heart rate ({hr:.0f} bpm{q_note}, normal 48-84). "
                            "Recheck in 15 minutes; check for fever, pain or stress."),
                "action": "Let the cow rest, recheck heart rate in 15 minutes and look for signs of pain, fever or stress.",
            })
        elif hr < 40:
            conditions.append({
                "type": "heart_rate", "severity": "warning",
                "message": (f"Low heart rate ({hr:.0f} bpm{q_note}, normal 48-84). Check for "
                            "hypothermia, weakness or electrolyte imbalance; consult the vet."),
                "action": "Check temperature and hydration, keep the cow warm and consult the vet.",
            })

    return conditions


# --------------------------------------------------------------------------
# Combined evaluation (used by simulator, ingest and seeding)
# --------------------------------------------------------------------------
def evaluate_reading(conn: sqlite3.Connection, cow_id: int, reading: dict,
                     reading_ts: str) -> dict:
    """Score one reading, raise de-duplicated alerts and cache the status on the cow.

    ``conn`` is an open database connection; the caller controls the transaction.
    """
    baselines = compute_baselines(conn, cow_id, reading_ts)
    score = compute_score(reading, baselines)
    conditions = evaluate_conditions(reading, baselines)

    created: list[int] = []
    for cond in conditions:
        alert_id = database.upsert_alert(
            conn, cow_id, reading_ts, cond["severity"], cond["type"], cond["message"]
        )
        if alert_id is not None:
            created.append(alert_id)

    conn.execute(
        "UPDATE cows SET status = ?, health_score = ?, status_updated_at = ? WHERE id = ?",
        (score["status"], score["score"], reading_ts, cow_id),
    )
    return {
        "score": score["score"],
        "status": score["status"],
        "subscores": score["subscores"],
        "skipped": score["skipped"],
        "baselines": baselines,
        "conditions": conditions,
        "alert_ids": created,
    }


def recommendations_for(reading: dict | None, conditions: list[dict],
                        skipped: list[str]) -> list[dict]:
    """Build the recommendation list shown on the cow detail page."""
    recs = [{"severity": c["severity"], "type": c["type"], "text": c["action"]} for c in conditions]
    if "heart_rate_bpm" in skipped and reading and reading.get("heart_rate_bpm") is None \
            and reading.get("hr_signal_quality") is not None:
        recs.append({
            "severity": "info", "type": "hr_signal",
            "text": ("Heart-rate signal quality was too low on the last reading, so heart rate "
                     "was skipped in scoring. Check the sensor contact and battery."),
        })
    if not recs:
        recs.append({
            "severity": "ok", "type": "routine",
            "text": "All monitored parameters are within normal ranges. Continue routine monitoring and record any changes in behaviour or appetite.",
        })
    return recs
