// Improv Wi-Fi over serial (improv-wifi.com/serial), so a web page can set up the Wi-Fi.
#pragma once
#include <cstdint>
#include <string>
#include <vector>

namespace improv {

enum State : uint8_t { kReady = 2, kProvisioning = 3, kProvisioned = 4 };
enum Error : uint8_t { kNoError = 0, kInvalidCommand = 1, kUnknownCommand = 2, kUnableToConnect = 3 };
enum Command : uint8_t { kSetWifi = 1, kGetState = 2, kGetInfo = 3, kScan = 4 };

struct Request {
  uint8_t command = 0;
  std::string ssid, password;
};

class Parser {
 public:
  enum Result { kNothing, kRequest, kBad };
  // Give it every byte that arrives. Other text on the line is ignored.
  Result feed(uint8_t byte);
  const Request& request() const { return request_; }

 private:
  std::string buffer_;
  Request request_;
};

std::string stateMessage(State state);
std::string errorMessage(Error error);
std::string resultMessage(uint8_t command, const std::vector<std::string>& values);

}  // namespace improv
