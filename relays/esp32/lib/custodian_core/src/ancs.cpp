#include "ancs.h"

namespace ancs {

static void put32(Bytes& out, uint32_t value) {
  for (int shift = 0; shift < 32; shift += 8) out.push_back(uint8_t(value >> shift));
}

bool parseEvent(const uint8_t* d, size_t length, Event& e) {
  if (length != 8 || d[0] > kRemoved) return false;
  e.id = d[0];
  e.flags = d[1];
  e.category = d[2];
  e.uid = d[4] | d[5] << 8 | d[6] << 16 | uint32_t(d[7]) << 24;
  return true;
}

std::vector<uint8_t> attributesFor(uint8_t flags) {
  std::vector<uint8_t> ids{kAppId, kTitle, kSubtitle, kMessage, kDate};
  if (flags & kPositive) ids.push_back(kPositiveLabel);
  if (flags & kNegative) ids.push_back(kNegativeLabel);
  return ids;
}

Bytes getAttributes(uint32_t uid, const std::vector<uint8_t>& ids) {
  Bytes out{0};
  put32(out, uid);
  for (uint8_t id : ids) {
    out.push_back(id);
    int limit = id == kMessage ? 512 : id == kTitle || id == kSubtitle ? 128 : 0;
    if (limit) {
      out.push_back(uint8_t(limit));
      out.push_back(uint8_t(limit >> 8));
    }
  }
  return out;
}

Bytes getAppName(const std::string& appId) {
  Bytes out{1};
  out.insert(out.end(), appId.begin(), appId.end());
  out.push_back(0);
  out.push_back(0);
  return out;
}

Bytes dismiss(uint32_t uid) {
  Bytes out{2};
  put32(out, uid);
  out.push_back(1);
  return out;
}

Assembler Assembler::forAlert(uint32_t uid, const std::vector<uint8_t>& ids) {
  Bytes prefix{0};
  put32(prefix, uid);
  return Assembler(std::move(prefix), ids);
}

Assembler Assembler::forAppName(const std::string& appId) {
  Bytes prefix = getAppName(appId);
  prefix.pop_back();
  return Assembler(std::move(prefix), {0});
}

Assembler::State Assembler::append(const uint8_t* data, size_t length) {
  if (state_ != kNeedMore) return state_;
  if (buffer_.size() + length > 4096) return state_ = kInvalid;
  buffer_.insert(buffer_.end(), data, data + length);
  return state_ = parse();
}

Assembler::State Assembler::parse() {
  size_t size = buffer_.size();
  for (size_t i = 0; i < size && i < prefix_.size(); i++)
    if (buffer_[i] != prefix_[i]) return kInvalid;
  size_t at = prefix_.size();
  for (uint8_t id : ids_) {
    if (at < size && buffer_[at] != id) return kInvalid;
    if (at + 3 > size) return kNeedMore;
    size_t length = buffer_[at + 1] | buffer_[at + 2] << 8;
    at += 3;
    if (at + length > size) return kNeedMore;
    values_[id].assign(buffer_.begin() + at, buffer_.begin() + at + length);
    at += length;
  }
  return at == size ? kComplete : at > size ? kNeedMore : kInvalid;
}

std::string Assembler::value(uint8_t id) const {
  auto it = values_.find(id);
  return it == values_.end() ? "" : it->second;
}

std::string cleanText(const std::string& text, size_t maxBytes) {
  std::string out;
  for (size_t i = 0; i < text.size();) {
    uint8_t c = text[i];
    size_t size = c < 0x80 ? 1 : c >= 0xC2 && c < 0xE0 ? 2 : (c & 0xF0) == 0xE0 ? 3 : c >= 0xF0 && c < 0xF5 ? 4 : 0;
    bool ok = size && i + size <= text.size();
    for (size_t k = 1; ok && k < size; k++) ok = (uint8_t(text[i + k]) & 0xC0) == 0x80;
    if (ok && size > 2) {
      uint8_t next = text[i + 1];
      // Overlong forms, surrogates and values above U+10FFFF.
      ok = !(c == 0xE0 && next < 0xA0) && !(c == 0xED && next >= 0xA0) && !(c == 0xF0 && next < 0x90) &&
           !(c == 0xF4 && next >= 0x90);
    }
    if (!ok) {
      i++;
      continue;
    }
    if (out.size() + size > maxBytes) break;
    out.append(text, i, size);
    i += size;
  }
  return out;
}

static bool plausible(int minutes) { return minutes >= -12 * 60 && minutes <= 14 * 60; }

bool offsetFromLocalTimeInfo(const uint8_t* d, size_t length, int& minutes) {
  if (length < 2 || (d[1] != 0 && d[1] != 2 && d[1] != 4 && d[1] != 8)) return false;
  minutes = int8_t(d[0]) * 15 + d[1] * 15;  // Both are in quarter hours. The second is daylight saving.
  return int8_t(d[0]) != -128 && plausible(minutes);
}

bool offsetFromCurrentTime(const uint8_t* d, size_t length, int64_t utcSeconds, int& minutes) {
  if (length < 7) return false;
  int year = d[0] | d[1] << 8, month = d[2], day = d[3];
  if (year < 2020 || month < 1 || month > 12 || day < 1) return false;
  // Days since 1970, counting years from March so that leap days come last.
  int y = month <= 2 ? year - 1 : year, m = month <= 2 ? month + 9 : month - 3;
  int64_t days = int64_t(y) * 365 + y / 4 - y / 100 + y / 400 + (m * 153 + 2) / 5 + day - 1 - 719468;
  int64_t local = days * 86400 + d[4] * 3600 + d[5] * 60 + d[6];
  int64_t difference = local - utcSeconds;
  int quarters = int((difference + (difference >= 0 ? 450 : -450)) / 900);
  int64_t error = difference - int64_t(quarters) * 900;
  minutes = quarters * 15;
  return error > -120 && error < 120 && plausible(minutes);
}

}  // namespace ancs
