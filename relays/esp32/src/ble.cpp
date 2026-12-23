#include "ble.h"

#include <esp_timer.h>

#include <ctime>

Phone Ble::phones_[CUSTODIAN_MAX_PHONES];
QueueHandle_t Ble::queue_;

static uint64_t nowMs() { return uint64_t(esp_timer_get_time() / 1000); }

static const NimBLEUUID kAncs(ancs::kService), kSourceId(ancs::kNotificationSource), kDataId(ancs::kDataSource),
    kControlId(ancs::kControlPoint);
static const ble_uuid16_t kGatt = BLE_UUID16_INIT(0x1801), kServiceChanged = BLE_UUID16_INIT(0x2A05),
                          kCccd = BLE_UUID16_INIT(0x2902), kLocalTimeId = BLE_UUID16_INIT(0x2A0F),
                          kCurrentTimeId = BLE_UUID16_INIT(0x2A2B), kDeviceName = BLE_UUID16_INIT(0x2A00);

static ancs::Bytes copy(const os_mbuf* om) {
  ancs::Bytes out(om ? OS_MBUF_PKTLEN(om) : 0);
  if (!out.empty()) os_mbuf_copydata(om, 0, int(out.size()), out.data());
  return out;
}

// Called from the Bluetooth task, so it must never wait.
void Ble::post(Phone* phone, Kind kind, int value, ancs::Bytes data) {
  auto* event = new Event{phone, phone->serial_, kind, value, std::move(data)};
  if (xQueueSend(queue_, &event, 0) != pdTRUE) {
    delete event;
    phone->broken_ = true;  // Something was lost, so start again with a new connection.
  }
}

Phone* Ble::find(uint16_t connection) {
  for (Phone& phone : phones_)
    if (phone.used_ && phone.connection_ == connection) return &phone;
  return nullptr;
}

int Ble::onGap(ble_gap_event* event, void*) {
  switch (event->type) {
    case BLE_GAP_EVENT_CONNECT: {
      if (event->connect.status != 0) break;
      uint16_t connection = event->connect.conn_handle;
      for (Phone& phone : phones_) {
        if (phone.used_) continue;
        phone.serial_++;
        phone.gone_ = phone.broken_ = phone.discovering_ = phone.secured_ = false;
        phone.connection_ = connection;
        phone.used_ = true;
        ble_gap_security_initiate(connection);  // iOS shows the pairing request if it's new.
        return 0;
      }
      ble_gap_terminate(connection, BLE_ERR_REM_USER_CONN_TERM);
      break;
    }
    case BLE_GAP_EVENT_DISCONNECT:
      if (Phone* phone = find(event->disconnect.conn.conn_handle)) {
        phone->connection_ = BLE_HS_CONN_HANDLE_NONE;
        phone->gone_ = true;
      }
      break;
    case BLE_GAP_EVENT_ENC_CHANGE:
      if (Phone* phone = find(event->enc_change.conn_handle)) {
        // This can happen more than once in a connection. Only the first one starts discovery.
        if (event->enc_change.status != 0) phone->reset();
        else if (!phone->secured_.exchange(true)) phone->discover();
      }
      break;
    case BLE_GAP_EVENT_NOTIFY_RX:
      if (Phone* phone = find(event->notify_rx.conn_handle)) {
        uint16_t handle = event->notify_rx.attr_handle;
        if (!handle) break;
        if (handle == phone->source_) post(phone, Kind::kSource, 0, copy(event->notify_rx.om));
        else if (handle == phone->data_) post(phone, Kind::kData, 0, copy(event->notify_rx.om));
        else if (handle == phone->changed_) post(phone, Kind::kServicesChanged);
      }
      break;
    default:
      break;
  }
  return 0;
}

void Phone::discover() {
  if (discovering_.exchange(true)) return;
  step_ = kMtu;
  source_ = data_ = control_ = sourceCccd_ = dataCccd_ = changed_ = changedCccd_ = 0;
  info = PeerInfo();
  runStep();
}

// Starts the current step. Its callback moves on to the next one, so nothing ever waits.
void Phone::runStep() {
  auto service = [](uint16_t, const ble_gatt_error* error, const ble_gatt_svc* found, void* arg) {
    auto& phone = *static_cast<Phone*>(arg);
    if (error->status == 0) {
      phone.serviceStart_ = found->start_handle;
      phone.serviceEnd_ = found->end_handle;
    } else {
      phone.nextStep();
    }
    return 0;
  };
  auto characteristic = [](uint16_t, const ble_gatt_error* error, const ble_gatt_chr* found, void* arg) {
    auto& phone = *static_cast<Phone*>(arg);
    if (error->status != 0) {
      phone.nextStep();
      return 0;
    }
    uint16_t handle = found->val_handle;
    phone.characteristics_.push_back(handle);
    if (!ble_uuid_cmp(&found->uuid.u, kSourceId.getBase())) phone.source_ = handle;
    else if (!ble_uuid_cmp(&found->uuid.u, kDataId.getBase())) phone.data_ = handle;
    else if (!ble_uuid_cmp(&found->uuid.u, kControlId.getBase())) phone.control_ = handle;
    else if (!ble_uuid_cmp(&found->uuid.u, &kServiceChanged.u)) phone.changed_ = handle;
    return 0;
  };
  auto descriptor = [](uint16_t, const ble_gatt_error* error, uint16_t, const ble_gatt_dsc* found, void* arg) {
    auto& phone = *static_cast<Phone*>(arg);
    if (error->status != 0) {
      phone.nextStep();
      return 0;
    }
    if (ble_uuid_cmp(&found->uuid.u, &kCccd.u)) return 0;
    // A descriptor belongs to the last characteristic before it.
    uint16_t owner = 0;
    for (uint16_t handle : phone.characteristics_)
      if (handle < found->handle && handle > owner) owner = handle;
    if (owner && owner == phone.source_) phone.sourceCccd_ = found->handle;
    else if (owner && owner == phone.data_) phone.dataCccd_ = found->handle;
    else if (owner && owner == phone.changed_) phone.changedCccd_ = found->handle;
    return 0;
  };
  auto read = [](uint16_t, const ble_gatt_error* error, ble_gatt_attr* attribute, void* arg) {
    auto& phone = *static_cast<Phone*>(arg);
    if (error->status == 0) {
      if (attribute && phone.value_.empty()) phone.value_ = copy(attribute->om);
      return 0;
    }
    const auto& value = phone.value_;
    PeerInfo& info = phone.info;
    if (phone.step_ == kLocalTime) {
      info.hasOffset = ancs::offsetFromLocalTimeInfo(value.data(), value.size(), info.offsetMinutes);
    } else if (phone.step_ == kCurrentTime) {
      time_t utc = time(nullptr);
      if (utc > 1700000000)
        info.hasOffset = ancs::offsetFromCurrentTime(value.data(), value.size(), utc, info.offsetMinutes);
    } else {
      info.name.assign(value.begin(), value.end());
    }
    phone.nextStep();
    return 0;
  };
  auto done = [](uint16_t, const ble_gatt_error*, ble_gatt_attr*, void* arg) {
    static_cast<Phone*>(arg)->nextStep();
    return 0;
  };
  auto mtu = [](uint16_t, const ble_gatt_error*, uint16_t, void* arg) {
    static_cast<Phone*>(arg)->nextStep();
    return 0;
  };

  static const uint8_t indicate[] = {2, 0};
  while (step_ != kFinished) {
    uint16_t c = connection_;
    int error = BLE_HS_EINVAL;  // Skips the step, unless it starts.
    bool found = serviceStart_ && serviceEnd_ > serviceStart_;
    switch (step_) {
      case kMtu:
        error = ble_gattc_exchange_mtu(c, mtu, this);
        break;
      case kAncsService:
      case kGattService:
        serviceStart_ = serviceEnd_ = 0;
        characteristics_.clear();
        error = ble_gattc_disc_svc_by_uuid(c, step_ == kAncsService ? kAncs.getBase() : &kGatt.u, service, this);
        break;
      case kAncsCharacteristics:
      case kGattCharacteristics:
        if (found) error = ble_gattc_disc_all_chrs(c, serviceStart_, serviceEnd_, characteristic, this);
        break;
      case kAncsDescriptors:
      case kGattDescriptors:
        if (found) error = ble_gattc_disc_all_dscs(c, serviceStart_, serviceEnd_, descriptor, this);
        break;
      case kGattSubscribe:
        if (changedCccd_) error = ble_gattc_write_flat(c, changedCccd_, indicate, sizeof indicate, done, this);
        break;
      case kLocalTime:
      case kCurrentTime:
      case kName:
        value_.clear();
        if (step_ == kCurrentTime && info.hasOffset) break;
        error = ble_gattc_read_by_uuid(
            c, 1, 0xFFFF, &(step_ == kLocalTime ? kLocalTimeId : step_ == kCurrentTime ? kCurrentTimeId : kDeviceName).u,
            read, this);
        break;
      case kFinished:
        break;
    }
    if (error == 0) return;
    step_ = Step(step_ + 1);
  }
  finish();
}

void Phone::finish() {
  ble_gap_conn_desc description;
  bool connected = ble_gap_conn_find(connection_, &description) == 0;
  if (connected && sourceCccd_ && dataCccd_ && control_) {
    // After pairing, this address stays the same even though the phone changes its own.
    char id[13];
    const uint8_t* a = description.peer_id_addr.val;
    snprintf(id, sizeof id, "%02x%02x%02x%02x%02x%02x", a[5], a[4], a[3], a[2], a[1], a[0]);
    info.id = id;
    if (info.name.empty()) info.name = "iPhone";
    int8_t rssi = 0;
    info.hasRssi = ble_gap_conn_rssi(connection_, &rssi) == 0;
    info.rssi = rssi;
    Ble::post(this, Ble::Kind::kReady);
  } else if (connected) {
    Ble::post(this, Ble::Kind::kNoAncs);
  }
  discovering_ = false;
}

bool Phone::write(Target target, const ancs::Bytes& data) {
  uint16_t handle = target == Target::kControlPoint ? control_ : target == Target::kDataSourceCccd ? dataCccd_ : sourceCccd_;
  auto written = [](uint16_t, const ble_gatt_error* error, ble_gatt_attr*, void* arg) {
    int status = error->status;
    int result = status == 0 ? 0 : status > BLE_HS_ERR_ATT_BASE && status < BLE_HS_ERR_ATT_BASE + 0x100
                                       ? status - BLE_HS_ERR_ATT_BASE : Session::kUnreachable;
    Ble::post(static_cast<Phone*>(arg), Ble::Kind::kWritten, result);
    return 0;
  };
  uint16_t c = connection_;
  return c != BLE_HS_CONN_HANDLE_NONE && handle &&
         ble_gattc_write_flat(c, handle, data.data(), uint16_t(data.size()), written, this) == 0;
}

void Phone::reset() {
  uint16_t c = connection_;
  if (c != BLE_HS_CONN_HANDLE_NONE) ble_gap_terminate(c, BLE_ERR_REM_USER_CONN_TERM);
}

void Ble::begin(const std::string& name) {
  queue_ = xQueueCreate(512, sizeof(Event*));
  NimBLEDevice::init(name);
  NimBLEDevice::setSecurityAuth(true, false, true);
  NimBLEDevice::setSecurityIOCap(BLE_HS_IO_NO_INPUT_OUTPUT);
  NimBLEDevice::setSecurityInitKey(BLE_SM_PAIR_KEY_DIST_ENC | BLE_SM_PAIR_KEY_DIST_ID);
  NimBLEDevice::setSecurityRespKey(BLE_SM_PAIR_KEY_DIST_ENC | BLE_SM_PAIR_KEY_DIST_ID);
  NimBLEDevice::setCustomGapHandler(onGap);
  NimBLEServer* server = NimBLEDevice::createServer();
  server->advertiseOnDisconnect(false);
  server->start();

  // Type 0x15 asks for a service that the other side has. That is how iOS finds ANCS accessories.
  std::vector<uint8_t> solicit{17, 0x15};
  const ble_uuid128_t* uuid = BLE_UUID128(kAncs.getBase());
  solicit.insert(solicit.end(), uuid->value, uuid->value + 16);
  NimBLEAdvertisementData data, response;
  data.setFlags(BLE_HS_ADV_F_DISC_GEN | BLE_HS_ADV_F_BREDR_UNSUP);
  data.addData(solicit);
  response.setName(name);
  NimBLEAdvertising* advertising = NimBLEDevice::getAdvertising();
  advertising->enableScanResponse(true);
  advertising->setAdvertisementData(data);
  advertising->setScanResponseData(response);
}

void Ble::advertise() {
  uint64_t now = nowMs();
  if (now < nextAdvertise_) return;
  nextAdvertise_ = now + 1000;
  bool room = false;
  for (Phone& phone : phones_) room |= !phone.used_;
  if (room && !NimBLEDevice::getAdvertising()->isAdvertising()) NimBLEDevice::startAdvertising();
}

void Ble::introducePhones(Relay& relay) {
  for (Phone& phone : phones_)
    if (phone.used_ && phone.ready_) relay.addPeer(phone.info, phone);
}

int Ble::readyPhones() const {
  int count = 0;
  for (Phone& phone : phones_) count += phone.used_ && phone.ready_;
  return count;
}

void Ble::poll(Relay* relay, uint32_t waitMs) {
  Event* waiting = nullptr;
  TickType_t wait = pdMS_TO_TICKS(waitMs);
  while (xQueueReceive(queue_, &waiting, wait) == pdTRUE) {
    wait = 0;
    std::unique_ptr<Event> event(waiting);
    Phone& phone = *event->phone;
    if (!phone.used_ || event->serial != phone.serial_) continue;
    uint64_t now = nowMs();
    Session* session = relay && phone.ready_ ? relay->session(phone.info.id) : nullptr;
    switch (event->kind) {
      case Kind::kReady:
        phone.ready_ = true;
        if (relay) relay->addPeer(phone.info, phone);
        break;
      case Kind::kNoAncs:
        phone.discoverAt_ = now + 10000;  // Share System Notifications may be off.
        break;
      case Kind::kServicesChanged:
        // The handles may be wrong now, so find them again.
        if (phone.ready_ && relay) relay->removePeer(phone.info.id);
        phone.ready_ = false;
        phone.discoverAt_ = now + 1500;
        break;
      case Kind::kSource:
        if (session) session->onNotificationSource(event->data.data(), event->data.size(), now);
        break;
      case Kind::kData:
        if (session) session->onDataSource(event->data.data(), event->data.size(), now);
        break;
      case Kind::kWritten:
        if (session) session->onWritten(event->value, now);
        break;
    }
  }
  for (Phone& phone : phones_) {
    if (!phone.used_) continue;
    if (phone.gone_) {
      if (phone.ready_ && relay) relay->removePeer(phone.info.id);
      phone.ready_ = false;
      phone.discoverAt_ = 0;
      phone.used_ = false;
    } else if (phone.broken_.exchange(false)) {
      phone.reset();
    } else if (phone.discoverAt_ && nowMs() >= phone.discoverAt_ && !phone.discovering_) {
      phone.discoverAt_ = 0;
      phone.discover();
    }
  }
  advertise();
}
