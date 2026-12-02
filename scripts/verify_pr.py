#!/usr/bin/env python3
"""Automated PR verifier for asmr-index.

Enforces:
  1. Shard-only changes (no workflow/script/site tampering, no file deletions).
  2. Strict package naming & `-`/`_` anti-squatting collision detection.
  3. Append-only publishing (new package or new versions) with repo ownership
     and tarball SHA-256 + asmr.toml verification.
  4. Yank / unyank PRs (flipping ONLY `yanked` on existing lines) with repo
     ownership verification.
"""

import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import urllib.request
from pathlib import Path

PKG_NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


def shard_path(name: str) -> str:
    n = name.lower()
    if len(n) == 1:
        return f"1/{n}"
    if len(n) == 2:
        return f"2/{n}"
    if len(n) == 3:
        return f"3/{n[0]}/{n}"
    return f"{n[:2]}/{n[2:4]}/{n}"


def is_valid_shard_path(rel: str) -> bool:
    parts = rel.split("/")
    if len(parts) == 2 and parts[0] in {"1", "2"}:
        name = parts[1]
    elif len(parts) == 3 and (parts[0] == "3" or (len(parts[0]) == 2 and len(parts[1]) == 2)):
        name = parts[2]
    else:
        return False
    return bool(PKG_NAME_RE.match(name)) and rel == shard_path(name)


def canonical_name(name: str) -> str:
    return name.lower().replace("-", "_")


def normalize_repo(repo: str) -> str:
    r = repo.strip()
    for prefix in ("https://github.com/", "http://github.com/"):
        if r.startswith(prefix):
            r = r[len(prefix):]
    r = r.rstrip("/")
    if r.endswith(".git"):
        r = r[:-4]
    if not REPO_RE.match(r):
        raise RuntimeError(f"Invalid GitHub repository '{repo}' (expected owner/repo)")
    return r


def get_dist(entry: dict) -> tuple[str, str]:
    if "dl" in entry and "cksum" in entry:
        return entry["dl"], entry["cksum"]
    if "dist" in entry and isinstance(entry["dist"], dict):
        return entry["dist"]["url"], entry["dist"]["sha256"]
    raise RuntimeError(f"Missing dl/cksum in entry {entry.get('name')}@{entry.get('vers')}")


def check_repo_permission(repo: str, actor: str, token: str) -> None:
    slug = normalize_repo(repo)
    url = f"https://api.github.com/repos/{slug}/collaborators/{actor}/permission"
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "User-Agent": "asmr-index-bot",
        },
    )
    with urllib.request.urlopen(req) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    perm = data.get("permission", "none")
    if perm not in {"admin", "maintain", "write"}:
        raise RuntimeError(f"PR author @{actor} lacks write permission on {slug} (got: {perm})")


def verify_tarball(url: str, expected_sha256: str) -> None:
    req = urllib.request.Request(url, headers={"User-Agent": "asmr-index-bot"})
    with urllib.request.urlopen(req) as resp:
        blob = resp.read()
    actual = hashlib.sha256(blob).hexdigest()
    if actual != expected_sha256:
        raise RuntimeError(f"SHA-256 mismatch for {url}: expected {expected_sha256}, got {actual}")
    with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as tf:
        names = tf.getnames()
        if not any(n.endswith("/asmr.toml") or n == "asmr.toml" for n in names):
            raise RuntimeError(f"Tarball {url} does not contain asmr.toml")


def load_base_entries(base_ref: str, rel: str) -> list[dict] | None:
    res = subprocess.run(
        ["git", "show", f"{base_ref}:{rel}"],
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        return None
    lines = [l.strip() for l in res.stdout.splitlines() if l.strip()]
    return [json.loads(l) for l in lines]


def list_base_packages(base_ref: str) -> dict[str, str]:
    """Return map of canonical_name -> original_name for all existing packages."""
    out = subprocess.check_output(
        ["git", "ls-tree", "-r", "--name-only", base_ref], text=True
    )
    existing: dict[str, str] = {}
    for rel in out.splitlines():
        rel = rel.strip()
        if is_valid_shard_path(rel):
            pkg = rel.rsplit("/", 1)[-1]
            existing[canonical_name(pkg)] = pkg
    return existing


def strip_yanked(entry: dict) -> dict:
    copy = dict(entry)
    copy.pop("yanked", None)
    return copy


def verify_file(
    rel: str,
    base_entries: list[dict] | None,
    head_entries: list[dict],
    existing_pkgs: dict[str, str],
    actor: str,
    token: str,
    skip_network: bool = False,
) -> str:
    if not is_valid_shard_path(rel):
        raise RuntimeError(f"Non-shard file modification forbidden in package PR: {rel}")
    if not head_entries:
        raise RuntimeError(f"Empty index file: {rel}")

    pkg_name = head_entries[0]["name"]
    if not PKG_NAME_RE.match(pkg_name):
        raise RuntimeError(f"Invalid package name '{pkg_name}' (must match {PKG_NAME_RE.pattern})")
    if rel != shard_path(pkg_name):
        raise RuntimeError(f"Wrong shard path: {rel} != {shard_path(pkg_name)}")

    first_repo = normalize_repo(head_entries[0]["repo"])
    seen_vers: set[str] = set()
    for e in head_entries:
        if e.get("name") != pkg_name:
            raise RuntimeError(f"Mismatched package name in {rel}: {e.get('name')} != {pkg_name}")
        if normalize_repo(e["repo"]) != first_repo:
            raise RuntimeError(f"Repo hijacking detected: {e['repo']} != {first_repo}")
        vers = e.get("vers", "")
        if not vers or vers in seen_vers:
            raise RuntimeError(f"Invalid or duplicate version '{vers}' in {rel}")
        seen_vers.add(vers)

    # New package: check -/_ collision against all existing packages
    if base_entries is None:
        canon = canonical_name(pkg_name)
        if canon in existing_pkgs and existing_pkgs[canon] != pkg_name:
            raise RuntimeError(
                f"Package name collision: '{pkg_name}' conflicts with existing '{existing_pkgs[canon]}'"
            )
        if len(head_entries) != 1:
            raise RuntimeError(f"New package PR must contain exactly 1 version entry: {rel}")
        if head_entries[0].get("yanked", False):
            raise RuntimeError(f"Cannot publish a new package already yanked: {pkg_name}")
        new_entries = head_entries
        op = "publish-new"
    else:
        if len(head_entries) < len(base_entries):
            raise RuntimeError(f"Deleting historical versions is forbidden: {rel}")
        base_repo = normalize_repo(base_entries[0]["repo"])
        if first_repo != base_repo:
            raise RuntimeError(f"Repo hijacking detected: {first_repo} != {base_repo}")

        yank_changes = 0
        for i, old in enumerate(base_entries):
            cur = head_entries[i]
            if strip_yanked(old) != strip_yanked(cur):
                raise RuntimeError(
                    f"Mutating historical version {old.get('vers')} in {rel} is forbidden (only `yanked` may change)"
                )
            if bool(old.get("yanked", False)) != bool(cur.get("yanked", False)):
                yank_changes += 1

        new_entries = head_entries[len(base_entries):]
        if new_entries and yank_changes:
            raise RuntimeError(f"Do not mix version publishing and yank changes in one PR: {rel}")
        if not new_entries and yank_changes == 0:
            raise RuntimeError(f"No effective changes in {rel}")
        for ne in new_entries:
            if ne.get("yanked", False):
                raise RuntimeError(f"Cannot publish newly appended version already yanked: {ne['vers']}")
        op = "yank" if yank_changes else "publish"

    if not skip_network:
        if actor and token:
            check_repo_permission(first_repo, actor, token)
        for ne in new_entries:
            dl_url, cksum = get_dist(ne)
            verify_tarball(dl_url, cksum)

    return op


def main() -> None:
    base_branch = os.environ.get("GITHUB_BASE_REF", "main")
    base_ref = f"origin/{base_branch}"
    actor = os.environ.get("PR_AUTHOR", "")
    token = os.environ.get("GITHUB_TOKEN", "")
    skip_network = os.environ.get("ASMR_VERIFY_SKIP_NET", "") == "1"

    changed = subprocess.check_output(
        ["git", "diff", "--name-only", f"{base_ref}...HEAD"], text=True
    ).splitlines()
    changed = [c.strip() for c in changed if c.strip()]
    if not changed:
        raise RuntimeError("No modified files in PR.")

    existing_pkgs = list_base_packages(base_ref)
    for rel in changed:
        fpath = Path(rel)
        if not fpath.exists():
            raise RuntimeError(f"Deleting index entries is forbidden: {rel}")
        lines = [l.strip() for l in fpath.read_text(encoding="utf-8").splitlines() if l.strip()]
        head_entries = [json.loads(l) for l in lines]
        base_entries = load_base_entries(base_ref, rel)
        op = verify_file(rel, base_entries, head_entries, existing_pkgs, actor, token, skip_network)
        print(f"Verified [{op}] {rel} ({len(head_entries)} version(s))")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"Verification failed: {exc}", file=sys.stderr)
        sys.exit(1)
