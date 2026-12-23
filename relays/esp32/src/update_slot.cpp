#include "update_slot.h"

#include <esp_ota_ops.h>

// Tells the Arduino core not to approve new firmware by itself. confirmUpdate() does it.
extern "C" bool verifyRollbackLater() { return true; }

static esp_ota_handle_t handle;
static const esp_partition_t* target;

bool OtaSlot::begin(size_t size) {
  target = esp_ota_get_next_update_partition(nullptr);
  // Sequential writes erase a little at a time, which keeps Bluetooth alive.
  return target && size <= target->size && esp_ota_begin(target, OTA_WITH_SEQUENTIAL_WRITES, &handle) == ESP_OK;
}
bool OtaSlot::write(const uint8_t* data, size_t size) { return esp_ota_write(handle, data, size) == ESP_OK; }
bool OtaSlot::finish() { return esp_ota_end(handle) == ESP_OK && esp_ota_set_boot_partition(target) == ESP_OK; }
void OtaSlot::cancel() { esp_ota_abort(handle); }

void confirmUpdate(bool works, uint64_t uptimeMs) {
  static bool settled = false;
  if (settled || (!works && uptimeMs < 5 * 60 * 1000)) return;
  settled = true;
  esp_ota_img_states_t state;
  if (esp_ota_get_state_partition(esp_ota_get_running_partition(), &state) != ESP_OK) return;
  if (state != ESP_OTA_IMG_PENDING_VERIFY) return;
  if (works) esp_ota_mark_app_valid_cancel_rollback();
  else esp_ota_mark_app_invalid_rollback_and_reboot();
}
