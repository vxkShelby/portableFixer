"""The test stand-in for the release key: tests/conftest.py makes the app
trust it in place of the real one (portablefix/signing.PUBLIC_KEYS)."""
from nacl.signing import SigningKey

from portablefix import signing
from portablefix.sha256sums import manifest_version_line
from portablefix.version import APP_VERSION

TEST_SEED = bytes(range(32))
TEST_PUBLIC_KEY = bytes(SigningKey(TEST_SEED).verify_key)
# The first line of a manifest the running version trusts.
VERSION_LINE = manifest_version_line(APP_VERSION).encode()


def sign_for_tests(data: bytes) -> bytes:
    return signing.sign(data, TEST_SEED)
