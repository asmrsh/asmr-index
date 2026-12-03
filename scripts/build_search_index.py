#!/usr/bin/env python3
"""Regenerates static search.json from all sharded NDJSON package files."""

import datetime
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKIP_DIRS = {".git", ".github", ".agents", "scripts", "reuse"}
SKIP_FILES = {"config.json", "search.json", "index.html", "README.md", "install.sh", "LICENSE", ".nojekyll", "skills-lock.json"}


def main() -> None:
    packages = []
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        rel_dir = Path(dirpath).relative_to(ROOT)
        if str(rel_dir) == ".":
            continue
        for fname in sorted(filenames):
            if fname in SKIP_FILES or fname.startswith("."):
                continue
            fpath = Path(dirpath) / fname
            entries = []
            for line in fpath.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line:
                    entries.append(json.loads(line))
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
