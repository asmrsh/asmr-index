#!/usr/bin/env python3
"""Automated PR verifier for asmr-index (ownership + sharding + SHA-256 integrity)."""

import hashlib
import json
import os
import subprocess
import sys
import tarfile
import urllib.request
from pathlib import Path


def shard_path(name: str) -> str:
    n = name.lower()
    if len(n) == 1:
        return f"1/{n}"
    if len(n) == 2:
        return f"2/{n}"
    if len(n) == 3:
        return f"3/{n[0]}/{n}"
    return f"{n[:2]}/{n[2:4]}/{n}"


def check_repo_permission(repo: str, actor: str, token: str) -> None:
    url = f"https://api.github.com/repos/{repo}/collaborators/{actor}/permission"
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
        raise RuntimeError(f"PR author @{actor} lacks write permission on {repo} (got: {perm})")


def verify_tarball(url: str, expected_sha256: str) -> None:
    req = urllib.request.Request(url, headers={"User-Agent": "asmr-index-bot"})
    with urllib.request.urlopen(req) as resp:
        blob = resp.read()
    actual = hashlib.sha256(blob).hexdigest()
    if actual != expected_sha256:
        raise RuntimeError(f"SHA-256 mismatch for {url}: expected {expected_sha256}, got {actual}")
    import io

    with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as tf:
        names = tf.getnames()
        if not any(n.endswith("/asmr.toml") or n == "asmr.toml" for n in names):
            raise RuntimeError(f"Tarball {url} does not contain asmr.toml")


def main() -> None:
    base_ref = os.environ.get("GITHUB_BASE_REF", "main")
    actor = os.environ.get("PR_AUTHOR", "")
    token = os.environ.get("GITHUB_TOKEN", "")

    changed = subprocess.check_output(
        ["git", "diff", "--name-only", f"origin/{base_ref}...HEAD"], text=True
    ).splitlines()
    changed = [c.strip() for c in changed if c.strip()]
    if not changed:
        raise RuntimeError("No modified files in PR.")

    for rel in changed:
        fpath = Path(rel)
        if not fpath.exists():
            raise RuntimeError(f"Deleting index entries is forbidden: {rel}")
        lines = [l.strip() for l in fpath.read_text(encoding="utf-8").splitlines() if l.strip()]
        entries = [json.loads(l) for l in lines]
        if not entries:
            raise RuntimeError(f"Empty index file: {rel}")

        first_repo = entries[0]["repo"]
        seen_vers = set()
        for e in entries:
            expected = shard_path(e["name"])
            if rel != expected:
                raise RuntimeError(f"Wrong shard path: {rel} != {expected}")
            if e["repo"] != first_repo:
                raise RuntimeError(f"Repo hijacking detected: {e['repo']} != {first_repo}")
            if e["vers"] in seen_vers:
                raise RuntimeError(f"Duplicate version {e['vers']} in {rel}")
            seen_vers.add(e["vers"])

        latest = entries[-1]
        if actor and token:
            check_repo_permission(latest["repo"], actor, token)
        verify_tarball(latest["dist"]["url"], latest["dist"]["sha256"])
        print(f"Verified {latest['name']}@{latest['vers']} ({latest['repo']})")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"Verification failed: {exc}", file=sys.stderr)
        sys.exit(1)
