// Speaks ANCS at the byte level, like an iPhone. Answers arrive later, in small pieces.
#pragma once
#include <cstdlib>
#include <ctime>
#include <functional>
#include <optional>

#include "session.h"

struct FakeAlert {
  std::string app, title, message, label = "Clear";
  uint8_t category = 0;
};

class FakePhone : public Link {
 public:
  using Deliver = std::function<Session*()>;
  explicit FakePhone(Deliver session) : session_(std::move(session)) {}

  std::vector<FakeAlert> alerts;
  std::vector<std::string> actions;
  std::function<std::optional<int>(const ancs::Bytes&)> intercept;  // Return an error, or 0 for no answer.
  int subscriptions = 0, resets = 0;
  size_t mtu = 20;

  void add(const FakeAlert& alert) {
    alerts.push_back(alert);
    if (subscribed_) announce(alert, false);
  }

  void change(const std::string& title, const std::string& to) {
    for (auto& a : alerts) if (a.title == title) a.title = to;
    for (auto& [uid, a] : uids_) if (a.title == title) { a.title = to; source(1, uid, a, false); }
  }

  void repeat(const std::string& title) { for (auto& [uid, a] : uids_) if (a.title == title) source(0, uid, a, true); }

  void remove(const std::string& title) {
    for (size_t i = 0; i < alerts.size(); i++) if (alerts[i].title == title) { alerts.erase(alerts.begin() + i); break; }
    for (auto it = uids_.begin(); it != uids_.end(); ++it)
      if (it->second.title == title) {
        source(2, it->first, it->second, false);
        uids_.erase(it);
        break;
      }
  }

  bool write(Target target, const ancs::Bytes& data) override {
    if (target == Target::kDataSourceCccd) written(0);
    else if (target == Target::kNotificationSourceCccd) subscribe(data[0]);
    else control(data);
    return true;
  }
  void reset() override { resets++; }

  // Delivers everything that is waiting, including what the deliveries cause.
  void run(uint64_t now) {
    while (!pending_.empty()) {
      auto action = std::move(pending_.front());
      pending_.pop_front();
      if (Session* s = session_()) action(*s, now);
    }
  }
  void disconnect() { pending_.clear(); uids_.clear(); subscribed_ = false; }

 private:
  void written(int error) { pending_.push_back([=](Session& s, uint64_t now) { s.onWritten(error, now); }); }

  void subscribe(bool on) {
    subscribed_ = on;
    uids_.clear();
    if (on) {
      subscriptions++;
      nextUid_ = uint32_t(rand()) * 2;  // UIDs only mean something within a session.
      for (const auto& alert : alerts) announce(alert, true);  // Even before the write is confirmed.
    }
    written(0);
  }

  void announce(const FakeAlert& alert, bool old) {
    uids_[nextUid_] = alert;
    source(0, nextUid_++, alert, old);
  }

  void source(uint8_t kind, uint32_t uid, const FakeAlert& a, bool old) {
    uint8_t flags = (old ? 4 : 0) | (a.label.empty() ? 0 : 16);
    ancs::Bytes p{kind, flags, a.category, 1, uint8_t(uid), uint8_t(uid >> 8), uint8_t(uid >> 16), uint8_t(uid >> 24)};
    pending_.push_back([=](Session& s, uint64_t now) { s.onNotificationSource(p.data(), p.size(), now); });
  }

  void control(const ancs::Bytes& c) {
    if (intercept)
      if (auto error = intercept(c)) return written(*error);
    if (c[0] == 1) {
      std::string name = "App " + std::string(c.begin() + 1, c.end() - 2);
      ancs::Bytes out(c.begin(), c.end() - 1);
      field(out, 0, name, 1000);
      written(0);
      return answer(out);
    }
    uint32_t uid = c[1] | c[2] << 8 | c[3] << 16 | uint32_t(c[4]) << 24;
    auto it = uids_.find(uid);
    if (it == uids_.end()) return written(ancs::kInvalidParameter);
    FakeAlert a = it->second;
    if (c[0] == 2) {
      actions.push_back(std::to_string(c[5]) + ":" + a.title);
      written(0);
      return remove(a.title);
    }
    char date[20];
    time_t now = time(nullptr);
    strftime(date, sizeof date, "%Y%m%dT%H%M%S", gmtime(&now));
    ancs::Bytes out(c.begin(), c.begin() + 5);
    for (size_t i = 5; i < c.size();) {
      uint8_t id = c[i++];
      size_t limit = 65535;
      if (id >= 1 && id <= 3) { limit = c[i] | c[i + 1] << 8; i += 2; }
      field(out, id, id == 0 ? a.app : id == 1 ? a.title : id == 3 ? a.message : id == 5 ? date : id == 7 ? a.label : "", limit);
    }
    // Sometimes the answer comes before the confirmation of the write.
    if (uid % 2) { answer(out); written(0); } else { written(0); answer(out); }
  }

  static void field(ancs::Bytes& out, uint8_t id, const std::string& value, size_t limit) {
    size_t size = std::min(limit, value.size());
    out.insert(out.end(), {id, uint8_t(size), uint8_t(size >> 8)});
    out.insert(out.end(), value.begin(), value.begin() + size);
  }

  void answer(const ancs::Bytes& data) {
    for (size_t at = 0; at < data.size(); at += mtu) {
      ancs::Bytes part(data.begin() + at, data.begin() + std::min(at + mtu, data.size()));
      pending_.push_back([=](Session& s, uint64_t now) { s.onDataSource(part.data(), part.size(), now); });
    }
  }

  Deliver session_;
  std::deque<std::function<void(Session&, uint64_t)>> pending_;
  std::map<uint32_t, FakeAlert> uids_;
  uint32_t nextUid_ = 0;
  bool subscribed_ = false;
};
