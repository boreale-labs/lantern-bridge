"""Hands /data to the bridge's user, becomes that user, and runs the bridge."""

import os
import sys

DATA = "/data"
BRIDGE = 10001


def main() -> None:
    for folder, _, files in os.walk(DATA):
        for path in (folder, *(os.path.join(folder, name) for name in files)):
            os.lchown(path, BRIDGE, BRIDGE)
    os.chmod(DATA, 0o700)
    os.setgroups([])
    os.setgid(BRIDGE)
    os.setuid(BRIDGE)
    os.execvp("lantern-bridge", ["lantern-bridge", *sys.argv[1:]])


if __name__ == "__main__":
    main()
