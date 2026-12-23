// Runs ANCS for one phone. It never blocks: each call does a little work and returns.
// Everything must be called from the same task.
#pragma once
#include <deque>
#include <functional>
#include <string>
#include <unordered_map>

#include "ancs.h"

enum class Target { kControlPoint, kDataSourceCccd, kNotificationSourceCccd };

struct Link {
  virtual ~Link() = default;
  // Starts a write with response. The result arrives later through Session::onWritten.
  virtual bool write(Target target, const ancs::Bytes& data) = 0;
  // Drops the Bluetooth connection, so that the phone reconnects from the start.
  virtual void reset() = 0;
};

struct Timing {
  uint32_t quiet = 3000, snapshotLimit = 15000, fetchTimeout = 5000, resyncInterval = 30000;
  uint32_t retryAfterFailure = 300000, dismissSpacing = 250, writeTimeout = 32000;
};

class Session {
 public:
  using Send = std::function<void(const std::string& json)>;
  static constexpr int kUnreachable = -1;

  Session(std::string peerId, Link& link, Send send, uint32_t (*random)(), Timing timing = Timing())
      : peer_(std::move(peerId)), link_(link), send_(std::move(send)), random_(random), timing_(timing) {}

  void start(uint64_t now) { resyncAt_ = now; poll(now); }
  void poll(uint64_t now);
  void onNotificationSource(const uint8_t* data, size_t length, uint64_t now);
  void onDataSource(const uint8_t* data, size_t length, uint64_t now);
  // 0 for success, an ATT error code, or kUnreachable.
  void onWritten(int error, uint64_t now);

  void dismiss(std::string id, std::string session, uint32_t uid, std::string label);
  void resync(bool immediate);
  bool failed() const { return failed_; }

 private:
  enum class Op { kNone, kStop, kData, kSource, kFetch, kAppName, kDismiss };
  struct Known {
    ancs::Event event;
    std::string negativeLabel;
    bool announced = false, queued = false;
    uint8_t tries = 0;
  };
  struct Dismissal { std::string id, session, label; uint32_t uid; };

  void begin(Op op, Target target, const ancs::Bytes& data, uint64_t now);
  void next(uint64_t now);
  void nextDismissal(uint64_t now);
  void finishRequest(bool ok, bool gone, uint64_t now);
  void queue(uint32_t uid, Known& known);
  void sendAlert(const std::string& appName);
  void sendRemoved(uint32_t uid);
  void endSnapshot();
  void requestResync(uint32_t minimumAge);

  std::string peer_;
  Link& link_;
  Send send_;
  uint32_t (*random_)();
  Timing timing_;

  std::string session_;
  std::unordered_map<uint32_t, Known> alerts_;
  std::deque<uint32_t> fetches_;
  std::deque<Dismissal> dismissals_;
  std::map<std::string, std::string> appNames_;

  Op op_ = Op::kNone;
  bool written_ = false;
  uint64_t opStart_ = 0, nextDismissAt_ = 0;
  ancs::Event current_;
  ancs::Assembler alertText_, answer_;
  std::string dismissId_;

  bool listening_ = false, inSnapshot_ = false, fetchFailed_ = false, failed_ = false;
  uint64_t sessionStart_ = 0, lastArrival_ = 0;
  uint64_t resyncAt_ = kNever;
  static constexpr uint64_t kNever = UINT64_MAX;
};

std::string ackMessage(const std::string& id, const char* status, const std::string& detail = "");
