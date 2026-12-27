"""Building the main window's widgets.

Five zones, top to bottom: top bar (who and what), notices (what needs a
decision now), navigation and page, output (on demand), run bar (what is
selected and the one button that starts it)."""

from dataclasses import replace

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QFont, QFontMetrics, QIcon, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from . import hw_tests, icons, mw_runs, style
from .. import paths, preflight, target_user
from ..models import ActionDef, ModuleCategory, ModuleDef, RiskLevel
from ..version import APP_VERSION
from .flow_layout import FlowLayout
from .mw_common import (
    CONSOLE_MAX_LINES,
    _ModuleGroup,
    _NoticeBox,
    _NoticeLabel,
    _RowCheckBox,
    _RowPushButton,
    _UPDATE_PHASE_KEYS,
    _WatchedLabel,
    copy_text,
    plain_tooltip,
)

CATEGORY_I18N_KEYS = {
    ModuleCategory.DASHBOARD: "category_dashboard",
    ModuleCategory.ALL: "shell_category_all",
    ModuleCategory.DIAGNOSTICS: "category_diagnostics",
    ModuleCategory.CLEANUP: "category_cleanup",
    ModuleCategory.REPAIR: "category_repair",
    ModuleCategory.SECURITY: "category_security",
    ModuleCategory.ANTIVIRUS: "category_antivirus",
    ModuleCategory.DRIVER_UPDATES: "category_driver_updates",
    ModuleCategory.WINGET: "category_winget",
    ModuleCategory.UNINSTALLER: "category_uninstaller",
    ModuleCategory.JOB: "shell_category_job",
    ModuleCategory.REPORTS: "shell_category_reports",
}
# icons.GLYPHS names; a page without one gets a blank of the same size.
CATEGORY_ICONS = {
    ModuleCategory.DASHBOARD: "Home",
    ModuleCategory.ALL: "Search",
    ModuleCategory.DIAGNOSTICS: "Diagnostic",
    ModuleCategory.CLEANUP: "Broom",
    ModuleCategory.REPAIR: "Repair",
    ModuleCategory.SECURITY: "Shield",
    ModuleCategory.ANTIVIRUS: "Bug",
    ModuleCategory.DRIVER_UPDATES: "Devices",
    ModuleCategory.WINGET: "Package",
    ModuleCategory.UNINSTALLER: "Delete",
    ModuleCategory.JOB: "Work",
    ModuleCategory.REPORTS: "Document",
}
# Pages that are tools or steps of a job, not lists of catalog actions.
TOOL_CATEGORIES = (ModuleCategory.WINGET, ModuleCategory.UNINSTALLER)
RISK_ORDER = (RiskLevel.SAFE, RiskLevel.MODERATE, RiskLevel.DESTRUCTIVE, RiskLevel.REQUIRES_REBOOT)
# Full notice rows shown at once; the rest wait behind "+N" (the live strip
# is not one of them and always shows).
VISIBLE_NOTICES = 2
# The widest label a row reserves room for, so risk lines up within a group.
ROW_LABEL_MAX_WIDTH = 320


class LayoutMixin:
    """Building the main window's widgets."""

    # --- small helpers -----------------------------------------------------

    def _icon(self, name: str, token: str = "text_soft", size: int = 16) -> QIcon:
        """A chrome icon in one of the theme's colours, painted once."""
        if style.is_high_contrast():
            color = self.palette().buttonText().color().name()
        else:
            color = style.PALETTES[style.active_theme()][token]
        cache = self.__dict__.setdefault("_icon_cache", {})
        key = (name, color, size)
        if key not in cache:
            cache[key] = icons.icon(name, color, size)
        return cache[key]

    def _make_icon_button(self, icon_name: str, fallback_text: str, tip: str) -> QToolButton:
        """Icon-only button; the text shows where Windows has no icon font."""
        button = QToolButton()
        button.setObjectName("iconBtn")
        button.setText(fallback_text)
        icon = self._icon(icon_name)
        if not icon.isNull():
            button.setProperty("iconName", icon_name)  # for _refresh_icons
            button.setIcon(icon)
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        button.setToolTip(tip)
        button.setAccessibleName(tip)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        return button

    def _refresh_icons(self) -> None:
        """The icons' colour is baked in: paint them again for a new theme."""
        self.__dict__.pop("_icon_cache", None)
        for button in self.findChildren(QToolButton):
            name = button.property("iconName")
            if name:
                button.setIcon(self._icon(name))
        for row, category in enumerate(self._categories_order):
            icon = self._icon(CATEGORY_ICONS[category]) if category in CATEGORY_ICONS else QIcon()
            if not icon.isNull():
                self.category_list.item(row).setIcon(icon)
        self._refresh_health_tiles()

    def _category_label(self, category: ModuleCategory) -> str:
        return self._t(CATEGORY_I18N_KEYS[category])

    def _goto(self, category: ModuleCategory) -> None:
        if category is not None and category in self._categories_order:
            self.category_list.setCurrentRow(self._categories_order.index(category))

    # --- top bar -------------------------------------------------------------

    def _target_user_sentence(self) -> tuple[str, str]:
        """(key, sentence) about whose profile user settings go to (research
        G25); ("", "") when that is the technician's own account."""
        target = self.target_user
        process_user = target.process_user or target.process_sid or "?"
        if target.differs:
            user = target.target_user or target.target_sid or "?"
            key = "target_user_banner_adminprot" if target.admin_protection else "target_user_banner"
            return key, self._t(key).format(user=user, process_user=process_user)
        if target.status in (target_user.AMBIGUOUS, target_user.NO_USER):
            key = "target_user_unsure_banner"
            return key, self._t(key).format(process_user=process_user)
        return "", ""

    def _build_account_chip(self) -> QLabel:
        """Who PortableFix runs as, and whose settings it changes when that
        is another account. The full sentence is the tooltip; the two cases
        where actions are skipped or land elsewhere also get a notice row."""
        target = self.target_user
        key, sentence = self._target_user_sentence()
        text = self._t("admin_pill" if self.is_admin else "readonly_pill")
        if target.differs:
            text += f" → {target.target_user or target.target_sid or '?'}"
        chip = QLabel(text)
        chip.setObjectName("adminPill")
        chip.setTextFormat(Qt.TextFormat.PlainText)  # an account name is not ours
        warn = not self.is_admin or key == "target_user_unsure_banner"
        chip.setProperty("admin", "false" if warn else "true")
        if key in ("target_user_banner", "target_user_banner_adminprot"):
            sentence_tip = self._t(key + "_tooltip").format(
                user=target.target_user or target.target_sid or "?",
                process_user=target.process_user or target.process_sid or "?", sid=target.target_sid or "?",
            )
            chip.setToolTip(plain_tooltip(f"{sentence}\n{sentence_tip}"))
        else:
            chip.setToolTip(plain_tooltip(sentence))
        chip.setAccessibleName(f"{text}. {sentence}" if sentence else text)
        return chip

    def _build_mode_switch(self) -> QWidget:
        """Preview only | Apply changes. No QButtonGroup on purpose: in an
        exclusive group an arrow key could move the choice to the live mode."""
        self.mode_switch = QFrame()
        self.mode_switch.setObjectName("modeSwitch")
        row = QHBoxLayout(self.mode_switch)
        row.setContentsMargins(2, 2, 2, 2)
        row.setSpacing(2)
        self.mode_preview_button = QPushButton(self._t("mode_preview"))
        self.mode_live_button = QPushButton(self._t("mode_live"))
        self.mode_live_button.setProperty("live", "true")
        for button, dry_run, tip in (
            (self.mode_preview_button, True, "mode_preview_tip"), (self.mode_live_button, False, "mode_live_tip"),
        ):
            button.setObjectName("modeBtn")
            button.setCheckable(True)
            button.setToolTip(self._t(tip))
            button.clicked.connect(lambda _checked=False, d=dry_run: self._on_dry_run_toggled(d))
            row.addWidget(button)
        return self.mode_switch

    def _build_top_bar(self) -> QFrame:
        bar = QFrame()
        bar.setObjectName("topBar")
        row = QHBoxLayout(bar)
        row.setContentsMargins(14, 6, 14, 6)
        row.setSpacing(10)
        icon_path = paths.app_icon_path(self.assets_dir)
        if icon_path.exists():
            logo_label = QLabel()
            logo_label.setPixmap(QIcon(str(icon_path)).pixmap(24, 24))
            row.addWidget(logo_label)
        title_label = QLabel(self._t("app_title"))
        title_label.setObjectName("appTitle")
        row.addWidget(title_label)
        self.job_button = self._make_selection_button(self._t("job_button"), self._open_job_dialog)
        self.job_button.setObjectName("jobBtn")
        self.job_button.setToolTip(f"{self._t('job_tooltip')} (Ctrl+J)")
        row.addWidget(self.job_button)
        self.job_button.setVisible(not self.settings.home_mode)
        row.addStretch(1)
        self.admin_label = self._build_account_chip()
        row.addWidget(self.admin_label)
        row.addWidget(self._build_mode_switch())
        # Wired by _build_sysinfo_panel, which owns what the toggle shows.
        self.sysinfo_toggle_button = self._make_icon_button("TVMonitor", "PC", self._t("shell_this_pc"))
        self.sysinfo_toggle_button.setCheckable(True)
        row.addWidget(self.sysinfo_toggle_button)
        row.addWidget(self._build_settings_button())
        return bar

    # --- notices -------------------------------------------------------------

    def _build_notices(self) -> QWidget:
        """The live strip, then the rows that need a decision now. At most
        VISIBLE_NOTICES of those show; the order below is their priority."""
        area = QWidget()
        column = QVBoxLayout(area)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        self.live_mode_banner = QLabel(self._t("live_mode_banner"))
        self.live_mode_banner.setObjectName("liveModeBanner")
        self.live_mode_banner.setWordWrap(True)
        column.addWidget(self.live_mode_banner)
        rows = QWidget()
        rows_layout = self._notice_grid = QGridLayout(rows)
        rows_layout.setContentsMargins(10, 0, 10, 0)
        rows_layout.setSpacing(4)
        rows_layout.setColumnStretch(0, 1)

        def box(name: str) -> tuple[_NoticeBox, QHBoxLayout]:
            notice = _NoticeBox()
            notice.setObjectName(name)
            layout = QHBoxLayout(notice)
            layout.setContentsMargins(10, 4, 10, 4)
            return notice, layout

        self.write_banner, write_layout = box("writeBanner")
        self.write_banner_label = QLabel("")
        self.write_banner_label.setWordWrap(True)
        write_layout.addWidget(self.write_banner_label, 1)
        self.write_retry_button = QPushButton(self._t("write_retry"))
        self.write_retry_button.clicked.connect(self._on_write_retry)
        write_layout.addWidget(self.write_retry_button)

        # D2: the ordinary case (settings go to the signed-in client) is the
        # account chip; a row only when nobody could be told for sure, or
        # under Administrator Protection, where cleanup actions refuse to run.
        key, sentence = self._target_user_sentence()
        self.target_user_banner = _NoticeLabel(sentence)
        self.target_user_banner.setObjectName("targetUserBanner")
        self.target_user_banner.setTextFormat(Qt.TextFormat.PlainText)
        self.target_user_banner.setWordWrap(True)
        self.target_user_banner.setToolTip(self.admin_label.toolTip())
        self.target_user_banner.setAccessibleName(sentence)
        self.target_user_banner.setVisible(key in ("target_user_unsure_banner", "target_user_banner_adminprot"))

        self.internal_error_banner, error_layout = box("writeBanner")
        error_label = QLabel(self._t("internal_error_see_log"))
        error_label.setWordWrap(True)
        error_layout.addWidget(error_label, 1)
        self._open_log_button = QPushButton(self._t("open_log"))
        self._open_log_button.clicked.connect(lambda _checked=False: self._open_crash_log())
        error_layout.addWidget(self._open_log_button)
        error_dismiss = self._make_selection_button(self._t("shell_dismiss"), self._dismiss_internal_error)
        error_layout.addWidget(error_dismiss)
        self.internal_error_banner.setVisible(getattr(self, "_internal_error_shown", False))

        self.readonly_banner, readonly_layout = box("readonlyBanner")
        self.readonly_banner_label = QLabel(self._t("readonly_banner"))
        self.readonly_banner_label.setWordWrap(True)
        readonly_layout.addWidget(self.readonly_banner_label, 1)
        self.restart_admin_button = QPushButton(self._t("restart_as_admin"))
        self.restart_admin_button.clicked.connect(self._on_restart_as_admin)
        readonly_layout.addWidget(self.restart_admin_button)
        self.readonly_banner.setVisible(not self.is_admin)

        # C9: "an update exists" is a dot on the gear and a line on the
        # Overview. This row shows only while the update downloads, waits
        # for the restart or has failed (_arrange_notices).
        self.update_banner, update_layout = box("updateBanner")
        self.update_banner_label = _WatchedLabel("")
        update_layout.addWidget(self.update_banner_label, 1)
        self.update_button = QPushButton(self._t("update_button"))
        self.update_button.setObjectName("runButton")
        self.update_button.setAccessibleName(self._t("update_button_a11y"))
        self.update_button.clicked.connect(lambda _checked=False: self._on_update_button_clicked())
        update_layout.addWidget(self.update_button)
        self.update_dismiss_button = QPushButton(self._t("update_dismiss"))
        self.update_dismiss_button.setObjectName("selectionBtn")
        self.update_dismiss_button.setAccessibleName(self._t("update_dismiss_a11y"))
        self.update_dismiss_button.clicked.connect(lambda _checked=False: self._on_update_dismiss_clicked())
        update_layout.addWidget(self.update_dismiss_button)
        self.update_banner.setVisible(False)

        self._notices = [
            self.write_banner, self.target_user_banner, self.internal_error_banner,
            self.readonly_banner, self.update_banner,
        ]
        for row, notice in enumerate(self._notices):
            rows_layout.addWidget(notice, row, 0)
        self._notices_expanded = False
        self.notices_more_button = self._make_selection_button("", self._expand_notices)
        rows_layout.addWidget(self.notices_more_button, 0, 1, Qt.AlignmentFlag.AlignVCenter)
        column.addWidget(rows)
        self._notice_rows = rows
        self._refresh_write_banner()
        for notice in self._notices:
            notice.arrange = self._arrange_notices
        self.update_banner_label.changed = self._arrange_notices
        self._arrange_notices()
        return area

    def _expand_notices(self) -> None:
        self._notices_expanded = True
        self._arrange_notices()

    def _update_is_quiet(self) -> bool:
        """An update is known and nothing about it is urgent: not downloading,
        not waiting for the restart, not failed."""
        info = self._pending_update_info
        return (
            info is not None and not self._update_in_progress and self._staged_update is None
            and self.update_banner_label.text() == self._t("update_available_banner").format(version=info.version)
        )

    def _arrange_notices(self) -> None:
        quiet_update = self.update_banner.wanted and self._update_is_quiet()
        wanted = [n for n in self._notices if n.wanted and not (n is self.update_banner and quiet_update)]
        if len(wanted) <= VISIBLE_NOTICES:
            self._notices_expanded = False
        shown = wanted if self._notices_expanded else wanted[:VISIBLE_NOTICES]
        for notice in self._notices:
            notice.place(notice in shown)
        hidden = len(wanted) - len(shown)
        if hidden:
            # Beside the last row shown: a row of its own costs the navigation
            # an entry at 1093 x 614.
            self._notice_grid.addWidget(
                self.notices_more_button, self._notices.index(shown[-1]), 1, Qt.AlignmentFlag.AlignVCenter
            )
        self.notices_more_button.setVisible(hidden > 0)
        self.notices_more_button.setText(f"+{hidden}")
        self.notices_more_button.setAccessibleName(self._t("shell_notices_more").format(count=hidden))
        self.notices_more_button.setToolTip(self.notices_more_button.accessibleName())
        self._notice_rows.setVisible(bool(shown))
        self._refresh_update_indicator(quiet_update)

    def _refresh_update_indicator(self, available: bool) -> None:
        """The gear's dot and the Overview line for a PortableFix update."""
        info = self._pending_update_info
        version = info.version if available and info is not None else ""
        self._update_version = version  # the Settings dialog says the same
        name = self._t("settings_button_tooltip")
        if version:
            name = self._t("shell_settings_update").format(name=name, version=version)
        # The dot is text beside the icon; without an icon font the gear is text too.
        has_icon = not self.settings_button.icon().isNull()
        self.settings_button.setText(("" if has_icon else "⚙") + (" •" if version else ""))
        self.settings_button.setToolButtonStyle(
            Qt.ToolButtonStyle.ToolButtonIconOnly if has_icon and not version
            else Qt.ToolButtonStyle.ToolButtonTextBesideIcon
        )
        self.settings_button.setToolTip(name)
        self.settings_button.setAccessibleName(name)
        line = getattr(self, "update_line", None)
        if line is not None:
            self.update_line_label.setText(self._t("shell_update_line").format(version=version))
            line.setVisible(bool(version))

    def _dismiss_internal_error(self) -> None:
        self._internal_error_shown = False
        self.internal_error_banner.setVisible(False)

    # --- first-run card --------------------------------------------------------

    def _build_first_run_banner(self) -> QFrame:
        """The one-time "start here" card on the Overview: three steps that
        point at the three zones a newcomer must find (Overview, run bar,
        mode switch). "Got it" hides it for good (Settings.first_run_seen)."""
        banner = QFrame()
        banner.setObjectName("firstRunBanner")
        column = QVBoxLayout(banner)
        column.setContentsMargins(12, 8, 12, 8)
        column.setSpacing(3)
        title = QLabel(self._t("shell_first_title"))
        title.setObjectName("sectionHeading")
        column.addWidget(title)
        lines = [f"{number}  {self._t(f'shell_first_step_{number}')}" for number in (1, 2, 3)]
        lines.append(f"{self._t('shell_first_risk')}  " + "   ".join(self._risk_text(risk) for risk in RISK_ORDER))
        lines.append(self._t("shell_first_restore"))
        for line in lines:
            label = QLabel(line)
            label.setWordWrap(True)
            column.addWidget(label)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(self._make_selection_button(self._t("shortcuts_title"), self._show_shortcuts_help))
        close = QPushButton(self._t("shell_first_ok"))
        close.clicked.connect(lambda _checked=False: self._dismiss_first_run_hint())
        buttons.addWidget(close)
        column.addLayout(buttons)
        banner.setAccessibleName(title.text())
        banner.setAccessibleDescription(" ".join(lines))
        # The card's own words: the button alone would read "Got it".
        close.setAccessibleDescription(" ".join(lines))
        banner.setVisible(not self.settings.first_run_seen)
        self._first_run_close = close
        return banner

    def _dismiss_first_run_hint(self) -> None:
        self.first_run_banner.setVisible(False)
        if not self.settings.first_run_seen:
            self.settings.first_run_seen = True
            self._persist_settings()

    def _show_first_run_hint(self) -> None:
        """Settings > Help: brings the dismissed first-run card back on the
        Overview (first_run_seen stays set, so it is gone again next start)."""
        self._goto(ModuleCategory.DASHBOARD)
        self.first_run_banner.setVisible(True)
        self._first_run_close.setFocus(Qt.FocusReason.OtherFocusReason)

    # --- navigation ------------------------------------------------------------

    def _modules_for_view(self) -> list[ModuleDef]:
        # Home mode (wave 3 U1) lists SAFE actions only: the rows are built
        # from this list, so a non-SAFE action gets no checkbox at all and
        # nothing (preset, symptom, resume) can tick it. self.modules stays
        # whole for lookups and the report.
        if not self.settings.home_mode:
            return self.modules
        listed = [replace(m, actions=[a for a in m.actions if a.risk == RiskLevel.SAFE]) for m in self.modules]
        return [m for m in listed if m.actions]

    def _build_navigation(self) -> QWidget:
        """The find box and the pages, in groups: overview; the catalog;
        tools; the job. None in _categories_order is a gap between groups, so
        a category's index there is its row in the list."""
        home_mode = self.settings.home_mode
        catalog: list[ModuleCategory] = []
        for module in self._listed_modules:
            if module.category not in catalog and module.category not in TOOL_CATEGORIES:
                catalog.append(module.category)
        # The live winget panel needs no catalog action; installed programs
        # are found when the page opens. Home mode leaves uninstalling and
        # the hand-over to the technician and keeps only the list of runs.
        tools = [ModuleCategory.WINGET] + ([] if home_mode else [ModuleCategory.UNINSTALLER])
        self._categories_order: list[ModuleCategory | None] = [
            ModuleCategory.DASHBOARD, None, ModuleCategory.ALL, *catalog, None, *tools, None,
            # Home mode has no job and no hand-over: only the saved runs.
            *([] if home_mode else [ModuleCategory.JOB]), ModuleCategory.REPORTS,
        ]

        panel = QWidget()
        column = QVBoxLayout(panel)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(6)
        self.search_box = QLineEdit()
        self.search_box.setObjectName("searchBox")
        self.search_box.setPlaceholderText(self._t("search_placeholder"))
        self.search_box.setAccessibleName(self._t("search_placeholder"))
        self.search_box.setToolTip(f"{self._t('search_placeholder')} (Ctrl+F)")
        self.search_box.setClearButtonEnabled(True)
        self.search_box.textChanged.connect(self._on_search_changed)
        # Esc clears the search - handled on the box itself (eventFilter)
        # rather than as a window-wide shortcut, which would also swallow
        # Esc from dialogs and the console.
        self.search_box.installEventFilter(self)
        column.addWidget(self.search_box)

        self.category_list = QListWidget()
        self.category_list.setObjectName("categoryList")
        self.category_list.setAccessibleName(self._t("a11y_category_list"))
        self.category_list.setIconSize(QSize(16, 16))
        self.category_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        blank = QPixmap(16, 16)
        blank.fill(Qt.GlobalColor.transparent)
        labels = []
        for category in self._categories_order:
            if category is None:
                gap = QListWidgetItem("")
                gap.setFlags(Qt.ItemFlag.NoItemFlags)  # not selectable, not focusable, not read
                gap.setSizeHint(QSize(0, 9))
                self.category_list.addItem(gap)
                continue
            label = self._category_label(category)
            labels.append(label)
            item = QListWidgetItem(label)
            icon = self._icon(CATEGORY_ICONS[category]) if category in CATEGORY_ICONS else QIcon()
            item.setIcon(QIcon(blank) if icon.isNull() else icon)
            self.category_list.addItem(item)
        # Sized to the longest label, measured in bold (the selected item is
        # bold, style.py). +64: the stylesheet's item padding and border and
        # the list's padding. +24: the icon. +28: the count of ticked actions
        # an entry shows after its name.
        bold_font = QFont(self.category_list.font())
        bold_font.setBold(True)
        metrics = QFontMetrics(bold_font)
        widest_label = max((metrics.horizontalAdvance(label) for label in labels), default=0)
        widest_label = int(widest_label * style.text_scale())
        panel.setFixedWidth(min(max(widest_label + 64 + 24 + 28, 190), 300))
        column.addWidget(self.category_list, 1)
        # _fit_navigation on resize. The viewport, not the list: the list's
        # own resize event comes before its viewport has the new height.
        self._nav_viewport = self.category_list.viewport()
        self._nav_viewport.installEventFilter(self)
        return panel

    def _fit_navigation(self) -> None:
        """A list too short for every entry (1093 x 614 with two notices)
        gives up the gaps between its groups before it scrolls."""
        nav = self.category_list
        gaps = [row for row, category in enumerate(self._categories_order) if category is None]
        entries = sum(nav.sizeHintForRow(row) for row in range(nav.count()) if row not in gaps)
        tight = entries + sum(nav.item(row).sizeHint().height() for row in gaps) > nav.viewport().height()
        for row in gaps:
            nav.item(row).setHidden(tight)

    def _refresh_nav_counts(self) -> None:
        """S2: an entry shows how many actions are ticked on its page."""
        for row, category in enumerate(self._categories_order):
            if category is None:
                continue
            ids = self._category_page_ids(category)
            count = sum(self._action_checkboxes[aid].isChecked() for aid in ids)
            label = self._category_label(category)
            item = self.category_list.item(row)
            item.setText(f"{label}   {count}" if count else label)
            item.setData(
                Qt.ItemDataRole.AccessibleTextRole,
                self._t("shell_nav_selected").format(label=label, count=count) if count else label,
            )

    # --- page: header and catalog cards -----------------------------------------

    def _build_page_tools(self) -> QWidget:
        """The header of the current page: title, counts, one sentence on
        what the page is for, and on catalog pages the risk filter and one
        Select menu."""
        header = QWidget()
        row = QHBoxLayout(header)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        texts = QVBoxLayout()
        texts.setSpacing(0)
        row.addLayout(texts, 1)
        title_row = QHBoxLayout()
        title_row.setSpacing(8)
        texts.addLayout(title_row)
        self.page_title = QLabel()
        self.page_title.setObjectName("pageTitle")
        title_row.addWidget(self.page_title)
        self.page_info = QLabel()
        self.page_info.setObjectName("selectionScope")
        self.page_info.setTextFormat(Qt.TextFormat.PlainText)  # repeats the search text
        # Never the reason the window cannot get narrower.
        self.page_info.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        title_row.addWidget(self.page_info, 1)
        self.page_description = QLabel()
        self.page_description.setObjectName("selectionScope")
        self.page_description.setWordWrap(True)
        texts.addWidget(self.page_description)
        if self.settings.home_mode:
            self.home_mode_notice = QLabel(self._t("shell_page_home_only"))
            self.home_mode_notice.setObjectName("selectionScope")
            self.home_mode_notice.setToolTip(self._t("home_mode_notice"))
            self.home_mode_notice.setAccessibleName(self._t("home_mode_notice"))
            row.addWidget(self.home_mode_notice)
        # D3: the filter narrows the page in view, the whole catalog on "All
        # actions"; going to another page resets it.
        listed_risks = {action.risk for module in self._listed_modules for action in module.actions}
        self.risk_filter = QComboBox()
        self.risk_filter.setAccessibleName(self._t("risk_filter_a11y"))
        self.risk_filter.addItem(self._t("risk_filter_all"), "")
        for risk in RISK_ORDER:
            if risk in listed_risks:
                self.risk_filter.addItem(self._risk_text(risk), risk.value)
        self._risk_filter_useful = len(listed_risks) > 1
        self.risk_filter.currentIndexChanged.connect(lambda _index: self._refresh_page())
        row.addWidget(self.risk_filter)

        self.page_select_button = QToolButton()
        self.page_select_button.setObjectName("selectionBtn")
        self.page_select_button.setText(self._t("select_menu"))
        self.page_select_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.page_select_button.setCursor(Qt.CursorShape.PointingHandCursor)
        menu = QMenu(self.page_select_button)
        self.page_select_all_action = menu.addAction(self._t("shell_page_select_shown"))
        self.page_select_all_action.triggered.connect(
            lambda _checked=False: self._select_shown("all"))
        self.page_select_safe_action = menu.addAction(
            self._t("select_risk_only").format(risk=self._risk_text(RiskLevel.SAFE)))
        self.page_select_safe_action.triggered.connect(
            lambda _checked=False: self._select_shown(RiskLevel.SAFE.value))
        menu.addSeparator()
        self.page_select_none_action = menu.addAction(self._t("shell_page_select_none"))
        self.page_select_none_action.triggered.connect(
            lambda _checked=False: self._apply_selection(self._page_action_ids(), "none"))
        self.page_select_button.setMenu(menu)
        row.addWidget(self.page_select_button)
        return header

    def _build_preset_row(self) -> QWidget:
        """The presets, on top of every page that lists actions. Built-in and
        the technician's own share one row; the same list is in the run bar's
        Selection menu. Saving/deleting rebuilds only what follows the
        built-in buttons (_rebuild_custom_preset_buttons)."""
        self._preset_row = QWidget()
        self._preset_layout = FlowLayout()
        self._preset_row.setLayout(self._preset_layout)
        caption = QLabel(self._t("shell_presets_heading"))
        caption.setObjectName("selectionScope")
        self._preset_layout.addWidget(caption)
        self._preset_buttons: dict[str, QPushButton] = {}
        for key in ("quick_clean", "full_diagnostic", "privacy_debloat"):
            self._preset_layout.addWidget(self._make_preset_button(self._preset_button_text(key), key))
        self._builtin_preset_items = self._preset_layout.count()
        self.save_preset_button = self._make_selection_button(self._t("preset_save_button"), self._on_save_preset_clicked)
        self.save_preset_button.setToolTip("Ctrl+S")
        self.save_preset_button.setEnabled(False)
        self._preset_layout.addWidget(self.save_preset_button)
        self._rebuild_custom_preset_buttons()
        return self._preset_row

    def _build_search_empty_state(self) -> QWidget:
        box = QWidget()
        row = QHBoxLayout(box)
        row.setContentsMargins(0, 0, 0, 0)
        self._search_empty_label = QLabel()
        self._search_empty_label.setObjectName("emptyState")
        self._search_empty_label.setTextFormat(Qt.TextFormat.PlainText)
        self._search_empty_label.setWordWrap(True)
        row.addWidget(self._search_empty_label, 1)
        self.search_clear_button = self._make_selection_button(self._t("shell_search_clear"), self.search_box.clear)
        row.addWidget(self.search_clear_button)
        self.risk_clear_button = self._make_selection_button(
            self._t("shell_risk_clear"), lambda: self.risk_filter.setCurrentIndex(0))
        row.addWidget(self.risk_clear_button)
        self.show_all_button = self._make_selection_button(
            self._t("shell_show_all"), lambda: self._show_selected_only(False))
        row.addWidget(self.show_all_button)
        box.setHidden(True)
        self._search_empty_box = box
        return box

    def _undo_chip(self, action: ActionDef) -> QLabel:
        chip = QLabel(("↶ " if action.has_undo else "") + self._undo_text(action))
        chip.setObjectName("riskBadge")
        chip.setProperty("risk", "UNDO" if action.has_undo else "NOUNDO")
        chip.setToolTip(self._t("undo_chip_yes_tip" if action.has_undo else "review_note_no_undo"))
        return chip

    def _build_module_group(self, module: ModuleDef) -> _ModuleGroup:
        key = f"module_title_{module.module_id}"
        title = self._t(key)
        group = _ModuleGroup(
            title if title != key else module.module_id,  # a UserModules/ module has no title
            [action.id for action in module.actions],
            any(not action.exclude_from_select_all for action in module.actions),
        )
        # S8: what risks are inside, before the group is opened.
        counts = [(risk, sum(action.risk == risk for action in module.actions)) for risk in RISK_ORDER]
        group.risk_label.setText(
            f"{len(module.actions)}   " + "  ".join(f"{n} {self._risk_text(risk).split()[0]}" for risk, n in counts if n)
        )
        group.risk_summary = ", ".join(f"{n} {self._risk_text(risk, glyph=False)}" for risk, n in counts if n)
        group.risk_label.setToolTip(group.risk_summary)
        group.toggle.clicked.connect(lambda _checked=False: self._toggle_module_group(module.module_id))
        group.select_button.clicked.connect(lambda _checked=False: self._toggle_group_selection(group))
        self._module_groups[module.module_id] = group
        return group

    def _build_action_row(self, module: ModuleDef, action: ActionDef) -> QWidget:
        """One action: checkbox with the label, risk, undo, state chips; then
        Preview and details at the right edge. The label and its chips wrap on
        a narrow screen (FlowLayout); _align_action_rows gives the labels of a
        group one width, so risk starts at the same place in every row."""
        language = self.settings.language
        row_widget = QFrame()
        row_widget.setObjectName("actionRow")
        row_widget.setAttribute(Qt.WidgetAttribute.WA_Hover)
        outer_row = QHBoxLayout(row_widget)
        outer_row.setContentsMargins(0, 2, 0, 2)
        outer_row.setSpacing(8)
        row = FlowLayout(8)
        outer_row.addLayout(row, 1)
        checkbox = _RowCheckBox(action.label(language))
        checkbox.setToolTip(action.description(language))
        checkbox.setAccessibleDescription(action.description(language))
        checkbox.setAccessibleName(self._action_accessible_name(action))
        checkbox.stateChanged.connect(self._on_checkbox_state_changed)
        self._action_checkboxes[action.id] = checkbox
        row.addWidget(checkbox)
        badge = QLabel(self._risk_text(action.risk))
        badge.setObjectName("riskBadge")
        badge.setToolTip(action.risk.value)
        badge.setProperty("risk", action.risk.value)
        row.addWidget(badge)
        self._action_risk_badges[action.id] = badge
        if action.risk != RiskLevel.SAFE:
            row.addWidget(self._undo_chip(action))
        if not self.is_admin and preflight.profile_for([(module, action)]).needs_admin:
            # Same predicate as the pre-flight "no_admin" blocker: say it
            # here, not only after "Run".
            admin_chip = QLabel(self._t("admin_chip"))
            admin_chip.setObjectName("riskBadge")
            admin_chip.setProperty("risk", "ADMIN")
            admin_chip.setToolTip(self._t("admin_chip_tip"))
            admin_chip.setAccessibleName(self._t("admin_chip_tip"))
            row.addWidget(admin_chip)
        if module.custom:
            # Research G32: from UserModules/ - the shop's own action, not
            # shipped with or checked by PortableFix.
            custom_badge = QLabel(self._t("custom_badge"))
            custom_badge.setObjectName("riskBadge")
            custom_badge.setProperty("risk", "CUSTOM")
            custom_badge.setToolTip(self._t("custom_badge_tip"))
            custom_badge.setAccessibleName(self._t("custom_badge_tip"))
            row.addWidget(custom_badge)
        status_label = QLabel("")
        status_label.setObjectName("actionStatus")
        self._action_status_labels[action.id] = status_label
        row.addWidget(status_label)
        if action.check_command:
            # Research G09: "already applied?" - filled in by the background
            # check when this category is shown.
            check_chip = QLabel("")
            check_chip.setObjectName("actionStatus")
            check_chip.setProperty("checkChip", True)
            self._action_check_chips[action.id] = check_chip
            row.addWidget(check_chip)
            self._set_check_chip(action.id, self._check_results.get(action.id))
        if action.preview_command:
            # Only where a real preview exists - no guessed numbers for the
            # rest (research-design-additions item 6).
            preview_button = _RowPushButton(self._t("preview_button"))
            preview_button.setObjectName("selectionBtn")
            preview_button.setFocusPolicy(Qt.FocusPolicy.ClickFocus)  # a Tab stop while its row has focus, see _RowKeys
            preview_button.clicked.connect(lambda _checked=False, a=action.id: self._on_preview_clicked(a))
            preview_button.setToolTip(self._t("preview_tooltip"))
            preview_button.setAccessibleName(f"{self._t('preview_button')}: {action.label(language)}")
            preview_button.setEnabled(self._preview_runner is None)
            self._preview_buttons[action.id] = preview_button
            outer_row.addWidget(preview_button)
        detail_toggle, detail_panel = self._make_action_detail_toggle(action)
        self._action_detail_toggles[action.id] = detail_toggle
        self._action_detail_panels[action.id] = detail_panel
        outer_row.addWidget(detail_toggle)
        row_container = self._wrap_row_with_detail_panel(row_widget, detail_panel)
        self._action_rows[action.id] = row_container
        return row_container

    def _build_catalog_card(self, category: ModuleCategory) -> QFrame:
        category_modules = [module for module in self._listed_modules if module.category == category]
        card = QFrame()
        card.setObjectName("actionCard")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(14, 8, 14, 8)
        card_layout.setSpacing(2)
        # Shown on "All actions", where several cards are in view; on the
        # category's own page the page header already says it.
        heading = QLabel(self._t(CATEGORY_I18N_KEYS[category]))
        heading.setObjectName("cardHeading")
        card_layout.addWidget(heading)
        self._category_headings[category] = heading
        if category == ModuleCategory.WINGET:
            self._winget_panel = self._build_winget_updates_panel()
            card_layout.addWidget(self._winget_panel)
        self._category_action_ids[category] = []
        for module in category_modules:
            rows_layout = card_layout
            aligned: list[str] = []
            if len(category_modules) > 1:
                # One module needs no second heading under the card's own.
                group = self._build_module_group(module)
                card_layout.addWidget(group)
                rows_layout = group.rows
            for action in module.actions:
                self._category_action_ids[category].append(action.id)
                aligned.append(action.id)
                rows_layout.addWidget(self._build_action_row(module, action))
            self._row_alignment_groups.append(aligned)
        return card

    def _build_job_card(self) -> QFrame:
        """S5: the steps of handing a PC back in one place - the job and the
        hardware tests (both read and write the hand-over form in the run's
        audit log, P-10). The runs with their reports and packages are the
        Reports page. Not built in Home mode."""
        card = QFrame()
        card.setObjectName("actionCard")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(14, 10, 14, 10)
        card_layout.setSpacing(6)

        def heading(text: str) -> QLabel:
            label = QLabel(text)
            label.setObjectName("sectionHeading")
            return label

        if not self.settings.home_mode:
            job_row = QHBoxLayout()
            job_row.addWidget(heading(self._t("shell_job_heading")))
            job_row.addStretch(1)
            self.job_edit_button = self._make_selection_button("", self._open_job_dialog)
            self.job_edit_button.setToolTip(f"{self._t('job_tooltip')} (Ctrl+J)")
            job_row.addWidget(self.job_edit_button)
            card_layout.addLayout(job_row)
            self.job_summary_label = QLabel()
            self.job_summary_label.setObjectName("selectionScope")
            self.job_summary_label.setTextFormat(Qt.TextFormat.PlainText)  # typed by the technician
            self.job_summary_label.setWordWrap(True)
            card_layout.addWidget(self.job_summary_label)
            forms_row = QHBoxLayout()
            forms_button = self._make_selection_button(self._t("job_forms_button"), self._open_forms_dialog)
            forms_button.setToolTip(self._t("job_forms_tooltip"))
            forms_row.addWidget(forms_button)
            forms_row.addStretch(1)
            card_layout.addLayout(forms_row)

            card_layout.addWidget(heading(self._t("category_hardware")))
            hint = QLabel(self._t("hardware_page_hint"))
            hint.setObjectName("selectionScope")
            hint.setWordWrap(True)
            card_layout.addWidget(hint)
            # The list opens the tests itself; a result goes to the hand-over form.
            self.hw_checklist = hw_tests.HardwareChecklist(self.settings.language)
            self.hw_checklist.result_changed.connect(self._save_hw_result)
            card_layout.addWidget(self.hw_checklist)
            self._refresh_hw_results()
        card_layout.addStretch(1)
        return card

    def _build_catalog_pages(self) -> QScrollArea:
        scroll = QScrollArea()
        scroll.setAccessibleName(self._t("a11y_action_list"))
        scroll.setWidgetResizable(True)
        scroll_content = QWidget()
        scroll_layout = QVBoxLayout(scroll_content)
        scroll_layout.setContentsMargins(0, 0, 6, 0)
        scroll_layout.setSpacing(8)
        # Scrolls with the list: many saved presets must not take the page.
        scroll_layout.addWidget(self._build_preset_row())
        scroll_layout.addWidget(self._build_search_empty_state())

        self._category_groups: dict[ModuleCategory, QWidget] = {}
        self._category_action_ids: dict[ModuleCategory, list[str]] = {}
        self._category_headings: dict[ModuleCategory, QLabel] = {}
        self._category_i18n_keys = CATEGORY_I18N_KEYS
        self._health_tiles: dict = {}
        self._module_groups: dict[str, _ModuleGroup] = {}
        self.hw_checklist = None
        self.job_summary_label = None  # the Home view builds no Job page
        self._action_risk_badges: dict[str, QLabel] = {}
        self._row_alignment_groups: list[list[str]] = []
        for category in self._categories_order:
            if category in (None, ModuleCategory.ALL):
                continue  # "All actions" shows the catalog cards themselves
            if category == ModuleCategory.DASHBOARD:
                card = self._build_dashboard_card()
            elif category == ModuleCategory.UNINSTALLER:
                card = self._build_uninstaller_card()
            elif category == ModuleCategory.JOB:
                card = self._build_job_card()
            elif category == ModuleCategory.REPORTS:
                card = mw_runs.build_runs_page(self)
            else:
                card = self._build_catalog_card(category)
            self._category_action_ids.setdefault(category, [])
            self._category_groups[category] = card
            scroll_layout.addWidget(card)
        self._refresh_job_button()
        self._refresh_history()
        scroll_layout.addStretch(1)
        scroll.setWidget(scroll_content)
        self._action_scroll = scroll
        return scroll

    def _align_action_rows(self) -> None:
        """S8: within a group every label reserves the same width (the widest
        one, capped) and every risk badge the widest badge's, so risk and undo
        line up from row to row. Measured after the stylesheet reached them."""
        cap = int(ROW_LABEL_MAX_WIDTH * style.text_scale())
        for action_ids in self._row_alignment_groups:
            for widgets, limit in (
                ([self._action_checkboxes[aid] for aid in action_ids], cap),
                ([self._action_risk_badges[aid] for aid in action_ids], cap),
            ):
                width = 0
                for widget in widgets:
                    widget.ensurePolished()
                    width = max(width, widget.sizeHint().width())
                for widget in widgets:
                    widget.setMinimumWidth(min(width, limit))

    # --- output panel --------------------------------------------------------------

    def _build_output(self) -> QWidget:
        """The output of what runs: closed (no height at all), open in the
        splitter, the whole window, or a window of its own (mw_console)."""
        self.console = QPlainTextEdit()
        self.console.setObjectName("console")
        self.console.setAccessibleName(self._t("a11y_console"))
        self.console.setReadOnly(True)
        # Unbounded, the console kept every line of every batch for the whole
        # session (DISM/SFC alone emit thousands) - memory only ever grew.
        # Full per-action output is still in the audit log and the report.
        self.console.setMaximumBlockCount(CONSOLE_MAX_LINES)
        self._console_window: QDialog | None = None
        self._console_fullscreen = False
        # Closed until a batch starts (the first build) - a rebuild (language
        # toggle) keeps whatever the technician chose.
        start_collapsed = getattr(self, "_console_collapsed", True) and not self._batch_active
        self._console_collapsed = False
        self._console_unread = False
        self._console_expanded_sizes: list[int] | None = None
        self._console_splitter_sizes: list[int] | None = None
        # High Contrast gets no stylesheet (style.stylesheet) - nor tinted lines.
        self._console_colors = {} if style.is_high_contrast() else style.CONSOLE_COLORS

        toolbar = QHBoxLayout()
        title = QLabel(self._t("shell_output"))
        title.setObjectName("sectionHeading")
        toolbar.addWidget(title)
        toolbar.addStretch(1)
        self.console_copy_button = self._make_selection_button(
            self._t("shell_output_copy"), lambda: copy_text(self.console_copy_button, self.console.toPlainText()))
        toolbar.addWidget(self.console_copy_button)
        self.console_fullscreen_button = self._make_selection_button(
            self._t("shell_output_full"), lambda: self._on_console_fullscreen_toggled())
        self.console_fullscreen_button.setCheckable(True)
        self.console_fullscreen_button.setToolTip(self._t("console_fullscreen_toggle"))
        toolbar.addWidget(self.console_fullscreen_button)
        self.console_popout_button = self._make_selection_button(
            self._t("shell_output_popout"), lambda: self._on_console_popout_clicked())
        self.console_popout_button.setToolTip(self._t("console_popout"))
        toolbar.addWidget(self.console_popout_button)
        self.console_close_button = self._make_icon_button("Cancel", "✕", self._t("console_collapse"))
        self.console_close_button.clicked.connect(lambda _checked=False: self._on_console_collapse_toggled())
        toolbar.addWidget(self.console_close_button)

        self._console_panel = QWidget()
        self._console_container_layout = QVBoxLayout(self._console_panel)
        self._console_container_layout.setContentsMargins(10, 4, 10, 6)
        self._console_container_layout.setSpacing(4)
        self._console_container_layout.addLayout(toolbar)
        self._console_container_layout.addWidget(self.console)
        self._console_start_collapsed = start_collapsed
        return self._console_panel

    # --- run bar -----------------------------------------------------------------------

    def _build_selection_menu(self) -> QToolButton:
        """Everything that acts on the selection as a whole, reachable from
        every page."""
        button = QToolButton()
        button.setObjectName("selectionBtn")
        button.setText(self._t("shell_selection_menu"))
        button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        menu = QMenu(button)
        self.show_selected_action = menu.addAction(self._t("shell_menu_show_selected"))
        self.show_selected_action.setCheckable(True)
        self.show_selected_action.triggered.connect(lambda checked: self._show_selected_only(checked))
        # Parented and held: PySide can free a submenu made by addMenu(str).
        self._load_preset_menu = QMenu(self._t("shell_menu_load_preset"), menu)
        self._load_preset_menu.aboutToShow.connect(self._fill_load_preset_menu)
        menu.addMenu(self._load_preset_menu)
        self.save_preset_action = menu.addAction(f"{self._t('shell_menu_save_preset')}\tCtrl+S")
        self.save_preset_action.triggered.connect(lambda _checked=False: self._on_save_preset_clicked())
        catalog_menu = QMenu(self._t("shell_menu_whole_catalog"), menu)
        self._catalog_select_menu = catalog_menu
        menu.addMenu(catalog_menu)

        def select_action(text: str, mode: str):
            action = catalog_menu.addAction(text)
            action.triggered.connect(lambda _checked=False: self._apply_selection(list(self._action_checkboxes), mode))
            return action

        def select_only(risk: RiskLevel):
            return select_action(self._t("select_risk_only").format(risk=self._risk_text(risk)), risk.value)

        self.global_select_all_button = select_action(self._t("select_all"), "all")
        self.global_select_safe_button = select_only(RiskLevel.SAFE)
        self.global_select_moderate_button = select_only(RiskLevel.MODERATE)
        self.global_select_destructive_button = select_only(RiskLevel.DESTRUCTIVE)
        self.global_select_reboot_button = select_only(RiskLevel.REQUIRES_REBOOT)
        menu.addSeparator()
        self.global_select_none_button = menu.addAction(self._t("select_none"))
        self.global_select_none_button.triggered.connect(
            lambda _checked=False: self._apply_selection(list(self._action_checkboxes), "none"))
        self.global_select_none_button.setEnabled(False)
        menu.aboutToShow.connect(self._sync_show_selected_action)
        button.setMenu(menu)
        self._selection_menu = menu
        return button

    def _sync_show_selected_action(self) -> None:
        self.show_selected_action.setChecked(self._selected_only)
        # With nothing ticked any more it is still the way out of that list.
        self.show_selected_action.setEnabled(
            self._selected_only or any(cb.isChecked() for cb in self._action_checkboxes.values()))

    def _fill_load_preset_menu(self) -> None:
        menu = self._load_preset_menu
        menu.clear()
        for key in self._preset_buttons:
            action = menu.addAction(self._preset_name(key))
            action.triggered.connect(lambda _checked=False, k=key: self._on_preset_clicked(k))

    def _build_run_bar(self) -> QFrame:
        """What is selected, and the one button that starts it. During a
        batch: which action runs, how far it is, and Cancel in Run's place."""
        bar = QFrame()
        bar.setObjectName("runBar")
        row = QHBoxLayout(bar)
        row.setContentsMargins(14, 6, 14, 6)
        row.setSpacing(8)
        self.run_bar = bar
        self.live_tag = QLabel(self._t("shell_live_tag"))
        self.live_tag.setObjectName("riskBadge")
        self.live_tag.setProperty("risk", RiskLevel.DESTRUCTIVE.value)
        self.live_tag.setAccessibleName(self._t("live_mode_banner"))
        row.addWidget(self.live_tag)

        def shrinkable(button: QPushButton) -> QPushButton:
            # Its text can be a long sentence: it gives way (and its tooltip
            # says it all) before the window refuses to fit a small screen.
            button.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            button.setFlat(True)
            button.setStyleSheet("text-align: left;")
            return button

        # S2: permanent, not a status message - and in Preview mode, where
        # no review dialog follows, the way to the list of what will run.
        self.selection_summary_button = shrinkable(self._make_selection_button("", lambda: self._show_selected_only(True)))
        row.addWidget(self.selection_summary_button, 1)
        # W5: what the last batch did, until the selection changes.
        self.run_done_label = QLabel()
        self.run_done_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        row.addWidget(self.run_done_label, 1)
        self.run_summary_button = self._make_selection_button(self._t("shell_run_summary"), self._reopen_batch_summary)
        row.addWidget(self.run_summary_button)
        self.run_report_button = self._make_selection_button(self._t("shell_run_report"), self._open_last_report)
        row.addWidget(self.run_report_button)
        self.run_select_failed_button = self._make_selection_button(
            self._t("shell_run_select_failed"), self._on_select_failed_clicked)
        row.addWidget(self.run_select_failed_button)
        # Running: the action's name opens the page and group of its row.
        self.progress_label = shrinkable(self._make_selection_button("", self._reveal_running_action))
        self.progress_label.setVisible(False)
        row.addWidget(self.progress_label, 1)
        self.progress_bar = QProgressBar()
        self.progress_bar.setObjectName("batchProgress")
        self.progress_bar.setAccessibleName(self._t("a11y_batch_progress"))
        self.progress_bar.setTextVisible(True)
        self.progress_bar.setFormat("%v / %m")
        self.progress_bar.setMaximumWidth(int(260 * style.text_scale()))
        self.progress_bar.setVisible(False)
        row.addWidget(self.progress_bar)

        self.global_select_button = self._build_selection_menu()
        row.addWidget(self.global_select_button)
        self.console_collapse_button = self._make_selection_button("", lambda: self._on_console_collapse_toggled())
        row.addWidget(self.console_collapse_button)
        self.run_button = QPushButton(self._t("run_selected"))
        self.run_button.setObjectName("runButton")
        self.run_button.clicked.connect(self.run_selected_actions)
        row.addWidget(self.run_button)
        self.cancel_button = QPushButton(self._t("cancel_batch"))
        self.cancel_button.setObjectName("cancelButton")
        self.cancel_button.clicked.connect(lambda _checked=False: self._on_cancel_clicked())
        self.cancel_button.setEnabled(False)
        row.addWidget(self.cancel_button)
        return bar

    # --- the window ----------------------------------------------------------------------

    def _build_ui(self) -> None:
        self.setWindowTitle(f"{self._t('app_title')} v{APP_VERSION}")
        style.set_theme(self.settings.theme)
        self.setStyleSheet(style.stylesheet())
        central = QWidget(self)
        central.setObjectName("central")
        self.setCentralWidget(central)
        root_layout = QVBoxLayout(central)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)
        self._listed_modules = self._modules_for_view()
        self._listed_ids = {action.id for module in self._listed_modules for action in module.actions}
        self._selected_only = False
        self._page_before_search: ModuleCategory | None = None
        self._page_shown_count = 0

        root_layout.addWidget(self._build_top_bar())
        root_layout.addWidget(self._build_notices())

        body_widget = QWidget()
        body_layout = QHBoxLayout(body_widget)
        body_layout.setContentsMargins(10, 8, 10, 6)
        body_layout.setSpacing(10)
        body_layout.addWidget(self._build_navigation())
        page_layout = QVBoxLayout()
        page_layout.setSpacing(6)
        page_layout.addWidget(self._build_page_tools())
        page_layout.addWidget(self._build_catalog_pages(), 1)
        body_layout.addLayout(page_layout, 1)
        self._sysinfo_panel = self._build_sysinfo_panel()
        body_layout.addWidget(self._sysinfo_panel)

        self._main_splitter = QSplitter(Qt.Orientation.Vertical)
        self._main_splitter.addWidget(body_widget)
        self._main_splitter.addWidget(self._build_output())
        self._main_splitter.setStretchFactor(0, 3)
        self._main_splitter.setStretchFactor(1, 1)
        root_layout.addWidget(self._main_splitter, 1)
        root_layout.addWidget(self._build_run_bar())
        self._finish_build()

    def _finish_build(self) -> None:
        """What needs every zone to exist: first states, and the state of a
        batch or update still running across a rebuild (language switch)."""
        if self._console_start_collapsed:
            self._set_console_collapsed(True)
            # Measured before the window has a size - useless for opening.
            self._console_expanded_sizes = None
        self._refresh_output_button()
        self._refresh_module_groups()
        self._align_action_rows()
        self._sync_mode_switch()
        self.category_list.currentRowChanged.connect(self._on_category_changed)
        # S7: a click on any entry - the current one too - ends a search and
        # leaves the filters.
        self.category_list.itemClicked.connect(lambda _item: self._on_navigation_clicked())
        self.category_list.setCurrentRow(0)
        self._update_status_bar()
        if self._batch_active:
            # A language toggle mid-batch rebuilds the run bar and the
            # console fresh - restore the in-flight state onto the new
            # widgets, otherwise a freshly-enabled run_button lets a second
            # click stomp on the still-running batch's queue/runner. The
            # running action's output keeps arriving: it is connected to
            # self._append_console, which writes to whichever console is current.
            self.run_button.setEnabled(False)
            self.cancel_button.setEnabled(True)
            self.mode_switch.setEnabled(False)
            self.restart_admin_button.setEnabled(False)
            self.progress_bar.setMaximum(self._queue_total)
            self.progress_bar.setValue(self._queue_total - len(self._queue))
            self.progress_bar.setVisible(True)
            if self._current_action_id:
                self._refresh_progress_label()
        if self._pending_update_info is not None:
            if self._update_in_progress:
                self.update_banner_label.setText(self._t(_UPDATE_PHASE_KEYS.get(self._update_phase, "update_downloading")))
                self.update_button.setEnabled(False)
                self.update_dismiss_button.setEnabled(False)
                # The rebuilt bar starts hidden - the download/stage/launch
                # still running would otherwise look finished.
                done, total = self._update_progress
                self.progress_bar.setFormat("%p%")
                self.progress_bar.setAccessibleName(self.update_banner_label.text())
                self.progress_bar.setMaximum(total)
                self.progress_bar.setValue(done)
                self.progress_bar.setVisible(True)
            else:
                self.update_banner_label.setText(
                    self._t("update_available_banner").format(version=self._pending_update_info.version)
                )
            self.update_banner.setVisible(True)
        self._sync_run_bar()
        self._arrange_notices()
