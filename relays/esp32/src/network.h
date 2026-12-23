#pragma once
#include <NetworkClientSecure.h>

#include "hub.h"

class NetworkTransport : public Transport {
 public:
  bool connect(const HubUrl& url, std::string& error) override;
  int read(uint8_t* buffer, size_t size) override;
  bool write(const uint8_t* data, size_t size) override;
  void close() override;

 private:
  std::unique_ptr<NetworkClient> client_;
};

// Looks up a name, including .local names.
bool resolve(const std::string& host, IPAddress& address);
