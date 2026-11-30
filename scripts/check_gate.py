"""CI entry point preserving the CLI's real regression exit status.

This deliberately does not inspect a precomputed fixture or swallow failure.
The regressed demonstration is expected to exit 1; baseline is expected to exit 0.
"""

from __future__ import annotations

import subprocess
import sys


def main() -> int:
    result = subprocess.run(
        [sys.executable, "-m", "tracerca.cli", "gate-demo", *sys.argv[1:]],
        check=False,
    )
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
