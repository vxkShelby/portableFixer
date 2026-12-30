# Changelog

What changed for people who use PortableFix, newest version first. When a
version is released, its section here is the text of the GitHub release.

Versions up to 1.12.0: see the
[GitHub releases](https://github.com/vxkShelby/portableFixer/releases) and,
for most versions from 1.3.0 on, the `release_notes_<version>.md` files in
this repository.

## Unreleased

### Changes

- **The Dashboard reads at a glance.** It opens with how many problems wait,
  lists each one with a "Fix: ..." button beside it ("Preview the fix: ..." in
  preview mode), and shows every area as OK, a number of problems, or not
  checked. The button starts only that fix, with the same review and preview
  as "Apply selected".
- "This PC" shows only the readings it has, instead of rows of "N/A", with a
  small bar for memory, processor and graphics load.
- Every page says in one sentence what it is for. Presets moved from the
  Dashboard to the pages that list actions.
- Copy buttons show a check mark for a moment after the text is copied.

### Fixes

- **"Restore latest backup" no longer puts another account's files on the signed-in
  user's Desktop.** A backup now records whose it is; one made by an older version
  does not say and has to be copied by hand.
- **A damaged or unreadable settings file is no longer replaced by defaults.** A
  damaged one is kept as `settings.json.bad`.

## 1.27.0 - 2026-12-29

### Changes

- **"Startup failed" can be reported.** The box copies an error report or opens
  a pre-filled GitHub issue; the report names source lines and masks personal data,
  folder names included, and the issue says that it will be public.
  "Send report to the author" sends the same text without a GitHub account, only
  when pressed. The box says where it goes; reports are deleted after 90 days.

### Fixes

- **Installed programs are no longer reported as uninstall leftovers** when their
  installer wrote the install folder in quotes. A single leftover is counted as 1.
- **A driver update that ends "succeeded with errors" is reported as failed.**
  One of the picked drivers had not installed, yet the action showed success.
- **The preview of "Restore Wi-Fi networks" skips linked backup folders**, like
  the real run does.
- **"Restore driver backup" no longer says the old drivers are in place** when
  Windows kept a better or newer one; it says how to roll that back.
- **A home PC is no longer reported as managed by a company.** "Windows
  Update policy leftovers" counted the Local, Cloud and Deploy Authority
  entries that unmanaged PCs have, and refused to clear the policy.
- **Clearing Defender exclusions can be undone when Group Policy keeps some.**
  The action was marked failed, so the removed exclusions got no undo step.
- **Undo of "Temporarily pause background services" no longer fails on a
  service that is disabled.**
- **Reliability history no longer says nothing failed when it has no data.**
- **Failures no longer shown as success:** removing old user profiles when any of
  the picked ones was skipped or could not be removed, the speed test without a connection, and the winget lists on
  a PC without winget.
- **Undoing "Stop chosen devices from waking the PC" no longer prints the device
  instance id**, which holds the serial number of a USB device.

## 1.26.4 - 2026-12-27

### Fixes

- Clearing the font cache and the print queue no longer prints a
  confirmation error when the folder holds a subfolder.
- The lists of largest files and folders show the whole path and the size
  again.
- A component cleanup no longer fills the console and the report with
  hundreds of progress bar lines.
- A program whose installer reported success but left the old version
  installed no longer says winget cannot confirm the version. It says the
  version is still old and to update inside the program.

## 1.26.3 - 2026-12-27

### Fixes

- **Security:** run as administrator, the app now ignores environment variables
  that could make Qt, pythonnet or OpenSSL load a library chosen by a program
  without administrator rights. Update as soon as you can.

## 1.26.2 - 2026-12-27

### Fixes

- **A winget run is no longer cut short by an installer.** When an installer
  asked PortableFix to close (Windows Restart Manager) during updates,
  installs, uninstalls or a batch, the app now refuses until the run ends.
  Before, it closed after the current package and dropped the rest without a
  trace. A real shutdown or sign-out is not held up.
- A disabled device whose problem code Windows leaves empty (a VPN adapter) is
  no longer reported as faulty or restarted.
- Closing the window while more updates or uninstalls wait now asks first.
- Packages not started because you closed the app are now listed in the report,
  and the report is rewritten after a winget or uninstall run.
- winget error 0x8A15007D (a per-user program updated as administrator) is now
  explained.
- "Restart failed devices" no longer claims it needs administrator rights when
  it already has them. It shows pnputil's exit code.

## 1.26.1 - 2026-12-26

### Fixes

- **Backups to the stick work again.** With the Rust engine, "Back up user data to
  another drive", the Wi-Fi and Windows key exports, and the list, check and
  restore of such backups took C: for the drive PortableFix runs from. They
  refused or found no backup.
- **Undo no longer uses a backup of an earlier visit.** When an action found
  nothing to change, undo could still act on values saved weeks before: turn
  System Protection off and delete its restore points, switch a Windows feature
  back, or import old Chrome, Edge or Windows Update policies. A backup now counts
  for 12 hours, as in the security actions. Old policy exports stay on the disk.
  The other side of this: when an action is run again on a later day, the
  `undo.ps1` of the earlier day may no longer revert it. If you want the older
  state back, run that undo before you run the action again.
- **Running an action twice in one visit keeps the first backup.** After a first
  run that only partly worked, a second run of "Disable telemetry services" or
  "Disable CEIP and Compatibility Appraiser tasks" saved the half-changed state,
  and undo left some of them off. "Clear Chrome/Edge policy keys" replaced its
  first export, also with that of another user of the same PC.
- **Undo of "Enable firewall on all profiles" works.** It always failed before.
- **Undo of the debloat policies restores the previous value** (telemetry,
  widgets, Copilot, Recall, activity history, location, Spotlight, tailored
  experiences, feedback, the app reinstall block). It used to delete the value,
  also one an administrator had set before.
- **"Disable autologon" is marked as irreversible.** It deletes the stored
  password, which PortableFix saves nowhere. It now needs its own confirmation
  and "Select all" skips it.
- **A batch that is not continued after a restart keeps its undo steps.** A batch
  started later in the same window overwrote `undo.ps1` without them.
- **`--purge-client-data --pc ""` is refused.** The empty name meant every PC.
- **A redacted client package no longer names the PC's users in `undo.ps1`.**
  Account SIDs and user names are now masked in its commands too. That copy is
  for reading only and does not run; undo with the original on the stick, which
  is not changed.
- **A screen reader no longer crashes the app at start.** When Narrator or
  another program read the window while it was opening, the app could close by
  itself. The cause was its own crash log: it listed what every thread was doing
  for an error that Windows raises and handles by itself.
  `Logs\native_crash.log` now lists only the thread that failed.

## 1.26.0 - 2026-12-26

### Before you update

- **The first start is in preview.** The app now remembers which PC it last ran
  on: "Apply changes" stays on only on that same PC. On the first start after
  this update, and on every other PC, it goes back to "Preview only (DRY-RUN)"
  and says so.
- **Copy a release whole.** When you update by hand, replace `App`, `Modules`,
  `Vendor` and `Data\SHA256SUMS` together. The app accepts only the signed file
  list of its own version: with files of two versions mixed, no built-in module
  loads.
- **There is a second program, `App\pfx.exe`.** It is not Authenticode-signed
  either, so an antivirus may question it. When it is missing or cannot start,
  the app works without it. To switch it off, put `"rust_engine": false` into
  `Data\settings.json`.
- **Data of a read-only stick moves.** When the app's folder is not writable,
  settings, reports, backups and undo scripts are now in
  `%LOCALAPPDATA%\PortableFix`, not in `%TEMP%\PortableFix`, where temp cleanups
  could delete them. The old folder is moved once. When it cannot be moved
  (another drive, a file in use, running as administrator), it stays in use and
  the temp cleanup spares it. A temp folder outside your user profile is neither
  moved nor used: copy that data by hand.
- **Undo scripts of earlier versions still run**, but the run history shows them
  as "not verified" and offers no command for them.
- **Backups of user folders made by an earlier version** may hold files with
  paths over 260 characters that their manifest does not list. The guided
  restore refuses such a backup; copy the files by hand from its `Files` folder.
- **Your own actions (`UserModules`):** an `undo_command` must name programs that
  are not part of Windows by full path.
- **Scripts that use `--preset`:** a preset file must end in `.json` or be given
  with a path (`.\myfile`). A plain name is always a built-in or saved preset.
- **winget actions as administrator** start only the App Installer package under
  Program Files, and only when nobody but administrators can change it. When
  they cannot, they say why.

### New

- **New look and layout.** Calmer colours, one accent, and red only for what
  really changes the PC. The navigation has a find box, the number of ticked
  actions on each entry and an "All actions" page. A bar at the bottom always
  shows what is selected (count, highest risk, actions without an undo script,
  restarts) next to the Run button, then the progress and the result. The output
  panel stays closed until something writes to it.
- **"Preview only (DRY-RUN) | Apply changes"** replaces the DRY-RUN tick box. A
  strip stays on screen while changes are on. A preview also lists what the real
  run will ask, and each action that is not SAFE shows whether it has an undo
  script.
- **Finding actions:** they are grouped by topic (Network, Printing, Windows
  Update...), and one risk filter replaces the four "Risk:" pages. "Select all
  shown" and Ctrl+A tick only the actions you can see.
- **Pages instead of menus and dialogs:** Reports (saved runs with report, undo
  and client package, the visits log, deleting client data), Job and hand-over,
  Hardware tests (nine checks with a checklist, for the hand-over form) and
  Program updates (was "Winget updates"). All settings are in one dialog behind
  the gear, including the language (also Ctrl+L) and the report branding.
- **Uninstaller and program updates** are sortable lists with the result of each
  item in its row.
- **Service report:** the HTML report starts with a page for the customer (what
  to do, what was found and fixed, the state of the PC, intake and hand-over
  with two lines to sign) and has a folded "Technical record". A preview says at
  the top that nothing on the PC was changed.
- **"What is not working?"** knows 11 more problems (new Windows version not
  offered, PIN, OneDrive, Office activation, anti-cheat, Xbox app, missing DLL,
  blocked saving, keyboard layout and more) and finds a problem by its pasted
  error code (`0x80073712`).
- **Undo from the run history:** "Undo..." shows what the script reverts, what
  it cannot, and the command to run it. PortableFix does not run it by itself.
  The command is offered only for a script that has not changed since a run made
  as administrator wrote it (its SHA-256 is kept in
  `HKLM\SOFTWARE\PortableFix`).
- **Client package:** one dialog with the path, the Windows diagnostics tick and
  whether the copy is redacted. An existing file is replaced only after a
  question. Scanner logs saved as UTF-16 are masked too; a log that is not
  readable text is left out, and the package's README names it.
- **Command line:** `--list-actions`, `--symptom "<text>"` and `--json`. The two
  queries also answer while the PortableFix window is open.
- **Engine in Rust:** the window's actions and the command line run through
  `App\pfx.exe`. The Python engine takes over when it cannot start and, without
  administrator rights, when you have your own `UserModules` or
  `"allow_modified_modules": true`. Audit log lines written through `pfx.exe`
  have an `engine_run` value.

### Undo and safety

- **No undo script, no changes:** when `undo.ps1` cannot be written, the
  remaining actions that change the system, uninstalls, leftover cleanup and
  program updates do not run, and a message names them. An action that restarts
  Windows also waits for the report and the audit log. A failed write no longer
  destroys the previous `undo.ps1`.
- **Original values are kept:** running an action again, in the same visit or on
  a later day, no longer overwrites the values its undo needs. This covers among
  others Defender exclusions, telemetry, printers, System Restore, Windows
  features, Office add-ins and power plans.
- **Guided restore of a backup from another PC** writes its undo list before the
  first copy, so a cancelled restore can be undone. Backup, check and restore
  handle paths over 260 characters.
- **Power plan undo:** undo of "Turn wake timers off", "Turn USB selective
  suspend off" and the High Performance switch no longer changes the active plan
  by mistake, and plans deleted since are skipped.
- **Undo reaches earlier visits:** undo of the wake timer and USB suspend
  actions, "Remove offline/ghost printers" and "Reset entire print system" also
  restores what they changed in earlier visits. Their descriptions now say so.
- **Undo of "Clear Windows Update policy leftovers"** refuses a backup file that
  holds any other registry key. The registry backup of a leftover cleanup is in
  `%ProgramData%\PortableFix`, locked to administrators.
- **BitLocker key prompt:** "Diagnostics + fixes" no longer ticks the Secure Boot
  2023 certificate task repair; the text names it for ticking by hand.
- **Whose profile:** the review before a live run names the user whose profile
  the settings go to, when that is not the account PortableFix runs as.
- **Confirmations:** uninstalling, updates and closing during a batch ask in one
  dialog with the complete list, a button that names the action, and Cancel as
  the default. Replacing a selection or deleting a preset asks first.

### Security (running as administrator)

- PortableFix no longer runs a program or PowerShell module planted in a folder
  the signed-in user can write. Windows' own folders come from Windows, not from
  environment variables, and `undo.ps1` follows the same rule.
- "Disable autologon" and "Trim unused process memory" compile their helper code
  in a folder only administrators can open.
- An action for chosen items stops before it changes anything when the saved
  list of those items was changed or cannot be read.
- An update checks `App` against the signed file list once more before it starts
  the new version, and puts the old one back if a file was changed. Its script
  and logs are in `C:\Windows\Temp\PortableFixUpdateLog-*`. This applies from
  the next update on: the update to 1.26.0 is still done by the old version.
- Names and command output with HTML in them are shown as plain text.
  `crash.log` no longer holds file paths and names.

### Fixes

- **An interrupted update is retried.** When the app could not finish an update
  cut short by a power loss (for example because an antivirus held a file), it
  threw away the new version's files and never tried again. It now keeps them
  and tries again at the next start.
- **A live command-line run with `--json` is never run twice.** When
  `App\pfx.exe` ends with a code that looks as if Windows could not load it, such
  a run now ends with exit code 1 instead of starting again in the Python engine.
- **A redacted client package no longer names the PC in `undo.ps1`.** The computer
  name and user names are masked in the copy's comments and messages. Its commands
  stay exact, so a path with a user name can remain in them.
- **The build script runs under the Windows FIPS policy.** Its check of the
  Inno Setup compiler used a hash class that the policy blocks.
- **The README describes the current Job and Settings windows.** Technician name,
  redaction and report branding are in Settings, not in the Job window.
- **Updates:** one cut off while the new folders were being put in place (stick
  pulled, power lost) is finished at the next start when the new program is
  already there. An antivirus that reads or holds the updater's files no longer
  makes it lose its result.
- **Windows FIPS policy:** autorun, disk health, battery, hosts file, device wake
  and settings actions, undo and the update installer now work under it.
- **Crash:** saving a report, writing a crash log or opening a bug report no
  longer asks WMI for the Windows version, which could crash the whole app. A
  damaged `settings.json` no longer stops the app from starting.
- **Setup** shows the licence and refuses a folder where `App`, `Modules` or
  `Vendor` belongs to another program.
- **Client data:** deleting it can keep single items and, as administrator, also
  removes the check values of the deleted undo scripts from the registry.
- **Errors** name what failed and can open the log. Failed actions get a hint for
  a pending restart, a file in use and no network. Cancel says that it is
  waiting for the current step.
- **Small screens and accessibility:** the window fits a 1366 x 768 laptop and
  follows the Windows text size. Fields and lists have names for screen readers.
  F6 and Shift+F6 move between the parts of the window, and Tab leaves
  multi-line fields.
- **Licences** of all bundled components are in `Vendor\Licenses`.

## 1.25.0 - 2026-12-23

### New

- **Home mode and a first-run wizard:** Home mode shows only SAFE actions and
  hides the uninstaller; it is off by default and is switched in the settings
  menu. A fresh copy asks for the language, the view and explains DRY-RUN.
- **Windows Update and boot:** update failure code triage, why a new Windows
  version is not offered, leftover Windows Update policies (report, and clear
  with a backup), free space on the EFI partition, repair of the Secure Boot
  2023 certificate task, prevention of automatic device encryption, and why
  the Windows Hello PIN does not work.
- **Gaming:** anti-cheat readiness, gaming settings, Xbox app and Gaming
  Services report, memory integrity off (lowers security, never part of
  "Select all"), Visual C++ and DirectX runtime report and Visual C++ install.
- **Security and hardware reports:** Controlled folder access and ASR blocks,
  blocked SMB guest access, graphics driver resets, CPU speed limited by
  firmware.
- **OneDrive, Office and keyboard:** OneDrive client reset, files OneDrive
  cannot sync, Office licence and activation, new or classic Outlook,
  keyboard layouts and system locale.

### Fixes and hardening

- **Undo:** each step of `undo.ps1` now runs on its own. A failed step is
  reported and the older steps still run; before, it could end the whole
  script. Running an action again in the same visit no longer overwrites the
  backup its undo needs.
- **Cleanups and browser resets** that run as administrator no longer follow
  a junction or symbolic link in the user's folders.
- **Backup, OneDrive and Defender reports** no longer touch network paths
  found in the user's registry or in event logs, which could send the
  account's credentials to another server.
- **Redaction** also masks passwords and tokens in command lines, URLs and
  assignments, more Wi-Fi name forms and the DHCPv6 client ID. It remains
  best effort: read a report before you share it.
- **Updater:** stricter version, signature and checksum checks; downloads
  follow redirects only to GitHub's download hosts.
- **Accessibility:** buttons and the batch review name what they belong to
  for screen readers.

### Under the hood

- An experimental Rust port (`rust/`) is developed and tested next to the
  Python engine. It is not part of the download.

## 1.24.0 - 2026-12-22

- Guided restore of a backup made on another PC.
- `net_wifi_restore_after_reset` adds the saved Wi-Fi networks back after a
  full network reset and deletes the plain-text exports.
- MIT licence, third-party notices and `docs/CODE_SIGNING.md`.
- The uninstaller and registry actions work on the signed-in user's registry
  hive, not the technician's.
- The signed manifest is checked before elevation; changed modules are not
  loaded in an elevated run from a user-writable folder.
- `wipe_free_space` cleans up after Cancel and runs only on a confirmed HDD.
- A new start waits for an instance that is closing instead of reporting
  "already running".

## 1.23.0 - 2026-12-22

- The batch review warns when actions need the internet and the PC is offline,
  and about BitLocker before boot or firmware actions.
- New repair actions, among them: pause Windows Update, full Windows Update
  reset, enable WinRE and System Protection, wake timers and devices, repair
  of App Installer (winget), DISM RestoreHealth from a source, Quick Assist.
- Hardware function tests in the hand-over form; disk wear and battery
  trends across visits; a shop's standard app set through winget.
- Realistic timeouts for long actions; child processes end with a timeout.
- `net_full_reset` exports the saved Wi-Fi networks first.
- Windows 10 consumer ESU end date corrected to 2027-10-12.
- The executable shrank from about 45 MB to about 29 MB.

## 1.22.0 - 2026-12-01

- Backups and SAFE reports read the client's profile, not the elevated
  technician's.
- System tools start by their full System32 path; tools the app downloads run
  from a protected folder.
- Client data can be purged from the stick (`--purge-client-data` or the
  Reports panel).
- New module M26: in-place repair readiness, network reset, icon cache
  rebuild, boot repair guidance.
- The release signing key is kept apart from PyInstaller and Inno Setup.

## 1.21.0 - 2026-11-18

- Export of a visits log of every PC whose reports are on the stick.
- Cancel button for winget update runs and an elapsed counter while a restore
  point is being created.

## 1.20.2 - 2026-11-18

- Packages with an unknown version are no longer listed after a successful
  winget update.

## 1.20.1 - 2026-11-18

- A winget update run says how it ended and why each package failed.
- The folded console opens when a panel writes into it.

## 1.20.0 - 2026-11-18

- New module M25: what wakes the PC or keeps it awake, Sleep Study.
- Windows 11 lifecycle verdict, upgrade readiness and Smart App Control
  report; backup follows redirected folders; reinstall preparation actions.
- Administrator Protection is detected and per-user cleanups refuse under it.
- Fixes for Windows 11 24H2 (Wi-Fi, update removal, Copilot, power plan).
- Cancel and timeouts end the whole process tree.

## 1.19.0 - 2026-10-17

- Light theme, with an Auto/Light/Dark setting.
- A redacted report for the client also keeps the technician's full one.
- Setup and the uninstaller notice a running PortableFix.

## 1.18.0 - 2026-10-16

- Five new read-only reports; an action that disables machine-wide
  third-party Office add-ins, with undo.
- The computer name is masked in redacted reports and hand-off packages.
- `PortableFix-Setup.exe` has a published SHA-256 file.

## 1.17.1 - 2026-10-11

- The `%ProgramData%\PortableFix` backup folder is locked down before a backup
  or an undo uses it.
- Symptom-first dashboard, settings menu, batch progress with an estimate.

## 1.17.0 - 2026-10-11

- Reports: attention strip, health tiles, light and dark theme, better print.
- Redaction masks e-mails, account SIDs, local accounts, network names and
  domains.
- Many catalog fixes: honest success and failure results, undo that restores
  the previous state, and per-user actions that follow the signed-in user.
- The updater refuses a package that is not newer and finishes an interrupted
  swap.
- The window fits a 1366 x 768 screen at 125 % scaling; the language can be
  switched without losing the selection.

## 1.16.1 - 2026-10-02

- The release signing key was replaced.

## 1.16.0 - 2026-10-02

- Coloured console, time per action and copy of the batch summary.
- New debloat, cleanup and security checks (WDigest, exploit mitigations).
- Debloat no longer clears neighbouring values in shared registry keys.

## 1.15.0 - 2026-09-29

- Releases are signed (ed25519). The updater installs only signed packages
  and the app blocks built-in modules that do not match the signed manifest.
- Autostart views read the signed-in user's registry hive.
- A batch continued after a restart keeps its selected items; the command
  line saves the registry hives before the first DESTRUCTIVE action.

## 1.14.0 - 2026-09-29

- New module M24: second-opinion scans with AdwCleaner, Microsoft Safety
  Scanner and Kaspersky KVRT.
- "Client's complaint" field that suggests matching diagnostics and fixes.
- Missing administrator rights are reported before a restore point or a panel
  action starts.

## 1.13.0 - 2026-09-27

- Actions can offer a list of items to pick from; autostart entries can be
  disabled one by one, with an exact undo.
- Actions that are already applied are skipped.
- Command line without a window (`--preset`).
- Health per area (OK, Attention, Critical, Unknown) replaces the score.
- Own actions in `UserModules/`; `Vendor/` is part of the integrity check.
