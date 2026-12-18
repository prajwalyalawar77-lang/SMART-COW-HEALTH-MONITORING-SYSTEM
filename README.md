# Smart Cow Health Monitoring System

A self-hosted herd health dashboard for small dairy farms. Twelve cows are pre-loaded with
24 hours of history; every reading is scored 0–100, checked against disease rules, and shown
in a live web UI that refreshes every 5 seconds. It can run on simulated data or on real
sensor packets posted by an ESP32 collar.

- **Backend:** Python + Flask + built-in `sqlite3` (Flask is the only pip dependency)
- **Frontend:** server-rendered HTML templates + vanilla CSS/JS + Chart.js 4 from a CDN
- **Storage:** one SQLite file, `cow_health.db`, created and seeded on first start

---

## 1. Quick start (Windows)

Run these two commands in the project folder:

```powershell
python -m pip install -r requirements.txt
python app.py
```

Then open <http://127.0.0.1:5000>.

The first start creates `cow_health.db`, inserts 12 cows and 24 hours of 5-minute readings
(`[seed] inserted 3468 historical readings for 12 cows`), and prints a banner with your LAN
address:

```
==================================================================
  Smart Cow Health Monitoring System
  Dashboard on this PC :  http://127.0.0.1:5000
  Dashboard on LAN     :  http://192.168.1.100:5000
  ESP32 ingest URL     :  http://192.168.1.100:5000/api/ingest
  USE_SIMULATOR        :  False  (real sensor data only)
==================================================================
```

### Simulator mode (for demos without hardware)

`USE_SIMULATOR` is **off by default** – the app only shows data that was sent to
`POST /api/ingest`. To watch the dashboard live-update on simulated readings, start it with
the simulator on:

| Shell | Command |
|---|---|
| PowerShell | `$env:USE_SIMULATOR="1"; python app.py` |
| cmd.exe | `set USE_SIMULATOR=1 && python app.py` |
| Git Bash | `USE_SIMULATOR=1 python app.py` |

In simulator mode, only cows **without an assigned device** are simulated. A cow that has a
device stays at "No Data" until that device actually sends a packet, then shows real data.

The simulator trends 1–2 cows through short illnesses (fever, mastitis, heat stress,
lameness, low rumination, estrus) and prints each episode start and recovery to the console.
The seeded 24-hour history contains six scripted episodes so the charts are not empty:
Bella (IN-006) had a fever over the last 5 hours and Rosie (IN-008) had mastitis over the
last 9 hours – both reach "now", so they open the demo with an unresolved critical alert on
IN-006 and IN-008 (Bella and Rosie start as "At Risk"). Lakshmi (IN-002, heat stress), Ganga
(IN-004, lameness), Moti (IN-011, low rumination) and Shyama (IN-009, estrus) recovered
earlier in the day and show up as finished episodes in the charts.

### Environment variables

| Variable | Default | Meaning |
|---|---|---|
| `USE_SIMULATOR` | `0` (off) | `1`/`true`/`yes`/`on` = simulate cows that have no device |
| `PORT` | `5000` | HTTP port (try `PORT=5055` if 5000 is busy) |
| `COW_DB_PATH` | `<project>/cow_health.db` | Use another SQLite file (handy for tests) |

---

## 2. Project structure

```
app.py                      Flask app: pages, REST API, ESP32 ingest, CSV export
database.py                 SQLite schema, queries, seeding, alert dedup, device helpers
simulator.py                Background simulator + history seeding
health_engine.py            Scoring bands, status thresholds, condition rules, recommendations
test_ingest.py              Stdlib-only end-to-end check for POST /api/ingest
requirements.txt            Flask only
templates/
  base.html                 Layout: sidebar, topbar, theme toggle, live pill, SVG icons
  dashboard.html            Summary cards, herd table, 3 charts, live alerts
  cow_detail.html           Profile, gauge, breakdown, recommendations, 5 charts, history
  alerts.html               Filterable alert list
  devices.html              Register devices, API keys, assignment, online status
  add_cow.html              Add-cow form
  error.html                404 / 405 / 500 page
static/css/style.css        Agri green palette, light + dark themes, responsive
static/js/common.js         Shared helpers (fetch wrapper, formatting, toasts, theme)
static/js/dashboard.js      Dashboard polling and charts
static/js/cow_detail.js     Cow page polling, gauge, threshold-band charts
static/js/alerts.js         Alerts page filters
static/js/devices.js        Devices page
static/js/add_cow.js        Add-cow form validation
firmware/cow_collar_esp32/  Starter ESP32 sketch (hardware-untested template)
cow_health.db               Created on first run (delete it to reset the demo)
```

### Pages

| Page | What it shows |
|---|---|
| `/` Dashboard | Total cows, healthy count, at-risk count, critical alerts, average body temperature, milk today; herd table with colour-coded status badges, health-score bars, latest temp/HR/activity, search box and status/pen filters; 24 h herd temperature line, status doughnut, milk-yield bars; live alerts panel with **Resolve** buttons. Auto-refreshes every 5 s without reloading. |
| `/cows/<id>` Cow detail | Profile (tag, breed, pen, age, weight, device status), health-score gauge, per-metric score breakdown, recommendations, and five 24 h charts (temperature, heart rate, rumination, activity, milk) with normal / warning / critical threshold bands, alert history and CSV export. |
| `/alerts` | Filter by severity (critical / warning / info), by resolved state and by cow; resolve alerts in place (resolved alerts stay in history). |
| `/devices` | Register an ESP32 collar and get an API key; assign a device to a cow; copy or rotate its key; remove it; see online/offline state (online = data received in the last 2 minutes). |
| `/cows/new` | Add a cow with full validation (unique tag, ranges for age and weight, breed/pen suggestions). |

Every page has a light/dark toggle (remembered in `localStorage`), a live/reconnecting pill,
a mobile sidebar drawer, loading spinners and empty states.

---

## 3. How the health score works

Each metric gets a sub-score: **100** inside the normal band, **50** at the warning limit and
**0** at the failure limit (linear between the limits). The health score is the weighted
average of available metrics multiplied by a safeguard `0.6 + 0.4 × (worst sub-score / 100)`
so a single badly abnormal metric drags the total down.

| Metric | Weight | Normal | Warning limits | Failure limits |
|---|---:|---|---|---|
| Body temperature (°C) | 0.22 | 38.0 – 39.3 | below 37.7 / above 39.5 | below 37.0 / above 40.3 |
| Heart rate (bpm) | 0.12 | 48 – 84 | below 42 / above 95 | below 30 / above 125 |
| Respiration (breaths/min) | 0.12 | 18 – 40 | below 14 / above 50 | below 8 / above 80 |
| Rumination (min/hr) | 0.18 | 25 – 40 | below 20 / above 48 | below 10 / above 65 |
| Activity (steps/hr) | 0.12 | 40 – 200 | below 25 / above 300 | below 10 / above 450 |
| Lying time (hr/day) | 0.08 | 8 – 14 | below 6 / above 16 | below 3 / above 19 |
| Milk yield (L/day) | 0.16 | 18 – 30 | below 15 / above 36 | below 8 / above 45 |

**Status bands:** Healthy 80–100 · Watch 60–79 · At Risk 40–59 · Critical below 40 ·
" No Data" when a cow has no readings yet.

**Baseline-relative caps:** milk yield and activity are also compared with the cow's own
median over the previous 48 hours (excluding the newest 30 minutes). A big drop (e.g. milk
down 25–55 %, activity down 45–85 %) caps that metric's sub-score even if the absolute value
still looks acceptable, and a 2× activity spike (estrus) lowers it too.

**Missing metrics are skipped, never invented.** If a reading has no value for a metric
(device did not send it, or heart rate was low-quality), that metric is left out of the
weighted average and shown as "skipped" in the breakdown.

### Alert rules

| Type | Fires when | Severity |
|---|---|---|
| `fever` | temp ≥ 39.5 °C (≥ 40.2 °C critical) | warning / critical |
| `low_temperature` | temp < 37.5 °C | warning |
| `mastitis` | milk ≤ 75 % of baseline **and** temp ≥ 39.3 °C (critical if milk ≤ 60 % or temp ≥ 39.8 °C) | warning / critical |
| `lameness` | activity ≤ 40 % of baseline (and ≥ 15 steps/hr below it), or activity < 20 steps/hr (critical if ≤ 20 % of baseline or < 12) | warning / critical |
| `heat_stress` | respiration ≥ 50/min with ambient ≥ 28 °C (or no ambient sensor and respiration ≥ 55) | warning / critical |
| `estrus` | activity ≥ 2× baseline, ≥ 250 steps/hr, temp < 39.5 °C | info |
| `low_rumination` | rumination < 20 min/hr (< 12 critical) | warning / critical |
| `heart_rate` | valid HR only: > 100 bpm warning, > 120 critical, < 40 warning | warning / critical |

- Mastitis is checked before fever; the generic fever alert is suppressed when mastitis
  already explains the temperature.
- **No duplicate unresolved alerts:** if the same cow already has an open alert of the same
  type, the existing one is kept (severity is raised in place if the situation worsens).
- Heart-rate alerts only fire when `hr_signal_quality` is ≥ 0.5 (see §5).

Each alert carries a plain-English message with the measured value and a suggested action,
and the cow page turns the active rules into a prioritised recommendation list.

---

## 4. REST API

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/summary` | Dashboard summary counts and averages |
| GET | `/api/cows` | Herd list (optional `?status=`, `?pen=`, `?search=`) |
| POST | `/api/cows` | Add a cow (JSON body, validated) |
| GET | `/api/cows/<id>` | Cow profile + latest reading + live evaluation (score, sub-scores, skipped, baselines, recommendations) + thresholds + device |
| GET | `/api/cows/<id>/readings?hours=24` | Time series for charts (1–168 h, thinned above 480 points) |
| GET | `/api/cows/<id>/export.csv?hours=24` | Download readings as CSV (1–720 h) |
| GET | `/api/charts/temperature?hours=24` | Herd-average temperature per hour |
| GET | `/api/charts/milk?hours=24&bucket_hours=2` | Herd-average milk yield per bucket |
| GET | `/api/alerts?severity=&resolved=0\|1\|all&cow_id=&limit=` | Alert list (unresolved first, critical → info, newest first) |
| POST | `/api/alerts/<id>/resolve` | Mark an alert resolved |
| POST | `/api/ingest` | **ESP32 sensor packet ingest** (see §5) |
| GET | `/api/devices` | List devices with `online` flag and API keys |
| POST | `/api/devices` | Register a device `{device_id, cow_id?}` → returns API key |
| POST | `/api/devices/<id>/assign` | Assign / unassign `{cow_id: <int> \| null}` |
| POST | `/api/devices/<id>/regenerate_key` | Rotate the API key (old key stops working immediately) |
| DELETE | `/api/devices/<id>` | Remove a device (readings and alerts are kept) |

API errors always look like `{"error": "...", "details": {"field": "..."}}` with a matching
HTTP status (400 validation, 401 bad key, 404 missing, 409 duplicate / unassigned device,
413 body too large, 500 unexpected).

Useful one-liners (Git Bash / curl):

```bash
curl http://127.0.0.1:5000/api/summary
curl "http://127.0.0.1:5000/api/cows/1/readings?hours=6"
curl -o gauri.csv "http://127.0.0.1:5000/api/cows/1/export.csv?hours=24"
curl "http://127.0.0.1:5000/api/cows?status=At%20Risk"
```

---

## 5. Replacing the simulator with real sensor input (ESP32)

The app listens on all interfaces (`host="0.0.0.0"`), so an ESP32 on the same Wi-Fi/LAN can
post to `http://<PC LAN IP>:5000/api/ingest`. The LAN IP and the full ingest URL are printed
in the startup banner.

### 5.1 Flow

1. Open **Devices** on the dashboard, type a device ID (e.g. `COW-001`), pick the cow and
   click **Generate API key & register**. Copy the `cow_…` key (or rotate it any time with
   **New key**).
2. Put the device ID, API key and ingest URL into the ESP32 sketch.
3. Every packet from that device is stored in `sensor_readings` with `source='ingest'` and
   `device_id`, scored immediately, and shown on the dashboard.
4. A device is **online** if it delivered data in the last **2 minutes** (`offline_after_seconds: 120`).

### 5.2 Packet format

`POST /api/ingest` with `Content-Type: application/json`:

```json
{
  "device_id": "COW-001",
  "api_key": "cow_…",
  "body_temp_c": 38.6,
  "heart_rate_bpm": 72,
  "activity_steps_per_hr": 120,
  "accel_magnitude_g": 1.05,
  "accel_variance": 0.08,
  "ambient_temp_c": null,
  "humidity_pct": null
}
```

| Field | Required | Accepted range | Notes |
|---|---|---|---|
| `device_id` | yes | registered device | 400 if missing, 404 if unknown, 409 if not assigned to a cow |
| `api_key` | yes | matches the device | 400 if missing, 401 if wrong |
| `body_temp_c` | **yes** | 30 – 45 °C | DS18B20 body/skin temperature |
| `heart_rate_bpm` | yes* | 20 – 220 bpm | *may be omitted or `null` only when `hr_signal_quality` < 0.5 |
| `hr_signal_quality` | no | 0 – 1 (0–100 % also accepted) | below 0.5 ⇒ heart rate discarded (see §5.4) |
| `accel_magnitude_g` | no | 0 – 8 g | mean acceleration magnitude |
| `accel_variance` | no | 0 – 25 g² | variance of acceleration magnitude over the window |
| `activity_steps_per_hr` | no | 0 – 5000 | explicit value always wins over the estimate |
| `rumination_min_per_hr` | no | 0 – 60 | explicit value always wins |
| `lying_time_hr` | no | 0 – 24 | explicit value always wins |
| `respiration_rate` | no | 5 – 120 | not in the current sketch |
| `milk_yield_l` | no | 0 – 80 | entered by the dairy, not measured by the collar |
| `ambient_temp_c` | no | −20 – 60 °C | DHT22 |
| `humidity_pct` | no | 0 – 100 % | DHT22 |
| `battery_pct` | no | 0 – 100 % | shown on the Devices page |

Any field that is `null` or absent is stored as **NULL** – never replaced with a guess.
Out-of-range or non-numeric values return **HTTP 400** with a per-field explanation, e.g.:

```json
{"error": "Validation failed: body_temp_c must be between 30 and 45 °C (got 55)",
 "details": {"body_temp_c": "body_temp_c must be between 30 and 45 °C (got 55)"}}
```

### 5.3 Accelerometer → activity, lying time and rumination

The collar sends the mean (`accel_magnitude_g`) and variance (`accel_variance`) of |accel|
in g² over its sampling window. The server converts them as follows:

| `accel_variance` | `activity_level` | Interpretation |
|---|---|---|
| < 0.008 | `Lying` | resting / ruminating while lying |
| 0.008 – 0.05 | `Standing` | standing still (e.g. at the feed bunk) |
| ≥ 0.05 | `Active` | walking, restlessness, estrus, heat |

Rumination-like chewing is rhythmic, low-energy oscillation: variance in the 0.003–0.03 band
while |accel| stays near 1 g (0.85–1.15 g). It yields a 0–1 chewing confidence (triangular
curve peaking at 0.012 g²).

When the device does not send `activity_steps_per_hr`, `lying_time_hr` or
`rumination_min_per_hr`, the server estimates them from a rolling window of the **last 11
accelerometer packets** from that device (including the current one):

- **Steps/hr** = window-mean variance × 2500 (capped at 600).
- **Lying time** = 24 h × (lying samples + 1.5) / (samples + 3) – a mild prior of 50 % lying.
- **Rumination** = 42 min/hr × (sum of chewing confidence + 2.4) / (samples + 3) – a mild
  prior of 0.8 chewing confidence.

Estimates are only produced once the window holds **at least 3 accelerometer samples**;
before that the fields stay NULL ("warming up") so a single packet never invents a number.
The response reports which values were estimated in `derived`
(`lying_time_hr_estimated`, `rumination_min_per_hr_estimated`,
`activity_steps_per_hr_estimated`, `accel_samples_in_window`). Explicit fields from the
device always win over estimates.

If the sketch sends every 15 s, 11 packets span about 2.5 minutes of behaviour. Sending more
often gives the window finer time resolution.

### 5.4 Low heart-rate signal quality

If `hr_signal_quality` is below **0.5** (or `heart_rate_bpm` is null/omitted with a low
quality value), the packet is still accepted but:

- `stored.heart_rate_bpm` is `null` and `hr_valid` is 0 (`"heart_rate_valid": false`),
- the heart-rate metric is **skipped** in the health score (not treated as 0 or bad),
- **no heart-rate alert** is raised and the dashboard shows "— low signal" instead of a number.

### 5.5 Wiring notes (ESP32 DevKit v1)

A starter sketch is in `firmware/cow_collar_esp32/cow_collar_esp32.ino`. It is an
**untested template** (no hardware was available while building this project) – check the
Serial Monitor values before trusting it. It uses Wi-Fi (2.4 GHz only), `HTTPClient`, the
Adafruit **DHT sensor library** (+ Adafruit Unified Sensor), **OneWire** and
**DallasTemperature** from the Arduino Library Manager.

| Sensor | Measures | VCC | GND | Signal | Pull-up / notes |
|---|---|---|---|---|---|
| MPU6050 (GY-521) | `accel_magnitude_g`, `accel_variance` | 3V3 | GND | SDA → GPIO21, SCL → GPIO22 | AD0 → GND selects I²C address 0x68 |
| MAX30102 | `heart_rate_bpm`, `hr_signal_quality` | 3V3 | GND | SDA → GPIO21, SCL → GPIO22 | shares the same I²C bus (address 0x57) |
| DS18B20 (waterproof probe) | `body_temp_c` | 3V3 | GND | DQ → GPIO4 | 4.7 kΩ between DQ and 3V3 |
| DHT22 (AM2302) | `ambient_temp_c`, `humidity_pct` | 3V3 | GND | DATA → GPIO15 | 10 kΩ between DATA and 3V3 |
| Battery divider | `battery_pct` | – | – | midpoint → GPIO34 (ADC1, input only) | 100 kΩ from battery + to GPIO34, 100 kΩ from GPIO34 to GND (2:1 divider) |

Notes:

- All sensors share one ground. Power the board from USB during setup; for field use a
  3.7 V Li-ion cell (4.2 V max) on the `VIN`/5V rail or a regulator — do not feed 5 V into the
  sensors' 3.3 V pins.
- The MAX30102 needs good skin contact (ear base or tail base, shaved patch, kept out of
  direct sunlight). Its `hr_signal_quality` in the sketch is a simple AC/DC-ratio heuristic –
  tune it, and remember the server ignores heart rate entirely below 0.5.
- DS18B20 body temperature is a skin/surface reading; place the probe under the tail base
  or in the ear and expect values slightly below core temperature. A reading outside
  25–50 °C (or `-127`, disconnected) makes the sketch skip the packet because
  `body_temp_c` is mandatory.
- `battery_pct` must divide the battery voltage down to 3.3 V or less (GPIO34 max). The
  sketch assumes a 2:1 divider (`BATTERY_DIVIDER = 2.0`) and maps 3.3–4.2 V to 0–100 %.
- In the sketch edit the five values in the CONFIG block: `WIFI_SSID`, `WIFI_PASS`,
  `SERVER_URL` (`http://<PC LAN IP>:5000/api/ingest`), `DEVICE_ID`, `API_KEY`.
- Windows Firewall may ask to allow Python; accept it, or add an inbound rule for TCP 5000.
  The PC and the ESP32 must be on the same network (guest Wi-Fi / AP isolation blocks it).
- Arduino IDE: open the `.ino`, select your ESP32 board and COM port, click **Upload**, then
  open **Tools → Serial Monitor** at 115200 baud. You should see `POST 201` every 15 s and
  the device turning **Online** on the Devices page.

### 5.6 Testing without hardware

```bash
python test_ingest.py
```

`test_ingest.py` uses **only the Python standard library** (`urllib.request`, `json`). It:

1. Registers device `COW-001` (or reuses it) and assigns it to the first cow in the herd if
   it is unassigned.
2. Posts a mix of realistic packets: the example packet from the brief with `null`
   `ambient_temp_c`/`humidity_pct`, sparse accelerometer-only packets (showing the 3-sample
   warm-up, then lying / rumination / steps estimates, and the lying estimate rising as
   lying samples accumulate), and a low `hr_signal_quality` packet without a heart rate.
3. Verifies the server **rejects** wrong API key (401), missing key (400), unknown device
   (404), out-of-range temperature and heart rate (400) and missing mandatory fields (400).
4. Checks the stored reading is returned by `/api/cows/<id>/readings`, that the device shows
   online, and that normal packets raised no spurious alerts.

Every check prints `[PASS]`/`[FAIL]` and the script exits with code 0 only if all pass
(29 checks). Use a different server URL or device id if needed:

```bash
python test_ingest.py http://192.168.1.100:5000
python test_ingest.py --device-id COW-002
```

Manual `curl` equivalent (register a device first on the Devices page):

```bash
curl -X POST http://127.0.0.1:5000/api/ingest \
  -H "Content-Type: application/json" \
  -d '{"device_id":"COW-001","api_key":"cow_paste_key","body_temp_c":38.6,"heart_rate_bpm":72,"activity_steps_per_hr":120,"accel_magnitude_g":1.05,"accel_variance":0.08,"ambient_temp_c":null,"humidity_pct":null}'
```

Success response (**HTTP 201**):

```json
{
  "status": "ok",
  "reading_id": 3471,
  "timestamp": "2026-12-16T12:20:37Z",
  "device_id": "COW-001",
  "cow": {"id": 1, "tag_number": "IN-001", "name": "Gauri"},
  "stored": {
    "body_temp_c": 38.6, "heart_rate_bpm": 72.0, "respiration_rate": null,
    "rumination_min_per_hr": null, "activity_steps_per_hr": 120, "lying_time_hr": null,
    "milk_yield_l": null, "ambient_temp_c": null, "humidity_pct": null,
    "accel_magnitude_g": 1.05, "accel_variance": 0.08, "activity_level": "Active"
  },
  "heart_rate_valid": true,
  "hr_signal_quality": null,
  "derived": {
    "activity_level": "Active", "chewing_confidence": 0.0, "accel_samples_in_window": 1,
    "lying_time_hr_estimated": false, "rumination_min_per_hr_estimated": false,
    "activity_steps_per_hr_estimated": false
  },
  "health": {"score": 100.0, "status": "Healthy", "new_alerts": 0, "active_conditions": [], "open_alerts": 0}
}
```

The packet carried only the accelerometer (no rumination number), and `accel_samples_in_window`
is still 1, so `rumination_min_per_hr` and `lying_time_hr` are stored as `null` while the
estimator warms up. From the 3rd consecutive accel packet they fill in automatically (see
`derived.*_estimated` becoming `true`), while `activity_steps_per_hr` stays the explicit 120
the device sent.

---

## 6. Troubleshooting

| Symptom | Fix |
|---|---|
| `Address already in use` / `OSError: [WinError 10048]` | Something else is on port 5000. Find it with `netstat -ano \| findstr :5000`, stop it with `taskkill /PID <pid> /F` (that PID might be an old server from another project), or run this app on another port: `$env:PORT="5055"; python app.py`. |
| Dashboard loads but nothing changes | Start with the simulator (`$env:USE_SIMULATOR="1"; python app.py`) or send packets with `python test_ingest.py` / a real device. With `USE_SIMULATOR` off, cows without a device stay "No Data" and no new readings appear. |
| Charts area shows a "Chart.js (CDN) is unreachable" message | The page could not load Chart.js from `cdn.jsdelivr.net`. Check the internet connection and reload; the rest of the dashboard still works. |
| Device stays Offline on the Devices page | The server has not received a packet from it in the last 2 minutes. Check the sketch's Serial Monitor for `POST 201`, the Wi-Fi (2.4 GHz), the `SERVER_URL` IP and firewall. |
| ESP32 gets `POST -1` / connection refused | Wrong IP/port in `SERVER_URL`, PC and ESP32 on different networks, or firewall blocking Python/TCP 5000. |
| Ingest returns 401 | API key does not match the device (keys can be rotated on the Devices page with **New key**; the old key stops working immediately). |
| Ingest returns 409 | The device is registered but not assigned to a cow – pick one in the device card's **Assigned cow** dropdown. |
| A cow shows "No Data" after pairing | The device has not sent a packet yet; the simulator deliberately skips cows that have a device. |
| Want a clean demo | Stop the server, delete `cow_health.db` (and any `cow_health.db-wal`/`-shm`), start again – it re-seeds 12 cows and 24 h of history. Note this also removes any devices and API keys you registered. |

---

## 7. Notes and limits

- `total_milk_today` is the sum of each cow's **latest daily milk yield reading** – it is a
  running estimate, not a per-day accumulator.
- History created by the seeder and the simulator has `source='simulator'`; real packets are
  stored with `source='ingest'` and their `device_id`. CSV export and the readings API expose
  both.
- Real heart rate needs a decent sensor contact; blood-flow (PPG) readings on a collar are
  the noisiest part of the system, which is why low-quality readings are skipped rather than
  trusted.
- `python app.py` runs Flask's built-in development server, which is fine for a farm LAN or a
  demo. For anything public, put it behind a real WSGI server and HTTPS.
- `test_ingest.py` writes real packets to the running database: it registers/reuses device
  `COW-001` and assigns it to the first cow in the herd if unassigned. Use it on a demo
  database, or `--device-id` with a device you don't mind using.

---

## 8. How to describe the demo (one honest paragraph)

> "This is a smart cow health monitoring dashboard. Each cow's collar sends body temperature,
> heart rate and accelerometer data to a Flask server, which scores every reading from 0 to
> 100 and raises alerts for fever, mastitis, lameness, heat stress, low rumination, estrus and
> heart-rate problems. The dashboard updates every five seconds and shows the herd overview,
> per-cow 24-hour trend charts with normal ranges, plain-language recommendations and an
> alert history. The hardware can be replaced by a built-in simulator or tested with the
> included `test_ingest.py` script, which posts real packets to the same endpoint the ESP32
> uses."
