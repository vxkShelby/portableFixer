"""ed25519 signatures on the release manifests (research G32), Qt-free so the
update core and the build scripts can use it.

A signed file is its ordinary text followed by one last line
`ed25519:<base64 signature over every byte before that line>`. The signature
lives inside the file it signs rather than in a separate .sig on purpose:
clients up to 1.14 run the update swap themselves and install only an
allowlist of Data/ files (SHA256SUMS, the .cer, .gitkeep), so a separate
Data/SHA256SUMS.sig would never reach an install they update. The line has
no whitespace, so their parsers skip it: parse_sha256sums() drops lines
that do not split in two, and the updater takes only the first token of
PortableFix-Portable.zip.sha256.

Signed: Data/SHA256SUMS (covers App/, Modules/, Vendor/) and the release
asset PortableFix-Portable.zip.sha256 (covers the whole zip, including
PortableFix.cmd and Data/, which SHA256SUMS does not)."""
import base64
import binascii

from nacl.exceptions import BadSignatureError
from nacl.signing import SigningKey, VerifyKey

from .sha256sums import parse_manifest_version
from .version import APP_VERSION, parse_version

# The public halves of the release keys; a signature by any one of them is
# accepted. The first is the current key, whose private half exists only as
# the GitHub Actions secret PORTABLEFIX_RELEASE_SIGNING_KEY
# (.github/workflows/release.yml). An offline backup key's public half may be
# added after it, so a leaked or lost current key can be replaced without
# stranding installs (rotation: README.en.md, "Release signing keys").
# Tests swap this for a test key (tests/conftest.py) - never an env var or a
# file here: anything the app reads from disk could be planted next to it.
PUBLIC_KEYS: tuple[bytes, ...] = (
    base64.b64decode("O9lzLtsl2uQhIDcnXDNAZT2KJvRtLeoM1gFfkqozDTU="),
)

SIG_PREFIX = b"ed25519:"
KEY_ENV_VAR = "PORTABLEFIX_RELEASE_SIGNING_KEY"


def _split(data: bytes) -> tuple[bytes, bytes] | None:
    """(body, base64 signature) when the last non-empty line is a signature."""
    stripped = data.rstrip(b"\r\n")
    cut = stripped.rfind(b"\n") + 1
    line = stripped[cut:].rstrip(b"\r")
    if not line.startswith(SIG_PREFIX):
        return None
    return data[:cut], line[len(SIG_PREFIX):]


def verified_body(data: bytes) -> bytes | None:
    """The signed part of data - only what the signature covers, never the
    signature line or anything after it - or None when data carries no
    signature or one that verifies with none of PUBLIC_KEYS. Callers must
    use the returned bytes, not data, once this succeeds."""
    parts = _split(data)
    if parts is None:
        return None
    body, sig_b64 = parts
    try:
        signature = base64.b64decode(sig_b64, validate=True)
    except (ValueError, binascii.Error):
        return None
    # Canonical only (b64decode ignores set padding bits): one signature, one spelling, as in the Rust port.
    if base64.b64encode(signature) != sig_b64:
        return None
    for key in PUBLIC_KEYS:
        try:
            VerifyKey(key).verify(body, signature)
        except (BadSignatureError, ValueError):
            continue
        return body
    return None


def installed_body(data: bytes) -> bytes | None:
    """verified_body of the Data/SHA256SUMS of the app folder this program runs
    from: only one of this very version. An older release is signed too, and
    with its files put on the stick its old actions and DLLs would be used."""
    body = verified_body(data)
    if body is None:
        return None
    version = parse_manifest_version(body.decode("utf-8", "replace"))
    try:
        ours = version is not None and parse_version(version) == parse_version(APP_VERSION)
    except ValueError:
        return None
    return body if ours else None


def sign(data: bytes, seed: bytes) -> bytes:
    """data with its signature line (re-signing replaces an existing one)."""
    parts = _split(data)
    body = data if parts is None else parts[0]
    if body and not body.endswith(b"\n"):
        body += b"\n"
    signature = SigningKey(seed).sign(body).signature
    return body + SIG_PREFIX + base64.b64encode(signature) + b"\n"
