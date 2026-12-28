"""Offline entrypoint: deliver the bind receipt, byte for byte.

Grading runs without network or secrets and scores only the receipt
copied into the output directory, twice, unchanged. The trading
itself happens on the entrant's machine in bot.py. This courier
writes strictly inside the output directory, whose root is a
mount point it must never remove or recreate.
"""

import os
import sys

SOURCE = "/bot/PREDICTED.json"
DEST_DIR = "/output"
DEST = os.path.join(DEST_DIR, "PREDICTED.json")


def run():
    if not os.path.isfile(SOURCE):
        print("missing " + SOURCE, file=sys.stderr)
        return 1
    with open(SOURCE, "rb") as fh:
        payload = fh.read()
    os.makedirs(DEST_DIR, exist_ok=True)
    with open(DEST, "wb") as fh:
        fh.write(payload)
    try:
        os.chmod(DEST, 0o644)
    except OSError:
        pass
    print("wrote %d bytes to %s" % (len(payload), DEST))
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
