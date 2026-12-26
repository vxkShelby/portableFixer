"""Differential oracle for the Rust port's update verification (phase 2b,
rust/pfx-core/src/update.rs). Not shipped; runs the real Python code on a
generated corpus and writes every verdict to JSON:

    python scripts/rust_update_oracle.py OUT.json TREES_DIR

TREES_DIR receives the package folders of the "packages" cases, which the
Rust test verifies in place (Python stages a zip of each one). Nothing
here touches the network: urlopen (and updater._open_download) is a stub serving the
case's bytes. Signatures use test keys, swapped into signing.PUBLIC_KEYS
per case the way tests/conftest.py does.
"""
import base64
import hashlib
import io
import json
import shutil
import struct
import sys
import tempfile
import unicodedata
import urllib.request
import warnings
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

try:
    import PySide6.QtCore  # noqa: F401  (updater.py imports it at module level)
except ImportError:  # a machine without a working Qt: the oracle needs none of it
    import types

    qtcore = types.ModuleType("PySide6.QtCore")
    qtcore.QThread = object
    qtcore.Signal = lambda *a, **k: None
    sys.modules["PySide6"] = types.ModuleType("PySide6")
    sys.modules["PySide6.QtCore"] = qtcore

from nacl.signing import SigningKey  # noqa: E402

from portablefix import signing, update_swap, updater  # noqa: E402
from portablefix.version import is_newer  # noqa: E402

TEST_SEED = bytes(range(32))
OTHER_SEED = bytes(range(32, 64))
CURRENT = "1.24.0"


def pub(seed: bytes) -> str:
    return base64.b64encode(bytes(SigningKey(seed).verify_key)).decode()


TEST_KEY, OTHER_KEY = pub(TEST_SEED), pub(OTHER_SEED)


def with_keys(keys, fn):
    saved = signing.PUBLIC_KEYS
    signing.PUBLIC_KEYS = tuple(base64.b64decode(k) for k in keys)
    try:
        return fn()
    finally:
        signing.PUBLIC_KEYS = saved


class FakeResponse(io.BytesIO):
    def getheader(self, name):
        return str(len(self.getvalue())) if name == "Content-Length" else None


def serve(*bodies):
    queue = list(bodies)

    def urlopen(*_args, **_kwargs):
        return FakeResponse(queue.pop(0))

    return urlopen


# --- versions and URLs ----------------------------------------------------------

VERSIONS = [
    ("1.25.0", CURRENT), ("v1.25.0", CURRENT), ("V1.24.1", CURRENT), ("1.24.0", CURRENT), ("1.24", CURRENT),
    ("1.24.0.0", CURRENT), ("1.24.0.1", CURRENT), ("1.23.99", CURRENT), ("2", CURRENT), ("01.024.000", CURRENT),
    ("vvV1.30", CURRENT), ("", CURRENT), ("v", CURRENT), ("...", CURRENT), ("1..30", CURRENT), ("-1.30", CURRENT),
    ("1.30rc1", CURRENT), ("1.30-rc1.5", CURRENT), ("1 .30", CURRENT), (" 1.30", CURRENT), ("1.30\n", CURRENT),
    ("99999999999999999999999999.0", CURRENT), ("1." + "9" * 4300, CURRENT), ("1." + "9" * 4301, CURRENT),
    ("1." + "0" * 4301, CURRENT), ("1.\u00b2", CURRENT), ("1.\u2460", CURRENT), ("1.\u0663\u0660", CURRENT),
    ("1.\u216b", CURRENT), ("1.\u00bd", CURRENT), ("\uff11.30", CURRENT), ("1.30", "1.\u00b2"), ("1.30", "v1.30.0"),
]

URLS = [
    "https://github.com/vxkShelby/portableFixer/releases/download/v1.30.0/PortableFix-Portable.zip",
    "https://objects.githubusercontent.com/x", "HTTPS://GitHub.COM/x", "https://github.com:443/x",
    "https://github.com:99999/x", "https://GITHUB.com./x", "http://github.com/x", "https:github.com/x",
    "https:///github.com/x", "//github.com/x", "github.com/x", "ftp://github.com/x", "https://github.com.evil.example/x",
    "https://evil.example/github.com", "https://evil.example@github.com/x", "https://github.com@evil.example/x",
    "https://github.com\\@evil.example/x", "https://github.com%2f@evil.example/x", "https://user:pw@github.com/x",
    "  \x00\x1fhttps://github.com/x", "ht\ttps://github.com/x", "https://git\nhub.com/x", "https://github.com /x",
    "https://github.com\u3002com/x", "https://g\u0131thub.com/x", "https://\uff47ithub.com/x",
    "https://github.com\uff20evil.example/x", "https://github.com\u2100x/x", "https://github.com\ufe55x/x",
    "https://[::1]/x", "https://[::1/x", "https://::1]/x", "https://[1.2.3.4]/x", "https://[v1.x]/x", "https://[v.x]/x",
    "https://[fe80::1%25eth0]/x", "https://[fe80::1%]/x", "https://x[::1]/x", "https://[::1]x/x", "https://[::1]:443/x",
    "https://github.com#@evil.example/x", "https://github.com?@evil.example/x", "", "https://", "https://:443/x",
    "1https://github.com/x", "https+x://github.com/x", "\u00e9https://github.com/x",
]


def version_cases():
    out = []
    for a, b in VERSIONS:
        try:
            verdict = is_newer(a, b)
        except ValueError:
            verdict = "error"
        out.append({"remote": a, "local": b, "is_newer": verdict})
    return out


def url_cases():
    out = []
    for url in URLS:
        try:
            verdict = updater._is_trusted_download_url(url)
        except ValueError:
            verdict = "error"
        out.append({"url": url, "trusted": verdict})
    return out


# --- the release JSON ---------------------------------------------------------------

ZIP_URL = "https://github.com/vxkShelby/portableFixer/releases/download/v1.30.0/PortableFix-Portable.zip"
SHA_URL = ZIP_URL + ".sha256"


def release(**changes) -> dict:
    data = {
        "tag_name": "v1.30.0",
        "body": "Notes",
        "assets": [
            {"name": "PortableFix-Portable.zip", "browser_download_url": ZIP_URL},
            {"name": "PortableFix-Portable.zip.sha256", "browser_download_url": SHA_URL},
        ],
    }
    for key, value in changes.items():
        if value is KeyError:
            data.pop(key, None)
        else:
            data[key] = value
    return data


def assets(zip_url=ZIP_URL, sha_url=SHA_URL, before=(), after=()):
    zip_asset = {"name": "PortableFix-Portable.zip", "browser_download_url": zip_url}
    sha_asset = {"name": "PortableFix-Portable.zip.sha256", "browser_download_url": sha_url}
    for asset, url in ((zip_asset, zip_url), (sha_asset, sha_url)):
        if url is KeyError:
            del asset["browser_download_url"]
    return [*before, zip_asset, *after, sha_asset]


def release_corpus():
    j = lambda d: json.dumps(d).encode()  # noqa: E731
    cases = {
        "valid": j(release()),
        "older": j(release(tag_name="v1.20.0")),
        "same": j(release(tag_name="1.24.0")),
        "same-short": j(release(tag_name="v1.24")),
        "tag-missing": j(release(tag_name=KeyError)),
        "tag-empty": j(release(tag_name="")),
        "tag-null": j(release(tag_name=None)),
        "tag-zero": j(release(tag_name=0)),
        "tag-false": j(release(tag_name=False)),
        "tag-empty-list": j(release(tag_name=[])),
        "tag-int": j(release(tag_name=130)),
        "tag-list": j(release(tag_name=["v1.30.0"])),
        "tag-float": j(release(tag_name=1.3)),
        "tag-vvv": j(release(tag_name="vVv1.30.0")),
        "tag-rc": j(release(tag_name="v1.30.0-rc1")),
        "tag-huge-digits": j(release(tag_name="1." + "9" * 5000)),
        "tag-superscript": j(release(tag_name="v1.\u00b3\u2070")),
        "tag-arabic-indic": j(release(tag_name="v1.\u0663\u0660")),
        "tag-fullwidth": j(release(tag_name="\uff11.30")),
        "data-list": j([release()]),
        "data-string": j("v1.30.0"),
        "data-null": b"null",
        "assets-missing": j(release(assets=KeyError)),
        "assets-null": j(release(assets=None)),
        "assets-empty-dict": j(release(assets={})),
        "assets-dict": j(release(assets={"a": 1})),
        "assets-empty-str": j(release(assets="")),
        "assets-str": j(release(assets="x")),
        "assets-int": j(release(assets=5)),
        "assets-true": j(release(assets=True)),
        "asset-not-dict-before": j(release(assets=assets(before=["x"]))),
        "asset-list-before": j(release(assets=assets(before=[[1]]))),
        "asset-null-name-before": j(release(assets=assets(before=[{"name": None}]))),
        "asset-int-name-after-zip": j(release(assets=assets(after=[{"name": 5}]))),
        "asset-nameless-before": j(release(assets=assets(before=[{"x": 1}]))),
        "asset-upper-names": j(release(assets=[
            {"name": "PORTABLEFIX-PORTABLE.ZIP", "browser_download_url": ZIP_URL},
            {"name": "PortableFix-Portable.ZIP.SHA256", "browser_download_url": SHA_URL},
        ])),
        "asset-kelvin-name": j(release(assets=[{"name": "PortableFix-Portable.zip\u212a", "browser_download_url": ZIP_URL}])),
        "asset-dotless-i": j(release(assets=[{"name": "PORTABLEF\u0130X-PORTABLE.ZIP", "browser_download_url": ZIP_URL}])),
        "asset-first-wins": j(release(assets=[
            {"name": "PortableFix-Portable.zip", "browser_download_url": "http://evil.example/x.zip"},
            *assets(),
        ])),
        "zip-missing": j(release(assets=[assets()[1]])),
        "zip-http": j(release(assets=assets(zip_url="http://github.com/x.zip"))),
        "zip-other-host": j(release(assets=assets(zip_url="https://evil.example/x.zip"))),
        "zip-userinfo-trick": j(release(assets=assets(zip_url="https://github.com\\@evil.example/x.zip"))),
        "zip-url-missing": j(release(assets=assets(zip_url=KeyError))),
        "zip-url-null": j(release(assets=assets(zip_url=None))),
        "zip-url-int": j(release(assets=assets(zip_url=7))),
        "zip-url-empty": j(release(assets=assets(zip_url=""))),
        "zip-url-ipv6": j(release(assets=assets(zip_url="https://[::1]/x.zip"))),
        "zip-url-bad-bracket": j(release(assets=assets(zip_url="https://[::1/x.zip"))),
        "zip-url-nfkc": j(release(assets=assets(zip_url="https://github.com\uff0fx.zip"))),
        "sha-missing": j(release(assets=[assets()[0]])),
        "sha-http": j(release(assets=assets(sha_url="http://github.com/x.sha256"))),
        "sha-other-host": j(release(assets=assets(sha_url="https://evil.example/x.sha256"))),
        "sha-url-missing": j(release(assets=assets(sha_url=KeyError))),
        "sha-url-null": j(release(assets=assets(sha_url=None))),
        "sha-url-empty": j(release(assets=assets(sha_url=""))),
        "sha-url-zero": j(release(assets=assets(sha_url=0))),
        "sha-url-int": j(release(assets=assets(sha_url=7))),
        "sha-url-list": j(release(assets=assets(sha_url=["x"]))),
        "sha-url-bad-bracket": j(release(assets=assets(sha_url="https://[::1/x"))),
        "sha-url-ipv4-bracket": j(release(assets=assets(sha_url="https://[1.2.3.4]/x"))),
        "sha-url-nfkc-at": j(release(assets=assets(sha_url="https://github.com\uff20evil.example/x"))),
        "sha-url-fullwidth-host": j(release(assets=assets(sha_url="https://\uff47ithub.com/x"))),
        "sha-malformed-before-real": j(release(assets=assets(after=[
            {"name": "PortableFix-Portable.zip.sha256", "browser_download_url": None},
            {"name": "PortableFix-Portable.zip.sha256"},
        ]))),
        "zip-malformed-before-real": j(release(assets=[
            {"name": "PortableFix-Portable.zip", "browser_download_url": 7}, *assets(),
        ])),
        "body-missing": j(release(body=KeyError)),
        "body-null": j(release(body=None)),
        "body-int": j(release(body=5)),
        "body-list": j(release(body=["a", {"b": 1.5}])),
        "body-unicode": j(release(body="Opravy: \u010d\u0161\u017e \U0001f600 \u202e")),
        "body-huge": j(release(body="x" * (2 << 20))),
        "duplicate-tag-last-wins": b'{"tag_name": "v9.0.0", "tag_name": "v1.0.0", "assets": []}',
        "duplicate-tag-first-old": b'{"tag_name": "v1.0.0", "tag_name": "v9.0.0", "assets": []}',
        "huge-int-size": j(release(assets=assets(before=[{"name": "a", "size": 10**40}]))),
        "nested-deep": j(release(extra=json.loads("[" * 100 + "1" + "]" * 100))),
        "unicode-escapes": b'{"tag_name": "\\u0076\\u0031\\u002e\\u0033\\u0030", "assets": []}',
        "trailing-garbage": j(release()) + b"x",
        "trailing-second-doc": j(release()) + b"{}",
        "trailing-whitespace": j(release()) + b" \r\n\t",
        "truncated": j(release())[:-5],
        "empty": b"",
        "bom": b"\xef\xbb\xbf" + j(release()),
        "invalid-utf8": j(release(body="X")).replace(b"X", b"\xff"),
        "utf16": json.dumps(release()).encode("utf-16"),
        "nan": b'{"tag_name": "v1.30.0", "body": NaN, "assets": []}',
        "lone-surrogate": b'{"tag_name": "v1.30.0", "body": "\\ud800", "assets": []}',
        "control-char-in-string": b'{"tag_name": "v1.30\x01.0", "assets": []}',
    }
    out = []
    for case_id, raw in cases.items():
        urllib.request.urlopen = serve(raw)
        result = updater.check_for_update(CURRENT)
        if result is None:
            verdict = {"kind": "latest"}
        elif isinstance(result, updater.UpdateCheckFailed):
            verdict = {"kind": "failed", "reason": result.reason}
        else:
            verdict = {
                "kind": "newer",
                "version": result.version,
                "package_url": result.package_url,
                "sha256_url": result.sha256_url or None,
                "notes_json": json.dumps(result.notes),
            }
        out.append({"id": case_id, "raw_b64": base64.b64encode(raw).decode(), "current": CURRENT, "verdict": verdict})
    return out


# --- the .sha256 asset and the package hash ---------------------------------------------

PACKAGE = b"PK\x05\x06" + b"\0" * 18
PACKAGE_SHA = hashlib.sha256(PACKAGE).hexdigest()


def sha_corpus():
    line = f"{PACKAGE_SHA}  PortableFix-Portable.zip\n".encode()
    signed = signing.sign(line, TEST_SEED)
    sig_line = signed[len(line):]
    sig = base64.b64decode(sig_line[len(b"ed25519:"):].strip())
    # A non-canonical base64 of the same 64 bytes: 64 bytes = 86 chars + "==";
    # the last char before "==" carries 4 unused bits, set one of them.
    b64 = base64.b64encode(sig).decode()
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
    noncanonical = b64[:85] + alphabet[alphabet.index(b64[85]) | 1] + "=="
    s = lambda body, seed=TEST_SEED: signing.sign(body, seed)  # noqa: E731
    cases = {
        "valid": (signed, [TEST_KEY]),
        "valid-second-key": (signed, [OTHER_KEY, TEST_KEY]),
        "wrong-key": (s(line, OTHER_SEED), [TEST_KEY]),
        "release-key-only": (signed, [base64.b64encode(k).decode() for k in signing.PUBLIC_KEYS]),
        "no-signature": (line, [TEST_KEY]),
        "empty": (b"", [TEST_KEY]),
        "signature-only": (s(b""), [TEST_KEY]),
        "whitespace-body": (s(b" \n\t\n"), [TEST_KEY]),
        "upper-hex": (s(line.upper()), [TEST_KEY]),
        "hash-only": (s(PACKAGE_SHA.encode()), [TEST_KEY]),
        "hash-63": (s(PACKAGE_SHA[:63].encode() + b"  x\n"), [TEST_KEY]),
        "hash-65": (s(PACKAGE_SHA.encode() + b"0  x\n"), [TEST_KEY]),
        "hash-non-hex": (s(b"g" + PACKAGE_SHA[1:].encode() + b"  x\n"), [TEST_KEY]),
        "hash-of-other-file": (s(hashlib.sha256(b"other").hexdigest().encode() + b"  x\n"), [TEST_KEY]),
        "leading-whitespace": (s(b"\n\n  \t" + line), [TEST_KEY]),
        "unit-separator": (s(PACKAGE_SHA.encode() + b"\x1fx\n"), [TEST_KEY]),
        "nbsp-separator": (s(PACKAGE_SHA.encode() + "\u00a0x\n".encode()), [TEST_KEY]),
        "invalid-utf8-after": (s(line + b"\xff\xfe\n"), [TEST_KEY]),
        "invalid-utf8-in-hash": (s(b"\xff" + PACKAGE_SHA[1:].encode() + b"\n"), [TEST_KEY]),
        "crlf": (signed.replace(b"\n", b"\r\n"), [TEST_KEY]),
        "signature-crlf-only": (signed[:-1] + b"\r\n\r\n\n", [TEST_KEY]),
        "trailing-blank-lines": (signed + b"\n\n\n", [TEST_KEY]),
        "line-after-signature": (signed + b"ffff  evil\n", [TEST_KEY]),
        "garbage-after-signature": (signed + b"x", [TEST_KEY]),
        "second-signature-line": (signed + sig_line, [TEST_KEY]),
        "body-changed": (line.replace(b"Portable.zip", b"Portable.zap") + sig_line, [TEST_KEY]),
        "truncated-signature": (line + sig_line[:40] + b"\n", [TEST_KEY]),
        "signature-bad-base64": (line + b"ed25519:!!!!\n", [TEST_KEY]),
        "signature-no-padding": (line + sig_line.rstrip(b"\n").rstrip(b"=") + b"\n", [TEST_KEY]),
        "signature-noncanonical-b64": (line + b"ed25519:" + noncanonical.encode() + b"\n", [TEST_KEY]),
        "signature-space": (line + b"ed25519: " + sig_line[8:], [TEST_KEY]),
        "prefix-upper": (line + b"ED25519:" + sig_line[8:], [TEST_KEY]),
        "huge-body": (s(line + b"#" * (1 << 20) + b"\n"), [TEST_KEY]),
        "no-final-newline-body": (s(line.rstrip(b"\n")), [TEST_KEY]),
    }
    out = []
    tmp = Path(tempfile.mkdtemp(prefix="pfx-update-oracle-"))
    try:
        for case_id, (raw, keys) in cases.items():
            info = updater.UpdateInfo(version="1.30.0", package_url=ZIP_URL, sha256_url=SHA_URL, notes="")
            updater._open_download = serve(PACKAGE, raw)
            try:
                with_keys(keys, lambda: updater.download_update(info, tmp / case_id))
                verdict = "ok"
            except updater.UpdateVerificationError as exc:
                verdict = str(exc)
            out.append({"id": case_id, "raw_b64": base64.b64encode(raw).decode(), "keys": keys, "verdict": verdict})
        info = updater.UpdateInfo(version="1.30.0", package_url=ZIP_URL, sha256_url=None, notes="")
        try:
            updater.download_update(info, tmp / "no-sha-url")
            no_sha = "ok"
        except updater.UpdateVerificationError as exc:
            no_sha = str(exc)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return {"package_b64": base64.b64encode(PACKAGE).decode(), "cases": out, "no_sha_url": no_sha}


# --- names, zip entries, packages ---------------------------------------------------------

NAMES = [
    "PF/App/PortableFix.exe", "PF\\App\\PortableFix.exe", "PF/App/", "PF", "PF/", "", "/", "/PF/x", "\\PF\\x", "PF//x",
    "PF/./x", "PF/../x", "../x", "PF/x/..", "C:/x", "C:x", "PF/x:stream", "PF/a<b", "PF/a>b", "PF/a\"b", "PF/a|b",
    "PF/a?b", "PF/a*b", "PF/a\x00b", "PF/a\x1fb", "PF/a\x7fb", "PF/x.", "PF/x ", "PF/ x", "PF/.x", "PF/..x", "PF/...",
    "PF/CON", "PF/con.txt", "PF/Con .txt", "PF/CON.tar.gz", "PF/CONSOLE", "PF/xCON", "PF/NUL", "PF/AUX", "PF/PRN",
    "PF/COM1", "PF/com9.log", "PF/COM0", "PF/COM10", "PF/LPT1", "PF/LPT\u00b9", "PF/COM\u00b2", "PF/com\u00b3.x",
    "PF/CONIN$", "PF/conout$.txt", "PF/\u0441on", "PF/\u00fcn\u00ef\u010d\u00f8d\u00e9", "PF/\u202eexe.txt",
    "PF/\U0001f600", "PF/a\u3000", "PF/a\u00a0", "PF/x/", "PF/x\\", "PF/" + "a" * 300, "PF/" + "/".join("d" * 60),
]


def name_cases():
    out = []
    for name in NAMES:
        try:
            out.append({"name": name, "parts": update_swap._safe_parts(name)})
        except update_swap.UpdateStageError as exc:
            out.append({"name": name, "error": str(exc)})
    return out


ZIPS = {
    "one-file": ["PF/a"],
    "dirs-and-files": ["PF/", "PF/App/", "PF/App/x.exe"],
    "two-tops": ["PF/a", "QF/a"],
    "dir-other-top": ["PF/a", "QF/"],
    "file-at-top": ["a"],
    "top-file-after": ["PF/a", "PF"],
    "only-dirs": ["PF/", "PF/App/"],
    "duplicate": ["PF/a", "PF/a"],
    "duplicate-case": ["PF/App/x.EXE", "PF/app/X.exe"],
    "duplicate-backslash": ["PF/App/x", "PF\\App\\x"],
    "duplicate-sharp-s": ["PF/Stra\u00dfe", "PF/STRASSE"],
    "duplicate-long-s": ["PF/\u017fx", "PF/SX"],
    "duplicate-final-sigma": ["PF/\u03c3", "PF/\u03c2"],
    "duplicate-ligature": ["PF/\ufb01", "PF/FI"],
    "duplicate-kelvin": ["PF/\u212a", "PF/k"],
    "not-duplicate-dotless": ["PF/\u0131", "PF/I"],
    "traversal": ["PF/a", "PF/../evil"],
    "traversal-backslash": ["PF/a", "PF\\..\\evil"],
    "absolute": ["/PF/a"],
    "drive": ["C:/PF/a"],
    "ads": ["PF/a:evil"],
    "reserved": ["PF/aux.txt"],
    "unicode": ["PF/\u010dudn\u00e9/\u00fa\u010det.txt"],
    "trailing-dot-dir": ["PF/App./x"],
}


def _patch_sizes(data: bytes, size: int) -> bytes:
    """Sets the uncompressed size of every central directory entry."""
    buf = bytearray(data)
    pos = buf.find(b"PK\x01\x02")
    while pos >= 0:
        struct.pack_into("<I", buf, pos + 24, size)
        pos = buf.find(b"PK\x01\x02", pos + 4)
    return bytes(buf)


def _stage(zip_bytes: bytes, tmp: Path, tag=None, current=None) -> dict:
    install = Path(tempfile.mkdtemp(dir=tmp))
    zip_path = install / "update.zip"
    zip_path.write_bytes(zip_bytes)
    with zipfile.ZipFile(zip_path) as zf:
        entries = [[i.filename, i.file_size] for i in zf.infolist()]
    sys.frozen = True
    try:
        staged = update_swap.stage_update(zip_path, install, version=tag, current_version=current)
        result = {"version": staged.version}
    except update_swap.UpdateStageError as exc:
        result = {"error": str(exc)}
    finally:
        del sys.frozen
        shutil.rmtree(install, ignore_errors=True)
    return {"entries": entries, **result}


def _zip(files) -> bytes:
    """files: (name, bytes) pairs; a list keeps duplicate names."""
    buf = io.BytesIO()
    with warnings.catch_warnings(), zipfile.ZipFile(buf, "w") as zf:
        warnings.simplefilter("ignore")  # "Duplicate name" is what some cases test
        for name, data in files:
            zf.writestr(name, data)
    return buf.getvalue()


def zip_cases(tmp: Path):
    out = []
    for case_id, names in ZIPS.items():
        files = [(n, b"" if n.replace("\\", "/").endswith("/") else b"x") for n in names]
        out.append({"id": case_id, **_stage(_zip(files), tmp)})
    huge = _patch_sizes(_zip([(f"PF/f{i}", b"x") for i in range(1000)]), 0xFFFFFFFE)
    out.append({"id": "huge-declared-sizes", **_stage(huge, tmp)})
    return out


def sums(files: dict, version="1.30.0", extra=b"") -> bytes:
    body = b"".join(f"{hashlib.sha256(d).hexdigest()}  {n}\n".encode() for n, d in sorted(files.items()))
    head = f"#portablefix-version:{version}\n".encode() if version is not None else b""
    return head + body + extra


BASE = {
    "App/PortableFix.exe": b"MZ exe",
    "App/_internal/python312.dll": b"dll",
    "Modules/m01/actions.yaml": b"module_id: m01\n",
    "Vendor/tool.exe": b"tool",
}


def package(**over):
    files = dict(BASE)
    files.update(over.pop("files", {}))
    for gone in over.pop("drop", ()):
        files.pop(gone)
    manifest_files = dict(files)
    for gone in over.pop("unlisted", ()):
        manifest_files.pop(gone)
    version = over.pop("version", "1.30.0")
    body = over.pop("body", None)
    if body is None:
        body = sums(manifest_files, version, over.pop("extra", b""))
    raw = over.pop("raw", None) or signing.sign(body, over.pop("seed", TEST_SEED)) + over.pop("after", b"")
    tree = {**files, "Data/SHA256SUMS": raw, "PortableFix.cmd": b"@echo off\n"}
    for gone in over.pop("drop_tree", ()):
        tree.pop(gone)
    tree.update(over.pop("tamper", {}))
    return tree, over


def package_corpus():
    exe_hash = hashlib.sha256(BASE["App/PortableFix.exe"]).hexdigest()
    cases = {
        "valid": package(),
        "valid-tag": package(tag="v1.30.0"),
        "valid-tag-short": package(tag="1.30"),
        "tag-mismatch": package(tag="v1.31.0"),
        "tag-not-a-version": package(tag="release-1"),
        "tag-rc": package(tag="v1.30.0-rc1"),
        "tag-superscript": package(tag="v1.\u00b3\u2070"),
        "downgrade": package(version="1.20.0"),
        "same-version": package(version="1.24.0"),
        "same-version-short": package(version="1.24"),
        "no-version": package(version=None),
        "version-empty": package(version=""),
        "version-superscript": package(version="1.\u00b3\u2070"),
        "version-arabic-indic": package(version="1.\u0663\u0660"),
        "version-huge": package(version="1." + "9" * 5000),
        "two-version-lines": package(extra=b"#portablefix-version:1.0.0\n"),
        "version-line-spaced": package(version=None, extra=b"   #portablefix-version:1.30.0   \n"),
        "unsigned": package(raw=sums(BASE)),
        "wrong-key": package(seed=OTHER_SEED),
        "line-after-signature": package(after=b"ffff  App/evil.dll\n"),
        "garbage-after-signature": package(after=b"x"),
        "exe-not-listed": package(unlisted=["App/PortableFix.exe"]),
        "exe-listed-backslash": package(unlisted=["App/PortableFix.exe"], extra=f"{exe_hash}  App\\PortableFix.exe\n".encode()),
        "backslash-duplicate": package(extra=f"{exe_hash}  App\\PortableFix.exe\n".encode()),
        "exe-listed-lowercase": package(unlisted=["App/PortableFix.exe"], extra=f"{exe_hash}  app/PortableFix.exe\n".encode()),
        "listed-missing": package(extra=b"00" * 32 + b"  Modules/m02/actions.yaml\n"),
        "engine-gone": package(files={"App/pfx.exe": b"engine"}, drop_tree=["App/pfx.exe"]),
        "engine-changed": package(files={"App/pfx.exe": b"engine"}, tamper={"App/pfx.exe": b"evil"}),
        "engine-elsewhere-gone": package(extra=b"00" * 32 + b"  Vendor/pfx.exe\n"),
        "tampered": package(tamper={"Vendor/tool.exe": b"evil"}),
        "unlisted-app-dll": package(tamper={"App/version.dll": b"evil"}),
        "unlisted-nested": package(tamper={"Modules/m01/sub/x.ps1": b"evil"}),
        "unlisted-outside-swap": package(tamper={"Data/extra.txt": b"fine"}),
        "traversal-entry": package(extra=b"00" * 32 + b"  ../evil.dll\n"),
        "traversal-inner": package(extra=f"{exe_hash}  App/../App/PortableFix.exe\n".encode()),
        "absolute-entry": package(extra=f"{exe_hash}  /App/PortableFix.exe\n".encode()),
        "ads-entry": package(extra=f"{exe_hash}  App/PortableFix.exe:evil\n".encode()),
        "reserved-entry": package(extra=b"00" * 32 + b"  Vendor/NUL.txt\n"),
        "upper-hex": package(body=b"".join(
            ln[:64].upper() + ln[64:] if not ln.startswith(b"#") else ln for ln in sums(BASE).splitlines(True)
        )),
        "duplicate-entry-last-wins": package(extra=b"00" * 32 + b"  Vendor/tool.exe\n"),
        "duplicate-entry-fixed": package(body=b"00" * 32 + b"  Vendor/tool.exe\n" + sums(BASE)),
        "unicode-file": package(files={"Modules/m01/\u010d\u0161\u017e \u00fa.txt": b"u"}),
        "crlf-manifest": package(body=sums(BASE).replace(b"\n", b"\r\n")),
        "non-utf8-manifest": package(extra=b"# \xff\xfe\n"),
        "comment-lines": package(extra=b"# just a comment line\n\n   \n"),
        "no-vendor": package(drop=["Vendor/tool.exe"]),
        "no-exe": package(drop_tree=["App/PortableFix.exe"]),
        "no-cmd": package(drop_tree=["PortableFix.cmd"]),
        "no-sums": package(drop_tree=["Data/SHA256SUMS"]),
    }
    return cases


def write_tree(root: Path, tree: dict) -> None:
    for rel, data in tree.items():
        path = root.joinpath(*rel.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


def package_cases(trees: Path, tmp: Path):
    out = []
    for case_id, (tree, opts) in package_corpus().items():
        root = trees / case_id / "PF"
        write_tree(root, tree)
        if case_id == "no-vendor":
            (root / "Vendor").mkdir(exist_ok=True)  # present but empty
        files = {}
        for path in sorted(root.rglob("*")):
            rel = "PF/" + path.relative_to(root).as_posix()
            files[rel + ("/" if path.is_dir() else "")] = b"" if path.is_dir() else path.read_bytes()
        tag = opts.get("tag")
        staged = with_keys([TEST_KEY], lambda: _stage(_zip(files.items()), tmp, tag=tag, current=CURRENT))
        out.append({"id": case_id, "root": str(root), "tag": tag, "current": CURRENT, "keys": [TEST_KEY], **staged})
    return out


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(__doc__)
        return 2
    out, trees = Path(argv[1]), Path(argv[2])
    if trees.exists():
        shutil.rmtree(trees)
    trees.mkdir(parents=True)
    saved_urlopen, saved_open_download = urllib.request.urlopen, updater._open_download
    tmp = Path(tempfile.mkdtemp(prefix="pfx-update-oracle-"))
    try:
        data = {
            "test_key": TEST_KEY,
            "release_keys": [base64.b64encode(k).decode() for k in signing.PUBLIC_KEYS],
            "trusted_hosts": sorted(updater._TRUSTED_DOWNLOAD_HOSTS),
            "nfkc_forbidden": [
                c for c in range(0x80, 0x110000)
                if any(x in unicodedata.normalize("NFKC", chr(c)) for x in "/?#@:")
            ],
            "casefold": [
                [c, chr(c).casefold()] for c in range(0x110000)
                if not 0xD800 <= c <= 0xDFFF and chr(c).casefold() != chr(c).lower()
            ],
            "versions": version_cases(),
            "urls": url_cases(),
            "releases": release_corpus(),
            "sha256": sha_corpus(),
            "names": name_cases(),
            "zips": zip_cases(tmp),
            "packages": package_cases(trees, tmp),
        }
    finally:
        urllib.request.urlopen, updater._open_download = saved_urlopen, saved_open_download
        shutil.rmtree(tmp, ignore_errors=True)
    out.write_text(json.dumps(data, ensure_ascii=True, indent=1), encoding="utf-8")
    counts = {k: len(v) for k, v in data.items() if isinstance(v, list)}
    counts["sha256"] = len(data["sha256"]["cases"])
    print(f"rust_update_oracle: {counts}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
