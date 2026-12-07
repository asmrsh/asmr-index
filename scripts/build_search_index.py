#!/usr/bin/env python3
"""Regenerates static search.json from all sharded NDJSON package files."""

import datetime
import json
from pathlib import Path

from verify_pr import has_wat_target, is_valid_shard_path, normalize_target, parse_shard

ROOT = Path(__file__).resolve().parent.parent
SHARD_PATTERNS = ("1/*", "2/*", "3/*/*", "??/??/*")


def package_shards(root: Path):
    for pattern in SHARD_PATTERNS:
        for path in sorted(root.glob(pattern)):
            if not is_valid_shard_path(path.relative_to(root).as_posix()):
                continue
            yield path, parse_shard(path.read_text(encoding="utf-8"))


def main() -> None:
    packages = []
    for _, entries in package_shards(ROOT):
        active = [e for e in entries if not e.get("yanked", False)]
        if not active:
            continue
        latest = active[-1]
        target = (normalize_target(latest, latest) if has_wat_target(latest, latest)
                  else latest.get("target", {}))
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
                "versions": [e["vers"] for e in active],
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
