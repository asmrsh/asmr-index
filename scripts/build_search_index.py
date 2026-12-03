#!/usr/bin/env python3
"""Regenerates static search.json from all sharded NDJSON package files."""

import datetime
import json
from pathlib import Path

from verify_pr import is_valid_shard_path

ROOT = Path(__file__).resolve().parent.parent
SHARD_PATTERNS = ("1/*", "2/*", "3/*/*", "??/??/*")


def main() -> None:
    packages = []
    for pattern in SHARD_PATTERNS:
        for path in sorted(ROOT.glob(pattern)):
            if not is_valid_shard_path(path.relative_to(ROOT).as_posix()):
                continue
            entries = [
                json.loads(line)
                for line in path.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            if not entries:
                continue
            active = [e for e in entries if not e.get("yanked", False)]
            latest = active[-1] if active else entries[-1]
            target = latest.get("target", {})
            packages.append(
                {
                    "name": latest["name"],
                    "latest": latest["vers"],
                    "description": latest.get("description") or "",
                    "repo": latest["repo"],
                    "arch": target.get("arch", []),
                    "abi": target.get("abi", []),
                    "os": target.get("os", []),
                    "assembler": target.get("assembler", []),
                    "versions": [e["vers"] for e in entries],
                }
            )

    packages.sort(key=lambda p: p["name"])
    out = {
        "generated_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "packages": packages,
    }
    (ROOT / "search.json").write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
    print(f"Generated search.json with {len(packages)} package(s).")


if __name__ == "__main__":
    main()
