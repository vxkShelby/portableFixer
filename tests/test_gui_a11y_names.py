"""WP-E (design review F10, improvement 15): every focusable widget on the
Dashboard and in the batch review says what it acts on, so a screen-reader
user tabbing through hears seven different "Select the fix" buttons, not one
name seven times."""

import json
import socket

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QAbstractButton, QMessageBox, QScrollBar, QWidget

from portablefix import i18n, preflight
from portablefix.gui.batch_review import BatchReviewDialog, build_review
from portablefix.models import ActionDef, ModuleDef, RiskLevel

from test_gui_symptoms import ACTIONS, SYMPTOMS


def _name(widget):
    return widget.accessibleName() or (widget.text() if isinstance(widget, QAbstractButton) else "")


def _focusable(root, window):
    return [
        w for w in root.findChildren(QWidget)
        if w.focusPolicy() & Qt.FocusPolicy.TabFocus and w.isVisibleTo(window) and not isinstance(w, QScrollBar)
    ]


def _run(run_id, when):
    data = {"run_id": run_id, "generated_at": when, "actions": [{"exit_code": 0, "dry_run": False}]}
    host = socket.gethostname()
    return {f"Reports/{host}_{run_id}.json": json.dumps(data), f"Reports/{host}_{run_id}.html": "<html></html>"}


def _dashboard_window(make_window, monkeypatch):
    # SYMPTOMS carries one deliberately broken symptom: its load warning is expected.
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: None)
    files = {"Modules/symptoms.yaml": SYMPTOMS}
    files.update(_run("20260901T100000Z_a", "2026-09-01T10:00:00+00:00"))
    files.update(_run("20260902T100000Z_b", "2026-09-02T11:00:00+00:00"))
    window = make_window(language="en", run_id="run_a11y", module_id="m06_network", actions_yaml=ACTIONS, files=files)
    window.show()
    window.symptom_box.setText("no internet")
    window._findings = {
        f"{area}.x": {"id": f"{area}.x", "severity": "attention", "area": area, "msg_sk": "s", "msg_en": "Bad",
                      "fix": ["renew"]}
        for area in ("disk", "updates")
    }
    window._refresh_dashboard()
    return window


def test_every_focusable_dashboard_widget_has_a_name_and_no_two_share_one(make_window, monkeypatch):
    window = _dashboard_window(make_window, monkeypatch)
    dashboard = window.first_run_banner.parentWidget()
    names = [_name(w) for w in _focusable(dashboard, window)]
    assert names and all(names), names
    assert sorted({n for n in names if names.count(n) > 1}) == []


def test_repeated_dashboard_buttons_name_their_subject(make_window, monkeypatch):
    window = _dashboard_window(make_window, monkeypatch)
    fix_buttons = {area: tile[3] for area, tile in window._health_tiles.items()}
    assert fix_buttons["disk"].isVisibleTo(window) and fix_buttons["updates"].isVisibleTo(window)
    for area, button in fix_buttons.items():
        assert i18n.translate(f"health_area_{area}", "en") in button.accessibleName()
    # The tile frame never takes focus: the verdict rides on its button.
    assert "Bad" in fix_buttons["disk"].accessibleDescription()

    rows = [window._history_layout.itemAt(i).widget() for i in range(window._history_layout.count())]
    assert len(rows) == 2
    for row in rows:
        for button in row.findChildren(QAbstractButton):
            # "Open report - <run date>": the visible text first, then the run.
            assert button.accessibleName().startswith(button.text() + " - ")
    open_names = [b.accessibleName() for row in rows for b in row.findChildren(QAbstractButton)
                  if b.text() == "Open report"]
    assert len(set(open_names)) == 2

    symptom_buttons = [b for b in window._symptom_results.findChildren(QAbstractButton)]
    assert symptom_buttons and all(b.accessibleName().endswith("- No internet") for b in symptom_buttons)


def test_review_dialog_lets_a_keyboard_user_reach_the_list_and_describes_the_blockers(qtbot):
    action = ActionDef(id="wipe", label_sk="W", label_en="Wipe it", risk=RiskLevel.DESTRUCTIVE, command="x")
    result = preflight.PreflightResult((preflight.Issue("no_admin", preflight.BLOCKER),))
    dialog = BatchReviewDialog(build_review([(ModuleDef("m02_cleanup", [action]), action)], result, "en"))
    qtbot.addWidget(dialog)

    chain, widget = [], dialog.nextInFocusChain()
    while widget is not dialog and widget not in chain:
        chain.append(widget)
        widget = widget.nextInFocusChain()
    assert dialog.items_view in chain
    assert dialog.items_view.focusPolicy() & Qt.FocusPolicy.TabFocus
    assert "Wipe it" in dialog.items_view.accessibleDescription()
    assert dialog.items_view.accessibleName() == i18n.translate("review_items_a11y", "en").format(count=1)
    assert preflight.Issue("no_admin", preflight.BLOCKER).text("en") in dialog.accessibleDescription()


def test_every_first_run_wizard_page_names_its_focusable_widgets(qtbot):
    from portablefix.gui import first_run
    from portablefix.settings import Settings

    wizard = first_run.build(Settings(language="en"))
    qtbot.addWidget(wizard)
    wizard.show()
    for _ in range(len(wizard.pageIds())):
        names = [_name(w) for w in _focusable(wizard, wizard)]
        assert names and all(names), names
        assert sorted({n for n in names if names.count(n) > 1}) == []
        wizard.next()


def test_gear_menu_entries_including_home_mode_and_help_are_named_once(make_window):
    window = make_window(language="en", run_id="run_a11y_menu")
    texts = [a.text() for a in window._settings_menu.actions() if not a.isSeparator()]
    assert all(texts) and len(texts) == len(set(texts))
    for key in ("home_mode_toggle", "settings_menu_help"):
        assert i18n.translate(key, "en") in texts
