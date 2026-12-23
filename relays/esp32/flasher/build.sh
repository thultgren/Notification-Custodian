#!/bin/sh
# Builds the page that installs the firmware from a browser.
# Usage: build.sh <version> <folder with esp32s3.factory.bin and esp32.factory.bin> <output folder>
set -eu
here=$(cd "$(dirname "$0")" && pwd)
version=$1 firmware=$2 out=$3
mkdir -p "$out/esp-web-tools"
sed "s/VERSION/$version/" "$here/index.html" > "$out/index.html"
cp "$firmware/esp32s3.factory.bin" "$firmware/esp32.factory.bin" "$out/"
cat > "$out/manifest.json" <<JSON
{
  "name": "Notification Custodian",
  "version": "$version",
  "new_install_prompt_erase": false,
  "builds": [
    { "chipFamily": "ESP32-S3", "parts": [{ "path": "esp32s3.factory.bin", "offset": 0 }] },
    { "chipFamily": "ESP32", "parts": [{ "path": "esp32.factory.bin", "offset": 0 }] }
  ]
}
JSON
# Served from the same place as the page, so that no other site can change what is installed.
work=$(mktemp -d)
(cd "$work" && npm pack --silent esp-web-tools@10.5.2 && tar xzf ./*.tgz)
cp "$work"/package/dist/web/*.js "$work/package/LICENSE" "$out/esp-web-tools/"
rm -r "$work"
