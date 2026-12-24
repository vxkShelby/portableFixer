"""The Overview page: analyze, health, symptoms, presets, the last run."""

import socket

from PySide6.QtCore import QUrl, Signal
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

from . import confirm_dialog, style
from .. import health, history, pfjson, symptoms, undo
from ..models import ModuleCategory, RiskLevel
from ..settings import PRESETS
from .flow_layout import FlowLayout
from .mw_common import DASHBOARD_SYMPTOM_CHIPS, HISTORY_MAX_ROWS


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
    """The Overview page: analyze, health, symptoms, presets, the last run."""

    def _build_dashboard_card(self) -> QFrame:
        """In the order a visit goes: the one primary button (Analyze), its
        result (the health tiles) right under it, then the other ways to a
        selection (describe the problem, presets), then the last run."""
        card = _DashboardCard()
        card.setObjectName("actionCard")
        card.resized.connect(self._on_dashboard_resized)
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(14, 10, 14, 10)
        card_layout.setSpacing(8)

        def heading(text: str) -> QLabel:
            label = QLabel(text)
            label.setObjectName("sectionHeading")
            return label

        # The one-time "start here" card, dismissed for good.
        self.first_run_banner = self._build_first_run_banner()
        card_layout.addWidget(self.first_run_banner)

        top_row = QHBoxLayout()
        top_row.setSpacing(12)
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

        # Before the first analysis: one sentence saying it changes nothing.
        self._health_empty_label = QLabel(self._t("dashboard_analyze_hero"))
        self._health_empty_label.setObjectName("selectionScope")
        self._health_empty_label.setWordWrap(True)
        card_layout.addWidget(self._health_empty_label)

        # Research G02: one verdict per health area from the findings the
        # diagnostics reported - no score formula. Hidden until checked: one
        # sentence above instead of seven identical "not checked" tiles.
        health_row = QHBoxLayout()
        self._health_heading = heading(self._t("shell_health_heading"))
        health_row.addWidget(self._health_heading)
        health_row.addStretch(1)
        self.health_select_all_button = self._make_selection_button(
            "", lambda: self._add_to_selection(self._recommended_ids(), self._t("shell_health_heading")))
        health_row.addWidget(self.health_select_all_button)
        card_layout.addLayout(health_row)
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
            reason_label.setWordWrap(True)
            fix_button = QPushButton(self._t("health_fix_button"))
            fix_button.setObjectName("selectionBtn")
            fix_button.setVisible(False)
            # D1: adds to what is ticked; it only selects, nothing runs.
            fix_button.clicked.connect(lambda _checked=False, a=area: self._add_to_selection(
                self._health_fixes(a), self._t(f"health_area_{a}")))
            for widget in (name_label, state_label, reason_label, fix_button):
                tile_layout.addWidget(widget)
            tile_layout.addStretch(1)
            self._health_tiles[area] = (tile, state_label, reason_label, fix_button)
        card_layout.addLayout(self._health_grid)
        self._dashboard_columns = 3  # until the card's first resize says otherwise
        self._refresh_health_tiles()

        # B6 / research G27: the client's complaint -> the top 3 symptoms,
        # each a tile like the health tiles (title, why, buttons that only
        # select - nothing runs until Run selected and its review).
        hero = QWidget()
        hero_layout = QVBoxLayout(hero)
        hero_layout.setContentsMargins(0, 0, 0, 0)
        hero_layout.setSpacing(6)
        hero_layout.addWidget(heading(self._t("dashboard_symptom_title")))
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

        # Built-in and the technician's own presets share one row; the same
        # list is in the run bar's Selection menu, reachable from any page.
        # Saving/deleting rebuilds only what follows the built-in buttons
        # (_rebuild_custom_preset_buttons), not the whole window.
        card_layout.addWidget(heading(self._t("shell_presets_heading")))
        preset_row = FlowLayout()
        self._preset_layout = preset_row
        self._preset_buttons: dict[str, QPushButton] = {}
        for key in ("quick_clean", "full_diagnostic", "privacy_debloat"):
            preset_row.addWidget(self._make_preset_button(self._preset_button_text(key), key))
        self._builtin_preset_items = preset_row.count()
        self.save_preset_button = self._make_selection_button(self._t("preset_save_button"), self._on_save_preset_clicked)
        self.save_preset_button.setToolTip("Ctrl+S")
        self.save_preset_button.setEnabled(False)
        preset_row.addWidget(self.save_preset_button)
        self._rebuild_custom_preset_buttons()
        card_layout.addLayout(preset_row)

        # The latest run; all of them are on the Job page.
        card_layout.addWidget(heading(self._t("shell_last_run")))
        last_run = QWidget()
        self._last_run_layout = QHBoxLayout(last_run)
        self._last_run_layout.setContentsMargins(0, 0, 0, 0)
        card_layout.addWidget(last_run)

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
        card_layout.addLayout(winget_row)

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
        card_layout.addWidget(self.update_line)

        card_layout.addStretch(1)
        return card

    def _on_dashboard_resized(self, width: int) -> None:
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

    def _confirm_replace_selection(self, name: str) -> bool:
        """D1: a preset (and Analyze, which loads one) replaces the selection.
        Ask first when that would lose ticks made by hand - any selection
        that is not exactly the preset lit now."""
        selected = frozenset(aid for aid, cb in self._action_checkboxes.items() if cb.isChecked())
        if not selected or selected == self._lit_preset_selection:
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

    def _history_row(self, run, compact: bool) -> QFrame:
        """One run: when, how many actions, how many failed; its report, its
        undo script and its client package. compact (the Overview's "last
        run") keeps the report and points at the full list."""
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
        if compact:
            row_layout.addWidget(self._make_selection_button(
                self._t("shell_all_runs"), lambda: self._goto(ModuleCategory.JOB)))
            return row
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
        return row

    def _refresh_history(self) -> None:
        """The runs on the Job page and the Overview's "last run" line."""
        layouts = [getattr(self, name, None) for name in ("_history_layout", "_last_run_layout")]
        if None in layouts:
            return
        for layout in layouts:
            while layout.count():
                widget = layout.takeAt(0).widget()
                if widget is not None:
                    widget.deleteLater()
        runs = history.recent_runs(self.state_dir / "Reports", socket.gethostname(), limit=HISTORY_MAX_ROWS)
        for layout, shown, empty_key in (
            (layouts[0], runs, "history_empty"), (layouts[1], runs[:1], "shell_last_run_none"),
        ):
            if not shown:
                empty = QLabel(self._t(empty_key))
                empty.setObjectName("selectionScope")
                layout.addWidget(empty)
            for run in shown:
                layout.addWidget(self._history_row(run, compact=layout is layouts[1]))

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
        self._health_heading.setVisible(not unchecked)
        recommended = self._recommended_ids()
        self.health_select_all_button.setVisible(not unchecked and bool(recommended))
        self.health_select_all_button.setText(self._t("shell_health_select_all").format(count=len(recommended)))
        self.dashboard_analyze_button.setMinimumHeight(40 if unchecked else 0)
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
            fixes = self._health_fixes(area)
            fix_button.setVisible(state in ("attention", "critical") and bool(fixes))
            # How many actions the button ticks, and (WP-E) which area it fixes.
            fix_button.setText(self._t("shell_health_fix_count").format(count=len(fixes)))
            fix_button.setAccessibleName(f"{fix_button.text()} - {self._t(f'health_area_{area}')}")
            tile.setAccessibleName(
                f"{self._t(f'health_area_{area}')}: {self._t(f'health_state_{state}')}. {reason_label.text()}"
            )
            # The tile frame never takes focus; its only focusable child carries the verdict.
            fix_button.setAccessibleDescription(tile.accessibleName())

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
