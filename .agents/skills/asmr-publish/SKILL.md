---
name: asmr-publish
description: Package, verify, release, and index a package (`lib` or `bin`) into the zero-server `asmrsh/asmr-index` registry.
---

# `asmr-publish` — Publish a Package to `asmr-index`

## Pre-flight Checklist

1. Run `asff check` and `asff format --check` — must pass with **0 errors**.
2. Verify `asmr.toml` has accurate `name`, `version`, `kind` (`"lib"` or `"bin"`), `symbol_prefix` (for libs), and `repository`.
3. For `kind = "bin"`, verify `asmr build` produces a working zero-libc static ELF binary.

## Publish function and macro artifacts

For a sparse-capable library release, generate assets with ASMR's
`scripts/publish-reuse.py` after syncing its build dependencies. Publish its
versioned object assets, verify their SHA-256, then register the resulting JSON
under `asmr-index/reuse/v1`. The ordinary package release still supplies the
full library. See ASMR's README for publisher arguments and declarations for
hidden requirements or explicit aliases.

## Release Steps

1. Commit and tag `v<version>` on `main` and push:
   ```sh
   git tag -f v0.1.0 && git push origin v0.1.0
   ```
2. Build deterministic tarball (excluding `.git`, `.asmr`, `target`) and compute SHA-256:
   ```sh
   tar -czf /tmp/<name>-<version>.tar.gz --exclude=.git --exclude=.asmr --exclude=target .
   sha256sum /tmp/<name>-<version>.tar.gz
   ```
3. Create GitHub Release with `gh release create v<version> /tmp/<name>-<version>.tar.gz` (plus `<name>-linux-x86_64` for `kind = "bin"`).
4. Append the NDJSON line to `asmrsh/asmr-index` at its crates.io shard path:
   - 1 char: `1/<name>`
   - 2 chars: `2/<name>`
   - 3 chars: `3/<first>/<name>`
   - 4+ chars: `<name[0:2]>/<name[2:4]>/<name>`
5. Run `python3 scripts/build_search_index.py` in `asmr-index`, commit, and push (or open a PR).
