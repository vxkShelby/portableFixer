# Changelog

What changed for people who use PortableFix, newest version first. When a
version is released, its section here is the text of the GitHub release.

Versions up to 1.12.0: see the
[GitHub releases](https://github.com/vxkShelby/portableFixer/releases) and,
for most versions from 1.3.0 on, the `release_notes_<version>.md` files in
this repository.

## Unreleased

- Security: running as administrator, PortableFix and undo.ps1 take the Program
  Files, ProgramData and system drive folders from Windows itself, not from
  environment variables, which a user can change without administrator rights.
- Security: "Disable autologon" and "Trim unused process memory", run as
  administrator, compile their helper code in a folder only administrators can
  open, not in the signed-in user's temp folder, where that user could replace it.
- Security: the packaged app accepts only the signed `Data\SHA256SUMS` of its own
  version. Before, the modules and file list of an older release copied over a
  newer app still loaded. Now no built-in module loads then: always copy a
  release whole (`App`, `Modules`, `Vendor` and `Data\SHA256SUMS`).
- An update cut off while its new folders were being put in place (stick pulled,
  power lost) is finished at the next start when the new program is already there.
- The package now also holds `App\pfx.exe`, the engine rewritten in Rust. The
  window runs its actions, and the command line (`--preset`, `--visits`, ...) its
  work, through it. The present engine takes over when it cannot start, and runs
  everything with `"rust_engine": false` in `Data\settings.json`; also, without
  administrator rights, when you have your own `UserModules` or
  `"allow_modified_modules": true`. The audit log names the engine's run in
  `engine_run`; a line without it was done by the present engine.
  `App\pfx.exe` is checked like every other program file (signed
  `SHA256SUMS`), and its licences are in `Vendor\Licenses\rust-crates.txt`.
- Window: when undo.ps1 cannot be written, the remaining actions that change
  the system are skipped. Uninstalling, leftover cleanup and program updates
  stop the same way. An action that restarts Windows does not run when
  undo.ps1, the report or the audit log cannot be written. A message names
  what was skipped. A failed write no longer destroys the previous undo.ps1.
- Program updates: when the check after an update run ended at once, Refresh and
  the tabs could stay disabled. They now always come back.
- Command line: `--preset` takes built-in and saved names first. Before, a file
  called for example `quick_clean` in the current folder replaced the built-in
  preset. A preset file must now end in `.json` or be given with a path
  (`.\myfile`).
- Command line: when undo.ps1 cannot be written, the remaining actions that
  change the system are skipped; a live run whose pre-flight result cannot be
  written to the audit log does not start.
- A client package with "Redact for the client" also masks names in scanner logs
  saved as UTF-16. A scanner log that is not readable text is left out, and the
  package's README names it. Such a package is no longer refused when an
  unfinished audit line holds an emoji.
- "Select all shown" and Ctrl+A tick only the actions you can see: not those in
  a folded group. When nothing is shown, a message says so.
- The review before a live run names the user whose profile the settings go to,
  when that is not the account PortableFix runs as.
- Switching between "Preview only" and "Apply changes" renames the uninstall and
  program update buttons at once.
- Client package: `.zip` is added to a typed name, and an existing file is
  replaced only after a question.
- Settings: "Check now" answers in the dialog, "Show the files" opens the list of
  changed files, and during a run the language and view say what they wait for.
- "Show selected only" can be left when nothing is ticked any more.
- Program updates: a risk filter no longer hides the list, and "Refresh" stays on
  the "Standard set" and "Ignored" tabs.
- Picking the items of an action is in the app's language, not always in Slovak.
- Saving the job (Ctrl+J) after a switch to the Home view no longer ends in an
  internal error.
- The interface has a new look: calmer colours, one accent, and red only for
  what really changes the PC.
- Hardware tests: every test has a "Not tested" button, the keyboard test can
  be left with the keyboard (hold Esc for one second), and pressed keys and
  finished touchpad targets get a check mark and a count, not only a colour.
- Hardware tests: a checklist of all nine checks with their results, ready to
  be placed on the job page.
- Uninstaller and program updates are real lists: sortable columns, a details
  line for the focused row, a count of what is ticked, and the result of each
  item in its row. Uninstalling asks for a tick before the red button works;
  a per-user uninstall command is confirmed one entry at a time.
- Batch results: one sentence says what happened, failed actions come first,
  "Open report" is the one main button. "Select the failed ones" replaces the
  selection and asks first if you ticked something else since; recommended
  fixes are added to the selection.
- Client package: a dialog with the path, the Windows diagnostics tick (off
  every time) and whether the copy is redacted.
- Undo view: lists what the script reverts and what it cannot, then the
  script, then numbered steps to run it.
- Delete old client data: a checklist, so single items can be kept, and a
  confirmation with a tick; the result stays in the dialog.
- New Reports page in the navigation: saved runs as a list with report, undo
  and client package for the focused run. The Reports folder, the visits log
  and "Purge client data" moved from the settings menu to its "More" menu.
  The Job page shows the hardware tests as a checklist.
- PortableFix update: the questions have "Download update" / "Restart and
  update" buttons, and work that blocks the restart is named before the click.
- A bar at the bottom always shows what is selected (count, highest risk,
  actions without an undo script, restarts) next to the Run button. While a
  batch runs it shows the progress and Cancel; afterwards the result, with
  the summary, the report and "Select failed".
- The output panel is closed until something writes to it and then takes no
  height; the "Output" button in the bottom bar opens it.
- The navigation has a find box, the number of ticked actions on each entry
  and an "All actions" page. Search results show on "All actions"; a click on
  any entry ends the search.
- Each page has a header with its name, how many actions it has and how many
  are selected, the risk filter (for that page) and one "Select" menu.
- The Dashboard shows the health of the PC right under "Analyze", with "Select
  all recommended". The category tiles are gone; the navigation has them.
- "Job and hand-over" is a page: the job, the hand-over forms and the hardware
  tests. The saved runs are on the Reports page. "Winget updates" is now called
  "Program updates".
- "This PC" (the system panel) opens from the top bar and takes no width when
  closed. It starts closed on screens narrower than 1440 px.
- A preset asks before it replaces a selection made by hand. Health fixes and
  symptoms add to the selection instead of replacing it. Each says in the
  bottom bar what it did.
- Ctrl+A selects the actions of the current page only. On "All actions" it
  needs a search or a risk filter first.
- The settings button opens one Settings dialog: language, look and view,
  technician and company, updates and network, data on this stick, help. The
  settings menu is gone.
- A newer version of PortableFix is a dot on the settings button and a line
  on the Dashboard, not a banner. The language button is gone from the top
  bar; the language is in the settings and on Ctrl+L.
- Whose profile the settings go to is on the account chip in the top bar. A
  row appears only when the signed-in user could not be told for sure or
  under Administrator Protection.
- An internal error shows as a notice with "Open log" until dismissed.
- "Job" is one window with three tabs: the job, the intake and the hand-over.
  Technician, company and redaction are shown there and changed in Settings;
  the separate report branding dialog is gone. A hardware test started from
  the hand-over tab is saved at once.
- Check boxes show a tick, radio buttons a dot, and lists, number and date
  fields have arrows in the theme's colours. The calendar uses the app's
  language and colours.
- The preview of one action opens with its whole output in a box that scrolls
  and has a Copy button. Notices use the same dialog as the questions.
- Deleting a saved preset asks first. Overwriting a preset and exporting
  diagnostics ask with named buttons instead of Yes / No.
- On a small screen with two notices every navigation entry still shows: "+1"
  sits beside the second notice and the list drops the gaps between its groups.
- The HTML report is headed "Service report" with the client, the device and
  the date, and has two parts: the customer's page (what to do, what was found
  and fixed, the state of the PC, intake and hand-over side by side with two
  lines to sign in print) and a folded "Technical record" with everything else,
  on its own pages in print. A run of previews says "Preview only - nothing on
  this PC was changed" at the top. Restart and failures are named once at the
  top and link into the record.
- Security: running as administrator, PortableFix no longer lets a program or
  PowerShell module planted in one of your own folders run with administrator
  rights. The winget actions start only the App Installer package under
  Program Files, after checking that nobody but administrators can change it,
  and say why when they cannot.
- Security: an action for chosen items stops, before it changes anything, when
  the saved list of those items was changed or cannot be read. `undo.ps1` uses
  programs from the Windows folders and PowerShell modules from Windows and
  Program Files only, also when you start it yourself; that window gets its own
  paths back at the end. Undo commands of your own actions must name other
  programs by full path.
- Program names, folders, package ids and command output with HTML in them are
  shown as plain text in tooltips, labels and message boxes, never rendered.
- When the app's folder is not writable, reports, backups and `undo.ps1` go to
  `%LOCALAPPDATA%\PortableFix` instead of `%TEMP%\PortableFix`, where temp
  cleanups could delete them. Settings, reports, backups and undo scripts of an
  earlier version are moved there once. When they cannot be moved (another
  drive, a file in use, running as administrator), the old folder stays in use
  and the temp cleanup leaves it alone. A temp folder outside your user profile
  may be shared, so data there is neither moved nor used: copy it by hand.
- A missing `App\pfx.exe`, for example removed by an antivirus, no longer blocks
  updates or "Restart as administrator"; the app works without it. A changed one
  still does.
- Settings actions with undo, the undo command and the update installer also work
  under the Windows FIPS policy.
- Updates: the installer tries again when an antivirus holds the file that tells
  the app it is ready.
- "Purge client data", run as administrator, also removes the check value of each
  deleted undo script from the registry.
- A damaged `settings.json` with a number of thousands of digits or thousands of
  nested brackets no longer stops the app from starting; it uses the defaults.
- Setup shows the licence and refuses a folder where `App`, `Modules` or
  `Vendor` belongs to another program.
- Two starts at the same moment no longer wait 60 seconds for each other
  without a window.
- The licence texts of all bundled components ship in `Vendor/Licenses/`.
- The "start here" card opens by itself after the first-run wizard and stays
  open until it is closed, also when the language or the view changes.
- Screen readers get a name for every field and list in the main window and
  the job, hand-over, purge, summary and hardware test dialogs.
- The active half of the mode switch no longer has its text cut off.
- The window fits a 1366 x 768 laptop: presets, symptom chips and tiles wrap
  onto more rows, and from the fifth saved preset on they fold behind "More
  presets".
- Without administrator rights the top bar shows a short "read-only" label;
  the explanation and the restart button have a row of their own.
- Text boxes, the search box and the winget progress bars grow with the
  Windows text size, and the small buttons are at least 24 pixels high.
- Tab moves on from the multi-line fields of the job, intake and branding
  forms instead of typing a tab character.
- "What is not working?" knows 11 more problems (new Windows version not
  offered, PIN, OneDrive, Office activation, anti-cheat, Xbox app, missing
  DLL, blocked saving, keyboard layout and more), uses the reports added in
  1.25.0 and finds a problem by its pasted error code (`0x80073712`).
- Command line for scripts: `--list-actions`, `--symptom "<text>"` and
  `--json`. The two queries also answer while the PortableFix window is open,
  and with `--json` a refused start (window open, update running) is JSON too.
- "Diagnostics + fixes" for a BitLocker key prompt no longer ticks the Secure
  Boot 2023 certificate task repair; the text names it for ticking by hand.
- Guided restore and backup check: a file named `Count`, `Keys`, `Remove` or
  `ContainsKey` directly in the backup's `Files` folder no longer breaks the
  comparison with the manifest.
- Running a telemetry, printer removal, System Restore or Windows feature action
  again on a later day no longer overwrites the original values that undo needs.
- Undo of Clear Windows Update policy leftovers refuses a backup file that
  holds any other registry key.
- "Undo…" in the run history shows the undo script of that run and the command
  to run it. PortableFix does not run it by itself. The command is offered only
  for a script that is unchanged since a run made as administrator wrote it
  (its SHA-256 is kept in `HKLM\SOFTWARE\PortableFix`); other scripts are shown
  as not verified, among them those of earlier versions. A run with a tweak
  that restores the exact previous values is verified too: the run reports the
  SHA-256 of the file with those values, and a file changed afterwards gives no
  undo step.
- The registry backup of a leftover cleanup is kept in
  `%ProgramData%\PortableFix`, locked to administrators, instead of the app's
  folder, and undo reports when it cannot be imported.
- Error boxes no longer write file paths and names into `crash.log`, only the
  operation, the error type and its code.
- Uninstalling, winget and closing during a batch ask in one dialog: the risk,
  the complete list, a button that names the action, Cancel as the default.
- Cancel says that it is waiting for the current step, and the running action is
  named above the progress bar.
- Error boxes name what failed and can open the log. Failed actions get a hint
  for a pending restart, a file in use and no network.
- Actions are grouped by topic (Network, Printing, Windows Update...) inside
  each category; a group folds, shows how many actions are selected and can
  be selected as a whole.
- The four "Risk:" pages are now one risk filter above the list. It works
  across all categories and together with the search, and "Select all" ticks
  only the actions the filter shows.
- The live winget update list is on the "Winget updates" page; the dashboard
  keeps one status line with a link.
- New "Hardware tests" page. Its results go into the hand-over form.
- F6 and Shift+F6 move between the parts of the window. Tab goes from action
  to action; the Right arrow reaches a row's preview and details.
- Undo of the High Performance plan switch no longer changes the plan to
  Balanced when the action ran twice or had not switched anything.
- An update run as administrator on a stick or a per-user install checks
  `App` against the signed file list once more before it starts the new
  version, and puts the old one back if a file was changed in between. Its
  script and logs are in `C:\Windows\Temp\PortableFixUpdateLog-*`, not `%TEMP%`.
- Saving a report, writing a crash log or opening a bug report no longer asks WMI
  for the Windows version, which could crash the whole app.
- An update no longer loses its outcome, or its "ready" signal, when another
  program such as an antivirus reads that file at the same moment.
- Undo of "Turn wake timers off" and "Turn USB selective suspend off" no longer
  switches the active power plan and skips plans that were deleted since; before,
  a deleted plan made it fail every time. The descriptions say that undo also
  restores other plans changed in earlier visits.
- A client package with "Redact for the client" keeps UTF-16 scanner logs that
  contain characters such as …, • or ™. They were left out as not readable.
- A report of a visit without actions prints its technical record too.
- The descriptions of "Remove offline/ghost printers" and "Reset entire print
  system" say that undo also re-adds printers removed in earlier visits.
- Autorun, disk health, battery, hosts file and device wake actions also work on
  a PC with the Windows FIPS policy, which blocked the way they computed a hash.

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
