# S6: elevation from a user-writable install (design, P-17)

Status: design only, no code. Implementation is a later item.
Line numbers refer to `origin/main` at e0289d9 (v1.23.0).

## 1. Problem

PortableFix starts non-elevated (the exe manifest is asInvoker, see the comment
in `installer/PortableFix.iss:114-116`) and elevates on demand with
"Restart as administrator". The elevated copy is the same exe on disk, and it
then reads `Modules/`, `Vendor/`, `UserModules/` and `Data/settings.json` from
the same folder. When that folder can be written by a standard-user process,
anything running as the logged-on user can change what the elevated process
runs. Elevation then hands that code administrator rights.

## 2. Threat model

**Attacker:** code running as the logged-on user at medium integrity. On the
technician's own PC this is unlikely. On a client PC it is the normal case:
the technician plugs the stick into a machine that is slow or infected, which
is why it is being repaired.

**Goal:** get code to run elevated, or persist on the stick so it runs on the
next client's PC too (the stick becomes a carrier between clients).

**What the attacker can write today:**

| Install type | Location | Writable by standard user? |
|---|---|---|
| Portable stick, FAT32/exFAT | `X:\` | Yes, no ACLs at all |
| Portable stick, NTFS | `X:\` | Usually yes (default ACL gives Authenticated Users Modify) |
| Setup "install for me" (default) | `{autopf}` under `PrivilegesRequired=lowest` = `%LOCALAPPDATA%\Programs\PortableFix` (`PortableFix.iss:27,38`) | Yes |
| Setup "install for all users" | `C:\Program Files\PortableFix` | No |

**Attack steps (no race needed):**

1. The technician starts PortableFix non-elevated, or the stick is simply
   plugged in.
2. The attacker edits one of: `App/PortableFix.exe`, a file under `Modules/`,
   `Vendor/`, `UserModules/<x>/actions.yaml`, or sets
   `"allow_modified_modules": true` in `Data/settings.json`.
3. The technician clicks "Restart as administrator" and approves UAC.
4. The elevated process runs the changed code.

**Out of scope:** an attacker who is already admin; physical tampering with
the stick off-site (covered by release signing and the integrity check, not
by this item); the download path of updates (signed `.sha256`, `signing.py`).

## 3. What exists today

- `portablefix/elevation.py:13-35` `relaunch_as_admin`: plain
  `ShellExecuteW(None, "runas", executable, ...)` of `sys.executable`. No
  check before it. Caller: `portablefix/gui/mw_updates.py:310-334`
  `_on_restart_as_admin`.
- `portablefix/signing.py:49-68` `verified_body`: ed25519 check of a file with
  an inline signature line, against the hard-coded `PUBLIC_KEYS`
  (`signing.py:31-33`). Nothing is read from disk for the key.
- `portablefix/integrity.py:65-130` `check_integrity`: hashes `App/`,
  `Modules/`, `Vendor/` (`TARGET_DIRS`, `:14`) against the signed
  `Data/SHA256SUMS`. In the frozen app the manifest is required and the check
  fails closed (`:58-62`, `:82-84`). Links and junctions are findings
  (`:95-98`, `:129`).
- `integrity.py:133-145` `blocked_module_dirs` and
  `module_engine.py:210-224` `load_catalog`: in the frozen app a built-in
  module that does not match the manifest is not loaded. This runs in every
  process, the elevated one included (`gui/main_window.py:247`,
  `cli.py:585`). This already protects `Modules/` at load time.
- Vendor gates in the running process: fonts (`main.py:86-93`), the
  LibreHardwareMonitor DLL (`sysinfo.py:258-266`), disk health
  (`disk_health.py:100-111`).
- `main.py:432-437`: `IntegrityCheckRunner` hashes everything after the window
  is shown and only warns (`main.py:421-430`). For `App/` this is too late by
  design: the exe is already running (`integrity.py:52-54`).
- `app_icon_path` (`paths.py:16-24`) uses the icon bundled in the exe, not the
  one on the stick.
- Update flow: `updater.needs_elevation_for_update` (`updater.py:244-270`)
  already tells protected roots (Program Files, ProgramData, Windows) from the
  rest, by environment variable. Elevated, the swap script is written to the
  stage folder, not `%TEMP%` (`update_swap.py:932-939`). The swap script never
  follows links when deleting (`update_swap_script.py:175-185`).
- `PortableFix.cmd` (the launcher used by all shortcuts) sits in the install
  root, is not in `SHA256SUMS`, and is only covered by the signed zip
  `.sha256` at download time (`signing.py:14-16`).

### Gaps the elevated process has today

| # | Gap | Where |
|---|---|---|
| G1 | The exe itself: the elevated process is whatever `App/PortableFix.exe` is at the moment of `runas`. | `elevation.py:28`, `mw_updates.py:326` |
| G2 | `allow_modified_modules` comes from the user-writable `Data/settings.json` and turns the module gate off. | `settings.py:81,124,144`, `module_engine.py:222` |
| G3 | `UserModules/` is never in the manifest and is loaded elevated. | `module_engine.py:207-224`, `integrity.py:12-13` |
| G4 | Files used after the start-up check are re-read from disk later (time of check vs time of use). `scanners.ps1` is passed by path and dot-sourced at action time. | `action_service.py:118-128` |
| G5 | System folders are located through `%WINDIR%`/`%SystemRoot%`, which a per-user `HKCU\Environment` value can override (REVIEW_CORE K10). | `paths.py:45-53`, `updater.py:244` |
| G6 | The onefile bootloader unpacks into the user's `%TEMP%\_MEI*`. PyInstaller 6 restricts that folder to the user's SID, which a same-user medium process also has. Whether the integrity label keeps it out is unverified. | `scripts/PortableFix.spec:62` (`runtime_tmpdir=None`), `requirements-build.txt:5` |

## 4. Options

### Option 1: verify the signed manifest before `runas`

In `_on_restart_as_admin`, run `check_integrity(base_dir, required=True)` over
`App/`, `Modules/`, `Vendor/`. On any finding, do not elevate; show the list
and say what to do (re-copy the stick from a clean release, or use a
per-machine install).

- **Catches:** the common, non-racing case in section 2 (malware edits files,
  later the technician elevates). Cheap: all the code exists.
- **Does not catch:** a race between the check and `runas` (milliseconds to
  the UAC prompt, then the bootloader re-reads the exe). An attacker who
  edited the exe *before the first launch* controls the non-elevated process
  too, so its own check means nothing. G2 to G6 are untouched.
- **Cost:** one full hash pass (~46 MB, about 1-3 s on USB 2) per elevation.
  Could reuse `window.integrity_mismatches` from start-up, but that result is
  stale by definition; re-hash.
- **Breaks for the stick:** nothing for a clean stick. A technician who edits
  `Modules/` on purpose (with `allow_modified_modules`) can no longer elevate
  in-app; they must start elevated from the outside.

### Option 2: copy to an admin-only folder and elevate the copy

The non-elevated process cannot write an admin-only folder, so the copy must
be done by an elevated trusted binary, for example `powershell.exe` from
System32 via `runas`, which copies into e.g. `%ProgramData%\PortableFix\run\`
with an Administrators/SYSTEM-only ACL, hashes the copies against hashes
passed on its command line, then starts the copied exe.

- **Catches:** the race for everything that is copied, because the hash is
  taken after the copy, in a folder the attacker cannot write.
- **Breaks for the stick:**
  - UAC shows "Windows PowerShell", not PortableFix. That trains technicians
    to approve PowerShell prompts and hides the verified-publisher signal
    that P-6 (code signing) is meant to add.
  - `paths.get_base_dir` (`paths.py:10-13`) follows `sys.executable`, so the
    copy would treat the copy as the install: reports, backups, undo scripts
    and settings would land on the client PC instead of the stick, and an
    in-app update would update the copy. Fixing that needs a new
    `--state-dir` argument, which is one more input to trust.
  - Leaves 50+ MB on every client PC unless it is cleaned up, and cleanup
    fails when the app crashes or the stick is pulled. "Leave no trace" is
    part of the portable promise.
  - The hash list on the command line can exceed 32 767 characters; it would
    have to hash the copied manifest instead and parse it in PowerShell.
- **Still open:** G1 before first launch (same as option 1), G2, G5.
- **Effort:** L, and new code paths in the update flow.

### Option 3: per-machine install only

Drop the portable zip and `PrivilegesRequired=lowest`; install only to
Program Files with admin rights.

- **Catches:** everything in section 2 for installed copies.
- **Breaks for the stick:** the whole portable use case. Not acceptable as the
  only answer; acceptable as a default for Setup (see open question 3).

### Option 4: refuse elevation from a user-writable location, with guidance

Hide or block "Restart as administrator" when the install is not under a
protected root, and tell the technician to start `PortableFix.cmd` with "Run
as administrator" instead.

- **Catches:** nothing extra. Starting elevated from the outside reads the
  same writable files; the attacker had the same time to edit them. It only
  moves the click.
- **Breaks for the stick:** the in-app button for the main use case. Every
  FAT/exFAT stick counts as user-writable.

### Not an option on its own: Authenticode (P-6)

Once the exe carries a trusted signature, UAC shows the verified publisher;
a changed exe shows "Unknown publisher" in yellow. This is the only check
that covers G1 before the first launch, but it depends on the technician
reading the prompt. It belongs in the recommendation as a layer.

## 5. Recommendation

Option 1, plus closing the gaps inside the elevated process (G2 to G5), plus
P-6 for the exe. Rejected: option 2 (cost and breakage for the stick, and it
hides the publisher), option 3 as the only mode, option 4 (no gain).

The guiding rule: **the elevated process trusts only what it verified itself,
in memory or in an admin-only folder.** It does not trust the non-elevated
process, the stick, or the user's environment.

### Smallest implementation plan

1. **Pre-elevation check (option 1).** `portablefix/elevation.py`: new
   `elevation_blockers(base_dir) -> list[str]` that returns
   `check_integrity(base_dir, required=True)` in the frozen app and `[]` from
   source. `portablefix/gui/mw_updates.py:310`: call it before
   `relaunch_as_admin`, run off the GUI thread like `IntegrityCheckRunner`;
   on findings show a refusal with `format_mismatches` and do not elevate.
   New i18n keys (sk + en) appended at the end of both dicts.
2. **G2.** `module_engine.load_catalog` (or its two callers) ignores
   `allow_modified_modules` when the process is elevated and the install is
   not under a protected root. The setting keeps working non-elevated and for
   Program Files installs.
3. **G3.** Same condition: `UserModules/` is listed but its actions are shown
   as disabled with a hint, unless the owner picks another rule (open
   question 1).
4. **G4.** In `scanner_variables` (`action_service.py:116`), the elevated process reads `scanners.ps1`, checks
   its hash against the signed manifest body, and passes the verified text
   (or a copy written under `resolve_windir_temp_root`, which is admin-only)
   instead of the stick path. `action_service.py:118-128`.
5. **G5.** REVIEW_CORE K10: take the Windows folder from
   `GetSystemDirectoryW`/`GetWindowsDirectoryW` in `paths.py`, and use the same
   helper for the "protected root" test. Can ship as its own small PR.
6. **Shared helper.** One `paths.is_protected_install(dir) -> bool` built from
   `updater.needs_elevation_for_update`'s root list (`updater.py:244`) with
   the API-based folders from step 5. Used by steps 2 and 3; the updater keeps
   its own behaviour.

Files touched: `portablefix/elevation.py`, `portablefix/gui/mw_updates.py`,
`portablefix/module_engine.py`, `portablefix/action_service.py`,
`portablefix/paths.py`, `portablefix/i18n.py`. `main.py` only if the elevated
flag is threaded through there instead of `elevation.is_admin()`.

Tests:

- `tests/test_elevation.py`: `elevation_blockers` returns findings for a
  changed `App/` file, a missing signature, a planted junction; empty from
  source.
- `tests/test_gui_main_window.py`: with blockers, `_on_restart_as_admin` does
  not call `ShellExecuteW` and shows the refusal; without, it does (existing
  monkeypatch pattern, `tests/test_elevation.py:23-38`).
- `tests/test_module_engine.py`: elevated + unprotected install ignores
  `allow_modified_modules` and disables `UserModules/`; non-elevated and
  protected installs behave as today.
- `tests/test_m24_catalog.py` (already covers `scanner_variables`): a
  `scanners.ps1` changed after start-up is refused when elevated.
- `tests/test_paths.py`: `is_protected_install` for Program Files, LocalAppData,
  a drive root, and with `%WINDIR%` pointed elsewhere.

Effort: M. Steps 1 and 5 are S each and give most of the value.

## 6. Residual risks after the recommendation

- **Race on the exe (G1)** between the pre-elevation check and the bootloader
  reading the exe. Needs an attacker who watches for the UAC prompt. Only
  P-6 plus an attentive technician covers it.
- **Exe changed before the first launch.** No in-app check helps; the
  non-elevated process is already the attacker's. P-6 again, and the warning
  from `IntegrityCheckRunner` if the attacker did not also remove it.
- **`PortableFix.cmd`** is not in `SHA256SUMS`. An edited launcher can start
  anything. It only matters when the technician uses "Run as administrator"
  on the cmd; the in-app button does not use it.
- **G6, the `_MEI` folder**, until tested (open question 4).
- **Everything the elevated process starts that reads user-controlled state**
  (PowerShell profiles are off via `-NoProfile`; the per-user environment is
  partly G5). Not fully audited here.
- **Write-protected sticks** remain the strongest practical defence for the
  portable case; worth a line in the README.

## 7. Open questions for the owner

1. `UserModules/` on an elevated, user-writable install: disable (proposed),
   allow after a per-session confirmation that lists them, or allow only when
   their hashes match a list the technician signed? The last needs a
   technician key and is much larger.
2. Should a technician still be able to elevate a deliberately edited catalog
   in-app (for module development), or is "start elevated from outside" good
   enough? Proposed: from outside only.
3. Setup defaults to "install for me" (`PortableFix.iss:27,38-39`), which is
   the user-writable case. Change the default to "install for all users" and
   keep "for me" as the choice?
4. Does an elevated onefile process's `_MEI` folder in the user's `%TEMP%`
   get a High integrity label that keeps medium processes out? Needs one test
   on Windows 11 (with and without Administrator Protection) before deciding
   whether `runtime_tmpdir` must move elevated.
5. On a refusal in step 1: is "re-copy the stick from the release zip" enough
   guidance, or should the app offer to download and verify a clean copy?

## 8. Decisions (December 2026)

**`UserModules/` when elevated (question 1, D13 of the Rust plan): the 1.x
rule stays.** Not loaded from a stick or a per-user install, loaded under
Program Files. Python (`module_engine.load_catalog`) and Rust
(`catalog::load_catalog_elevated`) already do this and are tested against
each other.

- "Never when elevated" closes no gap: only an administrator can write
  `Program Files\PortableFix\UserModules`, and an administrator can replace
  the exe as well.
- It would end the documented feature where it matters. Without
  administrator rights only SAFE actions run (`preflight.py`, `no_admin`), so
  a Program Files install is the only place where a shop's own repair action
  can run at all.
- Cost of keeping it: the rule has two cases, and it rests on the folder's
  default permissions. An administrator who opens the install folder to
  standard users removes the protection (for the exe too).

**Elevated update of a stick or a per-user install: the new version is still
started as administrator.** The swap script keeps the checks of PR #144.

- What remains is a DLL dropped into `App\` in the moment between the last
  listing and the start. "Restart as administrator" has the same gap, and
  wider: the files are hashed, then the UAC prompt stays open for seconds,
  then the exe starts. The app does not restrict its DLL search path either,
  so the gap stays open while it runs. Removing the smallest of these windows
  does not change what an attacker on that PC can do.
- Not restarting leaves the technician with no window after every such
  update. Starting the app without administrator rights from an elevated
  script needs a trick through the desktop shell that cannot be tested in CI
  or on the build PC. A mistake there cannot be repaired by the next update,
  because the update is run by the old version's script.
- Cost of keeping it: the gap above stays. A write-protected stick, or
  updating before "Restart as administrator", avoids it.
