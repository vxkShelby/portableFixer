"""Writes Vendor/Licenses/rust-crates.txt: the licence texts of every crate
compiled into App\\pfx.exe, copied unchanged from the crates themselves.

    python scripts/rust_licenses.py

rust.yml runs it and fails when the committed file is stale, so a changed
rust/Cargo.lock cannot ship without its notices.
"""
import json
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "Vendor" / "Licenses" / "rust-crates.txt"
TARGET = "x86_64-pc-windows-msvc"
LICENSE_FILE = re.compile(r"(licen[sc]e|copying|copyright|notice|unlicense)", re.IGNORECASE)


def _cargo(*args: str) -> str:
    return subprocess.run(["cargo", *args], cwd=ROOT / "rust", check=True, capture_output=True, encoding="utf-8").stdout


def render(crates: list[tuple[str, str, dict[str, str]]]) -> str:
    """crates: (name and version, licence expression, file name -> text)."""
    texts: dict[str, list[str]] = {}
    lines = ["Rust crates compiled into App\\pfx.exe, and their licence texts.",
             "Written by scripts/rust_licenses.py from rust/Cargo.lock - do not edit.", ""]
    for crate, expression, files in crates:
        lines.append(f"{crate}: {expression}" + ("" if files else " (the crate has no licence file)"))
        for name, text in files.items():
            texts.setdefault(text, []).append(f"{crate} ({name})")
    for text, users in texts.items():
        lines += ["", "=" * 78, *users, "-" * 78, text]
    return "\n".join(lines) + "\n"


def main() -> None:
    packages = json.loads(_cargo("metadata", "--locked", "--format-version", "1", "--filter-platform", TARGET))["packages"]
    by_name = {f"{p['name']} v{p['version']}": p for p in packages}
    tree = _cargo("tree", "--locked", "-p", "pfx", "-e", "normal", "--target", TARGET, "--prefix", "none", "--format", "{p}")
    crates = []
    for name in sorted({" ".join(line.split()[:2]) for line in tree.splitlines() if line.strip()}):
        package = by_name[name]
        if package["source"] is None:  # this repository's own crates
            continue
        files = {
            path.name: "\n".join(line.rstrip() for line in path.read_text(encoding="utf-8").splitlines()).strip()
            for path in sorted(Path(package["manifest_path"]).parent.iterdir(), key=lambda p: p.name)
            if path.is_file() and LICENSE_FILE.match(path.name)
        }
        crates.append((name, package["license"] or "see its text", files))
    # Bytes: text mode on Windows would write CRLF.
    OUT.write_bytes(render(crates).encode("utf-8"))
    print(f"Wrote {len(crates)} crates to {OUT}")


if __name__ == "__main__":
    main()
