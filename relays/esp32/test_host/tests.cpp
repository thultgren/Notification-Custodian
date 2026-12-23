#include <ArduinoJson.h>

#include <cstdio>

#include "fake_phone.h"
#include "hub.h"
#include "improv.h"

static int failures = 0;
#define CHECK(x) do { if (!(x)) { printf("  %s:%d: %s\n", __FILE__, __LINE__, #x); failures++; } } while (0)

static uint64_t clockMs = 1000;
static uint32_t randomValue() { return uint32_t(rand()) << 1 ^ uint32_t(rand()); }

// A session with a pretend clock, so the tests take no time.
struct Rig {
  std::vector<JsonDocument> sent;
  FakePhone phone{[this] { return &session; }};
  Session session{"phone1", phone, [this](const std::string& m) {
                    JsonDocument doc;
                    CHECK(!deserializeJson(doc, m));
                    sent.push_back(doc);
                  }, randomValue};

  void run(uint64_t ms) {
    for (uint64_t end = clockMs + ms; clockMs < end; clockMs += 10) {
      phone.run(clockMs);
      session.poll(clockMs);
    }
  }
  std::vector<JsonDocument> of(const std::string& type, const std::string& event = "") {
    std::vector<JsonDocument> out;
    for (auto& m : sent) if (m["type"] == type && (event.empty() || m["event"] == event)) out.push_back(m);
    return out;
  }
};

static void snapshotArrivesInOrder() {
  Rig r;
  for (int i = 0; i < 20; i++) r.phone.add({"com.example", "Alert " + std::to_string(i), std::string(300, 'x')});
  r.session.start(clockMs);
  r.run(4000);
  auto alerts = r.of("ancs.event", "added");
  CHECK(alerts.size() == 20);
  for (size_t i = 0; i < alerts.size(); i++) {
    CHECK(alerts[i]["title"] == "Alert " + std::to_string(i));
    CHECK(alerts[i]["app_name"] == "App com.example");
    CHECK(alerts[i]["session_id"] == r.sent[0]["session_id"]);
  }
  CHECK(r.sent.front()["type"] == "snapshot.begin");
  CHECK(r.sent.back()["type"] == "snapshot.end" && r.sent.back()["complete"] == true);
}

static void liveChanges() {
  Rig r;
  r.session.start(clockMs);
  r.run(4000);
  r.phone.add({"com.espn", "3rd quarter", ""});
  r.run(100);
  r.phone.repeat("3rd quarter");
  r.phone.change("3rd quarter", "Final");
  r.run(100);
  r.phone.remove("Final");
  r.run(100);
  CHECK(r.of("ancs.event", "added").size() == 1);
  CHECK(r.of("ancs.event", "modified").size() == 1 && r.of("ancs.event", "modified")[0]["title"] == "Final");
  CHECK(r.of("ancs.event", "removed").size() == 1);
}

static void dismissesOnlyWhatWasAskedFor() {
  Rig r;
  r.phone.add({"com.example", "Go", ""});
  r.phone.add({"com.apple.mobilephone", "Mom", "", "Decline", 1});
  r.phone.add({"com.example", "Stay", ""});
  r.phone.add({"com.example", "No action", "", ""});
  r.session.start(clockMs);
  r.run(4000);
  auto alerts = r.of("ancs.event", "added");
  std::string session = alerts[0]["session_id"];
  auto uid = [&](int i) { return alerts[i]["uid"].as<uint32_t>(); };
  r.session.dismiss("1", "old", uid(2), "Clear");
  r.session.dismiss("2", session, uid(2) + 500, "Clear");
  r.session.dismiss("3", session, uid(2), "Delete");
  r.session.dismiss("4", session, uid(1), "Decline");
  r.session.dismiss("5", session, uid(3), "");
  r.session.dismiss("6", session, uid(0), "Clear");
  r.run(500);
  auto acks = r.of("cmd.ack");
  const char* expected[] = {"stale_session", "uid_gone", "label_not_allowed", "label_not_allowed", "label_not_allowed", "ok"};
  CHECK(acks.size() == 6);
  for (size_t i = 0; i < acks.size(); i++) CHECK(acks[i]["status"] == expected[i]);
  CHECK(r.phone.actions == std::vector<std::string>{"1:Go"});
  CHECK(r.of("ancs.event", "removed").size() == 1);
}

static void failedDismissals() {
  for (auto [error, status] : {std::pair<int, const char*>{0xA2, "uid_gone"}, {0xA3, "error"}, {-1, "peer_disconnected"}}) {
    Rig r;
    r.phone.add({"com.example", "Go", ""});
    int code = error;
    r.phone.intercept = [code](const ancs::Bytes& c) { return c[0] == 2 ? std::optional<int>(code) : std::nullopt; };
    r.session.start(clockMs);
    r.run(4000);
    auto alert = r.of("ancs.event")[0];
    r.session.dismiss("c", alert["session_id"], alert["uid"], "Clear");
    r.run(100);
    CHECK(r.of("cmd.ack")[0]["status"] == status);
  }
}

static void unreadableAlert() {
  Rig r;
  r.phone.add({"com.example", "Lost", ""});
  r.phone.add({"com.example", "Fine", ""});
  std::optional<uint8_t> lost;
  int requests = 0;
  r.phone.intercept = [&](const ancs::Bytes& c) -> std::optional<int> {
    if (c[0] != 0) return std::nullopt;
    if (!lost) lost = c[1];
    if (c[1] != *lost) return std::nullopt;
    requests++;
    return 0;  // Accepted, but never answered.
  };
  r.session.start(clockMs);
  r.run(16000);
  CHECK(r.of("snapshot.end").size() == 1 && r.of("snapshot.end")[0]["complete"] == false);
  CHECK(r.of("ancs.event").size() == 1 && r.of("ancs.event")[0]["title"] == "Fine");
  CHECK(requests == 3);
  r.phone.intercept = nullptr;
  r.run(300000);  // It tries again later.
  CHECK(r.of("snapshot.end").size() == 2 && r.of("snapshot.end")[1]["complete"] == true);
}

static void resyncLimit() {
  Rig r;
  r.session.start(clockMs);
  r.run(4000);
  for (int i = 0; i < 5; i++) r.session.resync(false);
  r.run(20000);
  CHECK(r.phone.subscriptions == 1);
  r.run(10000);
  CHECK(r.phone.subscriptions == 2);
  r.session.resync(true);
  r.run(100);
  CHECK(r.phone.subscriptions == 3);
}

static void silentPhoneFails() {
  struct Mute : Link {
    bool write(Target, const ancs::Bytes&) override { return true; }
    void reset() override {}
  } link;
  Session s("p", link, [](const std::string&) {}, randomValue);
  s.start(0);
  s.poll(31000);
  CHECK(!s.failed());
  s.poll(33000);
  CHECK(s.failed());
}

static void removalDuringFetch() {
  Rig r;
  r.session.start(clockMs);
  r.run(4000);
  r.phone.intercept = [&](const ancs::Bytes& c) -> std::optional<int> {
    if (c[0] == 0) r.phone.intercept = nullptr, r.phone.remove("Brief");
    return std::nullopt;
  };
  r.phone.add({"com.example", "Brief", ""});
  r.phone.add({"com.example", "Next", ""});
  r.run(1000);
  CHECK(r.of("ancs.event", "added").size() == 1 && r.of("ancs.event", "added")[0]["title"] == "Next");
  CHECK(r.of("ancs.event", "removed").empty());
}

static void textAndTime() {
  CHECK(ancs::cleanText(std::string(126, 'a') + "\xF0\x9F\x8D\x9C", 128) == std::string(126, 'a'));
  CHECK(ancs::cleanText("caf\xC3", 10) == "caf");
  CHECK(ancs::cleanText("a\xFF\xED\xA0\x80" "b\xC3\xA9", 10) == "ab\xC3\xA9");
  int minutes = 0;
  uint8_t india[] = {22, 0}, newYorkSummer[] = {uint8_t(-20), 4}, unknown[] = {uint8_t(-128), 0};
  CHECK(ancs::offsetFromLocalTimeInfo(india, 2, minutes) && minutes == 330);
  CHECK(ancs::offsetFromLocalTimeInfo(newYorkSummer, 2, minutes) && minutes == -240);
  CHECK(!ancs::offsetFromLocalTimeInfo(unknown, 2, minutes));
  // 2028-02-29 20:15:03 in New York is 2028-03-01 01:15:03 UTC.
  uint8_t leap[] = {0xEC, 0x07, 2, 29, 20, 15, 3};
  CHECK(ancs::offsetFromCurrentTime(leap, sizeof leap, 1835486103, minutes) && minutes == -300);
  CHECK(!ancs::offsetFromCurrentTime(leap, sizeof leap, 1835486103 + 400, minutes));
}

static void fragments() {
  auto ids = ancs::attributesFor(ancs::kNegative);
  ancs::Bytes answer{0, 1, 2, 3, 4};
  for (uint8_t id : ids) answer.insert(answer.end(), {id, 2, 0, 'o', uint8_t('0' + id)});
  for (size_t size = 1; size <= answer.size(); size++) {
    auto a = ancs::Assembler::forAlert(0x04030201, ids);
    for (size_t at = 0; at < answer.size(); at += size) a.append(&answer[at], std::min(size, answer.size() - at));
    CHECK(a.state() == ancs::Assembler::kComplete && a.value(7) == "o7");
  }
  auto wrong = ancs::Assembler::forAlert(5, ids);
  CHECK(wrong.append(answer.data(), answer.size()) == ancs::Assembler::kInvalid);
  answer.push_back(0);
  CHECK(ancs::Assembler::forAlert(0x04030201, ids).append(answer.data(), answer.size()) == ancs::Assembler::kInvalid);
}

static void addresses() {
  HubUrl u;
  CHECK(HubUrl::parse(" 192.168.1.5:8080/ ", u) && !u.tls && u.host == "192.168.1.5" && u.port == 8080 && u.path.empty());
  CHECK(HubUrl::parse("https://example.com/hub/", u) && u.tls && u.port == 443 && u.path == "/hub");
  for (const char* bad : {"", "ftp://x", "http://", "a b", "x:0", "x:99999", "x:8a", "x\r\nEvil: 1", "user@x", "x/a?b"})
    CHECK(!HubUrl::parse(bad, u));
  uint8_t home[] = {192, 168, 1, 1}, tailscale[] = {100, 101, 1, 2}, open[] = {8, 8, 8, 8}, near[] = {172, 32, 0, 1};
  CHECK(isPrivateAddress(home) && isPrivateAddress(tailscale) && !isPrivateAddress(open) && !isPrivateAddress(near));
}

static void improvMessages() {
  auto feed = [](improv::Parser& p, const std::string& text) {
    auto result = improv::Parser::kNothing;
    for (char c : text) if (auto r = p.feed(uint8_t(c))) result = r;
    return result;
  };
  auto rpc = [](const std::string& data) {
    std::string m = std::string("IMPROV") + char(1) + char(3) + char(data.size()) + data;
    uint8_t total = 0;
    for (char c : m) total += uint8_t(c);
    return m + char(total) + "\n";
  };
  improv::Parser p;
  std::string wifi = std::string("\x01\x0B\x05", 3) + "Home1" + "\x04" + "pass";
  CHECK(feed(p, "boot log\r\nIMP " + rpc(wifi)) == improv::Parser::kRequest);
  CHECK(p.request().ssid == "Home1" && p.request().password == "pass");
  CHECK(feed(p, rpc(std::string("\x02\x00", 2))) == improv::Parser::kRequest && p.request().command == improv::kGetState);
  std::string damaged = rpc(wifi);
  damaged[12] ^= 1;
  CHECK(feed(p, damaged) == improv::Parser::kBad);
  CHECK(feed(p, rpc(std::string("\x01\x03\x09" "ab", 5))) == improv::Parser::kBad);
  CHECK(improv::stateMessage(improv::kReady) == std::string("IMPROV\x01\x01\x01\x02\xE2\n", 12));
}

int main() {
  struct { const char* name; void (*run)(); } tests[] = {
      {"snapshot arrives in order", snapshotArrivesInOrder}, {"live changes", liveChanges},
      {"dismisses only what was asked for", dismissesOnlyWhatWasAskedFor}, {"failed dismissals", failedDismissals},
      {"unreadable alert", unreadableAlert}, {"resync limit", resyncLimit}, {"silent phone fails", silentPhoneFails},
      {"removal during fetch", removalDuringFetch}, {"text and time", textAndTime}, {"fragments", fragments},
      {"addresses", addresses}, {"improv messages", improvMessages}};
  for (auto& test : tests) {
    int before = failures;
    test.run();
    printf("%s %s\n", failures == before ? "ok  " : "FAIL", test.name);
  }
  return failures ? 1 : 0;
}
