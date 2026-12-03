#!/usr/bin/env python3
"""Build qualified export lookups and paged discovery from the exact symbol index."""

import argparse
import hashlib
from itertools import groupby, islice
import json
from pathlib import Path
import sqlite3
import tempfile

PAGE_SIZE = 32


def write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, separators=(",", ":")) + "\n")


def collect(root: Path, db: sqlite3.Connection) -> None:
    db.execute("""CREATE TABLE hits (
        term TEXT, symbol TEXT, package TEXT, version TEXT,
        PRIMARY KEY (term, symbol, package)
    ) WITHOUT ROWID""")
    for source in (root / "symbols").glob("*/*.json"):
        symbol = source.stem
        rows = json.loads(source.read_bytes())
        starts = {0} | {i + 1 for i, c in enumerate(symbol) if c in "_."}
        terms = {symbol[start:end].lower() for start in starts
                 for end in range(start + 1, len(symbol) + 1)}
        for package, versions in rows.items():
            if not versions:
                continue
            key = hashlib.sha256(f"{package}::{symbol}".encode()).hexdigest()
            write_json(root / "exports" / key[:2] / f"{key}.json", versions)
            latest = max(versions, key=lambda v: tuple(map(int, v.split("."))))
            db.executemany("INSERT INTO hits VALUES (?, ?, ?, ?)",
                           ((term, symbol, package, latest) for term in terms))
    db.commit()


def write_search(root: Path, db: sqlite3.Connection) -> int:
    count = 0
    query = db.execute("SELECT term, symbol, package, version FROM hits ORDER BY term, symbol, package")
    for term, hits in groupby(query, key=lambda hit: hit[0]):
        count += 1
        key = hashlib.sha256(term.encode()).hexdigest()
        bucket = root / "search" / key[:2] / key
        page = 1
        current = list(islice(hits, PAGE_SIZE))
        while current:
            following = list(islice(hits, PAGE_SIZE))
            record = {
                "results": [{"export": f"{pkg}::{symbol}", "version": ver}
                            for _, symbol, pkg, ver in current],
                "next_page": page + 1 if following else None,
            }
            write_json(bucket / f"{page}.json", record)
            current = following
            page += 1
    return count


def build(root: Path) -> int:
    # Deployment generates these outputs on a fresh checkout.
    with tempfile.TemporaryDirectory() as temporary:
        db = sqlite3.connect(Path(temporary) / "hits.sqlite")
        try:
            collect(root, db)
            count = write_search(root, db)
        finally:
            db.close()
    write_json(root / "exports" / "index.json", {"schema": 1})
    return count


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    default = Path(__file__).resolve().parent.parent / "reuse/v1"
    parser.add_argument("--root", type=Path, default=default)
    print(f"Built API discovery pages for {build(parser.parse_args().root)} terms.")
