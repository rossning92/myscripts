"""Run Coder without starting Bubblewrap."""

import sys

from ai import coder


if __name__ == "__main__":
    raise SystemExit(coder.main(["--no-sandbox", *sys.argv[1:]]))
