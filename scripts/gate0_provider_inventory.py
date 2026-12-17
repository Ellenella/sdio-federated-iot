#!/usr/bin/env python3
"""Read-only Stack4Things/Crossplane inventory. No writes. Not R09 evidence."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from integrations.stack4things.adapter import InventoryScanner, KubectlReadAPI  # noqa: E402


def main() -> int:
    inv = InventoryScanner(KubectlReadAPI()).scan()
    print(
        json.dumps(
            {
                "installed": inv.installed,
                "crd_names": list(inv.crd_names),
                "package_or_image_refs": list(inv.package_or_image_refs),
                "notes": list(inv.notes),
                "profile_ready_for_r09": inv.profile_ready_for_r09,
                "evidence_class": "read-only-inventory",
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
