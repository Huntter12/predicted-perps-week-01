"""Sandbox entrypoint carrying the bind receipt to the grader.

The grading sandbox is offline and secret-free. Nothing written here
is scored except /output/PREDICTED.json, which must match
/bot/PREDICTED.json byte for byte across two runs. Trading happens
elsewhere: bot.py runs on the entrant's machine against the live
paper venue. This program is intentionally a faithful courier and
nothing more.
"""

import os
import sys

RECEIPT_SOURCE = "/bot/PREDICTED.json"
OUTPUT_DIRECTORY = "/output"
RECEIPT_DESTINATION = os.path.join(OUTPUT_DIRECTORY, "PREDICTED.json")


def main() -> int:
    if not os.path.isfile(RECEIPT_SOURCE):
        print(f"missing {RECEIPT_SOURCE}", file=sys.stderr)
        return 1
    with open(RECEIPT_SOURCE, "rb") as stream:
        receipt_bytes = stream.read()
    # Write strictly inside the output directory. The directory
    # itself is a root-owned mount point in the grader; removing or
    # recreating it would fail, so it is only ever created if absent
    # and its contents are the only thing touched.
    os.makedirs(OUTPUT_DIRECTORY, exist_ok=True)
    with open(RECEIPT_DESTINATION, "wb") as stream:
        stream.write(receipt_bytes)
    try:
        os.chmod(RECEIPT_DESTINATION, 0o644)
    except OSError:
        pass
    print(f"wrote {len(receipt_bytes)} bytes to {RECEIPT_DESTINATION}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
