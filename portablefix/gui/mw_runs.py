"""The Reports page (redesign PAGES.md B8): the saved runs on this stick as a
list, with the report, the undo view and the client package of the focused
run one click away.

In the home view it lists this PC's runs only and offers no export and no
deletion (DECISIONS C1/P4). The export of the visits log, the deletion of
old client data and the Reports folder live in this page's "More" menu and
nowhere else (C3)."""

import socket
from pathlib import Path

from PySide6.QtCore import QUrl, Qt
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QComboBox, QLabel, QMenu, QPushButton, QToolButton

from .. import undo, visits
from ..history import run_report_paths
from ..intake import format_clock
from .tool_page import ToolPage


def report_path(reports_dir: Path, hostname: str, run_id: str) -> Path | None:
    """The HTML report of a run, or None. Both names come from a report file
    on the stick, so nothing is looked up unless they are plain name parts
    and the result is a regular file right in `reports_dir`."""
    for part in (hostname, run_id):
        if not part or ".." in part or any(c in '/\\:*?"<>|' or ord(c) < 32 for c in part):
            return None
    path = run_report_paths(reports_dir, hostname, run_id)[0]
    try:
        if path.is_symlink() or not path.is_file() or path.resolve().parent != reports_dir.resolve():
            return None
    except OSError:
        return None
    return path


def build_runs_page(window) -> ToolPage:
    """`window` is the main window: its language, state folder and the
    dialogs of mw_reports / mw_settings are used, nothing of its layout."""
    t = window._t
    home = window.settings.home_mode
    this_pc = socket.gethostname()
    reports_dir = window.state_dir / "Reports"
    page = ToolPage(
        t("runs_title"),
        [t("visits_col_date"), t("visits_col_computer"), t("visits_col_client"), t("visits_col_actions"),
         t("visits_col_failed"), t("runs_col_mode")],
        language=window.settings.language, search_text=t("runs_search"), list_name=t("runs_title"),
        stretch_column=2,
    )
    # Nothing is ticked here and nothing runs: no selection bar, no log.
    page.set_checkable(False)
    page.action_widget.setVisible(False)
    # The window's page header carries the name.
    page.title_label.setVisible(False)
    page.tree.sortByColumn(0, Qt.SortOrder.DescendingOrder)
    found: dict[tuple[str, str], visits.Visit] = {}

    scope = QComboBox()
    scope.setAccessibleName(t("runs_scope_name"))
    scope.addItem(t("runs_scope_this"), "this")
    if not home:
        scope_label = QLabel(t("runs_scope_name"))
        page.add_tool(scope_label)
        scope.addItem(t("runs_scope_all"), "all")
        page.add_tool(scope)

    def reload() -> None:
        keep = page.current_key()
        found.clear()
        page.clear_rows()
        # Not masked: this list is the technician's own; the files a client
        # gets are masked where they are written.
        for visit in visits.collect_visits(reports_dir):
            if scope.currentData() == "this" and visit.hostname.casefold() != this_pc.casefold():
                continue
            key = (visit.hostname, visit.run_id)
            found[key] = visit
            page.add_row(
                key,
                [visit.date_text(), visit.hostname, visit.client, str(visit.actions), str(visit.failed),
                 t("history_dry_run_tag" if visit.dry_run else "runs_mode_applied")],
                sort_values={
                    0: visit.started.timestamp() if visit.started else 0.0, 3: visit.actions, 4: visit.failed,
                },
                checkable=False, tooltip=visit.run_id,
            )
        page.empty_text = t("history_empty" if scope.currentData() == "this" else "runs_empty")
        page.status_label.setText(t("runs_status").format(count=len(found)))
        page.apply_filter()
        if keep in found:
            page.tree.setCurrentItem(page.item(keep))
        else:
            page.select_first()
        show_details(page.current_key())

    def open_report(key) -> None:
        html_path = report_path(reports_dir, key[0], key[1])
        if html_path is not None:
            page.set_result("")
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(html_path)))
        else:
            page.set_result(t("runs_no_report"))

    def show_details(key) -> None:
        page.clear_detail_buttons()
        visit = found.get(key)
        if visit is None:
            page.set_details("")
            return
        parts = [visit.date_text(), visit.hostname]
        if visit.technician:
            parts.append(f"{t('visits_col_technician')}: {visit.technician}")
        if visit.work_seconds:
            parts.append(f"{t('visits_col_work')}: {format_clock(visit.work_seconds)}")
        parts.append(f"{t('visits_col_run_id')}: {visit.run_id}")
        page.set_details("  ·  ".join(parts))

        def named(text: str) -> str:
            return f"{text} - {visit.date_text()} {visit.hostname}"

        page.add_detail_button(t("open_report"), lambda: open_report(key), named(t("open_report")))
        # The undo script and the package are built from this PC's files only.
        if visit.hostname.casefold() != this_pc.casefold():
            return
        if undo.read_run_script(window.state_dir, visit.run_id) is not None:
            page.add_detail_button(
                t("history_undo"), lambda: window._show_undo_dialog(visit.run_id), named(t("history_undo")),
            )
        page.add_detail_button(
            t("handoff_button"), lambda: window._open_package_dialog(visit.run_id), named(t("handoff_button")),
        )

    reload_button = QPushButton(t("tool_refresh"))
    reload_button.setObjectName("selectionBtn")
    reload_button.clicked.connect(lambda _checked=False: reload())
    page.add_tool(reload_button)
    if not home:
        more = QToolButton()
        more.setObjectName("selectionBtn")
        more.setText(t("tool_more"))
        more.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(more)
        menu.addAction(t("settings_menu_visits")).triggered.connect(lambda _checked=False: window._export_visits_log())

        def purge() -> None:
            window._purge_client_data()
            reload()

        menu.addAction(t("settings_menu_purge")).triggered.connect(lambda _checked=False: purge())
        menu.addAction(t("settings_menu_reports")).triggered.connect(lambda _checked=False: window._open_reports_folder())
        more.setMenu(menu)
        page.add_tool(more)

    scope.currentIndexChanged.connect(lambda _index: reload())
    page.current_changed.connect(show_details)
    page.activated.connect(lambda key: open_report(key) if key in found else None)
    # A run that finished since the page was last looked at.
    page.shown.connect(reload)
    page.reload = reload  # a run that finished while the page is open
    reload()
    return page
