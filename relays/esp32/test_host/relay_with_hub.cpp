// The relay core with a fake phone and a real hub. Controlled by hub/backend/tests/test_relays.py.
// Usage: relay_with_hub <hub address> <pairing code>. Commands arrive as lines on standard input.
#include <arpa/inet.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <poll.h>
#include <sys/socket.h>
#include <unistd.h>

#include <cerrno>
#include <chrono>
#include <iostream>
#include <sstream>

#include "fake_phone.h"
#include "hub.h"

struct SocketTransport : Transport {
  int fd = -1;
  bool connect(const HubUrl& url, std::string& error) override {
    close();
    fd = socket(AF_INET, SOCK_STREAM, 0);
    sockaddr_in address{};
    address.sin_family = AF_INET;
    address.sin_port = htons(url.port);
    inet_pton(AF_INET, url.host.c_str(), &address.sin_addr);
    if (::connect(fd, reinterpret_cast<sockaddr*>(&address), sizeof address) == 0) return true;
    error = "Can't reach the hub.";
    return false;
  }
  int read(uint8_t* buffer, size_t size) override {
    ssize_t n = recv(fd, buffer, size, MSG_DONTWAIT);
    return n > 0 ? int(n) : n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK) ? 0 : -1;
  }
  bool write(const uint8_t* data, size_t size) override { return send(fd, data, size, MSG_NOSIGNAL) == ssize_t(size); }
  void close() override { if (fd >= 0) ::close(fd); fd = -1; }
};

struct MemorySlot : FirmwareSlot {
  size_t expected = 0, received = 0;
  bool begin(size_t size) override { expected = size, received = 0; return size < 2000000; }
  bool write(const uint8_t*, size_t size) override { received += size; return true; }
  bool finish() override { return expected == received; }
  void cancel() override {}
};

static uint64_t now() {
  using namespace std::chrono;
  return uint64_t(duration_cast<milliseconds>(steady_clock::now().time_since_epoch()).count());
}

int main(int, char** arguments) {
  srand(unsigned(now()));
  Platform platform{now, [] { return uint32_t(rand()) << 1 ^ uint32_t(rand()); }, [] { usleep(2000); }};
  SocketTransport transport, download;
  MemorySlot slot;
  HubUrl url;
  std::string token, error;
  if (!HubUrl::parse(arguments[1], url) || !pairWithHub(transport, platform, url, arguments[2], "Fake ESP32", token, error)) {
    std::cout << "pairing failed: " << error << std::endl;
    return 1;
  }
  Timing timing;
  timing.quiet = 100;
  std::unique_ptr<Relay> current;
  std::string version = "test";
  auto boot = [&] {
    current.reset(new Relay(transport, platform, url, token, version, 3, timing));
    current->allowUpdates(download, slot, "testboard");
  };
  boot();
  const std::string id = "aabbccddeeff";
  FakePhone phone([&] { return current->session(id); });
  PeerInfo info;
  info.id = id;
  info.name = "Fake iPhone";
  info.hasOffset = true;
  current->addPeer(info, phone);

  fcntl(0, F_SETFL, O_NONBLOCK);
  std::string input, lastProblem;
  while (true) {
    current->poll();
    if (current->needsRestart()) {
      std::cout << "restart " << slot.received << std::endl;
      transport.close();
      phone.disconnect();
      version = "9.9.9";
      boot();
      current->addPeer(info, phone);
    }
    phone.run(now());
    if (current->problem() != lastProblem) std::cout << "status " << (lastProblem = current->problem()) << std::endl;
    char buffer[4096];
    ssize_t n = ::read(0, buffer, sizeof buffer);
    if (n == 0) return 0;
    if (n > 0) input.append(buffer, size_t(n));
    for (size_t end; (end = input.find('\n')) != std::string::npos; input.erase(0, end + 1)) {
      std::vector<std::string> parts;
      std::stringstream line(input.substr(0, end));
      for (std::string part; std::getline(line, part, '|');) parts.push_back(part);
      if (parts[0] == "add") phone.add({parts[1], parts[2], parts[3], parts[4], uint8_t(stoi(parts[5]))});
      if (parts[0] == "clear") phone.remove(parts[1]);
      if (parts[0] == "leave") { current->removePeer(id); phone.disconnect(); }
      if (parts[0] == "return") current->addPeer(info, phone);
      if (parts[0] == "actions") {
        std::cout << "actions ";
        for (size_t i = 0; i < phone.actions.size(); i++) std::cout << (i ? "," : "") << phone.actions[i];
        std::cout << std::endl;
      }
    }
    usleep(2000);
  }
}
