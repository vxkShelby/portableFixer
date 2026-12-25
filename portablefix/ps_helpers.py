"""PowerShell helper functions shared by several catalog actions (review A1).

They used to be pasted, byte for byte, at the start of every command that
needed them. Now there is one copy here and helpers_for() puts the ones a
script calls in front of it - in executor.build_execution_plan (command,
preview, check, item listing, cleanup) and in undo.ps1 (action_service).
Only the helpers a script names are added, so a command line is no longer
than it was with the inlined copies (CreateProcess caps it at 32767 chars).

Rules: Windows PowerShell 5.1 syntax, one line each, only helpers that two
or more actions use. Grant-PfAdminTree reads the caller's $trusted.
"""

import re

HELPERS: dict[str, str] = {
    "Remove-PfSafe": (
        "function Remove-PfSafe([string]$Path) { $n = 0; $i = Get-Item -LiteralPath $Path -Force -EA SilentlyContinue; "
        "if (-not $i) { return $n }; $ro = [IO.FileAttributes]::ReadOnly; $rp = [IO.FileAttributes]::ReparsePoint; "
        "$dir = [IO.FileAttributes]::Directory; $dirs = New-Object System.Collections.Generic.List[string]; "
        "$todo = New-Object System.Collections.Generic.Stack[string]; $todo.Push($i.FullName); "
        "while ($todo.Count -gt 0) { $p = $todo.Pop(); "
        "try { $a = [IO.File]::GetAttributes($p) } catch [IO.FileNotFoundException], [IO.DirectoryNotFoundException] { continue } catch { $n++; "
        "continue }; if (($a -band $dir) -and -not ($a -band $rp)) { $dirs.Add($p); "
        "try { foreach ($c in [IO.Directory]::GetFileSystemEntries($p)) { $todo.Push($c) } } catch { $n++ }; "
        "continue }; "
        "try { if ($a -band $rp) { if ($a -band $dir) { [IO.Directory]::Delete($p) } else { [IO.File]::Delete($p) } } else { if ($a -band $ro) { [IO.File]::SetAttributes($p, ($a -bxor $ro)) }; "
        "[IO.File]::Delete($p) } } catch { $n++ } }; for ($k = $dirs.Count - 1; $k -ge 0; $k--) { $d = $dirs[$k]; "
        "$ok = $false; for ($t = 0; $t -lt 3 -and -not $ok; $t++) { if ($t -gt 0) { Start-Sleep -Milliseconds 200 }; "
        "try { $a = [IO.File]::GetAttributes($d); "
        "if (($a -band $ro) -and -not ($a -band $rp)) { [IO.File]::SetAttributes($d, ($a -bxor $ro)) }; "
        "[IO.Directory]::Delete($d); "
        "$ok = $true } catch [IO.FileNotFoundException], [IO.DirectoryNotFoundException] { $ok = $true } catch { } }; "
        "if (-not $ok) { $left = 1; try { $left = @([IO.Directory]::GetFileSystemEntries($d)).Count } catch { }; "
        "if ($left -eq 0) { $n++ } } }; "
        "if ($n -eq 0 -and (Get-Item -LiteralPath $i.FullName -Force -EA SilentlyContinue)) { $n++ }; return $n }"
    ),
    "Get-PfOwnerSid": (
        "function Get-PfOwnerSid([string]$Path) { try { return [string](Get-Acl -LiteralPath $Path -EA Stop).GetOwner([Security.Principal.SecurityIdentifier]).Value } catch { return '' } }"
    ),
    "Grant-PfAdminTree": (
        "function Grant-PfAdminTree([string]$Root) { $rp = [IO.FileAttributes]::ReparsePoint; "
        "$dir = [IO.FileAttributes]::Directory; $todo = New-Object System.Collections.Generic.Stack[string]; "
        "$todo.Push($Root); $done = 0; $foreign = 0; $sw = [Diagnostics.Stopwatch]::StartNew(); "
        "while ($todo.Count -gt 0) { $p = $todo.Pop(); try { $a = [IO.File]::GetAttributes($p) } catch { continue }; "
        "if ((-not ($a -band $dir)) -or ($a -band $rp)) { continue }; "
        "if ($trusted -notcontains (Get-PfOwnerSid $p)) { $foreign++; continue }; takeown /F $p /A | Out-Null; "
        "icacls $p /reset /L /C /Q | Out-Null; $done++; try { $a = [IO.File]::GetAttributes($p) } catch { continue }; "
        "if ($a -band $rp) { continue }; "
        "try { foreach ($c in [IO.Directory]::GetDirectories($p)) { $todo.Push($c) } } catch { }; "
        "if (($done % 1000 -eq 0) -or ($sw.Elapsed.TotalSeconds -ge 10)) { Write-Output ('Ownership/permission reset: ' + $done + ' folder(s) so far...'); "
        "$sw.Restart() } }; "
        "Write-Output ('Ownership/permission reset: ' + $done + ' folder(s) done, ' + $foreign + ' folder(s) not owned by SYSTEM, TrustedInstaller or Administrators left unchanged. Deleting ' + $Root + ' ...') }"
    ),
    "Test-PfRealDir": (
        "function Test-PfRealDir([string]$Base, [string]$Rel) { $p = $Base; "
        "$segs = @('') + @(\"$Rel\".Split('\\') | Where-Object { $_ }); "
        "foreach ($s in $segs) { if ($s) { $p = Join-Path $p $s }; "
        "$i = Get-Item -LiteralPath $p -Force -EA SilentlyContinue; if (-not $i) { return '' }; "
        "if ($i.Attributes -band [IO.FileAttributes]::ReparsePoint) { return ('LINK:' + $i.FullName) }; "
        "if (-not $i.PSIsContainer) { return '' } }; return $i.FullName }"
    ),
    # A path from the user's own hive: '' when it is on a local drive and no folder
    # on the way down from the drive root is a junction or link, else the reason.
    # Checked before any filesystem call, so a UNC path never makes Windows send
    # the account's NTLM credentials. LinkType, not the ReparsePoint attribute:
    # OneDrive's own cloud placeholders are reparse points too.
    "Test-PfLocalPath": (
        "function Test-PfLocalPath([string]$p) { if ($p -notmatch '^[A-Za-z]:\\\\') { return 'not on a local drive' }; "
        "try { if (@('Fixed', 'Removable') -notcontains [string](New-Object IO.DriveInfo($p.Substring(0, 1))).DriveType) "
        "{ return 'not on a local drive' }; $full = [IO.Path]::GetFullPath($p) } catch { return 'not on a local drive' }; "
        "$q = $full.Substring(0, 2); foreach ($s in @($full.Substring(2) -split '\\\\' | Where-Object { $_ })) { $q += '\\' + $s; "
        "$i = Get-Item -LiteralPath $q -Force -EA SilentlyContinue; if (-not $i) { return '' }; "
        "if ($i.LinkType -eq 'Junction' -or $i.LinkType -eq 'SymbolicLink') { return ('behind a junction or link (' + $q + ')') } }; '' }"
    ),
    "Get-PfProfiles": (
        "function Get-PfProfiles([string]$Root, [bool]$Opera) { $rp = [IO.FileAttributes]::ReparsePoint; $out = @(); "
        "if ($Opera -and (Test-Path -LiteralPath (Join-Path $Root 'Preferences') -PathType Leaf)) { $out += '' }; "
        "foreach ($d in @(Get-ChildItem -LiteralPath $Root -Directory -Force -EA SilentlyContinue)) { if ($d.Attributes -band $rp) { continue }; "
        "if ($d.Name -eq 'Default' -or (Test-Path -LiteralPath (Join-Path $d.FullName 'Preferences') -PathType Leaf)) { $out += $d.Name } }; "
        "if ($Opera) { $side = Test-PfRealDir $Root '_side_profiles'; "
        "if ($side -and $side -notlike 'LINK:*') { foreach ($d in @(Get-ChildItem -LiteralPath $side -Directory -Force -EA SilentlyContinue)) { if ($d.Attributes -band $rp) { continue }; "
        "if (Test-Path -LiteralPath (Join-Path $d.FullName 'Preferences') -PathType Leaf) { $out += ('_side_profiles\\' + $d.Name) } } } }; "
        "return $out }"
    ),
    "Get-PfVal": (
        "function Get-PfVal([string]$Key, [string]$Name) { $i = Get-ItemProperty -LiteralPath $Key -Name $Name -EA SilentlyContinue; "
        "if ($i) { $i.$Name } else { $null } }"
    ),
    "Test-PfReparse": (
        "function Test-PfReparse([string]$p) { (Test-Path -LiteralPath $p) -and (([IO.File]::GetAttributes($p) -band [IO.FileAttributes]::ReparsePoint) -ne 0) }"
    ),
    # A backup saved in this visit: written in the last 12 h (UTC, so a DST change
    # does not move it) and not in the future - written while the clock was ahead.
    "Test-PfFresh": (
        "function Test-PfFresh([string]$p) { $t = [IO.File]::GetLastWriteTimeUtc($p); $u = [DateTime]::UtcNow; "
        "($t -le $u) -and ($t -gt $u.AddHours(-12)) }"
    ),
    # Add-Type for C# source. Windows PowerShell compiles it in %TEMP% and loads the
    # DLL from there, so elevated that must not be the user's own folder: it is a new
    # one directly in the Windows folder (not Windows\Temp, whose ACL varies), open to
    # SYSTEM and Administrators only from the moment it exists. S-1-3-4 (owner rights)
    # is needed: the files can belong to the user's own account, and an owner may
    # otherwise change the ACL. Not elevated, %TEMP% is fine.
    "Add-PfType": (
        "function Add-PfType([string]$Code) { $old = $env:TMP, $env:TEMP; $d = ''; try { "
        "if ((New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { "
        "$acl = New-Object Security.AccessControl.DirectorySecurity; "
        "$acl.SetSecurityDescriptorSddlForm('O:BAD:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;RC;;;S-1-3-4)'); "
        "$d = [IO.Path]::GetDirectoryName([Environment]::SystemDirectory) + '\\PortableFix-' + [guid]::NewGuid().ToString('N'); "
        "$null = [IO.Directory]::CreateDirectory($d, $acl); $env:TMP = $env:TEMP = $d }; "
        "Add-Type -TypeDefinition $Code -EA Stop } "
        "finally { $env:TMP, $env:TEMP = $old; if ($d) { try { [IO.Directory]::Delete($d, $true) } catch { } } } }"
    ),
    # The full path of a winget.exe that starts, else a sentence saying why not.
    # Elevated: only the App Installer package under Program Files (from HKLM), and
    # only when its ACL lets nobody but administrators change it - never PATH or the
    # per-user alias. Same rules as winget_updates.find_winget_executable.
    "Get-PfWinget": (
        "function Get-PfWinget { $id = [Security.Principal.WindowsIdentity]::GetCurrent(); "
        "$store = ' (needs App Installer from Microsoft Store; try winget_app_installer_repair).'; "
        "if (-not (New-Object Security.Principal.WindowsPrincipal($id)).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { "
        "$c = Get-Command winget -CommandType Application -EA SilentlyContinue | Select-Object -First 1; "
        "if (-not $c) { return ('winget not available on this machine' + $store) }; $exe = $c.Path } else { "
        "$k = [Microsoft.Win32.RegistryKey]::OpenBaseKey('LocalMachine', 'Registry64').OpenSubKey('SOFTWARE\\Microsoft\\Windows\\CurrentVersion'); "
        "$root = [string]$k.GetValue('ProgramFilesDir') + '\\WindowsApps'; "
        "$d = Get-ChildItem -LiteralPath $root -Directory -Filter 'Microsoft.DesktopAppInstaller_*__8wekyb3d8bbwe' -EA SilentlyContinue | "
        "Where-Object { Test-Path -LiteralPath ($_.FullName + '\\winget.exe') } | Sort-Object { [version]($_.Name.Split('_')[1]) } | Select-Object -Last 1; "
        "if (-not $d) { return ('winget not available: no App Installer package in ' + $root + ', the only place winget is started from as administrator' + $store) }; "
        "$exe = $d.FullName + '\\winget.exe'; "
        "$ok = 'S-1-5-18', 'S-1-5-32-544', 'S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464', 'S-1-3-0', 'S-1-3-4'; "
        "$sid = [Security.Principal.SecurityIdentifier]; "
        "foreach ($p in $root, $d.FullName, $exe) { try { $a = Get-Acl -LiteralPath $p -EA Stop; $who = @($a.GetOwner($sid).Value); "
        "foreach ($r in $a.GetAccessRules($true, $true, $sid)) { if ($r.AccessControlType -eq 'Allow' -and ([int]$r.FileSystemRights -band 0x500D0156) "
        "-and -not ($r.PropagationFlags -band [Security.AccessControl.PropagationFlags]::InheritOnly)) { $who += $r.IdentityReference.Value } } } "
        "catch { return ('winget was not started: the permissions of ' + $p + ' cannot be read (' + $_.Exception.Message + ').') }; "
        "$bad = @($who | Where-Object { $ok -notcontains $_ } | Select-Object -Unique); "
        "if ($bad.Count) { return ('winget was not started: ' + $p + ' can be changed without administrator rights (by ' + ($bad -join ', ') + "
        "'), so a replaced file would run as administrator. Reinstall App Installer or restore the permissions of that folder.') } } }; "
        "$why = ''; try { $null = & $exe --version 2>&1; if ($LASTEXITCODE -ne 0) { $why = 'exit code 0x{0:X8}' -f $LASTEXITCODE } } catch { $why = $_.Exception.Message }; "
        "if ($why) { return ('winget cannot start for the account PortableFix runs as, ' + $id.Name + ' (' + $why + '): App Installer is not registered for this account or is broken. "
        "Sign in to Windows with that account once, or run PortableFix as the signed-in user and use winget_app_installer_repair.') }; $exe }"
    ),
}

_USES = {name: re.compile(r"(?<![\w-])" + re.escape(name) + r"(?![\w-])", re.IGNORECASE) for name in HELPERS}


def helpers_for(script: str) -> str:
    """The definitions `script` calls, each followed by "; ", including the
    helpers those call (Get-PfProfiles -> Test-PfRealDir); "" for none."""
    needed: set[str] = set()
    todo = [script]
    while todo:
        text = todo.pop()
        for name, body in HELPERS.items():
            if name not in needed and _USES[name].search(text):
                needed.add(name)
                todo.append(body)
    return "".join(body + "; " for name, body in HELPERS.items() if name in needed)
