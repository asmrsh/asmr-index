#!/usr/bin/env python3
"""Build paged API discovery records from the registry's exact symbol index."""

import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path

PAGE_SIZE = 32


def build(root: Path) -> int:
    terms = defaultdict(set)
    for source in sorted((root / "symbols").glob("*/*.json")):
        symbol = source.stem
        rows = json.loads(source.read_bytes())
        exports = {
            (symbol, package, max(versions, key=lambda v: tuple(map(int, v.split(".")))))
            for package, versions in rows.items() if versions
        }
        starts = {0} | {i + 1 for i, c in enumerate(symbol) if c in "_."}
        for start in starts:
            for end in range(start + 1, len(symbol) + 1):
                terms[symbol[start:end].lower()].update(exports)

    # Output is generated on a fresh checkout during the Pages deployment.
    for term, hits in sorted(terms.items()):
        key = hashlib.sha256(term.encode()).hexdigest()
        bucket = root / "search" / key[:2] / key
        bucket.mkdir(parents=True, exist_ok=True)
        ordered = sorted(hits)
        for start in range(0, len(ordered), PAGE_SIZE):
            page = start // PAGE_SIZE + 1
            stop = start + PAGE_SIZE
            record = {
                "results": [{"export": f"{pkg}::{symbol}", "version": ver}
                            for symbol, pkg, ver in ordered[start:stop]],
                "next_page": page + 1 if stop < len(ordered) else None,
            }
            (bucket / f"{page}.json").write_text(json.dumps(record, separators=(",", ":")) + "\n")
    return len(terms)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    default = Path(__file__).resolve().parent.parent / "reuse/v1"
    parser.add_argument("--root", type=Path, default=default)
    print(f"Built API discovery pages for {build(parser.parse_args().root)} terms.")
