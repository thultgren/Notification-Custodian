#include "session.h"

#include <ArduinoJson.h>

#include <cstdio>

using namespace ancs;

static std::string text(const JsonDocument& doc) {
  std::string out;
  serializeJson(doc, out);
  return out;
}

std::string ackMessage(const std::string& id, const char* status, const std::string& detail) {
  JsonDocument doc;
  doc["type"] = "cmd.ack";
  doc["cmd_id"] = id;
  doc["status"] = status;
  doc["detail"] = detail;
  return text(doc);
}

void Session::begin(Op op, Target target, const Bytes& data, uint64_t now) {
  op_ = op;
  written_ = false;
  opStart_ = now;
  if (!link_.write(target, data)) onWritten(kUnreachable, now);
}

void Session::poll(uint64_t now) {
  if (failed_) return;
  if (op_ == Op::kNone) next(now);
  else if (written_ && now - opStart_ >= timing_.fetchTimeout) finishRequest(false, false, now);
  else if (!written_ && now - opStart_ >= timing_.writeTimeout) failed_ = true;
  if (inSnapshot_ && now - sessionStart_ >= timing_.snapshotLimit) {
    fetchFailed_ = true;
    endSnapshot();
  }
}

void Session::next(uint64_t now) {
  if (now >= resyncAt_) {
    resyncAt_ = kNever;
    char id[17];
    snprintf(id, sizeof id, "%08lx%08lx", (unsigned long)random_(), (unsigned long)random_());
    session_ = id;
    alerts_.clear();
    fetches_.clear();
    appNames_.clear();
    listening_ = fetchFailed_ = false;
    inSnapshot_ = true;
    sessionStart_ = lastArrival_ = now;
    JsonDocument doc;
    doc["type"] = "snapshot.begin";
    doc["peer_id"] = peer_;
    doc["session_id"] = session_;
    send_(text(doc));
    // Unsubscribe first, so that subscribing starts a new session with a replay.
    begin(Op::kStop, Target::kNotificationSourceCccd, {0, 0}, now);
    return;
  }
  // Dismissals go first: the hub only waits 3 seconds for an answer.
  while (op_ == Op::kNone && !dismissals_.empty() && now >= nextDismissAt_) nextDismissal(now);
  while (op_ == Op::kNone && !fetches_.empty()) {
    uint32_t uid = fetches_.front();
    fetches_.pop_front();
    auto it = alerts_.find(uid);
    if (it == alerts_.end()) continue;
    it->second.queued = false;
    current_ = it->second.event;
    auto ids = attributesFor(current_.flags);
    answer_ = Assembler::forAlert(uid, ids);
    begin(Op::kFetch, Target::kControlPoint, getAttributes(uid, ids), now);
    return;
  }
  if (op_ == Op::kNone && inSnapshot_ && listening_ && now - lastArrival_ >= timing_.quiet) endSnapshot();
}

void Session::endSnapshot() {
  inSnapshot_ = false;
  JsonDocument doc;
  doc["type"] = "snapshot.end";
  doc["peer_id"] = peer_;
  doc["session_id"] = session_;
  doc["complete"] = !fetchFailed_;
  send_(text(doc));
  if (fetchFailed_) requestResync(timing_.retryAfterFailure);
}

void Session::requestResync(uint32_t minimumAge) { resyncAt_ = std::min(resyncAt_, sessionStart_ + minimumAge); }
void Session::resync(bool immediate) { requestResync(immediate ? 0 : timing_.resyncInterval); }

void Session::onNotificationSource(const uint8_t* data, size_t length, uint64_t now) {
  Event e;
  // Until the new subscription starts, anything that arrives belongs to the old session.
  if (!listening_ || !parseEvent(data, length, e)) return;
  auto it = alerts_.find(e.uid);
  if (e.id == kRemoved) {
    if (it == alerts_.end()) return;
    bool announced = it->second.announced;
    alerts_.erase(it);
    if (announced) sendRemoved(e.uid);
    return;
  }
  if (it == alerts_.end()) {
    it = alerts_.emplace(e.uid, Known()).first;
    if (e.flags & kPreExisting) lastArrival_ = now;
  } else if (e.id == kAdded && it->second.announced) {
    return;  // iOS may announce an alert again. Only a change needs a new fetch.
  }
  it->second.event = e;
  it->second.tries = 0;
  queue(e.uid, it->second);
  if (op_ == Op::kNone) next(now);
}

void Session::queue(uint32_t uid, Known& known) {
  if (known.queued) return;
  known.queued = true;
  fetches_.push_back(uid);
}

void Session::onWritten(int error, uint64_t now) {
  switch (op_) {
    case Op::kNone:
      return;
    case Op::kStop:
      begin(Op::kData, Target::kDataSourceCccd, {1, 0}, now);
      return;
    case Op::kData:
      if (error) {
        failed_ = true;
        return;
      }
      listening_ = true;  // The replay can start before the next write is confirmed.
      begin(Op::kSource, Target::kNotificationSourceCccd, {1, 0}, now);
      return;
    case Op::kSource:
      if (error) {
        failed_ = true;
        return;
      }
      lastArrival_ = now;
      op_ = Op::kNone;
      break;
    case Op::kDismiss: {
      char detail[8];
      snprintf(detail, sizeof detail, "0x%02X", error & 0xFF);
      if (error == 0) send_(ackMessage(dismissId_, "ok"));
      else if (error == kInvalidParameter) send_(ackMessage(dismissId_, "uid_gone"));
      else if (error == kUnreachable) send_(ackMessage(dismissId_, "peer_disconnected"));
      else send_(ackMessage(dismissId_, "error", detail));
      nextDismissAt_ = now + timing_.dismissSpacing;
      op_ = Op::kNone;
      break;
    }
    case Op::kFetch:
    case Op::kAppName:
      if (error) {
        finishRequest(false, error == kInvalidParameter, now);
        return;
      }
      written_ = true;
      opStart_ = now;
      // The answer can arrive before the confirmation.
      if (answer_.state() != Assembler::kNeedMore) finishRequest(answer_.state() == Assembler::kComplete, false, now);
      return;
  }
  next(now);
}

void Session::onDataSource(const uint8_t* data, size_t length, uint64_t now) {
  if (op_ != Op::kFetch && op_ != Op::kAppName) return;
  auto state = answer_.append(data, length);
  if (written_ && state != Assembler::kNeedMore) finishRequest(state == Assembler::kComplete, false, now);
}

void Session::finishRequest(bool ok, bool gone, uint64_t now) {
  Op op = op_;
  op_ = Op::kNone;
  if (op == Op::kAppName) {
    std::string appId = alertText_.value(kAppId);
    std::string name = ok ? cleanText(answer_.value(0), 128) : "";  // Only for display, so it may be empty.
    if (appNames_.size() >= 100) appNames_.clear();
    appNames_[appId] = name;
    sendAlert(name);
    next(now);
    return;
  }
  auto it = alerts_.find(current_.uid);
  if (it == alerts_.end()) {
    // Removed while its text was on the way.
  } else if (gone) {
    bool announced = it->second.announced;
    alerts_.erase(it);
    if (announced) sendRemoved(current_.uid);
  } else if (!ok) {
    if (++it->second.tries < 3) queue(current_.uid, it->second);
    else {
      fetchFailed_ = true;
      if (!inSnapshot_) requestResync(timing_.retryAfterFailure);
    }
  } else {
    alertText_ = std::move(answer_);
    std::string appId = alertText_.value(kAppId);
    auto name = appNames_.find(appId);
    if (name == appNames_.end()) {
      answer_ = Assembler::forAppName(appId);
      begin(Op::kAppName, Target::kControlPoint, getAppName(appId), now);
      return;
    }
    sendAlert(name->second);
  }
  next(now);
}

void Session::sendAlert(const std::string& appName) {
  auto it = alerts_.find(current_.uid);
  if (it == alerts_.end()) return;
  Known& known = it->second;
  known.negativeLabel = cleanText(alertText_.value(kNegativeLabel), 64);
  JsonDocument doc;
  doc["type"] = "ancs.event";
  doc["peer_id"] = peer_;
  doc["session_id"] = session_;
  doc["uid"] = current_.uid;
  doc["event"] = known.announced ? "modified" : "added";
  JsonArray flags = doc["flags"].to<JsonArray>();
  if (current_.flags & kSilent) flags.add("silent");
  if (current_.flags & kImportant) flags.add("important");
  if (current_.flags & kPreExisting) flags.add("pre_existing");
  if (current_.flags & kPositive) flags.add("positive_action");
  if (current_.flags & kNegative) flags.add("negative_action");
  doc["category"] = current_.category;
  doc["app_id"] = cleanText(alertText_.value(kAppId), 255);
  doc["app_name"] = appName;
  doc["title"] = cleanText(alertText_.value(kTitle), 128);
  doc["subtitle"] = cleanText(alertText_.value(kSubtitle), 128);
  doc["message"] = cleanText(alertText_.value(kMessage), 512);
  doc["date"] = cleanText(alertText_.value(kDate), 32);
  if (current_.flags & kPositive) doc["positive_label"] = cleanText(alertText_.value(kPositiveLabel), 64);
  if (current_.flags & kNegative) doc["negative_label"] = known.negativeLabel;
  known.announced = true;
  send_(text(doc));
}

void Session::sendRemoved(uint32_t uid) {
  JsonDocument doc;
  doc["type"] = "ancs.event";
  doc["peer_id"] = peer_;
  doc["session_id"] = session_;
  doc["uid"] = uid;
  doc["event"] = "removed";
  send_(text(doc));
}

void Session::dismiss(std::string id, std::string session, uint32_t uid, std::string label) {
  dismissals_.push_back({std::move(id), std::move(session), std::move(label), uid});
}

void Session::nextDismissal(uint64_t now) {
  Dismissal d = std::move(dismissals_.front());
  dismissals_.pop_front();
  auto it = alerts_.find(d.uid);
  const char* refusal = nullptr;
  if (d.session != session_) refusal = "stale_session";
  else if (it == alerts_.end()) refusal = "uid_gone";
  // Checked here as well as in the hub. Nothing may ever decline a call.
  else if (it->second.event.category == kIncomingCall || !(it->second.event.flags & kNegative) ||
           it->second.negativeLabel.empty() || it->second.negativeLabel != d.label)
    refusal = "label_not_allowed";
  if (refusal) {
    send_(ackMessage(d.id, refusal));
    return;
  }
  dismissId_ = d.id;
  begin(Op::kDismiss, Target::kControlPoint, ancs::dismiss(d.uid), now);
}
