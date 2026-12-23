"""Shows the version of every part, or sets it: python scripts/version.py [0.2.0]"""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).parents[1]
PLACES = {
    "hub/backend/pyproject.toml": r'(?m)^version = "(.+)"',
    "hub/backend/uv.lock": r'name = "notification-custodian-hub"\nversion = "(.+)"',
    "hub/backend/custodian/__init__.py": r'__version__ = "(.+)"',
    "hub/frontend/package.json": r'"version": "(.+)"',
    "hub/frontend/package-lock.json": r'"name": "notification-custodian-web",\n\s+"version": "(.+)"',
    "relays/esp32/platformio.ini": r'CUSTODIAN_VERSION=\\"(.+)\\"',
    "relays/linux/pyproject.toml": r'(?m)^version = "(.+)"',
    "relays/linux/uv.lock": r'name = "notification-custodian-relay"\nversion = "(.+)"',
    "relays/linux/custodian_relay/hub.py": r'(?m)^VERSION = "(.+)"',
    "relays/windows/Directory.Build.props": r"<Version>(.+)</Version>",
}


def main() -> None:
    new = sys.argv[1] if len(sys.argv) > 1 else None
    if new and not re.fullmatch(r"\d+\.\d+\.\d+", new):
        sys.exit("Use a version like 0.2.0")
    versions = set()
    for name, pattern in PLACES.items():
        text = (ROOT / name).read_text(encoding="utf-8")
        found = list(re.finditer(pattern, text))
        if not found:
            sys.exit(f"No version found in {name}")
        if new:
            for match in reversed(found):
                text = text[: match.start(1)] + new + text[match.end(1) :]
            (ROOT / name).write_text(text, encoding="utf-8", newline="\n")
        versions |= {new or match[1] for match in found}
    print("\n".join(sorted(versions)))
    if len(versions) > 1:
        sys.exit("The parts have different versions")


if __name__ == "__main__":
    main()
