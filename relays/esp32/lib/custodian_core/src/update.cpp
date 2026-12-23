#include "update.h"

#include <algorithm>
#include <cstring>

#include "http.h"

void Sha256::block(const uint8_t* p) {
  static const uint32_t k[64] = {
      0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
      0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
      0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
      0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
      0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
      0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
      0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
      0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2};
  auto rotate = [](uint32_t x, int n) { return x >> n | x << (32 - n); };
  uint32_t w[64], v[8];
  for (int i = 0; i < 16; i++)
    w[i] = uint32_t(p[i * 4]) << 24 | p[i * 4 + 1] << 16 | p[i * 4 + 2] << 8 | p[i * 4 + 3];
  for (int i = 16; i < 64; i++) {
    uint32_t a = w[i - 15], b = w[i - 2];
    w[i] = w[i - 16] + (rotate(a, 7) ^ rotate(a, 18) ^ a >> 3) + w[i - 7] + (rotate(b, 17) ^ rotate(b, 19) ^ b >> 10);
  }
  memcpy(v, h_, sizeof v);
  for (int i = 0; i < 64; i++) {
    uint32_t s1 = rotate(v[4], 6) ^ rotate(v[4], 11) ^ rotate(v[4], 25), choice = (v[4] & v[5]) ^ (~v[4] & v[6]);
    uint32_t t1 = v[7] + s1 + choice + k[i] + w[i];
    uint32_t s0 = rotate(v[0], 2) ^ rotate(v[0], 13) ^ rotate(v[0], 22);
    uint32_t t2 = s0 + ((v[0] & v[1]) ^ (v[0] & v[2]) ^ (v[1] & v[2]));
    memmove(v + 1, v, 7 * sizeof *v);
    v[4] += t1;
    v[0] = t1 + t2;
  }
  for (int i = 0; i < 8; i++) h_[i] += v[i];
}

void Sha256::add(const uint8_t* data, size_t size) {
  total_ += size;
  while (size) {
    size_t part = std::min(size, sizeof buffer_ - used_);
    memcpy(buffer_ + used_, data, part);
    used_ += part, data += part, size -= part;
    if (used_ == sizeof buffer_) block(buffer_), used_ = 0;
  }
}

std::string Sha256::hex() {
  uint64_t bits = total_ * 8;
  uint8_t byte = 0x80;
  add(&byte, 1);
  byte = 0;
  while (used_ != 56) add(&byte, 1);
  uint8_t length[8];
  for (int i = 0; i < 8; i++) length[i] = uint8_t(bits >> (56 - i * 8));
  add(length, sizeof length);
  std::string out;
  for (uint32_t word : h_)
    for (int shift = 28; shift >= 0; shift -= 4) out += "0123456789abcdef"[word >> shift & 15];
  return out;
}

void Updater::fail(const char* problem) {
  if (state_ == State::kReceiving) slot_.cancel();
  transport_.close();
  problem_ = problem;
  state_ = State::kFailed;
}

void Updater::start(const Platform& platform, const HubUrl& url, const std::string& token, size_t size,
                    std::string sha256) {
  if (state_ == State::kReceiving || state_ == State::kDone) return;
  state_ = State::kIdle;
  problem_.clear();
  expected_ = std::move(sha256);
  hash_ = Sha256();
  left_ = size;
  std::string error, headers, rest;
  if (!size) return fail("The update is empty");
  if (!transport_.connect(url, error)) return fail("The relay couldn't connect to download the update");
  bool ok = http::request(transport_, platform,
                          "GET " + url.path + "/api/relay/firmware HTTP/1.0\r\n" + http::hostHeader(url) +
                              "Authorization: Bearer " + token + "\r\n\r\n",
                          headers, rest);
  if (!ok || http::statusOf(headers) != 200 || http::header(headers, "content-length") != std::to_string(size))
    return fail("The relay couldn't download the update");
  if (!slot_.begin(size)) return fail("The relay has no room for this update");
  state_ = State::kReceiving;
  lastData_ = platform.now();
  if (!rest.empty()) receive(reinterpret_cast<const uint8_t*>(rest.data()), rest.size());
}

void Updater::receive(const uint8_t* data, size_t size) {
  if (size > left_) return fail("The update is longer than it should be");
  hash_.add(data, size);
  if (!slot_.write(data, size)) return fail("The relay couldn't write the update to its memory");
  left_ -= size;
  if (left_) return;
  if (hash_.hex() != expected_) return fail("The update was damaged on the way");
  transport_.close();
  if (!slot_.finish()) {
    problem_ = "The relay refused the update, because it isn't valid for this board";
    state_ = State::kFailed;
    return;
  }
  state_ = State::kDone;
}

void Updater::poll(uint64_t now) {
  uint8_t chunk[2048];
  for (int i = 0; state_ == State::kReceiving && i < 4; i++) {
    int size = transport_.read(chunk, sizeof chunk);
    if (size < 0) return fail("The connection broke during the update");
    if (size == 0) {
      if (now > lastData_ + 20000) fail("The update stopped arriving");
      return;
    }
    lastData_ = now;
    receive(chunk, size_t(size));
  }
}
