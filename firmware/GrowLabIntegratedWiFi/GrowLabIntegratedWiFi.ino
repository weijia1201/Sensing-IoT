#include <Arduino.h>
#include <Arduino_LED_Matrix.h>
#include <ArduinoJson.h>
#include <DallasTemperature.h>
#include <DHT.h>
#include <OneWire.h>
#include <WiFiS3.h>
#include <math.h>
#include <string.h>

#include "care_rules.h"

// Set WIFI_AUTOMATION to false to use the original USB manual mode.
namespace {
// Local Wi-Fi and GrowLab server settings.
constexpr char WIFI_SSID[] = "fishmarket ";  // The final space is part of the SSID.
constexpr char WIFI_PASSWORD[] = "fishandchips";
constexpr char SERVER_IPV4[] = "172.20.10.2";
constexpr char SERVER_API_KEY[] = "ZifcBDLJcv-OdueRu_yLCy0YLvlDx02XuueXcxlicNs";
constexpr unsigned short SERVER_PORT = 5000;

constexpr bool WIFI_AUTOMATION = true;
constexpr bool AUTO_WATER_ENABLED = true;
constexpr char DEVICE_ID[] = "uno-r4-01";
constexpr char FIRMWARE[] = "GrowLabIntegratedWiFi-2.2";
constexpr char PUMP_PROTOCOL[] = "growlab-pump-v2";
constexpr uint32_t BAUD_RATE = 115200;

constexpr uint8_t LIGHT_PIN = A0;
constexpr uint8_t SOIL_PIN = A1;
constexpr uint8_t SOIL_TEMP_PIN = 2;
constexpr uint8_t AIR_TEMP_PIN = 3;
constexpr bool AIR_SENSOR_ENABLED = false;   // Optional DHT22 on D3.
constexpr uint8_t ADC_BITS = 12;
constexpr uint32_t SAMPLE_MS = 3000;
constexpr int DRY_ADC = 2081;
constexpr int WET_ADC = 1142;
constexpr int LIGHT_REFERENCE_ADC = 1439;
constexpr int LIGHT_REFERENCE_LUX = 300;
constexpr uint32_t WIFI_RETRY_MS = 15000;

constexpr uint8_t PUMP_IN1 = 9;
constexpr uint8_t PUMP_IN2 = 8;
constexpr uint8_t FAULT_PIN = 7;
constexpr bool FAULT_INPUT_ENABLED = false;  // Optional DRV8833 nFAULT to D7.
constexpr uint32_t MIN_RUN_MS = 100;
constexpr uint32_t MAX_RUN_MS = 30000;
constexpr uint32_t COOLDOWN_MS = AUTOMATIC_COOLDOWN_MS;
constexpr uint32_t SESSION_LIMIT_MS = 120000;
constexpr uint32_t HOST_TIMEOUT_MS = 2000;
constexpr uint32_t STATUS_MS = 1000;
constexpr size_t ID_LENGTH = 32;

void printFrame(const char *prefix, const JsonDocument &data) {
  Serial.print(prefix);
  serializeJson(data, Serial);
  Serial.println();
}

class PumpController {
 public:
  void begin() {
    setOutputsOff();
    pinMode(PUMP_IN1, OUTPUT);
    pinMode(PUMP_IN2, OUTPUT);
    setOutputsOff();
    if (FAULT_INPUT_ENABLED) pinMode(FAULT_PIN, INPUT_PULLUP);
    randomSeed(static_cast<uint32_t>(analogRead(A2)) ^ micros());
    bootId_ = static_cast<uint32_t>(random(1L, 0x7fffffffL));
  }

  bool running() const { return running_; }
  uint32_t reserved() const { return reservedMs_; }
  uint32_t cycles() const { return autoCycles_; }
  uint32_t lastAutoRun() const { return lastAutoRunMs_; }
  bool cooling() const { return cooldownRemaining() != 0; }
  bool faulted() const { return faultActive(); }
  bool autoBudgetAvailable() const { return reservedMs_ + AUTOMATIC_RUN_MS <= SESSION_LIMIT_MS; }

  bool startAutomatic() {
    if (running_ || cooling() || faultActive() || !autoBudgetAvailable()) return false;
    requestedMs_ = AUTOMATIC_RUN_MS;
    reservedMs_ += requestedMs_;
    ++autoCycles_;
    digitalWrite(PUMP_IN2, LOW);
    startMs_ = millis();
    digitalWrite(PUMP_IN1, HIGH);
    running_ = true;
    return true;
  }

  void poll() {
    if (WIFI_AUTOMATION) {
      const uint32_t elapsed = millis() - startMs_;
      if (running_ && (elapsed >= requestedMs_ || faultActive())) {
        stop("FINISHED");
        lastAutoRunMs_ = lastStop_ - startMs_;
      }
      return;
    }
    if (!Serial) {
      if (running_) stop("SERIAL_LOST");
      inputLength_ = 0;
      discardLine_ = false;
      connected_ = false;
      return;
    }

    if (!connected_) {
      connected_ = true;
      report("BOOT_OFF");
    }

    // Bound each read pass so sustained input cannot delay the cutoff.
    for (uint8_t count = 0; count < 32 && Serial.available() > 0; ++count) {
      checkCutoff();
      const int byte = Serial.read();
      if (byte >= 0) parseByte(static_cast<char>(byte));
    }
    checkCutoff();

    if (!running_ && static_cast<uint32_t>(millis() - lastReport_) >= STATUS_MS) {
      report("STATUS");
    }
  }

 private:
  bool running_ = false;
  bool connected_ = false;
  bool discardLine_ = false;
  bool hasStopped_ = false;
  bool capturedRunPins_ = false;
  uint8_t inputLength_ = 0;
  uint8_t nextSeen_ = 0;
  int8_t runPin9_ = -1;
  int8_t runPin8_ = -1;
  char line_[80] = {};
  char runId_[ID_LENGTH + 1] = {};
  char seen_[8][ID_LENGTH + 1] = {};
  uint32_t startMs_ = 0;
  uint32_t requestedMs_ = 0;
  uint32_t lastPing_ = 0;
  uint32_t lastStop_ = 0;
  uint32_t lastReport_ = 0;
  uint32_t reservedMs_ = 0;
  uint32_t bootId_ = 0;
  uint32_t autoCycles_ = 0;
  uint32_t lastAutoRunMs_ = 0;

  static void setOutputsOff() {
    digitalWrite(PUMP_IN1, LOW);
    digitalWrite(PUMP_IN2, LOW);
  }

  static bool faultActive() {
    return FAULT_INPUT_ENABLED && digitalRead(FAULT_PIN) == LOW;
  }

  static bool validId(const char *id, size_t length) {
    if (length != ID_LENGTH) return false;
    for (size_t i = 0; i < ID_LENGTH; ++i) {
      const char c = id[i];
      if (!((c >= '0' && c <= '9') || (c >= 'a' && c <= 'f'))) return false;
    }
    return true;
  }

  static bool parseDuration(const char *text, uint32_t &value) {
    if (*text == '\0') return false;
    value = 0;
    for (; *text != '\0'; ++text) {
      if (*text < '0' || *text > '9' || value > MAX_RUN_MS / 10) return false;
      value = value * 10 + static_cast<uint32_t>(*text - '0');
      if (value > MAX_RUN_MS) return false;
    }
    return value >= MIN_RUN_MS;
  }

  uint32_t cooldownRemaining() const {
    const uint32_t elapsed = millis() - lastStop_;
    return hasStopped_ && elapsed < COOLDOWN_MS ? COOLDOWN_MS - elapsed : 0;
  }

  void report(const char *event, const char *commandId = "", uint32_t elapsed = 0,
              bool accepted = false, const char *reason = "") {
    // USB output may block. Every frame is emitted with motor drive disabled.
    if (WIFI_AUTOMATION || running_ || !Serial) return;
    lastReport_ = millis();
    JsonDocument data;
    data["protocol"] = PUMP_PROTOCOL;
    data["firmware"] = FIRMWARE;
    data["event"] = event;
    data["command_id"] = commandId;
    data["run_id"] = static_cast<const char *>(runId_);
    data["boot_id"] = bootId_;
    data["running"] = accepted;
    data["duration_ms"] = requestedMs_;
    data["elapsed_ms"] = elapsed;
    data["cooldown_ms"] = accepted ? 0 : cooldownRemaining();
    data["reserved_ms"] = reservedMs_;
    data["max_duration_ms"] = MAX_RUN_MS;
    data["session_limit_ms"] = SESSION_LIMIT_MS;
    data["in1_pin"] = PUMP_IN1;
    data["in2_pin"] = PUMP_IN2;
    data["pin9_current"] = static_cast<int>(digitalRead(PUMP_IN1));
    data["pin8_current"] = static_cast<int>(digitalRead(PUMP_IN2));
    data["last_run_pin9"] = nullptr;
    data["last_run_pin8"] = nullptr;
    if (capturedRunPins_) {
      data["last_run_pin9"] = runPin9_;
      data["last_run_pin8"] = runPin8_;
    }
    data["fault_monitor_enabled"] = FAULT_INPUT_ENABLED;
    data["fault_active"] = nullptr;
    if (FAULT_INPUT_ENABLED) data["fault_active"] = faultActive();
    data["flow_verified"] = nullptr;
    if (*reason != '\0') data["reason"] = reason;
    printFrame("PUMP_JSON: ", data);
  }

  void stop(const char *event, const char *commandId = "", const char *reason = "") {
    setOutputsOff();
    uint32_t elapsed = 0;
    if (running_) {
      lastStop_ = millis();
      elapsed = lastStop_ - startMs_;
      hasStopped_ = true;
      running_ = false;
    }
    report(event, commandId, elapsed, false, reason);
  }

  void checkCutoff() {
    if (!running_) return;
    const uint32_t now = millis();
    const uint32_t elapsed = now - startMs_;
    if (faultActive()) {
      stop("STOPPED", runId_, "DRIVER_FAULT");
    } else if (!Serial) {
      stop("SERIAL_LOST", runId_);
    } else if (elapsed >= requestedMs_) {
      stop("FINISHED", runId_);
    } else if (static_cast<uint32_t>(now - lastPing_) >= HOST_TIMEOUT_MS) {
      stop("HOST_TIMEOUT", runId_);
    } else if (!capturedRunPins_ && elapsed >= 10) {
      runPin9_ = digitalRead(PUMP_IN1);
      runPin8_ = digitalRead(PUMP_IN2);
      capturedRunPins_ = true;
    }
  }

  void start(const char *id, uint32_t duration) {
    for (const auto &seen : seen_) {
      if (strcmp(seen, id) == 0) {
        report("DUPLICATE", id);
        return;
      }
    }
    if (cooldownRemaining()) {
      report("COOLDOWN", id);
      return;
    }
    if (reservedMs_ + duration > SESSION_LIMIT_MS) {
      report("SESSION_LIMIT", id);
      return;
    }
    if (faultActive()) {
      report("INVALID_INPUT", id, 0, false, "DRIVER_FAULT");
      return;
    }

    strcpy(runId_, id);
    strcpy(seen_[nextSeen_], id);
    nextSeen_ = (nextSeen_ + 1) % 8;
    requestedMs_ = duration;
    reservedMs_ += duration;
    capturedRunPins_ = false;
    // Send the acknowledgement before energizing the motor output.
    report("RUN_ACCEPTED", id, 0, true);
    if (!Serial) return;
    digitalWrite(PUMP_IN2, LOW);
    startMs_ = lastPing_ = millis();
    digitalWrite(PUMP_IN1, HIGH);
    running_ = true;
  }

  void executeLine() {
    if (strcmp(line_, "STOP") == 0) {
      stop("STOPPED");
      return;
    }
    if (strncmp(line_, "STOP ", 5) == 0 && validId(line_ + 5, strlen(line_ + 5))) {
      stop("STOPPED", line_ + 5);
      return;
    }
    if (strcmp(line_, "PING") == 0) {
      lastPing_ = millis();
      return;
    }
    // During a run, new starts and status requests are discarded.
    if (running_) return;
    if (strcmp(line_, "STATUS") == 0) {
      report("STATUS");
      return;
    }

    const char *idStart = line_ + 4;
    const char *separator = strncmp(line_, "RUN ", 4) == 0 ? strchr(idStart, ' ') : nullptr;
    if (!separator || !validId(idStart, separator - idStart)) {
      report("INVALID_INPUT");
      return;
    }

    char id[ID_LENGTH + 1] = {};
    memcpy(id, idStart, ID_LENGTH);
    uint32_t duration;
    if (!parseDuration(separator + 1, duration)) {
      report("INVALID_DURATION", id);
      return;
    }
    start(id, duration);
  }

  void parseByte(char byte) {
    if (byte == '!') {
      stop("STOPPED", "", "EMERGENCY_STOP");
      inputLength_ = 0;
      discardLine_ = false;
    } else if (byte == '\n') {
      if (!discardLine_ && inputLength_ != 0) {
        line_[inputLength_] = '\0';
        executeLine();
      }
      inputLength_ = 0;
      discardLine_ = false;
    } else if (byte != '\r' && !discardLine_) {
      if (inputLength_ >= sizeof(line_) - 1 || byte < ' ' || byte > '~') {
        inputLength_ = 0;
        discardLine_ = true;
        stop("INVALID_INPUT", "", "INVALID_SERIAL_LINE");
      } else {
        line_[inputLength_++] = byte;
      }
    }
  }
};

PumpController pump;
DryConfirmation dryConfirmation;
ArduinoLEDMatrix matrix;
OneWire oneWire(SOIL_TEMP_PIN);
DallasTemperature soilTemperature(&oneWire);
DHT airSensor(AIR_TEMP_PIN, DHT22);
uint32_t lastSampleMs = 0;
uint32_t lastJoinAttempt = 0;
IPAddress serverAddress;
bool wifiConfigured = false;
bool matrixReady = false;

void drawIndicator(uint8_t (&frame)[8][12], uint8_t column, int8_t row) {
  if (row < 0) return;
  for (uint8_t x = column; x < column + 3; ++x) {
    frame[row][x] = 1;
    frame[row + 1][x] = 1;
  }
}

void showCareMatrix(CareState state) {
  if (!matrixReady) return;
  uint8_t frame[8][12] = {};
  // Left: soil. Center: temperature. Right: light.
  // Top: dry/hot. Middle: normal. Bottom: wet/cold/insufficient light.
  constexpr int8_t soilRows[] = {0, 3, 6};
  constexpr int8_t temperatureRows[] = {6, 3, 0};
  constexpr int8_t lightRows[] = {6, 3};
  drawIndicator(frame, 0, state.soil == INVALID_STATE ? -1 : soilRows[state.soil]);
  drawIndicator(frame, 4, state.temperature == INVALID_STATE ? -1 : temperatureRows[state.temperature]);
  drawIndicator(frame, 8, state.light == INVALID_STATE ? -1 : lightRows[state.light]);
  matrix.renderBitmap(frame, 8, 12);
}

int readAverage(uint8_t pin) {
  constexpr uint8_t samples = 8;
  analogRead(pin);  // Let the ADC settle after switching channels.
  uint32_t sum = 0;
  for (uint8_t i = 0; i < samples; ++i) {
    sum += analogRead(pin);
    delayMicroseconds(100);
  }
  return (sum + samples / 2) / samples;
}

int readMedian(uint8_t pin) {
  constexpr uint8_t samples = 7;
  int values[samples];
  analogRead(pin);
  for (uint8_t i = 0; i < samples; ++i) {
    const int value = analogRead(pin);
    uint8_t j = i;
    while (j > 0 && values[j - 1] > value) {
      values[j] = values[j - 1];
      --j;
    }
    values[j] = value;
    delayMicroseconds(100);
  }
  return values[samples / 2];
}

const char *wifiStatusName(int status) {
  switch (status) {
    case WL_CONNECTED: return "CONNECTED";
    case WL_NO_MODULE: return "NO_MODULE";
    case WL_NO_SSID_AVAIL: return "SSID_NOT_FOUND";
    case WL_CONNECT_FAILED: return "CONNECT_FAILED";
    case WL_CONNECTION_LOST: return "CONNECTION_LOST";
    case WL_DISCONNECTED: return "DISCONNECTED";
    default: return "WAITING";
  }
}

void joinWifiIfDue() {
  if (!wifiConfigured || millis() - lastJoinAttempt < WIFI_RETRY_MS) return;
  lastJoinAttempt = millis();
  if (WiFi.status() == WL_CONNECTED) return;
  const int status = WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  if (Serial) {
    Serial.print("WIFI_JOIN: ");
    Serial.print(wifiStatusName(status));
    Serial.print(" (");
    Serial.print(status);
    Serial.println(")");
  }
}

enum class UploadFailure : int { Request = -1, Connect = -2, Response = -3 };

int sendReading(const JsonDocument &data) {
  char payload[768];
  const size_t bytes = measureJson(data);
  if (bytes >= sizeof(payload)) return static_cast<int>(UploadFailure::Request);
  serializeJson(data, payload, sizeof(payload));

  char headers[384];
  const int headerBytes = snprintf(
      headers, sizeof(headers), "POST /api/v1/readings HTTP/1.1\r\n"
      "Host: %s:%u\r\nContent-Type: application/json\r\n"
      "X-API-Key: %s\r\nContent-Length: %u\r\nConnection: close\r\n\r\n",
      SERVER_IPV4, static_cast<unsigned>(SERVER_PORT), SERVER_API_KEY, static_cast<unsigned>(bytes));
  if (headerBytes <= 0 || static_cast<size_t>(headerBytes) >= sizeof(headers)) {
    return static_cast<int>(UploadFailure::Request);
  }

  WiFiClient client;
  client.setConnectionTimeout(1000);
  client.setTimeout(400);
  if (!client.connect(serverAddress, SERVER_PORT)) {
    client.stop();
    return static_cast<int>(UploadFailure::Connect);
  }
  const bool sent = client.write(reinterpret_cast<const uint8_t *>(headers), headerBytes) ==
                        static_cast<size_t>(headerBytes) &&
                    client.write(reinterpret_cast<const uint8_t *>(payload), bytes) == bytes;
  char response[48] = {};
  if (sent) client.readBytesUntil('\n', response, sizeof(response) - 1);
  client.stop();
  int httpStatus = 0;
  if (!sent || sscanf(response, "HTTP/%*d.%*d %d", &httpStatus) != 1) {
    return static_cast<int>(UploadFailure::Response);
  }
  return httpStatus;
}

void reportNetwork(int wifiStatus, int postStatus) {
  if (!Serial) return;
  if (!wifiConfigured) {
    Serial.println("WIFI: INVALID_CONFIGURATION");
    return;
  }
  Serial.print("WIFI: ");
  Serial.print(wifiStatusName(wifiStatus));
  if (wifiStatus != WL_CONNECTED) {
    Serial.print(" (");
    Serial.print(wifiStatus);
    Serial.println(")");
    return;
  }

  Serial.print(" board=");
  Serial.print(WiFi.localIP());
  Serial.print(" server=");
  Serial.print(SERVER_IPV4);
  Serial.print(":");
  Serial.println(SERVER_PORT);
  Serial.print("WIFI_POST: ");
  switch (static_cast<UploadFailure>(postStatus)) {
    case UploadFailure::Request: Serial.println("INVALID_REQUEST"); break;
    case UploadFailure::Connect: Serial.println("TCP_CONNECT_FAILED"); break;
    case UploadFailure::Response: Serial.println("NO_HTTP_RESPONSE"); break;
    default:
      Serial.print("HTTP ");
      Serial.println(postStatus);
      break;
  }
}

void sampleSensors() {
  soilTemperature.requestTemperatures();
  const float soilTemp = soilTemperature.getTempCByIndex(0);
  const int soil = WIFI_AUTOMATION ? readMedian(SOIL_PIN) : readAverage(SOIL_PIN);
  const int light = WIFI_AUTOMATION ? readMedian(LIGHT_PIN) : readAverage(LIGHT_PIN);

  JsonDocument data;
  data["device_id"] = DEVICE_ID;
  data["uptime_ms"] = millis();
  data["adc_bits"] = ADC_BITS;
  data["light_raw"] = light;
  data["soil_raw"] = soil;
  // Preserve the legacy field consumed by the existing backend.
  data["soil_relative_percent"] = 100.0f * soil / DRY_ADC;
  // Calibrated index for diagnostics: dry = 0%, wet = 100%.
  const float index = 100.0f * (DRY_ADC - soil) / (DRY_ADC - WET_ADC);
  data["soil_wetness_index_percent"] = constrain(index, 0.0f, 100.0f);
  data["soil_outside_calibration"] = soil > DRY_ADC || soil < WET_ADC;
  data["temperature_c"] = nullptr;
  if (isfinite(soilTemp) && soilTemp != DEVICE_DISCONNECTED_C && (!WIFI_AUTOMATION || soilTemp != 85.0f) &&
      soilTemp >= -55.0f && soilTemp <= 125.0f) {
    data["temperature_c"] = soilTemp;
  }
  data["air_temperature_c"] = nullptr;
  if (AIR_SENSOR_ENABLED) {
    const float airTemp = airSensor.readTemperature();
    if (isfinite(airTemp) && airTemp >= -40.0f && airTemp <= 80.0f) {
      data["air_temperature_c"] = airTemp;
    }
  }
  data["watering_state"] = "MANUAL_IDLE";
  if (!WIFI_AUTOMATION) {
    if (Serial) printFrame("USB_JSON: ", data);
    return;
  }

  const int lux = (light * LIGHT_REFERENCE_LUX + LIGHT_REFERENCE_ADC / 2) / LIGHT_REFERENCE_ADC;
  const CareState state = classifyCare(soil, soilTemp, true, lux);
  showCareMatrix(state);
  const bool dry = dryConfirmation.update(state);
  const char *phase = "idle";
  if (!AUTO_WATER_ENABLED) phase = "disabled";
  else if (pump.faulted()) phase = "driver_fault";
  else if (pump.cooling()) phase = "cooldown";
  else if (!validCare(state)) phase = "sensor_fault";
  else if (state.soil == 0 && !pump.autoBudgetAvailable()) phase = "session_limit";
  else if (state.soil == 0) phase = dry ? "starting" : "confirming";
  const bool start = strcmp(phase, "starting") == 0;

  data["watering_state"] = phase;
  JsonObject care = data["care"].to<JsonObject>();
  if (state.soil == INVALID_STATE) care["soil"] = nullptr;
  else care["soil"] = state.soil;
  if (state.temperature == INVALID_STATE) care["temperature"] = nullptr;
  else care["temperature"] = state.temperature;
  care["light"] = state.light;
  care["pump"] = phase;
  care["cycles"] = pump.cycles();
  care["last_run_ms"] = pump.lastAutoRun();
  care["reserved_ms"] = pump.reserved();

  // Network and serial I/O only happen with both motor outputs off.
  const int wifiStatus = wifiConfigured ? WiFi.status() : WL_DISCONNECTED;
  const int postStatus = wifiStatus == WL_CONNECTED ? sendReading(data) : 0;
  if (Serial) {
    reportNetwork(wifiStatus, postStatus);
    printFrame("CARE_JSON: ", data);
  }
  if (start && pump.startAutomatic()) dryConfirmation.reset();
  if (!pump.running()) joinWifiIfDue();
}
}  // namespace

void setup() {
  pump.begin();
  Serial.begin(BAUD_RATE);
  analogReadResolution(ADC_BITS);
  soilTemperature.begin();
  soilTemperature.setResolution(12);
  if (AIR_SENSOR_ENABLED) airSensor.begin();
  if (WIFI_AUTOMATION) {
    matrixReady = matrix.begin();
    wifiConfigured = WIFI_SSID[0] && SERVER_API_KEY[0] && serverAddress.fromString(SERVER_IPV4);
    lastJoinAttempt = millis() - WIFI_RETRY_MS;
  }
  lastSampleMs = millis() - SAMPLE_MS;
}

void loop() {
  const bool wasRunning = pump.running();
  pump.poll();
  // DS18B20 conversion and serial output run only while the pump is OFF.
  if (pump.running()) return;

  if ((WIFI_AUTOMATION || Serial) &&
      (wasRunning || static_cast<uint32_t>(millis() - lastSampleMs) >= SAMPLE_MS)) {
    lastSampleMs = millis();
    sampleSensors();
  }
  delay(1);
}
