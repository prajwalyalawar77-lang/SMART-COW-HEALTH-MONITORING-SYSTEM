/*
 * Smart Cow Health Monitoring - ESP32 collar starter sketch
 * ----------------------------------------------------------
 * Sends one JSON packet to POST /api/ingest every SEND_INTERVAL_MS so the
 * dashboard can show live temperature, heart rate and accelerometer-derived
 * activity for the cow the device is assigned to.
 *
 * NOTE: this is an UNTESTED starter template written to match the wiring table
 * in README.md - verify sensor readings on the Serial Monitor before relying
 * on it in the field.
 *
 * Wiring (ESP32 DevKit v1):
 *   MPU6050  VCC -> 3V3, GND -> GND, SDA -> GPIO21, SCL -> GPIO22, AD0 -> GND (addr 0x68)
 *   MAX30102 VCC -> 3V3, GND -> GND, SDA -> GPIO21, SCL -> GPIO22
 *   DS18B20  VDD -> 3V3, GND -> GND, DQ  -> GPIO4 with a 4.7k resistor from DQ to 3V3
 *   DHT22    VCC -> 3V3, GND -> GND, DATA -> GPIO15 with a 10k resistor from DATA to 3V3
 *   Battery  battery + -> 100k -> GPIO34 -> 100k -> GND   (2:1 divider, max 4.2 V in = 2.1 V on the pin)
 *
 * Libraries (Arduino IDE -> Tools -> Manage Libraries):
 *   - "DHT sensor library" (Adafruit)  +  "Adafruit Unified Sensor"
 *   - "OneWire" (Paul Stoffregen)
 *   - "DallasTemperature" (Miles Burton)
 *   WiFi, HTTPClient and Wire are bundled with the ESP32 board package.
 *
 * Setup:
 *   1. In the dashboard open Devices, register a device (e.g. COW-001), assign it
 *      to a cow, and copy its API key.
 *   2. Fill in the 5 values in the CONFIG block below.
 *   3. Select your ESP32 board + COM port and click Upload, then open Serial Monitor (115200 baud).
 */

#include <WiFi.h>
#include <HTTPClient.h>
#include <Wire.h>
#include <DHT.h>
#include <OneWire.h>
#include <DallasTemperature.h>

// ============================== CONFIG ==============================
const char* WIFI_SSID    = "YOUR_WIFI_NAME";          // 2.4 GHz network only (ESP32 has no 5 GHz)
const char* WIFI_PASS    = "YOUR_WIFI_PASSWORD";
const char* SERVER_URL   = "http://192.168.1.100:5000/api/ingest";  // LAN IP printed by python app.py
const char* DEVICE_ID    = "COW-001";                  // must match the device on the Devices page
const char* API_KEY      = "cow_paste_api_key_here";   // key shown on the Devices page

const unsigned long SEND_INTERVAL_MS = 15000;          // one packet every 15 s (11 packets ~ 2.5 min window)
const float BATTERY_DIVIDER = 2.0f;                    // 100k/100k divider -> 2.0 (set 1.0 if you feed 3.3 V max directly)
// ====================================================================

// ---- pins / addresses ----
#define I2C_SDA_PIN     21
#define I2C_SCL_PIN     22
#define ONE_WIRE_PIN    4
#define DHT_PIN         15
#define BATTERY_PIN     34

#define MPU6050_ADDR    0x68
#define MAX30102_ADDR   0x57

DHT dht(DHT_PIN, DHT22);
OneWire oneWire(ONE_WIRE_PIN);
DallasTemperature ds18b20(&oneWire);

unsigned long lastSendMs = 0;
bool mpuOk = false;
bool hrOk = false;

// ---------------------------------------------------------------- I2C helpers
void writeReg8(uint8_t addr, uint8_t reg, uint8_t value) {
  Wire.beginTransmission(addr);
  Wire.write(reg);
  Wire.write(value);
  Wire.endTransmission();
}

uint8_t readReg8(uint8_t addr, uint8_t reg) {
  Wire.beginTransmission(addr);
  Wire.write(reg);
  Wire.endTransmission(false);
  Wire.requestFrom((int)addr, 1);
  return Wire.available() ? Wire.read() : 0;
}

// ---------------------------------------------------------------- MPU6050
bool mpu6050Begin() {
  writeReg8(MPU6050_ADDR, 0x6B, 0x00);  // wake up from sleep
  delay(50);
  return readReg8(MPU6050_ADDR, 0x75) == 0x68;  // WHO_AM_I
}

/*
 * Samples the accelerometer for ~2 seconds and returns the mean acceleration
 * magnitude (g) and the variance of that magnitude (g^2). The server turns
 * these into activity level, steps, lying time and rumination-like chewing:
 *   variance < 0.008 -> Lying, 0.008-0.05 -> Standing, >= 0.05 -> Active
 */
bool readAccel(float& magnitudeG, float& varianceG2) {
  const int samples = 100;                 // 100 samples x 20 ms = 2 s window
  const float scale = 16384.0f;            // +/-2g range -> 16384 LSB per g
  float sum = 0.0f, sumSq = 0.0f;
  int good = 0;
  for (int i = 0; i < samples; i++) {
    Wire.beginTransmission(MPU6050_ADDR);
    Wire.write(0x3B);                      // ACCEL_XOUT_H
    if (Wire.endTransmission(false) != 0) { delay(20); continue; }
    if (Wire.requestFrom((int)MPU6050_ADDR, 6) == 6) {
      int16_t ax = (Wire.read() << 8) | Wire.read();
      int16_t ay = (Wire.read() << 8) | Wire.read();
      int16_t az = (Wire.read() << 8) | Wire.read();
      float gx = ax / scale, gy = ay / scale, gz = az / scale;
      float mag = sqrtf(gx * gx + gy * gy + gz * gz);
      sum += mag;
      sumSq += mag * mag;
      good++;
    }
    delay(20);
  }
  if (good < 10) return false;
  float mean = sum / good;
  float var = (sumSq / good) - (mean * mean);
  magnitudeG = mean;
  varianceG2 = var > 0 ? var : 0;
  return true;
}

// ---------------------------------------------------------------- MAX30102
bool max30102Begin() {
  writeReg8(MAX30102_ADDR, 0x09, 0x40);  // reset
  delay(100);
  if (readReg8(MAX30102_ADDR, 0xFF) != 0x15) return false;  // part ID
  writeReg8(MAX30102_ADDR, 0x08, 0x4F);  // FIFO: average 4 samples, rollover on, almost-full at 17
  writeReg8(MAX30102_ADDR, 0x09, 0x03);  // SpO2 mode (red + IR)
  writeReg8(MAX30102_ADDR, 0x0A, 0x27);  // ADC range 4096 nA, 100 samples/s, 411 us pulse width
  writeReg8(MAX30102_ADDR, 0x0D, 0x24);  // LED2 (IR) current - tune for your probe placement
  writeReg8(MAX30102_ADDR, 0x0C, 0x24);  // LED1 (red) current
  return true;
}

/*
 * Reads ~3 s of IR samples from the FIFO, estimates heart rate from peaks and
 * computes a 0..1 signal-quality score from the ratio of pulse amplitude (AC)
 * to baseline (DC). The quality number is a simple heuristic - tune it for
 * your sensor placement. The server SKIPS heart rate entirely when quality is
 * below 0.5, so a noisy reading never triggers an alert.
 */
bool readHeartRate(float& bpm, float& quality) {
  const int capacity = 16;                 // FIFO depth after 4-sample averaging is 32 slots
  const int maxSamples = 160;              // at ~50 Hz effective rate -> ~3 s of signal
  static float ir[maxSamples];
  int count = 0;
  unsigned long start = millis();
  while (count < maxSamples && millis() - start < 4000) {
    uint8_t writePtr = readReg8(MAX30102_ADDR, 0x04);
    uint8_t readPtr  = readReg8(MAX30102_ADDR, 0x06);
    int available = (int)writePtr - (int)readPtr;
    if (available < 0) available += 32;
    if (available == 0) { delay(10); continue; }
    if (available > capacity) available = capacity;
    Wire.beginTransmission(MAX30102_ADDR);
    Wire.write(0x07);                      // FIFO_DATA
    if (Wire.endTransmission(false) != 0) { delay(10); continue; }
    Wire.requestFrom((int)MAX30102_ADDR, available * 6);
    for (int i = 0; i < available && count < maxSamples; i++) {
      uint8_t b[6];
      for (int k = 0; k < 6; k++) b[k] = Wire.available() ? Wire.read() : 0;
      float red = (float)(((uint32_t)b[0] << 16 | (uint32_t)b[1] << 8 | b[2]) & 0x3FFFF);
      float infrared = (float)(((uint32_t)b[3] << 16 | (uint32_t)b[4] << 8 | b[5]) & 0x3FFFF);
      (void)red;
      ir[count++] = infrared;
    }
  }
  if (count < 40) { quality = 0.0f; bpm = 0.0f; return false; }

  // DC level and pulse amplitude (standard deviation).
  float sum = 0.0f;
  for (int i = 0; i < count; i++) sum += ir[i];
  float dc = sum / count;
  float sq = 0.0f;
  for (int i = 0; i < count; i++) { float d = ir[i] - dc; sq += d * d; }
  float ac = sqrtf(sq / count);
  float ratio = dc > 1.0f ? ac / dc : 0.0f;

  // Heuristic quality: <0.25 when there is no visible pulse, 1.0 from ~2% AC/DC.
  quality = ratio / 0.02f;
  if (quality > 1.0f) quality = 1.0f;

  // Peak counting on the mean-removed signal.
  int beats = 0;
  unsigned long lastBeatMs = 0;
  const float threshold = ac * 0.4f;
  float prev = 0.0f, prev2 = 0.0f;
  unsigned long t0 = millis();
  for (int i = 0; i < count; i++) {
    float v = ir[i] - dc;
    if (prev > threshold && prev >= v && prev >= prev2) {
      unsigned long nowMs = t0 + (unsigned long)((float)i * 4000.0f / count);
      if (lastBeatMs == 0 || nowMs - lastBeatMs > 300) { beats++; lastBeatMs = nowMs; }
    }
    prev2 = prev;
    prev = v;
  }
  float seconds = 4.0f;                    // sampling loop budget used above
  bpm = beats > 0 ? (beats * 60.0f / seconds) : 0.0f;
  if (quality <= 0.0f || beats < 2 || bpm < 30.0f || bpm > 200.0f) return false;
  return true;
}

// ---------------------------------------------------------------- other sensors
bool readBodyTemp(float& tempC) {
  ds18b20.requestTemperatures();
  float t = ds18b20.getTempCByIndex(0);
  if (t == DEVICE_DISCONNECTED_C || t < 25.0f || t > 50.0f) return false;
  tempC = t;
  return true;
}

float readBatteryPct() {
  float volts = (analogReadMilliVolts(BATTERY_PIN) / 1000.0f) * BATTERY_DIVIDER;
  float pct = (volts - 3.3f) / (4.2f - 3.3f) * 100.0f;  // 3.3 V = 0 %, 4.2 V = 100 %
  if (pct < 0) pct = 0;
  if (pct > 100) pct = 100;
  return pct;
}

// ---------------------------------------------------------------- WiFi + upload
void connectWifi() {
  if (WiFi.status() == WL_CONNECTED) return;
  Serial.print("Connecting to WiFi");
  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASS);
  unsigned long start = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - start < 20000) {
    delay(500);
    Serial.print(".");
  }
  if (WiFi.status() == WL_CONNECTED) {
    Serial.print(" connected, IP ");
    Serial.println(WiFi.localIP());
  } else {
    Serial.println(" FAILED (check SSID/password and that it is a 2.4 GHz network)");
  }
}

bool postPacket(float tempC, float bpm, bool hrValid, float quality, float magnitudeG, float varianceG2,
                float ambientC, bool hasAmbient, float humidity, bool hasHumidity, float batteryPct) {
  if (WiFi.status() != WL_CONNECTED) connectWifi();
  if (WiFi.status() != WL_CONNECTED) return false;

  // Build the JSON by hand (no extra JSON library needed).
  String json = "{";
  json += "\"device_id\":\"" + String(DEVICE_ID) + "\",";
  json += "\"api_key\":\"" + String(API_KEY) + "\",";
  json += "\"body_temp_c\":" + String(tempC, 2) + ",";
  if (hrValid) json += "\"heart_rate_bpm\":" + String(bpm, 1) + ",";
  json += "\"hr_signal_quality\":" + String(quality, 2) + ",";
  json += "\"accel_magnitude_g\":" + String(magnitudeG, 3) + ",";
  json += "\"accel_variance\":" + String(varianceG2, 4);
  if (hasAmbient) json += ",\"ambient_temp_c\":" + String(ambientC, 1);
  if (hasHumidity) json += ",\"humidity_pct\":" + String(humidity, 1);
  json += ",\"battery_pct\":" + String(batteryPct, 0);
  json += "}";

  HTTPClient http;
  http.begin(SERVER_URL);
  http.addHeader("Content-Type", "application/json");
  http.setTimeout(8000);
  int code = http.POST(json);
  String body = code > 0 ? http.getString() : http.errorToString(code);
  http.end();

  Serial.print("POST ");
  Serial.print(code);
  Serial.print("  ");
  Serial.println(body.length() > 160 ? body.substring(0, 160) + "..." : body);
  Serial.print("  sent: ");
  Serial.println(json);
  return code == 201;
}

// ---------------------------------------------------------------- main
void setup() {
  Serial.begin(115200);
  delay(200);
  Serial.println("\nSmart Cow collar starting...");

  Wire.begin(I2C_SDA_PIN, I2C_SCL_PIN);
  Wire.setClock(100000);
  dht.begin();
  ds18b20.begin();

  mpuOk = mpu6050Begin();
  Serial.println(mpuOk ? "MPU6050 ready" : "MPU6050 NOT found - check wiring/address");
  hrOk = max30102Begin();
  Serial.println(hrOk ? "MAX30102 ready" : "MAX30102 NOT found - packets will be sent with hr_signal_quality 0");

  connectWifi();
}

void loop() {
  if (millis() - lastSendMs < SEND_INTERVAL_MS && lastSendMs != 0) {
    delay(50);
    return;
  }
  lastSendMs = millis();

  float tempC = 0.0f;
  if (!readBodyTemp(tempC)) {
    Serial.println("DS18B20 read failed - packet skipped (body_temp_c is required)");
    return;
  }

  float magnitudeG = 1.0f, varianceG2 = 0.0f;
  bool accelOk = mpuOk && readAccel(magnitudeG, varianceG2);

  float bpm = 0.0f, quality = 0.0f;
  bool hrValid = hrOk && readHeartRate(bpm, quality);
  if (!hrValid && quality > 0.45f) quality = 0.2f;  // keep it below the server's 0.5 cut-off

  float ambientC = dht.readTemperature();
  float humidity = dht.readHumidity();
  bool hasAmbient = !isnan(ambientC);
  bool hasHumidity = !isnan(humidity);
  float batteryPct = readBatteryPct();

  postPacket(tempC, bpm, hrValid, quality, magnitudeG, varianceG2,
             ambientC, hasAmbient, humidity, hasHumidity, batteryPct);
  if (!accelOk) Serial.println("  (accelerometer read failed - derived metrics will stay empty)");
}
