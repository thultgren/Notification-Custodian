# Joins the bootloader, partition table and firmware into one file, for the first installation.
from pathlib import Path

Import("env")  # noqa: F821


def join(source, target, env):
    images = [(int(str(offset), 0), env.subst(str(path))) for offset, path in env["FLASH_EXTRA_IMAGES"]]
    images.append((int(env.subst("$ESP32_APP_OFFSET"), 0), str(target[0])))
    whole = bytearray()
    for offset, path in sorted(images):
        if offset < len(whole):
            raise RuntimeError(f"{path} overlaps the file before it")
        whole += b"\xff" * (offset - len(whole)) + Path(path).read_bytes()
        print(f"  {offset:#08x} {path}")
    Path(env.subst("$BUILD_DIR/firmware.factory.bin")).write_bytes(whole)


env.AddPostAction("$BUILD_DIR/${PROGNAME}.bin", join)  # noqa: F821
