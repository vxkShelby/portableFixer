<p align="center">
  <img src="docs/logo.png" alt="PortableFix" width="120">
</p>

<h1 align="center">PortableFix</h1>
<p align="center"><i><a href="README.md">Slovenská verzia / Slovak version</a></i></p>

<p align="center">
<a href="https://github.com/vxkShelby/portableFixer/actions/workflows/tests.yml"><img src="https://github.com/vxkShelby/portableFixer/actions/workflows/tests.yml/badge.svg" alt="Tests"></a>
<a href="https://github.com/vxkShelby/portableFixer/releases/latest"><img src="https://img.shields.io/github/v/release/vxkShelby/portableFixer" alt="Latest release"></a>
<a href="https://github.com/vxkShelby/portableFixer/releases"><img src="https://img.shields.io/github/downloads/vxkShelby/portableFixer/total" alt="Downloads"></a>
<a href="https://github.com/vxkShelby/portableFixer"><img src="https://img.shields.io/badge/platform-Windows%2010%20%7C%2011-0078D6" alt="Platform"></a>
</p>

A portable diagnostic and repair tool for Windows 10/11, meant to run
from a USB stick. Python 3.12 + PySide6 GUI, actions run through
PowerShell.

## Screenshot

![PortableFix screenshot](docs/screenshot-en.png)

## Quick start

1. Copy the whole folder to a USB stick (or run directly from disk).
2. Run `PortableFix.cmd` (or `python main.py` in dev).
3. Without admin rights the app runs in diagnostics-only mode; the
   **Restart as Administrator** button unlocks full access.
   On the first start a wizard asks for the language and the view (Home
   or Technician mode), then a card with getting-started tips opens on the
   Dashboard. Bring the card back with ⚙ > **Help - getting started**.
4. Check the actions you want, verify them in **Preview only (DRY-RUN)**
   mode (on by default), then switch to **Apply changes** at the top and
   run for real.

## Modules

| Module | Category | Contents |
|---|---|---|
| M01 | Diagnostics | System info (OS, HW, disks, processes...), crash triage (stop codes, WHEA, reliability history, crash dumps), keyboard layouts and system locale (sign-in screen, beta UTF-8) |
| M02 | Cleanup | Temp files, cache, recycle bin, Windows Update cache... |
| M03 | Repair | Disk: SMART, disk health verdict, NTFS scan/SpotFix, TRIM, chkdsk on restart |
| M04 | Repair | System integrity: DISM, SFC, AppX, WMI, Xbox app and Gaming Services report |
| M05 | Repair | Windows Update: service/cache reset, DLL re-registration, detection, Windows 10 ESU status (Consumer ESU ends 2027-10-12), install failure code triage, why the new version is not offered (safeguard hold, target version), Windows Update policy leftovers (report and clear with a backup, refuses on a managed PC) |
| M06 | Repair | Network: DNS, hosts, DHCP, Winsock, TCP/IP, blocked SMB guest access to shares (event 31017) |
| M07 | Diagnostics | Autostart: Run registry keys, Startup, tasks, services, WMI, IFEO backdoors, unquoted service paths, inventory without Microsoft entries (signature, SHA256) |
| M08 | Security | Defender, firewall, UAC audit + quick scan, WPBT disable, why the Windows Hello PIN does not work (read only) |
| M09 | Repair | Tuning: power plan, visual effects, End Task, Sticky Keys, classic context menu, HAGS, Game DVR (registry tweaks whose undo restores the exact previous state), Storage Sense (report and monthly cleanup with exact undo), gaming: anti-cheat readiness (TPM, Secure Boot, VBS), gaming settings report (Game Mode, HAGS, VRR, refresh rate), memory integrity off (lowers security, not in "Select all") |
| M10 | Diagnostics | Drivers: problem devices (+ restart), third-party drivers, network/GPU, graphics driver resets (TDR, event 4101), backup/restore |
| M11 | — | Reporting (HTML report after every batch, not a catalog) |
| M12 | Diagnostics | Online: layered connectivity test, DNS, proxy |
| M13 | Cleanup | Debloat: telemetry, scheduled tasks, Fast Startup, Explorer ads, Recall/Click to Do, activity history, location, Spotlight, feedback |
| M14 | Repair | Printing: printers, drivers and their classes (WPP), PrintBRM backup, SMB/NAS compatibility, offline/ghost printers, spooler reset |
| M15 | Repair | Boot/platform: BCD, TPM, Secure Boot, Secure Boot 2023 certificate verdict (2026-10-19 deadline), WinRE and Quick Machine Recovery readiness, BitLocker, Safe Mode, F8 recovery, system (EFI) partition free space, re-enable the Secure Boot servicing task, prevent automatic device encryption |
| M16 | Repair | Office: version/channel, licence and activation (at most the last 5 product key characters), new vs. classic Outlook, Outlook add-ins, OST/PST, quick/full repair |
| M17 | Repair | Browsers: extensions, policy, homepage hijack, profile reset |
| M18 | Repair | Back up user folders (Desktop/Documents/Pictures/Favorites), backup to another drive with a SHA-256 manifest and verification, guided restore of a backup made on another PC, backup of Wi-Fi profiles and the Windows OEM key and a report of the BitLocker and OneDrive state before a reinstall, turning System Protection on, files OneDrive cannot sync (reserved names, long paths) |
| M19 | Repair | Windows optional features: overview, .NET 3.5, PowerShell v2, Sandbox |
| M20 | Repair | Software updates via winget: list, outdated software, update all, Visual C++ and DirectX runtimes (report, Visual C++ v14 install) |
| M21 | Repair | Hardware sensors: PawnIO status/install (CPU temp/clock via LibreHardwareMonitor), battery wear (verdict), RAM test at next restart and its result, CPU speed limited by firmware (event 37) |
| M22 | Cleanup | Deep cleanup: orphaned uninstall entries, duplicate files, broken shortcuts (.lnk), secure free-space wipe |
| M23 | Antivirus | Microsoft Defender: status, threat history with a verdict, signature update, quick/full/offline scan, exclusions, PUA protection, Controlled folder access and ASR rules (report of blocks with signer) |
| M24 | Antivirus | Second opinion: AdwCleaner, Microsoft Safety Scanner and Kaspersky KVRT - a scan without cleaning, started only with a verified signature; removing what was found is a separate DESTRUCTIVE action |
| M25 | Diagnostics | Sleep and wake (read-only): what woke the PC last (`powercfg /lastwake`), wake timers, devices allowed to wake the PC, what keeps it awake (`/requests`), Modern Standby state and the Sleep Study report. powercfg's text is shown as Windows prints it; success is judged by the exit code |
| M26 | Repair | Repair tools: in-place repair readiness (edition, build, free space, Windows Update services, unrepaired corruption in CBS/DISM logs, guided steps - nothing downloaded), full network reset (`netcfg -d`, configuration saved first, restart needed), icon cache rebuild, boot repair guidance (`bcdboot` steps, never run automatically), OneDrive client reset (`onedrive.exe /reset`, full resync; from an elevated PortableFix it only prints the command) |

## Technician features

- **Home mode** (⚙ Settings > *General* > *Home mode - safe actions only*): shows only SAFE
  actions, without the program uninstaller and the job forms. Turn it off
  to get the full technician view back.
- **What is not working?** The box on the Dashboard: type what the client
  said ("Outlook does not open", "no internet", "slow startup", Slovak or
  English) or paste an error code (`0x80073712`) and the 3 closest problems appear with a *why* line. **Select
  diagnostics** ticks the SAFE diagnostics, **Diagnostics + fixes** the
  related fixes too; nothing changes until the technician presses **Apply
  selected** and approves everything above SAFE in the review. The map is
  `Modules/symptoms.yaml`.
- **Presets:** built-in (Quick clean, Full diagnostic, Privacy debloat) and
  **custom** ones - select actions, click **+ Save selection**, name it.
  Custom presets are written to `Data/settings.json` immediately (not only
  on exit), travel with the USB drive and are deleted via right-click.
- **Dashboard:** instead of a numeric score, **health per area** (Disk,
  Crashes, Security, Updates, Battery, Startup, Hardware and drivers): OK /
  Attention / Critical / Unknown, the reasons below it (what the diagnostic
  actually found) and, at each problem, a **Fix: ...** button (**Preview the
  fix: ...** in preview mode) that goes through the same review as Apply. Verdicts come from
  structured findings (`PFJSON:{"findings": [...]}` in an action's output),
  decided on values that do not depend on the Windows language (enum names,
  `display.inf`, bcdedit's exit code), not on text matching. Also
  per-category recommended-fix counts and **recent runs on this PC** with a
  link to each report - on a repeat visit to the same client you see right
  away what was done last time.
- **Item selection:** an action with an `items_command` (e.g. *Disable
  selected autostart entries*) lists its items first and the technician
  ticks the ones to act on (nothing is ticked beforehand). The chosen ids
  reach the command through a file, never pasted into the command text, and
  must pass a strict format check; the audit records the exact ids and
  `undo.ps1` gets one step per changed item.
- **"Already set":** actions with a state check (m08, m09, m13) show an
  *already set / not set* chip when their category opens. A real run skips
  an action that is already in place and records the skip in the audit and
  the report; at the next visit the report lists what Windows turned back
  and what is new in autostart.
- **Headless (CLI):** `PortableFix.exe --preset <name|file.json> [--live]
  [--out dir] [--accept-risk MODERATE|DESTRUCTIVE] [--job-client X]
  [--language sk|en]` (`--help` prints the usage). The exe is a windowed
  app, so cmd and PowerShell do not wait for it: run it as
  `start /wait "" PortableFix.exe --preset ...` (then `%ERRORLEVEL%`) or
  `(Start-Process .\PortableFix.exe -ArgumentList '--preset','quick_clean' -Wait -PassThru).ExitCode`.
  Output is UTF-8 when redirected to a file. A quoted `--out` path must
  not end in a backslash: Windows reads `\"` as an escaped quote, so
  `--out "C:\My Reports\"` swallows the closing quote - write
  `--out "C:\My Reports"` (or double the last backslash). DRY-RUN by default; a live run without `--accept-risk` allows SAFE actions
  only and refuses up front when the preset holds anything riskier or the
  pre-flight check finds a blocker. Same audit log, restore point,
  `undo.ps1` and report as the window; the registry hive backup is always
  saved before the first DESTRUCTIVE action (there is no one to ask), and
  when it fails the DESTRUCTIVE actions are skipped. `--export-preset <name> <file.json>`
  saves a preset to a file; the file may also carry `"items"` (item ids for
  per-item actions). Exit codes follow Tron: 0 OK, 1 error, 2 warning
  (something was skipped, or a diagnostic found a problem), 3 unsupported
  Windows, 4 restart pending (a live run refused by the pre-flight check,
  or an action that needs one succeeded), 5 running from %TEMP%.
- **For scripts:** `--list-actions` prints every action (id, risk, module,
  name); `--symptom "<text or error code>"` prints what the *What is not
  working?* box shows: the closest problems, their diagnostics and fixes. It
  runs nothing and exits with 2 when nothing matches. Both also work while
  the PortableFix window is open (not during an update). `--json` with any
  command prints one JSON object at the end instead of text (`exit_code`,
  `messages` and, by command, `actions`, `symptoms` or `run_id`, `dry_run`,
  `results`, `findings`, `report`). The PortableFix window must be closed,
  otherwise the command ends with exit code 1 and plain text.
- **Custom actions (`UserModules/`):** catalogs in
  `UserModules/<id>/actions.yaml` (same format as `Modules/`) load next to
  the built-in ones, carry a **custom** badge in the window and the report,
  and are never changed or removed by an update. They cannot override a
  built-in module or action id. An `undo_command` must name programs that
  are not part of Windows by full path: `undo.ps1` looks for programs in the
  Windows folders only and for PowerShell modules in Windows and Program
  Files only, not in `PATH`. As administrator, PortableFix loads them
  only from an install for all users (Program Files), where only an
  administrator can write. From a USB stick or a per-user install they are
  not loaded as administrator (any program on that PC could have written
  them) and the app says why; without administrator rights they load
  everywhere.
- **Signed catalog:** `Data/SHA256SUMS` (the hashes of `App/`, `Modules/`,
  `Vendor/`) carries an ed25519 signature by the release key (the public
  key is built into `portablefix/signing.py`). At startup the packaged app
  checks the signature and the hashes and does **not load** a built-in
  module whose files do not match (with a missing or unsigned
  `SHA256SUMS`, one of another version, or a change in `Vendor/` or `Modules/symptoms.yaml`, no
  built-in module at all; the `Vendor/` DLLs and fonts are then not loaded
  either; a symlink/junction there or a file that cannot be read counts as
  a change). `UserModules/` is not blocked by this check. Whoever edits the
  catalog on purpose puts `"allow_modified_modules": true` into
  `Data/settings.json` by hand (the integrity warning still shows; as
  administrator from a USB stick or a per-user install the setting is
  ignored). Run from source
  (`python main.py`) nothing is blocked.
- **Engine:** actions run through `App\pfx.exe` (Rust). To use the previous
  Python engine, put `"rust_engine": false` into `Data/settings.json` by hand.
- **HTML report:** in the app's language, with a failed-actions summary
  (links straight to the details), a per-module/category overview, filters
  (all / failed only / changes only) and search. **Print / save as PDF**
  gives a clean white printout for the client. The report is a single
  self-contained file that needs no internet. Its **Safety log** lists
  restore points (one made by the uninstall, registry-leftover or winget
  panel names every program it guarded, all of them when several were
  selected - it never passes for the batch's restore point), the registry backup, refused protected programs and
  "continued while the program was running" answers.
- **Client package:** the **Save client package** button (in the batch
  summary and on every run in the history) saves a single
  `PortableFix_<PC>_<run-id>.zip` with the HTML/JSON report, the audit log,
  `undo.ps1` (if any) and a short README (SK+EN) on using the undo script
  safely - ready to email or archive. It holds only that one run's files
  (never `Data/settings.json` or other runs).
  The **Include Windows diagnostics** option (off by default, never
  remembered) runs Windows' built-in reports when saving and adds
  them in a `diagnostics/` folder: `msinfo32 /nfo` (without Loaded Modules), `systeminfo` (CSV),
  `powercfg /batteryreport` (laptops only, skipped on a desktop),
  `dxdiag /t`, `winget export` (when winget exists), critical and error
  events of the System and Application logs from the last 7 days
  (`wevtutil epl`), `driverquery /v` and `ipconfig /all`. It runs in the
  background with progress in the status bar, every report has its own
  timeout, and a failed or hung report never fails the package - it is
  only noted in `diagnostics/README.txt`. Nothing is anonymized: the
  README (SK+EN) describes every file and warns that it contains personal
  data (computer name, user names, network configuration). In DRY-RUN the
  diagnostics are still collected (the commands only read) and the
  console and README say so. `powercfg /energy` is left out on purpose -
  it takes a minute and adds little.
- **Job window** (**Job…** in the top bar, Ctrl+J): the Job tab holds the
  client / job number and a note - shown in the report header with the
  technician name. The name (remembered) is set in ⚙ Settings > *Technician
  and company*; the tab shows it with a *Change in Settings…* button.
- **Redact for the client** (switch in ⚙ Settings > *Technician and
  company*, off by default, remembered): the report (HTML and JSON) and the client
  package's text files (`report.html`, `report.json`, the `audit_log.jsonl`
  copy, README) replace user names in paths (`C:\Users\<user>\`) and
  this PC's profile names and the target user's account name (also
  `AzureAD\JanNovak`) anywhere else (e.g. `PC\Jan Novak`), the account
  of a labelled `DOMAIN\user` value (`Owner : CONTOSO\<user>`), the
  server of a UNC path (`\\<pc>\share`), IPv4/IPv6 (also in printer ports
  such as `IP_<ip>`) and MAC addresses, serial numbers and machine IDs
  (BIOS, disks, Service Tag, UUID, MachineGuid, IMEI), product-key
  fragments (`XXXXX-XXXXX-…`, `PartialProductKey`), Wi-Fi network
  names (SSID, also the `NetProfile.Name` line), AD domains and DNS
  suffixes (`Domain : …`, WORKGROUP stays), e-mail addresses, the
  DHCPv6 DUID, passwords and tokens in command lines and URLs (`--password`,
  `/pass:`, `password=`, `?token=`, `sig=`, `Bearer …`, `http://user:pw@`), the
  machine part of account SIDs (also Entra `S-1-12-1-…`) and the local account names with markers
  such as `<ip>` or `<serial>`, and the computer name with `<pc>`. The job
  details stay. Versions with a part above 255
  (`10.0.26100.1`) or with a label (`Version : 2.0.0.0`, a `DriverVersion`
  table column), hashes and GUIDs are left alone, and so are loopback,
  masks and public DNS (8.8.8.8, 1.1.1.1). Redaction is best effort: it goes
  by labels and value shapes, so check the report before it leaves. An unlabelled short four-part
  number (`driver 10.1.18.2`) becomes `<ip>`. The report says so visibly at the top ("Redacted
  for the client") and its JSON has `"redacted": true`. That redacted copy
  is written as `Reports\pc_<run>_client.html/.json`; the technician's own
  `Reports\<computer>_<run>.html/.json` stays full and unredacted (history
  reads it) and is never put into a package or diagnostics export. Masking
  happens only when the client copy and the package are written - the audit
  log and `undo.ps1` on the stick are never changed. In the package's copy of
  `undo.ps1` the same data is masked in the commands too, so that copy is for
  reading only and stops at once when run; undo with the original on the
  stick. Windows' built-in reports
  in `diagnostics/` are not redacted, and `diagnostics/README.txt` says
  so. It masks by the shape of a value and the English property name
  (`SerialNumber`, `SSID`) - not a guarantee: a value printed without
  such a label (e.g. in a table column) can remain.
- **Intake / hand-over** (two more tabs of the Job window, all
  optional): the Intake tab - reported problem, physical condition (text
  and checkboxes: scratches, cracked screen, missing keys, liquid damage),
  accessories received, data backup (requested by the client, or a
  waiver - the client declines it and accepts the risk of data loss) and
  how the password was handled (not needed / given by the client /
  reset). There is no field for the password itself and it is never
  recorded. The Hand-over tab - Wi-Fi, sound, camera, keyboard, USB,
  charging, display, microphone and touchpad / mouse: Pass / Fail / N/A, who the PC was handed to and
  when. Each save with a change goes into the audit log as a `_system`
  event (`intake`, `outtake`); the report (HTML and JSON, in the report's
  language) shows the latest save in the "Intake" and "Hand-over"
  sections. The hand-over is usually filled in after the last batch, so
  a save with a change rewrites the run's report at once (and with it
  the handoff package); before the first batch, its end writes it.
  Redact for the client covers the form text too; the name the
  PC was handed to stays, like the job details.
- **Work time:** every batch logs how long it ran (`batch_duration`) and
  the report shows the total for the whole run (DRY-RUN batches repair
  nothing, so they are left out). The Job tab
  also has an optional manual timer (Start / Stop); its start and stop go
  into the run's audit log, so it survives a restart of PortableFix
  within the same run. The report shows it next to the batch time (not
  added up - the timer usually runs through the batches too); a running
  timer counts up to the moment the report is written. A start or stop
  after the last batch rewrites the report.
- **Report branding** (in ⚙ Settings > *Technician and company*,
  remembered, all optional): company, company ID (IČO), contact and a logo in the report
  header. The logo (PNG or JPEG, at most 256 KB) is checked by the file's
  first bytes, not its extension, and copied into `Data/settings.json` as
  base64 - the report stays one self-contained HTML file. An invalid logo
  is refused with the reason and not saved. Redaction leaves the branding
  as it is.
- **Batch-finished notice:** when the window is in the background (e.g.
  during a long DISM/SFC run) the taskbar entry flashes and a system
  notification shows the OK/failed counts.
- **Keyboard shortcuts:** F5 run, Ctrl+A select the actions on the page, Ctrl+F search, Esc
  clear search, Ctrl+S save preset, Ctrl+J Job window, Ctrl+L switch language, F6 / Shift+F6 next /
  previous part of the window, Right arrow in an action row for its preview
  and details, F1 overview.
- **Program uninstaller and winget updates:** these panels respect DRY-RUN
  (they only print the commands), ask before changing anything, and every
  program, package and deleted leftover registry entry (backed up to
  `%ProgramData%\PortableFix\<run-id>\*.reg` first) is written to the audit log. A real
  uninstall, update or leftover cleanup first creates a restore point
  (just like a batch, including the question when it fails). While a
  batch of actions runs, the panels start no real uninstall or update
  (two restore points at once would overwrite each other's throttle
  setting), and when DRY-RUN is switched on while the restore point is
  being made, the change is no longer made. When a
  program to uninstall or update is running right now (matched by the
  path of its executable), the panel names it and asks to close it:
  Retry checks again, Ignore continues (logged), Cancel changes nothing.
- **Silent uninstall and two queues:** the uninstaller detects the
  installer type from the registry Uninstall entry. MSI
  (`WindowsInstaller=1` or `MsiExec` in the command) is removed with
  `msiexec.exe /x {GUID} /qn /norestart /l*v <log>` (the product code
  must match a strict GUID pattern, `MsiExec /I` never runs, the log
  goes to `Logs/<run-id>_msi/`). Inno Setup (`unins000.exe` or its
  "Inno Setup: …" values) gets `/VERYSILENT /SUPPRESSMSGBOXES
  /NORESTART`, NSIS (`Uninstall.exe` with the NSIS header, or NSIS
  named in the entry) gets `/S`. Otherwise the vendor's
  `QuietUninstallString` is used, and only then the interactive
  `UninstallString`. The command is started without `cmd.exe`, and the
  uninstaller gets the registry's arguments exactly as written (e.g.
  `-f"…"`, `"…dll",Entry`, `PROP="…"`); a system program named without
  a path (`rundll32`, `cmd`) is taken from `System32`, not from the USB
  stick. For an `.exe`, characters like `&` from the registry therefore
  run nothing. A `.bat`/`.cmd` or `cmd` command whose arguments contain
  `& | < > ^ %` is not run at all (cmd.exe would act on them) - such a
  program has to be uninstalled by hand. The confirmation and DRY-RUN show which queue each program
  is in: interactive ones run first, one at a time and with no time
  limit (the technician clicks through them), the silent ones then one
  at a time with a 5-minute limit. msiexec exit codes are read
  correctly: 1605 (product no longer installed), 1641 and 3010
  (uninstalled, restart needed) are successes with a note (1641 and
  3010 also from a vendor's quiet command, e.g. WiX Burn), and 1618
  (another installation is running) tells you to retry and keeps the
  program in the list. The NSIS uninstaller deliberately runs without
  `_?=`: it copies itself to %TEMP% and finishes in the background, so
  the program may leave the list a little later (with `_?=` it would
  wait, but leave its folder and `Uninstall.exe` behind).
- **Protected programs:** the uninstaller refuses to remove graphics,
  audio and chipset drivers (NVIDIA, AMD, Intel, Realtek), the WebView2
  runtime, Windows components (Store, winget, Windows Security) and the
  installed PortableFix itself. The row shows a "protected" marker with
  the reason and cannot be ticked. The list is deliberately short:
  antivirus, RMM agents or Visual C++ runtimes are routinely replaced by
  technicians and are not protected. Matching uses the publisher, the
  product name and the registry key, never translated text.
- **The winget panel never fakes "all up to date":** when winget is
  missing or cannot start (no App Installer, not registered for this
  account, missing dependencies) the panel says so, with a hint on what
  to do. A failed check shows winget's exit code in hex (e.g.
  `0x8A15004B`) and, for broken sources, points to the "Reset package
  sources (winget)" action. The list is read independently of the
  Windows display language - through the Microsoft.WinGet.Client module
  when it is installed, otherwise from the `winget upgrade` table by its
  structure rather than its (translated) column headers. If a row of
  that table cannot be read, the panel lists the rest and says the list
  is incomplete. A winget that
  is not on PATH (e.g. in an elevated session) is still found in the
  WindowsApps folder.
- **Crash triage (M01):** four read-only actions to run before any
  cleanup. *Crash triage* scans 90 days of the System log (BugCheck
  1001, Kernel-Power 41, EventLog 6008) and lists every crash with its
  stop code and parameters, the dump path, and the name and probable
  cause from a built-in table of the ~35 most common codes. The summary
  per stop code counts crashes, not events: events within 10 minutes of
  each other (at most one of each kind) are one crash. *WHEA
  hardware errors* summarizes 30 days of PCI Express, processor and
  memory errors by component and count. *Reliability history* shows the
  1-10 stability index with its trend and the top failing programs.
  *Crash dump evidence* lists Minidump, MEMORY.DMP and LiveKernelReports
  with size and date and says for each file whether the "System crash
  dumps" cleanup deletes it (it cleans only the default Windows
  locations, not a custom CrashControl folder, and those are always scanned) - copy them off first. Everything is read from event IDs, provider
  names, event XML and CIM classes, never from translated message text,
  so it works in any Windows display language. Crash triage and WHEA
  hardware errors are also part of the Full diagnostic preset.
- **Browsers, every profile (M02, M17):** *Browser caches* cleans every
  profile (Default, Profile N, Guest Profile... - every folder in
  `User Data` holding a `Preferences` file) of Chrome, Edge, Brave,
  Vivaldi, Opera and Opera GX (Opera keeps its profile directly in
  `%APPDATA%\Opera Software\Opera Stable`, extra profiles in
  `_side_profiles` and the HTTP cache under the same path in
  `%LOCALAPPDATA%`) plus every Firefox profile. It empties only `Cache`,
  `Code Cache`, `GPUCache`, `Service Worker\CacheStorage` and
  `ScriptCache` - never cookies, passwords, history, bookmarks or
  extensions. A running browser is skipped and named (never closed), no
  junction or symlink is followed, and the MB freed is reported per
  profile; DRY-RUN lists what would be cleaned. *Browser extensions
  report* and *Homepage/search hijack check* (now also showing the search
  URL and startup pages) use the same profile list, so a hijack in
  "Profile 2" or in Brave is no longer missed. *Reset Chrome/Edge profile*
  no longer closes the browser: while it runs the action refuses and
  changes nothing - closing it would lose the client's open tabs and
  unsaved forms.
- **Battery and RAM (M21):** *Battery wear* (SAFE) reads
  `powercfg /batteryreport /XML` into a temporary file in `%TEMP%` and
  deletes it right away. For each battery it lists the design and full
  charge capacity, health in % and the cycle count. Verdict: GOOD above
  80 %, CAUTION 60 - 80 %, REPLACE below 60 %. With several batteries
  the worst one decides. A desktop gets NO BATTERY, firmware without
  capacities UNKNOWN; a full charge capacity of 0 next to a valid design
  capacity often means a dead battery, and the output says so.
  *Schedule RAM test at next restart*
  (REQUIRES_REBOOT, not in "Select all") does what mdsched.exe does,
  without its dialog: `bcdedit /bootsequence {memdiag}` sets a one-time
  boot into the Windows Memory Diagnostic. **The PC is not restarted** -
  you restart it when it suits the client. The rest of the batch does
  not wait for the test. It reports success only when the `{memdiag}`
  entry exists, bcdedit exits 0 and (when the BCD hive is readable) the
  one-time sequence really holds the `{memdiag}` GUID. Undo cancels a
  test that has not run yet. *RAM test result* (SAFE) reads the last
  result from the System event log by the event IDs of the
  `Microsoft-Windows-MemoryDiagnostics-Results` provider (1101/1201 no
  errors, 1102/1202 errors, 1103 cancelled, 1104 not completed), with
  the date and a PASS / FAIL / INCOMPLETE / NEVER RUN verdict. Nothing is
  read from translated text.
- **Microsoft Defender (M23):** *Defender threat history* (SAFE) lists
  the detections of the last 90 days (with a 30-day count) - threat
  name, severity, status, action taken, affected files, time - and the
  current protection state (real-time protection, tamper protection,
  signature age, engine and product versions, last quick and full scan)
  with one `VERDICT:` line (OK / WARNING / ATTENTION / NOT ACTIVE / NOT
  AVAILABLE). *Full scan* runs as a background job and prints progress
  every minute; it usually takes 1-3 hours and the action limit is 8
  hours. *Offline scan* (REQUIRES_REBOOT, not in "Select all") updates
  signatures, shows the BitLocker recovery key ID and then **restarts
  the PC immediately** into Microsoft Defender Offline. In a batch it
  always runs last, after the report and `undo.ps1` are written (see
  *Batches across a restart*); save all open work before a real run. *Enable PUA protection* saves the previous
  value to `%ProgramData%\PortableFix` (an administrators-only folder)
  and undo restores it. When another antivirus has replaced Defender,
  the actions detect it from `Get-MpComputerStatus` (AMRunningMode,
  service flags, error HRESULTs), never from translated text: the scans
  and the PUA change refuse with a non-zero exit and an explanation, and
  the threat history reports a NOT ACTIVE verdict - or ATTENTION when
  Defender still recorded threats that were not removed or are still
  active.
- **Windows 10 ESU (M05):** *Windows 10 ESU - status and verdict* (SAFE)
  reads the Consumer ESU enrollment state (`ESUEligibility` and
  `ESUEligibilityResult` in both HKCU and HKLM; numbers outside the
  publicly known decoding print as Unknown), the age of the last
  cumulative update from the servicing stack (RollupFix packages, with
  the Windows Update history as fallback; more than 45 days = unpatched),
  whether the 0patch agent is installed and the build with UBR. The date
  alone is not enough - a reinstall, reset or repair upgrade installs the
  October 2025 update with a fresh date - so build 19045 with a UBR of
  6456 or lower (the last public update, 2025-10-14) is never PATCHED: no
  ESU update ever arrived. The
  `VERDICT:` line (OK / ACTION NEEDED / PATCHED / UNPATCHED / UNKNOWN /
  NOT APPLICABLE) is followed by the options: upgrade to Windows 11, ESU
  (Consumer ESU ends on 2027-10-12 per Microsoft) or a new PC. On
  Windows 11 it says that ESU does not apply.
- **Storage Sense (M09):** *Storage Sense - settings report* (SAFE)
  decodes the `StoragePolicy` values in HKCU (on/off, cadence, temporary
  files, Recycle Bin, Downloads and their day limits; undocumented values
  print as unknown) and the policies that override them. *Storage Sense -
  turn on monthly cleanup* (MODERATE) sets a monthly run, deletion of
  temporary files and of Recycle Bin files older than 30 days, and leaves
  Downloads off - the PC stays clean after the technician leaves, with no
  agent at all. The exact previous values (type, value and whether they
  existed) go to `%ProgramData%\PortableFix\storage_sense_backup_<SID>.json`
  and undo restores them exactly, deleting values that did not exist
  before; without the backup, undo refuses to run. Running it again within 12 hours - or later, while the
  values are still the ones PortableFix set - keeps
  the same user's first backup, so undo still returns the original state. **HKCU is the hive of
  the user PortableFix runs as** - both actions (and the ESU check) print
  that user's name and SID and warn when a different user is signed in
  (the technician elevated with their own account).
- **Printing (M14):** *Printer driver classes and WPP readiness* (SAFE)
  lists for every driver its type (Type 3 / Type 4), version, maker,
  isolation and the printers using it. For every printer it shows the port
  (monitor, address) and whether it is ready for Windows Protected Print,
  i.e. uses the inbox IPP class driver (Mopria) or Microsoft Print To PDF -
  Microsoft-provided drivers for specific devices (PCL6 class drivers,
  Generic / Text Only) stop working under WPP. A `VERDICT:` line says how
  many printers are not ready and how many of them depend on third-party
  drivers - those get security fixes only from July 2027. *Back up printers, drivers and ports (PrintBRM)*
  (MODERATE) saves everything with `PrintBrm.exe -B` to
  `%ProgramData%\PortableFix\printer_backups\<date_time>.printerExport`
  (an administrators-only folder) and prints the restore command
  `PrintBrm.exe -R -F <file>`. There is no automatic undo - the technician
  runs the restore. Run it before removing drivers or resetting the print
  system. *SMB and print sharing compatibility* (SAFE), for an old NAS or
  shared printer that stopped working, reports SMB1 (client and server),
  required signing, guest logons, print RPC protection
  (`RpcAuthnLevelPrivacyEnabled`, RPC policies) and driver installation
  from print servers. It explains what an old device needs for each, and
  a SECURE / WEAKENED verdict says whether any protection is relaxed
  (WEAK DEFAULT: nothing was relaxed, but the guest logon default before
  Windows 11 24H2 is weaker than recommended). It
  changes nothing and never lowers security. When the Print Spooler is
  not running, the driver report and the backup fail with an explanation
  and the SMB report says so. Everything is read from cmdlets, the
  registry and exit codes, never from translated text.
- **Client data backup to another drive (M18):** *Back up user data to
  another drive* (MODERATE, not in "Select all") copies the current
  user's Desktop, Documents, Pictures, Downloads and Favorites (also
  when redirected into OneDrive) and Chrome, Edge, Brave and Firefox
  bookmarks to the drive PortableFix runs from, into
  `PortableFix_Backups\<COMPUTER>_<time>\Files`. There is no picker:
  the destination is the drive of the process's current folder, which the
  packaged app sets to its own root at startup - so run PortableFix from the
  external drive. The action refuses the system drive, another
  partition of the same physical disk, a path without a drive letter
  and a drive without enough free space (estimate + 256 MB). It copies
  with `robocopy /E /COPY:DAT /R:1 /W:1 /XJ /XA:O` (never walks into a
  junction, never downloads online-only OneDrive files) and treats exit
  codes 0-7 as success, 8+ as failure. It then writes
  `manifest-sha256.csv` (relative path, size, SHA-256), prints the
  manifest's own SHA-256 into the report and stores the run result in
  `backup-status.txt`; when the manifest holds fewer files than the
  estimate it prints a WARN (robocopy may have left out a folder
  silently). Nothing at the source is deleted. The profile
  backed up is that of the account the app runs under. *Verify backup
  on another drive* (SAFE) re-hashes this PC's newest backup and lists
  missing, changed and unreadable files with an OK / FAIL verdict; with
  no backup to check (NO BACKUP) it also exits with an error. *List
  existing backups* also shows the backups on the PortableFix drive.
  The backup is not encrypted, and a file over 4 GB does not fit on
  FAT32 (the backup ends INCOMPLETE). The same-disk check cannot see
  through a SUBST drive letter or a mounted VHD(X) stored on the system
  drive.
- **Autostart without Microsoft entries** (M07, SAFE): one inventory of
  every autostart location - Run/RunOnce, Startup, scheduled tasks,
  services and drivers (ServiceDll for svchost), Winlogon, AppInit_DLLs,
  LSA packages, print monitors, Winsock, BootExecute, IFEO and Active
  Setup. For each entry it finds the real file (quotes, arguments,
  `rundll32 x.dll,Entry`, `%variables%`, System32 paths) and reads its
  Authenticode signature with the signer, SHA256 and last write time.
  Entries signed by Microsoft are hidden (a valid signature whose
  certificate and issuer both belong to Microsoft, or `IsOSBinary`); IFEO
  redirects, script hosts and launchers (powershell.exe, cmd.exe,
  wscript.exe, conhost.exe...) and WHQL-signed third-party drivers are
  always shown; rundll32, regsvr32, msiexec and similar hosts are shown
  when their arguments point to a file outside the Windows folder or to
  the network (the note names the file and its signature). 32-bit
  AppInit_DLLs and Winsock entries are looked up in SysWOW64. The rest is listed with a stable `AR-xxxxxxxxxxxx`
  ID (a hash of location, name and command), invalid signatures and
  unsigned files first, then missing files, with counts per category and
  a `SUMMARY` line. Each file's signature is checked once and files over
  200 MB are not hashed. An unsigned file in the Windows folder may be
  catalog-signed when the CryptSvc service is not running - the entry
  says so. Changes nothing. Disabling is the **Disable selected autostart
  entries (reversible)** action: Run values move to a
  `PortableFix\AutorunsDisabled` key, scheduled tasks outside `\Microsoft\`
  are disabled and third-party services set to Disabled (their original
  start type, delayed start included, is kept) - each with an exact inverse
  in `undo.ps1`.

## Safety mechanisms

- **Signed-in user's profile:** when the technician elevates with their
  own admin account (the client stays signed in), PortableFix runs as a
  different account than the one that owns the desktop. At start it
  compares the owner SID of `explorer.exe` in its own session (over RDP
  that is the RDP session, not the console; without explorer the WTS
  session user decides) with the SID of its own process. When they
  differ, a strip under the top bar says "User settings will go to the
  profile of <user> (signed in), not the technician's profile". Every
  action gets `$__pfUserHive` (`Registry::HKEY_USERS\<SID>`, the own
  account's hive when nothing differs) and `$__pfUserSid`. The M13
  actions that change user settings (Start suggestions, web results,
  Copilot, advertising ID, Explorer ads, the reinstall block, Recall)
  write to that hive, and the M07 autostart actions read (Run, Winlogon,
  the user's Startup folder) and disable from it; so do the M12 proxy
  reset and its check, M08 *restore Task Manager and Regedit*, the M16
  add-in and Outlook-profile actions, the M17 browser actions and M09
  *Storage Sense*; run on their own outside PortableFix they use
  `HKCU:`. The M02 per-user cache and temp actions (user temp files,
  browser and third-party app caches, shader cache, thumbnail cache)
  refuse to run when the signed-in user differs from the elevated
  account - they would only empty the technician's caches and report
  success; the WER report clean-up then clears only the machine-wide
  reports. If the user has signed out meanwhile (hive not loaded), the
  action changes nothing, prints "Profile hive not loaded, skipped" and
  fails (the hive is never loaded with `reg load`). The target user and
  SID are in the audit log for every action and event, in the report
  header next to the job details, and `undo.ps1` reverts the change in
  the same profile. When the signed-in user cannot be determined for
  sure (explorer under several accounts), the strip says so and settings
  go to the own profile.
- **Risk levels:** every action is tagged SAFE / MODERATE / DESTRUCTIVE /
  REQUIRES_REBOOT. MODERATE and above need confirmation; DESTRUCTIVE
  gets an extra irreversibility warning.
- **Review before running:** a real batch with a MODERATE or higher
  action shows one screen instead of a question per action. It lists
  every selected action with its risk tier and warning text, whether a
  restore point will be created, what cannot be undone and what needs a
  restart. Each DESTRUCTIVE action must be ticked separately ("I
  understand this is irreversible"), otherwise it does not run. One
  confirmation covers the batch, and the audit log records for every
  action the exact text the technician confirmed (or declined).
- **Batches across a restart:** an action that restarts the PC at once
  (`restarts_pc: true` in `actions.yaml`, today Defender's *Offline
  scan*) always runs last in a batch. Before it the audit log
  (`restart_pending` event), `undo.ps1` and the HTML report are
  written, so the record survives the immediate restart; if one of
  them cannot be written, the action does not run. An action
  whose change only a restart completes, and which later actions would
  otherwise run against half-way (`restart_before_next: true`: *Full
  disk check at restart* and *Uninstall last update*), stops the batch
  when it succeeds. *Full disk check at restart* reports success only
  when the check really is scheduled (the volume's dirty bit or an
  `autochk` entry for the drive in `BootExecute`); otherwise it fails
  and the batch carries on without a restart. The rest of the batch
  (action ids, run_id, DRY-RUN, job details, `undo.ps1` steps) is saved
  to `Data/pending_batch.json` and PortableFix says a restart is
  needed. `undo.ps1` steps of further batches in the same window before
  the restart are added to the file, so the continued batch keeps them;
  registry hive backups are saved relative to the PortableFix folder,
  so they are found on another USB drive letter too (a missing one is
  reported). Per-item actions keep the items picked before the restart
  and do not show the checklist again (items gone meanwhile are left
  out). When continuing switches DRY-RUN to the first half's
  mode, the review screen says so. On the next start
  PortableFix offers to continue: "Yes" selects the remaining actions
  and opens the review screen again (even for a SAFE-only batch), "No"
  discards the saved batch. The continued batch keeps the run_id, so
  the job has one audit log, one report and one `undo.ps1`. A file
  older than 24 hours or from another computer is deleted without
  asking. PortableFix registers nothing to start with Windows - the
  technician starts it after the restart. The review screen says in
  advance which action runs last and which actions wait for the
  restart. The report's safety log shows it in the report's language
  with action names: the restart and what was saved to continue (or
  that saving failed), the continuation after the restart, actions
  dropped because the catalog no longer has them, a declined
  continuation and a missing first-half registry backup.
- **The PC stays awake during a batch:** while a batch runs (report
  writing included), PortableFix holds off system sleep via
  `SetThreadExecutionState` (the display may still turn off). It is
  restored right after the batch or when the window closes.
- **Pre-flight check:** before a real batch that changes the system, the
  PC's state is checked. **Blockers:** another PortableFix job is
  changing the system (winget, uninstall, an update), no admin rights
  for system-changing actions, a pending Windows Update or component
  servicing restart before repairs, less than 5 GB free on the system
  drive, and a battery below 30% for long or restart-requiring actions.
  **Warnings:** running on battery, less than 10 GB free, pending file
  rename operations. A blocker (except another running job) can be
  overridden deliberately with a tick; the override is written to the
  audit log and the report.
- **Image first - disk health gate:** actions that put heavy load on the
  disk carry `stresses_disk: true` in `actions.yaml` (M03: the full
  `chkdsk /f /r` at restart, TRIM/defrag optimization, the online
  SpotFix repair; M22: the `cipher /w` free-space wipe). When one is in
  a real batch, the pre-flight runs the same script as the SAFE **Disk
  health - verdict** action once, when the review screen opens (a single
  PowerShell launch with a 20 s timeout, in the background - the window
  stays responsive, and "Cancel batch" cancels the batch and logs it in
  the audit log). If the system disk reports
  FAILING or WARNING, a blocker says "back up or image the disk first";
  it can only be overridden with a deliberate tick, and the override is
  written to the audit log. When the system disk cannot be identified,
  the worst disk decides. UNKNOWN (VM, USB adapter, missing rights) or a
  failed probe never blocks. SFC and DISM are not flagged: they only
  read the Windows files (a few GB, much like a regular update), and
  blocking them would stop most repairs even on a worn but working SSD.
- **Disk health - verdict (M03, SAFE):** for every physical disk it
  prints `Get-PhysicalDisk` (HealthStatus, OperationalStatus, MediaType,
  BusType), `Get-StorageReliabilityCounter` (wear, temperature,
  uncorrected read errors, power-on hours, where readable) and the SMART
  failure prediction from `root\wmi`
  `MSStorageDriver_FailurePredictStatus`. It ends with one `VERDICT:`
  line per disk - OK, WARNING, FAILING or UNKNOWN - with the codes of
  the rules that decided. **FAILING:** HealthStatus Unhealthy,
  OperationalStatus Predictive Failure / Error / Non-Recoverable Error,
  or PredictFailure. **WARNING:** HealthStatus Warning, a Degraded /
  Stressed status, uncorrected read errors or wear of 90% or more. Only
  numeric values and CIM enum names decide, never localized text.
- **DRY-RUN:** on by default — actions only print (or run a read-only
  preview), nothing changes. So a DRY-RUN asks for no confirmation and
  makes no restore point; its summary lists what you will have to confirm
  before changes are applied. On a different PC than last time the app
  always starts in Preview only mode.
- **Restore point:** once per batch, before the first action that
  **changes the system**, a System Restore Point is created on the
  system drive (best-effort; on failure the app asks whether to continue
  anyway). The action's effect decides, not its module's category:
  DESTRUCTIVE always; otherwise the `changes_system: true/false` field in
  `actions.yaml` when the action has one; otherwise MODERATE /
  REQUIRES_REBOOT yes and SAFE no. Purely diagnostic checks therefore
  never trigger one, and the M13 debloat (MODERATE registry changes,
  OneDrive removal) now gets one. `changes_system: false` marks actions
  whose effect a restore point cannot undo (Recycle Bin, browser and
  font caches, crash dumps, free-space wipe, Defender update and scan);
  a SAFE action that changes system state must declare
  `changes_system: true` (a catalog test enforces it). Windows' 24-hour
  restore point throttle is lifted for that one checkpoint and the
  original setting is put back right after - previously Windows silently
  skipped the checkpoint and the batch ran without one. A batch of only
  SAFE actions that change nothing gets neither a restore point nor a
  pre-flight check, so it can also run alongside an uninstall or a
  winget update.
- **Full registry backup (optional):** for a batch with a DESTRUCTIVE
  action the review screen also offers (unticked) a `reg save` of
  HKLM\SOFTWARE and HKLM\SYSTEM with an estimated size. It is written to
  `Backups/<run-id>/hives-<time>/` right before the first DESTRUCTIVE
  action, recorded in the audit log and report, and `undo.ps1` names the
  folder with the manual offline (WinRE) restore steps. PortableFix never
  restores it by itself - it would roll back every registry change since
  the backup, not just its own. If the backup fails, the app asks whether
  to run the DESTRUCTIVE actions without it. The folder holds the
  client's whole machine registry, stored passwords (e.g. autologon)
  and the boot key included - delete it or hand it over after the job.
- **undo.ps1:** actions with a reversible effect (e.g. resetting the
  hosts file, stopping services, changing the power plan) append their
  undo command to `Backups/<run-id>/undo.ps1` as they run - in reverse
  (LIFO) order, so the script can be run as a whole. It's written after
  every successful action, so even if the app crashes the file reflects
  real state. *Undo…* in the run history shows the script and the command
  to run it; PortableFix does not run it by itself. The command is offered
  only when the script's SHA-256 matches the one a run with administrator
  rights stored in `HKLM\SOFTWARE\PortableFix\UndoScripts` on the same PC. A
  script from a run without administrator rights or from an earlier version,
  or one that was changed, is shown as not verified, without the command. An
  `ops:` action reads its previous values from a file in the app's folder: the
  run reports that file's SHA-256, and a file that no longer matches gives no
  undo step.
- **Undo to the exact previous state (declarative `ops:`):** instead of a
  hand-written `command`, an action in `actions.yaml` can list operations:
  `reg_set {path, name, type, value}`, `reg_delete {path, name}`,
  `service_start_type {name, start_type}` (`automatic`,
  `automatic_delayed`, `manual`, `disabled`) and `task_state {path,
  enabled}`, plus an optional `ops_message`. PortableFix generates a
  command that captures the live state before the first change (value and
  type, or that the value or key did not exist; the service start type;
  whether the task is enabled) into
  `Backups/<run-id>/state/<action>.json` and only then applies the
  changes. After the run, undo is generated from that record and restores
  exactly the previous state: values that did not exist are deleted and
  keys the action created are removed (only while empty). It is written
  even when the action fails halfway, so what did change is restored too.
  The DRY-RUN preview ("would change X from <now> to <new>") comes for
  free. For HKCU the user's SID is recorded and an undo run as a different
  user skips those values. Paths and names must pass strict rules (hives
  HKLM, HKCU, HKU, HKCR only, no wildcard characters) and values reach
  PowerShell only as literals; malformed `ops` stop the module from
  loading with a precise error. The M09 registry tweaks (visual effects,
  End Task, Sticky Keys, classic context menu, HAGS, foreground priority,
  Game DVR) use it now; their undo used to write fixed Windows defaults or
  a single backup in `%ProgramData%`.
- **Audit log + report:** every action is written to
  `Logs/<run-id>.jsonl`, and an HTML report is generated to
  `Reports/` after each batch.
- **Auto-update:** when running as a packaged `.exe`, the app silently
  checks GitHub Releases (`vxkShelby/portableFixer`) at startup; if a
  newer version exists, it shows a dismissible banner offering to
  download and apply it. The download runs in the background and
  replaces the whole package (`App/`, `Modules/`, `Vendor/`,
  `PortableFix.cmd`) - `Data/settings.json` (language, dry-run) is kept.
  If the update check fails (offline, timeout) it stays silent - nothing
  is shown. Before the app closes, the downloaded package is unpacked
  next to the install (`_update_stage`) and verified (layout, free
  space, `Data/SHA256SUMS`); the app closes only once the update script
  confirms it is really running. If it does not, the app stays open and
  shows the reason (e.g. PowerShell's exit code and the end of its
  output), the log folder and the manual download link; the prepared
  update is kept until the app is closed, so another attempt in the same
  session downloads nothing. While a batch,
  report, speed test, winget task, program uninstall or restore point is
  running, the app refuses to hand the update off and says why. Closing the app during a
  download stops it cleanly. After the update the app restarts by
  itself; while the update is running, an app started by hand only says
  so. As administrator, on a stick or a per-user install, the updater
  starts the new version only if `App/` still matches the signed
  `SHA256SUMS`. Update logs are in `%TEMP%\PortableFixUpdate`
  (`update_log_<pid>.txt`, `launch_<pid>.txt`) - the temp cleanup
  (`user_temp`) leaves them alone; the app removes ones older than 14
  days at startup. An update run as administrator logs to
  `C:\Windows\Temp\PortableFixUpdateLog-*` instead (cleared by
  `system_temp`).
- **Quiet mode (no background network):** a switch in Settings ›
  Updates and network, saved in `Data/settings.json` (`quiet_mode`, off by
  default). When on, the app never reaches the network on its own: it
  stops the ping to 8.8.8.8 every 4 s, the VPN check (powershell.exe
  every 60 s), the GitHub update check at startup and the automatic
  winget check. Useful on a client's corporate network, where a
  repeated ping could trigger an EDR alert. The manual buttons keep
  working and reach the network only when clicked: "Check ping and VPN
  now", "Check for updates", "Speed test" and "Refresh" in the winget
  panel. The mode is shown on the right of the status bar. Turning the
  mode off runs the skipped update check and winget scan. Regardless
  of the mode, all panel polling (CPU, RAM, sensors, ping, VPN) and
  the automatic winget check stop while the window is minimized and
  resume right away when it is restored.
- **Self-delete protection:** the actions that wipe `%TEMP%` and
  `%WINDIR%\Temp` (`user_temp`, `system_temp`) detect if the app is
  running from inside that folder and exclude it - if that can't be
  determined safely (the app's own folder IS `%TEMP%`, or it's
  redirected via a junction/symlink), the action refuses to run at all
  and tells the user instead of guessing. The app also logs its own
  resolved paths at startup, and checks mid-batch whether its own
  folder has disappeared - if so, it stops the batch immediately
  instead of silently continuing.
- **Deletes never follow junctions or symlinks:** cleaning temp folders,
  caches, Windows.old, upgrade leftovers, stale Windows Update backups
  and the print spooler walks the tree itself and removes a junction,
  symlink or other reparse point as the link only - it never descends
  into it. A standard user therefore cannot plant a link to e.g.
  `C:\Windows\System32` and have an elevated cleanup delete it (the
  CVE-2026-55567 class). If the folder being cleaned is itself a link
  (e.g. a planted `C:\NVIDIA`), only the link is removed and
  `takeown`/`icacls` are not run on it.
  Removing Windows.old and upgrade leftovers resets ownership and
  permissions one folder at a time (never recursively through a link),
  and only if the folder is owned by SYSTEM, TrustedInstaller or
  Administrators. A folder owned by a standard user (who may have created
  it with links inside) is refused: nothing is changed or deleted and the
  action fails. Subfolders a user owns (e.g. an old profile) keep their
  owner and permissions. On a large Windows.old this can take up to an
  hour - the action prints its progress as it goes. The PortableFix
  update removes old folder backups the same way, never through a link.

## When an update fails

Every update attempt leaves its records in `%TEMP%\PortableFixUpdate`
(Win+R → `%TEMP%\PortableFixUpdate`); `<pid>` is the process ID of the app
that started the update:

- `launch_<pid>.txt` - how the app started the updater: the processes it
  waits for, the route, Job Object facts, the outcome and PowerShell's
  exit code;
- `popen_launch_<pid>.log` - whatever PowerShell printed before or instead
  of running the update script (a policy block, an error);
- `update_log_<pid>.txt` - the updater's own steps: waiting for the app to
  close, every folder move, the result and the restart;
- `swap_<pid>_*.ps1` and `.json` - the script and the job it ran.

The result of the last update also sits in `Data\update_status.txt` next
to the app until the next start reads it. To report a problem, zip the
whole `%TEMP%\PortableFixUpdate` folder (plus `Data\update_status.txt` if
it is still there) and attach it to a
[GitHub issue](https://github.com/vxkShelby/portableFixer/issues/new). An
app running as administrator writes the same files to a new folder
`C:\Windows\Temp\PortableFixUpdateLog-*`, which only administrators can
open.

Versions 1.11.4 and older cannot update themselves (the app closes and
nothing is installed); update those once by hand: close the app and
extract the contents of the `PortableFix` folder in
`PortableFix-Portable.zip` into the app's folder (replace the files - the
zip carries no `Data\settings.json`, so the settings stay), or run
`PortableFix-Setup.exe` into the same folder. Do the same when the app
says at startup that the previous version could not be fully put back
(the install may then mix old and new files).

## If Windows or an antivirus blocks PortableFix

Neither `PortableFix.exe` nor `PortableFix-Setup.exe` is signed with a
code-signing (Authenticode) certificate yet, so Windows knows them only
by file hash and every new version starts with no reputation.

- **SmartScreen** ("Windows protected your PC"): click **More info** →
  **Run anyway**. Verify the file first (below). For the portable
  version, unblock the downloaded zip before extracting it (right-click →
  Properties → **Unblock**); SmartScreen then does not ask when it runs
  from the stick.
- **Smart App Control** (Windows 11) blocks an unsigned app it does not
  know, with no "Run anyway". PortableFix cannot start on such a PC until
  it is signed. Do not turn Smart App Control off on a client's PC without
  their consent - on some Windows 11 versions it can only be turned back
  on by reinstalling Windows.
- **Antivirus** products may flag a packed Python app (a PyInstaller
  onefile that asks for administrator rights) as suspicious although it
  does nothing harmful. Verify the file first, then add it to the
  antivirus exclusions.

**Checking that a file comes from this repository** (PowerShell):

```powershell
# the hash must equal the first line of the .sha256 from the same release
Get-FileHash .\PortableFix-Portable.zip
Get-Content .\PortableFix-Portable.zip.sha256 -TotalCount 1
# signed build provenance (GitHub CLI): which workflow and commit built it
gh attestation verify .\PortableFix-Portable.zip --repo vxkShelby/portableFixer
gh attestation verify .\PortableFix-Setup.exe --repo vxkShelby/portableFixer
```

The zip, the installer and `App\pfx.exe` carry the attestation. The hash of
`App\PortableFix.exe` itself is in `Data\SHA256SUMS` after extraction
(signed with the release key), which the app checks at every start; to
compare it by hand use `Get-FileHash .\App\PortableFix.exe`.

**Report a false positive** to the antivirus vendor: Microsoft Defender
through
[Microsoft Security Intelligence file submission](https://www.microsoft.com/en-us/wdsi/filesubmission)
(as "Software developer" or "Home customer", choose "Incorrectly detected
as malware"), other products through the false-positive form on their
website. Include the release link and the verification result. Please
also open a [GitHub issue](https://github.com/vxkShelby/portableFixer/issues/new)
(antivirus name, detection name, PortableFix version).

## Code signing policy

PortableFix is **not code-signed yet**. The project is applying to the
SignPath Foundation for a free open source certificate. Once approved,
releases will state: Free code signing provided by
[SignPath.io](https://about.signpath.io/), certificate by
[SignPath Foundation](https://signpath.org/).

- Only `PortableFix.exe`, `pfx.exe` and `PortableFix-Setup.exe` built by the GitHub
  Actions release workflow from this repository are signed; every signing
  request is approved by hand.
- Committers and reviewers: [vxkShelby](https://github.com/vxkShelby).
  Approvers: [vxkShelby](https://github.com/vxkShelby).
- Privacy policy: this program will not transfer any information to other
  networked systems unless specifically requested by the user or the
  person installing or operating it. The automatic update, ping, VPN and
  winget checks send no user data and are turned off by Quiet mode.

The full policy, including the details of what the app contacts, is in
[docs/CODE_SIGNING.md](docs/CODE_SIGNING.md).

## Licence

PortableFix is licensed under the [MIT License](LICENSE). Third-party
components and their licences are listed in
[Vendor/THIRD_PARTY_NOTICES.md](Vendor/THIRD_PARTY_NOTICES.md), which also
ships with the app.

## Logs and data retention

PortableFix keeps data about every run on the stick (or in
`%LOCALAPPDATA%\PortableFix` when the stick is not writable),
keyed by its run id:

- `Logs/<run-id>.jsonl` - the audit log, `Logs/<run-id>_msi/` - MSI
  uninstall logs;
- `Reports/` - HTML/JSON reports, client copies and hand-off packages;
- `Backups/<run-id>/` - registry backups, `undo.ps1`, item backups;
- at the root of the stick, `PortableFix_Backups/` (user file backups)
  and `PortableFix_ReinstallPrep/` (Wi-Fi passwords and the OEM key in
  plain text).

This data is **never deleted automatically** - it stays until the
technician deletes it. Only the app's own logs rotate by themselves:

- `Logs/native_crash.log` - a native crash of the current session; at the
  next start a non-empty one is moved to `native_crash.prev.log` (only one
  previous session is kept);
- `Logs/qt.log` - Qt warnings, at most 512 kB per session; a larger file
  is deleted at start and begins again;
- `Logs/crash.log` - Python exceptions, appended;
- `%TEMP%\PortableFixUpdate` - update logs older than 14 days are deleted
  at start.

**Deleting client data:** settings menu → **Purge client data…** - filter
by "Older than (days)" and "Only this PC", a list of the items with their
size, and a confirmation before they are deleted for good; the current run
is never deleted. The same from the command line:

```powershell
App\PortableFix.exe --purge-client-data --older-than 30         # only lists what it would delete
App\PortableFix.exe --purge-client-data --older-than 30 --yes   # deletes
```

`--pc <name>` limits it to one PC. Only direct children of the folders
above are deleted, never anything through a junction or symlink. With
administrator rights the SHA-256 of each deleted `undo.ps1` goes from the
registry too. When the
stick is not BitLocker-protected the app warns about it - anyone holding
it can read the client data on it.

## Folder layout

```
PortableFix/
  PortableFix.cmd        launcher
  main.py                entry point
  portablefix/           application code
  Modules/<id>/actions.yaml   declarative action catalogs
  UserModules/<id>/actions.yaml  the shop's own actions (updates leave them alone)
  Vendor/                 LibreHardwareMonitorLib (optional HW sensors)
  Data/                  settings.json, SHA256SUMS, pending_batch.json (runtime)
  Logs/                  audit logs (runtime)
  Reports/               HTML reports (runtime)
  Backups/               undo.ps1 scripts (runtime)
  scripts/build.ps1      PyInstaller build
```

If the USB stick isn't writable, runtime folders move to
`%LOCALAPPDATA%\PortableFix` (or, when that fails too, to
`%TEMP%\PortableFix`); the app shows the folder at startup. Data that version
1.25 or older left in `%TEMP%\PortableFix` is moved there once, or stays in
use where it is when it cannot be moved. If `%TEMP%` is outside your user
profile, other users may be able to write there: that data is left alone.

## Build

```powershell
pip install -r requirements-build.txt
.\scripts\build.ps1                  # development build
.\scripts\build.ps1 -Tag v1.12.0     # release build - only with the key, see below
```

(From a PowerShell prompt in the repo root; `Set-ExecutionPolicy -Scope
Process Bypass` first if scripts are blocked.) `scripts/build.ps1` is one
ordered pipeline that stops at the first failing step:

1. `portablefix/version.py`, `installer/PortableFix.iss` and `-Tag` must
   name the same version, and the PyInstaller in use must be the one pinned
   in `requirements-build.txt`; with `-Tag` the environment variable
   `PORTABLEFIX_RELEASE_SIGNING_KEY` must be set (otherwise the build does
   not even start);
2. `App/PortableFix.exe` (PyInstaller onefile, a single executable, no
   `_internal` subfolder, no UPX) from `scripts/PortableFix.spec`, which
   leaves out unused Qt DLLs, plugins and translations;
   `scripts/check_exe_budget.py` then stops the build when the exe is over
   its size budget or holds a left-out file; optionally signed
   (`-SignCommand`). Before it `App/pfx.exe`, the Rust engine
   (`cargo auditable build --locked`): it needs rustup, the MSVC linker and
   `scripts\install_cargo_auditable.ps1`; run a development build without
   them with `-NoEngine` (not possible with `-Tag`);
3. `Data/SHA256SUMS` and its ed25519 signature (`scripts/sign_release.py`),
   then `scripts/verify_release.py --tree` (the manifest matches `App/`,
   `Modules/` and `Vendor/` exactly);
4. `Output/PortableFix-Portable.zip` (+ `.sha256`, signed too - it covers
   the whole zip including `PortableFix.cmd` and `Data/`), then
   `verify_release.py --zip`, which unpacks it with the same code the
   clients' updater uses (signature check included) and checks that
   `Data/` holds only the allowlist. Every entry in the zip has a fixed
   time, so the same files give the same zip; a rebuilt exe may still
   differ, so compare the signed `.sha256` and `Data/SHA256SUMS`, not a
   rebuilt zip;
5. `Output/PortableFix-Setup.exe` via Inno Setup (`ISCC.exe`, required with
   `-Tag`; without it a development build skips the installer), optionally
   signed.

`-Python` picks the interpreter if `python` is not the one with
`requirements-build.txt` installed. The release workflow runs the pipeline
in phases (`-Phase engine`, `build`, `zip`, `installer`) with the two
`sign_release.py` calls as separate steps between them, so the signing key
is never in the environment of PyInstaller or Inno Setup; with `-Tag` (or
`-RequirePinnedIscc`) only the pinned Inno Setup, checked by a fingerprint
of its files, may build the installer.

## Manual steps before distribution

These steps need resources outside the repo and are done by hand:

1. **Code signing** — `App\PortableFix.exe` and `PortableFix-Setup.exe`
   are **not signed** (the released 1.11.4 was not either), so
   SmartScreen and Smart App Control may warn on the first start.
   `Data\PortableFix-SelfSigned.cer` is not the signature of anything
   shipped - do not import it into any certificate store. Warning-free distribution needs a commercial
   code-signing certificate (OV/EV); `build.ps1` then signs them and `pfx.exe` at
   the right point of the pipeline - the exe before `Data/SHA256SUMS` is
   generated, because an exe signed afterwards no longer matches its
   manifest and every copy reports it as tampered:
   ```powershell
   .\scripts\build.ps1 -Tag v1.12.0 -SignCommand { param($File) signtool sign /fd SHA256 /a /tr http://timestamp.digicert.com /td SHA256 $File }
   ```
2. **VM test** — test on a clean Windows 10 and 11 install (both
   without and with admin rights): app startup, a DRY-RUN batch, a real
   SAFE batch, and check the generated report and undo.ps1.

## Release process (a new version with auto-update)

In this order - each step assumes the previous one passed:

1. Bump `APP_VERSION` in `portablefix/version.py` **and**
   `MyAppVersion` in `installer/PortableFix.iss` - `build.ps1` refuses to
   build while they differ. Add a section for the version to `CHANGELOG.md`.
2. Push the release commit to `main` and run the **Release build** workflow
   (Actions > Release build > Run workflow, input `tag` = `v<version>`, or
   `gh workflow run release.yml -f tag=v<version>`). On a clean Windows
   runner it runs `.\scripts\build.ps1 -Tag v<version>` with the
   `PORTABLEFIX_RELEASE_SIGNING_KEY` secret (and installs Inno Setup) and
   creates a **draft** release with the four assets. The signing job runs in
   the `release` environment and waits until the owner approves it (the run's
   page > Review deployments). If any step fails,
   publish nothing. A local `build.ps1 -Tag` without the key in the
   environment refuses to start - no client would install an unsigned
   release. The workflow does no Authenticode signing (`-SignCommand`) until
   there is a certificate (see "Manual steps before distribution"); never
   sign afterwards - the checksums and the zip would no longer match the
   exe.
3. Download the zip and `.sha256` from the draft
   (`gh release download v<version> -D Output --clobber`) and try the real
   update on that zip with the developer switch (below), started
   from a copy of the **previous** version - its code is what
   swaps the files for users (for 1.12.0, whose predecessors cannot update
   themselves, from a copy of the new build): Windows 10 and 11, a
   USB stick started through `PortableFix.cmd`, a per-user install, a
   Program Files install through "Restart as Administrator", a path with
   `’` and `[ ]`, and once while a winget update runs (the app must refuse
   to hand off).
4. CI must be green for the release commit: the `test` job (including the
   real PowerShell spawn and hand-off tests), `frozen-update-e2e` (a
   PyInstaller-built app updates itself and restarts) and the **Rust**
   workflow (`App\pfx.exe` comes from it; the release build does not start
   without its green run). Never call an update fix done without the first
   two.
5. In the draft, replace the "Draft - test before publishing" line with the
   release notes (the version's section of `CHANGELOG.md`), keep the SHA-256
   block below them, and publish the draft (`Publish release`). Do not change or replace the
   assets - the workflow uploaded them under exactly the names auto-update
   and the installer look up (a fixed name, not the version), and the
   `.sha256` carries a signature that a manual edit would destroy:
   - `PortableFix-Portable.zip` — this is what the auto-update mechanism downloads
   - `PortableFix-Portable.zip.sha256` (signed with the release key)
   - `PortableFix-Setup.exe` — the installer for regular users
   - `PortableFix-Setup.exe.sha256` — informational checksum for humans, unsigned; no client reads it
6. After publishing, update one real install of the previous version from
   inside the app and keep its `%TEMP%\PortableFixUpdate` logs (see "When
   an update fails"). 1.12.0 has to be installed by hand; the first real
   self-update is from 1.12.0 to the next release.

**Important:** if a release is created without the `.sha256` asset,
auto-update refuses the download (fails closed, shows an "Update
download failed" banner) instead of applying an unverified package -
but that also means the update never reaches users at all, so never
skip step 5.

Since this version, auto-update downloads the **whole package** (exe +
Data + Modules), not just the `.exe` - this way already-installed
copies also get new/changed modules, not just Python code changes.
`App/`, `Modules/`, `Vendor/` and `PortableFix.cmd` are replaced; from
`Data/` only `SHA256SUMS`, `PortableFix-SelfSigned.cer` and `.gitkeep` are
installed, so `Data/settings.json` (language, dry-run) and the user's other
files stay untouched. Versions 1.11.4 and older cannot update themselves (a
bug in how they start the update script) - update those once by hand (see
"When an update fails").

Before publishing a release, the real update can be tried on a local
zip - through the same steps (verify, unpack, restart question, hand-off
to the updater) the app uses for a downloaded package:

```powershell
Expand-Archive Output\PortableFix-Portable.zip C:\PFTest   # or an older release
$env:PORTABLEFIX_DEV_UPDATE = "1"
C:\PFTest\PortableFix\App\PortableFix.exe --update-from-zip Output\PortableFix-Portable.zip --sha256 (Get-FileHash Output\PortableFix-Portable.zip).Hash
```

Always on a copy, never straight from the repository: the update replaces
`App`, `Modules` and `Vendor` in the folder the exe runs from and deletes
the old ones for good - in the repository, uncommitted edits included. The
app refuses to run it from a folder that contains `.git`. Without
`PORTABLEFIX_DEV_UPDATE=1` the app ignores these arguments.

### Release signing keys

`portablefix/signing.py` holds `PUBLIC_KEYS`, a tuple: a manifest signed by
any key in it is accepted, anything else is refused (fail closed). The first
entry is the current key (private half: the Actions secret
`PORTABLEFIX_RELEASE_SIGNING_KEY`). The tuple has room for an offline backup
key so that a leaked or lost secret does not strand every install:

1. **Prepare (once, before it is needed).** On an offline machine generate
   a second ed25519 seed, keep it offline only (never in the repository,
   never in an Actions secret), and add its public half as the second entry
   of `PUBLIC_KEYS` in an ordinary release. Every install that updates past
   that release trusts both keys; older installs trust only the current one.
2. **Rotate (current key leaked or lost).** Set the Actions secret to the
   backup seed and release a version whose `PUBLIC_KEYS` drops the old key
   and lists the backup key first plus a freshly generated offline backup
   second. `sign_release.py` refuses a seed whose key is not in
   `PUBLIC_KEYS`, so the build cannot ship a release no client accepts.
   Update `test_release_public_key_is_the_real_one` in the same commit.
3. Installs that never received the release from step 1 cannot verify the
   rotated release; they have to be updated by hand once (see "When an
   update fails").

## Development

```powershell
pip install -r requirements.txt -r requirements-dev.txt
# the same three steps CI runs (.github/workflows/tests.yml)
python -m pytest tests/ --deselect tests/test_gui_main_window.py --deselect tests/test_gui_target_user.py --deselect tests/test_executor.py --deselect tests/test_update_spawn_windows.py --deselect tests/test_frozen_update_e2e.py -q --timeout=300
python -m pytest tests/test_update_spawn_windows.py -s -q --timeout=240
python -m pytest tests/test_gui_main_window.py::test_name -q --timeout=90   # CI: every GUI/executor test in its own process
```

`tests/test_update_spawn_windows.py` (Windows only) starts the real
`powershell.exe` and runs the whole hand-off - stage, handshake, swap and
restart - including from hostile paths and inside a kill-on-close Job
Object. `tests/test_frozen_update_e2e.py` runs only in the CI job
`frozen-update-e2e`, which builds `tests/frozen/probe_app.py` twice with
PyInstaller. `tests/test_verify_release.py` covers
`scripts/verify_release.py`.

`tests/test_update_swap_script.py` really runs the static update script -
through PowerShell 5.1 on Windows, through `pwsh` elsewhere (its path can
be given in `PORTABLEFIX_TEST_PWSH`); without PowerShell these tests are
skipped. `PORTABLEFIX_TEST_RELEASE_ZIP=<path to PortableFix-Portable.zip>`
checks a real release zip against the same rules the app applies.

`pyproject.toml` sets a 120 s per-test timeout (`pytest-timeout`, from
`requirements-dev.txt`) and dumps every thread's stack after 100 s, so a
hung test names itself instead of stalling the run. CI runs every test of
`tests/test_gui_main_window.py`, `tests/test_gui_target_user.py` and
`tests/test_executor.py` in its own process and retries a test once only
if its process crashed (an exit code outside pytest's 0-5); a test that
passes only on the retry leaves a warning with the first attempt's
output. These files start real PowerShell processes through `QThread`
runners (`portablefix/executor.py`), and a runner destroyed while still
running aborts the whole process (STATUS_STACK_BUFFER_OVERRUN, no
traceback). The known cause - the real sysinfo probes outliving
`MainWindow.closeEvent`'s 5 s wait - is stubbed for every Qt test in
`tests/conftest.py`; if a crash still shows up, run the affected test
alone (`python -m pytest tests/test_gui_main_window.py::test_name`).

## Known limitations

- Only some actions use the signed-in user's hive (`$__pfUserHive`): M13,
  M07, M12 *proxy reset*, M16 (add-ins, Outlook profile), M08 *restore
  Task Manager and Regedit*, M17, M09 *Storage Sense*, every `ops:` action
  and the uninstaller's per-user programs. HKCU in other
  modules still means the account PortableFix runs as: the reports in
  M01, M05 (ESU), M22, the autostart inventory in the before/after
  snapshot (new entries since the last visit), the M18 backup folders (ESU at least prints whose profile it uses). AppX
  removal in M13 applies to the process's account. The M16 add-in action
  disables the signed-in user's add-ins only, not machine-wide (HKLM)
  ones. M02 per-user cache actions refuse in the over-the-shoulder case
  instead of targeting the signed-in user's profile.
- Undo only covers actions with a static reversible command or with
  `ops:` (those restore the exact previous state); DISM/SFC/chkdsk repairs
  are inherently irreversible (covered by the restore point instead). The
  M09 power plans, service pausing and Storage Sense do not use `ops` yet
  (powercfg, a service's running state and a policy precondition cannot
  be expressed with them).
- Undo for combined actions (e.g. stopping 4 services at once) is only
  written on full success of the action.
- `regsvr32`/`UsoClient` steps in M05 report success even on a silent
  failure (non-blocking processes).
