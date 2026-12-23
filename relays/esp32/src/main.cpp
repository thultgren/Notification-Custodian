// Notification Custodian relay for ESP32.
// Setup: Wi-Fi over USB (Improv), then the hub's address and a pairing code on a small web page.
#include <Arduino.h>
#include <ESPmDNS.h>
#include <Preferences.h>
#include <WebServer.h>
#include <WiFi.h>
#include <esp_timer.h>

#include "ble.h"
#include "improv.h"
#include "network.h"
#include "update_slot.h"

SET_LOOP_TASK_STACK_SIZE(16 * 1024);

static Preferences preferences;
static NetworkTransport transport, download;
static OtaSlot slot;
static Ble ble;
static std::unique_ptr<Relay> relay;
static WebServer page(80);
static bool pageOpen = false;
static std::string deviceName, hubAddress, token;
static uint64_t pairedAt = 0;
static uint64_t restartAt = 0;
static bool hasWifi = false;

// The hub looks for this in a firmware file, to see what it is.
static const char identity[] = "custodian-relay/" CUSTODIAN_BOARD "/" CUSTODIAN_VERSION "/";

static uint64_t now() { return uint64_t(esp_timer_get_time() / 1000); }
static const Platform platform{now, [] { return uint32_t(esp_random()); }, [] { delay(5); }};

// ---- Saved settings

static std::string load(const char* key) { return preferences.getString(key, "").c_str(); }
static void save(const char* key, const std::string& value) { preferences.putString(key, value.c_str()); }

// ---- Wi-Fi setup over USB

struct SerialPort {
  Stream* stream;
  improv::Parser parser;
};
static SerialPort ports[] = {
    {&Serial, {}},
#if ARDUINO_USB_CDC_ON_BOOT
    {&Serial0, {}},  // S3 boards often have a second USB socket for this one.
#endif
};

static std::string pageAddress() {
  return pageOpen || !relay ? std::string("http://") + WiFi.localIP().toString().c_str() + "/" : hubAddress;
}

static bool joinWifi(const std::string& ssid, const std::string& password) {
  WiFi.disconnect();
  WiFi.begin(ssid.c_str(), password.c_str());
  for (uint64_t end = now() + 20000; now() < end;) {
    if (WiFi.status() == WL_CONNECTED) return true;
    delay(100);
  }
  return false;
}

static void pollSerial(SerialPort& port) {
  auto send = [&](const std::string& m) { port.stream->write(reinterpret_cast<const uint8_t*>(m.data()), m.size()); };
  while (port.stream->available() > 0) {
    auto result = port.parser.feed(uint8_t(port.stream->read()));
    if (result == improv::Parser::kBad) send(improv::errorMessage(improv::kInvalidCommand));
    if (result != improv::Parser::kRequest) continue;
    improv::Request request = port.parser.request();
    bool connected = WiFi.status() == WL_CONNECTED;
    switch (request.command) {
      case improv::kSetWifi:
        send(improv::stateMessage(improv::kProvisioning));
        if (joinWifi(request.ssid, request.password)) {
          save("ssid", request.ssid);
          save("password", request.password);
          hasWifi = true;
          send(improv::errorMessage(improv::kNoError));
          send(improv::stateMessage(improv::kProvisioned));
          send(improv::resultMessage(improv::kSetWifi, {pageAddress()}));
        } else {
          send(improv::errorMessage(improv::kUnableToConnect));
          send(improv::stateMessage(improv::kReady));
          std::string old = load("ssid");
          if (!old.empty()) WiFi.begin(old.c_str(), load("password").c_str());
        }
        break;
      case improv::kGetState:
        send(improv::stateMessage(connected ? improv::kProvisioned : improv::kReady));
        if (connected) send(improv::resultMessage(improv::kGetState, {pageAddress()}));
        break;
      case improv::kGetInfo:
        send(improv::resultMessage(improv::kGetInfo, {"Notification Custodian", CUSTODIAN_VERSION, ESP.getChipModel(), deviceName}));
        break;
      case improv::kScan: {
        int count = WiFi.scanNetworks();
        for (int i = 0; i < count; i++)
          send(improv::resultMessage(improv::kScan, {WiFi.SSID(i).c_str(), std::to_string(WiFi.RSSI(i)),
                                                     WiFi.encryptionType(i) == WIFI_AUTH_OPEN ? "NO" : "YES"}));
        WiFi.scanDelete();
        send(improv::resultMessage(improv::kScan, {}));
        break;
      }
      default:
        send(improv::errorMessage(improv::kUnknownCommand));
    }
  }
}

// ---- Pairing page. It is open only while this relay has no working pairing.

static std::string escape(const std::string& text) {
  std::string out;
  for (char c : text) {
    if (c == '&') out += "&amp;";
    else if (c == '<') out += "&lt;";
    else if (c == '"') out += "&quot;";
    else out += c;
  }
  return out;
}

static void sendPage(int status, const std::string& message, bool form) {
  std::string html =
      "<!doctype html><html lang=en><meta charset=utf-8><meta name=viewport content='width=device-width'>"
      "<title>Custodian relay</title><style>body{font:17px system-ui;max-width:26rem;margin:2rem auto;padding:0 1rem}"
      "input,button{font:inherit;width:100%;box-sizing:border-box;padding:.6rem;margin:.3rem 0 1rem}</style>"
      "<h1>Connect this relay</h1><p role=status>" + escape(message) + "</p>";
  if (form)
    html += "<form method=post><label>Hub address<input name=hub required placeholder='http://192.168.1.20:8080' value=\"" +
            escape(hubAddress) + "\"></label><label>Pairing code<input name=code required autocomplete=off "
            "placeholder=ABCDE-23456></label><button>Pair</button></form>";
  page.sendHeader("Cache-Control", "no-store");
  page.sendHeader("X-Frame-Options", "DENY");
  page.send(status, "text/html", html.c_str());
}

static void setUpPage() {
  static const char* headers[] = {"Origin"};
  page.collectHeaders(headers, 1);
  page.on("/", HTTP_GET, [] { sendPage(200, "In the hub's web app, choose Relays, then Pair a relay.", true); });
  page.on("/", HTTP_POST, [] {
    // Stops other websites from sending this form.
    String origin = page.header("Origin");
    if (origin.length() && origin != "http://" + page.hostHeader()) return sendPage(403, "Open this page directly.", true);
    HubUrl url;
    std::string address = page.arg("hub").c_str(), newToken, error;
    if (!HubUrl::parse(address, url)) return sendPage(400, "Check the hub address.", true);
    hubAddress = address;
    if (!pairWithHub(transport, platform, url, page.arg("code").c_str(), deviceName, newToken, error))
      return sendPage(400, error, true);
    token = newToken;
    save("hub", hubAddress);
    save("token", token);
    sendPage(200, "Paired. Next, pair your iPhone with " + deviceName + " in its Bluetooth settings.", false);
    pairedAt = now();
  });
  page.onNotFound([] { page.send(404, "text/plain", "Not found"); });
}

static void updatePage() {
  bool wanted = WiFi.status() == WL_CONNECTED && (!relay || relay->state() == Relay::State::kStopped);
  if (wanted && !pageOpen) page.begin();
  if (!wanted && pageOpen) page.stop();
  pageOpen = wanted;
  if (pageOpen) page.handleClient();
}

static void startRelay() {
  HubUrl url;
  relay.reset();
  if (token.empty() || !HubUrl::parse(hubAddress, url)) return;
  relay.reset(new Relay(transport, platform, url, token, CUSTODIAN_VERSION, CUSTODIAN_MAX_PHONES));
  relay->allowUpdates(download, slot, CUSTODIAN_BOARD);
  ble.introducePhones(*relay);
}

// ---- Light and button

// Fast blinking: needs setup. Slow blinking: connecting. A short flash every 3 seconds: waiting for an iPhone.
static void updateLight() {
  uint64_t t = now();
  bool on;
  uint8_t red = 0, green = 0, blue = 0;
  if (!hasWifi) on = t % 400 < 200, blue = 20;
  else if (pageOpen) on = t % 400 < 200, red = 20, green = 10;
  else if (!relay || relay->state() != Relay::State::kConnected) on = t % 2000 < 1000, red = 20;
  else on = ble.readyPhones() == 0 && t % 3000 < 100, green = 20;
  static int last = -1;
  int value = on ? red << 16 | green << 8 | blue : 0;
  if (value == last) return;
  last = value;
#if defined(CUSTODIAN_RGB_LED)
  rgbLedWrite(CUSTODIAN_RGB_LED, value >> 16, value >> 8 & 255, value & 255);
#elif defined(CUSTODIAN_LED)
  digitalWrite(CUSTODIAN_LED, value ? HIGH : LOW);
#endif
}

// Hold BOOT for 5 seconds to forget the Wi-Fi, the hub and every iPhone.
static void pollButton() {
  static uint64_t pressedAt = 0;
  if (digitalRead(BOOT_PIN) == HIGH) {
    pressedAt = 0;
  } else if (!pressedAt) {
    pressedAt = now();
  } else if (now() - pressedAt > 5000) {
    preferences.clear();
    ble.forgetPhones();
    ESP.restart();
  }
}

void setup() {
  Serial.setRxBufferSize(1024);
  Serial.begin(115200);
  Serial.println(identity);
#if ARDUINO_USB_CDC_ON_BOOT
  Serial0.setRxBufferSize(1024);
  Serial0.begin(115200);
#endif
  pinMode(BOOT_PIN, INPUT_PULLUP);
#if defined(CUSTODIAN_LED)
  pinMode(CUSTODIAN_LED, OUTPUT);
#endif
  char name[20];
  snprintf(name, sizeof name, "Custodian-%04X", unsigned(ESP.getEfuseMac() >> 32 & 0xFFFF));
  deviceName = name;
  preferences.begin("custodian");
  hubAddress = load("hub");
  token = load("token");

  WiFi.persistent(false);
  WiFi.setHostname(name);
  WiFi.mode(WIFI_STA);
  WiFi.setAutoReconnect(true);
  std::string ssid = load("ssid");
  hasWifi = !ssid.empty();
  if (hasWifi) WiFi.begin(ssid.c_str(), load("password").c_str());
  configTime(0, 0, "pool.ntp.org", "time.google.com");
  MDNS.begin(name);

  ble.begin(deviceName);
  setUpPage();
  startRelay();
}

void loop() {
  for (SerialPort& port : ports) pollSerial(port);
  ble.poll(relay.get(), 5);
  if (relay && WiFi.status() == WL_CONNECTED) relay->poll();
  updatePage();
  if (pairedAt && now() - pairedAt > 1000) {  // Leaves time for the page to arrive.
    pairedAt = 0;
    startRelay();
  }
  bool reachedHub = relay && (relay->state() == Relay::State::kConnected || relay->state() == Relay::State::kStopped);
  confirmUpdate(reachedHub, now());
  if (relay && relay->needsRestart() && !restartAt) restartAt = now() + 1000;  // Lets the answer reach the hub.
  if (restartAt && now() > restartAt) ESP.restart();
  updateLight();
  pollButton();
}
