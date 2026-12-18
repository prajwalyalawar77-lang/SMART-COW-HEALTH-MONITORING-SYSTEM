#!/usr/bin/env python3
"""End-to-end check for POST /api/ingest using only the Python standard library.

Usage:
    python test_ingest.py                     # server at http://127.0.0.1:5000
    python test_ingest.py http://192.168.1.20:5000
    python test_ingest.py --device-id COW-002

The script registers device COW-001 (if missing), assigns it to the first cow
in the herd when unassigned, then sends a mix of valid and invalid packets and
verifies the server accepts / rejects each one correctly. Exit code 0 = all
checks passed, 1 = a check failed, 2 = could not reach the server or set up.
"""
import json
import sys
import urllib.error
import urllib.request

DEFAULT_BASE = "http://127.0.0.1:5000"
DEFAULT_DEVICE = "COW-001"
TIMEOUT_S = 10


def http_json(method, url, body=None):
    """Send an HTTP request and return (status_code, parsed_json_or_text).

    HTTP error responses (4xx/5xx) are returned, not raised; connection
    problems raise urllib.error.URLError so the caller can report them.
    """
    headers = {"Accept": "application/json"}
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:
            raw = response.read().decode("utf-8", "replace")
            status = response.status
    except urllib.error.HTTPError as err:
        raw = err.read().decode("utf-8", "replace")
        status = err.code
    try:
        return status, json.loads(raw)
    except ValueError:
        return status, raw


def parse_args(argv):
    base = DEFAULT_BASE
    device_id = DEFAULT_DEVICE
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg in ("-h", "--help"):
            print(__doc__)
            raise SystemExit(0)
        if arg == "--device-id" and i + 1 < len(argv):
            device_id = argv[i + 1].strip().upper()
            i += 2
            continue
        if arg.startswith("http://") or arg.startswith("https://"):
            base = arg.rstrip("/")
            i += 1
            continue
        print("Unknown argument: %s (try --help)" % arg)
        raise SystemExit(2)
    return base, device_id


def main(argv):
    base, device_id = parse_args(argv)
    print("Testing ingest endpoint at %s with device %s" % (base, device_id))
    print()

    # ------------------------------------------------------------------ setup
    print("== Setup ==")
    try:
        status, cows_resp = http_json("GET", base + "/api/cows")
    except urllib.error.URLError as err:
        print("  ERROR  Cannot reach the server (%s)." % err)
        print("         Start it first in another terminal:  python app.py")
        return 2
    if status != 200 or not isinstance(cows_resp, dict):
        print("  ERROR  GET /api/cows returned %s: %s" % (status, cows_resp))
        return 2
    cows = cows_resp.get("cows", [])
    if not cows:
        print("  ERROR  No cows in the herd. Add one on the Add Cow page first.")
        return 2

    status, devices_resp = http_json("GET", base + "/api/devices")
    if status != 200 or not isinstance(devices_resp, dict):
        print("  ERROR  GET /api/devices returned %s: %s" % (status, devices_resp))
        return 2
    devices = devices_resp.get("devices", [])
    device = next((d for d in devices if str(d.get("device_id", "")).upper() == device_id), None)

    if device is None:
        status, created = http_json("POST", base + "/api/devices",
                                    {"device_id": device_id, "cow_id": cows[0]["id"]})
        if status != 201 or not isinstance(created, dict):
            print("  ERROR  Could not register device %s: HTTP %s %s" % (device_id, status, created))
            return 2
        device = created["device"]
        print("  Registered device %s and assigned it to %s (%s)." %
              (device_id, device.get("tag_number"), device.get("cow_name")))
    elif device.get("cow_id") is None:
        status, assigned = http_json("POST", base + "/api/devices/%s/assign" % device["id"],
                                     {"cow_id": cows[0]["id"]})
        if status != 200 or not isinstance(assigned, dict):
            print("  ERROR  Device %s exists but could not be assigned: HTTP %s %s" % (device_id, status, assigned))
            return 2
        device = assigned["device"]
        print("  Assigned existing device %s to %s (%s)." %
              (device_id, device.get("tag_number"), device.get("cow_name")))
    else:
        print("  Using existing device %s assigned to %s (%s)." %
              (device_id, device.get("tag_number"), device.get("cow_name")))

    api_key = device["api_key"]
    cow_id = device["cow_id"]
    print("  Device id %s, cow id %s, API key %s..." % (device["id"], cow_id, api_key[:10]))
    print()

    results = []

    def check(label, condition, detail=""):
        results.append(bool(condition))
        line = "  [%s] %s" % ("PASS" if condition else "FAIL", label)
        if detail and not condition:
            line += "\n         -> " + str(detail)[:300]
        print(line)
        return bool(condition)

    def post(packet):
        return http_json("POST", base + "/api/ingest", packet)

    # ------------------------------------------------------- valid packets
    print("== Valid packets ==")

    # 1. The example packet from the project brief (sensor values + nulls).
    status, resp = post({
        "device_id": device_id, "api_key": api_key,
        "body_temp_c": 38.6, "heart_rate_bpm": 72, "activity_steps_per_hr": 120,
        "accel_magnitude_g": 1.05, "accel_variance": 0.08,
        "ambient_temp_c": None, "humidity_pct": None,
    })
    first_ts = None
    first_id = None
    ok = check("example packet accepted (HTTP 201)", status == 201, "HTTP %s: %s" % (status, resp))
    if ok and isinstance(resp, dict):
        saved = resp.get("stored", {})
        first_id = resp.get("reading_id")
        first_ts = resp.get("timestamp")
        check("explicit steps 120 kept as sent", saved.get("activity_steps_per_hr") == 120, saved)
        check("accel_variance 0.08 classed as 'Active'", saved.get("activity_level") == "Active", resp.get("derived"))
        check("null ambient_temp_c / humidity_pct stored as NULL, not faked",
              saved.get("ambient_temp_c") is None and saved.get("humidity_pct") is None, saved)
        check("heart rate valid with good signal (72 bpm)",
              resp.get("heart_rate_valid") is True and saved.get("heart_rate_bpm") == 72, saved)
        check("first accel sample: lying/rumination stay NULL while warming up (window < 3)",
              saved.get("lying_time_hr") is None and saved.get("rumination_min_per_hr") is None, saved)
        health = resp.get("health", {})
        print("         cow %s -> score %s, status %s" %
              (resp.get("cow", {}).get("tag_number"), health.get("score"), health.get("status")))

    # 2. Sparse accel-only packet: only temperature, heart rate and raw accelerometer data.
    sparse = {
        "device_id": device_id, "api_key": api_key,
        "body_temp_c": 38.7, "heart_rate_bpm": 70,
        "accel_magnitude_g": 1.0, "accel_variance": 0.012,
    }
    status, resp = post(sparse)
    ok = check("sparse accel-only packet accepted (HTTP 201)", status == 201, "HTTP %s: %s" % (status, resp))
    if ok and isinstance(resp, dict):
        saved = resp.get("stored", {})
        check("accel_variance 0.012 classed as 'Standing'", saved.get("activity_level") == "Standing", saved)
        check("second accel sample: estimates still NULL (warming up)",
              saved.get("lying_time_hr") is None and saved.get("rumination_min_per_hr") is None
              and saved.get("activity_steps_per_hr") is None, saved)
        check("milk_yield_l / respiration_rate not sent -> stored as NULL, not faked",
              saved.get("milk_yield_l") is None and saved.get("respiration_rate") is None, saved)

    # 3. Third accel sample completes the warm-up: derived metrics appear.
    status, resp = post(sparse)
    lying_after_standing = None
    ok = check("third accel sample accepted (HTTP 201)", status == 201, "HTTP %s: %s" % (status, resp))
    if ok and isinstance(resp, dict):
        saved = resp.get("stored", {})
        derived = resp.get("derived", {})
        lying_after_standing = saved.get("lying_time_hr")
        check("after 3 samples: lying + rumination + steps are estimated from the accel window",
              derived.get("lying_time_hr_estimated") is True
              and derived.get("rumination_min_per_hr_estimated") is True
              and derived.get("activity_steps_per_hr_estimated") is True
              and saved.get("lying_time_hr") is not None
              and saved.get("rumination_min_per_hr") is not None
              and saved.get("activity_steps_per_hr") is not None, "%s / %s" % (derived, saved))
        steps_est = saved.get("activity_steps_per_hr")
        check("window-averaged steps estimate lands in a sane range (40-200/hr)",
              steps_est is not None and 40 <= steps_est <= 200, steps_est)
        check("rumination estimate for chewing-like variance is in the normal range (20-45 min/hr)",
              saved.get("rumination_min_per_hr") is not None and 20 <= saved.get("rumination_min_per_hr") <= 45,
              saved.get("rumination_min_per_hr"))

    # 4. Two lying packets (low variance) -> rolling window shifts towards lying.
    lying_now = None
    lying_status = None
    lying_level = None
    for _ in range(2):
        lying_status, resp = post({
            "device_id": device_id, "api_key": api_key,
            "body_temp_c": 38.6, "heart_rate_bpm": 68,
            "accel_magnitude_g": 1.0, "accel_variance": 0.004,
        })
        if lying_status == 201 and isinstance(resp, dict):
            lying_now = resp.get("stored", {}).get("lying_time_hr")
            lying_level = resp.get("stored", {}).get("activity_level")
    check("lying packet (variance 0.004) accepted and classed 'Lying'",
          lying_status == 201 and lying_level == "Lying", "HTTP %s, level %s" % (lying_status, lying_level))
    check("lying_time_hr estimate rises as lying samples accumulate",
          lying_after_standing is not None and lying_now is not None and lying_now > lying_after_standing,
          "%s h -> %s h" % (lying_after_standing, lying_now))

    # 5. Low heart-rate signal quality: HR is skipped, never stored, never alerts.
    status, resp = post({
        "device_id": device_id, "api_key": api_key,
        "body_temp_c": 38.5, "hr_signal_quality": 0.2,
    })
    low_ts = resp.get("timestamp") if isinstance(resp, dict) else None
    ok = check("low-signal packet accepted without heart_rate_bpm (HTTP 201)",
               status == 201, "HTTP %s: %s" % (status, resp))
    if ok and isinstance(resp, dict):
        saved = resp.get("stored", {})
        check("heart_rate_valid is false and heart_rate_bpm stored as NULL",
              resp.get("heart_rate_valid") is False and saved.get("heart_rate_bpm") is None, resp)
        status_a, alerts_resp = http_json(
            "GET", "%s/api/alerts?cow_id=%s&resolved=0&limit=200" % (base, cow_id))
        alerts = alerts_resp.get("alerts", []) if isinstance(alerts_resp, dict) else []
        hr_alerts = [a for a in alerts if a.get("type") == "heart_rate" and a.get("timestamp") == low_ts]
        check("low-signal heart rate did not raise a heart_rate alert", status_a == 200 and not hr_alerts, hr_alerts)

    # None of the normal packets above should have raised condition alerts.
    status_a, all_alerts = http_json("GET", "%s/api/alerts?cow_id=%s&resolved=all&limit=200" % (base, cow_id))
    alerts = all_alerts.get("alerts", []) if isinstance(all_alerts, dict) else []
    spurious = [a for a in alerts if first_ts and a.get("timestamp", "") >= first_ts
                and a.get("type") in ("lameness", "low_rumination", "heart_rate", "fever", "mastitis")]
    check("normal-activity packets raised no lameness / rumination / heart-rate alerts",
          status_a == 200 and not spurious, [(a.get("type"), a.get("severity")) for a in spurious])
    print()

    # ------------------------------------------------- invalid / rejected
    print("== Rejected packets (validation and security) ==")
    valid_body = {"body_temp_c": 38.6, "heart_rate_bpm": 72}

    status, resp = post(dict(valid_body, device_id=device_id, api_key="definitely-wrong"))
    check("wrong API key rejected (HTTP 401)", status == 401, "HTTP %s: %s" % (status, resp))

    status, resp = post(dict(valid_body, device_id=device_id))
    details = resp.get("details", {}) if isinstance(resp, dict) else {}
    check("missing api_key rejected (HTTP 400)", status == 400 and "api_key" in details, "HTTP %s: %s" % (status, resp))

    status, resp = post({"device_id": "NO-SUCH-DEVICE", "api_key": "x", "body_temp_c": 38.6, "heart_rate_bpm": 72})
    check("unknown device_id rejected (HTTP 404)", status == 404, "HTTP %s: %s" % (status, resp))

    status, resp = post({"device_id": device_id, "api_key": api_key, "body_temp_c": 55, "heart_rate_bpm": 72})
    details = resp.get("details", {}) if isinstance(resp, dict) else {}
    check("body_temp_c 55 out of range rejected (HTTP 400)", status == 400 and "body_temp_c" in details,
          "HTTP %s: %s" % (status, resp))

    status, resp = post({"device_id": device_id, "api_key": api_key, "body_temp_c": 38.6, "heart_rate_bpm": 300})
    details = resp.get("details", {}) if isinstance(resp, dict) else {}
    check("heart_rate_bpm 300 out of range rejected (HTTP 400)", status == 400 and "heart_rate_bpm" in details,
          "HTTP %s: %s" % (status, resp))

    status, resp = post({"device_id": device_id, "api_key": api_key, "heart_rate_bpm": 72})
    details = resp.get("details", {}) if isinstance(resp, dict) else {}
    check("missing body_temp_c rejected (HTTP 400)", status == 400 and "body_temp_c" in details,
          "HTTP %s: %s" % (status, resp))

    status, resp = post({"device_id": device_id, "api_key": api_key, "body_temp_c": 38.6})
    details = resp.get("details", {}) if isinstance(resp, dict) else {}
    check("missing heart_rate_bpm without low-signal flag rejected (HTTP 400)",
          status == 400 and "heart_rate_bpm" in details, "HTTP %s: %s" % (status, resp))
    print()

    # ------------------------------------------------------ stored state
    print("== Stored state ==")
    if first_id is not None:
        status, readings_resp = http_json("GET", "%s/api/cows/%s/readings?hours=1" % (base, cow_id))
        rows = readings_resp.get("readings", []) if isinstance(readings_resp, dict) else []
        found = next((r for r in rows if r.get("id") == first_id), None)
        check("accepted reading visible in GET /api/cows/<id>/readings",
              found is not None and found.get("source") == "ingest"
              and found.get("ambient_temp_c") is None and found.get("device_id") == device_id, found)
    else:
        check("accepted reading visible in GET /api/cows/<id>/readings", False, "first packet was not stored")

    status, devices_resp = http_json("GET", base + "/api/devices")
    devs = devices_resp.get("devices", []) if isinstance(devices_resp, dict) else []
    dev_row = next((d for d in devs if str(d.get("device_id", "")).upper() == device_id), None)
    check("device now shows online with a fresh last_seen timestamp",
          bool(dev_row and dev_row.get("online") and dev_row.get("last_seen")), dev_row)
    print()

    passed = sum(1 for r in results if r)
    total = len(results)
    print("Result: %d/%d checks passed." % (passed, total))
    if passed == total:
        print("Ingest endpoint works. Open %s/devices to see %s online." % (base, device_id))
        return 0
    print("Some checks failed - see the [FAIL] lines above.")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
