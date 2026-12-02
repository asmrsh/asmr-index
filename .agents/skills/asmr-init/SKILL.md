---
name: asmr-init
description: Initialize a new x86_64 assembly project (bin or lib) using `asmr`, complete with `asmr.toml`, foundational dependencies (`linux`, `mem`, `std`), `.github/workflows/ci.yml` (`asmrsh/setup-asmr@v1`), and the `.agents` git submodule. Use when creating a new `asmr` project or bootstrapping an assembly repo.
---

# `asmr-init` — Initialize an `asmr` Assembly Project

## Quick Start (CLI)

Run `asmr init <name>` to scaffold a complete project automatically:

```sh
asmr init my-app
cd my-app
asmr sync
asmr build
asff check && asff format --check
```

`asmr init` automatically creates:
- `asmr.toml` — package manifest (`kind = "bin"`, `arch = ["x86_64"]`, `assembler = "gas"`)
- `src/main.s` — zero-libc `_start` entrypoint
- `.gitignore` — ignores `.asmr/`, `build/`, and `target/`
- `.github/workflows/ci.yml` — automated CI using `asmrsh/setup-asmr@v1`
- `.agents/` — git submodule pointing to `https://github.com/asmrsh/.agents.git`

Commit `asmr.lock` and `api.inc` (generated with `asmr api > api.inc`) to Git for reproducible builds and concise agent context.

## Creating a Library (`kind = "lib"`)

For a reusable header-only COMDAT library:

1. Set `kind = "lib"` and `symbol_prefix = "<pkg_name>_"` in `asmr.toml`.
2. Put public headers under `include/<pkg-name>/*.inc`.
3. Wrap every `.inc` file in `.ifndef` / `.equ` / `.endif` include guards (enforced by `asff I001`).
4. Place every exported function in its own COMDAT section:
   ```gas
   .section .text.my_pkg_fn,"axG",@progbits,my_pkg_fn,comdat
   .globl my_pkg_fn
   my_pkg_fn:
       ret
   ```
5. Prefix every `.globl` symbol with `symbol_prefix` (enforced by `asff N001`).

## Standard CI Workflow (`.github/workflows/ci.yml`)

```yaml
name: CI

on:
  push:
    branches: [main]
  pull_request:

jobs:
  ci:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with:
          submodules: recursive
      - uses: asmrsh/setup-asmr@v1
        with:
          sync: true
      - name: Build
        run: asmr build
      - name: Safety & Style Check
        run: |
          asff check
          asff format --check
```

For `kind = "lib"` repositories (no `src/main.s`), omit the `asmr build` step and run `asff check && asff format --check`.

## Foundational Dependencies

| Crate | Purpose |
| --- | --- |
| `linux` | Zero-dep Linux x86_64 syscall numbers, `O_*`/`PROT_*`/`MAP_*` flags, `errno` |
| `mem` | Zero-dep freestanding `strlen`, `memcpy`, `memset`, `memcmp`, `streq`, `u64_to_dec` |
| `std` | High-level file I/O, hardlinks, process spawn (`fork`/`execve`/`wait4`), FNV-1a, hex |
| `clasm` | Zero-libc CLI argument parser framework |
| `sha256` | Pure x86_64 FIPS 180-4 SHA-256 |
| `toml` | Pure x86_64 `asmr.toml` parser |
| `json` | Pure x86_64 NDJSON shard parser |
