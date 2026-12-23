// Bluetooth for several iPhones at once. NimBLE-Arduino's own client object can only follow
// one connection that a phone started, so this uses the NimBLE host functions below it.
#pragma once
#include <NimBLEDevice.h>

#include <atomic>

#include "hub.h"

class Phone : public Link {
 public:
  bool write(Target target, const ancs::Bytes& data) override;
  void reset() override;
  PeerInfo info;  // Filled in before the phone is reported as ready.

 private:
  friend class Ble;
  enum Step {
    kMtu, kAncsService, kAncsCharacteristics, kAncsDescriptors,
    kGattService, kGattCharacteristics, kGattDescriptors, kGattSubscribe,
    kLocalTime, kCurrentTime, kName, kFinished
  };
  void discover();
  void runStep();
  void nextStep() { step_ = Step(step_ + 1); runStep(); }
  void finish();

  // `used_` is set by the Bluetooth task and cleared by the main task.
  std::atomic<bool> used_{false}, gone_{false}, broken_{false}, discovering_{false}, secured_{false};
  std::atomic<uint16_t> connection_{BLE_HS_CONN_HANDLE_NONE};
  uint32_t serial_ = 0;
  uint64_t discoverAt_ = 0;
  bool ready_ = false;

  Step step_ = kMtu;
  uint16_t serviceStart_ = 0, serviceEnd_ = 0;
  uint16_t source_ = 0, data_ = 0, control_ = 0, sourceCccd_ = 0, dataCccd_ = 0;
  uint16_t changed_ = 0, changedCccd_ = 0;
  std::vector<uint16_t> characteristics_;
  ancs::Bytes value_;
};

class Ble {
 public:
  void begin(const std::string& name);
  // Handles everything that is waiting. Waits up to `waitMs` if there is nothing.
  void poll(Relay* relay, uint32_t waitMs);
  // Tells a new relay about phones that are connected already.
  void introducePhones(Relay& relay);
  int readyPhones() const;
  void forgetPhones() { NimBLEDevice::deleteAllBonds(); }

 private:
  friend class Phone;
  enum class Kind : uint8_t { kReady, kNoAncs, kServicesChanged, kSource, kData, kWritten };
  struct Event {
    Phone* phone;
    uint32_t serial;
    Kind kind;
    int value;
    ancs::Bytes data;
  };
  static void post(Phone* phone, Kind kind, int value = 0, ancs::Bytes data = {});
  static Phone* find(uint16_t connection);
  static int onGap(ble_gap_event* event, void*);
  void advertise();
  static Phone phones_[CUSTODIAN_MAX_PHONES];
  static QueueHandle_t queue_;
  uint64_t nextAdvertise_ = 0;
};
