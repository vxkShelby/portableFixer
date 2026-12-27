"""The Overview page: the verdict, the problems with their fixes, the health
areas, symptoms, the last run."""

import socket

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QBoxLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from . import confirm_dialog, style
from .. import health, history, i18n, pfjson, symptoms
from ..models import ModuleCategory, RiskLevel
from ..settings import PRESETS
from .flow_layout import FlowLayout
from .mw_common import DASHBOARD_SYMPTOM_CHIPS, plain_tooltip


# One tile column per this many pixels of dashboard width (2 to 4 columns).
_TILE_COLUMN_WIDTH = 210
# Worst verdict first on the health tiles.
_HEALTH_STATE_ORDER = {"critical": 0, "attention": 1, "unknown": 2, "ok": 3}
_HEALTH_STATE_COLORS = {"critical": "bad", "attention": "warn", "unknown": "muted", "ok": "ok"}  # style.PALETTES
_AREA_ICONS = {
    "disk": "HardDrive", "crashes": "Warning", "security": "Shield", "updates": "Refresh", "battery": "Battery10",
    "boot": "PowerButton", "hardware": "Component",
}
# A page narrower than this has the fix button under its problem, not beside it.
_PROBLEM_ROW_WIDTH = 700


class _DashboardCard(QFrame):
    """The dashboard page; tells the mixin when its width changes so the tile
    grids can pick their column count."""

    resized = Signal(int)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.resized.emit(event.size().width())


class DashboardMixin:
    """The Overview page."""

    def _build_dashboard_card(self) -> QFrame:
        """In the order a visit goes: the verdict with the one primary button
        (Analyze), the problems found with their fixes, the state of every
        area, then the other way in (describe the problem) and the last run."""
        page = _DashboardCard()
        page.resized.connect(self._on_dashboard_resized)
        page_layout = QVBoxLayout(page)
        page_layout.setContentsMargins(0, 0, 0, 0)
        page_layout.setSpacing(10)

        def heading(text: str) -> QLabel:
            label = QLabel(text)
            label.setObjectName("sectionHeading")
            return label

        def section() -> tuple[QFrame, QVBoxLayout]:
            card = QFrame()
            card.setObjectName("actionCard")
            layout = QVBoxLayout(card)
            layout.setContentsMargins(14, 10, 14, 10)
            layout.setSpacing(8)
            page_layout.addWidget(card)
            return card, layout

        # The one-time "start here" card, dismissed for good.
        self.first_run_banner = self._build_first_run_banner()
        page_layout.addWidget(self.first_run_banner)

        # C9: a newer PortableFix is the technician's choice between jobs,
        # not a prompt on a client's PC - one line here and a dot on the gear.
        self.update_line = QWidget()
        update_row = QHBoxLayout(self.update_line)
        update_row.setContentsMargins(0, 0, 0, 0)
        self.update_line_label = QLabel()
        self.update_line_label.setObjectName("selectionScope")
        update_row.addWidget(self.update_line_label, 1)
        self.update_details_button = self._make_selection_button(
            self._t("shell_update_details"), lambda: self._on_update_button_clicked())
        update_row.addWidget(self.update_details_button)
        self.update_line.setVisible(False)
        page_layout.addWidget(self.update_line)

        # The verdict in words - how many problems, no score formula.
        _, hero = section()
        hero_row = QHBoxLayout()
        hero_row.setSpacing(14)
        hero.addLayout(hero_row)
        self._health_icon = QLabel()
        hero_row.addWidget(self._health_icon)
        verdict = QVBoxLayout()
        verdict.setSpacing(2)
        hero_row.addLayout(verdict, 1)
        self._health_headline = QLabel()
        self._health_headline.setObjectName("summaryHeader")
        self._health_headline.setWordWrap(True)
        verdict.addWidget(self._health_headline)
        # Before the first analysis: one sentence saying it changes nothing.
        self._health_empty_label = QLabel(self._t("dashboard_analyze_hero"))
        self._health_empty_label.setObjectName("selectionScope")
        self._health_empty_label.setWordWrap(True)
        verdict.addWidget(self._health_empty_label)
        self._analyze_promise_label = QLabel()
        self._analyze_promise_label.setObjectName("selectionScope")
        self._analyze_promise_label.setWordWrap(True)
        verdict.addWidget(self._analyze_promise_label)
        # Kept on self so batch start/end can lock it together with
        # run_button - it starts a batch too. Its initial state matters when
        # a language toggle rebuilds the dashboard while a batch, its report
        # or an update download is still in flight.
        self.dashboard_analyze_button = QPushButton(self._t("dashboard_analyze_button"))
        self.dashboard_analyze_button.setObjectName("runButton")
        self.dashboard_analyze_button.setMinimumHeight(40)
        self.dashboard_analyze_button.setEnabled(not self._batch_start_blocked())
        self.dashboard_analyze_button.clicked.connect(lambda _checked=False: self._run_dashboard_analysis())
        hero_row.addWidget(self.dashboard_analyze_button)

        # Every open problem with its fix beside it (_refresh_problems).
        self._problems_card, problems_layout = section()
        problems_layout.setSpacing(0)
        problems_row = QHBoxLayout()
        problems_row.addWidget(heading(self._t("dash_problems_heading")))
        problems_row.addStretch(1)
        self.health_select_all_button = self._make_selection_button(
            "", lambda: self._add_to_selection(self._recommended_ids(), self._t("shell_health_heading")))
        problems_row.addWidget(self.health_select_all_button)
        problems_layout.addLayout(problems_row)
        self._problems_layout = QVBoxLayout()
        self._problems_layout.setSpacing(0)
        problems_layout.addLayout(self._problems_layout)
        self._fix_buttons: dict[str, QPushButton] = {}  # finding id -> its button

        # Research G02: one verdict per health area from the findings the
        # diagnostics reported.
        page_layout.addWidget(heading(self._t("shell_health_heading")))
        self._health_grid = QGridLayout()
        self._health_grid.setSpacing(10)
        self._health_tiles = {}
        for area in pfjson.AREAS:
            tile = QFrame()
            tile.setObjectName("actionCard")
            tile_layout = QGridLayout(tile)
            tile_layout.setContentsMargins(12, 8, 12, 8)
            tile_layout.setHorizontalSpacing(12)
            tile_layout.setVerticalSpacing(2)
            icon_label = QLabel()
            name_label = QLabel(self._t(f"health_area_{area}"))
            name_label.setWordWrap(True)
            state_label = QLabel()
            state_label.setObjectName("healthState")
            tile_layout.addWidget(icon_label, 0, 0, 2, 1)
            tile_layout.addWidget(name_label, 0, 1)
            tile_layout.addWidget(state_label, 1, 1)
            tile_layout.setColumnStretch(1, 1)
            self._health_tiles[area] = (tile, state_label, icon_label)
        page_layout.addLayout(self._health_grid)
        self._dashboard_columns = 3  # until the page's first resize says otherwise
        self._refresh_health_tiles()

        # B6 / research G27: the client's complaint -> the top 3 symptoms,
        # each a tile (title, why, buttons that only select - nothing runs
        # until Run selected and its review).
        symptom_card, symptom_layout = section()
        symptom_layout.addWidget(heading(self._t("dashboard_symptom_title")))
        self.symptom_box = QLineEdit()
        self.symptom_box.setObjectName("searchBox")
        self.symptom_box.setPlaceholderText(self._t("symptom_placeholder"))
        self.symptom_box.setMaxLength(symptoms.MAX_QUERY_CHARS)
        self.symptom_box.setAccessibleName(self._t("dashboard_symptom_title"))
        self.symptom_box.textChanged.connect(self._on_symptom_changed)
        symptom_layout.addWidget(self.symptom_box)
        chip_row = FlowLayout()
        known = {symptom.id: symptom for symptom in self._symptoms.symptoms}
        for symptom_id in DASHBOARD_SYMPTOM_CHIPS:
            if symptom_id in known:
                title = known[symptom_id].title(self.settings.language)
                chip_row.addWidget(self._make_selection_button(title, lambda t=title: self.symptom_box.setText(t)))
        symptom_layout.addLayout(chip_row)
        self._symptom_results = QWidget()
        self._symptom_results_layout = QGridLayout(self._symptom_results)
        self._symptom_results_layout.setContentsMargins(0, 0, 0, 0)
        self._symptom_results_layout.setSpacing(10)
        self._symptom_results.setVisible(False)
        symptom_layout.addWidget(self._symptom_results)
        # No Modules/symptoms.yaml (or nothing usable in it): no box.
        symptom_card.setVisible(bool(self._symptoms.symptoms))

        # The latest run; all of them are on the Reports page.
        _, status_layout = section()
        status_layout.addWidget(heading(self._t("shell_last_run")))
        last_run = QWidget()
        self._last_run_layout = QHBoxLayout(last_run)
        self._last_run_layout.setContentsMargins(0, 0, 0, 0)
        status_layout.addWidget(last_run)

        # One line of the live panel's state; the panel is on its own page.
        winget_row = QHBoxLayout()
        self._winget_status_line = QLabel(self._t("winget_scanning"))
        self._winget_status_line.setObjectName("selectionScope")
        self._winget_status_line.setWordWrap(True)
        winget_row.addWidget(heading(self._t("category_winget")))
        winget_row.addWidget(self._winget_status_line, 1)
        self.winget_open_button = self._make_selection_button(
            self._t("winget_open_page"), lambda: self._goto(ModuleCategory.WINGET)
        )
        winget_row.addWidget(self.winget_open_button)
        status_layout.addLayout(winget_row)

        page_layout.addStretch(1)
        return page

    def _place_fix_buttons(self) -> None:
        narrow = self._problems_card.parentWidget().width() < _PROBLEM_ROW_WIDTH * style.text_scale()
        direction = QBoxLayout.Direction.TopToBottom if narrow else QBoxLayout.Direction.LeftToRight
        for body in self._problem_bodies:
            body.setDirection(direction)

    def _on_dashboard_resized(self, width: int) -> None:
        self._place_fix_buttons()
        columns = max(2, min(4, width // int(_TILE_COLUMN_WIDTH * style.text_scale())))
        if columns != self._dashboard_columns:
            self._dashboard_columns = columns
            self._layout_health_tiles()
            results = self._symptom_results_layout
            self._regrid(results, [results.itemAt(i).widget() for i in range(results.count())])

    def _layout_health_tiles(self) -> None:
        order = getattr(self, "_health_order", None) or list(self._health_tiles)
        self._regrid(self._health_grid, [self._health_tiles[area][0] for area in order])

    def _regrid(self, grid: QGridLayout, tiles: list) -> None:
        # Fewer tiles than columns share the whole width.
        columns = max(1, min(self._dashboard_columns, len(tiles)))
        for tile in tiles:
            grid.removeWidget(tile)
        for index, tile in enumerate(tiles):
            grid.addWidget(tile, index // columns, index % columns)
        # Columns of a previous, wider layout would keep their old stretch.
        for column in range(4):
            grid.setColumnStretch(column, 1 if column < columns else 0)

    def _confirm_replace_selection(self, name: str, wanted=()) -> bool:
        """D1: a preset (and Analyze, which loads one) replaces the selection.
        Ask first when that would lose ticks made by hand - any selection
        that is not exactly the preset lit now or already what is `wanted`."""
        selected = frozenset(aid for aid, cb in self._action_checkboxes.items() if cb.isChecked())
        if not selected or selected in (self._lit_preset_selection, frozenset(wanted)):
            return True
        return confirm_dialog.ask(
            self, self._t("app_title"),
            self._t("shell_replace_confirm").format(count=len(selected), name=name),
            self._t("shell_replace_verb"), language=self.settings.language,
        )

    def _run_dashboard_analysis(self) -> None:
        # Checked before _apply_preset, not left to run_selected_actions:
        # mid-batch the preset would still wipe the technician's checkbox
        # selection even though no second batch starts.
        if self._batch_start_blocked():
            return
        if "full_diagnostic" in PRESETS:
            if not self._confirm_replace_selection(self._t("preset_full_diagnostic")):
                return
            self._apply_preset("full_diagnostic")
            # Stay here: the result of this button is this page's tiles.
            self._goto(ModuleCategory.DASHBOARD)
            # G1: a DRY-RUN of read-only checks only prints their commands -
            # no findings, an unchanged dashboard. All SAFE: run them for real.
            checked = [aid for aid, cb in self._action_checkboxes.items() if cb.isChecked()]
            self.run_selected_actions(
                force_real=bool(checked) and all(self._find_action(aid)[1].risk == RiskLevel.SAFE for aid in checked)
            )

    def _last_run_row(self, run) -> QFrame:
        """The Overview's "last run": when, how many actions, how many
        failed, its report - and the way to the Reports page for the rest."""
        row = QFrame()
        row.setObjectName("historyRow")
        row.setProperty("failed", run.failed_count > 0)
        row_layout = QHBoxLayout(row)
        row_layout.setContentsMargins(10, 4, 6, 4)
        row_layout.setSpacing(8)
        text = QLabel(
            self._tn("history_row", run.action_count, "action", date=run.display_date(), failed=run.failed_count)
        )
        text.setObjectName("historyText")
        text.setWordWrap(True)
        row_layout.addWidget(text, 1)
        if run.dry_run:
            tag = QLabel(self._t("history_dry_run_tag"))
            tag.setObjectName("summaryDryRunNote")
            row_layout.addWidget(tag)
        if run.html_path is not None:
            open_button = self._make_selection_button(
                self._t("history_open"),
                lambda path=run.html_path: QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))),
            )
            open_button.setAccessibleName(f"{self._t('history_open')} - {run.display_date()}")
            row_layout.addWidget(open_button)
        row_layout.addWidget(self._make_selection_button(
            self._t("shell_all_runs"), lambda: self._goto(ModuleCategory.REPORTS)))
        return row

    def _refresh_history(self) -> None:
        """The Overview's "last run" line and the Reports page."""
        layout = getattr(self, "_last_run_layout", None)
        if layout is None:
            return
        while layout.count():
            widget = layout.takeAt(0).widget()
            if widget is not None:
                widget.deleteLater()
        runs = history.recent_runs(self.state_dir / "Reports", socket.gethostname(), limit=1)
        if runs:
            layout.addWidget(self._last_run_row(runs[0]))
        else:
            empty = QLabel(self._t("shell_last_run_none"))
            empty.setObjectName("selectionScope")
            layout.addWidget(empty)
        reports_page = getattr(self, "_category_groups", {}).get(ModuleCategory.REPORTS)
        if reports_page is not None:
            reports_page.reload()

    def _recommended_ids(self) -> list[str]:
        """Fixes of the open problems the findings reported (research G02)."""
        return health.recommended_fixes(self._findings, known_ids=self._action_checkboxes)

    def _fix_problem(self, action_ids: list[str], name: str) -> None:
        """"Fix: ..." beside a problem: selects just its fix and starts it the
        way the Run button does - a preview in Preview mode, the batch review
        in live mode."""
        if self._batch_start_blocked():
            self.statusBar().showMessage(self._t("shell_run_blocked"), 5000)
            return
        if not self._confirm_replace_selection(name, action_ids):
            return
        self._apply_selection(list(self._action_checkboxes), "none")
        self._add_to_selection(action_ids, name)
        self.run_selected_actions()

    def _refresh_problems(self, message_key: str) -> int:
        """One row per open problem, worst first; returns how many."""
        while self._problems_layout.count():
            self._problems_layout.takeAt(0).widget().deleteLater()
        self._fix_buttons = {}
        self._problem_bodies: list[QBoxLayout] = []  # a problem's texts and its button
        problems = sorted(health.problems(self._findings), key=lambda f: _HEALTH_STATE_ORDER[f["severity"]])
        tags = []
        for finding in problems:
            row = QFrame()
            row.setObjectName("actionRow")
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(0, 6, 0, 6)
            row_layout.setSpacing(10)
            tag = QLabel(self._t(f"health_state_{finding['severity']}"))
            tag.setObjectName("healthTag")
            tag.setProperty("state", finding["severity"])
            tag.setAlignment(Qt.AlignmentFlag.AlignCenter)
            row_layout.addWidget(tag, 0, Qt.AlignmentFlag.AlignVCenter)
            tags.append(tag)
            area = self._t(f"health_area_{finding.get('area')}")
            message = finding.get(message_key) or finding.get("msg_en", "")
            fixes = health.recommended_fixes({finding["id"]: finding}, known_ids=self._action_checkboxes)
            details = [area]
            if not fixes:
                details.append(self._t("dash_fix_manual"))
            elif self._fixes_run.issuperset(fixes):
                details.append(self._t("dash_fix_done"))
            texts = QVBoxLayout()
            texts.setSpacing(0)
            for text, name in ((message, ""), (" · ".join(details), "selectionScope")):
                label = QLabel(text)
                label.setObjectName(name)
                # Findings quote names from the PC (disks, devices, programs).
                label.setTextFormat(Qt.TextFormat.PlainText)
                label.setWordWrap(True)
                texts.addWidget(label)
            body = QHBoxLayout()
            body.setSpacing(6)
            body.addLayout(texts, 1)
            row_layout.addLayout(body, 1)
            self._problem_bodies.append(body)
            self._problems_layout.addWidget(row)
            if fixes:
                name = ", ".join(self._action_label(action_id) for action_id in fixes)
                text = self._t("dash_fix_dry" if self.settings.dry_run else "dash_fix_live").format(name=name)
                button = self._make_selection_button(text, lambda ids=fixes, n=name: self._fix_problem(ids, n))
                button.setObjectName("jobBtn")  # the accent chip: this is what to click
                button.setProperty("set", "true")
                button.setMinimumWidth(120)  # cut (the tooltip says it all) before the page scrolls sideways
                body.addWidget(button, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
                button.setToolTip(plain_tooltip(text))
                button.setAccessibleName(f"{text} - {area}: {message}")
                self._fix_buttons[finding["id"]] = button
        # One width, so the texts start at the same place in every row.
        for tag in tags:
            tag.ensurePolished()
        width = max((tag.sizeHint().width() for tag in tags), default=0)
        for tag in tags:
            tag.setMinimumWidth(width)
        self._place_fix_buttons()
        return len(problems)

    def _refresh_health_tiles(self) -> None:
        verdicts = health.area_verdicts(self._findings)
        message_key = "msg_en" if self.settings.language == "en" else "msg_sk"
        checked = sum(v["state"] != "unknown" for v in verdicts.values())
        unchecked = not checked
        found = self._refresh_problems(message_key)
        self._problems_card.setVisible(bool(found))
        if unchecked:
            icon, token, headline = "Diagnostic", "accent", self._t("dash_verdict_unchecked")
        elif found:
            worst = "critical" if any(f["severity"] == "critical" for f in self._findings.values()) else "attention"
            icon, token = "Warning", _HEALTH_STATE_COLORS[worst]
            headline = self._tn("dash_verdict_problems", found, "problem")
        else:
            icon, token, headline = "Completed", "ok", self._t("dash_verdict_ok")
        self._health_icon.setPixmap(self._icon(icon, token, 32).pixmap(32, 32))
        self._health_headline.setText(headline)
        self._health_empty_label.setVisible(unchecked)
        self._analyze_promise_label.setVisible(not unchecked)
        self._analyze_promise_label.setText(
            f"{self._t('dash_checked_areas').format(count=checked, total=len(verdicts))} "
            f"{self._t('dashboard_analyze_promise')}")
        recommended = self._recommended_ids()
        self.health_select_all_button.setVisible(len(recommended) > 1)
        self.health_select_all_button.setText(self._t("shell_health_select_all").format(count=len(recommended)))
        self._health_order = sorted(
            verdicts, key=lambda area: (_HEALTH_STATE_ORDER[verdicts[area]["state"]], list(verdicts).index(area))
        )
        self._layout_health_tiles()
        for area, (tile, state_label, icon_label) in self._health_tiles.items():
            verdict = verdicts[area]
            state = verdict["state"]
            icon_label.setPixmap(self._icon(_AREA_ICONS[area], _HEALTH_STATE_COLORS[state], 20).pixmap(20, 20))
            state_text = self._t("health_state_unchecked" if unchecked else f"health_state_{state}")
            count = len(health.problems({f["id"]: f for f in verdict["findings"]}))
            if count:
                state_text += f" · {count} {i18n.count_noun('problem', count, self.settings.language)}"
            state_label.setText(state_text)
            state_label.setProperty("state", state)
            state_label.style().unpolish(state_label)
            state_label.style().polish(state_label)
            # The reasons, worst first - the evidence behind the verdict. On
            # screen only as a tooltip: the problems are listed above.
            reasons = "\n".join(f.get(message_key) or f.get("msg_en", "") for f in verdict["findings"])
            reasons = reasons or self._t("health_unknown_reason")
            tile.setToolTip(plain_tooltip(reasons))
            tile.setAccessibleName(f"{self._t(f'health_area_{area}')}: {state_text}. {reasons}")

    def _refresh_dashboard(self) -> None:
        self._refresh_history()
        if getattr(self, "_health_tiles", None):
            self._refresh_health_tiles()
        # The groups holding a recommended fix open, so it is in view on its page.
        for action_id in self._recommended_ids():
            try:
                module, _ = self._find_action(action_id)
            except KeyError:
                continue
            self._expanded_modules.add(module.module_id)
        self._refresh_module_groups()
