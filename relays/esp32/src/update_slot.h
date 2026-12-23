// Writes new firmware to the spare half of the flash.
#pragma once
#include "update.h"

struct OtaSlot : FirmwareSlot {
  bool begin(size_t size) override;
  bool write(const uint8_t* data, size_t size) override;
  bool finish() override;
  void cancel() override;
};

// Call this all the time. Keeps new firmware once it works, or goes back to the old one after 5 minutes.
void confirmUpdate(bool works, uint64_t uptimeMs);
