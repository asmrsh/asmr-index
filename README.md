# `asmr-index`

<!-- readmeter:views -->
![README](https://github.com/LIghtJUNction/gh-readmeter/releases/download/portfolio-readmeters/repo-1479769197.gif)![README views (estimated)](https://img.shields.io/github/downloads/LIghtJUNction/gh-readmeter/portfolio-readmeters/repo-1479769197.gif.svg?label=README+%E6%9F%A5%E7%9C%8B%E6%AC%A1%E6%95%B0%EF%BC%88%E4%BC%B0%E7%AE%97%EF%BC%89&style=flat-square&labelColor=24292f&color=087f70&displayAssetName=false)
<!-- /readmeter:views -->

[![GitHub Pages](https://img.shields.io/badge/registry-live-10b981?style=flat-square)](https://asmrsh.github.io/asmr-index)
[![Zero Server](https://img.shields.io/badge/server%20cost-%240%2Fmo-7c3aed?style=flat-square)](https://github.com/asmrsh/asmr)

Official **Sparse Index** for **[asmr](https://github.com/asmrsh/asmr)** native assembly and WebAssembly text (WAT) packages. GitHub Pages serves the index; GitHub Actions verifies package PRs and merges accepted changes.

## Layout

```text
asmr-index/
├── config.json          # Registry metadata
├── search.json          # Auto-generated static search index
├── index.html           # Zero-backend Web Explorer
├── 3/s/std              # Sharded NDJSON (1 line per version)
└── .github/workflows/
    ├── verify-and-merge.yml
    └── pages.yml
```

## Publishing a Package

Run `asmr package` in the package's source directory to build it and prepare a
deterministic archive plus one sparse-index JSON record. This command requires
Python 3.11+ and prepares local artifacts. Release upload and registry
submission are separate steps.

For a WAT library named `wat-add` at version `0.1.0`:

```sh
asmr package --target wasm32-unknown-unknown
# dist/wat-add-0.1.0.tar.gz
# dist/wat-add-0.1.0.json
```

Create the matching `v0.1.0` tag and GitHub release in the repository named by
`[package].repository`, then upload the archive unchanged. Replace the owner
below with your repository owner:

```sh
gh release upload v0.1.0 dist/wat-add-0.1.0.tar.gz --repo your-github-owner/wat-add
```

Append the JSON line from `dist/wat-add-0.1.0.json` to `wa/t-/wat-add` in your
existing registry checkout and submit that shard change. Preserve existing
versions and checksums; a newly published version is appended once.

The base branch's verifier checks the publisher's repository permissions,
release URL, SHA-256 and the archived manifest's name, version, kind and
dependencies. WAT releases additionally require matching normalized target
metadata and the declared regular `.wat` source entry. A PR preview is informational: the PR can change its workflow.
An authorized maintainer runs **Verify package submission** on `main`, selecting
the PR number. Only a successful `workflow_dispatch` run on the current reviewed
`main` counts; inspect its listed base, head and synthetic merge SHA. Review the
shard-only diff and match both current SHAs before a separately approved normal
merge using the expected head SHA. If either SHA changes, verify and review
again. An ownership API refusal is a failed verification, not an exception.
The verifier never merges or dispatches Pages; a normal merge by a maintainer
triggers the existing Pages workflow.

### WAT source packages

WAT uses the existing package schema. Set `assembler = ["wat"]` in the
`target` object; the two WAT-only combinations are:

| Build target | `arch` | `os` | `abi` |
| --- | --- | --- | --- |
| `wasm32-unknown-unknown` | `["wasm32"]` | `["none"]` | `["none"]` |
| `wasm32-wasip1` | `["wasm32"]` | `["wasi"]` | `["wasip1"]` |

The source manifest supplies all four target fields under `[target]` or as
legacy fields under `[package]`; `[target]` takes precedence and scalar values
are normalized to arrays. It must also supply an explicit relative
`package.entry` ending in `.wat`. The archive contains that complete source
module, not a required precompiled `.wasm` or native static library.

Placing a library entry at `include/<package>/module.wat` makes it available
after `asmr add <package>` and `asmr sync` at
`.asmr/include/<package>/module.wat`. A consumer can select that file as its
entry and build a module for its host. ASMR does not combine independent WAT
modules or translate one native architecture's assembly into another.

`search.json` retains WAT target metadata, and the web explorer provides a
`wat` filter plus architecture, ABI and OS search. This is package-level
source distribution. The existing sparse function/macro indexes described
below continue to describe native ELF objects and GAS includes.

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
