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
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import urllib.request
from pathlib import PurePosixPath
from urllib.parse import urlsplit

PKG_NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
VERSION_RE = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")
SHA256_RE = re.compile(r"[0-9a-f]{64}")
RELEASE_CDNS = {"release-assets.githubusercontent.com", "objects.githubusercontent.com"}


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
    if not REPO_RE.fullmatch(r) or {".", ".."}.intersection(r.split("/")):
        raise RuntimeError(f"Invalid GitHub repository '{repo}' (expected owner/repo)")
    return r.lower()


def get_dist(entry: dict, repo: str) -> tuple[str, str]:
    dist = entry.get("dist", {})
    url = entry.get("dl", dist.get("url", ""))
    checksum = entry.get("cksum", dist.get("sha256", ""))
    if not SHA256_RE.fullmatch(checksum):
        raise RuntimeError("Release requires a lowercase SHA-256 digest")
    if "dist" in entry and (url, checksum) != (dist.get("url"), dist.get("sha256")):
        raise RuntimeError("Conflicting release URL or digest in package entry")
    asset = re.fullmatch(
        r"https://github\.com/([^/]+/[^/]+)/releases/download/([^/]+)/([A-Za-z0-9_.-]+)",
        url,
    )
    version = entry["vers"]
    if (not asset or asset[1].lower() != repo or asset[2] not in {version, "v" + version}
            or asset[3] in {".", ".."}):
        raise RuntimeError("Release URL must use the declared repository and version tag")
    return url, checksum


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise RuntimeError("GitHub permission lookup was redirected")


class ReleaseRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urlsplit(newurl)
        if target.scheme != "https" or target.netloc not in RELEASE_CDNS:
            raise RuntimeError("Release download redirected outside GitHub's release CDN")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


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
    with urllib.request.build_opener(NoRedirect()).open(req, timeout=30) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    perm = data.get("permission", "none")
    if perm not in {"admin", "maintain", "write"}:
        raise RuntimeError(f"PR author @{actor} lacks write permission on {slug} (got: {perm})")


def dependencies(entry: dict) -> dict[str, str]:
    declared = entry.get("deps", {})
    if isinstance(declared, list):
        deps = {dep["name"]: dep["req"] for dep in declared}
        if len(deps) != len(declared) or any(dep.get("optional", False) for dep in declared):
            raise RuntimeError("Registry dependencies must be unique and required")
        return deps
    if not isinstance(declared, dict):
        raise RuntimeError("Invalid registry dependencies")
    return declared


TARGET_FIELDS = ("arch", "abi", "os", "assembler")


def has_wat_target(record: dict, fallback: dict) -> bool:
    target = record.get("target", {})
    value = (target.get("assembler", fallback.get("assembler", []))
             if isinstance(target, dict) else fallback.get("assembler", []))
    return value == "wat" or (isinstance(value, list) and "wat" in value)


def normalize_target(record: dict, fallback: dict) -> dict[str, list[str]]:
    target = record.get("target", {})
    if not isinstance(target, dict):
        raise RuntimeError("WAT target metadata must be a table/object")
    normalized = {}
    for field in TARGET_FIELDS:
        value = target.get(field, fallback.get(field, []))
        values = [value] if isinstance(value, str) else value
        if (not isinstance(values, list)
                or any(not isinstance(item, str) or not item or item.strip() != item
                       for item in values)):
            raise RuntimeError(f"WAT target.{field} must be a string or an array of strings")
        normalized[field] = sorted(set(values))
    return normalized


def verify_wat_manifest(tf: tarfile.TarFile, manifest: dict, entry: dict,
                        manifest_path: PurePosixPath) -> bool:
    package = manifest["package"]
    source = package.get("entry")
    wat_entry = isinstance(source, str) and source.endswith(".wat")
    if not (wat_entry or has_wat_target(manifest, package) or has_wat_target(entry, entry)):
        return False

    target = normalize_target(manifest, package)
    if target != normalize_target(entry, entry):
        raise RuntimeError("Manifest WAT target differs from the registry entry")
    if any(not target[field] for field in TARGET_FIELDS):
        raise RuntimeError("WAT packages require explicit arch, abi, os and assembler target metadata")
    if "wat" not in target["assembler"] or "wasm32" not in target["arch"]:
        raise RuntimeError("WAT entries require assembler wat and arch wasm32")
    if target["assembler"] == ["wat"]:
        if target["arch"] != ["wasm32"]:
            raise RuntimeError("WAT-only packages require arch wasm32")
        if (target["os"], target["abi"]) not in (
                (["none"], ["none"]), (["wasi"], ["wasip1"])):
            raise RuntimeError("WAT-only packages require os/abi none/none or wasi/wasip1")

    if not wat_entry:
        raise RuntimeError("Published WAT packages require an explicit package.entry ending in .wat")
    path = PurePosixPath(source)
    if path.is_absolute() or ".." in path.parts or "\\" in source or "\x00" in source:
        raise RuntimeError("WAT package.entry must be a relative path within the package")
    expected = manifest_path.parent / path
    members = [(PurePosixPath(member.name), member) for member in tf.getmembers()]
    matches = [member for name, member in members if name == expected]
    if len(matches) != 1 or not matches[0].isfile() or matches[0].size == 0:
        raise RuntimeError(f"WAT entry requires one regular, nonempty file: {source}")
    if any(name in expected.parents and not member.isdir() for name, member in members):
        raise RuntimeError("WAT entry parent paths must be directories")
    return True


def verify_manifest(tf: tarfile.TarFile, entry: dict) -> None:
    manifests = []
    for member in tf:
        path = PurePosixPath(member.name)
        if (path.name == "asmr.toml" and 1 <= len(path.parts) <= 2
                and ".." not in path.parts and not path.is_absolute()):
            manifests.append(member)
    if len(manifests) != 1 or not manifests[0].isfile() or manifests[0].size > 65536:
        raise RuntimeError("Release requires one regular root or package-directory asmr.toml")
    with tf.extractfile(manifests[0]) as stream:
        manifest = tomllib.loads(stream.read().decode("utf-8"))
    package = manifest["package"]
    if (package.get("name"), package.get("version")) != (entry["name"], entry["vers"]):
        raise RuntimeError("Manifest package name or version differs from the registry entry")
    if package.get("kind", "lib") != entry.get("kind", "lib"):
        raise RuntimeError("Manifest package kind differs from the registry entry")
    release = manifest.get("release", {})
    if not isinstance(release, dict):
        raise RuntimeError("Manifest release section must be a table")
    build_dependencies = manifest.get("dependencies", {})
    release_dependencies = release.get("dependencies", {})
    if not isinstance(build_dependencies, dict) or not isinstance(release_dependencies, dict):
        raise RuntimeError("Manifest dependency sections must be tables")
    if build_dependencies.keys() & release_dependencies.keys():
        raise RuntimeError("Manifest dependency sections must name distinct packages")
    if build_dependencies | release_dependencies != dependencies(entry):
        raise RuntimeError("Manifest dependencies differ from the registry entry")

    if verify_wat_manifest(tf, manifest, entry, PurePosixPath(manifests[0].name)):
        return

    if entry.get("kind", "lib") != "lib":
        return
    source_dir = PurePosixPath(manifests[0].name).parent / "src"
    members = [(PurePosixPath(member.name), member) for member in tf.getmembers()]
    if not any(path.parent == source_dir and path.suffix == ".s" and member.isfile()
               for path, member in members):
        return

    link_archive = PurePosixPath("lib") / f"lib{entry['name']}.a"
    archives = [member for path, member in members if path == link_archive]
    if len(archives) != 1 or not archives[0].isfile() or archives[0].size <= 8:
        raise RuntimeError(f"Compiled library requires one regular, nonempty {link_archive}")
    with tf.extractfile(archives[0]) as stream:
        if stream.read(8) != b"!<arch>\n":
            raise RuntimeError(f"{link_archive} must be a standalone static archive")


def verify_tarball(url: str, expected_sha256: str, entry: dict) -> None:
    req = urllib.request.Request(url, headers={"User-Agent": "asmr-index-bot"})
    digest = hashlib.sha256()
    with tempfile.TemporaryFile() as archive:
        with urllib.request.build_opener(ReleaseRedirect()).open(req, timeout=30) as resp:
            while chunk := resp.read(1024 * 1024):
                digest.update(chunk)
                archive.write(chunk)
        if digest.hexdigest() != expected_sha256:
            raise RuntimeError(f"SHA-256 mismatch for {url}")
        archive.seek(0)
        with tarfile.open(fileobj=archive, mode="r:gz") as tf:
            verify_manifest(tf, entry)


def unique_json_keys(pairs: list[tuple[str, object]]) -> dict:
    values = {}
    for key, value in pairs:
        if key in values:
            raise RuntimeError(f"Duplicate JSON key in registry entry: {key}")
        values[key] = value
    return values


def parse_shard(data: str) -> list[dict]:
    rows = [json.loads(line, object_pairs_hook=unique_json_keys)
            for line in data.splitlines() if line.strip()]
    for row in rows:
        if not isinstance(row, dict) or type(row.get("yanked", False)) is not bool:
            raise RuntimeError("A package entry must be an object with a boolean yanked flag")
    return rows


def load_base_entries(base_ref: str, rel: str) -> list[dict] | None:
    res = subprocess.run(
        ["git", "show", f"{base_ref}:{rel}"],
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        return None
    return parse_shard(res.stdout)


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
        if not actor or not token:
            raise RuntimeError("Package verification requires authenticated PR authorship")
        check_repo_permission(first_repo, actor, token)
    for ne in new_entries:
        if not VERSION_RE.fullmatch(ne["vers"]):
            raise RuntimeError(f"Invalid numeric release version: {ne['vers']}")
        dl_url, cksum = get_dist(ne, first_repo)
        if not skip_network:
            verify_tarball(dl_url, cksum, ne)

    return op


def main() -> None:
    base_branch = os.environ.get("GITHUB_BASE_REF", "main")
    base_ref = os.environ.get("BASE_SHA") or f"origin/{base_branch}"
    head_ref = os.environ.get("HEAD_SHA") or "HEAD"
    actor = os.environ.get("PR_AUTHOR", "")
    token = os.environ.get("GITHUB_TOKEN", "")
    skip_network = os.environ.get("ASMR_VERIFY_SKIP_NET", "") == "1"

    changed = subprocess.check_output(
        ["git", "diff", "--no-renames", "--name-only", f"{base_ref}...{head_ref}"], text=True
    ).splitlines()
    changed = [c.strip() for c in changed if c.strip()]
    if not changed:
        raise RuntimeError("No modified files in PR.")

    existing_pkgs = list_base_packages(base_ref)
    for rel in changed:
        if not is_valid_shard_path(rel):
            raise RuntimeError(f"Non-shard file modification forbidden in package PR: {rel}")
        file_entry = subprocess.check_output(["git", "ls-tree", head_ref, "--", rel], text=True)
        if not file_entry.startswith("100644 blob "):
            raise RuntimeError(f"Expected a regular package entry at {rel}")
        head_entries = load_base_entries(head_ref, rel)
        base_entries = load_base_entries(base_ref, rel)
        op = verify_file(rel, base_entries, head_entries, existing_pkgs, actor, token, skip_network)
        name = head_entries[0]["name"]
        existing_pkgs[canonical_name(name)] = name
        print(f"Verified [{op}] {rel} ({len(head_entries)} version(s))")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"Verification failed: {exc}", file=sys.stderr)
        sys.exit(1)
