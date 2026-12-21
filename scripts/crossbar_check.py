#!/usr/bin/env python3
"""Run Crossbar's own config checker in-process and print the real error.

`crossbar check` (26.11.x) installs a log observer that swallows its own
error message when stdout is not a TTY, leaving only exit code 1. This runs
the same `personality.check_config_file` and prints the exception text.

    .venv/bin/python scripts/crossbar_check.py <cbdir>/config.json
"""

from __future__ import annotations

import sys


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print(__doc__)
        return 2
    from crossbar import personality as standalone

    try:
        standalone.Personality.check_config_file(standalone.Personality, argv[0])
    except Exception as exc:  # noqa: BLE001 - report the checker's message verbatim
        print(f"crossbar check FAILED: {type(exc).__name__}: {exc}")
        return 1
    print("crossbar check OK (Crossbar's own validator)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
