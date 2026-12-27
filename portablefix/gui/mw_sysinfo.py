"""System-info panel, polling, speed test and diagnostics export."""

from PySide6.QtCore import QTimer, QUrl, Qt
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)
from pathlib import Path
import socket

from . import confirm_dialog
from .. import diagnostics, sysinfo
from ..version import APP_VERSION
from .mw_common import _WatchedLabel


class SysinfoMixin:
    """System-info panel, polling, speed test and diagnostics export.

    Methods moved verbatim out of MainWindow, which inherits them."""

    def _build_sysinfo_panel(self) -> QWidget:
        """"This PC": live readings and the tools that go with them, opened
        from the top bar. Closed it takes no width (S9) and polls nothing."""
        panel = QFrame()
        panel.setObjectName("actionCard")
        panel.setMinimumWidth(280)
        panel.setMaximumWidth(360)
        panel_layout = QVBoxLayout(panel)
        panel_layout.setContentsMargins(14, 10, 14, 10)
        panel_layout.setSpacing(4)
        header = QHBoxLayout()
        header.setSpacing(6)
        title = QLabel(self._t("shell_this_pc"))
        title.setObjectName("cardHeading")
        header.addWidget(title)
        header.addStretch(1)
        close_button = self._make_icon_button("Cancel", "✕", self._t("sysinfo_collapse"))
        close_button.clicked.connect(lambda _checked=False: self.sysinfo_toggle_button.setChecked(False))
        header.addWidget(close_button)
        panel_layout.addLayout(header)
        # The rows scroll inside the panel so its width is the one set here,
        # not the longest GPU name or button caption.
        body_scroll = QScrollArea()
        body_scroll.setAccessibleName(title.text())
        body_scroll.setWidgetResizable(True)
        body_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        body = QWidget()
        layout = QVBoxLayout(body)
        layout.setContentsMargins(0, 0, 8, 0)  # the values stay clear of the scroll bar
        layout.setSpacing(4)
        body_scroll.setWidget(body)
        panel_layout.addWidget(body_scroll, 1)

        def apply_open(is_open: bool, remember: bool = True) -> None:
            if remember:
                # The technician's own choice; a default by window width is not one.
                self.settings.sysinfo_collapsed = not is_open
            panel.setVisible(is_open)
            tip = self._t("sysinfo_collapse" if is_open else "sysinfo_expand")
            self.sysinfo_toggle_button.setToolTip(tip)
            self.sysinfo_toggle_button.setAccessibleName(f"{self._t('shell_this_pc')}: {tip}")
            # A closed panel shows no values, so it polls nothing (G12).
            self._apply_polling_state()

        self._apply_sysinfo_open = apply_open
        self.sysinfo_toggle_button.toggled.connect(apply_open)
        self._set_sysinfo_open(not self.settings.sysinfo_collapsed)

        self._sysinfo_labels: dict[str, QLabel] = {}

        # A row shows once it has a value: no wall of "Loading..." or "N/A".
        waiting = QLabel(self._t("sysinfo_loading"))
        waiting.setObjectName("selectionScope")
        layout.addWidget(waiting)
        no_value = ("", self._t("sysinfo_loading"), self._t("sysinfo_na"))
        self._sysinfo_meters: dict[str, QProgressBar] = {}
        groups: list[tuple[QLabel, list[tuple[QWidget, QLabel]]]] = []  # heading, its (row, value)s

        def show_rows_with_a_value() -> None:
            anything = False
            for heading, rows in groups:
                shown = [value.text() not in no_value for _, value in rows]
                for (row, _), visible in zip(rows, shown):
                    row.setVisible(visible)
                heading.setVisible(any(shown))
                anything = anything or any(shown)
            waiting.setVisible(not anything)

        def add_row(key: str, label_key: str, tooltip: str | None = None, name: bool = False, meter: bool = False) -> None:
            value = _WatchedLabel(self._t("sysinfo_loading"))
            # These labels show text sourced from hardware/OS reports (GPU
            # name, VPN adapter name, disk health string, ...) - an
            # unprivileged local process can name a device or VPN profile
            # almost anything, so force plain text rather than letting Qt's
            # auto-detection ever render it as rich text.
            value.setTextFormat(Qt.TextFormat.PlainText)
            value.setWordWrap(True)
            self._sysinfo_labels[key] = value
            holder = QWidget()
            column = QVBoxLayout(holder)
            column.setContentsMargins(0, 0, 0, 0)
            column.setSpacing(3)
            if name:
                # The heading above already says whose name it is.
                column.addWidget(value)
            else:
                caption = QLabel(self._t(label_key))
                caption.setObjectName("selectionScope")
                if tooltip:
                    caption.setToolTip(tooltip)
                    value.setToolTip(tooltip)
                # Top-aligned: the disk row has one line per drive.
                value.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop)
                row = QHBoxLayout()
                row.setSpacing(6)
                row.addWidget(caption, 0, Qt.AlignmentFlag.AlignTop)
                row.addWidget(value, 1)
                column.addLayout(row)
            if meter:
                bar = QProgressBar()
                bar.setObjectName("meter")
                bar.setTextVisible(False)
                bar.setAccessibleName(self._t(label_key))
                column.addWidget(bar)
                self._sysinfo_meters[key] = bar
            groups[-1][1].append((holder, value))
            layout.addWidget(holder)

        def add_group(label_key: str) -> None:
            # "Load" and "Clock" exist for the CPU and the GPU - a heading
            # says which, instead of repeating the word in every caption.
            heading = QLabel(self._t(label_key))
            heading.setObjectName("sysinfoGroup")
            groups.append((heading, []))
            layout.addWidget(heading)

        add_group("sysinfo_group_system")
        add_row("os", "sysinfo_os")
        add_row("uptime", "sysinfo_uptime")
        add_row("ram", "sysinfo_ram", meter=True)
        add_row("ram_speed", "sysinfo_ram_speed")
        add_row("battery", "sysinfo_battery")
        add_group("sysinfo_cpu")
        add_row("cpu_name", "sysinfo_cpu", name=True)
        add_row("cpu_load", "sysinfo_cpu_load", meter=True)
        add_row("cpu_clock", "sysinfo_cpu_clock", tooltip=self._t("sysinfo_cpu_clock_hint"))
        add_group("sysinfo_gpu")
        add_row("gpu_name", "sysinfo_gpu", name=True)
        add_row("gpu_load", "sysinfo_gpu_load", meter=True)
        add_row("gpu_temp", "sysinfo_gpu_temp")
        add_row("gpu_clock", "sysinfo_gpu_clock")
        add_row("gpu_vram", "sysinfo_gpu_vram")
        add_group("sysinfo_group_storage")
        add_row("disk_health", "sysinfo_disk_health")
        add_group("sysinfo_network")
        add_row("ip", "sysinfo_ip")
        add_row("ping", "sysinfo_ping")
        add_row("vpn", "sysinfo_vpn")
        for value in self._sysinfo_labels.values():
            value.changed = show_rows_with_a_value
        show_rows_with_a_value()

        # Shown only in quiet mode: the explicit replacements for what the
        # background timers and the start-up update check would do.
        self.quiet_mode_hint_label = QLabel(self._t("quiet_mode_manual_hint"))
        self.quiet_mode_hint_label.setObjectName("selectionScope")
        self.quiet_mode_hint_label.setWordWrap(True)
        layout.addWidget(self.quiet_mode_hint_label)
        self.check_network_button = self._make_selection_button(
            self._t("quiet_mode_check_network_button"), self._on_check_network_clicked
        )
        self.check_network_button.setObjectName("panelBtn")
        self.check_network_button.setToolTip(self._t("quiet_mode_manual_tooltip"))
        layout.addWidget(self.check_network_button)
        self.check_updates_button = self._make_selection_button(
            self._t("quiet_mode_check_updates_button"), self._on_check_updates_clicked
        )
        self.check_updates_button.setObjectName("panelBtn")
        self.check_updates_button.setToolTip(self._t("quiet_mode_manual_tooltip"))
        layout.addWidget(self.check_updates_button)

        self.speed_test_button = self._make_selection_button(
            self._t("sysinfo_speed_test_button"), self._on_speed_test_clicked
        )
        self.speed_test_button.setObjectName("panelBtn")
        self.speed_test_button.setToolTip(self._t("quiet_mode_manual_tooltip"))
        layout.addWidget(self.speed_test_button)
        self.speed_test_result_label = QLabel("")
        self.speed_test_result_label.setWordWrap(True)
        layout.addWidget(self.speed_test_result_label)

        # Export diagnostics and "Report a problem" are support, not readings
        # of this PC: they are in the settings (gear), Help.
        layout.addStretch(1)
        self._apply_quiet_mode_ui()
        return panel

    def _set_sysinfo_open(self, is_open: bool) -> None:
        """Opens or closes "This PC" without recording it as the technician's
        choice (the first build, a rebuild, the default for a narrow window)."""
        self.sysinfo_toggle_button.blockSignals(True)
        self.sysinfo_toggle_button.setChecked(is_open)
        self.sysinfo_toggle_button.blockSignals(False)
        self._apply_sysinfo_open(is_open, remember=False)

    def _apply_quiet_mode_ui(self) -> None:
        quiet = self.settings.quiet_mode
        self.quiet_mode_hint_label.setVisible(quiet)
        self.check_network_button.setVisible(quiet)
        self.check_updates_button.setVisible(quiet)
        for key in ("ping", "vpn"):
            label = self._sysinfo_labels[key]
            if quiet:
                label.setText(self._t("quiet_mode_value"))
            elif label.text() == self._t("quiet_mode_value"):
                # The next tick fills it in; until then don't claim "off".
                label.setText(self._t("sysinfo_loading"))
        if self._quiet_status_label is None:
            self._quiet_status_label = QLabel()
            self._quiet_status_label.setObjectName("selectionScope")
            self.statusBar().addPermanentWidget(self._quiet_status_label)
        self._quiet_status_label.setText(self._t("quiet_mode_status_on" if quiet else "quiet_mode_status_off"))
        self._quiet_status_label.setToolTip(self._t("quiet_mode_status_tooltip"))

    def _on_quiet_mode_toggled(self, checked: bool) -> None:
        if checked == self.settings.quiet_mode:
            return
        self.settings.quiet_mode = checked
        self._persist_settings()
        self._apply_quiet_mode_ui()
        self._apply_polling_state()
        if self._winget_on_quiet_mode_changed is not None:
            self._winget_on_quiet_mode_changed()
        if not checked and self._startup_update_check_skipped:
            self._start_update_check()

    def _on_check_network_clicked(self) -> None:
        # One ping and one VPN check on an explicit click; the busy flags
        # keep a double click from stacking runners.
        self._on_ping_tick()
        self._on_vpn_tick()

    def _on_check_updates_clicked(self) -> None:
        self._start_update_check(manual=True)

    def _apply_polling_state(self) -> None:
        """Starts or stops each sysinfo timer to match the window and quiet
        mode: nothing polls while minimized or folded (nobody sees the values, and the
        sensor and VPN checks spawn processes), and the network ones (ping,
        VPN) never run on their own in quiet mode. The winget auto-check
        timer follows the same rules."""
        if self._closed:
            return
        visible = not self._window_minimized and self.sysinfo_toggle_button.isChecked()
        network = visible and not self.settings.quiet_mode
        for timer, tick, active in (
            (self._sysinfo_timer, self._on_sysinfo_tick, visible),
            (self._hw_sensor_timer, self._on_hw_sensor_tick, visible),
            (self._ping_timer, self._on_ping_tick, network),
            (self._vpn_timer, self._on_vpn_tick, network),
        ):
            if timer is None:
                continue
            if active and not timer.isActive():
                timer.start()
                # Fresh values right away instead of one interval late.
                tick()
            elif not active and timer.isActive():
                timer.stop()
        # The winget auto-check follows the same two rules; its timer lives
        # in the panel, so the panel re-applies it.
        if self._winget_apply_auto_check is not None:
            self._winget_apply_auto_check()

    def _on_export_diagnostics_clicked(self) -> None:
        members = [name for name, _ in diagnostics.collect_members(self.state_dir, self.run_id)]
        listing = "\n".join(f"- {name}" for name in members) or self._t("export_diagnostics_confirm_empty")
        if not confirm_dialog.ask(
            self, self._t("export_diagnostics_button"), self._t("export_diagnostics_confirm").format(members=listing),
            self._t("export_diagnostics_button"), language=self.settings.language,
        ):
            return
        default_name = f"PortableFix-diagnostics-{self.run_id}.zip"
        dest, _ = QFileDialog.getSaveFileName(
            self, self._t("export_diagnostics_button"), default_name, "Zip (*.zip)"
        )
        if not dest:
            return
        try:
            diagnostics.export_diagnostics_zip(self.state_dir, Path(dest), run_id=self.run_id)
        except OSError as exc:
            self._show_error(
                self, self._t("export_diagnostics_button"), self._t("export_diagnostics_failed"), exc
            )
            return
        # Nothing opens a GitHub issue from here: the user does that with
        # the Report a Bug button, on purpose (the tracker is public).
        if confirm_dialog.ask(
            self, self._t("export_diagnostics_button"), self._t("export_diagnostics_saved").format(path=dest),
            self._t("open_report_folder"), cancel_text=self._t("dialog_close"), language=self.settings.language,
        ):
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(dest).parent)))

    def _on_report_bug_clicked(self) -> None:
        QDesktopServices.openUrl(QUrl(diagnostics.build_bug_report_url(APP_VERSION)))

    def _start_sysinfo_polling(self) -> None:
        self._static_info_runner = sysinfo.StaticInfoRunner(parent=self)
        self._static_info_runner.static_info_ready.connect(self._on_static_info_ready)
        self._static_info_runner.start()

        # Only created and given their interval here; _apply_polling_state
        # below starts the ones the current mode allows (quiet mode leaves
        # ping and VPN stopped) and fires each started one once.
        self._sysinfo_timer = QTimer(self)
        self._sysinfo_timer.timeout.connect(self._on_sysinfo_tick)
        self._sysinfo_timer.setInterval(2000)

        self._hw_sensor_timer = QTimer(self)
        self._hw_sensor_timer.timeout.connect(self._on_hw_sensor_tick)
        self._hw_sensor_timer.setInterval(2500)

        self._ping_timer = QTimer(self)
        self._ping_timer.timeout.connect(self._on_ping_tick)
        self._ping_timer.setInterval(4000)

        # VPN state doesn't change on a 4s cadence like ping does, and unlike
        # ping.exe, checking it spawns a full powershell.exe - a much longer
        # interval avoids needless CPU/battery cost from a process spawn
        # every few seconds for the whole session.
        self._vpn_timer = QTimer(self)
        self._vpn_timer.timeout.connect(self._on_vpn_tick)
        self._vpn_timer.setInterval(60_000)
        self._apply_polling_state()

    def _on_static_info_ready(self, info: sysinfo.StaticInfo) -> None:
        if self._closed:
            return
        self._sysinfo_labels["os"].setText(info.os_name)
        self._sysinfo_labels["cpu_name"].setText(f"{info.cpu_name} ({self._tn('sysinfo_cores', info.cpu_cores, 'core')})")
        self._sysinfo_labels["ram_speed"].setText(
            f"{info.ram_speed_mhz} MHz" if info.ram_speed_mhz else self._t("sysinfo_na")
        )
        self._sysinfo_labels["disk_health"].setText(info.disk_health_summary or self._t("sysinfo_na"))
        self._sysinfo_labels["ip"].setText(info.local_ip)
        # The Overview's header: three facts; the rest is behind "This PC".
        self._pc_facts = " · ".join((socket.gethostname(), info.os_name, f"{sysinfo.get_ram_usage_gb()[1]} GB RAM"))
        self._refresh_page_header()

    @staticmethod
    def _format_uptime(seconds: float) -> str:
        total_minutes = int(seconds // 60)
        days, rem_minutes = divmod(total_minutes, 24 * 60)
        hours, minutes = divmod(rem_minutes, 60)
        if days > 0:
            return f"{days}d {hours}h {minutes}m"
        return f"{hours}h {minutes}m"

    def _on_sysinfo_tick(self) -> None:
        if self._closed:
            return
        cpu_load = self._cpu_load_sampler.sample()
        self._sysinfo_labels["cpu_load"].setText(f"{cpu_load:.0f}%" if cpu_load is not None else self._t("sysinfo_na"))
        self._sysinfo_meters["cpu_load"].setValue(round(cpu_load or 0))
        used_gb, total_gb = sysinfo.get_ram_usage_gb()
        self._sysinfo_labels["ram"].setText(f"{used_gb} / {total_gb} GB")
        self._sysinfo_meters["ram"].setValue(round(100 * used_gb / total_gb) if total_gb else 0)
        self._sysinfo_labels["uptime"].setText(self._format_uptime(sysinfo.get_uptime_seconds()))
        battery = sysinfo.get_battery_percent()
        self._sysinfo_labels["battery"].setText(f"{battery}%" if battery is not None else self._t("sysinfo_na"))

    def _on_hw_sensor_tick(self) -> None:
        if self._closed or self._hw_sensor_busy:
            return
        self._hw_sensor_busy = True
        self._hw_sensor_runner = sysinfo.HardwareSensorRunner(self.assets_dir, parent=self)
        self._hw_sensor_runner.sensors_ready.connect(self._on_hw_sensors_ready)
        self._hw_sensor_runner.start()

    def _on_hw_sensors_ready(self, hw: dict) -> None:
        self._hw_sensor_busy = False
        if self._closed:
            return
        self._sysinfo_labels["cpu_clock"].setText(
            f"{hw['cpu_clock_mhz']:.0f} MHz" if hw["cpu_clock_mhz"] is not None else self._t("sysinfo_na")
        )
        self._sysinfo_labels["gpu_name"].setText(hw["gpu_name"] or self._t("sysinfo_na"))
        self._sysinfo_labels["gpu_load"].setText(
            f"{hw['gpu_load_percent']:.0f}%" if hw["gpu_load_percent"] is not None else self._t("sysinfo_na")
        )
        self._sysinfo_meters["gpu_load"].setValue(round(hw["gpu_load_percent"] or 0))
        self._sysinfo_labels["gpu_temp"].setText(
            f"{hw['gpu_temp_c']:.0f}°C" if hw["gpu_temp_c"] is not None else self._t("sysinfo_na")
        )
        self._sysinfo_labels["gpu_clock"].setText(
            f"{hw['gpu_clock_mhz']:.0f} MHz" if hw["gpu_clock_mhz"] is not None else self._t("sysinfo_na")
        )
        if hw["gpu_vram_used_gb"] is not None and hw["gpu_vram_total_gb"] is not None:
            self._sysinfo_labels["gpu_vram"].setText(f"{hw['gpu_vram_used_gb']} / {hw['gpu_vram_total_gb']} GB")
        else:
            self._sysinfo_labels["gpu_vram"].setText(self._t("sysinfo_na"))

    def _on_ping_tick(self) -> None:
        if self._closed or self._ping_busy:
            return
        self._ping_busy = True
        self._ping_runner = sysinfo.PingRunner(parent=self)
        self._ping_runner.ping_ready.connect(self._on_ping_ready)
        self._ping_runner.start()

    def _on_ping_ready(self, latency_ms: float | None) -> None:
        self._ping_busy = False
        if self._closed:
            return
        self._sysinfo_labels["ping"].setText(f"{latency_ms:.0f} ms" if latency_ms is not None else self._t("sysinfo_na"))

    def _on_vpn_tick(self) -> None:
        if self._closed or self._vpn_busy:
            return
        self._vpn_busy = True
        self._vpn_runner = sysinfo.VpnStatusRunner(parent=self)
        self._vpn_runner.vpn_status_ready.connect(self._on_vpn_status_ready)
        self._vpn_runner.start()

    def _on_vpn_status_ready(self, name: str | None) -> None:
        self._vpn_busy = False
        if self._closed:
            return
        if name is None:
            text = self._t("sysinfo_na")
        elif name == "":
            text = self._t("sysinfo_vpn_off")
        else:
            text = self._t("sysinfo_vpn_connected").format(name=name)
        self._sysinfo_labels["vpn"].setText(text)

    def _on_speed_test_clicked(self) -> None:
        if self._speed_test_busy:
            return
        self._speed_test_busy = True
        self.speed_test_button.setEnabled(False)
        self._speed_test_stage_values = {"download": None, "upload": None, "ping": None}
        self._speed_test_stage_done: set[str] = set()
        self._render_speed_test_result()
        self._speed_test_runner = sysinfo.SpeedTestRunner(parent=self)
        self._speed_test_runner.stage_ready.connect(self._on_speed_test_stage_ready)
        self._speed_test_runner.all_finished.connect(self._on_speed_test_all_finished)
        self._speed_test_runner.start()

    def _on_speed_test_stage_ready(self, stage: str, value: object) -> None:
        if self._closed:
            return
        self._speed_test_stage_values[stage] = value
        self._speed_test_stage_done.add(stage)
        self._render_speed_test_result()

    def _render_speed_test_result(self) -> None:
        stage_labels = {
            "download": self._t("sysinfo_speed_download"),
            "upload": self._t("sysinfo_speed_upload"),
            "ping": self._t("sysinfo_ping"),
        }
        lines = []
        for stage in ("download", "upload", "ping"):
            value = self._speed_test_stage_values.get(stage)
            if stage not in self._speed_test_stage_done:
                text = self._t("sysinfo_speed_testing")
            elif value is None:
                text = self._t("sysinfo_na")
            elif stage == "ping":
                text = f"{value:.0f} ms"
            else:
                text = f"{value:.1f} Mbit/s"
            lines.append(f"{stage_labels[stage]}: {text}")
        self.speed_test_result_label.setText("\n".join(lines))

    def _on_speed_test_all_finished(self) -> None:
        self._speed_test_busy = False
        if self._closed:
            return
        self.speed_test_button.setEnabled(True)
