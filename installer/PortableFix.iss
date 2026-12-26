; Inno Setup script for PortableFix.
; Compile with ISCC.exe (Inno Setup 6+) from the repo root:
;   ISCC installer\PortableFix.iss
; Bump MyAppVersion together with portablefix/version.py on every release;
; scripts\build.ps1 refuses to build when they differ, and passes the checked
; value as /DMyAppVersion (hence #ifndef: a command-line define wins).
#define MyAppName "PortableFix"
#ifndef MyAppVersion
#define MyAppVersion "1.26.1"
#endif
#define MyAppPublisher "vxkShelby"
#define MyAppURL "https://github.com/vxkShelby/portableFixer"
#define RepoRoot ".."

[Setup]
AppId={{B4E6C6A0-3F5D-4B7C-9E1A-2C8D6F0A1B3E}
; Setup/uninstaller refuse to touch a running app: this is the single-instance
; mutex main.py already holds for the whole process lifetime (_SINGLE_INSTANCE_MUTEX_NAME;
; tests/test_main.py keeps the two equal). Do not rename one without the other.
AppMutex=Global\PortableFix_SingleInstance_Mutex
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppUpdatesURL={#MyAppURL}/releases
; #MyAppName is appended automatically -> suggested default is "...\PortableFix"
DefaultDirName={autopf}\{#MyAppName}
; Without this, Inno's "auto" default for the Select Destination Location
; page skips it whenever the default path looks fine to it (which is always,
; with PrivilegesRequired=lowest) - users never get a chance to pick.
DisableDirPage=no
DefaultGroupName={#MyAppName}
; Lets the user choose install-for-me (no admin, works for a USB drive path
; too - it is just a folder) vs install-for-all-users (Program Files, needs
; admin). PortableFix launches non-elevated and only elevates on demand via
; its own in-app "Restart as Administrator" button, so the installer does
; not need to force admin up front.
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=commandline dialog
DisableProgramGroupPage=yes
OutputDir={#RepoRoot}\Output
OutputBaseFilename=PortableFix-Setup
LicenseFile={#RepoRoot}\LICENSE
SetupIconFile={#RepoRoot}\portablefix.ico
UninstallDisplayIcon={app}\portablefix.ico
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ArchitecturesInstallIn64BitMode=x64compatible

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop shortcut"; GroupDescription: "Additional shortcuts:"

[Files]
Source: "{#RepoRoot}\App\*"; DestDir: "{app}\App"; Flags: ignoreversion recursesubdirs createallsubdirs
; Data\ by allowlist, like the portable zip: on the build machine it also
; holds that machine's settings.json and update status, which would ship to
; every user and overwrite their settings on each reinstall.
Source: "{#RepoRoot}\Data\SHA256SUMS"; DestDir: "{app}\Data"; Flags: ignoreversion
Source: "{#RepoRoot}\Data\PortableFix-SelfSigned.cer"; DestDir: "{app}\Data"; Flags: ignoreversion
Source: "{#RepoRoot}\Data\.gitkeep"; DestDir: "{app}\Data"; Flags: ignoreversion
Source: "{#RepoRoot}\Modules\*"; DestDir: "{app}\Modules"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#RepoRoot}\Vendor\*"; DestDir: "{app}\Vendor"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#RepoRoot}\PortableFix.cmd"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#RepoRoot}\portablefix.ico"; DestDir: "{app}"; Flags: ignoreversion

; The two delete sections below take whole folders by name. That is safe only
; because PrepareToInstall ([Code]) refuses a folder where any of these names
; belongs to something else; tests/test_updater.py keeps its list complete.

; What an in-app update leaves behind when it was interrupted: its staged
; package and the backups of the replaced folders. They belong to the version
; being replaced or removed, and Inno Setup only deletes files it installed.
[InstallDelete]
Type: filesandordirs; Name: "{app}\_update_stage"
Type: filesandordirs; Name: "{app}\App.old"
Type: filesandordirs; Name: "{app}\Modules.old"
Type: filesandordirs; Name: "{app}\Vendor.old"
Type: filesandordirs; Name: "{app}\App.failed"
Type: filesandordirs; Name: "{app}\Modules.failed"
Type: filesandordirs; Name: "{app}\Vendor.failed"

; App, Modules and Vendor whole: an in-app update replaces them with files
; this installer never installed, which Inno Setup would otherwise leave.
[UninstallDelete]
Type: filesandordirs; Name: "{app}\App"
Type: filesandordirs; Name: "{app}\Modules"
Type: filesandordirs; Name: "{app}\Vendor"
Type: filesandordirs; Name: "{app}\_update_stage"
Type: filesandordirs; Name: "{app}\App.old"
Type: filesandordirs; Name: "{app}\Modules.old"
Type: filesandordirs; Name: "{app}\Vendor.old"
Type: filesandordirs; Name: "{app}\App.failed"
Type: filesandordirs; Name: "{app}\Modules.failed"
Type: filesandordirs; Name: "{app}\Vendor.failed"

[Icons]
; Through PortableFix.cmd, not App\PortableFix.exe: only the launcher puts
; an App.old stranded by an interrupted update back (the exe cannot restore
; its own folder), and a shortcut straight to the exe would be dead after
; such an update. The cmd starts the exe and exits; runminimized keeps its
; console from flashing. WorkingDir is the install root, never App\: a
; process whose current directory is App\ (the app, or anything it starts)
; blocks the update from renaming that folder.
Name: "{group}\{#MyAppName}"; Filename: "{app}\PortableFix.cmd"; WorkingDir: "{app}"; IconFilename: "{app}\portablefix.ico"; Flags: runminimized
Name: "{group}\Uninstall {#MyAppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\PortableFix.cmd"; WorkingDir: "{app}"; IconFilename: "{app}\portablefix.ico"; Tasks: desktopicon; Flags: runminimized

[Run]
; No runasoriginaluser: Inno's de-elevation trick for that flag (used to
; avoid launching the app elevated right after an admin-mode/per-machine
; install) is a known-fragile mechanism that can fail outright with
; "error 740: the requested operation requires elevation" on some systems
; instead of falling back gracefully - a hard crash on first launch is
; worse than the one-time cosmetic issue of the very first post-install
; launch coming up elevated after an admin install. Every later launch
; (Start Menu/Desktop shortcut, or a per-user install) is unaffected -
; the app's own manifest is asInvoker, so those always start non-elevated.
; The launcher and WorkingDir as on the shortcuts; left out, the working
; directory would default to App\.
Filename: "{app}\PortableFix.cmd"; WorkingDir: "{app}"; Description: "Launch {#MyAppName} now"; Flags: nowait postinstall skipifsilent runminimized

[Code]
// The install, the in-app update and the uninstall replace or delete these
// folders whole, so installing over another program's App\ would lose it.
// PortableFix.cmd counts as "ours" too: an antivirus may have removed the
// exe, and reinstalling is the repair for that.
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Names: TArrayOfString;
  I: Integer;
begin
  Result := '';
  if FileExists(ExpandConstant('{app}\PortableFix.cmd')) or FileExists(ExpandConstant('{app}\App\PortableFix.exe')) then
    Exit;
  Names := ['App', 'Modules', 'Vendor', '_update_stage', 'App.old', 'Modules.old', 'Vendor.old',
    'App.failed', 'Modules.failed', 'Vendor.failed'];
  for I := 0 to GetArrayLength(Names) - 1 do
    if DirExists(ExpandConstant('{app}\') + Names[I]) then
    begin
      Result := ExpandConstant('{app}') + ' already contains a folder named "' + Names[I] +
        '" that does not belong to PortableFix, and installing here would delete it. Run Setup again and choose an empty folder.';
      Exit;
    end;
end;
