// The connection to the hub: address, pairing, WebSocket and message handling.
#pragma once
#include <memory>
#include <string>

#include "session.h"
#include "update.h"

struct HubUrl {
  bool tls = false;
  std::string host, path;  // The path has no trailing slash.
  uint16_t port = 80;
  static bool parse(std::string text, HubUrl& out);
};

// Plain http is only allowed to private addresses, including Tailscale's.
bool isPrivateAddress(const uint8_t ip[4]);

struct Transport {
  virtual ~Transport() = default;
  // May block for some seconds. Must verify certificates, and must refuse plain http to
  // a public address. Sets `error` to something that helps the user.
  virtual bool connect(const HubUrl& url, std::string& error) = 0;
  virtual int read(uint8_t* buffer, size_t size) = 0;  // 0 if nothing is waiting, -1 if closed.
  virtual bool write(const uint8_t* data, size_t size) = 0;
  virtual void close() = 0;
};

struct Platform {
  uint64_t (*now)();
  uint32_t (*random)();
  void (*idle)();  // Called while waiting. Sleeps for a few milliseconds.
};

// Swaps a one-time code for this relay's token.
bool pairWithHub(Transport& transport, const Platform& platform, const HubUrl& url, const std::string& code,
                 const std::string& name, std::string& token, std::string& error);

class WebSocket {
 public:
  WebSocket(Transport& transport, const Platform& platform) : transport_(transport), platform_(platform) {}
  bool open(const HubUrl& url, const std::string& path, const std::string& token, std::string& error);
  // Returns false once the connection has closed. closeCode() then says why, or is 0.
  bool poll(const std::function<void(const std::string&)>& onText);
  bool send(const std::string& text) { return isOpen_ && sendFrame(1, text); }
  void close();
  bool isOpen() const { return isOpen_; }
  int closeCode() const { return closeCode_; }

 private:
  bool sendFrame(uint8_t opcode, const std::string& payload);
  Transport& transport_;
  Platform platform_;
  std::string buffer_, message_;
  bool isOpen_ = false;
  int closeCode_ = 0;
};

struct PeerInfo {
  std::string id, name;
  bool hasRssi = false, hasOffset = false;
  int rssi = 0, offsetMinutes = 0;
};

class Relay {
 public:
  enum class State { kConnecting, kWaiting, kConnected, kStopped };
  Relay(Transport& transport, Platform platform, HubUrl url, std::string token, std::string version, int maxPeers,
        Timing timing = Timing())
      : socket_(transport, platform), platform_(platform), url_(std::move(url)), token_(std::move(token)),
        version_(std::move(version)), maxPeers_(maxPeers), timing_(timing) {}

  // Lets the hub install new firmware. Needs a connection of its own for the download.
  void allowUpdates(Transport& transport, FirmwareSlot& slot, std::string board) {
    updater_.reset(new Updater(transport, slot));
    board_ = std::move(board);
  }
  // New firmware is ready and the hub knows. Restart to use it.
  bool needsRestart() const { return updater_ && updater_->state() == Updater::State::kDone && updateId_.empty(); }

  void addPeer(const PeerInfo& info, Link& link);
  void removePeer(const std::string& id);
  Session* session(const std::string& peerId);
  void poll();  // Call this all the time. It blocks only while it connects.
  State state() const { return state_; }
  const std::string& problem() const { return problem_; }

 private:
  struct Peer {
    PeerInfo info;
    Link* link;
    std::unique_ptr<Session> session;
  };
  void startSession(Peer& peer);
  void onMessage(const std::string& text);
  void finishUpdate(const char* status);
  void disconnected(const std::string& problem);

  WebSocket socket_;
  Platform platform_;
  HubUrl url_;
  std::string token_, version_, board_, updateId_;
  std::unique_ptr<Updater> updater_;
  int maxPeers_;
  Timing timing_;
  std::map<std::string, Peer> peers_;
  State state_ = State::kConnecting;
  std::string problem_;
  uint64_t retryAt_ = 0, lastReceived_ = 0, nextPing_ = 0;
  uint32_t retryDelay_ = 1000, heartbeat_ = 20000;
};
