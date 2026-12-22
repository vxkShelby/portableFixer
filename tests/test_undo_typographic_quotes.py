"""undo.ps1 never carries a raw typographic quote (U+2018..U+201B).

PowerShell treats those four like an ASCII single quote inside '...', so a
prior value holding one would end the literal early. ps_str must route such
values through its base64 form; this pins that for the two places undo.ps1
pastes captured values: ops: state files and per-item prior records. The
Rust port has the same test (rust/pfx-core/src/undo.rs).
"""
from portablefix import items, ops
from portablefix.undo import create_undo_script

QUOTES = "\u2018\u2019\u201a\u201b"
PRIOR = f"D{QUOTES[0]}Arcy {QUOTES[1]}x{QUOTES[2]} $(throw 'no') {QUOTES[3]}"


def test_undo_ps1_has_no_raw_typographic_quote(tmp_path):
    op_list = ops.parse_ops([
        {"reg_set": {"path": "HKLM\\SOFTWARE\\Pf", "name": "S", "type": "String", "value": "new"}},
        {"reg_set": {"path": "HKLM\\SOFTWARE\\Pf", "name": "M", "type": "MultiString", "value": ["new"]}},
    ])
    state = {
        "version": 2, "action": "a1", "sid": "S-1-5-21-1-2-3-1001", "user": "PC\\u",
        "entries": [
            {"i": 0, "op": "reg_set", "key": "HKLM\\SOFTWARE\\Pf", "name": "S", "existed": True,
             "kind": "String", "value": PRIOR},
            {"i": 1, "op": "reg_set", "key": "HKLM\\SOFTWARE\\Pf", "name": "M", "existed": True,
             "kind": "MultiString", "value": [PRIOR, "plain"]},
        ],
    }
    steps = [
        ops.undo_script("a1", op_list, state),
        items.undo_step("a2", "Restore-It", "item1", {"path": PRIOR, "n": 1}),
    ]
    path = create_undo_script(tmp_path, "R1", steps)
    text = path.read_text(encoding="utf-8-sig")
    assert "FromBase64String" in text
    assert not any(q in text for q in QUOTES), [line for line in text.splitlines() if any(q in line for q in QUOTES)]
