#!/usr/bin/env python3
"""Build qualified export lookups and paged discovery from the exact symbol index."""

import argparse
from collections import defaultdict
from functools import lru_cache
import hashlib
from itertools import combinations, groupby, islice
import json
from pathlib import Path
import re
import sqlite3
import tempfile

from build_search_index import package_shards

PAGE_SIZE = 32
PAGE_LIMIT = 32 << 10
EXPORT_KINDS = ("alias", "constant", "data", "function", "macro")
CONTRACT_FIELDS = {
    "function": ("declared_contract",),
    "macro": ("signature", "declared_contract"),
    "constant": ("value",),
}
CONTRACT_LIMIT = 384
METADATA_LIMIT = 1 << 20
FINGERPRINTS = (
    ("code_sha256", "code", "function"),
    ("private_code_sha256", "code", "function"),
    ("source_private_code_sha256", "code", "function"),
    ("macro_sha256", "macros", "macro"),
    ("macro_params_sha256", "macro-params", "macro"),
)
DEPENDENT_FINGERPRINTS = (
    ("macro_deps_sha256", "macro-deps", "macro"),
    ("macro_deps_params_sha256", "macro-deps-params", "macro"),
)
SEARCH_RECORDS = {
    "function": ("code-records", "o", "code_sha256", set()),
    "private-code": ("private-code-records", "o", "private_code_sha256", set()),
    "source-code": ("source-code-records", "o", "source_private_code_sha256", set()),
    "macro": ("macro-records", "inc", "macro_sha256", {"macro_params_sha256"}),
    "macro-deps": ("macro-dep-records", "inc", "macro_deps_sha256", {"macro_deps_params_sha256"}),
}
ARTIFACT_INDEXES = ("artifacts", "code", "macros", "macro-params", "macro-deps", "macro-deps-params")
PRESENCE_LIMIT = 8192
PRESENCE_SHARDED = b"ASMRSHARD1"


def compact_json(value):
    return json.dumps(value, separators=(",", ":"))


def project_cost(record, load_metadata):
    files = record.get("files")
    dependencies = record.get("requires")
    if not isinstance(files, list) or not isinstance(dependencies, list):
        return None
    sizes = {}
    kinds = {}
    for file in files:
        transfer = file.get("gzip", file) if isinstance(file, dict) else None
        size = transfer.get("size") if isinstance(transfer, dict) else None
        if type(size) is not int or size < 0:
            return None
        key = file.get("sha256")
        if not isinstance(key, str) or not re.fullmatch(r"[a-f0-9]{64}", key):
            return None
        if key in sizes and (sizes[key] != size or kinds[key] != file.get("kind")):
            return None
        sizes[key] = size
        kinds[key] = file.get("kind")

    best = sum(sizes.values())
    if len(sizes) < 2:
        return [best, len(dependencies)]
    bundles = []
    for field, kind in (("bundle_index", "o"), ("object_bundle", "o"), ("header_bundle", "inc")):
        pointer = record.get(field)
        count = record.get(f"{field}_member_count")
        # The resolver considers a grouped bundle for one export only if
        # its member count is published.
        if pointer is None or (field != "bundle_index" and count is None):
            continue
        if count is not None and (type(count) is not int or not 2 <= count <= len(sizes)):
            continue
        meta = load_metadata(pointer)
        bundle = meta.get("bundle") if isinstance(meta, dict) else None
        if not isinstance(bundle, dict):
            continue
        members, size = bundle.get("members"), bundle.get("size")
        if (type(size) is not int or size < 0 or not isinstance(members, list) or len(members) < 2
                or (count is not None and count != len(members))
                or any(not isinstance(key, str) or kinds.get(key) != kind for key in members)):
            continue
        unique = set(members)
        if len(unique) == len(members) and size < sum(sizes[key] for key in unique):
            bundles.append((unique, size))
    for count in range(1, len(bundles) + 1):
        for selection in combinations(bundles, count):
            covered = set().union(*(members for members, _ in selection))
            cost = sum(size for _, size in selection) + sum(sizes[key] for key in sizes.keys() - covered)
            best = min(best, cost)
    return [best, len(dependencies)]


def project_fields(record, kind, *, cost=None):
    if not isinstance(kind, str):
        return None
    fields = {}
    for field in CONTRACT_FIELDS.get(kind, ()):
        value = record.get(field)
        if (isinstance(value, str) and value.strip() and len(value) <= CONTRACT_LIMIT
                and len(compact_json(value)) <= CONTRACT_LIMIT):
            fields[field] = value
    if cost is not None:
        fields["cost"] = cost
    return compact_json(fields) if fields else None


def write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(compact_json(value) + "\n")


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


def write_release_heads(root, db):
    """Publish one newest active release per package and supported caret prefix."""
    rows = db.execute("SELECT package, version FROM releases WHERE active ORDER BY package")
    for package, releases in groupby(rows, key=lambda row: row[0]):
        heads = {}
        for _, version in releases:
            parts = version_key(version)
            for width in range(4):
                prefix = parts[:width]
                if prefix and any(prefix[:-1]):
                    break
                if prefix not in heads or parts > version_key(heads[prefix]):
                    heads[prefix] = version
        for prefix, version in heads.items():
            scope = ".".join(map(str, prefix)) if prefix else "*"
            key = hashlib.sha256(f"{package}@{scope}".encode()).hexdigest()
            write_json(root / "release-heads" / key[:2] / f"{key}.json", {"version": version})
    write_json(root / "release-heads" / "index.json", {"schema": 1})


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
        term TEXT, symbol TEXT, package TEXT,
        PRIMARY KEY (term, symbol, package)
    ) WITHOUT ROWID""")
    db.execute("""CREATE TABLE latest_exports (
        symbol TEXT, package TEXT, version TEXT, kind TEXT, contract TEXT,
        PRIMARY KEY (symbol, package)
    ) WITHOUT ROWID""")
    db.execute("""CREATE TABLE artifacts (
        index_name TEXT, sha TEXT, package TEXT, version TEXT, symbol TEXT, kind TEXT, contract TEXT,
        PRIMARY KEY (index_name, sha, package, symbol, version)
    ) WITHOUT ROWID""")
    db.execute("CREATE TABLE pin_keys (sha TEXT PRIMARY KEY) WITHOUT ROWID")

    def write_pin(entry, version, pointers):
        key = hashlib.sha256(f"{entry}@{version}".encode()).hexdigest()
        write_json(root / "pins" / key[:2] / f"{key}.json", pointers)
        db.execute("INSERT INTO pin_keys VALUES (?)", (key,))

    @lru_cache(maxsize=64)
    def releases(package):
        return dict(db.execute("SELECT version, active FROM releases WHERE package = ?", (package,)))

    @lru_cache(maxsize=256)
    def metadata(package, version, pointer):
        if package in (".", "..") or not re.fullmatch(r"[A-Za-z0-9_.-]+", package):
            raise ValueError(f"invalid registry package name: {package!r}")
        if not re.fullmatch(r"[0-9]+(?:\.[0-9]+){0,2}", version):
            raise ValueError(f"{package}: invalid registry version {version!r}")
        if not isinstance(pointer, str) or not re.fullmatch(r"[a-f0-9]{64}", pointer):
            if publish:
                raise ValueError(f"{package}@{version}: invalid export metadata hash")
            return None
        path = root / "packages" / package / version / f"{pointer}.json"
        if not publish and not path.is_file():
            return None
        with path.open("rb") as stream:
            data = stream.read(METADATA_LIMIT + 1)
        if len(data) > METADATA_LIMIT:
            raise ValueError(f"{path}: export metadata exceeds {METADATA_LIMIT} bytes")
        if hashlib.sha256(data).hexdigest() != pointer:
            raise ValueError(f"{path}: export metadata SHA-256 mismatch")
        return json.loads(data)

    @lru_cache(maxsize=256)
    def fingerprint_record(package, version, pointer, kind, symbol=None):
        directory, _, field, optional = SEARCH_RECORDS[kind]
        destination = root / directory / package / version
        if symbol is not None:
            destination /= symbol
        path = destination / f"{pointer}.json"
        try:
            with path.open("rb") as stream:
                data = stream.read(513)
        except FileNotFoundError:
            return None
        if len(data) > 512:
            raise ValueError(f"{path}: oversized {kind} search record")
        row = json.loads(data)
        required = {"artifact_sha256", field}
        if (not isinstance(row, dict) or not required <= row.keys() <= required | optional
                or any(not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{64}", value)
                       for value in row.values())):
            raise ValueError(f"{path}: invalid {kind} search record")
        return row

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
                write_pin(f"{package}::{symbol}", canonical, pointers)
            ranked = sorted(versions, key=version_key, reverse=True)
            latest = ranked[0]
            write_history(root, f"{package}::{symbol}", versions, ranked)
            write_pin(f"{package}::{symbol}", "latest", {latest: versions[latest]})
            latest_record = metadata(package, latest, versions[latest]) or {}
            kind = latest_record.get("kind")
            kind = kind if kind in EXPORT_KINDS else None
            cost = project_cost(latest_record, lambda pointer: metadata(package, latest, pointer))
            db.execute("INSERT INTO latest_exports VALUES (?, ?, ?, ?, ?)",
                       (symbol, package, latest, kind, project_fields(latest_record, kind, cost=cost)))
            db.executemany("INSERT INTO hits VALUES (?, ?, ?)",
                           ((term, symbol, package) for term in terms))
            for version, pointer in versions.items():
                record = metadata(package, version, pointer) or {}
                files = record.get("files", [])
                if not files:
                    continue
                # The first artifact implements this export. Later artifacts
                # are support objects and have their own entry if exported.
                artifact = files[0]
                sha = artifact["sha256"]
                if not isinstance(sha, str) or not re.fullmatch(r"[a-f0-9]{64}", sha):
                    raise ValueError(f"{package}::{symbol}@{version}: invalid artifact SHA-256")
                kind = record.get("kind") or artifact["kind"]
                contract = project_fields(record, kind)
                db.execute("INSERT INTO artifacts VALUES (?, ?, ?, ?, ?, ?, ?)",
                           ("artifacts", sha, package, version, symbol, kind, contract))
                requires = record.get("requires")
                dependent = kind == "macro" and bool(requires)
                storage_kinds = ["macro-deps" if dependent else kind] if isinstance(kind, str) else []
                if kind == "function":
                    storage_kinds.extend(("private-code", "source-code"))
                for storage_kind in storage_kinds:
                    storage = SEARCH_RECORDS.get(storage_kind)
                    if (not storage or (storage_kind in ("macro", "macro-deps") and len(files) != 1)
                            or any(file["kind"] != storage[1] for file in files)):
                        continue
                    if storage_kind == "function":
                        scopes = (None, symbol) if len(files) == 1 else (symbol,)
                    else:
                        scopes = (symbol,) if storage_kind in ("private-code", "source-code") else (None,)
                    for scope in scopes:
                        extra = fingerprint_record(package, version, pointer, storage_kind, scope)
                        if extra is None:
                            continue
                        fingerprints = {field: value for field, value in extra.items() if field != "artifact_sha256"}
                        if (extra["artifact_sha256"] != sha
                                or any(record.get(field, value) != value for field, value in fingerprints.items())):
                            raise ValueError(f"{package}::{symbol}@{version}: {kind} search record differs from release metadata")
                        record = record | fingerprints
                indexed = set()
                for field, index_name, kind in (DEPENDENT_FINGERPRINTS if dependent else FINGERPRINTS):
                    if field not in record:
                        continue
                    key = record[field]
                    if (record.get("kind") != kind or not isinstance(key, str)
                            or not re.fullmatch(r"[a-f0-9]{64}", key)):
                        raise ValueError(f"{package}::{symbol}@{version}: invalid {field}")
                    if (index_name, key) in indexed:
                        continue
                    indexed.add((index_name, key))
                    projected = contract
                    if dependent:
                        if (not isinstance(requires, list)
                                or any(not isinstance(item, list) or len(item) != 2
                                       or any(not isinstance(value, str) for value in item) for item in requires)):
                            raise ValueError(f"{package}::{symbol}@{version}: invalid macro dependencies")
                        projected = compact_json({**json.loads(contract or "{}"), "requires": requires})
                    db.execute("INSERT INTO artifacts VALUES (?, ?, ?, ?, ?, ?, ?)",
                               (index_name, key, package, version, symbol, kind, projected))
        if publish:
            write_json(source, {package: versions for package, versions in rows.items() if versions})
    db.commit()


class ResultPages:
    # compact_json escapes non-ASCII characters, so character count is byte count.
    empty_size = len(compact_json({"results": [], "next_page": None})) + 1

    def __init__(self, bucket: Path):
        self.bucket = bucket
        self.page = 1
        self.reset()

    def reset(self):
        self.results = []
        self.size = self.empty_size
        self.limit = PAGE_LIMIT - max(0, len(str(self.page + 1)) - len("null"))

    def append(self, row, row_size):
        if self.results and (len(self.results) == PAGE_SIZE or self.size + 1 + row_size > self.limit):
            self.write(self.page + 1)
            self.page += 1
            self.reset()
        if self.size + row_size > self.limit:
            raise ValueError(f"{row['export']}: result exceeds {PAGE_LIMIT} byte page limit")
        self.size += row_size + bool(self.results)
        self.results.append(row)

    def write(self, following):
        if self.results:
            write_json(self.bucket / f"{self.page}.json", {"results": self.results, "next_page": following})


def write_result_pages(bucket: Path, rows) -> None:
    pages = ResultPages(bucket)
    for row in rows:
        pages.append(row, len(compact_json(row)))
    pages.write(None)


def write_pages(root: Path, db: sqlite3.Connection, query: str, hits, *, exact=False) -> None:
    sha = hashlib.sha256(query.encode()).hexdigest()
    search = root / "search"
    if exact:
        search /= "exact"

    def writer(directory):
        db.execute("INSERT INTO search_keys VALUES (?, ?)", (directory.relative_to(root).as_posix(), sha))
        return ResultPages(directory / sha[:2] / sha)

    # Stream the group once and retain only the current page for each index.
    all_results = writer(search)
    by_kind = {}
    for _, symbol, package, version, kind, contract in hits:
        row = {"export": f"{package}::{symbol}", "version": version}
        if kind is not None:
            row["kind"] = kind
        if contract is not None:
            row.update(json.loads(contract))
        row_size = len(compact_json(row))
        all_results.append(row, row_size)
        if kind is not None:
            if kind not in by_kind:
                by_kind[kind] = writer(search / "kinds" / kind)
            by_kind[kind].append(row, row_size)
    all_results.write(None)
    for pages in by_kind.values():
        pages.write(None)


def write_search(root: Path, db: sqlite3.Connection) -> int:
    count = 0
    table = """SELECT term, symbol, package, version, kind, contract
               FROM hits JOIN latest_exports USING (symbol, package)"""
    query = db.execute(table + " ORDER BY term, symbol, package")
    for term, hits in groupby(query, key=lambda hit: hit[0]):
        write_pages(root, db, term, hits)
        count += 1

    query = db.execute(table + " ORDER BY package, term, symbol")
    for (package, term), hits in groupby(query, key=lambda hit: (hit[2], hit[0])):
        write_pages(root, db, f"{package}::{term}", hits)

    query = db.execute("SELECT '', symbol, package, version, kind, contract "
                       "FROM latest_exports ORDER BY package, symbol")
    for package, hits in groupby(query, key=lambda hit: hit[2]):
        write_pages(root, db, f"{package}::", hits)
    return count


def write_exact_search(root: Path, db: sqlite3.Connection) -> None:
    table = "SELECT symbol, symbol, package, version, kind, contract FROM latest_exports"
    query = db.execute(table + " ORDER BY symbol, package")
    for symbol, hits in groupby(query, key=lambda hit: hit[1]):
        write_pages(root, db, symbol, hits, exact=True)
    query = db.execute(table + " ORDER BY package, symbol")
    for (package, symbol), hits in groupby(query, key=lambda hit: (hit[2], hit[1])):
        write_pages(root, db, f"{package}::{symbol}", hits, exact=True)


def write_presence(path, bits, count):
    if count > PRESENCE_LIMIT // 2:
        path.unlink(missing_ok=True)
        return
    size = 256
    while size < count * 2:
        size *= 2
    # Fold into a smaller power-of-two bitmap using only the low hash bits.
    folded = bytearray(size)
    for i, byte in enumerate(bits):
        folded[i & (size - 1)] |= byte
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(hashlib.sha256(folded).digest() + folded)


def write_presence_index(directory, hashes, total):
    width = 0
    # Keep spare capacity in sharded indexes for uneven hash distribution.
    if total > PRESENCE_LIMIT // 2:
        width = 1
        while width < 4 and total > (16 ** width) * PRESENCE_LIMIT // 4:
            width += 1
    presence = directory / "presence-v1.bin"
    for prefix, shard in groupby(hashes, key=lambda sha: sha[:width]):
        bits = bytearray(PRESENCE_LIMIT)
        count = 0
        for sha in shard:
            count += 1
            if count <= PRESENCE_LIMIT // 2:
                for offset in range(width, width + 16, 4):
                    bit = int(sha[offset:offset + 4], 16)
                    bits[bit >> 3] |= 1 << (bit & 7)
        path = directory / "presence-shards-v1" / f"{prefix}.bin" if width else presence
        write_presence(path, bits, count)
    if width:
        directory.mkdir(parents=True, exist_ok=True)
        presence.write_bytes(PRESENCE_SHARDED + bytes((width,)))
    elif not total:
        write_presence(presence, bytearray(PRESENCE_LIMIT), 0)


def write_search_presence(root, db):
    counts = db.execute("SELECT directory, count(*) FROM search_keys GROUP BY directory")
    for directory, total in counts:
        rows = db.execute("SELECT sha FROM search_keys WHERE directory = ? ORDER BY sha", (directory,))
        write_presence_index(root / directory, (sha for sha, in rows), total)


def write_artifacts(root, db):
    counts = dict(db.execute("SELECT index_name, count(DISTINCT sha) FROM artifacts GROUP BY index_name"))
    rows = db.execute("SELECT index_name, sha, package, symbol, version, kind, contract FROM artifacts "
                      "ORDER BY index_name, sha, package, symbol, version")
    for (name, sha), group in groupby(rows, key=lambda row: row[:2]):
        write_result_pages(root / name / sha[:2] / sha, (
            {"export": f"{pkg}::{symbol}", "version": ver, "kind": kind}
            | (json.loads(contract) if contract is not None else {})
            for _, _, pkg, symbol, ver, kind, contract in group
        ))
    for name in ARTIFACT_INDEXES:
        directory = root / name
        write_json(directory / "index.json", {"schema": 1})
        rows = db.execute("SELECT DISTINCT sha FROM artifacts WHERE index_name = ? ORDER BY sha", (name,))
        write_presence_index(directory, (sha for sha, in rows), counts.get(name, 0))


def build(root: Path, publish: bool = False) -> int:
    # Deployment generates these outputs on a fresh checkout.
    if publish and root.parts[-2:] != ("reuse", "v1"):
        raise ValueError("--publish expects the registry's reuse/v1 directory")
    with tempfile.TemporaryDirectory() as temporary:
        db = sqlite3.connect(Path(temporary) / "hits.sqlite")
        try:
            if publish:
                project_releases(root.resolve().parent.parent, db)
                write_release_heads(root, db)
            collect(root, db, publish)
            db.execute("""CREATE TABLE search_keys (
                directory TEXT, sha TEXT, PRIMARY KEY (directory, sha)
            ) WITHOUT ROWID""")
            count = write_search(root, db)
            write_exact_search(root, db)
            write_search_presence(root, db)
            write_artifacts(root, db)
            total, = db.execute("SELECT count(*) FROM pin_keys").fetchone()
            pins = db.execute("SELECT sha FROM pin_keys ORDER BY sha")
            write_presence_index(root / "pins", (sha for sha, in pins), total)
        finally:
            db.close()
    write_json(root / "exports" / "index.json", {"schema": 1})
    write_json(root / "pins" / "index.json", {"schema": 1})
    write_json(root / "history" / "index.json", {"schema": 1})
    write_json(root / "search" / "kinds" / "index.json", {"schema": 1})
    write_json(root / "search" / "exact" / "index.json", {"schema": 1})
    return count


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    default = Path(__file__).resolve().parent.parent / "reuse/v1"
    parser.add_argument("--root", type=Path, default=default)
    parser.add_argument("--publish", action="store_true",
                        help="filter withdrawn versions from the served shards in a disposable checkout")
    args = parser.parse_args()
    print(f"Built API discovery pages for {build(args.root, args.publish)} terms.")
