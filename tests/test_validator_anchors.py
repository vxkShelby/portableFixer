"""Every identifier pattern ends at the end of the text: Python's `$` also
matches before a trailing newline, and `\\d` matches any Unicode digit. The
target-user SID goes into the PowerShell prelude, item ids and `ops:` names
into generated scripts (rust/README.md keeps Rust to the same rule)."""
import pytest

from portablefix import items, ops, pfjson, symptoms, target_user

ARABIC_3 = "\u0663"  # a Unicode digit that is not 0-9

# (pattern, a value it accepts, the same value with a non-ASCII digit or None)
PATTERNS = [
    (items.ITEM_ID_RE, "KB5034441", "KB503444" + ARABIC_3),
    (items._PRIOR_KEY_RE, "StartType1", "StartType" + ARABIC_3),
    (ops._REG_PATH_RE, "HKLM\\SOFTWARE\\Key1", "HKLM\\SOFTWARE\\Key" + ARABIC_3),
    (ops._VALUE_NAME_RE, "Value1", "Value" + ARABIC_3),
    (ops._SERVICE_RE, "DiagTrack1", "DiagTrack" + ARABIC_3),
    (ops._TASK_PATH_RE, "\\Microsoft\\Task1", "\\Microsoft\\Task" + ARABIC_3),
    (ops._SID_RE, "S-1-5-21-1-2-3-1001", "S-1-5-21-1-2-3-100" + ARABIC_3),
    (pfjson._FINDING_ID_RE, "disk.smart1", "disk.smart" + ARABIC_3),
    (pfjson._ACTION_ID_RE, "disk_check1", "disk_check" + ARABIC_3),
    (pfjson._DEVICE_RE, "0123456789abcdef", "0123456789abcde" + ARABIC_3),
    (symptoms._ID_RE, "slow_boot1", "slow_boot" + ARABIC_3),
]


@pytest.mark.parametrize("pattern, good, unicode_digit", PATTERNS, ids=lambda v: getattr(v, "pattern", "")[:30])
def test_pattern_rejects_a_trailing_newline_and_non_ascii_digits(pattern, good, unicode_digit):
    assert pattern.match(good)
    assert not pattern.match(good + "\n")
    assert not pattern.match("x\n")
    assert not pattern.match(unicode_digit)


@pytest.mark.parametrize("sid", [
    "S-1-5-21-1-2-3-1001\n", "S-1-5-18\n", "S-1-5-" + ARABIC_3, "S-1-5-21-\uff11", "x\n",
])
def test_target_user_sid_accepts_only_ascii_digits_and_no_trailing_newline(sid):
    assert target_user.is_valid_sid("S-1-5-21-1-2-3-1001")
    assert not target_user.is_valid_sid(sid)


def test_entry_points_reject_a_trailing_newline():
    with pytest.raises(items.ItemsError):
        items.check_ids(["KB5034441\n"])
    with pytest.raises(ops.OpsError):
        ops.parse_op({"reg_delete": {"path": "HKLM\\SOFTWARE\\Key\n", "name": "Value"}})
    with pytest.raises(ops.OpsError):
        ops.parse_op({"service_start_type": {"name": "DiagTrack\n", "start_type": "Disabled"}})
    finding = {"id": "disk.smart", "severity": "ok", "area": next(iter(pfjson.AREAS)), "msg_en": "x"}
    assert pfjson.clean_finding(finding)
    assert pfjson.clean_finding({**finding, "id": "disk.smart\n"}) is None
    assert pfjson.clean_finding({**finding, "fix": ["disk_check\n"]})["fix"] == []
