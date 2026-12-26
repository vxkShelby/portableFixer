# scripts/build.ps1
# The whole release build as one ordered pipeline. Every step stops the
# build when it fails (exit codes are checked), so a half-built release can
# never sit in Output\ looking finished:
#    1. portablefix/version.py, installer/PortableFix.iss and -Tag agree
#    2. the PyInstaller in use is the one pinned in requirements-build.txt
#    3. cargo auditable -> App\pfx.exe (the Rust engine), then
#       PyInstaller -> App\PortableFix.exe
#    4. optional: sign both
#    5. Data\SHA256SUMS - after signing, which changes the exe's hash -
#       then its ed25519 signature (sign_release.py, research G32)
#    6. verify_release.py --tree
#    7. build_release_zip.ps1 -> Output\PortableFix-Portable.zip (+ .sha256),
#       then the .sha256's signature
#    8. verify_release.py --zip - stages the zip exactly like the clients do
#    9. ISCC -> Output\PortableFix-Setup.exe
#   10. optional: sign PortableFix-Setup.exe
#
# -Phase runs one part of that pipeline so the release key never sits in the
# environment of PyInstaller, its hooks or Inno Setup (review S4):
# release.yml also gives the signing its own job, on a machine where neither
# PyInstaller nor Inno Setup ever ran (review M6).
#   engine     App\pfx.exe alone (steps 1, 3-4)  (no key; needs Rust, no Python packages)
#   build      steps 1-5 without the signature  (no key in the environment)
#   (caller)   sign_release.py Data\SHA256SUMS    (key, nothing else runs)
#   zip        steps 6-7 without the signature  (no key)
#   (caller)   sign_release.py Output\PortableFix-Portable.zip.sha256 (key)
#   installer  steps 8-10                       (no key)
# A phase refuses to run while the key is set; -Phase all (the default) is
# the whole pipeline in one process, signing included, as before.
# .github/workflows/release.yml runs the phases.
#
# The engine needs rustup, the MSVC linker and the pinned cargo-auditable
# (scripts\install_cargo_auditable.ps1). -NoEngine builds without it, for
# development only: -Tag refuses it.
#
# Release build (from a PowerShell prompt in the repo root):
#   .\scripts\build.ps1 -Tag v1.12.0
# With signing - the script block gets the file to sign:
#   .\scripts\build.ps1 -Tag v1.12.0 -SignCommand { param($File) signtool sign /fd SHA256 /a /tr http://timestamp.digicert.com /td SHA256 $File }
# -Python picks the interpreter that has requirements-build.txt installed
# (default: python).
#
# The release key (research G32) comes from the environment variable
# PORTABLEFIX_RELEASE_SIGNING_KEY - in practice the GitHub Actions secret of
# that name, as .github/workflows/release.yml runs this script. A -Tag build
# refuses to start without it; a development build without it is unsigned,
# skips the zip check and cannot be installed by any client's updater.
param(
    [string]$Tag = "",
    [scriptblock]$SignCommand = $null,
    [string]$Python = "python",
    [ValidateSet("all", "engine", "build", "zip", "installer")]
    [string]$Phase = "all",
    # A development build without App\pfx.exe (no Rust toolchain needed).
    [switch]$NoEngine,
    # Refuse an Inno Setup other than the pinned one (always on with -Tag).
    [switch]$RequirePinnedIscc
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$distStage = "$root\App"
$zipPath = "$root\Output\PortableFix-Portable.zip"
# The Inno Setup a release is built with: choco install innosetup
# --version=$pinnedInnoVersion (release.yml, tests.yml build-smoke). The
# fingerprint covers every file of that install but its own uninstaller
# (Get-IsccFingerprint); it changes only with the pin.
$pinnedInnoVersion = "6.7.1"
$pinnedIsccFingerprint = "0821e9ba6f61d5e47698ce7ae8e81a51137f93dab4273cb60d63d12644fe810c"

function Invoke-Step([string]$Name, [scriptblock]$Command) {
    Write-Host "==> $Name"
    # Reset first: a step made only of cmdlets never sets it, and must not
    # inherit the previous native command's code.
    $global:LASTEXITCODE = 0
    & $Command
    if ($LASTEXITCODE -ne 0) {
        throw "$Name failed with exit code $LASTEXITCODE"
    }
}

# SHA256 over the sorted "relative path  SHA256" lines of every file in
# ISCC.exe's folder but unins*: the compiler, its DLLs, the Setup.e32 and
# SetupLdr stubs built into every installer, and the language files.
function Get-IsccFingerprint([string]$IsccPath) {
    $dir = Split-Path -Parent $IsccPath
    [string[]]$lines = @(Get-ChildItem -LiteralPath $dir -Recurse -File |
        Where-Object { $_.Name -notlike "unins*" } |
        ForEach-Object { "{0}  {1}" -f $_.FullName.Substring($dir.Length + 1).ToLowerInvariant(), (Get-FileHash -Algorithm SHA256 -LiteralPath $_.FullName).Hash })
    [Array]::Sort($lines, [StringComparer]::Ordinal)
    $bytes = [Text.Encoding]::UTF8.GetBytes(($lines -join "`n") + "`n")
    # Not SHA256.Create(): that class refuses to run under the Windows FIPS policy.
    $sha = New-Object Security.Cryptography.SHA256CryptoServiceProvider
    try { return (-join ($sha.ComputeHash($bytes) | ForEach-Object { $_.ToString("x2") })) } finally { $sha.Dispose() }
}

function Invoke-Signing([string]$File) {
    if (-not $SignCommand) { return }
    Invoke-Step "Sign $File" { & $SignCommand $File }
    $signature = Get-AuthenticodeSignature -LiteralPath $File
    if (-not $signature.SignerCertificate) {
        throw "$File carries no signature after the sign command ran"
    }
}

if ($NoEngine -and ($Tag -or $Phase -eq "engine")) {
    throw "-NoEngine is for development builds only - a release ships App\pfx.exe"
}

# 1. One version everywhere. A release whose exe reports an older version
# than its tag is offered to its own users as an update forever.
$versionText = Get-Content -LiteralPath "$root\portablefix\version.py" -Raw
if (-not ($versionText -match 'APP_VERSION\s*=\s*"([^"]+)"')) {
    throw "APP_VERSION not found in portablefix\version.py"
}
$appVersion = $Matches[1]
$issText = Get-Content -LiteralPath "$root\installer\PortableFix.iss" -Raw
if (-not ($issText -match '#define\s+MyAppVersion\s+"([^"]+)"')) {
    throw "MyAppVersion not found in installer\PortableFix.iss"
}
$issVersion = $Matches[1]
if ($issVersion -ne $appVersion) {
    throw "Version mismatch: portablefix\version.py says $appVersion, installer\PortableFix.iss says $issVersion"
}
if ($Tag) {
    $tagVersion = $Tag -replace '^v', ''
    if ($tagVersion -ne $appVersion) {
        throw "Version mismatch: tag $Tag, but portablefix\version.py says $appVersion"
    }
} else {
    Write-Warning "No -Tag given: a development build, not checked against a release tag."
}
Write-Host "Building PortableFix $appVersion"

# build_release_zip.ps1 and the installer copy App\, Modules\ and Vendor\ from
# the working tree wholesale, so an untracked or ignored file there (a stray
# __pycache__, a scratch copy) would ship signed. App\ holds the two built exes
# and nothing else. A release is built from a clean checkout; a development build
# only gets told.
$strayFiles = @()
$gitChecked = $false
if (Get-Command git -ErrorAction SilentlyContinue) {
    $global:LASTEXITCODE = 0
    try {
        $listing = @(& git -C $root clean -ndx -- Modules Vendor 2>$null)
        $gitChecked = ($LASTEXITCODE -eq 0)
        $strayFiles = @($listing | Where-Object { $_ })
        $strayFiles += @(Get-ChildItem -LiteralPath $distStage -Recurse -Force -ErrorAction SilentlyContinue |
            Where-Object { $_.FullName -notin "$distStage\PortableFix.exe", "$distStage\pfx.exe" } | ForEach-Object { $_.FullName })
    } catch {
        # Windows PowerShell 5.1 turns a native command's stderr into an error.
        $gitChecked = $false
    }
    $global:LASTEXITCODE = 0
}
if ($strayFiles.Count -gt 0) {
    $message = "App\, Modules\ or Vendor\ hold files that do not belong to the release - they would ship in the zip and installer:`n  " + ($strayFiles -join "`n  ")
    if ($Tag) { throw $message }
    Write-Warning $message
} elseif ($Tag -and -not $gitChecked) {
    throw "Could not check Modules\ and Vendor\ for untracked files (git missing or not a checkout) - a release is built from the repository checkout"
}

# Checked before anything is built: an unsigned release is refused by every
# client (updater.download_update, update_swap.stage_update).
# IsNullOrWhiteSpace: a secret that is only blanks is no key.
$keySet = -not [string]::IsNullOrWhiteSpace($env:PORTABLEFIX_RELEASE_SIGNING_KEY)
if ($Phase -ne "all") {
    if ($keySet) {
        throw "-Phase $Phase must run without PORTABLEFIX_RELEASE_SIGNING_KEY in the environment - only scripts/sign_release.py gets the key"
    }
    # The caller signs between the phases; a -Tag build must come out signed.
    $signRelease = $false
    $expectSigned = [bool]$Tag
} else {
    $signRelease = $keySet
    $expectSigned = $keySet
    if ($Tag -and -not $signRelease) {
        throw "PORTABLEFIX_RELEASE_SIGNING_KEY is not set - a release build must be signed (run it through .github/workflows/release.yml)"
    }
    if (-not $signRelease) {
        Write-Warning "PORTABLEFIX_RELEASE_SIGNING_KEY not set: an unsigned development build that no updater will install."
    }
}
$runEngine = $Phase -in "all", "engine" -and -not $NoEngine
$runBuild = $Phase -in "all", "build"
$runZip = $Phase -in "all", "zip"
$runInstaller = $Phase -in "all", "installer"

# 2. The pinned PyInstaller: its bootloader is part of what the frozen
# update test (tests.yml, frozen-update-e2e) proved to work.
if ($runBuild) {
$pinLine = @(Get-Content -LiteralPath "$root\requirements-build.txt" | Where-Object { $_ -match '^\s*pyinstaller\s*==' })
if ($pinLine.Count -ne 1) {
    throw "requirements-build.txt must pin pyinstaller==<version> exactly once"
}
$pinned = ($pinLine[0] -replace '^\s*pyinstaller\s*==\s*', '').Trim()
$global:LASTEXITCODE = 0
$installed = ""
try {
    $installed = (& $Python -m PyInstaller --version | Out-String).Trim()
} catch {
    $global:LASTEXITCODE = 1
}
if ($LASTEXITCODE -ne 0) {
    throw "Could not run PyInstaller through '$Python' - pip install -r requirements-build.txt, or pass -Python"
}
if ($installed -ne $pinned) {
    throw "PyInstaller $installed is installed, but requirements-build.txt pins $pinned - pip install -r requirements-build.txt"
}
}

# The install folder first: on PATH there may be only a Chocolatey shim,
# whose folder is not Inno Setup's and fails the fingerprint check.
$isccPath = $null
foreach ($candidate in @(
    "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
    "$env:ProgramFiles\Inno Setup 6\ISCC.exe"
)) {
    if (Test-Path $candidate) { $isccPath = $candidate; break }
}
if (-not $isccPath) { $isccPath = (Get-Command ISCC.exe -EA SilentlyContinue).Source }
if ((-not $isccPath) -and ($Tag -or $RequirePinnedIscc) -and $runInstaller) {
    # Checked before anything is built: a release is published with its
    # installer, and a stale Setup.exe left in Output\ by an earlier build
    # must not be uploaded in its place.
    throw "Inno Setup (ISCC.exe) not found - a release build needs it. Install it from https://jrsoftware.org/isinfo.php"
}
if ($runBuild -and $Tag -and (Test-Path -LiteralPath "$root\Output")) {
    # Nothing from an earlier build may be uploaded next to this one's assets.
    Remove-Item -Path "$root\Output\*" -Recurse -Force
}

# 3a, 4a. The Rust engine. Its folder decides the compiler
# (rust-toolchain.toml) and the linker flags (.cargo\config.toml).
if ($NoEngine) {
    Write-Warning "-NoEngine: a development build without App\pfx.exe."
    # One left by an earlier build must not ship as this build's.
    Remove-Item -LiteralPath "$distStage\pfx.exe" -Force -ErrorAction SilentlyContinue
}
if ($runEngine) {
Push-Location "$root\rust"
try {
    $channel = [regex]::Match((Get-Content -LiteralPath "rust-toolchain.toml" -Raw), 'channel\s*=\s*"([^"]+)"').Groups[1].Value
    $auditable = [regex]::Match((Get-Content -LiteralPath "$root\scripts\install_cargo_auditable.ps1" -Raw), '\$version = "([^"]+)"').Groups[1].Value
    if (-not $channel -or -not $auditable) { throw "no pinned Rust or cargo-auditable version found" }
    if (-not (Get-Command cargo -ErrorAction SilentlyContinue)) {
        throw "cargo not found - install rustup, or pass -NoEngine for a development build without App\pfx.exe"
    }
    $rustc = (& rustc --version | Out-String).Trim()
    if ($rustc -notlike "rustc $channel *") { throw "'$rustc' is in use, but rust\rust-toolchain.toml pins $channel" }
    if (-not (& cargo install --list | Where-Object { $_ -match "^cargo-auditable v$([regex]::Escape($auditable))[ :]" })) {
        throw "cargo-auditable $auditable is not installed - run scripts\install_cargo_auditable.ps1, or pass -NoEngine for a development build"
    }
    Remove-Item -LiteralPath "$distStage\pfx.exe" -Force -ErrorAction SilentlyContinue
    # --target-dir: where the copy below looks, whatever CARGO_TARGET_DIR says.
    Invoke-Step "Rust engine" { cargo auditable build --locked --release -p pfx --target-dir "$root\rust\target" }
} finally {
    Pop-Location
}
New-Item -ItemType Directory -Force -Path $distStage | Out-Null
Copy-Item -LiteralPath "$root\rust\target\release\pfx.exe" -Destination "$distStage\pfx.exe"
Invoke-Step "Engine size budget" { & $Python "$root\scripts\check_exe_budget.py" "$distStage\pfx.exe" }
Invoke-Step "The engine starts" { & "$distStage\pfx.exe" --help | Out-Null }
Invoke-Signing "$distStage\pfx.exe"
}

if ($runBuild) {
# The exe's Properties > Details (also what AV reputation looks at).
$verParts = @(($appVersion -split '[^0-9]+') | Where-Object { $_ } | Select-Object -First 4)
while ($verParts.Count -lt 4) { $verParts += "0" }
$verTuple = $verParts -join ", "
$versionFile = "$root\build\version_info.txt"
New-Item -ItemType Directory -Force -Path "$root\build" | Out-Null
Set-Content -LiteralPath $versionFile -Encoding ascii -Value @"
VSVersionInfo(
  ffi=FixedFileInfo(filevers=($verTuple), prodvers=($verTuple)),
  kids=[
    StringFileInfo([StringTable('040904B0', [
      StringStruct('CompanyName', 'vxkShelby'),
      StringStruct('FileDescription', 'PortableFix'),
      StringStruct('FileVersion', '$appVersion'),
      StringStruct('InternalName', 'PortableFix'),
      StringStruct('LegalCopyright', 'Copyright (c) vxkShelby'),
      StringStruct('OriginalFilename', 'PortableFix.exe'),
      StringStruct('ProductName', 'PortableFix'),
      StringStruct('ProductVersion', '$appVersion')])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
"@

# 3. --onefile bundles everything (bootloader + all Python bytecode + deps)
# into a single .exe. This matters for auto-update: swapping just the
# .exe is a complete, correct update. With the old --onedir layout the
# actual app code lived in a separate _internal/PYZ-00.pyz next to a
# thin bootloader .exe, so swapping only the .exe would have left stale
# code running.
# What goes in (and the Qt DLLs, plugins and translations left out) is in
# scripts\PortableFix.spec; check_exe_budget.py then fails the build when the
# exe grows past its size budget or a banned file is back in the archive.
Invoke-Step "PyInstaller" {
    & $Python -m PyInstaller --noconfirm --distpath $distStage --workpath "$root\build" "$root\scripts\PortableFix.spec"
}
Invoke-Step "Exe size budget" { & $Python "$root\scripts\check_exe_budget.py" "$distStage\PortableFix.exe" }

# 4.
Invoke-Signing "$distStage\PortableFix.exe"

# 5-6. The manifest comes after the last change to App\ - generated before
# signing, it flagged every signed copy as tampered.
Invoke-Step "SHA256SUMS" { & $Python "$root\scripts\generate_sha256sums.py" "$root" }
if ($signRelease) {
    Invoke-Step "Sign SHA256SUMS" { & $Python "$root\scripts\sign_release.py" "$root\Data\SHA256SUMS" }
}
}

if ($runZip) {
$engineArgs = @(if ($NoEngine) { "--no-engine" })
Invoke-Step "Verify the built tree" { & $Python "$root\scripts\verify_release.py" --tree "$root" @engineArgs }

# 7-8. The .sha256 is signed too: it covers the whole zip, including
# PortableFix.cmd and Data\, which SHA256SUMS does not.
Invoke-Step "Release zip" { & "$root\scripts\build_release_zip.ps1" }
if ($signRelease) {
    Invoke-Step "Sign the zip's .sha256" { & $Python "$root\scripts\sign_release.py" "$zipPath.sha256" }
}
}

if ($runInstaller) {
if ($expectSigned) {
    Invoke-Step "Verify the release zip" { & $Python "$root\scripts\verify_release.py" --zip "$zipPath" }
} else {
    Write-Warning "Unsigned development build: verify_release.py --zip skipped (clients would refuse this zip)."
}

# 9-10. ISCC compiles the installer that ships; for a release only the
# pinned, unmodified Inno Setup may (review S4).
if ($isccPath) {
    $fingerprint = Get-IsccFingerprint $isccPath
    if ($fingerprint -ne $pinnedIsccFingerprint) {
        $message = "$isccPath is not the pinned Inno Setup $pinnedInnoVersion (fingerprint $fingerprint) - choco install innosetup --version=$pinnedInnoVersion --force --allow-downgrade"
        if ($Tag -or $RequirePinnedIscc) { throw $message }
        Write-Warning $message
    }
    Invoke-Step "Inno Setup" { & $isccPath "/DMyAppVersion=$appVersion" "$root\installer\PortableFix.iss" }
    Invoke-Signing "$root\Output\PortableFix-Setup.exe"
    Write-Host "Installer written to $root\Output\PortableFix-Setup.exe"
} else {
    Write-Host "Inno Setup (ISCC.exe) not found - skipped building PortableFix-Setup.exe. Install it from https://jrsoftware.org/isinfo.php to also produce the installer."
}
}

Write-Host "Build of $appVersion complete. Run PortableFix.cmd from $root to launch."
