# PortableFix in Rust (staged port, phases 1, 2a and 2b)

The Python app stays the product and the source of truth. This workspace
grows beside it until it can replace the Python engine (strangler route,
`research/fable-2026-12/RUST_REWRITE_PROPOSAL.md` section 4, row 3). `release.yml` builds `pfx.exe` with
`cargo auditable` and ships it as `App\pfx.exe` (rewrite plan P2.3). The
window runs its actions through it unless `"rust_engine": false` is in
`Data/settings.json` (P2.2, on by default since P2.5; see "The window as the parent").

Phase 1 is pure: it loads and checks the catalog, verifies the signed
manifest, and builds the exact PowerShell a run would start.

Phase 2a adds the **executor** (`executor.PlanRun`), undo (`ops:` state
files, per-item records, undo.ps1), the audit log and redaction, and the
commands `pfx run`, `pfx check`, `pfx undo`. Limits:
`pfx run --apply` refuses anything above SAFE; `pfx undo` only shows
undo.ps1. Only `pfx-core/src/exec.rs` may start a process, through the one
`CreateProcessW` call in `win.rs` (`clippy.toml` forbids
`std::process::Command` everywhere else, CI runs `cargo clippy -D warnings`);
nothing opens a socket. `unsafe` is denied workspace-wide and allowed only in
`pfx-core/src/win.rs` (each block with its invariant).

Phase 2b adds the **updater's verification** (`update.rs`, `pfx
update-verify`: release JSON, signed `.sha256`, zip hash, an extracted
package; no network, no download, no swap), **target-user detection**
(`target.rs`), the **%TEMP% self-protection** (`temp.rs`, so `user_temp` /
`system_temp` may `--apply`), the **verified scanners.ps1 copy** for
`--verified`, a child that starts **inside** its Job Object, and a
**Ctrl+C** handler.

**Elevated runs** (rewrite plan P1.3): an elevated process runs plans, but
only from a verified catalog; an action above SAFE needs the risk accepted in
the plan, in any process. No broker (owner decision D4; its design stays in
`docs/superpowers/specs/2027-01-rust-elevated-broker-protocol.md`). See
"Threat notes", "Execution".

**Hardening** after the security review
(`research/fable-2026-12/REVIEW_RUST_PHASE1_2A.md`, items M1-M7, L1, L2,
L12): the catalog is verified by default and rooted at pfx.exe's folder; a
release build starts nothing from an unverified catalog; the elevation and
SAFE-only gates sit in `exec::run`; a dead pfx takes its child tree with it
and a real run is on record before it starts; child output is bounded; the
child gets a sanitized environment and no inherited handles; `pfx undo`
refuses a file PortableFix did not write; `pfx verify` is never vacuously
ok; cargo-deny bans networking/process crates, windows-sys features and new
build scripts. See "Threat notes" and "Deviations".

## Layout

| Crate | Mirrors (Python) | What it does |
|---|---|---|
| `pfx-core` `value` | `yaml.safe_load` output | YAML -> a typed value tree, key order kept, duplicate keys refused |
| `pfx-core` `catalog`, `model` | `module_engine.py`, `models.py` | `Modules/*/actions.yaml`: every rule of `load_module` / `load_all_modules`, plus the S6 verified load |
| `pfx-core` `ops` | `ops.py` (generators) | `ops:` parsing and validation, generated command / preview / check |
| `pfx-core` `plan` | `executor.build_execution_plan`, `action_service.prepare_plan`, `check_plan`, item listing, plain undo step, `target_user.prelude`, `items.prelude`, `backup_acl` | the argv a run would start |
| `pfx-core` `ps_helpers` | `ps_helpers.py` | only the helpers a script calls, plus their dependencies |
| `pfx-core` `integrity` | `signing.py`, `sha256sums.py`, `integrity.py` | ed25519 manifest signature, SHA256SUMS, tree check, blocked modules |
| `pfx-core` `symptoms`, `fold_table` | `symptoms.py` | `Modules/symptoms.yaml` and the complaint matcher (`suggest`, `plan`) |
| `pfx-core` `exec` | `executor.PlanRun`, `ProcessCanceller`, `paths.powershell_executable`, `run_bounded`, `kill_process_tree` | runs a plan: pipe, watchdog, Cancel, Job Object kill-tree, cleanup command, state check before/after |
| `pfx-core` `output` | `executor._iter_output_segments`, `_looks_utf16`, `parse_check_state`, `pfjson.py`, `disk_health.parse_verdicts` | UTF-8/UTF-16LE decoding, `\r` progress, PFJSON, findings, metrics, verdicts |
| `pfx-core` `undo` | `ops.undo_step`/`undo_script`, `items.undo_records`/`undo_step`, `action_service.undo_outcome`, `undo.py` | undo.ps1 steps, the file, and its SHA-256 recorded in `HKLM\SOFTWARE\PortableFix\UndoScripts` when it is written as administrator (`read_run_script`, `saved_steps_verified`, `run_command`) |
| `pfx-core` `audit`, `pyjson` | `audit_log.py`, Python's `json` | audit lines byte-identical to `json.dumps(asdict(entry))` |
| `pfx-core` `redaction` | `redaction.py` | masking for the client (`redact_text`, `redact_data`), this PC's host and account names |
| `pfx-core` `win` | ctypes calls in `paths.py`, `elevation.py`, `target_user.Win32Api`, `socket.gethostname` | GetSystemDirectoryW, GetSystemWindowsDirectoryW, token elevation, host name, Job Object, `CreateProcessW` with a handle list, Ctrl+C, WTS/LSA/registry calls of target-user detection, NetUserEnum |
| `pfx-core` `update`, `casefold` | `updater.check_for_update`, `download_update`'s checks, `update_swap._safe_parts`, `_extract_and_verify`'s entry loop, `_verify_layout`, `_verify_manifest`, `stage_update`'s tag rule, `version.py`; `str.casefold` | update verification (phase 2b) |
| `pfx-core` `target` | `target_user.resolve`, `pick_session`, `detect` | whose hive and profile (phase 2b) |
| `pfx-core` `temp` | `paths._compute_protected_child`, `action_service.temp_protection` | %TEMP% self-protection (phase 2b) |
| `pfx-app` `settings`, `branding` | `settings.py`, `branding.py` | `Data/settings.json`: the same values and the same saved bytes; the technician's logo and company |
| `pfx-app` `report::data` | `report.build_report_data`, `health.py`, `history.py`, `intake.py` | what report.json holds, from the audit log and the earlier reports |
| `pfx-app` `report::html` | the rest of `report.py` (without the Qt thread) | the page of a report, byte for byte, and the files of a run: the technician's and the masked copy for the client |
| `pfx-app` `json` | `json.loads`, `json.dumps(indent=2)` | also reads what a person may have typed: `NaN`, a lone surrogate, a huge integer |
| `pfx-app` `state` | `paths.resolve_writable_base_dir` | the state folder when the app's own is not writable. The state of 1.25 and older in `%TEMP%\PortableFix` is used where it is; only `paths.py` moves it |
| `pfx-app` `install_registry` | `install_registry.py` | the version shown in Apps & Features after an update |
| `pfx-app` `preflight` | `preflight.py`, `disk_health.py`, `panel_safety.py` | what blocks or warns before a real batch; programs that must not be uninstalled or are running |
| `pfx-app` `safety` | `restore_point.py`, `hive_backup.py` (without the Qt threads) | the restore-point command and its result, the 24-hour limit put back, `reg save` of the hives. The caller starts the process (`exec::run_bounded`) |
| `pfx-app` `snapshot`, `sysinfo` | `snapshot.py`, `sysinfo.get_static_info` | the before/after measurement of a batch and its comparison; Windows, processor, address, RAM speed, disk health |
| `pfx-app` `batch`, `batch_resume` | `cli._Run`, `cli.load_preset`; `batch_resume.py` | a preset run unattended: the gates, restore point, registry backup, undo.ps1, the stop at a restart; `Data/pending_batch.json` (no caller yet: `cli.py` never writes it either, only the window does) |
| `pfx-app` `handoff` | `handoff.py` (without the Qt thread), `report.redact_report_data` | the ZIP for the client: the files of one run, masked on request, and Windows' own reports. |
| `pfx-app` `visits` | `visits.py` | the visits log as CSV and HTML, byte for byte |
| `pfx-app` `retention` | `retention.py` | what the stick keeps about client PCs, listed and deleted |
| `pfx` `engine` | - | `pfx engine`: run, check, items, preview and cancel as JSON lines, for the program that started it |
| `pfx` | `cli.py`, the headless part of `main.py` | every switch of PortableFix.exe's command line (`query.rs`, `preset.rs`, `client_data.rs`); its own `pfx catalog`, `plan`, `run`, `check`, `undo`, `verify`, `update-verify` |

`pfx-core/resources/ps_text.json` holds the constant PowerShell texts
(helpers, the backup-folder ACL step, the ops engine) generated from the
Python modules by `scripts/rust_oracle.py resources`. Both sides therefore
run the same bytes.

The same command writes `pfx-app/resources/`, for the coming parts of `pfx-app`:

| File | From |
|---|---|
| `i18n.json` | `i18n.py`: `{"sk": {key: text}, "en": {key: text}}` |
| `report_head.html` | the constant `<head>` lines of the report before `<title>`; holds the CSP hash of `report.js` |
| `report.css`, `report.js` | `report.py` `_CSS`, `_JS` (the text between the tags, first and last line break included) |
| `update_swap.ps1` | `update_swap_script.py` `SWAP_SCRIPT` |

and `pfx/resources/cli_help.txt`, the text of `--help` (the first text of `cli.py`).

Never edit these files by hand. After a change to that text of `cli.py`, to `i18n.py`, `report.py`,
`update_swap_script.py`, `ps_helpers.py`, `backup_acl.py` or `ops.py`, or to
settle a merge conflict in them, run this and commit the result (no Qt
needed); CI runs it too and fails when a file is stale:

```
python scripts/rust_oracle.py resources
```

## Use

```
pfx catalog [--root DIR] [--unverified]        # JSON: modules, actions, symptoms, errors
pfx plan <action-id> [--mode run|dry-run|check|items|undo] [--user SID]
         [--profile PATH] [--admin-protection] [--item ID]... [--temp-protect PATH]
         [--state-dir DIR] [--run-id ID] [--root DIR] [--unverified] [--script]
pfx run <action-id> [--apply] [--user SID [--profile PATH] [--admin-protection]] [--item ID]...
        [--state-dir DIR] [--language sk|en] [--redact] [--root DIR] [--unverified]
pfx check <action-id> [--user SID ...] [--unverified]   # APPLIED / NOT_APPLIED / UNKNOWN
pfx undo <run-id> [--state-dir DIR]             # shows Backups/<run-id>/undo.ps1, its SHA-256 and whether that is the recorded one; never runs it
pfx engine [--user SID [--profile PATH] [--admin-protection]] [--state-dir DIR]
           [--language sk|en] [--root DIR] [--unverified]   # JSON lines, see "pfx engine"
pfx verify [--root DIR]                        # signed Data/SHA256SUMS against the tree
pfx update-verify <release.json> <zip.sha256> --current VER [--file ZIP] [--stage DIR]
pfx --preset <name|file.json> [--live] [--accept-risk MODERATE|DESTRUCTIVE] [--out DIR]
    [--job-client X] [--json] [--language sk|en] [--root DIR] [--unverified]
pfx --export-preset <name> <file.json> [--root DIR]
pfx --list-actions [--json] [--language sk|en] [--root DIR] [--unverified]
pfx --symptom "<text>" [--json] [--language sk|en] [--root DIR] [--unverified]
pfx --visits [--csv FILE] [--html FILE] [--since YYYY-MM-DD] [--out DIR] [--language sk|en] [--root DIR]
pfx --purge-client-data [--older-than DAYS] [--pc NAME] [--yes] [--out DIR] [--root DIR]
pfx --help                                     # PortableFix.exe's help; `pfx help`: this list
```

A command line that starts with an option and holds a switch of PortableFix.exe is
read as `cli.py` reads it: the same options (also shortened: `--lang`), the same
order of the checks, the same refusals. With `--json` a refusal is an object too.
Exit codes: 0 OK, 1 failed or refused, 2 something skipped or found, 3 Windows
older than 10, 4 a restart is pending, 5 running from %TEMP%.

`--preset` is `cli.py`'s headless batch: a DRY-RUN unless `--live`, the same
refusals (above `--accept-risk`, a pre-flight blocker, an action that restarts
Windows), lines, audit entries, undo.ps1, report (with the masked copy when
"Redact for the client" is on) and exit codes. It holds the window's mutex while
it runs.

`--list-actions` and `--symptom` are `cli.py`'s: same lines, same JSON bytes
(`--json`), same exit codes. They run nothing, so they answer
while the PortableFix window is open and in an elevated process, and are
refused only while an update is being installed.

`--visits` and `--purge-client-data` are `cli.py`'s too, on the Reports, Logs
and Backups of `--out` (default: `--root`). The purge lists; it deletes only
with `--yes`, never while a PortableFix window is open, and holds the window's
mutex so that none opens meanwhile. **It deletes client data for good**: try it
on a copy of a state folder. Like Python it also covers `PortableFix_Backups`
and `PortableFix_ReinstallPrep` at the root of the drive `--root` is on,
whatever `--out` says.

`update-verify` takes what the updater downloads, already on disk:
`<release.json>` is the GitHub "latest release" response (the release
manifest: tag, assets, URLs), `<zip.sha256>` the signed
`PortableFix-Portable.zip.sha256` (the ed25519 signature is its last line,
`signing.py`; there is no separate .sig file), `--file` the zip, `--stage`
an extracted package (the folder holding `App\`). The checks run in Python's
order with Python's messages: newer than `--current` (the tag is not
signed), the asset names and the https + host allow-list, the signature
with the compiled-in key, the 64-digit hash, the zip's hash (streamed),
then layout, the signed SHA256SUMS (read once: signature, version, hashes
from the same bytes), downgrade refusal, every file's hash, no unlisted
file under App/Modules/Vendor, and the tag against the signed version.
Inputs are capped (release JSON 8 MiB, .sha256 64 KiB, SHA256SUMS 16 MiB;
Python has no cap). JSON out, exit 0 only when everything passed.

`pfx run` follows `cli._Run.run_action` for one action: DRY-RUN by default
(the action's `preview_command` runs, if it has one; otherwise nothing does),
the state check before and after a real run, the audit entry in
`<state>/Logs/<run_id>.jsonl` for every run, and undo.ps1 in
`<state>/Backups/<run_id>/` after a real one. `--state-dir` defaults to
`--root` (Python's state dir is the app folder; its %TEMP% fallback is not
ported). Exit codes: 0 OK, 1 failed or refused, 2 skipped or a finding above
"ok". An elevated process is refused `--unverified` for every command that
starts PowerShell (run, DRY-RUN, check). `--apply` refusals: risk above SAFE and `restarts_pc`.
Every run (DRY-RUN too) computes the %TEMP% self-protection like
`cli._Run.run_action` and refuses when the app folder is the temp root or
that root is a junction. The target user is `--user` when given, else
detected like `target_user.detect()` (audit: name, SID, status). Ctrl+C
cancels the run (tree killed, cleanup command, audit entry written).

`--root` is the PortableFix folder. Default: the folder of pfx.exe, or, when
that folder is called `App`, the one above it, as for `App\PortableFix.exe`
(links in the path of pfx.exe are resolved first, as in Python). Never the
current folder; made absolute before it reaches a script. The catalog is
**verified** by default: only modules that match the signed manifest load,
parsed from the very bytes that were hashed (`--verified` is still accepted).
`--unverified` loads every module, UserModules/ too, for development from a
checkout (which has no signed manifest); a **release build then refuses
`run` and `check`** (a DRY-RUN preview is code too) and only `catalog` and
`plan` print. A debug build (`cargo build -p pfx`) may run `--unverified`;
CI uses it for the end-to-end steps. `plan` prints JSON (`--script`: the
script only); the executable is shown as
`<System32>\WindowsPowerShell\v1.0\powershell.exe` because `exec` resolves
it with `GetSystemDirectoryW`, never `%PATH%`, and runs nothing when that
file is missing (exit -4).

## pfx engine

One long-lived child that runs actions for the program that started it (plan
P2.1; the window uses it, P2.2). Requests are JSON lines on its
standard input, replies are JSON lines on its standard output. There is no
pipe name and no pairing: only the parent holds the two ends. The message
shapes are those of section 5 of the broker document, without `catalog`,
`undo`, `bye` and the consent window, and with `accept_risk`, `restore_point` and `hive_backup`.

**Start.** `--root`, `--state-dir`, `--language` (default `en`) and `--user` mean what they
mean for `pfx run` and hold for every request. The catalog is loaded and
verified once. The first line is

```
{"type": "hello", "seq": null, "protocol": 1, "version": "1.26.0", "errors": []}
```

`errors` names the modules that did not load. It does not start while an
update is being installed. Without that line (exit code 1
or 2, the reason on stderr) nothing was started: the caller uses its own engine.
A caller that knows another `protocol` must not go on.

**Requests**, one object per line, at most 1 MiB, UTF-8:

| `type` | Fields | Does |
|---|---|---|
| `check` | `action` | the action's state check |
| `items` | `action` | the action's item listing |
| `preview` | `action`, `items`? | `pfx run`: the DRY-RUN |
| `run` | `action`, `items`?, `language`? (`sk`, `en`: of the "not reversible" line), `accept_risk`? (`MODERATE`, `DESTRUCTIVE`), `restore_point`?, `hive_backup`? (each `done`, `declined`, `declined_confirmed`) | `pfx run --apply` |
| `cancel` | `run_id` | ends the run in progress: the whole process tree, then the cleanup command; a second one ends the cleanup too |

Each has a `seq`, a whole number higher than in every accepted request before.
An unknown, missing or repeated field or a wrong type refuses the request. No
request can carry command text, a path, a folder or a setting.

**Replies.** A request gets exactly one `result` or `error` with its `seq`,
and it is the last one of that request. In between, for all but `cancel`:

| `type` | Fields |
|---|---|
| `started` | `run_id`, for `cancel`. Sent before the gates are asked: an `error` can still follow |
| `line` | `text`: a line for the console, progress redraws too |
| `finding` | `finding`: the object, as in the audit log |
| `result` | `run_id`; for all but `cancel` also `exit_code`, `output` (the lines worth keeping), `pfjson` (the records), `check_state` (`APPLIED`, `NOT_APPLIED`, `UNKNOWN` or null) and `already_applied`: the fields of Python's `PlanRun`. For `items` also `items` (the ids; `output` has the objects with their labels). For `preview` and `run` also `undo_steps`, `irreversible` (as `action_service.undo_outcome`) and `recorded` |
| `error` | `code`, `text` |

An action that fails is a `result` with its exit code (-2 time-out, -3
cancelled, -4 no PowerShell). `recorded` false: the audit entry or undo.ps1
could not be written, so the parent should change nothing more. An `error`
means the action was not started and nothing was changed:

| `code` | Meaning |
|---|---|
| `bad_request` | malformed; `seq` is null when it could not be read. The engine goes on |
| `too_long` | a line over 1 MiB; the engine ends |
| `unknown_action` | not in the catalog the engine trusts (an edited one, `UserModules/`) |
| `refused` | a gate said no, or the run could not be prepared |
| `busy` | one action at a time |
| `not_running` | `cancel` for a run that is not in progress (it may just have ended) |
| `internal_error` | a bug: pfx ends with code 1. The one code that says nothing about what was changed |

Replies are ASCII and have no upper limit in length (`output` alone can be over
1 MiB), so the parent must keep reading, also while it writes.

**The end.** When its input ends, because the parent closed it or died, the
engine ends the run in progress, lets its cleanup command finish (also when a
Cancel or a time-out had started it), writes the records and ends with code 0.
A reply that cannot be written ends the run too. The engine holds the window's
mutex from its start to its end, beside the window: until it is done no new window opens. A last line without a line break is ignored. If the engine
itself dies, the tree it started ends with it. A run with `started` but no
`result` or `error` may have changed the system: it must not be run again by
another engine without asking.

**Gates** are those of `pfx run`, in the same functions (`main.rs`
`run_one`, `exec::run`): only a verified catalog, and never `--unverified`
elevated or in a release build; the %TEMP% protection; items only while they
are still listed; `action_started` on record before anything changes; the audit
entry and undo.ps1 after it. Above SAFE `accept_risk` must cover the action and `restore_point`
must say what became of the restore point; for DESTRUCTIVE `hive_backup` must say
the same of the registry backup. `done`; `declined`: not made; `declined_confirmed`:
not made, and a technician who was told so confirmed going on without it. A parent sends
that last value only after exactly that confirmation, never as a default.
DESTRUCTIVE is refused with a `restore_point` that is `declined`. The registry
backup is an offer the technician may leave out, so its value is only recorded.
A parent never sends a refusal on to another engine. The three are written into
`action_started`. A signed manifest of another version than pfx's own counts as none, at every read (`integrity::installed_body`). An action that restarts Windows is refused, whatever was accepted.

**What stays with the parent**, as `pfx run` does not do it either: asking the technician
(`accept_risk`, `restore_point` and `hive_backup` are the answers, the engine cannot check them),
the pre-flight checks, the restore point and the registry backup before a
change, the order of a batch, masking what it shows for a client
(`--redact` is refused, because `output` is the full record).

**Records.** Every `preview` and `run` has a run id of its own, with its own
`Logs/<run_id>.jsonl` and `Backups/<run_id>/` (undo.ps1, the ops state, the
logs of a scanner). They never touch the files of the parent's run. A
parent that keeps one record for a whole session adds the result to it:
`undo_steps` holds the text for its undo.ps1. Whatever collects the files of a
run (the hand-over package: scanner logs) must look under the engine's run ids too.

**For a parent:**

- Pass `--user` and `--profile` (and `--admin-protection`) of the user the window
  found, so that both work on the same profile. They, the settings and the
  catalog are read once: end the engine and start a new one when the
  language, `allow_modified_modules` or the target user changes.
- Read stdout on a thread of its own, from the start; a parent that only reads
  between its writes can block both. Give a request a deadline (longer than the action's
  hard cap plus 120 s for the cleanup) after which the engine is killed; its
  tree ends with it.
- Before an update or "Restart as administrator": close the engine's stdin and
  wait until the process has ended. It holds the window's mutex, and
  the pfx.exe it runs from cannot be replaced.

### The window as the parent

`portablefix/rust_engine.py`, chosen by `rust_engine` in `Data/settings.json`
(on by default, `false` is the Python engine; no switch in the window). It covers what `executor.ActionRunner` runs: the
actions of a batch, DRY-RUN too, and a card's Preview. The state chips, the
item list and the restore point stay in Python.

- **Which pfx.exe.** It runs with the window's rights. `App\pfx.exe` is read once
  and hashed against the signed `Data/SHA256SUMS` of the running version (an older
  signed release put on the stick does not count); a copy of those same bytes is
  started from a new folder: below Windows' own Temp folder when elevated, and
  only when the folder's ACL lets nobody but administrators write. So neither the
  file nor anything beside it (a DLL, `pfx.exe.manifest`) can be swapped between the
  check and the start.
- **When Python runs the action instead**: pfx.exe is missing, not covered by a
  signed manifest of this version, changed, blocked or gives no valid `hello` of this version
  within 60 s, or the signed-in user is unknown. The console says why. Nothing
  was asked of the engine then. An engine that starts and says `refused:` instead of
  `hello` (an update is being installed, a window with other rights) has refused the
  action; the next action asks again. From the first byte of a request on there is no way
  back: a refusal is the result (exit code -5, nothing changed), and an engine that
  dies or is killed at its deadline is a failed run that may have changed
  something, listed as such for undo.ps1.
- **Never sent**: a real run of an action that restarts Windows. The window prepares
  for the restart and has always run it itself; the engine has no way to do it.
- **`restore_point` and `hive_backup`** are `done` when made in this batch.
  `declined_confirmed` comes only from the two dialogs that say one failed, after the
  technician's yes to "continue without it". Anything else is `declined`, also a
  registry backup left unticked on the review screen.
- **Records.** The window writes its own audit entry and undo.ps1 as before, with the
  engine's `undo_steps`. The entry names the engine's run id (`engine_run`: that of the run
  itself in every line pfx writes to its own log, no such key when Python did it); by it
  the hand-over package, in both programs, finds the logs of a scanner. Nothing is
  copied between the two runs. `recorded` false stops further changes.
- **Not chosen at all** (`rust_engine.chosen`, asked before anything starts, so it is no
  way around a refusal): run from a checkout without `App\pfx.exe`; and, without
  administrator rights, when `UserModules/` holds a catalog or
  `allow_modified_modules` is on. pfx loads signed files only there, Python has
  always run these, and no rights are at stake. As administrator both programs load
  the same catalogs.

**The command line** (P2.4). With the setting on, `cli.forward` hands PortableFix's
own switches to the same kind of private copy, as they were typed, after Python's
checks (an update or an open window is still answered by Python, and an interrupted
update repaired). The window's mutex is let go just before the start, because pfx
takes it itself. Python does the work only when no process was started or Windows could not load it
(`rust_engine.NOT_LOADED`); a pfx.exe that dies, or prints nothing but an error, is exit code 1 with that error. `--root` and `--unverified` are never handed on: this
program refuses them. Killing PortableFix.exe ends pfx.exe too (Job Object).

What a security review must look at: `verified_copy` (read once, the elevated
folder and its ACL check before the file is written), that `EngineUnavailable` is
raised nowhere after `send`, and the places in `main_window.py` that set
`_backup_states`.

`verified_copy` refuses, and Python runs the actions, when the process creates files its
user owns instead of Administrators: an owner can change the ACL. That is so when
PortableFix is started from an elevated Git Bash.

## Build and test

```
cd rust
cargo fmt --check
cargo clippy --locked --all-targets -- -D warnings
python ../scripts/rust_oracle.py oracle %TEMP%\oracle.json     # Windows
python ../scripts/rust_oracle.py live %TEMP%\live.json         # Windows, runs read-only/SAFE plans
python ../scripts/rust_update_oracle.py %TEMP%\update.json %TEMP%\update-trees   # any OS
python ../scripts/rust_state_oracle.py %TEMP%\state.json %TEMP%\state-trees      # Windows
python ../scripts/rust_batch_oracle.py cases %TEMP%\batch.json                   # Windows
python ../scripts/rust_handoff_oracle.py %TEMP%\handoff.json %TEMP%\handoff          # Windows, a new folder
python ../scripts/rust_visits_oracle.py %TEMP%\visits.json %TEMP%\visits-trees   # Windows
python ../scripts/rust_oracle.py cli-args %TEMP%\cli.json                         # any OS
python ../scripts/rust_report_oracle.py %TEMP%\report.json %TEMP%\report-trees   # Windows
set PFX_REPORT_ORACLE=%TEMP%\report.json
set PFX_VISITS_ORACLE=%TEMP%\visits.json
set PFX_ORACLE=%TEMP%\oracle.json
set PFX_CLI_ORACLE=%TEMP%\cli.json
set PFX_LIVE_ORACLE=%TEMP%\live.json
set PFX_UPDATE_ORACLE=%TEMP%\update.json
set PFX_STATE_ORACLE=%TEMP%\state.json
set PFX_BATCH_ORACLE=%TEMP%\batch.json
set PFX_HANDOFF_ORACLE=%TEMP%\handoff.json
cargo test --locked -- --nocapture
```

Windows needs the MSVC linker (Visual Studio Build Tools). Without it, run
cargo from WSL against the same checkout and point `PFX_ORACLE` at the file
the Windows Python wrote. The differential test is skipped when
`PFX_ORACLE` is unset, except where `PFX_REQUIRE_ORACLE=1` (Windows CI).

**Tests on Windows CI** (all against Python as the oracle):

- `differential.rs` (phase 1, below), `differential_phase2.rs` (output
  decoding on byte fixtures read in 4096-byte chunks, PFJSON/findings/
  metrics, check state, verdicts, 100 `ops:` undo cases from synthetic v1/v2
  state files incl. refused ones, `undo_outcome` for every action x exit code
  x target user x payloads (~1900), undo.ps1, audit lines),
  `redaction_differential.rs` (156 cases);
- `live.rs`: `rust_oracle.py live` runs read-only checks, previews and SAFE
  read actions (plus `ipconfig /flushdns`) and a few raw scripts (PFJSON,
  `exit -1`, UTF-16 from `cmd /u`, `\r` progress, stderr) with Python's
  executor; Rust runs the same plans and must match exit code, kept and
  shown lines, PFJSON and check state;
- `exec.rs`: stub children (cmd.exe / sh): held pipe, timeouts and Cancel
  ending the whole tree (a grandchild writing to the pipe must die),
  Cancel before the start, the cleanup command, the check, the redaction hook;
- the CI job then runs `pfx run`/`check`/`undo` (DRY-RUN, the refusals;
  the debug build with `--unverified`, since a checkout has no signed
  manifest, plus the release build's refusal of an unverified catalog) and
  `rust_oracle.py check-audit` reads every line Rust wrote back with
  Python's `AuditEntry` and requires the same bytes;
- `rust_oracle.py compare-cli` runs three tables of command lines through
  `main.py`, `pfx.exe` and, on an elevated CI runner, `main.py` with `rust_engine` on
  (a copy under Program Files that must hand them to `App\pfx.exe`): `CLI_CASES` (SK, EN, text, JSON, refused ones, beside a
  held window or update mutex: same stdout bytes and exit code), `STATE_CASES` (also
  the same files left in a copy of a fixture state folder) and `RUN_CASES` (whole
  preset runs of a made-up catalog under Program Files, elevated, that changes
  nothing: also the same audit log, undo.ps1 and report.json without times and
  measurements; each page is byte for byte the one Python makes of its
  report.json). Only exit code 3 is not in them (it needs an older Windows);
- `pfx engine`: unit tests with a made-up parent (`engine.rs`: about 40 malformed
  requests, `busy`, `cancel`, a cut-off line, the end of the input), and `compare-cli`
  starts it from `App\` without `--root`: every action of the made-up catalog as
  `preview` and as `run`, with the lines, records, exit code, state and undo steps
  of Python's executor, then the refusals and the parent going away in mid-run;
- the window's side of it: `tests/test_rust_engine.py` (a stand-in for pfx.exe that
  dies, lies, refuses, hangs), and the job `gui-engine` of `tests.yml`, which runs the
  GUI and executor tests a second time through the real one;
- `query.rs` reads 6,000 random command lines (`rust_oracle.py cli-args`) as
  argparse does: same values or the same refusal;
- phase 2b: `update_differential.rs` (`rust_update_oracle.py` runs the real
  `check_for_update`, `download_update`, `_safe_parts` and `stage_update`
  with urlopen stubbed and test keys on ~330 generated cases: valid, bad
  signature, wrong key, truncated, appended lines, downgrade, odd and
  reserved names, path traversal, huge declared sizes, unicode, trailing
  garbage, malformed JSON) - every verdict must agree except the listed
  deviations, where Rust must refuse; `phase2b_live.rs` (target-user
  resolution, `detect()` on the runner, the %TEMP% protection on real
  folders with a junction); and a CI step runs `pfx` under a **non-elevated**
  token (a throwaway standard local user, see the broker document, section 12);
- `pfx-app`: `state_differential.rs` (`rust_state_oracle.py`: about 1400
  settings files - every fixture of `tests/fixtures/state_1x`, each field with
  each wrong type, odd JSON, 1000 random edits - read and saved by both with
  the same bytes; the state folder in 15 environments; 108 registry states; the restore-point
  command, 54 outputs, 132 ends of a run; 60 registry backups). No restore
  point is made and no hive is saved: the processes are fakes, and only the
  read-only end of the command runs in PowerShell, on a made-up list;
  `preflight_differential.rs` (`rust_preflight_oracle.py`: about 62,000 cases
  of batch profile x probe values - same issues, texts, audit line and probes
  asked - the profile of every catalog action, and 7,800 programs for the panels);
  `report_data_differential.rs` (`rust_report_oracle.py`: about 1,500 runs, the
  `state_1x` fixtures and made-up ones with damaged lines and earlier reports,
  a fixed clock: the page and report.json, plain and redacted for the client,
  byte for byte as `generate_report` writes them, in Slovak and English; 700
  saved reports, whole and edited, rendered again; the oracle fails when a text
  of the page is on no page; the earlier runs, 2,000 forms, logos, the Windows
  version);
  `sysinfo_differential.rs` (`rust_sysinfo_oracle.py`: about 3,000 pairs of
  snapshots, 400 startup registries, folder walks), and both engines measure the
  same runner: every field equal, except the ten in `CHANGING` (times, free
  space, free memory, the temp folders), which must only be known in both.
  `visits_differential.rs` (`rust_visits_oracle.py`: about 3,600 reports, whole
  and damaged, as CSV and HTML with the same bytes, the dates around the clock
  changes included; 41 purges of a state folder built from the fixtures, with
  junctions, read-only and open files: same listing, same files left, same
  errors; a folder swapped for a junction after the listing). The runner is set
  to a zone with summer time for it;
- `undo_record_differential.rs` (`rust_undo_oracle.py`, CI only: it writes to
  HKLM): about 30 undo scripts, recorded, changed, planted or damaged, read and
  verified alike; then Python verifies what Rust recorded; host and account names;

- preset batches: `batch_differential.rs` (`rust_batch_oracle.py cases`: 900
  batches on a made-up catalog, every process, probe, restore point and backup a
  fake - same lines, calls, audit entries, undo.ps1, exit code - and each of them
  interrupted at every call; 54 presets; pending_batch.json: same bytes, and
  about 400 files, the 1.x fixtures among them, offered or dropped the same);
  `rust_batch_oracle.py live` and a step as a standard user run `full_diagnostic
  --live` with Python, Rust and Python again, elevated (`batch_live.rs`, a signed
  copy of the catalog) and not elevated (`main.py` and `pfx.exe`): the same audit
  entries, equal but for times, the run id and `action_started`; where the output
  of the two Python runs differs, Rust must have every line that both have.
  Output that still differs (a CPU load, the order of the disks) is asked for again, both engines, up to five
  rounds: each action's output must be right in one of them, everything else in all of them;
- `handoff_differential.rs` (`rust_handoff_oracle.py`): the runs of every
  `state_1x` fixture and 200 made-up ones (torn audit lines, damaged or foreign
  reports, scanner logs in UTF-8, UTF-16 and cp1250, also mixed, shifted or cut) packed by both, plain and redacted:
  same files, same order, same bytes, the report page made again included. Also 58 odd
  computer names and run ids, the commands and texts of all nine Windows
  reports, and one package with seven of them from the runner (not msinfo32 and
  dxdiag, which take minutes);

- **every SAFE action, elevated** (workflow `rust-safe-live.yml`, not for a PC of
  your own: some actions clean caches): `rust_oracle.py safe-live` runs all of
  them with Python, `safe_live.rs` with Rust through its real gate (a copy of
  the catalog signed with a test key), and `compare-safe` runs what differs
  with Python again. Exit codes, kept lines and check states must agree; where
  the two Python runs differ (times, counters), every line they share must be
  there. The runs are up to an hour apart, and services, caches and counters
  change meanwhile, so wrong lines (never a wrong exit code or state) are asked
  for again at once - Python, Rust, Python, up to three times - and fail only
  when they stay wrong. The log names each (`AGAIN`). Limit: a fault that shows
  only now and then can pass this way. Left out, each seen in a run made to
  check it (P, R, P, R back to back):
  - DISM's progress bars (`[==  34.6%  ]`): two Python runs of
    `dism_scanhealth` differed in 163 of them, Python and Rust in 156; all
    other lines were the same;
  - in `sec_process_signature_audit` the count and the number of spaces: it
    lists running programs without a signature, and while Rust runs these are
    also `cargo` and the test itself (10 instead of 7, wider columns).
  Actions above SAFE never run in CI: their plans, and the command line
  `CreateProcessW` gets, are compared as text for every action.

**Differential test** (`pfx-core/tests/differential.rs`): the Python
oracle dumps the loaded catalog (all modules and actions, every field), the
symptom table, the suggestions for every phrase, title and synonym of
`symptoms.yaml` (also with a letter missing), error codes and odd input, the
character tables behind them, and the plan of every action in every mode that applies -
real run with and without a target user, DRY-RUN (preview or display),
state check, item listing, plain undo step - plus synthetic `ops:` lists,
`ps_str` and `helpers_for` edge cases. Rust builds the same from the same
inputs; every string must be identical. Python is the oracle: a mismatch
is a Rust bug unless the Python behaviour is clearly wrong.

## Dependencies

Direct dependencies of `pfx-core` (`pfx` adds only `serde` and `serde_json`; `pfx-app` only `base64`, `zip` and `flate2`):

| Crate | Why | Alternatives rejected |
|---|---|---|
| `serde`, `serde_json` | YAML into one typed value tree; JSON output and the oracle | - |
| `serde-saphyr` (feature `deserialize` only) | maintained, pure-safe-Rust YAML parser with serde support, duplicate-key detection and a parse budget | `serde_yaml` (archived), `serde_yaml_ng`/`serde_norway` (unsafe-libyaml, a C port) |
| `ed25519-dalek` 3 (no default features) | verifies the release signature (`verify_strict`); 3.x because 2.x pulls curve25519-dalek 4 (RUSTSEC-2026-0620) | ring/openssl (C, larger) |
| `sha2` | SHA-256 of manifest entries and module files | - |
| `base64` | the signature line and `ps_str`'s base64 form | hand-written decoder in a security path |
| `fancy-regex` (std + unicode, no default features) | `redaction.py`'s patterns need look-behind and back-references; built on `regex-automata` | `regex` alone (no look-around: every pattern rewritten by hand, higher risk of masking less), pcre2 (C) |
| `windows-sys` (Windows only; Foundation, NetworkManagement_NetManagement, Security, Security_Authorization, Storage_FileSystem, Console, Diagnostics_ToolHelp, JobObjects, Power, Registry, RemoteDesktop, SystemInformation, Threading, Time) | Job Objects, GetSystemDirectoryW, TokenElevation, GetComputerNameExW; CreateProcessW with PROC_THREAD_ATTRIBUTE_HANDLE_LIST; phase 2b: SetConsoleCtrlHandler, WTSEnumerateProcesses/LookupAccountSid/RegGetValue (target user); pre-flight: GetSystemPowerStatus, GetDiskFreeSpaceEx, Process32First; system information: RegEnumValue, GlobalMemoryStatusEx, GetDriveType; visits and purge: SystemTimeToTzSpecificLocalTime, GetFileInformationByHandle, CreateMutexW; redaction: NetUserEnum on this PC - raw bindings, no runtime, fast to build. Phase 2b adds features of the same crate, no new crate | `windows` (larger; its "safe" wrappers are still `unsafe fn` for these calls), shelling out to `taskkill` (misses orphans, it was Python's way) |

`pfx-app` writes the hand-over package with `zip` (zip-rs/zip2, MIT; feature
`deflate-flate2` only: no encryption, bzip2, zstd or time crate). Its default
deflate, zlib-rs, has the Zlib licence that `deny.toml` does not allow, so
`flate2` is named to choose `miniz_oxide`. Locked at 9.9.0, a month old when
it was added. `zip` always brings `getrandom`, `constant_time_eq`, `zeroize`,
`indexmap` and `typed-path`; the build scripts of `constant_time_eq`,
`crc32fast` and `getrandom` were read (they only set compiler flags) and
allowed. `pfx-core` gets none of these crates.

Phase 2b adds **no new crate**: zip entries are checked from their names
and sizes (no zip parser; the differential gets them from Python's
`zipfile`), and `str.casefold` is a generated 297-entry table
(`casefold.rs`, compared with the runner's Python in CI).

About 55 crates end up in the binary's graph (`cargo tree -e normal`),
mostly the RustCrypto and serde families. `Cargo.lock` is committed and
every CI cargo call uses `--locked`.

**What ships**: `scripts/build.ps1 -Phase engine`, with the static C runtime
(`.cargo/config.toml`), a size budget and the crate list inside the exe
(`cargo audit bin App\pfx.exe` reads it). After a change of `Cargo.lock` run
`python scripts/rust_licenses.py`; CI fails when the licence file is stale.

**Supply chain** (`deny.toml`, cargo-deny in CI; review M7):

- licenses: only MIT / Apache-2.0 / BSD-3-Clause / Unicode-3.0;
- advisories: any RUSTSEC advisory, unmaintained or unsound notice, or a
  yanked version fails, also in the crates of the pinned `cargo-auditable`
  (`deny-cargo-auditable.toml`, with its own exceptions);
- bans: async runtimes, OpenSSL/native-tls/rustls, every HTTP and socket
  crate (reqwest, hyper, h2, ureq, curl, isahc, attohttpc, minreq, surf,
  socket2, mio), process crates (duct, subprocess, command-group),
  `serde_yaml`; the networking, WinHTTP/WinINet, Shell and COM features of
  `windows-sys` (of `Win32_NetworkManagement` everything but `NetManagement`,
  which `redaction.local_account_names` needs for NetUserEnum); and any build
  script outside the fifteen crates that have
  one today (`[bans.build]`);
- sources: crates.io only, no git.

`clippy.toml` forbids `std::process::Command` and the `std::net` socket
types and connect/bind/DNS calls in workspace code; a CI step fails when
`allow(unsafe_code)` appears outside `win.rs`, `allow(clippy::disallowed_*)`
outside `exec.rs`, when `pfx/src/main.rs` or `pfx-app/src/lib.rs` loses
`#![forbid(unsafe_code)]`, or when `pfx` or `pfx-app` reaches the test-only
`elevated-tests` feature. Another CI step compares every crate in
`pfx-core`'s graph with `pfx-core/allowed-crates.txt`, so a new one (network,
GUI or other) fails until it is reviewed and listed. Not covered:
code inside dependencies (clippy cannot see it; cargo-deny's crate and
feature bans are the line there) and whether `disallowed_methods` fires in
code expanded from an external macro (not testable without such a crate).

The **Rust CI job is a candidate for a required check**: until branch
protection requires it, a pull request can merge with clippy or cargo-deny
red.

## Deviations from Python

Stricter on purpose - each fails loudly where Python would accept, so the
two can never silently disagree on a catalog that loads in both:

- **YAML booleans are YAML 1.2** (`true`/`false` only). PyYAML also reads
  `yes`/`no`/`on`/`off` as booleans; serde-saphyr's 1.1 mode would also read
  `y`/`n`, which PyYAML keeps as text (so `exclude_from_select_all: y` would
  flip). Legacy octal `0755` is read like PyYAML. Sexagesimal (`1:30`)
  and timestamps are text in Rust; `0o17` (15), `1e3` and `1.0e3` (floats)
  are numbers in Rust but text in PyYAML, `.inf` is refused; none occurs in
  the catalog (pinned by `value::yaml_1_1_edge_cases_are_pinned`; merge
  keys, `1_000`, `0b101`, a BOM and two documents behave as in PyYAML). A
  10^8-node alias bomb is refused by serde-saphyr's budget (measured: 6 s
  in a debug build).
  So an unquoted `yes` never loads in both: Python rejects a bool in a text
  field, Rust rejects text in a bool field.
- **Duplicate YAML keys** are an error (PyYAML keeps the last one).
- **Unknown keys** in an action or at a module's top level are an error.
- `verify_strict` rejects small-order keys and non-canonical signatures.
  (The signature's base64 must be canonical in both: Python checks it too.)
- A plan whose script exceeds **30,000 UTF-16 units** is refused (Python
  has no guard; CreateProcess caps the whole command line at 32,767). The
  longest real plan today is about 18,500.
- Items and ops state file names: Python adds `-2`, `-3`... when the file
  exists; phase 1 writes no files, so it always shows the first name.
- `helpers_for` matches names case-insensitively like Python's `re`
  (including the dotless-i and long-s pairs); `\w` is approximated by
  `char::is_alphanumeric`. A miss only makes a command fail with "not
  recognized", it never adds code.

Phase 2a:

- **Kill-tree** uses a Job Object; `taskkill /F /T` only when Windows
  refuses to assign the job. Stricter than Python: a grandchild whose parent
  already exited is ended too. Phase 2b: the child is created suspended,
  put into the job, then resumed, so nothing it starts is outside the job
  (std's `Command` keeps the pipes; PROC_THREAD_ATTRIBUTE_JOB_LIST would
  need a raw CreateProcessW). No KILL_ON_JOB_CLOSE, so a program an action
  starts on purpose survives a normal end, as in Python.
- **Watchdog** checks every 0.25 s (Python: every 5 s); a timeout fires
  sooner after the limit, never earlier. Activity = a completed line, as in
  Python.
- **Exit codes** are Windows' unsigned DWORD like Python's (`exit -1` =
  4294967295).
- **undo.ps1** is written byte for byte like Python's text-mode
  `write_text`: BOM, CRLF on Windows (every `\n`, also inside a step), LF
  on other systems (`undo::undo_script_bytes`).
- **A Cancel before the start** starts nothing (Python starts the process and ends it).
- **Ctrl+C** (phase 2b) cancels like Python's KeyboardInterrupt handler; then
  Python stops, while `pfx` still writes the audit entry (exit code -3).
- **Reading undo.ps1** never follows a link (Python does), and `pfx run
  --redact` refuses when the account names cannot be read (Python masks less).
- **JSON**: integers beyond 64 bits read as floats, `NaN`/`Infinity` are
  refused (`pyjson.rs`); an unreadable ops state file gives another error
  text than Python's (`json` messages are not ported) - the undo outcome is
  the same "not reversible" line.
- **Error texts** quote values with a ported `repr()`; `str.isprintable()`
  is approximated (control, separator and a few format characters).
- **Redaction**: see the top of `redaction.rs` (case folding of İ/ı,
  `isalpha`, regex engine limits - each masks more rather than less).
  Redaction itself is best effort, in both ports: it matches labels and
  value shapes, so a secret or name printed without either (an unlabelled
  password, an unquoted connection-string password with a blank) stays.
  Known limitations of the secret rules (all rules run on the original text
  and the union of their spans is masked): a command-line value runs to the
  next blank (over-masks a following option); an unquoted assignment value
  ends at ";" or a blank.
- **Purge**: while it empties a folder, Rust holds it open without delete
  sharing, so neither it nor a folder above it can be renamed or deleted. An
  empty folder can still be turned into a junction in place, so each entry is
  opened first, the real path of that handle compared, and the entry deleted
  through the same handle. Python deletes by path after comparing twice; the
  short race left there is named in `retention._remove`. A name with
  an impossible date (`20261399T...`) is left out; Python stops with an error.
  The window's own run and open crash log are not known here: that part of
  `retention.py` comes with the window. An interrupted update is not repaired
  first (`updater.recover_interrupted_swap`).
- **Visits**: ISO week dates in `generated_at` are not read (the app writes
  none); a report that stops Python (an infinite number, a lone surrogate in a
  name) gives a row or is skipped.

Hardening (review; each is stricter than Python, which the differential
tests do not exercise at these sizes or inputs):

- **PowerShell** is System32's (`GetSystemDirectoryW`) or nothing: no
  `%SystemRoot%` fallback and no bare `powershell` (Windows would search
  pfx.exe's own folder first). Exit -4.
- **Child environment**: pfx's own minus the variables that load code or
  change resolution (`COR_*`, `COMPLUS_*`, `DOTNET_*`, `CORECLR_*`,
  `APPDOMAIN_MANAGER_*`, `__COMPAT_LAYER`, `PSExecutionPolicyPreference`,
  `PSModuleAnalysisCachePath`, any name that is not ASCII); `SystemRoot`,
  `windir`, `ComSpec`, `PATHEXT`, `PSModulePath` from the system; `PATH` =
  the Windows folders, and only when not elevated the inherited `PATH` after
  them (for `winget`). Elevated also `SystemDrive`, `ProgramData`, `PUBLIC`
  and the Program Files variables, from HKLM (`exec::machine_folders`);
  `TEMP` and `TMP` stay the user's. Elevated this is what `elevation.harden_environment`
  gives Python's children (compared by `tests/differential.rs`); not
  elevated Python passes its environment unchanged. Both programs set
  `PORTABLEFIX_ROOT`, the install root: the m18 backup actions read the drive
  PortableFix runs from there, never from the working folder (System32 for
  `pfx engine`).
- **Inherited handles**: the child gets NUL as its stdin and a copy of its output
  pipe and nothing else (`PROC_THREAD_ATTRIBUTE_HANDLE_LIST`). Python passes
  its own stdin on; that of `pfx engine` holds the requests, which a command
  must neither read nor wait for.
- **Kill on close**: the Job Object has KILL_ON_JOB_CLOSE, cleared on a
  normal end; if pfx dies mid-run the tree dies with it (Python's child
  runs on).
- **Output bounds**: a line is cut at 1 MiB, at most 1 MiB of output is kept
  for the audit log (then one "Further output not kept" line), at most 2000
  PFJSON records, an audit line over 8 MiB keeps a note instead of the
  output. Python keeps everything.
- **`action_started`**: `pfx run --apply` writes a `_system` audit entry
  (`subject` = module/action, exit code null) before the change starts and
  refuses to start when it cannot. Python writes the action's entry only
  at the end.
- **Undo inputs**: an ops state file over 1 MiB, or a link/junction, is
  refused (Python reads any); `pfx undo` refuses an undo.ps1 over 4 MiB, a
  link, one without BOM, not UTF-8, with another run's header, or with a
  control character other than tab and CRLF (a bare CR is refused), or a
  bidi/invisible format character (U+200B-200F, U+2028-202E, U+2060-2069,
  U+FEFF after the BOM). A per-item `prior` with two keys
  differing only in case is dropped (PowerShell refuses such a hashtable
  literal at parse time - tested - so Python's undo.ps1 would fail whole).
- **Gates in the library**: `exec::run` refuses (exit -5) an unverified plan
  in an elevated process, and a plan above the risk its caller accepted;
  elevation also counts an enabled Administrators group (UAC off, built-in
  Administrator).
- **scanners.ps1**: an elevated run of a signed catalog without the verified
  copy is refused, not run from the app folder.
- **`pfx verify`** reports a missing `Modules/` and a signed manifest that
  lists no `Modules/*/actions.yaml` (Python's check passes such a tree).

Phase 2b (update verification, `update.rs`; each one refuses where Python
goes on, and the differential test lists the cases):

- **JSON** `NaN` / lone surrogate escapes in the release JSON are refused.
- A **bracketed host** in a URL is checked with Rust's IPv6 parser, not
  `ipaddress` (none is trusted either way; only the reason can differ).
- **Size caps** on the files `update-verify` reads.
- **Links** in an extracted package are refused (zipfile never makes one).

Phase 1, `pfx-app` (hand-edited settings; `json.rs`):

- An integer beyond 128 bits is read as the largest 128-bit one.
- More than 128 nested levels (Python: about 3000) make the file damaged,
  which means the defaults, DRY-RUN on.
- A lone surrogate is held as U+10D800..U+10DFFF and saved as the surrogate
  again, so a file that really holds one of those private-use characters
  changes on the next save.

Phase 1, pre-flight and panels (`preflight.rs`):

- The issues are Python's, but a probe that was asked and could not tell is
  also named in `PreflightResult::unknown`, and `list_processes` gives None
  instead of an empty list. Python shows both as "nothing found".
- In an elevated process the disk-health probe answers only when its command
  comes from the signed manifest (always so in a release build); unsigned it
  is unknown. A caller must not start a real batch that stresses a disk while
  `unknown` holds `disk_health` (`batch.rs` refuses it). The internet, BitLocker and system
  information scripts are built into the program and also run elevated
  (`exec::run_bounded`).
- Internet and BitLocker are asked through PowerShell (no COM in Rust), for at
  most 20 s each instead of 4 s. Disk output that may be incomplete is unknown.
- The system drive is the one of the Windows folder, not `%SystemDrive%`.
- A release build runs the disk-health command only when `m03_disk/actions.yaml`
  matches the signed manifest; Python also refuses when another file of m03 or
  a shared file is off.
- A `PendingFileRenameOperations` value of the wrong type is read as text.
- Paths: `C:.\a` is read as `C:a`, and a few letters without a Windows
  lower-case form (Cherokee, Georgian capitals) are folded.

Phase 1, report data (`report/data.rs`):

- A damaged log that stops Python (a list as an action id) still gives a report.
- The restart sentences are read with ASCII digits, a finding's `fix` only as a list.
- A lone surrogate in the log, which stops Python when it writes report.json,
  is written as the private-use character `json.rs` keeps it as.
- The Windows version comes from the registry, not GetVersionEx; "Windows" when
  it cannot be read.

Phase 1, report page (`report/html.rs`):

- A damaged log that stops Python (a number as an action id) still gives a page;
  a saved report without a needed field gives none, as in Python.
- A text or mapping where a list belongs counts as an empty list (Python walks
  its characters or keys). An action's duration is exact up to 2^127 seconds.
- Outside Windows the page shows UTC: only Windows is asked for the local time.

Phase 1, `pfx-app` (`safety.rs`):

- Without System32's PowerShell the restore point fails with "PowerShell was
  not found on this system."; Python tries the bare name.
- A sequence number beyond 64 bits counts as not recorded (the command writes
  a `[long]`).
- The backup's size estimate looks in the real System32, not `%SystemRoot%`.
- The reason after "Cannot create <folder>:" is worded by Rust.

Phase 1, preset batches (`batch.rs`, `batch_resume.rs`, `pfx/src/preset.rs`):

- A real batch that stresses a disk is refused (exit 1) when the disks' health
  could not be read, elevated or not; Python runs it. Virtual disks often have none.
  The same for a batch that services Windows (REPAIR above SAFE, REQUIRES_REBOOT)
  when it could not be read whether a restart is pending.
- The audit field `elevated` is `win::is_elevated()`, as in `pfx run`: a failed
  query is recorded as elevated (Python's `is_admin`: as not).
- `action_started` before each real action, as `pfx run` writes it; it must be
  written or the action does not run. Above SAFE it also holds the accepted risk
  (`warned`, `warning_text`: `--accept-risk MODERATE`).
- Ctrl+C ends the batch after the audit entry of the action it stopped, the
  undo.ps1 and the batch duration are written (Python: only "Interrupted.").
- A repeated action of a preset saved in the settings runs once: a second run
  would overwrite the state file the first one's undo needs.
- Windows is kept from going to sleep while a batch runs, as the window does it.
- The report shows an `action_started` entry only when the action never ended.
- With "Redact for the client" on, the masked copy is not written, and the run
  ends with exit code 1, when the account names of this PC cannot be read (Python
  masks less and does not say so). The technician's report is written.
- A relative `--out` is made absolute first, so the lines, undo.ps1 and the report
  name full paths.
- After Ctrl+C there is no report, as in Python.
- pending_batch.json is dropped when its run id is not a plain name (it becomes a
  folder name), its time is not in the form PortableFix writes, or its version is
  `true` or `1.0`.
- Of a preset file that is not valid JSON or not UTF-8, the reason after "cannot
  read preset file" is worded by Rust. A file that cannot be opened: as in Python.

Blockers for whatever resumes `pending_batch.json` first (security review of
P1.6, M2). The file lies unsigned on a stick, so nothing in it is an approval:

1. the SHA-256 of `pending_batch.json` is recorded in an admin-only HKLM key
   when it is saved, and the file is dropped when it does not match;
2. live or dry-run and `--accept-risk` come from the invocation that resumes,
   never from the file, and `plan_queue` runs again;
3. only relative hive paths under `Backups/<run_id>/` are accepted, with no `..`
   and no root;
4. the file is dropped when `dry_run` is not a boolean (today anything but
   `true` reads as a real run, as in Python).

Phase 1, the command line (`pfx/src/query.rs`, `main.rs`):

- `--root` and `--unverified` are pfx's own and cannot be shortened. A missing
  `--root` folder is an error; Python has no such option.
- `--list-actions` and `--symptom` do not take the single-instance mutex (Python
  holds it for the moment they take).
- `Modules.old` left by an interrupted update is not put back first
  (`updater.recover_interrupted_swap`); the missing catalog is reported.
- When `--out` cannot be created, the reason can name another folder of the path.
- `--older-than` with a number beyond 64 bits lists nothing (Python: "internal
  error", exit 1); its digits must be ASCII.
- A Windows whose version cannot be read counts as older than 10 (exit 3).
- "Module not loaded" lines read as in Python, except: errors of the YAML itself,
  of an unreadable file and of an unknown key are worded by Rust; a module blocked
  by the signed manifest is named without the advice to set `allow_modified_modules`.
- A bug (panic) ends with exit code 1, an "internal error" line or object and an
  entry in `Logs/crash.log`, as in Python, but the lines and results from before
  it are not in the `--json` object, and the text is Rust's.
- Word characters and folding: Python 3.12 has Unicode 15.0, Rust a newer
  one; characters added since are word characters in Rust only.

Phase 1, system information (`snapshot.rs`, `sysinfo.rs`):

- **The Recycle Bin is read from its folders** (`$I` records whose `$R` file is
  there), on fixed and removable drives, not asked with SHQueryRecycleBinW:
  `deny.toml` bans the shell API. A folder redirected to a network drive is not counted.
- The local address comes from `Find-NetRoute` (the routing table; nothing is
  sent): `clippy.toml` bans the UDP socket Python uses. It shares one PowerShell
  start with the RAM speed and the disk health, 30 s in all; without an answer it is "N/A".
- `%NAME%` in a service's path is expanded; Python also expands `$NAME`.
- A snapshot number that is not finite is unknown; Python raises.

Phase 1, hand-over package (`handoff.rs`):

- A redacted package is refused when the account names of this PC cannot be
  read. Python masks less and does not say so.
- winget is started through the catalog's `Get-PfWinget`, which also tries
  `winget --version`: a broken winget is "skipped", in Python "failed".
- A report a command prints is left out when it reaches 1 MiB (Python: 200 MB).
- A tool that does not start is noted as "not started", not by the name of a
  Python exception.
- As administrator the reports are written to a private folder in Windows' own
  temp folder, not in the user's.
- Every file in the package carries the time of packing; Python keeps the time
  of the files it copies unchanged.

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

- **Rollback (replay)**: pfx takes only the manifest of its own version
  (`integrity::installed_body`, at every read), so an older, genuinely signed
  release's modules, Vendor and manifest put on the stick count as unsigned.
  Python does the same (`signing.installed_body`: its module, Vendor and scanners
  checks and `verified_copy`). What stays: someone who can write the stick can put back a
  whole older release, PortableFix.exe included; the broker, which will hold the last version it saw, is for that.
- **One key, no domain separation**: the release key signs both
  `Data/SHA256SUMS` and the zip's `.sha256`. Tested: a signed `.sha256`
  used as SHA256SUMS fails closed (every real file is "not in the manifest",
  every module is blocked) and `pfx verify` reports it as listing no module.
- `pfx verify` is never vacuously ok: a missing `Modules/`, or a signed
  manifest that lists no `Modules/*/actions.yaml`, is a finding.
- **Default root**: the folder of pfx.exe (above it in `App\`), not the current folder (a shell
  opened in a downloaded folder no longer supplies the catalog). It only says
  where to look: `load_modules` applies the same rule to it as to a `--root`. The
  catalog is verified unless `--unverified`; a release build runs nothing
  from an unverified catalog, DRY-RUN previews included.

**Execution** (`exec.rs`, `win.rs`, `pfx run`)

- The executable is System32's powershell.exe from GetSystemDirectoryW
  (S6 G5: %SystemRoot%/%WINDIR% can be per-user values), with no fallback;
  the arguments are the plan's, never re-quoted by hand (Rust's std quoting
  = MSVC rules).
- An elevated process runs a plan only when its text comes from a **verified
  catalog**: parsed from the bytes the signed manifest vouches for, or loaded
  from under Program Files (owner decision D13: the 1.x rule -
  `UserModules/` and `allow_modified_modules` still work there and are
  ignored everywhere else). DRY-RUN previews, the state check and the item
  listing are code too and pass the same gate. It is in
  `pfx_core::exec::run` (exit -5), so a GUI or a second binary linking
  `pfx-core` cannot skip it. `ActionDef` and `ExecutionPlan` carry a
  `Provenance` that only `catalog.rs` can set; raw text
  (`build_execution_plan`) has none. An elevated run also starts only
  System32's PowerShell, never `RunOptions::program`. Provenance guards
  against a caller's mistake, not against code inside the process: an
  `ActionDef`'s command is public, and the loader trusts the keys it is given
  (`pfx` passes `release_keys()`).
- `exec::run_bounded` is not behind that gate: the restore point, `reg save`
  and the BitLocker probe need administrator rights and have no catalog. It starts only
  PowerShell or a file directly in System32, and its command text must be
  built into the program. A timeout or a Cancel ends the whole tree.
- The one way past it is `exec::allow_elevated_for_tests`, which exists only
  with the `elevated-tests` feature that pfx-core's own dev-dependency turns
  on (stub plans on elevated CI runners); no CLI flag or variable reaches it
  and a CI step checks `pfx` does not. Elevation is read from the token
  (`TokenIsElevated`) or an enabled Administrators group; a failed query
  counts as elevated, which is the strict side: such a process still runs a
  verified catalog. Not an answer for "is this an administrator?" in the
  pre-flight, which needs a third value (`win::is_admin`). UAC switched off and Administrator Protection were not
  tested on real machines.
- Above SAFE: `exec::run` refuses a plan `plan::prepare_plan` built from such
  an action unless `accept_risk` on that plan covers it (`cli._RISK_RANK`:
  REQUIRES_REBOOT counts as MODERATE), elevated or not. The caller writes the
  answer to the audit log. `pfx run` has no way to accept a risk and
  refuses; `pfx --preset` takes `--accept-risk`, a `run` request of `pfx engine` `accept_risk`.
- **The former blockers for a shipped elevated build** (security review of
  P1.3), as they are now:
  - **M1, module path** (fixed): the child gets `PSModulePath` with the
    `Modules` folders of Windows and Program Files only.
  - **M2, items and ops state files** (fixed for a run): the script reads the
    chosen ids from the state folder, which a user (on a stick, anyone) can
    write. The SHA-256 of the ids is part of the command; the child reads the
    file once and stops, before the command or its cleanup, when the bytes
    differ or cannot be read. The hash is made from the ids in memory, never
    from the file. The ops state goes the other way: the command prints the
    hash of what it saved, `undo::undo_outcome` refuses another file (as
    `ops.undo_step`), and also any file when the run printed no hash (Python
    accepts that one, for commands of its earlier versions).
    undo.ps1 itself lies there too (P1.12, below).
  - **M3, PATH (CWE-426)** (fixed): an elevated child gets the Windows folders
    only. The catalog starts winget through `Get-PfWinget`, which returns the
    App Installer package under Program Files after an ACL check. Not elevated,
    the inherited PATH still follows the System folders (the winget alias).
  - **L1** (fixed): a variable whose name is not ASCII is dropped.
  - **L2** (stays): the child inherits the working folder: System32
    under the window's `pfx engine`, the caller's on the command line.
    PowerShell never starts a bare name from the working folder; `cmd.exe` does.
  - **L3** (fixed): `provenance`, `args` and `cleanup_args` of a plan are
    `pub(crate)`; other crates read them through `args()` / `cleanup_args()`.
- Left as in 1.x: variables such as `ProgramData` and `TEMP` reach the child.
- The child runs with a sanitized environment (see Deviations), no handle of
  pfx but its output pipe, and in a Job Object with
  KILL_ON_JOB_CLOSE:
  if pfx is killed, closed or aborts on a panic, the tree ends with it;
  `--apply` writes an `action_started` audit entry first, so an unfinished
  change is on record. The handle list replaced a sweep that cleared the
  inherit flag on every handle of the process: when two runs started at the
  same moment, one took the other's output pipe away (tested:
  `runs_started_together_keep_their_output`).
- Child output is bounded in memory and time (see Deviations): a bounded
  channel gives the pipe back-pressure, each byte is scanned for a line end
  once.
- **scanners.ps1** (`$__pfScannersLib`) is dot-sourced from the app folder.
  Phase 2b: with `--verified` it is read once, hashed against the signed
  SHA256SUMS and those bytes are written (`create_new`) to
  `%WINDIR%\Temp\PortableFix-scanners-<random>.ps1`, which the plan
  dot-sources and pfx deletes after the run (`_verified_scanners_copy`).
  Run non-elevated the copy belongs to the user (same trust as the user's
  own scripts); an elevated pfx makes the admin-only copy Python relies on.
  Without `--verified`, or under Program Files, the app folder's file is
  used, as in Python.
- `--redact` masks every console line derived from command output or
  PFJSON findings (one redaction closure for the shown lines and the
  `Finding` lines); the audit log keeps the full record, as in Python.
- undo.ps1 is only written, never run. Its ACL step is the same
  `backup_acl` text Python uses (no `icacls` grants anywhere); `ops:` undo
  takes keys, value names, services and tasks only from the catalog and
  validates every captured value by type before it becomes a literal.
- `pfx undo <run-id>` accepts `[A-Za-z0-9_.-]` only, no leading dot: no
  path from the command line reaches the file system.
- **undo.ps1 and the ops state files are not authenticated** (review M5;
  the same design as Python): they sit in the state folder, usually on the
  stick (FAT/exFAT, no ACLs). A key that could sign them would sit next to
  them, so signing or an HMAC is out of scope until the broker keeps state
  under ACL-protected `%ProgramData%`. What is done: state-file values are
  type-checked and quoted (keys, services and tasks come from the catalog
  only); a state file is used only when it has the hash its run printed;
  undo.ps1 takes programs from the Windows folders and modules from Windows
  and Program Files only (its first lines set PATH, PSModulePath and ProgramData,
  `undo.SAFE_PATHS_PS`; its exits put the window's own values back);
  both files are size-capped and refused when they are a link;
  `pfx undo` shows only a file shaped like the one PortableFix writes
  (BOM, UTF-8, this run's header, no control, bare-CR or bidi/format
  characters) and prints its
  SHA-256 with the `Get-FileHash` check to do before running it as an
  administrator. What remains: whoever can write that folder between the
  run and the undo chooses the prior *values* an administrator restores,
  and can replace undo.ps1 by a well-formed one - the hash shown only
  helps if the user compares it.
- Residual: an output reader blocked on a pipe an orphan holds stays as a
  detached thread until the orphan ends (as in Python); the run itself ends.

**Review items that were "Suspected"**, as far as they could be tested:

- L12 (PowerShell and case-duplicate hashtable keys): confirmed on Windows
  CI (`tests/exec.rs`, parse error "Duplicate keys"); fixed in `clean_prior`.
- M6 (a signed `.sha256` reused as SHA256SUMS): fails closed, tested
  (`integrity.rs`).
- I3 (YAML 1.1 against 1.2): pinned, see Deviations.
- M3 (`TokenIsElevated`): elevated hosted runner recognised, standard user
  too (CI). UAC off, the built-in Administrator and Administrator
  Protection were not testable there; the enabled-Administrators-group
  check covers the first two.
- L2 (search order of a bare `powershell`): moot, there is no bare name.
- L13 (cargo-deny-action image): the base image is pinned by digest; the
  cargo-deny binary inside it is downloaded by version at image build
  without a checksum (upstream; the action itself is pinned by SHA).
- Not tested: `disallowed_methods` inside external macro expansions (needs
  such a crate), regex worst cases in redaction (L8).

## The broker (not planned for 2.0, owner decision D4)

The protocol, threat model and the hardware checks that must come first are
in `docs/superpowers/specs/2027-01-rust-elevated-broker-protocol.md`. Still
missing before it could apply anything elevated: the pipe server and
framing, the broker's own consent window, restore point and hive backup
verbs, running undo.ps1 by run id, the client side in the Python GUI,
Authenticode for `pfx.exe`, and the real-hardware list (section 11).
