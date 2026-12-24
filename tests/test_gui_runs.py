"""The Reports page (redesign PAGES.md B8, DECISIONS C1/C3/P4)."""

import json
import socket

from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QComboBox, QMenu

from portablefix.gui.mw_runs import build_runs_page
from portablefix.settings import Settings
from portablefix.undo import create_undo_script

HOST = socket.gethostname()


def _files():
    files = {}
    for host, run_id, day in ((HOST, "20260901T100000-aaaa", 1), ("OTHERPC", "20260902T100000-bbbb", 2)):
        data = {"run_id": run_id, "generated_at": f"2026-09-0{day}T10:00:00+00:00",
                "actions": [{"exit_code": 0, "dry_run": False}, {"exit_code": 1, "dry_run": False}]}
        files[f"Reports/{host}_{run_id}.json"] = json.dumps(data)
        files[f"Reports/{host}_{run_id}.html"] = "<html></html>"
    return files


def _detail_buttons(page):
    layout = page.details_buttons
    return {layout.itemAt(i).widget().text(): layout.itemAt(i).widget() for i in range(layout.count())}


def test_reports_page_lists_this_pc_and_offers_its_report_undo_and_package(make_window, tmp_path, monkeypatch, qtbot):
    opened = []
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: opened.append(url.toLocalFile()))
    create_undo_script(tmp_path, "20260901T100000-aaaa", steps=["Undo-One"])
    window = make_window(files=_files())
    page = build_runs_page(window)
    qtbot.addWidget(page)

    assert page.keys() == [(HOST, "20260901T100000-aaaa")]
    assert page.item(page.current_key()).text(4) == "1"
    buttons = _detail_buttons(page)
    assert list(buttons) == [window._t("open_report"), window._t("history_undo"), window._t("handoff_button")]
    assert all(HOST in button.accessibleName() for button in buttons.values())
    buttons[window._t("open_report")].click()
    assert [path.replace("/", "\\").rsplit("\\", 1)[-1] for path in opened] == [f"{HOST}_20260901T100000-aaaa.html"]
    buttons[window._t("history_undo")].click()
    assert window._undo_dialog is not None
    window._undo_dialog.close()

    # Every PC on the stick: another PC's run has its report, nothing else.
    scope = page.findChild(QComboBox)
    scope.setCurrentIndex(1)
    assert set(page.keys()) == {(HOST, "20260901T100000-aaaa"), ("OTHERPC", "20260902T100000-bbbb")}
    page.tree.setCurrentItem(page.item(("OTHERPC", "20260902T100000-bbbb")))
    assert list(_detail_buttons(page)) == [window._t("open_report")]
    # Export, deletion and the folder are in this page's "More" menu.
    assert [a.text() for a in page.findChild(QMenu).actions()] == [
        window._t("settings_menu_visits"), window._t("settings_menu_purge"), window._t("settings_menu_reports"),
    ]


def test_home_view_lists_this_pc_only_without_export_or_deletion(make_window, qtbot):
    window = make_window(Settings(language="en", home_mode=True), files=_files())
    page = build_runs_page(window)
    qtbot.addWidget(page)
    assert page.keys() == [(HOST, "20260901T100000-aaaa")]
    assert page.findChild(QComboBox) is None
    assert page.findChildren(QMenu) == []


def test_a_stick_without_reports_says_so(make_window, qtbot):
    window = make_window()
    page = build_runs_page(window)
    qtbot.addWidget(page)
    assert page.keys() == [] and page.empty_label.text() == window._t("history_empty")
    assert _detail_buttons(page) == {}


def test_a_planted_report_cannot_point_the_page_outside_the_reports_folder(make_window, tmp_path, monkeypatch, qtbot):
    from portablefix.gui.mw_runs import report_path

    opened = []
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: opened.append(url.toLocalFile()))
    (tmp_path / "evil.html").write_text("<html></html>", encoding="utf-8")
    planted = {"run_id": "..\\evil", "hostname": "..\\x", "generated_at": "2026-09-03T10:00:00+00:00", "actions": []}
    markup = {"run_id": "<img src=x>", "hostname": HOST, "generated_at": "2026-09-04T10:00:00+00:00", "actions": []}
    window = make_window(files={
        "Reports/planted.json": json.dumps(planted), "Reports/markup.json": json.dumps(markup),
        "Reports/x_/placeholder.txt": "",
    })
    reports = tmp_path / "Reports"
    # The traversal would resolve to a real file: Reports/..\x_..\evil.html -> evil.html
    assert report_path(reports, "..\\x", "..\\evil") is None
    assert report_path(reports, "C:", "evil") is None and report_path(reports, "a/b", "c") is None
    assert report_path(reports, HOST, "missing") is None

    page = build_runs_page(window)
    qtbot.addWidget(page)
    page.findChild(QComboBox).setCurrentIndex(1)
    for key in page.keys():
        page.tree.setCurrentItem(page.item(key))
        _detail_buttons(page)[window._t("open_report")].click()
        assert "<img" not in page.item(key).toolTip(0)
    assert opened == [] and page.result_label.text() == window._t("runs_no_report")
