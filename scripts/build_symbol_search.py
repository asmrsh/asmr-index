#!/usr/bin/env python3
"""Build qualified export lookups and paged discovery from the exact symbol index."""

import argparse
from collections import defaultdict
from functools import lru_cache
import hashlib
from itertools import groupby, islice
import json
from pathlib import Path
import sqlite3
import tempfile

from build_search_index import package_shards

PAGE_SIZE = 32


def write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, separators=(",", ":")) + "\n")


def project_releases(registry: Path, db: sqlite3.Connection) -> None:
    db.execute("""CREATE TABLE releases (
        package TEXT, version TEXT, active INTEGER,
        PRIMARY KEY (package, version)
    ) WITHOUT ROWID""")
    for path, rows in package_shards(registry):
        records = [(row["name"], row["vers"], not row.get("yanked", False)) for row in rows]
        db.executemany("INSERT INTO releases VALUES (?, ?, ?)", records)
        if not all(record[2] for record in records):
            path.write_text("".join(json.dumps(row, separators=(",", ":")) + "\n"
                                    for row, record in zip(rows, records) if record[2]))


def version_key(value):
    parts = tuple(map(int, value.split(".")))
    return parts + (0,) * (3 - len(parts))


def write_history(root, entry, versions, ranked):
    def pages(scope, rows):
        key = hashlib.sha256(f"{entry}@{scope}".encode()).hexdigest()
        folder = root / "history" / key[:2] / key
        page = 1
        current = list(islice(rows, PAGE_SIZE))
        while current:
            following = list(islice(rows, PAGE_SIZE))
            write_json(folder / f"{page}.json", {
                "versions": {v: versions[v] for v in current},
                "next_page": page + 1 if following else None,
            })
            page += 1
            current = following

    pages("*", iter(ranked))
    for width in (1, 2, 3):
        eligible = (v for v in ranked if not any(version_key(v)[:width - 1]))
        for prefix, rows in groupby(eligible, key=lambda v: version_key(v)[:width]):
            pages(".".join(map(str, prefix)), rows)


def collect(root: Path, db: sqlite3.Connection, publish: bool) -> None:
    db.execute("""CREATE TABLE hits (
        term TEXT, symbol TEXT, package TEXT, version TEXT,
        PRIMARY KEY (term, symbol, package)
    ) WITHOUT ROWID""")
    @lru_cache(maxsize=64)
    def releases(package):
        return dict(db.execute("SELECT version, active FROM releases WHERE package = ?", (package,)))

    for source in (root / "symbols").glob("*/*.json"):
        symbol = source.stem
        rows = json.loads(source.read_bytes())
        starts = {0} | {i + 1 for i, c in enumerate(symbol) if c in "_."}
        terms = {symbol[start:end].lower() for start in starts
                 for end in range(start + 1, len(symbol) + 1)}
        for package, versions in rows.items():
            if publish:
                registered = releases(package)
                unknown = versions.keys() - registered.keys()
                if unknown:
                    raise ValueError(f"{package}::{symbol}: unregistered versions {', '.join(sorted(unknown))}")
                versions = {v: key for v, key in versions.items() if registered[v]}
                rows[package] = versions
            if not versions:
                continue
            key = hashlib.sha256(f"{package}::{symbol}".encode()).hexdigest()
            write_json(root / "exports" / key[:2] / f"{key}.json", versions)
            exact = defaultdict(dict)
            for version, pointer in versions.items():
                canonical = ".".join(map(str, version_key(version)))
                exact[canonical][version] = pointer
            for canonical, pointers in exact.items():
                pin = hashlib.sha256(f"{package}::{symbol}@{canonical}".encode()).hexdigest()
                write_json(root / "pins" / pin[:2] / f"{pin}.json", pointers)
            ranked = sorted(versions, key=version_key, reverse=True)
            latest = ranked[0]
            write_history(root, f"{package}::{symbol}", versions, ranked)
            latest_pin = hashlib.sha256(f"{package}::{symbol}@latest".encode()).hexdigest()
            write_json(root / "pins" / latest_pin[:2] / f"{latest_pin}.json", {latest: versions[latest]})
            db.executemany("INSERT INTO hits VALUES (?, ?, ?, ?)",
                           ((term, symbol, package, latest) for term in terms))
        if publish:
            write_json(source, {package: versions for package, versions in rows.items() if versions})
    db.commit()


def write_pages(root: Path, query: str, hits) -> None:
    key = hashlib.sha256(query.encode()).hexdigest()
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


def write_search(root: Path, db: sqlite3.Connection) -> int:
    count = 0
    query = db.execute("SELECT term, symbol, package, version FROM hits ORDER BY term, symbol, package")
    for term, hits in groupby(query, key=lambda hit: hit[0]):
        write_pages(root, term, hits)
        count += 1

    query = db.execute("SELECT term, symbol, package, version FROM hits ORDER BY package, term, symbol")
    for (package, term), hits in groupby(query, key=lambda hit: (hit[2], hit[0])):
        write_pages(root, f"{package}::{term}", hits)

    query = db.execute("""SELECT term, symbol, package, version FROM hits
                          WHERE term = lower(symbol) ORDER BY package, symbol""")
    for package, hits in groupby(query, key=lambda hit: hit[2]):
        write_pages(root, f"{package}::", hits)
    return count


def build(root: Path, publish: bool = False) -> int:
    # Deployment generates these outputs on a fresh checkout.
    if publish and root.parts[-2:] != ("reuse", "v1"):
        raise ValueError("--publish expects the registry's reuse/v1 directory")
    with tempfile.TemporaryDirectory() as temporary:
        db = sqlite3.connect(Path(temporary) / "hits.sqlite")
        try:
            if publish:
                project_releases(root.resolve().parent.parent, db)
            collect(root, db, publish)
            count = write_search(root, db)
        finally:
            db.close()
    write_json(root / "exports" / "index.json", {"schema": 1})
    write_json(root / "pins" / "index.json", {"schema": 1})
    write_json(root / "history" / "index.json", {"schema": 1})
    return count


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    default = Path(__file__).resolve().parent.parent / "reuse/v1"
    parser.add_argument("--root", type=Path, default=default)
    parser.add_argument("--publish", action="store_true",
                        help="filter withdrawn versions from the served shards in a disposable checkout")
    args = parser.parse_args()
    print(f"Built API discovery pages for {build(args.root, args.publish)} terms.")
