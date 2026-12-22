# PortableFix in Rust (staged port, phase 1)

The Python app stays the product and the source of truth. This workspace
grows beside it until it can replace the Python engine (strangler route,
`research/fable-2026-12/RUST_REWRITE_PROPOSAL.md` section 4, row 3). Nothing
here is shipped: not in the zip, not in the installer, not in `release.yml`.

Phase 1 is pure: it loads and checks the catalog, verifies the signed
manifest, and builds the exact PowerShell a run would start - **it never
runs anything**. `clippy.toml` forbids `std::process::Command` and sockets,
and CI fails on any use (`cargo clippy -D warnings`). No `unsafe` anywhere
(`unsafe_code = "forbid"`).

## Layout

| Crate | Mirrors (Python) | What it does |
|---|---|---|
| `pfx-core` `value` | `yaml.safe_load` output | YAML -> a typed value tree, key order kept, duplicate keys refused |
| `pfx-core` `catalog`, `model` | `module_engine.py`, `models.py` | `Modules/*/actions.yaml`: every rule of `load_module` / `load_all_modules`, plus the S6 verified load |
| `pfx-core` `ops` | `ops.py` (generators) | `ops:` parsing and validation, generated command / preview / check |
| `pfx-core` `plan` | `executor.build_execution_plan`, `action_service.prepare_plan`, `check_plan`, item listing, plain undo step, `target_user.prelude`, `items.prelude`, `backup_acl` | the argv a run would start |
| `pfx-core` `ps_helpers` | `ps_helpers.py` | only the helpers a script calls, plus their dependencies |
| `pfx-core` `integrity` | `signing.py`, `sha256sums.py`, `integrity.py` | ed25519 manifest signature, SHA256SUMS, tree check, blocked modules |
| `pfx-core` `symptoms` | `symptoms.py` (`parse`, `check_catalog`) | `Modules/symptoms.yaml`; the complaint matcher is not ported yet |
| `pfx` | part of `cli.py` | `pfx catalog`, `pfx plan`, `pfx verify` |

`pfx-core/resources/ps_text.json` holds the constant PowerShell texts
(helpers, the backup-folder ACL step, the ops engine) generated from the
Python modules by `scripts/rust_oracle.py resources`. Both sides therefore
run the same bytes; CI regenerates the file and fails if it is stale.

## Use

```
pfx catalog [--root DIR] [--verified]          # JSON: modules, actions, symptoms, errors
pfx plan <action-id> [--mode run|dry-run|check|items|undo] [--user SID]
         [--profile PATH] [--admin-protection] [--item ID]... [--temp-protect PATH]
         [--state-dir DIR] [--run-id ID] [--root DIR] [--verified] [--script]
pfx verify [--root DIR]                        # signed Data/SHA256SUMS against the tree
```

`--root` is the PortableFix folder (default: current folder). `--verified`
loads only modules that match the signed manifest, parsed from the very
bytes that were hashed. `plan` prints JSON (`--script`: the script only);
the executable is shown as `<System32>\WindowsPowerShell\v1.0\powershell.exe`
because phase 2 resolves it with `GetSystemDirectoryW`, never `%PATH%`.

## Build and test

```
cd rust
cargo fmt --check
cargo clippy --locked --all-targets -- -D warnings
python ../scripts/rust_oracle.py oracle %TEMP%\oracle.json     # Windows
set PFX_ORACLE=%TEMP%\oracle.json
cargo test --locked -- --nocapture
```

Windows needs the MSVC linker (Visual Studio Build Tools). Without it, run
cargo from WSL against the same checkout and point `PFX_ORACLE` at the file
the Windows Python wrote. The differential test is skipped when
`PFX_ORACLE` is unset, except where `PFX_REQUIRE_ORACLE=1` (Windows CI).

**Differential test** (`pfx-core/tests/differential.rs`): the Python
oracle dumps the loaded catalog (all modules and actions, every field), the
symptom table, and the plan of every action in every mode that applies -
real run with and without a target user, DRY-RUN (preview or display),
state check, item listing, plain undo step - plus synthetic `ops:` lists,
`ps_str` and `helpers_for` edge cases. Rust builds the same from the same
inputs; every string must be identical. Python is the oracle: a mismatch
is a Rust bug unless the Python behaviour is clearly wrong.

## Dependencies

Direct dependencies of `pfx-core` (the `pfx` binary adds only `serde_json`):

| Crate | Why | Alternatives rejected |
|---|---|---|
| `serde`, `serde_json` | YAML into one typed value tree; JSON output and the oracle | - |
| `serde-saphyr` (feature `deserialize` only) | maintained, pure-safe-Rust YAML parser with serde support, duplicate-key detection and a parse budget | `serde_yaml` (archived), `serde_yaml_ng`/`serde_norway` (unsafe-libyaml, a C port) |
| `ed25519-dalek` 3 (no default features) | verifies the release signature (`verify_strict`); 3.x because 2.x pulls curve25519-dalek 4 (RUSTSEC-2026-0620) | ring/openssl (C, larger) |
| `sha2` | SHA-256 of manifest entries and module files | - |
| `base64` | the signature line and `ps_str`'s base64 form | hand-written decoder in a security path |

About 45 crates end up in the binary's graph (`cargo tree -e normal`),
mostly the RustCrypto and serde families. `deny.toml` (cargo-deny in CI)
allows only MIT / Apache-2.0 / BSD-3-Clause / Unicode-3.0, fails on any
RUSTSEC advisory, and bans tokio, reqwest, hyper, OpenSSL and `serde_yaml`.
`Cargo.lock` is committed and every CI cargo call uses `--locked`.

## Deviations from Python

Stricter on purpose - each fails loudly where Python would accept, so the
two can never silently disagree on a catalog that loads in both:

- **YAML booleans are YAML 1.2** (`true`/`false` only). PyYAML also reads
  `yes`/`no`/`on`/`off` as booleans; serde-saphyr's 1.1 mode would also read
  `y`/`n`, which PyYAML keeps as text (so `exclude_from_select_all: y` would
  flip). Legacy octal `0755` is read like PyYAML. Sexagesimal (`1:30`),
  timestamps and `0o17` are text in Rust; none occurs in the catalog.
- **Duplicate YAML keys** are an error (PyYAML keeps the last one).
- **Unknown keys** in an action or at a module's top level are an error.
- `description_*` must be text; `exclude_from_select_all` must be a bool
  (Python treats anything but `true` as false).
- **Patterns end at the end** of the text: Python's `$` also matches before
  a trailing newline, so `ops` registry paths, value names, service and task
  names, item ids and the target-user SID accept `"...\n"` there; `\d` in the
  SID pattern accepts any Unicode digit. Rust accepts ASCII digits only and
  no trailing newline. (Reported, not fixed, in the PR.)
- The signature's base64 must be canonical (Python accepts non-zero
  trailing bits); `verify_strict` rejects small-order keys and
  non-canonical signatures.
- A plan whose script exceeds **30,000 UTF-16 units** is refused (Python
  has no guard; CreateProcess caps the whole command line at 32,767). The
  longest real plan today is about 18,500.
- Items and ops state file names: Python adds `-2`, `-3`... when the file
  exists; phase 1 writes no files, so it always shows the first name.
- `helpers_for` matches names case-insensitively like Python's `re`
  (including the dotless-i and long-s pairs); `\w` is approximated by
  `char::is_alphanumeric`. A miss only makes a command fail with "not
  recognized", it never adds code.

## Threat notes

**Integrity verification** (`integrity.rs`, `catalog.rs`)

- The release keys are compiled in; nothing is read from disk or the
  environment that could replace them.
- Only the signed body is used: anything after the signature line,
  including appended manifest lines, invalidates or is ignored, never trusted.
- Fail closed: a missing, unreadable, non-UTF-8 or unsigned manifest is one
  finding (`Data/SHA256SUMS`) and, for `--verified` loads, blocks every
  built-in module. A change outside one module folder (Vendor/,
  `Modules/symptoms.yaml`) blocks all of them. UserModules/ is never trusted
  in a verified load.
- S6 G4 (time of check / time of use): a verified load reads each
  `actions.yaml` once, hashes those bytes and parses the same bytes.
- The tree walk never follows a symlink or junction and reports each one.
- Residual: the tree check itself hashes by path (like Python); only the
  verified load closes the re-read window. The exe itself (S6 G1) needs
  Authenticode, as before.

**Command assembly** (`plan.rs`, `ops.rs`)

- Catalog text is trusted (it comes from a verified load in the hardened
  path). Everything else reaches PowerShell as a literal from `ps_str`:
  `'...'` with `''` doubling, or base64 for control characters and the
  typographic quotes PowerShell treats like `'` (`C:\Users\D'Arcy` with U+2019).
- The SID is inserted unquoted only after `is_valid_sid`; item ids pass
  `check_ids` and are read by the script from a file, never pasted.
- `ops:` paths and names are limited to `[A-Za-z0-9 _.{}()-]` segments, no
  wildcard, quote, `$` or backtick; values are typed literals.
- Prelude order is fixed and tested: backup-folder ACL step (only for
  commands touching `%ProgramData%\PortableFix`, never for read-only plans),
  items, target user, temp protection, ops state, variables, helpers.
- DRY-RUN without a preview builds no argv at all.

## Next (phase 2, per the proposal)

1. Executor: run a plan (`PlanRun`: UTF-8/UTF-16LE pipe decoding, `\r`
   progress, PFJSON, watchdog, cleanup command, Job Object kill-tree), the
   state check before and after, undo steps for `ops:` (state file v1/v2)
   and per-item actions; differential output-decoding fixtures; live
   differential on SAFE actions only.
2. Updater pieces that are safe to share (verification only; the swap stays
   PowerShell, per the proposal).
3. Elevated broker (`pfx --broker`): named pipe with a caller-only DACL,
   accepts only (module, action) ids from its own verified catalog, consent
   shown by the broker for anything above SAFE - after a written protocol
   review against S6.
