"""Grader entrypoint for the predicted-perps-week-01 entry.

The sandbox has no network and no secrets, and nothing this program
writes is scored except one file: the bind-by-receipt PREDICTED.json
must land at /output/PREDICTED.json byte-identical to /bot/PREDICTED.json
(the grader runs this twice and compares). The live trading strategy
is bot.py, which runs on the entrant's own machine; this file only
carries the receipt across.
"""

import os
import sys


def main() -> int:
    # Paths are fixed by the harness contract, not configurable: the
    # repository snapshot is mounted at /bot and the only scored
    # output directory is /output. Keeping them literal here means
    # the twice-run byte-identity check compares exactly the receipt
    # that was committed, with no environment able to redirect it.
    source = "/bot/PREDICTED.json"
    output_dir = "/output"
    destination = os.path.join(output_dir, "PREDICTED.json")
    if not os.path.isfile(source):
        print(f"missing {source}", file=sys.stderr)
        return 1
    with open(source, "rb") as handle:
        payload = handle.read()
    # Create the directory if needed and write only inside it. Never
    # delete /output itself: in the grader it is a root-owned mount
    # point, and removing it fails with EACCES.
    os.makedirs(output_dir, exist_ok=True)
    with open(destination, "wb") as handle:
        handle.write(payload)
    try:
        os.chmod(destination, 0o644)
    except OSError:
        pass
    print(f"wrote {len(payload)} bytes to {destination}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
