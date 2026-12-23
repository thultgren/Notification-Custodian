# ESP32 relay

A small board that connects your iPhones to the hub. **It compiles and its logic is tested,
but it hasn't run on a real board or with a real iPhone yet.**

## Boards

- **ESP32-S3 with 16 MB flash and 8 MB PSRAM (N16R8)** is the main target. It handles up to
  three iPhones.
- **Classic ESP32 (4 MB flash)** is best effort: one iPhone, and a hub on your own network.

## Set up

Once there is a release, you can do steps 1 to 3 from a web page instead: open
`https://<owner>.github.io/<repository>/` in Chrome or Edge.

1. Install [PlatformIO](https://platformio.org/install/cli) and connect the board by USB.
2. Flash it: `pio run -t upload`. For a classic board, add `-e esp32`.
3. In Chrome or Edge, open [improv-wifi.com](https://www.improv-wifi.com/), connect to the
   board and enter your Wi-Fi details.
4. Open the address it gives you. Enter the hub's address, and a code from the hub's
   **Relays > Pair a relay**.
5. On the iPhone, open **Settings > Bluetooth**, choose **Custodian-XXXX** and accept both
   requests.
6. In the hub's web app, claim the iPhone on the Relays page.

The page in step 4 closes once the relay is paired. Until then, anyone on your network can
open it.

## Light

| Light | Meaning |
|---|---|
| Fast blinking | Needs setup |
| Slow blinking | Connecting to Wi-Fi or the hub |
| Short flash every 3 seconds | Connected, and waiting for an iPhone |
| Off | Working |

The light is on pin 48 for the S3 and pin 2 for the classic board. Some boards use another
pin, which you can change in `platformio.ini`.

## Update

In the hub's web app, choose **Relays > Update** and pick a `firmware.bin` for your board. The
relay checks the file, installs it and restarts. If the new version can't reach the hub within
5 minutes, the relay goes back to the old one.

Use `esp32s3.update.bin` or `esp32.update.bin` from a release, or `firmware.bin` from
`.pio/build/` after your own build. The `factory` files are only for the first time over USB.

## Start again

Hold **BOOT** for 5 seconds. The board forgets the Wi-Fi, the hub and every iPhone. Also
choose **Forget This Device** on each iPhone, or it can't pair again.

## Develop

The logic is in `lib/custodian_core`. It has no Arduino code, so it can be tested on a PC:

```
cmake -S test_host -B build && cmake --build build -j4 && ./build/core_tests
```

`hub/backend/tests/test_relays.py` also runs it against the real hub, with a fake phone.
