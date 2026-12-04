# `asmr-index`

[![GitHub Pages](https://img.shields.io/badge/registry-live-10b981?style=flat-square)](https://asmrsh.github.io/asmr-index)
[![Zero Server](https://img.shields.io/badge/server%20cost-%240%2Fmo-7c3aed?style=flat-square)](https://github.com/asmrsh/asmr)

Official **Sparse Index** for **[asmr](https://github.com/asmrsh/asmr)** — hosted on GitHub Pages with automated PR verification & auto-merge via GitHub Actions.

## Layout

```text
asmr-index/
├── config.json          # Registry metadata
├── search.json          # Auto-generated static search index
├── index.html           # Zero-backend Web Explorer
├── as/mr/asmr-std       # Sharded NDJSON (1 line per version)
└── .github/workflows/
    ├── verify-and-merge.yml
    └── pages.yml
```

## Publishing a Package

```bash
asmr publish
```

The `asmr` CLI validates namespace prefixes, creates a deterministic `.tar.gz`, publishes a GitHub Release, and opens a PR here. The base branch's verifier checks the author's repository permissions, the release URL and SHA-256, and the package name, version, kind and dependencies declared in the archive. The workflow asks GitHub to squash-merge the verified commit SHA.

Registry operators can configure `PACKAGE_METADATA_TOKEN` with read access to repository metadata when the workflow token cannot verify a publisher's permissions.

## Documentation

[Project documentation](https://asmrsh.github.io/asmr-index/docs/) is generated from this repository.

### Sparse export index

The deployment generates `reuse/v1/search/` for discovery by symbol prefix or
underscore-separated word. Each request returns at most 32 names and versions,
with available API kinds and short contracts projected from the latest active
records. The page can be used without requesting per-export metadata.
Macro results can include both the invocation signature and a declared
register contract. When available, a result's `cost` pair gives its own
artifact transfer bytes and direct dependency count, in that order.
Each page fits within 32 KiB and may contain fewer results
when their API fields are large. Follow `next_page` to read the remaining results.
`reuse/v1/symbols/` holds exact-name queries, sharded by the first two hex
characters of the symbol name's SHA-256. Each matching package and version
points to a content-addressed JSON record under `reuse/v1/packages/`.
The deployment also generates
`reuse/v1/artifacts/<first-two-hex>/<sha256>/<page>.json`. Each page lists up to
32 exports whose primary sparse artifact has that exact decoded SHA-256.
Shared support objects do not create a match for every export that uses them.
Fingerprint pages include available short API contracts for each matched
version, so a client can check the interface without another metadata request.
API search, version pins, artifact and fingerprint indexes with up to 4,096 distinct query digests publish a
`presence-v1.bin` Bloom filter with a SHA-256 checksum and a 256-byte to 8-KiB
bitmap. For larger indexes, that file gives the hash-prefix width of the
filters under `presence-shards-v1/`. Batch clients only fetch shards with
enough requested hashes to avoid individual misses. A saturated shard is
omitted, and clients query its hashes directly. Exact result pages still
provide the matches. Pins include both exact versions and the latest published
version of each export.

Packages that publish a `code_sha256` fingerprint also appear under
`reuse/v1/code/<first-two-hex>/<sha256>/<page>.json`. This index matches the raw
code-section bytes of standalone x86-64 functions, ignoring their symbol names.
An independent function section can also be indexed from a shared object.
Its search record lives at `reuse/v1/code-records/<package>/<version>/<symbol>/<record>.json`
and binds the section fingerprint to the existing object digest.
Macro fingerprints use `reuse/v1/macros/<first-two-hex>/<sha256>/<page>.json`
and match GAS parameters and body text independently of the exported name.
The `macro_params_sha256` field feeds `reuse/v1/macro-params/<first-two-hex>/<sha256>/<page>.json`
for positional GAS macro matching. Parameter order and declaration modifiers
are part of this fingerprint.
Withdrawn versions are omitted from the deployed package and symbol shards,
qualified lookups and search pages. Git retains the release history for review
and unyanking. Existing lockfiles continue to restore their hashed artifacts
while those assets remain available.

These records list linkable ELF objects or GAS macro includes and their direct
requirements. Implementation bytes are served from versioned release assets.
Use ASMR's `reuse plan` command to preview the closure and download size.
