// Downloads new firmware from the hub in small steps, so that alerts keep flowing.
#pragma once
#include <cstddef>
#include <cstdint>
#include <string>

struct HubUrl;
struct Transport;
struct Platform;

class Sha256 {
 public:
  void add(const uint8_t* data, size_t size);
  std::string hex();  // Call once, at the end.

 private:
  void block(const uint8_t* p);
  uint32_t h_[8] = {0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19};
  uint8_t buffer_[64];
  size_t used_ = 0;
  uint64_t total_ = 0;
};

// Where the new firmware is written.
struct FirmwareSlot {
  virtual ~FirmwareSlot() = default;
  virtual bool begin(size_t size) = 0;
  virtual bool write(const uint8_t* data, size_t size) = 0;
  virtual bool finish() = 0;  // Checks the firmware and starts it at the next restart.
  virtual void cancel() = 0;
};

class Updater {
 public:
  enum class State { kIdle, kReceiving, kDone, kFailed };
  Updater(Transport& transport, FirmwareSlot& slot) : transport_(transport), slot_(slot) {}
  // Blocks while it connects, like the relay itself.
  void start(const Platform& platform, const HubUrl& url, const std::string& token, size_t size, std::string sha256);
  void poll(uint64_t now);
  State state() const { return state_; }
  const std::string& problem() const { return problem_; }

 private:
  void receive(const uint8_t* data, size_t size);
  void fail(const char* problem);
  Transport& transport_;
  FirmwareSlot& slot_;
  State state_ = State::kIdle;
  std::string problem_, expected_;
  size_t left_ = 0;
  uint64_t lastData_ = 0;
  Sha256 hash_;
};
