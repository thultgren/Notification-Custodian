// The small part of HTTP that the relay needs.
#pragma once
#include "hub.h"

namespace http {
std::string hostHeader(const HubUrl& url);
// Sends a request and reads the headers. Anything after them is left in `rest`.
bool request(Transport& transport, const Platform& platform, const std::string& text, std::string& headers,
             std::string& rest);
int statusOf(const std::string& headers);
std::string header(const std::string& headers, std::string name);
}  // namespace http
