"""The batch results dialog (redesign PAGES.md B3) and what its two
selection buttons do to the selection (DECISIONS D1)."""

from PySide6.QtWidgets import QMessageBox, QPushButton

_TWO_ACTIONS = (
    "module_id: m01_diagnostics\n"
    "actions:\n"
    "  - {id: one, label_sk: Jedna, label_en: One, risk: SAFE, command: \"Write-Output 1\"}\n"
    "  - {id: two, label_sk: Dva, label_en: Two, risk: SAFE, command: \"Write-Output 2\"}\n"
)


def _ticked(window):
    return [aid for aid, checkbox in window._action_checkboxes.items() if checkbox.isChecked()]


def _results(make_window, tmp_path, language="en"):
    window = make_window(language=language, actions_yaml=_TWO_ACTIONS)
    window._batch_results = [("one", 1), ("two", 0)]
    window._show_batch_summary(tmp_path / "report.html")
    return window, window._summary_dialog


def test_results_dialog_has_one_primary_and_fits_the_small_screen_in_slovak(make_window, tmp_path):
    window, dialog = _results(make_window, tmp_path, language="sk")
    primaries = [b.text() for b in dialog.findChildren(QPushButton) if b.objectName() == "runButton"]
    assert primaries == [window._t("open_report")]
    # 1366 x 768 at 125 %: nothing wider than 1040 (rule R4), buttons included.
    assert dialog.sizeHint().width() <= 1040
    dialog.close()


def test_select_failed_asks_before_it_replaces_what_was_ticked_since(make_window, tmp_path, monkeypatch):
    window, dialog = _results(make_window, tmp_path)
    rerun = next(b for b in dialog.findChildren(QPushButton) if b.text() == window._t("rerun_failed"))
    window._batch_results = [("one", 1)]  # "two" was not in the batch: ticked by hand since
    window._action_checkboxes["two"].setChecked(True)
    asked = []
    monkeypatch.setattr(QMessageBox, "question", lambda parent, title, text, *a: asked.append(text) or QMessageBox.No)

    rerun.click()

    assert len(asked) == 1 and _ticked(window) == ["two"] and dialog.isVisible()

    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.Yes)
    rerun.click()

    assert _ticked(window) == ["one"] and not dialog.isVisible()


def test_recommended_fixes_are_added_to_the_selection_not_put_in_its_place(make_window, tmp_path, monkeypatch):
    window = make_window(language="en", actions_yaml=_TWO_ACTIONS)
    monkeypatch.setattr(window, "_recommended_ids", lambda: ["one"])
    window._batch_results = [("two", 0)]
    window._show_batch_summary(tmp_path / "report.html")
    dialog = window._summary_dialog
    window._action_checkboxes["two"].setChecked(True)
    next(b for b in dialog.findChildren(QPushButton) if b.text() == window._t("recommended_fixes_apply_button")).click()
    assert _ticked(window) == ["one", "two"] and not dialog.isVisible()
