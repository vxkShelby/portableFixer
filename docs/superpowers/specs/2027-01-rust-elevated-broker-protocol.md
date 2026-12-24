# Rust elevated broker: protocol and threat model (design only, phase 3 input)

Status: **design, no code.** Written in phase 2b of the Rust port
(`rust/README.md`) as the "written broker protocol, reviewed against S6"
that `RUST_REWRITE_PROPOSAL.md` section 6 requires before any broker code.
Nothing here is shipped or implemented. Section 9 lists what must be verified
on real hardware first.

Related: `2027-01-s6-elevation-design.md` (S6, gaps G1-G6),
`RUST_REWRITE_PROPOSAL.md` section 3.3 (the split), section 6 risk 9.

## 1. Goal and shape

Today "Restart as administrator" elevates the whole GUI (Python, Qt,
pythonnet, ~28 kLoC, unpacked into the user's `%TEMP%`). The broker shrinks
what runs elevated to one static Rust binary that trusts only what it
verified itself:

```
PortableFix.exe (Python + Qt GUI, medium integrity, never elevated)   = client
      |  \\.\pipe\PortableFix-broker-<128-bit random>   (one client, local only)
      v
pfx.exe --broker --pipe <name> --client-pid <pid> --nonce-file <path>   = broker (elevated by runas)
      1. verifies Data/SHA256SUMS with the compiled-in key, loads Modules/ once (--verified load)
      2. accepts only ids that exist in ITS catalog; never command text, paths or variables
      3. builds every plan itself (pfx-core plan), runs it (pfx-core exec), streams lines back
      4. shows its own consent for anything above SAFE
      5. writes audit log, ops state, undo.ps1 itself; runs undo.ps1 only on request by run id
```

Everything in steps 1-3 and 5 exists in `pfx-core` today (phases 1-2b) and
is differential-tested against Python. New code would be: the pipe server,
the framing, the consent window and the session state machine.

## 2. Process start and pairing

1. The client creates a random pipe name (CSPRNG, 128 bits, hex) and a
   random 256-bit **nonce**, writes the nonce to a new file in its own
   `%LOCALAPPDATA%\PortableFix\broker\` (user-only ACL by inheritance), and
   starts `pfx.exe --broker` with `ShellExecuteExW("runas")`, passing pipe
   name, its own PID and the nonce file path.
2. The broker (elevated) creates the pipe **first**, with
   `FILE_FLAG_FIRST_PIPE_INSTANCE` (fails if someone squatted the name),
   `PIPE_REJECT_REMOTE_CLIENTS`, `nMaxInstances = 1`, and the DACL in
   section 3. Then it reads and deletes the nonce file.
3. The client connects. The broker checks, before reading a single message:
   - `GetNamedPipeClientProcessId` == `--client-pid`;
   - the client's token user SID == the SID recorded in section 3 (the
     interactive user who started it, not the elevated account);
   - the client's image path (`QueryFullProcessImageNameW`) is
     `<app dir>\App\PortableFix.exe` and its hash is the one in the
     verified manifest (`App/PortableFix.exe`) - this makes "any process of
     the same user" unable to drive the broker without also matching the
     signed exe (residual: a same-user process can inject into the real
     client; see the threat table);
   - the first message carries the nonce (constant-time compare).
   Any failure: the broker writes an audit line and exits. One client per
   broker lifetime; a disconnect ends the broker.

## 3. Pipe security

- **DACL:** one ACE, `GENERIC_READ | GENERIC_WRITE` for the client's user SID
  (taken from the token of `--client-pid`, opened with
  `PROCESS_QUERY_LIMITED_INFORMATION` - an elevated process may open it), plus
  the broker's own SID. No `Everyone`, no `Authenticated Users`, no
  `NETWORK`. Built with `InitializeSecurityDescriptor` /
  `SetSecurityDescriptorDacl` from explicit SIDs, never from SDDL text
  assembled from input.
- **Integrity label:** medium (the client's level), so a low-integrity
  process (browser sandbox) of the same user cannot open it.
- `PIPE_REJECT_REMOTE_CLIENTS`; byte mode with our own framing
  (message mode does not give atomic writes beyond the buffer size anyway).
- Over-the-shoulder elevation (`target_user.py`): the client runs as the
  signed-in client user, the broker as the technician's admin. The DACL is
  the **client's** SID - the one that started the broker - which is exactly
  the caller and nobody else.

## 4. Framing and versioning

- Frame = 4-byte little-endian length + UTF-8 JSON object. Maximum frame
  1 MiB (largest real message: a streamed output line, at most ~64 KiB);
  longer = protocol error, connection closed.
- JSON parsed with `pfx_core::pyjson` rules (duplicate keys: last wins is
  **not** acceptable here - the broker rejects duplicate keys, unknown keys
  and wrong types; strict schema per message type).
- First message: `{"type":"hello","protocol":1,"nonce":"<hex>"}`. The
  broker answers `{"type":"hello","protocol":1,"catalog_hash":"<sha256 of
  the verified manifest body>","version":"<signed manifest version>"}`.
  Different `protocol` major = refuse. A new field means a new minor
  version; the broker ignores nothing it does not understand (strict).
- Every request carries `"seq"` (monotonic u64); replies echo it. A
  repeated or lower `seq` is refused (no replay inside a session; there is
  no cross-session replay because nonce and pipe are per process).

## 5. Messages (requests from the client)

| type | fields | broker does |
|---|---|---|
| `catalog` | - | returns module/action ids, names, risk levels of its own verified catalog |
| `check` | `action` | runs the action's check_command (read-only) |
| `items` | `action` | runs the items_command, returns item ids |
| `preview` | `action` | DRY-RUN (preview_command or the display text) |
| `run` | `action`, `items` (ids), `language` | consent (section 6) then the real run |
| `cancel` | `run_id` | `CancelHandle::cancel` (tree kill, cleanup command) |
| `undo` | `run_id` | consent, then runs `Backups/<run_id>/undo.ps1` that the broker itself wrote (hash recorded at write time, re-checked from the bytes it reads) |
| `bye` | - | ends the broker |

Replies: `line` (streamed, redacted for display as today), `finding`,
`result` (exit code, check state, run id), `error` (code + text). Not
accepted, ever: command text, script paths, PowerShell variables, a state
dir, a module root, `allow_modified_modules`, UserModules ids (S6 G2/G3).
Item ids pass `check_ids`; action ids must exist in the broker's catalog.

## 6. Consent hand-off

- SAFE actions run without a broker prompt (the client's own UI already
  asked; nothing SAFE changes the system beyond what a standard user could).
- MODERATE, DESTRUCTIVE, REQUIRES_REBOOT and every `undo`: the **broker**
  shows a consent window (its own Win32 window, in the elevated process,
  on the user's desktop) naming the action, its risk, the selected items
  and whether undo exists. The client cannot draw it or click it: UIPI
  blocks medium -> high window messages (`SendInput`, `PostMessage`), which
  is why the prompt must live in the elevated process. Default button:
  Cancel. A timeout (120 s) = Cancel.
- Batch (preset) runs: one consent listing every non-SAFE action, its risk
  and the restore point / hive backup that will be made.
- DESTRUCTIVE keeps today's rule: no hive backup = not run (`cli.py`).

## 7. How it fits S6

| S6 gap | Broker |
|---|---|
| G1 exe replaced before `runas` | **not solved** (as today): Authenticode plus the technician. The broker binary is smaller, not safer, if it can be swapped. The client-image check in 2.3 protects the other direction only. |
| G2 `allow_modified_modules` | not read: the broker reads no settings file |
| G3 UserModules | not loaded from a folder a standard user can write; under Program Files as in 1.x (decision D13, `catalog::load_catalog_elevated`) |
| G4 re-read after check | gone: `--verified` load parses the hashed bytes; scanners.ps1 copied from verified bytes into `%WINDIR%\Temp` (phase 2b `verified_scanners_copy`); undo.ps1 hash recorded when written |
| G5 `%WINDIR%` from the environment | `GetSystemDirectoryW` / `GetSystemWindowsDirectoryW` only (phases 2a/2b) |
| G6 `_MEI` in user `%TEMP%` | nothing unpacked: one static exe |

## 8. Threat model

| Attacker | Asset | Mitigation | Residual |
|---|---|---|---|
| Other local user / service | broker commands | DACL = client SID only, first-instance flag, random name, nonce | none known |
| Remote host | broker | `PIPE_REJECT_REMOTE_CLIENTS`, no network code (clippy bans sockets) | none |
| Low-integrity process of the user (sandboxed browser) | broker | medium integrity label on the pipe | none |
| Medium process of the same user (malware already running as the user) | admin rights via the broker | nonce in a user-only file, client PID + image hash check, **consent shown by the broker for anything above SAFE** | it can read the nonce file or inject into the real client before it connects; then it can run SAFE catalog actions elevated and *request* others (the user still sees the broker's consent). Same-user malware can already wait for any UAC prompt; the broker does not make that worse, but SAFE actions elevated are a real, bounded gift - review each SAFE action for "harmless when run elevated". |
| Pipe squatter (creates the name first) | client's requests, fake results | broker uses `FILE_FLAG_FIRST_PIPE_INSTANCE` and exits if it fails; client verifies the server PID (`GetNamedPipeServerProcessId`) is the process it started | none known |
| Tampered stick (Modules/, Vendor/, scanners.ps1) | elevated code | verified load, signed manifest, compiled key, verified scanners copy | G1 (the exe itself) |
| Tampered state files (ops state, items file) | undo/plan text | state values typed and validated before they become literals (`undo.rs`), ids checked | none known |
| Spoofed consent (client draws a fake window or clicks the real one) | consent | window in the elevated process; UIPI | a user who clicks "Yes" on everything |
| Replay inside a session | repeated action | `seq` monotonic, one client | none |
| Broker crash mid-run | system state | ops state written before changes (as today), undo.ps1 from what was captured | as today (Python) |

**Trusted:** the broker exe (G1 caveat), the compiled-in public key, the
Windows APIs above, the verified catalog bytes. **Not trusted:** every byte
from the pipe, the client process, the environment, `Data/settings.json`,
anything under UserModules/, files on the stick after verification.

## 9. Failure modes

- Pipe creation fails (name taken): broker exits, audit line, client shows
  "could not start the administrator part".
- Client disconnects mid-run: the run is cancelled (tree kill + cleanup),
  the audit entry and undo.ps1 are written, broker exits.
- Consent window cannot be shown (no interactive desktop, session 0):
  everything above SAFE is refused.
- Verification fails: the broker serves an empty catalog and says why;
  nothing runs.
- Audit log not writable: the run result is still returned; the failure is
  reported (as `pfx run` does today).

## 10. Audit

The broker writes the audit lines (`audit.rs`, byte-identical to Python's
`AuditEntry`) with `elevated: true`, plus new `decision` values:
`broker_consent_yes`, `broker_consent_no`, `broker_refused` (with reason),
and one `broker_session` line at start (client PID, client SID, image hash,
protocol) and end. The client never writes audit lines for broker runs.

## 11. Must be verified on real hardware before any broker code

1. `ShellExecuteExW runas` of a second exe from a **USB stick** and from a
   per-user folder: SmartScreen / Smart App Control / Defender behaviour
   for an unsigned `pfx.exe` (proposal risk 7). Without Authenticode this
   may block the whole design.
2. Over-the-shoulder elevation: the broker runs as the technician, the
   client as the signed-in user - pipe DACL with the client's SID, opening
   the client's token from the elevated broker, and the consent window on
   the client's desktop (same session, different user).
3. Windows 11 Administrator Protection (hidden admin account,
   `TypeOfAdminApprovalMode = 2`): does the elevated broker still see the
   client's process, token and desktop? Does UIPI still isolate the window?
4. UIPI really blocks `SendInput`/`PostMessage` from the medium client to
   the broker's consent window on Windows 10 22H2 and 11 24H2 (and that a
   `uiAccess` process of the user cannot be used to click it).
5. `PIPE_REJECT_REMOTE_CLIENTS` and the medium integrity label on Windows 10
   LTSC 2019 (oldest supported).
6. The job-object kill-tree (phase 2b, CREATE_SUSPENDED + assign + resume)
   with real catalog actions that start services, `msiexec`, `winget`
   (children that break away or run under services are outside any job).
7. Restore point and hive backup from the broker (COM, VSS) - both run in
   the elevated GUI today and need a broker verb each.
8. AV behaviour on the named pipe and on `%WINDIR%\Temp\PortableFix-scanners-*.ps1`.

## 12. Testing the non-elevated path in CI (review finding of phase 2a)

GitHub's Windows runners run elevated (UAC off, `runneradmin`), so the
phase-2a CI step only ever saw the refusals; the success path of a
standard user was never executed. Options considered:

| Option | Verdict |
|---|---|
| A mock of `is_elevated` | proves nothing about the real token; kept only for unit tests of the refusal logic |
| `runas /trustlevel:0x20000` (SAFER "Basic User") | **tried, does not work**: on the runner (UAC filtering off) the token still reports TokenIsElevated, so pfx refused |
| `CreateRestrictedToken` / `CreateProcessAsUser` from a test helper | real, but more `unsafe` code that is never shipped |
| **A throwaway standard local user** (`New-LocalUser` + `Start-Process -Credential`) | real non-admin token from Windows itself, no new code - **chosen** |

Implemented in `.github/workflows/rust.yml` ("pfx run / check as a standard
user"): the step creates `pfxci` (not in Administrators) with a random,
masked, CI-only password, grants it read on the checkout and modify on a
state folder, and runs as that user `pfx run os_info`, `pfx check`, a SAFE
`--apply` (`net_flush_dns`), the `user_temp` DRY-RUN (target-user detection
and %TEMP% protection on a real token) and a MODERATE `--apply` that must be
refused. It fails if pfx reported an elevated token, if a command failed, or
if Python cannot read back the audit lines Rust wrote; an `always()` step
deletes the user. Limitation: this is a plain standard user, not a UAC
split token of an admin, so the over-the-shoulder and Administrator
Protection cases stay in section 11.
