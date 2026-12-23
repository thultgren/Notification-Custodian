#include "network.h"

#include <ESPmDNS.h>
#include <WiFi.h>

#include <ctime>

bool resolve(const std::string& host, IPAddress& address) {
  if (address.fromString(host.c_str())) return true;
  if (host.size() > 6 && host.compare(host.size() - 6, 6, ".local") == 0) {
    address = MDNS.queryHost(host.substr(0, host.size() - 6).c_str());
    return address != IPAddress();
  }
  return WiFi.hostByName(host.c_str(), address) == 1;
}

bool NetworkTransport::connect(const HubUrl& url, std::string& error) {
  close();
  if (WiFi.status() != WL_CONNECTED) {
    error = "Wi-Fi isn't connected.";
    return false;
  }
  constexpr int kTimeout = 8000;
  if (url.tls) {
    // Certificates can only be checked once the clock is right.
    for (int i = 0; i < 100 && time(nullptr) < 1700000000; i++) delay(100);
    if (time(nullptr) < 1700000000) {
      error = "Can't set the clock from the internet, which https needs.";
      return false;
    }
    auto* secure = new NetworkClientSecure();
    client_.reset(secure);
    secure->useBuiltinCACertBundle();
    secure->setHandshakeTimeout(15);
    if (secure->connect(url.host.c_str(), url.port, kTimeout)) return true;
    error = "Can't reach the hub, or its certificate isn't trusted.";
  } else {
    IPAddress address;
    if (!resolve(url.host, address)) {
      error = "Can't find that hub address.";
      return false;
    }
    uint8_t bytes[4] = {address[0], address[1], address[2], address[3]};
    if (!isPrivateAddress(bytes)) {
      error = "This hub is on the public internet, so its address must start with https://";
      return false;
    }
    client_.reset(new NetworkClient());
    if (client_->connect(address, url.port, kTimeout)) {
      client_->setNoDelay(true);
      return true;
    }
    error = "Can't reach the hub.";
  }
  client_.reset();
  return false;
}

int NetworkTransport::read(uint8_t* buffer, size_t size) {
  if (!client_) return -1;
  int waiting = client_->available();
  if (waiting > 0) return client_->read(buffer, std::min(size, size_t(waiting)));
  return client_->connected() ? 0 : -1;
}

bool NetworkTransport::write(const uint8_t* data, size_t size) { return client_ && client_->write(data, size) == size; }

void NetworkTransport::close() {
  if (client_) client_->stop();
  client_.reset();
}
