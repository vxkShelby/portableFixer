# Installs the pinned cargo-auditable, which writes the crate list of App\pfx.exe
# into the exe (build.ps1 -Phase engine). Built from the crates.io source: the
# SHA256 pins the package, and its own Cargo.lock (--locked) every crate it needs.
# rust.yml reads $version and $sha256 below to check those crates for advisories.
$ErrorActionPreference = "Stop"
$version = "0.7.8"
$sha256 = "fb53604bb3adb21bf08e2ba8277a9b6aa33e3d67345adf53f9889a71b3978cf2"

$work = Join-Path ([IO.Path]::GetTempPath()) "cargo-auditable-$([guid]::NewGuid())"
New-Item -ItemType Directory -Path $work | Out-Null
# From rust\, so rust-toolchain.toml picks the compiler here too.
Push-Location "$(Split-Path -Parent $PSScriptRoot)\rust"
try {
    $crate = "$work\cargo-auditable.crate"
    $ProgressPreference = "SilentlyContinue"
    Invoke-WebRequest -UseBasicParsing "https://static.crates.io/crates/cargo-auditable/cargo-auditable-$version.crate" -OutFile $crate
    $actual = (Get-FileHash -Algorithm SHA256 -LiteralPath $crate).Hash
    if ($actual -ne $sha256) { throw "cargo-auditable $version has SHA256 $actual, expected $sha256" }
    # Not Git's tar: that one reads "C:" as a remote host.
    & "$env:SystemRoot\System32\tar.exe" -xzf $crate -C $work
    if ($LASTEXITCODE -ne 0) { throw "could not unpack $crate" }
    cargo install --locked --force --path "$work\cargo-auditable-$version"
    if ($LASTEXITCODE -ne 0) { throw "cargo install failed with exit code $LASTEXITCODE" }
} finally {
    Pop-Location
    Remove-Item -LiteralPath $work -Recurse -Force
}
