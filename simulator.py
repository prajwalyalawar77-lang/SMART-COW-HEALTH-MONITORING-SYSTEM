"""Sensor simulator: generates realistic collar data every 5 seconds.

* Normal values follow the herd ranges (temp 38.0-39.3 °C, HR 48-84 bpm,
  respiration 18-40/min, rumination 25-40 min/hr, milk 18-30 L/day).
* 1-2 cows are kept "sick" at any time with rotating episodes of fever,
  mastitis, lameness, heat stress, estrus or low rumination.
* ``generate_history`` produces the seeded 24 hours of readings (5-minute
  resolution) including a few scripted episodes so charts and alerts have
  meaningful content on first start.
* When ``USE_SIMULATOR`` is True the background thread only simulates cows
  that have NO device assigned - cows with a real ESP32 get their data from
  ``POST /api/ingest`` instead.
"""
from __future__ import annotations

import math
import random
import threading
import traceback
from datetime import datetime, timedelta

import database
import health_engine
from database import iso, utcnow

TICK_SECONDS = 5
HISTORY_HOURS = 24
HISTORY_STEP_MINUTES = 5

DISEASES = ("fever", "mastitis", "lameness", "heat_stress", "estrus", "low_rumination")

# Typical daily milk yield (L/day) per breed used to personalise cow baselines.
BREED_MILK = {
    "Holstein Friesian": (26.0, 29.3),
    "Jersey": (23.5, 27.5),
    "Gir": (20.0, 24.0),
    "Sahiwal": (19.5, 23.5),
    "Tharparkar": (20.0, 24.5),
    "Rathi": (19.5, 23.0),
    "Kankrej": (20.5, 24.5),
    "Red Sindhi": (18.8, 22.5),
}

# Seeded story line: (tag_number, disease, hours_ago_start, hours_ago_end).
# An end of 0.0 means the episode is still ongoing "now" (produces open alerts).
SCRIPTED_EPISODES = [
    ("IN-006", "fever", 5.0, 0.0),           # Bella - ongoing fever
    ("IN-008", "mastitis", 9.0, 0.0),        # Rosie - ongoing mastitis
    ("IN-002", "heat_stress", 14.0, 11.5),   # Lakshmi - afternoon heat (recovered)
    ("IN-004", "lameness", 8.0, 4.0),        # Ganga - lame, recovered
    ("IN-011", "low_rumination", 18.0, 16.0),  # Moti - digestive upset, recovered
    ("IN-009", "estrus", 21.0, 19.5),        # Shyama - estrus (recovered)
]


def clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def local_hour(when: datetime) -> float:
    """Hour of day (0-24, fractional) in the machine's local time zone."""
    lt = when.astimezone()
    return lt.hour + lt.minute / 60.0 + lt.second / 3600.0


def herd_ambient(when: datetime, rng: random.Random) -> tuple[float, float]:
    """Diurnal shed temperature/humidity: coolest ~03:00, warmest ~15:00."""
    h = local_hour(when)
    ambient = 21.0 + 7.0 * math.sin(2 * math.pi * (h - 9.0) / 24.0) + rng.gauss(0, 0.8)
    humidity = 62.0 - (ambient - 21.0) * 1.8 + rng.gauss(0, 3.0)
    return round(clamp(ambient, 8.0, 42.0), 1), round(clamp(humidity, 25.0, 95.0))


def cow_profile(cow: dict) -> dict:
    """Deterministic individual baselines so every cow behaves consistently."""
    rng = random.Random("cow-profile:" + str(cow["tag_number"]))
    lo, hi = BREED_MILK.get(cow["breed"], (19.0, 24.5))
    return {
        "milk_base": round(rng.uniform(lo, hi), 1),
        "activity_base": rng.randint(72, 132),
        "lying_base": round(rng.uniform(9.6, 12.2), 1),
        "temp_center": round(rng.uniform(38.35, 38.8), 2),
        "hr_center": rng.randint(58, 68),
        "resp_center": rng.randint(24, 30),
        "rum_center": rng.randint(29, 35),
    }


def build_reading(profile: dict, when: datetime, ambient: float, humidity: float,
                  disease: str | None, rng: random.Random) -> dict:
    """Create one reading for a cow, optionally under a disease episode."""
    h = local_hour(when)
    day = 6 <= h < 18
    act_factor = 1.18 if day else 0.84
    amb, hum = ambient, humidity

    # ---- Normal baseline values (inside the healthy ranges) ----------------
    temp = clamp(rng.gauss(profile["temp_center"] + (0.08 if day else 0.0), 0.15), 38.0, 39.3)
    act = clamp(rng.gauss(profile["activity_base"] * act_factor, 7.0), 40.0, 200.0)
    hr = clamp(rng.gauss(profile["hr_center"] + (4 if day else 0), 3.5), 48.0, 84.0)
    resp = clamp(rng.gauss(profile["resp_center"] + (amb - 21.0) * 0.35, 1.8), 18.0, 40.0)
    rum = clamp(rng.gauss(profile["rum_center"] + (2.5 if not day else 0.0), 1.6), 25.0, 40.0)
    lying = clamp(rng.gauss(profile["lying_base"] + (-0.7 if day else 0.6), 0.22), 8.0, 14.0)
    milk = clamp(rng.gauss(profile["milk_base"], 0.35), 18.0, 30.0)

    # ---- Disease modifications ---------------------------------------------
    if disease == "fever":
        temp = clamp(rng.gauss(40.0, 0.18), 39.6, 40.7)
        hr = clamp(hr + rng.gauss(15, 2.5), 70, 112)
        resp = clamp(resp + 7, 26, 52)
        rum = clamp(rng.gauss(24.0, 1.2), 21.0, 27.5)
        milk *= rng.uniform(0.82, 0.92)
        act *= 0.80
        lying = clamp(lying + 1.2, 8.0, 17.5)
    elif disease == "mastitis":
        milk = profile["milk_base"] * rng.uniform(0.55, 0.68)
        temp = clamp(rng.gauss(39.62, 0.11), 39.36, 39.95)
        hr = clamp(hr + rng.gauss(9, 2), 55, 100)
        resp = clamp(resp + 3, 20, 46)
        rum = clamp(rng.gauss(26.5, 1.0), 22.0, 30.0)
        act *= 0.85
        lying = clamp(lying + 0.6, 8.0, 15.5)
    elif disease == "lameness":
        act = max(8.0, act * rng.uniform(0.20, 0.32))
        lying = clamp(rng.gauss(profile["lying_base"] + 3.3, 0.25), 12.8, 19.0)
        rum = clamp(rng.gauss(profile["rum_center"] - 2.0, 1.2), 24.5, 36.0)
        milk *= rng.uniform(0.86, 0.94)
        hr = clamp(hr + 4, 48, 100)
    elif disease == "heat_stress":
        amb = round(clamp(rng.gauss(36.0, 1.6), 32.0, 41.0), 1)
        hum = round(clamp(rng.gauss(55.0, 5.0), 38.0, 75.0))
        resp = clamp(rng.gauss(68.0, 5.5), 56.0, 88.0)
        temp = clamp(rng.gauss(39.2, 0.1), 38.8, 39.45)  # warm but below fever alert
        hr = clamp(hr + rng.gauss(13, 2.5), 60, 115)
        rum = clamp(rng.gauss(27.0, 1.2), 22.5, 33.0)
        act *= 0.85
        milk *= rng.uniform(0.88, 0.94)
        lying = clamp(lying - 1.6, 6.2, 12.0)
    elif disease == "estrus":
        act = max(265.0, act * rng.uniform(2.4, 3.4))
        hr = clamp(hr + rng.gauss(7, 2), 55, 100)
        resp = clamp(resp + 3, 20, 46)
        rum = clamp(rng.gauss(profile["rum_center"] - 4.0, 1.3), 25.0, 35.0)
        milk *= rng.uniform(0.92, 0.97)
        lying = clamp(lying - 2.2, 6.0, 12.5)
        temp = clamp(rng.gauss(profile["temp_center"] + 0.12, 0.1), 38.1, 39.3)
    elif disease == "low_rumination":
        rum = clamp(rng.gauss(13.6, 1.8), 8.5, 17.5)
        milk *= rng.uniform(0.88, 0.94)
        act *= 0.85
        lying = clamp(lying + 0.9, 8.0, 16.0)
        resp = clamp(resp + 2, 18, 46)
        temp = clamp(rng.gauss(profile["temp_center"] + 0.1, 0.15), 38.0, 39.3)

    return {
        "body_temp_c": round(temp, 1),
        "heart_rate_bpm": int(round(hr)),
        "respiration_rate": int(round(resp)),
        "rumination_min_per_hr": int(round(rum)),
        "activity_steps_per_hr": int(round(act)),
        "lying_time_hr": round(lying, 1),
        "milk_yield_l": round(milk, 1),
        "ambient_temp_c": round(amb, 1),
        "humidity_pct": int(round(hum)),
        "source": "simulator",
        "hr_valid": 1,
    }


class Simulator(threading.Thread):
    """Background thread: one simulated reading per eligible cow every 5 s."""

    def __init__(self, enabled: bool = False, tick_seconds: int = TICK_SECONDS):
        super().__init__(name="cow-simulator", daemon=True)
        self.enabled = enabled
        self.tick_seconds = tick_seconds
        self._stop_event = threading.Event()
        self.rng = random.Random()
        self.episodes: dict[int, dict] = {}   # cow_id -> {disease, started_at, ends_at}
        self.profiles: dict[str, dict] = {}   # tag_number -> profile
        self._target_sick = 1

    # -- thread loop ---------------------------------------------------------
    def run(self) -> None:
        while not self._stop_event.is_set():
            if self.enabled:
                try:
                    self.tick()
                except Exception:  # keep the thread alive whatever happens
                    traceback.print_exc()
            self._stop_event.wait(self.tick_seconds)

    def stop(self) -> None:
        self._stop_event.set()

    # -- one simulation step -------------------------------------------------
    def tick(self, now: datetime | None = None) -> None:
        now = (now or utcnow()).replace(microsecond=0)
        ts = iso(now)
        with database.get_conn() as conn:
            cows = [dict(r) for r in conn.execute("SELECT * FROM cows ORDER BY id").fetchall()]
            with_device = database.cows_with_devices(conn)
            eligible = [c for c in cows if c["id"] not in with_device]
            self._advance_episodes(eligible, now)
            ambient, humidity = herd_ambient(now, self.rng)
            for cow in eligible:
                tag = cow["tag_number"]
                if tag not in self.profiles:
                    self.profiles[tag] = cow_profile(cow)
                ep = self.episodes.get(cow["id"])
                reading = build_reading(self.profiles[tag], now, ambient, humidity,
                                        ep["disease"] if ep else None, self.rng)
                database.insert_reading(conn, cow["id"], ts, reading)
                health_engine.evaluate_reading(conn, cow["id"], reading, ts)

    def _advance_episodes(self, eligible: list[dict], now: datetime) -> None:
        """Recover finished episodes and start new ones to keep 1-2 cows sick."""
        eligible_ids = {c["id"] for c in eligible}
        by_id = {c["id"]: c for c in eligible}

        for cow_id in list(self.episodes):
            ep = self.episodes[cow_id]
            if cow_id not in eligible_ids:
                # Cow got a real device (or was removed): simulator lets go of it.
                self.episodes.pop(cow_id)
            elif now >= ep["ends_at"]:
                self.episodes.pop(cow_id)
                cow = by_id[cow_id]
                print(f"[simulator] {cow['tag_number']} {cow['name']} recovered from {ep['disease']}")

        if not eligible_ids:
            return
        if not self.episodes:
            # Roll a fresh target of 1-2 sick cows whenever everyone is healthy.
            self._target_sick = min(self.rng.choice([1, 2]), len(eligible_ids))
        healthy = [cid for cid in eligible_ids if cid not in self.episodes]
        self.rng.shuffle(healthy)
        while len(self.episodes) < self._target_sick and healthy:
            cow_id = healthy.pop()
            disease = self.rng.choice(DISEASES)
            minutes = self.rng.uniform(8, 20)
            self.episodes[cow_id] = {
                "disease": disease,
                "started_at": now,
                "ends_at": now + timedelta(minutes=minutes),
            }
            cow = by_id[cow_id]
            print(f"[simulator] {cow['tag_number']} {cow['name']}: {disease} episode "
                  f"started (~{minutes:.0f} min)")


# --------------------------------------------------------------------------
# Seeding: 24 hours of history at 5-minute resolution
# --------------------------------------------------------------------------
def generate_history(now: datetime | None = None, hours: int = HISTORY_HOURS,
                     step_minutes: int = HISTORY_STEP_MINUTES) -> None:
    """Fill sensor_readings with 24h of realistic history for every cow.

    Runs once on first start (when the cows table was just seeded). The last
    2 hours are passed through the health engine so currently-sick cows have a
    score/status and open alerts immediately.
    """
    now = (now or utcnow()).replace(microsecond=0)
    rng = random.Random(20261216)
    start = now - timedelta(hours=hours)
    steps = int(hours * 60 / step_minutes)

    with database.get_conn() as conn:
        cows = [dict(r) for r in conn.execute("SELECT * FROM cows ORDER BY id").fetchall()]

    # Scripted episodes keyed by tag number.
    episodes: dict[str, tuple[str, datetime, datetime]] = {}
    for tag, disease, start_ago, end_ago in SCRIPTED_EPISODES:
        ep_start = now - timedelta(hours=start_ago)
        ep_end = now + timedelta(days=1) if end_ago == 0 else now - timedelta(hours=end_ago)
        episodes[tag] = (disease, ep_start, ep_end)

    per_cow: dict[int, list[tuple[datetime, dict]]] = {}
    for cow in cows:
        profile = cow_profile(cow)
        ep = episodes.get(cow["tag_number"])
        rows = []
        for i in range(steps + 1):
            t = start + timedelta(minutes=i * step_minutes)
            disease = ep[0] if ep and ep[1] <= t <= ep[2] else None
            ambient, humidity = herd_ambient(t, rng)
            rows.append((t, build_reading(profile, t, ambient, humidity, disease, rng)))
        per_cow[cow["id"]] = rows

    eval_from = now - timedelta(hours=2)  # only recent history raises alerts
    with database.get_conn() as conn:
        for cow_id, rows in per_cow.items():
            for t, reading in rows:
                database.insert_reading(conn, cow_id, iso(t), reading)
        for cow_id, rows in per_cow.items():
            for t, reading in rows:
                if t >= eval_from:
                    health_engine.evaluate_reading(conn, cow_id, reading, iso(t))

    total = sum(len(rows) for rows in per_cow.values())
    print(f"[seed] inserted {total} historical readings for {len(per_cow)} cows")
