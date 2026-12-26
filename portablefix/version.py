import unicodedata

APP_VERSION = "1.26.1"

# Python's own int() limit (sys.get_int_max_str_digits), pinned here so an
# environment variable cannot change how a version compares; the Rust port
# (rust/pfx-core/src/update.rs) uses the same cap.
MAX_COMPONENT_DIGITS = 4300


def is_foreign_digit(ch: str) -> bool:
    """A non-ASCII number character (Arabic-Indic, fullwidth, superscript,
    Roman numeral...): never part of a PortableFix version."""
    return not ch.isascii() and unicodedata.category(ch)[0] == "N"


def parse_version(v: str) -> tuple[int, ...]:
    """Each component's leading ASCII digits. ValueError (fail closed) for a
    non-ASCII number character or an overlong component."""
    v = v.lstrip("vV")
    parts = []
    for p in v.split("."):
        digits = ""
        for ch in p:
            if is_foreign_digit(ch):
                raise ValueError(f"non-ASCII digit {ch!r} in version {v!r}")
            if not "0" <= ch <= "9":
                break
            digits += ch
        if len(digits) > MAX_COMPONENT_DIGITS:
            raise ValueError(f"version component longer than {MAX_COMPONENT_DIGITS} digits")
        parts.append(int(digits) if digits else 0)
    # "1.16" is 1.16.0, not something older than it.
    parts += [0] * (3 - len(parts))
    return tuple(parts)


def is_newer(remote: str, local: str) -> bool:
    return parse_version(remote) > parse_version(local)
