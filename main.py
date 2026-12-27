"""Sandbox entrypoint: copy the bind receipt to /output/PREDICTED.json.

The live bot is bot.py and runs on the entrant's own infrastructure;
nothing else written here is scored.
"""

import os
import shutil
import sys


def main() -> int:
    here = os.path.dirname(os.path.abspath(__file__))
    src = "/bot/PREDICTED.json"
    if not os.path.exists(src):
        src = os.path.join(here, "PREDICTED.json")
    dst_dir = "/output" if os.path.isdir("/output") else os.path.join(here, "output")
    os.makedirs(dst_dir, exist_ok=True)
    shutil.copyfile(src, os.path.join(dst_dir, "PREDICTED.json"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
