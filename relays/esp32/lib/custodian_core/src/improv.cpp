#include "improv.h"

namespace improv {

static const std::string kHeader = std::string("IMPROV") + char(1);

static uint8_t sum(const std::string& text) {
  uint8_t total = 0;
  for (char c : text) total += uint8_t(c);
  return total;
}

static std::string packet(uint8_t type, const std::string& data) {
  std::string out = kHeader + char(type) + char(data.size()) + data;
  out += char(sum(out));
  return out + "\n";
}

std::string stateMessage(State state) { return packet(1, std::string(1, char(state))); }
std::string errorMessage(Error error) { return packet(2, std::string(1, char(error))); }

std::string resultMessage(uint8_t command, const std::vector<std::string>& values) {
  std::string body;
  for (const auto& value : values) {
    if (body.size() + 1 + value.size() > 250) break;
    body += char(value.size());
    body += value;
  }
  return packet(4, std::string(1, char(command)) + char(body.size()) + body);
}

Parser::Result Parser::feed(uint8_t byte) {
  buffer_ += char(byte);
  if (buffer_.size() <= kHeader.size()) {
    if (kHeader.compare(0, buffer_.size(), buffer_) != 0) buffer_ = byte == 'I' ? "I" : "";
    return kNothing;
  }
  if (buffer_.size() < 10 || buffer_.size() < 10u + uint8_t(buffer_[8])) return kNothing;
  std::string message = std::move(buffer_);
  buffer_.clear();
  uint8_t expected = message.back();
  message.pop_back();
  if (message[7] != 3) return kNothing;
  if (sum(message) != expected) return kBad;
  std::string data = message.substr(9);
  if (data.size() < 2 || data.size() != 2u + uint8_t(data[1])) return kBad;
  request_ = Request();
  request_.command = data[0];
  if (request_.command != kSetWifi) return kRequest;
  size_t at = 2;
  for (std::string* field : {&request_.ssid, &request_.password}) {
    if (at >= data.size()) return kBad;
    size_t size = uint8_t(data[at++]);
    if (at + size > data.size()) return kBad;
    *field = data.substr(at, size);
    at += size;
  }
  return request_.ssid.empty() ? kBad : kRequest;
}

}  // namespace improv
