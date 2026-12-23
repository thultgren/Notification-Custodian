#include "hub.h"

#include <ArduinoJson.h>

#include <algorithm>
#include <cstring>

#include "http.h"

bool HubUrl::parse(std::string text, HubUrl& out) {
  while (!text.empty() && isspace((unsigned char)text.back())) text.pop_back();
  while (!text.empty() && isspace((unsigned char)text.front())) text.erase(0, 1);
  while (!text.empty() && text.back() == '/') text.pop_back();
  HubUrl url;
  if (text.rfind("https://", 0) == 0) {
    url.tls = true;
    url.port = 443;
    text.erase(0, 8);
  } else if (text.rfind("http://", 0) == 0) {
    text.erase(0, 7);
  } else if (text.find("://") != std::string::npos) {
    return false;
  }
  size_t slash = text.find('/');
  if (slash != std::string::npos) {
    url.path = text.substr(slash);
    text.resize(slash);
  }
  size_t colon = text.find(':');
  if (colon != std::string::npos) {
    std::string port = text.substr(colon + 1);
    if (port.empty() || port.size() > 5 || port.find_first_not_of("0123456789") != std::string::npos) return false;
    int value = atoi(port.c_str());
    if (value < 1 || value > 65535) return false;
    url.port = uint16_t(value);
    text.resize(colon);
  }
  // Only characters that are valid in a name, so that nothing can be added to the request.
  for (unsigned char c : text)
    if (!isalnum(c) && c != '.' && c != '-' && c != '_') return false;
  for (unsigned char c : url.path)
    if (c <= ' ' || c >= 127 || c == '?' || c == '#') return false;
  if (text.empty()) return false;
  url.host = text;
  out = url;
  return true;
}

bool isPrivateAddress(const uint8_t b[4]) {
  return b[0] == 10 || b[0] == 127 || (b[0] == 172 && b[1] >= 16 && b[1] < 32) || (b[0] == 192 && b[1] == 168) ||
         (b[0] == 169 && b[1] == 254) || (b[0] == 100 && b[1] >= 64 && b[1] < 128);
}

static std::string base64(const uint8_t* data, size_t size) {
  static const char* digits = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
  std::string out;
  for (size_t i = 0; i < size; i += 3) {
    uint32_t n = data[i] << 16 | (i + 1 < size ? data[i + 1] << 8 : 0) | (i + 2 < size ? data[i + 2] : 0);
    out += digits[n >> 18];
    out += digits[n >> 12 & 63];
    out += i + 1 < size ? digits[n >> 6 & 63] : '=';
    out += i + 2 < size ? digits[n & 63] : '=';
  }
  return out;
}

// SHA-1, which the WebSocket handshake needs. It isn't used for security.
static std::string sha1Base64(std::string text) {
  uint32_t h[5] = {0x67452301, 0xEFCDAB89, 0x98BADCFE, 0x10325476, 0xC3D2E1F0};
  auto rotate = [](uint32_t x, int n) { return x << n | x >> (32 - n); };
  uint64_t bits = text.size() * 8;
  text += char(0x80);
  while (text.size() % 64 != 56) text += char(0);
  for (int i = 7; i >= 0; i--) text += char(bits >> (i * 8));
  for (size_t at = 0; at < text.size(); at += 64) {
    uint32_t w[80];
    for (int i = 0; i < 16; i++) {
      const uint8_t* p = reinterpret_cast<const uint8_t*>(text.data()) + at + i * 4;
      w[i] = uint32_t(p[0]) << 24 | p[1] << 16 | p[2] << 8 | p[3];
    }
    for (int i = 16; i < 80; i++) w[i] = rotate(w[i - 3] ^ w[i - 8] ^ w[i - 14] ^ w[i - 16], 1);
    uint32_t a = h[0], b = h[1], c = h[2], d = h[3], e = h[4];
    for (int i = 0; i < 80; i++) {
      uint32_t f, k;
      if (i < 20) f = (b & c) | (~b & d), k = 0x5A827999;
      else if (i < 40) f = b ^ c ^ d, k = 0x6ED9EBA1;
      else if (i < 60) f = (b & c) | (b & d) | (c & d), k = 0x8F1BBCDC;
      else f = b ^ c ^ d, k = 0xCA62C1D6;
      uint32_t t = rotate(a, 5) + f + e + k + w[i];
      e = d, d = c, c = rotate(b, 30), b = a, a = t;
    }
    h[0] += a, h[1] += b, h[2] += c, h[3] += d, h[4] += e;
  }
  uint8_t digest[20];
  for (int i = 0; i < 20; i++) digest[i] = uint8_t(h[i / 4] >> (24 - i % 4 * 8));
  return base64(digest, sizeof digest);
}

namespace http {

std::string hostHeader(const HubUrl& url) {
  bool standard = url.port == (url.tls ? 443 : 80);
  return "Host: " + url.host + (standard ? "" : ":" + std::to_string(url.port)) + "\r\n";
}

bool request(Transport& transport, const Platform& platform, const std::string& text, std::string& headers,
             std::string& rest) {
  if (!transport.write(reinterpret_cast<const uint8_t*>(text.data()), text.size())) return false;
  uint64_t deadline = platform.now() + 15000;
  uint8_t chunk[512];
  while (platform.now() < deadline) {
    int size = transport.read(chunk, sizeof chunk);
    if (size > 0) rest.append(reinterpret_cast<char*>(chunk), size);
    size_t end = rest.find("\r\n\r\n");
    if (end != std::string::npos) {
      headers = rest.substr(0, end + 2);
      rest.erase(0, end + 4);
      return true;
    }
    if (size < 0 || rest.size() > 8192) return false;
    if (size == 0) platform.idle();
  }
  return false;
}

int statusOf(const std::string& headers) {
  return headers.rfind("HTTP/1.", 0) == 0 && headers.size() > 12 ? atoi(headers.c_str() + 9) : 0;
}

std::string header(const std::string& headers, std::string name) {
  std::string lower = headers;
  std::transform(lower.begin(), lower.end(), lower.begin(), [](unsigned char c) { return char(tolower(c)); });
  size_t at = lower.find("\r\n" + name + ":");
  if (at == std::string::npos) return "";
  at += name.size() + 3;
  std::string value = headers.substr(at, headers.find("\r\n", at) - at);
  while (!value.empty() && value.front() == ' ') value.erase(0, 1);
  while (!value.empty() && value.back() == ' ') value.pop_back();
  return value;
}

}  // namespace http

using namespace http;

bool pairWithHub(Transport& transport, const Platform& platform, const HubUrl& url, const std::string& code,
                 const std::string& name, std::string& token, std::string& error) {
  if (!transport.connect(url, error)) return false;
  JsonDocument doc;
  doc["code"] = code;
  doc["name"] = ancs::cleanText(name, 64);
  doc["relay_type"] = "esp32";
  std::string body, headers, answer;
  serializeJson(doc, body);
  // HTTP/1.0 keeps the answer simple: the hub closes the connection at its end.
  bool ok = request(transport, platform,
                    "POST " + url.path + "/api/pair HTTP/1.0\r\n" + hostHeader(url) +
                        "Content-Type: application/json\r\nContent-Length: " + std::to_string(body.size()) +
                        "\r\n\r\n" + body,
                    headers, answer);
  uint64_t deadline = platform.now() + 10000;
  uint8_t chunk[256];
  std::string expected = header(headers, "content-length");
  while (ok && platform.now() < deadline && answer.size() < 4096) {
    if (!expected.empty() && answer.size() >= size_t(atoi(expected.c_str()))) break;
    int size = transport.read(chunk, sizeof chunk);
    if (size < 0) break;
    if (size == 0) platform.idle();
    else answer.append(reinterpret_cast<char*>(chunk), size);
  }
  transport.close();
  JsonDocument reply;
  bool json = ok && !deserializeJson(reply, answer);
  int status = statusOf(headers);
  if (json && status / 100 == 2 && reply["token"].is<const char*>()) {
    token = reply["token"].as<std::string>();
    return true;
  }
  if (json && reply["detail"].is<const char*>()) error = reply["detail"].as<std::string>();
  else error = "That address didn't answer like a hub.";
  return false;
}

bool WebSocket::open(const HubUrl& url, const std::string& path, const std::string& token, std::string& error) {
  buffer_.clear();
  message_.clear();
  closeCode_ = 0;
  if (!transport_.connect(url, error)) return false;
  uint8_t random[16];
  for (uint8_t& b : random) b = uint8_t(platform_.random());
  std::string key = base64(random, sizeof random), headers;
  bool ok = request(transport_, platform_,
                    "GET " + url.path + path + " HTTP/1.1\r\n" + hostHeader(url) +
                        "Upgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Version: 13\r\n"
                        "Sec-WebSocket-Key: " + key + "\r\nAuthorization: Bearer " + token + "\r\n\r\n",
                    headers, buffer_);
  if (ok && statusOf(headers) == 101 &&
      header(headers, "sec-websocket-accept") == sha1Base64(key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"))
    return isOpen_ = true;
  transport_.close();
  error = "The hub didn't accept the connection.";
  return false;
}

bool WebSocket::sendFrame(uint8_t opcode, const std::string& payload) {
  std::string frame(1, char(0x80 | opcode));
  if (payload.size() < 126) {
    frame += char(0x80 | payload.size());
  } else {
    if (payload.size() > 0xFFFF) return false;
    frame += char(0x80 | 126);
    frame += char(payload.size() >> 8);
    frame += char(payload.size());
  }
  uint32_t random = platform_.random();
  char mask[4];
  memcpy(mask, &random, 4);
  frame.append(mask, 4);
  for (size_t i = 0; i < payload.size(); i++) frame += char(payload[i] ^ mask[i % 4]);
  if (transport_.write(reinterpret_cast<const uint8_t*>(frame.data()), frame.size())) return true;
  isOpen_ = false;
  transport_.close();
  return false;
}

void WebSocket::close() {
  if (!isOpen_) return;
  sendFrame(8, std::string("\x03\xE8", 2));
  isOpen_ = false;
  transport_.close();
}

bool WebSocket::poll(const std::function<void(const std::string&)>& onText) {
  constexpr size_t kLimit = 16 * 1024;
  uint8_t chunk[512];
  bool closed = false;
  for (int i = 0; isOpen_ && i < 16; i++) {
    int size = transport_.read(chunk, sizeof chunk);
    if (size > 0) buffer_.append(reinterpret_cast<char*>(chunk), size);
    closed = size < 0;
    if (size <= 0) break;
  }
  while (isOpen_ && buffer_.size() >= 2) {
    uint8_t first = buffer_[0], second = buffer_[1];
    size_t size = second & 0x7F, start = 2;
    if (size == 126) {
      if (buffer_.size() < 4) break;
      size = uint8_t(buffer_[2]) << 8 | uint8_t(buffer_[3]);
      start = 4;
    }
    // Reserved bits, a mask, or a frame longer than anything the hub sends.
    if ((first & 0x70) || (second & 0x80) || (second & 0x7F) == 127 || message_.size() + size > kLimit) {
      closed = true;
      break;
    }
    if (buffer_.size() < start + size) break;
    std::string payload = buffer_.substr(start, size);
    buffer_.erase(0, start + size);
    switch (first & 0x0F) {
      case 0:
      case 1:
        message_ += payload;
        if (first & 0x80) {
          std::string message = std::move(message_);
          message_.clear();
          onText(message);
        }
        break;
      case 8:
        if (payload.size() >= 2) closeCode_ = uint8_t(payload[0]) << 8 | uint8_t(payload[1]);
        sendFrame(8, payload.substr(0, 2));
        closed = true;
        break;
      case 9:
        sendFrame(10, payload);
        break;
      default:
        break;
    }
    if (closed) break;
  }
  if (closed && isOpen_) {
    isOpen_ = false;
    transport_.close();
  }
  return isOpen_;
}

void Relay::addPeer(const PeerInfo& info, Link& link) {
  removePeer(info.id);
  Peer& peer = peers_[info.id];
  peer.info = info;
  peer.link = &link;
  if (state_ == State::kConnected) startSession(peer);
}

void Relay::removePeer(const std::string& id) {
  if (!peers_.erase(id)) return;
  JsonDocument doc;
  doc["type"] = "peer.disconnected";
  doc["peer_id"] = id;
  std::string text;
  serializeJson(doc, text);
  if (state_ == State::kConnected) socket_.send(text);
}

Session* Relay::session(const std::string& id) {
  auto it = peers_.find(id);
  return it == peers_.end() ? nullptr : it->second.session.get();
}

void Relay::startSession(Peer& peer) {
  JsonDocument doc;
  doc["type"] = "peer.connected";
  doc["peer_id"] = peer.info.id;
  doc["name"] = ancs::cleanText(peer.info.name, 128);
  if (peer.info.hasRssi) doc["rssi"] = peer.info.rssi;
  if (peer.info.hasOffset) doc["utc_offset_minutes"] = peer.info.offsetMinutes;
  std::string text;
  serializeJson(doc, text);
  socket_.send(text);
  peer.session.reset(new Session(peer.info.id, *peer.link, [this](const std::string& m) { socket_.send(m); },
                                 platform_.random, timing_));
  peer.session->start(platform_.now());
}

void Relay::disconnected(const std::string& problem) {
  for (auto& entry : peers_) entry.second.session.reset();
  if (state_ == State::kStopped) return;
  state_ = State::kWaiting;
  problem_ = problem;
  // Between 75% and 125% of the delay, so that many relays don't return at once.
  retryAt_ = platform_.now() + retryDelay_ * (75 + platform_.random() % 51) / 100;
  retryDelay_ = std::min<uint32_t>(retryDelay_ * 2, 60000);
}

void Relay::poll() {
  if (state_ == State::kStopped) return;
  uint64_t now = platform_.now();
  if (updater_ && !updateId_.empty()) {
    updater_->poll(now);
    if (updater_->state() == Updater::State::kDone) finishUpdate("ok");
    else if (updater_->state() == Updater::State::kFailed) finishUpdate("error");
  }
  if (!socket_.isOpen()) {
    if (now < retryAt_) return;
    state_ = State::kConnecting;
    std::string error;
    if (!socket_.open(url_, "/ws/relay", token_, error)) return disconnected(error);
    lastReceived_ = platform_.now();
    JsonDocument doc;
    doc["type"] = "relay.hello";
    doc["protocol_version"] = 1;
    doc["relay_type"] = "esp32";
    doc["firmware_version"] = version_;
    doc["max_peers"] = maxPeers_;
    if (updater_) {
      doc["board"] = board_;
      doc["features"].add("update");
    }
    std::string text;
    serializeJson(doc, text);
    socket_.send(text);
  }
  socket_.poll([this](const std::string& text) { onMessage(text); });
  now = platform_.now();
  if (socket_.isOpen() && now - lastReceived_ > 60000) socket_.close();
  if (socket_.isOpen() && state_ == State::kConnected) {
    if (now >= nextPing_) {
      nextPing_ = now + heartbeat_;
      socket_.send("{\"type\":\"ping\"}");
    }
    for (auto& entry : peers_) {
      Peer& peer = entry.second;
      if (!peer.session) continue;
      peer.session->poll(now);
      if (peer.session->failed()) {
        peer.session.reset();
        peer.link->reset();
      }
    }
  }
  if (socket_.isOpen()) return;
  switch (socket_.closeCode()) {
    case 4401: problem_ = "The hub no longer knows this relay. Pair it again."; break;
    case 4403: problem_ = "The hub needs an https:// address."; break;
    case 4409: problem_ = "Another relay is using this pairing. Pair this one again."; break;
    case 4426: problem_ = "The hub needs a different firmware version."; break;
    default: return disconnected("The hub closed the connection.");
  }
  state_ = State::kStopped;
  disconnected("");
}

void Relay::finishUpdate(const char* status) {
  socket_.send(ackMessage(updateId_, status, updater_->problem()));
  updateId_.clear();
}

void Relay::onMessage(const std::string& text) {
  lastReceived_ = platform_.now();
  JsonDocument doc;
  if (deserializeJson(doc, text)) return;
  std::string type = doc["type"] | "", peer = doc["peer_id"] | "";
  if (type == "hub.welcome" && state_ == State::kConnecting) {
    state_ = State::kConnected;
    problem_.clear();
    retryDelay_ = 1000;
    heartbeat_ = std::min(50, std::max(5, doc["heartbeat_seconds"] | 20)) * 1000;
    nextPing_ = lastReceived_ + heartbeat_;
    for (auto& entry : peers_) startSession(entry.second);
  } else if (type == "ping") {
    socket_.send("{\"type\":\"pong\"}");
  } else if (type == "cmd.resync") {
    if (Session* s = session(peer)) s->resync(doc["immediate"] | false);
  } else if (type == "cmd.update" && updater_ && updateId_.empty()) {
    updateId_ = doc["cmd_id"] | "";
    updater_->start(platform_, url_, token_, doc["size"] | 0u, doc["sha256"] | "");
    lastReceived_ = platform_.now();
  } else if (type == "cmd.dismiss") {
    std::string id = doc["cmd_id"] | "";
    Session* s = session(peer);
    if (s) s->dismiss(id, doc["session_id"] | "", doc["uid"] | 0u, doc["expected_label"] | "");
    else socket_.send(ackMessage(id, "peer_disconnected"));
  }
}
