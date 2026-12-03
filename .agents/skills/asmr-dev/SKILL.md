---
name: asmr-dev
description: Develop and verify zero-libc x86_64 GNU assembly in ASMR. Covers token-saving GAS macros, COMDAT libraries, the SysV ABI, and asff checks.
---

# `asmr-dev` — Safe x86_64 Assembly Development in `asmr`

## Core Tooling Commands

```sh
asmr sync                 # Restore deps strictly from asmr.lock (SHA-256 verified, hardlinked into .asmr/)
asmr upgrade [lib]        # Upgrade all (or one) dep within asmr.toml SemVer Caret ranges & update asmr.lock
asmr build [--release]    # Incremental zero-config build -> build/<name> or build/lib<name>.a (runs asff check src/)
asmr build --no-check     # Build while skipping pre-build `asff check src/`
asmr run [args...]        # Build and execute the current binary package (build/<name>)
asmr add <lib>[@ver]      # Add or update a library SemVer constraint in asmr.toml and sync (rejects kind="bin")
asmr api [dir...] > api.inc # Generate .inc interface header with register contracts (in / clobber / ret)
asmr dup [--min N]        # Scan assembly files for duplicate instruction blocks
asmr x <bin> [args...]    # Ephemerally execute a binary package (alias: asmrx)
asmr install <bin>        # Install a binary package to ~/.local/bin
asff check                # Run static safety verifier (S001-S012, A001, I001, N001, ...)
asff format               # Format assembly files to canonical 4-space style
```

## Directory & SemVer Conventions (v0.4.0+)

- **Fixed layout**: `src/*.s` (auto-discovered), `include/` (project headers), `.asmr/include/` & `.asmr/lib/` (`asmr sync`), `build/obj/*.o`, `build/<name>` (`kind="bin"`), `build/lib<name>.a` (`kind="lib"`).
- **Fixed include search path**: `as -I include -I .asmr/include` — always `.include "linux/syscall.inc"`.
- **Incremental build**: rebuilds `src/<f>.s` only if `build/obj/<f>.o` is missing or `max(src_mtime, max_inc_mtime) > obj_mtime` (where `max_inc_mtime` covers `include/`, `.asmr/include/`, and `api.inc`).
- **Flat single-version SemVer**: Caret ranges (`^0.1` = `[0.1.0, 0.2.0)`, `^1.2` = `[1.2.0, 2.0.0)`). Empty range intersection fails hard — never link two versions of the same library into a flat symbol table.
- **API contracts**: Keep `api.inc` fresh via `asmr api > api.inc` so agents can read register contracts without reading full implementations.

## Reuse a single function or macro

Before writing a new routine with a known interface, query its exact export name
with `asmr reuse find <symbol>`. Use `asmr reuse plan <package>::<symbol>` to
see the dependency closure and download size, then `asmr reuse add` to install
the chosen export. Use normal GAS calls and the reported macro include path
`asmr-reuse/<package>/<macro>.inc`. Commit `asmr.reuse.lock` and restore it
with `asmr sync`. Use `asmr reuse scan --staged` for verified GAS templates.
This workflow uses ASMR 0.10 or later.

## Prefer GNU as macros for repetition

- Reuse the registry package [`gas-macros`](https://github.com/asmrsh/gas-macros) before defining another shared macro.
  - `gas-macros/elf.inc` provides `.gas_comdat symbol` and `.gas_rodata_comdat symbol`. Keep `.globl` and the entry label visible for source tools.
  - `gas-macros/equ.inc` provides `gas_equ PREFIX_, "NAME, value", ...` and `gas_enum PREFIX_, first, NAME, ...`. Keep ABI values explicit when grouping obscures them.
  - `gas-macros/nop.inc` provides `gas_nop5` and `gas_nop8` for exact 5- and 8-byte padding.
- Check existing package APIs too. `linux/syscall.inc` has `linux_syscall0` through `linux_syscall3`, `std/syscall.inc` has `std_write` and `std_exit`, and `clasm/args.inc` has `clasm_parse_argc_argv`.
- Extract repeated setup, dispatch and declarations into named GAS `.macro` definitions. Use `.irp` for short lists of identical expansions. Keep ordinary instructions, distinct control flow and register effects readable at the call site. Use GAS syntax directly.
- Count tokens before and after with the agent's tokenizer. Include imports, calls and the shared macro definitions once in the measured context. Keep the extraction if it saves tokens and a reader can infer its purpose from the name and arguments.
- For a mechanical rewrite, assemble both versions and compare code, data, relocations and public symbols. Run `asff check`, `asff format --check` and the project's build/tests. When changing a public header, compare its generated API as well.

## Non-Negotiable Safety Rules (Verified by `asff`)

1. **Balanced stack & callee-saved registers (`S001`, `S002`, `S003`)**:
   - Every `pushq` / `subq $N, %rsp` must be balanced before `ret` on ALL control-flow paths.
   - Save and restore `%rbx`, `%rbp`, `%r12`, `%r13`, `%r14`, `%r15` in strict LIFO order.
   - Never clobber callee-saved subregisters (`%ebx`, `%bl`, `%r12d`, `%r15b`, etc.) without saving the full 64-bit register.
2. **Never `ret` from `_start` (`S004`)**:
   - `_start` has no return address on the stack; always terminate with `LINUX_EXIT` (`60`) or `LINUX_EXIT_GROUP` (`231`).
3. **`syscall` clobbers `%rcx` and `%r11` (`S005`)**:
   - Never read `%rcx` or `%r11` after `syscall` without reloading them first (including implicit `%rcx` reads in `rep`/`loop`).
4. **Immediate `$` prefix (`S006`)**:
   - Always write `$0`, `$1`, `$LINUX_WRITE` — bare `movq 1, %rax` dereferences memory address `0x1` and segfaults.
5. **Prepare `%rdx` before `div`/`idiv` (`S007`)**:
   - Always `xorq %rdx, %rdx` (unsigned) or `cqto` (signed) before `divq`/`idivq`.
6. **W^X & Privileged Instructions (`S008`, `S009`)**:
   - Never create writable+executable sections (`"awx"`). Never emit `int $0x80`, `hlt`, `cli`, `sti`.
7. **No implicit function fallthrough (`S010`)**:
   - End every function cleanly with `ret`, `jmp`, or `syscall` exit.
8. **Assembler verification (`A001`)**:
   - All `.s` and `.inc` files must assemble cleanly with `as --fatal-warnings -I .asmr/include -o /dev/null`.

## Inline Escape Hatch

Only when a deliberate low-level construct triggers a false positive, annotate that single line with `# asff: allow` and explain why.

## Instant Project Orientation (`asmr tree`)
Before reading source files in an `asmr` project, run:
- `asmr tree` — view package metadata, locked dependencies, `.include` paths, and every local `src/*.s` function's live register contract (`in / clobber / ret`).
- `asmr tree --api` — expand every dependency's exported functions & register contracts too (works for both header-only `.inc` libs and compiled `.a` static libs).
- `asmr tree --deps` — compact dependency tree only.
