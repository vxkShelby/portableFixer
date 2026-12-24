"""Dashboard tiles, health, history."""

import socket

from PySide6.QtCore import QUrl, Qt, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from . import style
from .. import health, history, pfjson, symptoms, undo
from ..models import ModuleCategory, RiskLevel
from ..settings import PRESETS
from .flow_layout import FlowLayout
from .mw_common import DASHBOARD_SYMPTOM_CHIPS, HISTORY_MAX_ROWS, _DashboardTile


# One tile column per this many pixels of dashboard width (2 to 4 columns).
_TILE_COLUMN_WIDTH = 210
# Worst verdict first on the health tiles.
_HEALTH_STATE_ORDER = {"critical": 0, "attention": 1, "unknown": 2, "ok": 3}


class _DashboardCard(QFrame):
    """The dashboard card; tells the mixin when its width changes so the tile
    grids can pick their column count."""

    resized = Signal(int)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.resized.emit(event.size().width())


class DashboardMixin:
    """Dashboard tiles, health, history.

    Methods moved verbatim out of MainWindow, which inherits them."""

    def _build_dashboard_card(self, category_i18n_keys: dict) -> QFrame:
        card = _DashboardCard()
        card.setObjectName("actionCard")
        card.resized.connect(self._on_dashboard_resized)
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(14, 10, 14, 10)
        card_layout.setSpacing(10)

        heading = QLabel(self._t("category_dashboard"))
        heading.setObjectName("cardHeading")
        card_layout.addWidget(heading)

        # B14: one-time "start here" hint, dismissed for good.
        self.first_run_banner = self._build_first_run_banner()
        card_layout.addWidget(self.first_run_banner)

        top_row = QHBoxLayout()
        top_row.setSpacing(16)
        # Kept on self so batch start/end can lock it together with
        # run_button - it starts a batch too. Its initial state matters when
        # a language toggle rebuilds the dashboard while a batch, its report
        # or an update download is still in flight.
        self.dashboard_analyze_button = QPushButton(self._t("dashboard_analyze_button"))
        self.dashboard_analyze_button.setObjectName("runButton")
        self.dashboard_analyze_button.setEnabled(not self._batch_start_blocked())
        self.dashboard_analyze_button.clicked.connect(lambda _checked=False: self._run_dashboard_analysis())
        top_row.addWidget(self.dashboard_analyze_button)
        self._analyze_promise_label = QLabel(self._t("dashboard_analyze_promise"))
        self._analyze_promise_label.setObjectName("selectionScope")
        top_row.addWidget(self._analyze_promise_label)
        top_row.addStretch(1)
        card_layout.addLayout(top_row)

        # Before the first analysis this block is the dashboard's hero: the one
        # primary button and one sentence saying it changes nothing. It stays
        # as the compact "analyze again" row once there are results.
        self._health_empty_label = QLabel(self._t("dashboard_analyze_hero"))
        self._health_empty_label.setObjectName("selectionScope")
        self._health_empty_label.setWordWrap(True)
        card_layout.addWidget(self._health_empty_label)

        # B6 / research G27: the home user's entry point. The client's
        # complaint -> the top 3 symptoms, each a tile like the health tiles
        # (title, why, buttons that only select - nothing runs until Run
        # selected and its review).
        hero = QWidget()
        hero_layout = QVBoxLayout(hero)
        hero_layout.setContentsMargins(0, 0, 0, 0)
        hero_layout.setSpacing(6)
        hero_title = QLabel(self._t("dashboard_symptom_title"))
        hero_title.setObjectName("cardHeading")
        hero_layout.addWidget(hero_title)
        self.symptom_box = QLineEdit()
        self.symptom_box.setObjectName("searchBox")
        self.symptom_box.setPlaceholderText(self._t("symptom_placeholder"))
        self.symptom_box.setMaxLength(symptoms.MAX_QUERY_CHARS)
        self.symptom_box.setAccessibleName(self._t("dashboard_symptom_title"))
        self.symptom_box.textChanged.connect(self._on_symptom_changed)
        hero_layout.addWidget(self.symptom_box)
        chip_row = FlowLayout()
        known = {symptom.id: symptom for symptom in self._symptoms.symptoms}
        for symptom_id in DASHBOARD_SYMPTOM_CHIPS:
            if symptom_id in known:
                title = known[symptom_id].title(self.settings.language)
                chip_row.addWidget(self._make_selection_button(title, lambda t=title: self.symptom_box.setText(t)))
        hero_layout.addLayout(chip_row)
        self._symptom_results = QWidget()
        self._symptom_results_layout = QGridLayout(self._symptom_results)
        self._symptom_results_layout.setContentsMargins(0, 0, 0, 0)
        self._symptom_results_layout.setSpacing(10)
        self._symptom_results.setVisible(False)
        hero_layout.addWidget(self._symptom_results)
        # No Modules/symptoms.yaml (or nothing usable in it): no box.
        hero.setVisible(bool(self._symptoms.symptoms))
        card_layout.addWidget(hero)

        # Research G02: one verdict per health area from the findings the
        # diagnostics reported - no score formula. Unknown until checked.
        self._health_grid = QGridLayout()
        self._health_grid.setSpacing(10)
        self._health_tiles = {}
        for area in pfjson.AREAS:
            tile = QFrame()
            tile.setObjectName("actionCard")
            tile_layout = QVBoxLayout(tile)
            tile_layout.setContentsMargins(10, 8, 10, 8)
            tile_layout.setSpacing(2)
            name_label = QLabel(self._t(f"health_area_{area}"))
            name_label.setObjectName("cardHeading")
            state_label = QLabel()
            state_label.setObjectName("healthState")
            reason_label = QLabel()
            reason_label.setObjectName("selectionScope")
            # Findings quote names from the PC (disks, devices, programs).
            reason_label.setTextFormat(Qt.TextFormat.PlainText)
            reason_label.setWordWrap(True)
            fix_button = QPushButton(self._t("health_fix_button"))
            fix_button.setObjectName("selectionBtn")
            # WP-E: seven "Select the fix" buttons must say which area they fix.
            fix_button.setAccessibleName(f"{self._t('health_fix_button')} - {self._t(f'health_area_{area}')}")
            fix_button.setVisible(False)
            fix_button.clicked.connect(lambda _checked=False, a=area: self._apply_recommended_selection(
                self._health_fixes(a), None))
            for widget in (name_label, state_label, reason_label, fix_button):
                tile_layout.addWidget(widget)
            tile_layout.addStretch(1)
            self._health_tiles[area] = (tile, state_label, reason_label, fix_button)
        card_layout.addLayout(self._health_grid)
        # B14: while nothing has been checked the tiles stay hidden - the hero
        # above says so once instead of seven identical "not checked" tiles.
        self._dashboard_columns = 3  # until the card's first resize says otherwise
        self._refresh_health_tiles()


        self._category_grid = QGridLayout()
        self._category_grid.setSpacing(10)
        self._category_tile_order: list[_DashboardTile] = []
        tile_categories = [c for c in self._categories_order if c not in (ModuleCategory.DASHBOARD, ModuleCategory.HARDWARE)]
        for category in tile_categories:
            tile = _DashboardTile()
            tile.setObjectName("actionCard")
            tile.setCursor(Qt.CursorShape.PointingHandCursor)
            tile_layout = QVBoxLayout(tile)
            tile_layout.setContentsMargins(10, 8, 10, 8)
            tile_layout.setSpacing(2)
            tile_top = QHBoxLayout()
            name_label = QLabel(self._t(category_i18n_keys.get(category, "")))
            name_label.setObjectName("cardHeading")
            name_label.setWordWrap(True)
            tile_top.addWidget(name_label, 1)
            count_pill = QLabel("0")
            count_pill.setObjectName("countPill")
            count_pill.setProperty("state", "idle")
            tile_top.addWidget(count_pill)
            tile_layout.addLayout(tile_top)
            count = self._category_module_action_counts.get(category, 0)
            sub_label = QLabel(self._tn("dashboard_actions_count", count, "action") if count else "")
            sub_label.setObjectName("selectionScope")
            tile_layout.addWidget(sub_label)
            self._dashboard_tile_count_labels[category] = count_pill
            self._dashboard_tiles[category] = tile
            tile.setAccessibleDescription(self._t("a11y_dashboard_tile_hint"))
            self._update_dashboard_tile_accessible_name(category)
            tile.activated.connect(lambda c=category: self._dashboard_tile_clicked(c))
            self._category_tile_order.append(tile)
        self._layout_category_tiles()
        card_layout.addLayout(self._category_grid)

        history_heading = QLabel(self._t("history_heading"))
        history_heading.setObjectName("cardHeading")
        card_layout.addWidget(history_heading)
        # One choice for every history row's "Save client package" button.
        self._history_handoff_diag_checkbox = self._make_handoff_diagnostics_checkbox()
        card_layout.addWidget(self._history_handoff_diag_checkbox)
        history_widget = QWidget()
        self._history_layout = QVBoxLayout(history_widget)
        self._history_layout.setContentsMargins(0, 0, 0, 0)
        self._history_layout.setSpacing(4)
        card_layout.addWidget(history_widget)
        self._refresh_history()

        winget_heading = QLabel(self._t("category_winget"))
        winget_heading.setObjectName("cardHeading")
        card_layout.addWidget(winget_heading)
        # One line of the live panel's state; the panel is on its own page.
        winget_row = QHBoxLayout()
        self._winget_status_line = QLabel(self._t("winget_scanning"))
        self._winget_status_line.setObjectName("selectionScope")
        self._winget_status_line.setWordWrap(True)
        winget_row.addWidget(self._winget_status_line, 1)
        self.winget_open_button = self._make_selection_button(
            self._t("winget_open_page"), lambda: self._dashboard_tile_clicked(ModuleCategory.WINGET)
        )
        winget_row.addWidget(self.winget_open_button)
        card_layout.addLayout(winget_row)

        card_layout.addStretch(1)
        return card

    def _on_dashboard_resized(self, width: int) -> None:
        columns = max(2, min(4, width // int(_TILE_COLUMN_WIDTH * style.text_scale())))
        if columns != self._dashboard_columns:
            self._dashboard_columns = columns
            self._layout_health_tiles()
            self._layout_category_tiles()
            results = self._symptom_results_layout
            self._regrid(results, [results.itemAt(i).widget() for i in range(results.count())])

    def _layout_category_tiles(self) -> None:
        self._regrid(self._category_grid, self._category_tile_order)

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

    def _update_dashboard_tile_accessible_name(self, category: ModuleCategory) -> None:
        # The tile's text lives in child QLabels focus never reaches - fold
        # name, recommended-fix count and action count into the tile itself.
        tile = self._dashboard_tiles.get(category)
        if tile is None:
            return
        name = self._t(self._category_i18n_keys.get(category, ""))
        pill = self._dashboard_tile_count_labels.get(category)
        findings = pill.text() if pill is not None else "0"
        if pill is not None and pill.property("state") == "idle":
            # G2-10: nothing analyzed yet - "0 fixes" would read as "all fine".
            parts = [name, self._t("health_state_unknown")]
        else:
            parts = [name, self._tn("a11y_dashboard_tile_findings", findings, "fix")]
        action_count = self._category_module_action_counts.get(category, 0)
        if action_count:
            parts.append(self._tn("dashboard_actions_count", action_count, "action"))
        tile.setAccessibleName(", ".join(parts))

    def _dashboard_tile_clicked(self, category: ModuleCategory) -> None:
        if category in self._categories_order:
            self.category_list.setCurrentRow(self._categories_order.index(category))

    def _run_dashboard_analysis(self) -> None:
        # Checked before _apply_preset, not left to run_selected_actions:
        # mid-batch the preset would still wipe the technician's checkbox
        # selection even though no second batch starts.
        if self._batch_start_blocked():
            return
        if "full_diagnostic" in PRESETS:
            self._apply_preset("full_diagnostic")
            # G1: a DRY-RUN of read-only checks only prints their commands -
            # no findings, an unchanged dashboard. All SAFE: run them for real.
            checked = [aid for aid, cb in self._action_checkboxes.items() if cb.isChecked()]
            self.run_selected_actions(
                force_real=bool(checked) and all(self._find_action(aid)[1].risk == RiskLevel.SAFE for aid in checked)
            )

    def _refresh_history(self) -> None:
        layout = getattr(self, "_history_layout", None)
        if layout is None:
            return
        while layout.count():
            widget = layout.takeAt(0).widget()
            if widget is not None:
                widget.deleteLater()
        runs = history.recent_runs(self.state_dir / "Reports", socket.gethostname(), limit=HISTORY_MAX_ROWS)
        if not runs:
            empty = QLabel(self._t("history_empty"))
            empty.setObjectName("selectionScope")
            layout.addWidget(empty)
            return
        for run in runs:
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
            if undo.read_run_script(self.state_dir, run.run_id) is not None:
                undo_button = self._make_selection_button(
                    self._t("history_undo"), lambda rid=run.run_id: self._show_undo_dialog(rid)
                )
                undo_button.setAccessibleName(f"{self._t('history_undo')} - {run.display_date()}")
                row_layout.addWidget(undo_button)
            handoff_button = self._make_selection_button(
                self._t("handoff_button"),
                lambda rid=run.run_id: self._save_handoff_package(
                    rid, include_diagnostics=self._history_handoff_diag_checkbox.isChecked()
                ),
            )
            handoff_button.setProperty("handoffRunId", run.run_id)
            handoff_button.setAccessibleName(f"{self._t('handoff_button')} - {run.display_date()}")
            row_layout.addWidget(handoff_button)
            layout.addWidget(row)

    def _recommended_ids(self) -> list[str]:
        """Fixes of the open problems the findings reported (research G02)."""
        return health.recommended_fixes(self._findings, known_ids=self._action_checkboxes)

    def _health_fixes(self, area: str) -> list[str]:
        problems = {fid: f for fid, f in self._findings.items() if f.get("area") == area}
        return health.recommended_fixes(problems, known_ids=self._action_checkboxes)

    def _refresh_health_tiles(self) -> None:
        verdicts = health.area_verdicts(self._findings)
        message_key = "msg_en" if self.settings.language == "en" else "msg_sk"
        unchecked = all(v["state"] == "unknown" for v in verdicts.values())
        self._health_empty_label.setVisible(unchecked)
        self._analyze_promise_label.setVisible(not unchecked)
        self.dashboard_analyze_button.setMinimumHeight(44 if unchecked else 0)
        self._health_order = sorted(
            verdicts, key=lambda area: (_HEALTH_STATE_ORDER[verdicts[area]["state"]], list(verdicts).index(area))
        )
        self._layout_health_tiles()
        for area, (tile, state_label, reason_label, fix_button) in self._health_tiles.items():
            verdict = verdicts[area]
            state = verdict["state"]
            tile.setVisible(not unchecked)
            state_label.setText(self._t("health_state_unchecked" if unchecked else f"health_state_{state}"))
            state_label.setProperty("state", state)
            state_label.style().unpolish(state_label)
            state_label.style().polish(state_label)
            # The reasons, worst first - the evidence behind the verdict.
            reasons = [f.get(message_key) or f.get("msg_en", "") for f in verdict["findings"]]
            reason_label.setText("\n".join(reasons) if reasons else self._t("health_unknown_reason"))
            reason_label.setVisible(not unchecked)
            fix_button.setVisible(state in ("attention", "critical") and bool(self._health_fixes(area)))
            tile.setAccessibleName(
                f"{self._t(f'health_area_{area}')}: {self._t(f'health_state_{state}')}. {reason_label.text()}"
            )
            # The tile frame never takes focus; its only focusable child carries the verdict.
            fix_button.setAccessibleDescription(tile.accessibleName())

    def _refresh_dashboard(self) -> None:
        self._refresh_history()
        if getattr(self, "_health_tiles", None):
            self._refresh_health_tiles()
        counts: dict[ModuleCategory, int] = {}
        for action_id in self._recommended_ids():
            try:
                module, _ = self._find_action(action_id)
            except KeyError:
                continue
            counts[module.category] = counts.get(module.category, 0) + 1
            self._expanded_modules.add(module.module_id)
        self._refresh_module_groups()
        # G13: a green "0" before anything was analyzed reads as "all fine".
        unchecked = all(v["state"] == "unknown" for v in health.area_verdicts(self._findings).values())
        for category, pill in self._dashboard_tile_count_labels.items():
            needs_fix_count = counts.get(category, 0)
            pill.setText(str(needs_fix_count))
            pill.setProperty("state", "warn" if needs_fix_count else "idle" if unchecked else "ok")
            pill.style().unpolish(pill)
            pill.style().polish(pill)
            self._update_dashboard_tile_accessible_name(category)
