"""Sandbox entrypoint for predicted-perps-week-01.

Runs network-isolated with no secrets. Its only job is to copy the
bind-by-receipt file PREDICTED.json from /bot to /output byte-identically,
twice-verifiable by the grader. The live trading bot is bot.py, which runs
on the entrant's own machine against api.predicted.gg.
"""

import os
import shutil
import sys


def main() -> int:
    src = "/bot/PREDICTED.json"
    out_dir = "/output"
    dst = os.path.join(out_dir, "PREDICTED.json")
    if not os.path.isfile(src):
        print(f"missing {src}", file=sys.stderr)
        return 1
    os.makedirs(out_dir, exist_ok=True)
    # Write only inside the output directory; never remove the directory
    # itself (in the grader it is a root-owned mount point).
    with open(src, "rb") as fh:
        data = fh.read()
    with open(dst, "wb") as fh:
        fh.write(data)
    try:
        os.chmod(dst, 0o644)
    except OSError:
        pass
    print(f"copied {len(data)} bytes to {dst}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
