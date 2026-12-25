"""Checks a release before it is published; exit code 0 only when it is
sound. scripts/build.ps1 runs it twice:

  verify_release.py --tree <repo>   after generate_sha256sums.py
  verify_release.py --zip <zip>     after build_release_zip.ps1

and the release workflow runs it once more on the installer:

  verify_release.py --setup <exe> [--setup-sha <file>]

--tree: Data/SHA256SUMS covers exactly the files under App/, Modules/ and
Vendor/, with their current hashes. A manifest generated before the exe was signed
(or rebuilt) is a tamper warning on every launch of every copy. App/ must
hold PortableFix.exe and pfx.exe (the Rust engine) and nothing else;
--no-engine allows a development tree without pfx.exe. --signed also requires
the release key's signature on Data/SHA256SUMS (the tree the installer packs).

--zip: the zip is staged with update_swap.stage_update, the very code the
clients run, so a package they would refuse never gets published. On top of
that it applies the release rules clients cannot enforce: Data/ holds only
the allowlist (never a build machine's settings.json), the manifest covers
the whole App/, Modules/ and Vendor/, the icon is there, and the .sha256 file next
to the zip matches it. Both SHA256SUMS (checked by stage_update) and the
.sha256 must carry the release key's signature (scripts/sign_release.py).

--setup: PortableFix-Setup.exe against its PortableFix-Setup.exe.sha256,
byte for byte '<lowercase sha256>  PortableFix-Setup.exe' + one LF. That
file is unsigned and informational, for people - no client reads it.
"""
import argparse
import re
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from portablefix import signing
from portablefix.sha256sums import TARGET_DIRS, compute_sha256, parse_manifest_version, parse_sha256sums
from portablefix.update_swap import (
    DATA_ALLOWLIST,
    MANIFEST_EXE,
    ROOT_ALLOWLIST,
    UpdateStageError,
    stage_update,
)


ENGINE_EXE = "App/pfx.exe"


def _manifest_problems(root: Path) -> list[str]:
    sums_path = root / "Data" / "SHA256SUMS"
    if not sums_path.is_file():
        return ["Data/SHA256SUMS is missing - run scripts/generate_sha256sums.py"]
    try:
        manifest = parse_sha256sums(sums_path)
        version = parse_manifest_version(sums_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as exc:
        return [f"Data/SHA256SUMS is unreadable: {exc}"]
    problems = []
    if version is None:
        # The shipped app refuses such a package (update_swap._verify_manifest).
        problems.append("Data/SHA256SUMS names no version - run scripts/generate_sha256sums.py")
    if MANIFEST_EXE not in manifest:
        problems.append(f"Data/SHA256SUMS does not list {MANIFEST_EXE}")
    # Same file set as scripts/generate_sha256sums.py collects.
    present = {
        path.relative_to(root).as_posix(): path
        for target in TARGET_DIRS
        if (root / target).is_dir()
        for path in (root / target).rglob("*")
        if path.is_file()
    }
    present.update({name: root / name for name in ROOT_ALLOWLIST if (root / name).is_file()})
    for rel in sorted(set(manifest) - set(present)):
        problems.append(f"{rel} is listed in Data/SHA256SUMS but missing")
    for rel in sorted(set(present) - set(manifest)):
        problems.append(f"{rel} is not in Data/SHA256SUMS - regenerate it after the last build or signing step")
    for rel in sorted(set(manifest) & set(present)):
        if compute_sha256(present[rel]) != manifest[rel]:
            problems.append(f"{rel} changed after Data/SHA256SUMS was generated (stale manifest)")
    return problems


def _layout_problems(root: Path, engine: bool = True) -> list[str]:
    problems = []
    for rel in (MANIFEST_EXE, ENGINE_EXE) if engine else (MANIFEST_EXE,):
        if not (root / rel).is_file():
            problems.append(f"{rel} is missing")
    # App\ is first in both exes' DLL search order, and the manifest would
    # sign whatever a build job left there.
    for path in sorted((root / "App").rglob("*")):
        rel = path.relative_to(root).as_posix()
        if rel not in (MANIFEST_EXE, ENGINE_EXE):
            problems.append(f"{rel} must not ship - App/ holds PortableFix.exe and pfx.exe only")
    for name in ("Modules", "Vendor"):
        folder = root / name
        if not folder.is_dir() or not any(folder.iterdir()):
            problems.append(f"{name}/ is missing or empty")
    for name in ROOT_ALLOWLIST:
        if not (root / name).is_file():
            problems.append(f"{name} is missing")
    return problems


def check_tree(root: Path, engine: bool = True, signed: bool = False) -> list[str]:
    """The built tree in the repo. Its Data/ is not checked against the
    allowlist: on the build machine it also holds that machine's own runtime
    files, which build_release_zip.ps1 and the installer leave out."""
    problems = _layout_problems(root, engine) + _manifest_problems(root)
    sums_path = root / "Data" / "SHA256SUMS"
    if signed and sums_path.is_file() and signing.verified_body(sums_path.read_bytes()) is None:
        problems.append("Data/SHA256SUMS is not signed with the PortableFix release key - run scripts/sign_release.py")
    return problems


def _sidecar_problems(zip_path: Path) -> list[str]:
    sidecar = zip_path.with_name(zip_path.name + ".sha256")
    if not sidecar.is_file():
        return [f"{sidecar.name} is missing - clients refuse a release without it"]
    # Research G32: clients (updater.download_update) install nothing whose
    # .sha256 the release key did not sign.
    signed = signing.verified_body(sidecar.read_bytes())
    if signed is None:
        return [f"{sidecar.name} is not signed with the PortableFix release key - run scripts/sign_release.py"]
    tokens = signed.decode("utf-8", errors="replace").split()
    # The updater compares the first token only (updater.download_update).
    if not tokens or tokens[0].lower() != compute_sha256(zip_path):
        return [f"{sidecar.name} does not match {zip_path.name}"]
    return []


def check_zip(zip_path: Path) -> list[str]:
    zip_path = Path(zip_path)
    if not zip_path.is_file():
        return [f"{zip_path} does not exist"]
    problems = _sidecar_problems(zip_path)
    with tempfile.TemporaryDirectory(prefix="pf_verify_") as tmp:
        install_dir = Path(tmp) / "install"
        install_dir.mkdir()
        # stage_update deletes the zip it staged; the release zip must stay.
        copy = Path(tmp) / zip_path.name
        shutil.copyfile(zip_path, copy)
        try:
            # The package is this very version: no newer-than check here.
            staged = stage_update(copy, install_dir, current_version=None)
        except UpdateStageError as exc:
            return problems + [f"clients would refuse this package: {exc}"]
        root = staged.stage_root
        data = root / "Data"
        for extra in sorted(p.name for p in data.iterdir() if p.name not in DATA_ALLOWLIST):
            problems.append(f"Data/{extra} must not ship - only {', '.join(DATA_ALLOWLIST)} may")
        problems += _layout_problems(root) + _manifest_problems(root)
    return problems


def check_setup(setup_path: Path, sha_path: Path | None = None) -> list[str]:
    setup_path = Path(setup_path)
    sha_path = Path(sha_path) if sha_path else setup_path.with_name(setup_path.name + ".sha256")
    if not setup_path.is_file():
        return [f"{setup_path} does not exist"]
    if not sha_path.is_file():
        return [f"{sha_path.name} is missing"]
    # Byte-exact, so a CRLF, BOM or uppercase hex from a careless writer is caught.
    actual = sha_path.read_bytes()
    if actual == f"{compute_sha256(setup_path)}  {setup_path.name}\n".encode():
        return []
    if not re.fullmatch(rb"[0-9a-f]{64}  [^\r\n]+\n", actual):
        return [f"{sha_path.name} is not '<lowercase sha256>  {setup_path.name}' with one LF line ending"]
    return [f"{sha_path.name} does not match {setup_path.name}"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check a PortableFix release before publishing it.")
    parser.add_argument("--tree", type=Path, help="the built repo tree (App/, Modules/, Data/SHA256SUMS)")
    parser.add_argument("--zip", type=Path, help="the finished PortableFix-Portable.zip")
    parser.add_argument("--setup", type=Path, help="the finished PortableFix-Setup.exe")
    parser.add_argument("--setup-sha", type=Path, help="its checksum file (default: <setup>.sha256)")
    parser.add_argument("--no-engine", action="store_true", help="with --tree: a development build without App/pfx.exe")
    parser.add_argument("--signed", action="store_true", help="with --tree: Data/SHA256SUMS must carry the release key's signature")
    args = parser.parse_args(argv)
    if args.tree is None and args.zip is None and args.setup is None:
        parser.error("give --tree, --zip, --setup or a combination")
    if args.setup_sha is not None and args.setup is None:
        parser.error("--setup-sha needs --setup")
    if args.no_engine and (args.zip is not None or args.tree is None):
        parser.error("--no-engine goes with --tree only")
    if args.signed and args.tree is None:
        parser.error("--signed needs --tree")
    problems = []
    if args.tree is not None:
        problems += [f"tree: {p}" for p in check_tree(args.tree, engine=not args.no_engine, signed=args.signed)]
    if args.zip is not None:
        problems += [f"zip: {p}" for p in check_zip(args.zip)]
    if args.setup is not None:
        problems += [f"setup: {p}" for p in check_setup(args.setup, args.setup_sha)]
    for problem in problems:
        print(problem, file=sys.stderr)
    if problems:
        print(f"verify_release: {len(problems)} problem(s) - do not publish this build", file=sys.stderr)
        return 1
    print("verify_release: OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
