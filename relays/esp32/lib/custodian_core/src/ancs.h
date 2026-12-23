// ANCS packets, written from Apple's specification. No Arduino code, so it can be tested on a PC.
#pragma once
#include <cstddef>
#include <cstdint>
#include <map>
#include <string>
#include <vector>

namespace ancs {

using Bytes = std::vector<uint8_t>;

constexpr const char* kService = "7905F431-B5CE-4E99-A40F-4B1E122D00D0";
constexpr const char* kNotificationSource = "9FBF120D-6301-42D9-8C58-25E699A21DBD";
constexpr const char* kControlPoint = "69D1D8F3-45E1-49A8-9821-9BBDFDAAD9D9";
constexpr const char* kDataSource = "22EAC6E9-24D6-4BB5-BE44-B36ACE7C7BFB";

enum EventId : uint8_t { kAdded = 0, kModified = 1, kRemoved = 2 };
enum Flag : uint8_t { kSilent = 1, kImportant = 2, kPreExisting = 4, kPositive = 8, kNegative = 16 };
enum Attribute : uint8_t {
  kAppId = 0, kTitle = 1, kSubtitle = 2, kMessage = 3, kDate = 5, kPositiveLabel = 6, kNegativeLabel = 7
};
constexpr uint8_t kIncomingCall = 1;
constexpr int kInvalidParameter = 0xA2;

struct Event {
  uint8_t id = 0, flags = 0, category = 0;
  uint32_t uid = 0;
};
bool parseEvent(const uint8_t* data, size_t length, Event& event);

// The attributes to ask for. The limits must match every other relay.
std::vector<uint8_t> attributesFor(uint8_t flags);
Bytes getAttributes(uint32_t uid, const std::vector<uint8_t>& ids);
Bytes getAppName(const std::string& appId);
Bytes dismiss(uint32_t uid);

// Joins the fragments of one answer.
class Assembler {
 public:
  enum State { kNeedMore, kComplete, kInvalid };
  Assembler() = default;
  Assembler(Bytes prefix, std::vector<uint8_t> ids) : prefix_(std::move(prefix)), ids_(std::move(ids)) {}
  static Assembler forAlert(uint32_t uid, const std::vector<uint8_t>& ids);
  static Assembler forAppName(const std::string& appId);

  State append(const uint8_t* data, size_t length);
  State state() const { return state_; }
  std::string value(uint8_t id) const;

 private:
  State parse();
  Bytes prefix_, buffer_;
  std::vector<uint8_t> ids_;
  std::map<uint8_t, std::string> values_;
  State state_ = kNeedMore;
};

// Shortens text to a number of bytes, and drops broken UTF-8 such as a character cut in half.
std::string cleanText(const std::string& text, size_t maxBytes);

// Bluetooth Current Time service. Both return false if the phone doesn't say.
bool offsetFromLocalTimeInfo(const uint8_t* data, size_t length, int& minutes);
bool offsetFromCurrentTime(const uint8_t* data, size_t length, int64_t utcSeconds, int& minutes);

}  // namespace ancs
