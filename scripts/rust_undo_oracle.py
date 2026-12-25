"""Differential oracle for the verified-undo record and this PC's own names
(rust/pfx-core/src/undo.rs, redaction.rs). Not shipped; runs the real Python
code, as administrator on a throwaway CI runner only: it records hashes in
HKLM\\SOFTWARE\\PortableFix\\UndoScripts.

    python scripts/rust_undo_oracle.py write OUT.json STATE_DIR
    (cargo test: undo_record_differential reads both and adds its own scripts)
    python scripts/rust_undo_oracle.py verify STATE_DIR    # Python checks Rust's, then the records go
"""
import hashlib
import json
import os
import sys
import winreg
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from portablefix import redaction, undo  # noqa: E402

PREFIX = "p112-"
BOM = b"\xef\xbb\xbf"
STEPS = ["Undo-Two '\u017e'\r\nmore", "Import-It \"$env:ProgramData\\PortableFix\\x.reg\"\nmore"]
# The Rust test writes the same steps under these ids.
RUST_OK, RUST_CHANGED, RUST_UNVERIFIED = (PREFIX + name for name in ("rust", "rust-changed", "rust-unverified"))


def scripts(state: Path) -> list[str]:
    """Writes the scripts and their records; the run ids to ask both engines for."""
    ids = []

    def python(name: str, steps=STEPS, verified=True) -> bytes:
        ids.append(PREFIX + name)
        return undo.create_undo_script(state, ids[-1], steps=steps, verified=verified).read_bytes()

    def raw(name: str, data: bytes, record: str | None = None) -> None:
        ids.append(PREFIX + name)
        path = undo.undo_script_path(state, ids[-1])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        undo._record_sha256(ids[-1], hashlib.sha256(data).hexdigest() if record is None else record)

    ok = python("ok")
    python("plain", steps=["Undo-One"])
    python("unverified", verified=False)
    python("no-steps", steps=[])
    changed = python("changed", steps=["Undo-Two"])
    undo.undo_script_path(state, ids[-1]).write_bytes(changed.replace(b"Undo-Two", b"Planted!"))

    def header(name: str, old: bytes = b"", new: bytes = b"") -> bytes:
        data = ok.replace(b"p112-ok", (PREFIX + name).encode())
        assert old in data
        return data.replace(old, new) if old else data

    name = undo.socket.gethostname().encode()
    computer = b"# computer: " + name
    raw("other-run", ok)
    raw("other-pc", header("other-pc", computer, b"# computer: SOMEONE-ELSE"))
    raw("pc-case", header("pc-case", computer, b"# computer: " + name.swapcase()))
    raw("no-pc", header("no-pc", computer + b"\r\n"))
    raw("no-bom", header("no-bom", BOM))
    raw("two-boms", BOM + header("two-boms"))
    raw("vertical-tab", header("vertical-tab", b"\r\n", b"\x0b"))
    raw("bare-cr", header("bare-cr", b"\r\n", b"\r"))
    raw("not-utf8", header("not-utf8") + b"\xff")
    raw("no-steps-later", header("no-steps-later") + b"# No reversible changes were made in this run.\x1cx")
    raw("empty", b"")
    raw("title-only", BOM + b"# PortableFix undo script")
    raw("bare-header", BOM + b"# PortableFix undo script\n# run_id: p112-bare-header")
    raw("longest", header("longest").ljust(undo._MAX_SCRIPT_BYTES, b"#"))
    raw("too-long", header("too-long").ljust(undo._MAX_SCRIPT_BYTES + 1, b"#"))
    raw("upper-hash", header("upper-hash"), hashlib.sha256(header("upper-hash")).hexdigest().upper())
    raw("empty-hash", header("empty-hash"), "")
    for name, kind, value in (
        ("expand", winreg.REG_EXPAND_SZ, lambda h: h), ("multi", winreg.REG_MULTI_SZ, lambda h: [h]),
        ("binary", winreg.REG_BINARY, lambda h: h.encode()), ("number", winreg.REG_DWORD, lambda h: 5),
    ):
        raw(name, header(name))
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, undo._HASH_KEY, 0, winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, ids[-1], 0, kind, value(hashlib.sha256(header(name)).hexdigest()))
    return [*ids, "", "..", "p112-ok\n", "p112-ok/", "../Backups/p112-ok", "P112-OK", "p112-missing", "p112-\u017e"]


def write(out: Path, state: Path) -> None:
    runs = []
    for run_id in scripts(state):
        script = undo.read_run_script(state, run_id)
        runs.append([run_id, script and [hashlib.sha256(script[0].encode()).hexdigest(), script[1]]])
    verified = {run_id for run_id, script in runs if script and script[1]}
    assert {PREFIX + "ok", PREFIX + "no-pc", PREFIX + "expand"} <= verified, "is this run elevated?"
    assert not {PREFIX + "changed", PREFIX + "unverified", PREFIX + "other-run"} & verified
    saved = [[PREFIX + name, steps, undo.saved_steps_verified(state, PREFIX + name, steps)]
             for name in ("ok", "changed", "unverified", "missing")
             for steps in (STEPS, [], STEPS[:1], STEPS[::-1], ["Planted", *STEPS], [STEPS[0].replace("\r", ""), STEPS[1]])]
    paths = [r"C:\Stick\Backups\r1\undo.ps1", "D:\\O'Neil \u2019\u017e\\undo.ps1", r"\\pc\share\$(x)\undo.ps1"]
    hosts = [["", ""], ["PC", "pc"], ["PC", "PC.corp.local"], ["pc.corp.local", "PC"], [" PC ", "\u017dOFKA"],
             [".x", "."], ["B", "a.B.c"], ["PC .x", "\x1fPC"], ["\u017dofka", "\u017eOFKA.local"]]
    computer, hostname = os.environ.get("COMPUTERNAME"), redaction._socket_hostname
    host_cases = []
    for name, dns in hosts:
        os.environ["COMPUTERNAME"], redaction._socket_hostname = name, lambda: dns
        host_cases.append([name, dns, redaction.local_hostnames()])
    os.environ["COMPUTERNAME"], redaction._socket_hostname = computer or "", hostname
    accounts = redaction.local_account_names()
    assert accounts, "no local account on this PC?"
    out.write_text(json.dumps({
        "state_dir": str(state), "steps": STEPS, "runs": runs, "saved_steps": saved,
        "run_command": [[p, "ab" * 32, undo.run_command(Path(p), "ab" * 32)] for p in paths],
        "host_names": host_cases, "local_hostnames": redaction.local_hostnames(), "local_account_names": accounts,
    }), encoding="utf-8")
    print(f"undo oracle: {len(runs)} scripts, {len(verified)} verified, {len(accounts)} accounts")


def verify(state: Path) -> None:
    text, sha256 = undo.read_run_script(state, RUST_OK)
    raw = undo.undo_script_path(state, RUST_OK).read_bytes()
    assert sha256 == hashlib.sha256(raw).hexdigest(), "Python does not verify the script Rust recorded"
    assert text.encode("utf-8-sig") == raw
    assert undo.saved_steps_verified(state, RUST_OK, STEPS)
    assert not undo.saved_steps_verified(state, RUST_OK, ["Planted", *STEPS])
    for run_id in (RUST_CHANGED, RUST_UNVERIFIED):
        assert undo.read_run_script(state, run_id)[1] is None, run_id
        assert not undo.saved_steps_verified(state, run_id, STEPS), run_id
    print("Python verified the undo.ps1 Rust recorded, and not the changed or unrecorded one")


def delete_records() -> None:
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, undo._HASH_KEY, 0, winreg.KEY_ALL_ACCESS) as key:
        names = [winreg.EnumValue(key, i)[0] for i in range(winreg.QueryInfoKey(key)[1])]
        for name in names:
            if name.startswith(PREFIX):
                winreg.DeleteValue(key, name)


if __name__ == "__main__":
    if os.environ.get("GITHUB_ACTIONS") != "true":
        sys.exit("CI only: this writes to HKEY_LOCAL_MACHINE")
    if sys.argv[1:2] == ["write"] and len(sys.argv) == 4:
        write(Path(sys.argv[2]), Path(sys.argv[3]))
    elif sys.argv[1:2] == ["verify"] and len(sys.argv) == 3:
        try:
            verify(Path(sys.argv[2]))
        finally:
            delete_records()
    else:
        sys.exit(__doc__)
