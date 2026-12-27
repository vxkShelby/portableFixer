"""PyInstaller runtime hook: runs before anything can load OpenSSL or Qt."""

from portablefix.elevation import harden_environment

harden_environment()
