"""The batch review on the shared dialog shell (redesign PAGES.md B1,
DECISIONS.md C14, C15, P5, D2)."""

import re

import pytest
from PySide6.QtWidgets import QLabel, QScrollArea

from portablefix import i18n, preflight
from portablefix.gui.batch_review import BatchReviewDialog, build_review
from portablefix.models import ActionDef, ModuleDef, RiskLevel


def _items():
    actions = [
        ActionDef(id="wipe", label_sk="Zmazať", label_en="Wipe it", risk=RiskLevel.DESTRUCTIVE, command="x"),
        ActionDef(id="wipe_undo", label_sk="Zmazať s návratom", label_en="Wipe with undo", risk=RiskLevel.DESTRUCTIVE,
                  command="x", undo_command="y"),
        ActionDef(id="reboot", label_sk="Reštart", label_en="Reboot thing", risk=RiskLevel.REQUIRES_REBOOT, command="x"),
        ActionDef(id="tweak", label_sk="Úprava", label_en="Tweak [one]", risk=RiskLevel.MODERATE, command="x",
                  undo_command="y"),
        ActionDef(id="tweak_no_undo", label_sk="Úprava 2", label_en="Tweak two", risk=RiskLevel.MODERATE, command="x"),
        ActionDef(id="look", label_sk="Pozrieť", label_en="Look", risk=RiskLevel.SAFE, command="x"),
    ]
    module = ModuleDef("m02_cleanup", actions)
    return [(module, action) for action in actions]


def _dialog(qtbot, items=None, issues=(), language="en", **options):
    review = build_review(items or _items(), preflight.PreflightResult(tuple(issues)), language, **options)
    dialog = BatchReviewDialog(review)
    qtbot.addWidget(dialog)
    return dialog


def _squeezed(text):
    return re.sub(r"[\[\]\s]", "", text)


@pytest.mark.parametrize("language", ["en", "sk"])
def test_every_row_shows_exactly_the_text_the_audit_log_quotes(qtbot, language):
    """P5: the row lays the logged warning out as badge + title + note. The
    words and their order are the log's; only the brackets and white space
    differ, and the badge adds its shape."""
    dialog = _dialog(qtbot, language=language)
    for item in dialog.review.items:
        badge, title, note = dialog.row_labels[item.action_id]
        word = i18n.risk_text(item.risk.value, language, glyph=False)
        assert badge.text() == i18n.risk_text(item.risk.value, language) and badge.text().endswith(word)
        if not item.warning_text:
            assert note is None and item.risk == RiskLevel.SAFE
            continue
        assert _squeezed(word + title.text() + note.text()) == _squeezed(item.warning_text), item.action_id
        # Once: the note does not repeat the title.
        assert title.text() not in note.text()


def test_a_warning_text_of_another_shape_is_shown_whole(qtbot):
    from dataclasses import replace

    from portablefix.gui import batch_review

    item = replace(build_review(_items()[:1], preflight.PreflightResult(), "en").items[0], warning_text="Custom warning")
    assert batch_review.row_note(item, "en") == "Custom warning"


def test_tiers_markers_ticks_and_the_live_strip(qtbot):
    dialog = _dialog(qtbot, info=("User settings go to the profile of client.",))
    texts = [label.text() for label in dialog.findChildren(QLabel)]
    headings = [text for text in texts if re.fullmatch(r".+ \(\d\)", text)]
    assert headings == ["Irreversible (2)", "Needs restart (1)", "Changes settings (2)", "Safe (1)"]
    assert i18n.translate("live_mode_banner", "en") in texts
    assert "User settings go to the profile of client." in texts
    assert "client" in dialog.accessibleDescription()
    # C14: the tick keeps its visible words, one of the two existing texts.
    assert dialog.destructive_checkboxes["wipe"].text() == i18n.translate("review_destructive_tick", "en")
    assert dialog.destructive_checkboxes["wipe_undo"].text() == i18n.translate("review_destructive_undo_tick", "en")
    assert not any(box.isChecked() for box in dialog.destructive_checkboxes.values())
    assert texts.count(i18n.translate("review_marker_no_undo", "en")) == 3  # wipe, reboot, tweak_no_undo
    assert texts.count(i18n.translate("review_marker_restart", "en")) == 1
    assert dialog.confirm_button.property("dryrun") == "false"
    assert dialog.cancel_button.isDefault() and not dialog.confirm_button.isDefault()


def test_info_alone_never_opens_the_review(qtbot):
    safe = _items()[-1:]
    review = build_review(safe, preflight.PreflightResult(), "en", info=("User settings go to client.",))
    assert not review.needs_confirmation


def test_confirm_text_counts_what_will_run_and_the_facts_follow_the_ticks(qtbot):
    dialog = _dialog(qtbot)
    confirm = i18n.translate("review_confirm_count", "en")
    assert dialog.confirm_button.text() == confirm.format(run=4, total=6) and dialog.confirm_button.isEnabled()
    assert dialog.facts_label.text() == "Cannot be undone through PortableFix: 2  |  Needs a restart to finish: 1"
    dialog.destructive_checkboxes["wipe"].setChecked(True)
    assert dialog.confirm_button.text() == confirm.format(run=5, total=6)
    assert dialog.facts_label.text() == "Cannot be undone through PortableFix: 3  |  Needs a restart to finish: 1"


def test_the_reason_line_names_each_cause_of_a_disabled_confirm(qtbot):
    def reason(key):
        return i18n.translate(key, "en")

    only_wipe = _items()[:1]
    dialog = _dialog(qtbot, items=only_wipe)
    assert not dialog.confirm_button.isEnabled() and dialog.reason_label.text() == reason("review_reason_nothing_left")
    dialog.destructive_checkboxes["wipe"].setChecked(True)
    assert dialog.confirm_button.isEnabled() and dialog.reason_label.text() == ""

    dialog = _dialog(qtbot, issues=[preflight.Issue("no_admin", preflight.BLOCKER)])
    assert not dialog.confirm_button.isEnabled() and dialog.reason_label.text() == reason("review_reason_override")
    dialog.override_checkbox.setChecked(True)
    assert dialog.confirm_button.isEnabled() and not dialog.reason_label.isVisibleTo(dialog)

    hard = preflight.Issue("busy", preflight.BLOCKER, {"tasks": "chkdsk"}, overridable=False)
    dialog = _dialog(qtbot, issues=[hard])
    assert dialog.override_checkbox is None and not dialog.confirm_button.isEnabled()
    assert dialog.reason_label.text() == reason("review_reason_hard_blocked")
    dialog.accept()
    assert not dialog.decision().confirmed


def test_a_long_batch_keeps_the_footer_on_screen_and_the_rows_scroll(qtbot):
    actions = [
        ActionDef(id=f"wipe{n}", label_sk=f"Zmazať {n}", label_en=f"Wipe {n}", risk=RiskLevel.DESTRUCTIVE, command="x")
        for n in range(60)
    ]
    module = ModuleDef("m02_cleanup", actions)
    dialog = _dialog(qtbot, items=[(module, action) for action in actions], language="sk")
    dialog.show()
    assert dialog.height() <= dialog.screen().availableGeometry().height()
    # One scrolling body: the rows, the notices and the options; never the footer.
    scroll = dialog.findChild(QScrollArea)
    qtbot.waitUntil(lambda: scroll.verticalScrollBar().maximum() > 0, timeout=5000)
    assert not scroll.horizontalScrollBar().isVisible()
    scroll.ensureWidgetVisible(dialog.hive_backup_checkbox)
    for widget in (dialog.confirm_button, dialog.cancel_button, dialog.reason_label):
        assert dialog.rect().contains(widget.mapTo(dialog, widget.rect().bottomRight())), widget
