"""One review screen before a real batch (research G12).

Replaces the per-action "are you sure?" boxes, which a technician running
an 8-action preset learned to click through unread. Everything that used to
be spread over those boxes - and what only the report said afterwards (no
undo, needs a restart, restore point or not) - is on one screen, together
with the pre-flight blockers/warnings, and one confirmation covers the batch.
"""

from dataclasses import dataclass, field

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from .. import i18n, preflight
from .confirm_dialog import BLOCKER, INFO, LARGE, WARNING, DialogShell
from ..models import ActionDef, ModuleDef, RiskLevel

# Most dangerous first - what the technician must read is at the top.
_RISK_ORDER = {
    RiskLevel.DESTRUCTIVE: 0,
    RiskLevel.REQUIRES_REBOOT: 1,
    RiskLevel.MODERATE: 2,
    RiskLevel.SAFE: 3,
}


@dataclass(frozen=True)
class ReviewItem:
    module_id: str
    action_id: str
    label: str
    risk: RiskLevel
    # The exact text shown for this action and, on confirm/decline, quoted
    # in its audit entry. Empty for SAFE actions (nothing to confirm).
    warning_text: str
    irreversible: bool
    needs_reboot: bool
    restore_point: bool

    @property
    def subject(self) -> str:
        return f"{self.module_id}/{self.action_id}"


@dataclass(frozen=True)
class BatchReview:
    items: tuple[ReviewItem, ...]
    preflight: preflight.PreflightResult
    language: str
    # Size of the live SOFTWARE + SYSTEM hives (hive_backup.estimate_bytes),
    # None when unknown - shown next to the hive backup offer.
    hive_backup_bytes: int | None = None
    # Batch-level facts in the review's language that are not about a single
    # action: a restart that ends the batch, the actions waiting for it, a
    # batch continued after a restart (research G03).
    notes: tuple[str, ...] = ()
    # Seconds the batch took on earlier runs of the same actions on this PC
    # (history.typical_durations); 0 = no history, nothing is shown.
    estimate_seconds: float = 0.0
    # Facts shown as notices that are nothing to decide on and never open
    # the dialog by themselves: whose profile user settings go to (D2).
    info: tuple[str, ...] = ()

    @property
    def restore_point_planned(self) -> bool:
        return any(item.restore_point for item in self.items)

    @property
    def offers_hive_backup(self) -> bool:
        # Only a DESTRUCTIVE batch is worth ~200+ MB and a minute of
        # `reg save` (research G24) - everything else has its restore point.
        return any(item.risk == RiskLevel.DESTRUCTIVE for item in self.items)

    @property
    def needs_confirmation(self) -> bool:
        # A batch of SAFE actions on a PC with nothing to report starts
        # directly (a restore point alone is nothing to decide) - a dialog
        # with no decision in it is what trains people to click without
        # reading.
        # A note is always something to decide on (a batch that stops for a
        # restart, or one continued after it - never started unasked).
        return bool(self.preflight.issues) or any(item.warning_text for item in self.items) or bool(self.notes)


@dataclass
class ReviewDecision:
    confirmed: bool
    # Actions that will not run: every risky one on cancel, an unticked
    # DESTRUCTIVE one on confirm.
    declined: list[ReviewItem] = field(default_factory=list)
    accepted: list[ReviewItem] = field(default_factory=list)
    overrode_blockers: bool = False
    # The technician asked for the full registry hive backup before the
    # first DESTRUCTIVE action (never on by default).
    hive_backup: bool = False


def warning_text_for(action: ActionDef, language: str) -> str:
    if action.risk == RiskLevel.SAFE:
        return ""
    if action.risk == RiskLevel.DESTRUCTIVE:
        # A few DESTRUCTIVE actions do have an undo - never claim
        # "cannot be undone" for them.
        key = "review_note_destructive_undo" if action.has_undo else "review_note_destructive"
    else:
        key = "review_note_risky"
    text = f"[{i18n.risk_text(action.risk.value, language, glyph=False)}] {action.label(language)}\n\n{i18n.translate(key, language)}"
    if action.risk == RiskLevel.REQUIRES_REBOOT:
        text += " " + i18n.translate("review_note_reboot", language)
    if not action.has_undo and action.risk != RiskLevel.DESTRUCTIVE:
        text += " " + i18n.translate("review_note_no_undo", language)
    return text


def build_review(
    items: list[tuple[ModuleDef, ActionDef]], result: preflight.PreflightResult, language: str,
    hive_backup_bytes: int | None = None, notes: tuple[str, ...] = (), estimate_seconds: float = 0.0,
    info: tuple[str, ...] = (),
) -> BatchReview:
    review_items = []
    for module, action in items:
        review_items.append(ReviewItem(
            module_id=module.module_id,
            action_id=action.id,
            label=action.label(language),
            risk=action.risk,
            warning_text=warning_text_for(action, language),
            irreversible=action.risk != RiskLevel.SAFE and not action.has_undo,
            needs_reboot=action.risk == RiskLevel.REQUIRES_REBOOT,
            restore_point=preflight.needs_restore_point(module, action),
        ))
    # Stable sort: within a tier the batch's own order is kept.
    review_items.sort(key=lambda item: _RISK_ORDER.get(item.risk, 9))
    return BatchReview(tuple(review_items), result, language, hive_backup_bytes, tuple(notes), estimate_seconds, tuple(info))


def live_run_lines(review: BatchReview) -> list[str]:
    """What a live run of the same batch would stop and ask about - for the
    summary of a preview. Empty when it would start without the dialog."""
    if not review.needs_confirmation:
        return []

    def t(key: str) -> str:
        return i18n.translate(key, review.language)

    lines = [f"{t('review_blocker')}: {issue.text(review.language)}" for issue in review.preflight.blockers]
    lines += [f"{t('review_warning')}: {issue.text(review.language)}" for issue in review.preflight.warnings]
    lines.append(t("review_restore_point_yes" if review.restore_point_planned else "review_restore_point_no"))
    for key, labels in (
        ("review_irreversible_list", [item.label for item in review.items if item.irreversible]),
        ("review_reboot_list", [item.label for item in review.items if item.needs_reboot]),
    ):
        if labels:
            lines.append(t(key).format(actions=", ".join(labels)))
    return lines


class _Rows(QScrollArea):
    """Asks for the height of its rows (a plain scroll area asks for a fixed
    small one), so the dialog opens as tall as the batch needs, up to the
    screen."""

    def sizeHint(self) -> QSize:
        inner = self.widget().sizeHint()
        return QSize(inner.width(), inner.height() + 2 * self.frameWidth())


def row_note(item: ReviewItem, language: str) -> str:
    """The part of `warning_text` after "[risk] label": the row shows the
    risk as a badge and the label as its title, so the same words are on
    screen once, in the logged order. Any other shape is shown whole."""
    head = f"[{i18n.risk_text(item.risk.value, language, glyph=False)}] {item.label}\n\n"
    return item.warning_text[len(head):] if item.warning_text.startswith(head) else item.warning_text


class BatchReviewDialog(DialogShell):
    """Drive it in tests through the public widgets: tick
    destructive_checkboxes / override_checkbox, then confirm_button.click()
    or reject(); decision() reads the outcome without exec()."""

    def __init__(self, review: BatchReview, parent=None):
        # Only a live batch is reviewed: the strip says so even when the
        # dialog covers the main window.
        super().__init__(
            i18n.translate("review_title", review.language), language=review.language, width=LARGE, live=True,
            parent=parent,
        )
        self.review = review
        self._t = lambda key: i18n.translate(key, review.language)
        self.destructive_checkboxes: dict[str, QCheckBox] = {}
        self.override_checkbox: QCheckBox | None = None
        self.hive_backup_checkbox: QCheckBox | None = None
        # action id -> (risk badge, title, note or None): what the audit
        # log quotes as shown.
        self.row_labels: dict[str, tuple[QLabel, QLabel, QLabel | None]] = {}
        layout = self.body

        header = QLabel(self._t("review_header").format(count=len(review.items)))
        header.setObjectName("summaryHeader")
        layout.addWidget(header)
        # Same threshold as the progress bar's ETA: under half a minute is
        # not worth a line. Actions without history add nothing, so it can
        # only be low - hence "at least".
        self.estimate_label: QLabel | None = None
        if review.estimate_seconds >= 30:
            minutes = max(1, round(review.estimate_seconds / 60))
            self.estimate_label = self._label(self._t("review_estimate").format(minutes=minutes), "dialogFacts")
        # Texts set by _update_confirm_state: unticking the only DESTRUCTIVE
        # action that needed a restore point means none will be made.
        self.restore_point_label = self._label("", "dialogFacts")
        self.facts_label = self._label("", "dialogFacts")

        result = review.preflight
        notices = [(BLOCKER, f"{self._t('review_blocker')}: {issue.text(review.language)}") for issue in result.blockers]
        notices += [(WARNING, f"{self._t('review_warning')}: {issue.text(review.language)}") for issue in result.warnings]
        notices += [(INFO, text) for text in review.info]
        for kind, text in notices:
            self._label(text, "dialogNotice").setProperty("kind", kind)
        self.note_labels = [self._label(note, "dialogNotice") for note in review.notes]
        for label in self.note_labels:
            label.setProperty("kind", INFO)
        self.setAccessibleDescription(" ".join([header.text()] + [text for _, text in notices]))

        rows = QWidget()
        rows_layout = QVBoxLayout(rows)
        rows_layout.setContentsMargins(0, 0, 4, 0)
        rows_layout.setSpacing(6)
        tier = None
        for item in review.items:
            if item.risk != tier:
                # Items are sorted most dangerous first (build_review).
                tier = item.risk
                count = sum(1 for other in review.items if other.risk == tier)
                heading = QLabel(f"{i18n.risk_text(tier.value, review.language, glyph=False)} ({count})")
                heading.setObjectName("sectionHeading")
                rows_layout.addWidget(heading)
            rows_layout.addWidget(self._build_row(item))
        rows_layout.addStretch(1)
        # The rows give way first when the screen is short; the header and
        # the notices stay in view. No fixed height (rule R1).
        scroll = _Rows()
        scroll.setWidgetResizable(True)
        scroll.setWidget(rows)
        # WP-E: a Narrator user tabbing through must hear what is being
        # confirmed, not only the ticks and the two buttons.
        scroll.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        scroll.setAccessibleName(self._t("review_items_a11y").format(count=len(review.items)))
        scroll.setAccessibleDescription("; ".join(
            f"{i18n.risk_text(item.risk.value, review.language)}: {item.label}" for item in review.items
        ))
        self.items_view = scroll
        layout.addWidget(scroll, 1)

        if review.offers_hive_backup:
            # Unticked by default: it costs disk space and time, and the
            # restore point is the first safety net.
            if review.hive_backup_bytes:
                size_mb = max(1, round(review.hive_backup_bytes / 1024**2))
                text = self._t("review_hive_backup_size").format(size=size_mb)
            else:
                text = self._t("review_hive_backup")
            self.hive_backup_checkbox = QCheckBox(text)
            self.hive_backup_checkbox.setToolTip(self._t("review_hive_backup_tooltip"))
            self.hive_backup_checkbox.setAccessibleDescription(self._t("review_hive_backup_tooltip"))
            layout.addWidget(self.hive_backup_checkbox)
            # It is a decision: what it buys is on screen, not in a tooltip.
            self._label(self._t("review_hive_backup_tooltip"), "dialogFacts")

        if result.blockers and not result.hard_blocked:
            # An override is possible (research G11) but never by default,
            # and main_window logs it.
            self.override_checkbox = QCheckBox(self._t("review_override_blockers"))
            self.override_checkbox.toggled.connect(self._update_confirm_state)
            layout.addWidget(self.override_checkbox)

        # Enter must not confirm a batch by accident - Cancel is the default.
        # Only a focused Confirm takes Enter (autoDefault, G2-7).
        self.add_buttons(self._t("review_confirm"), danger=True)
        self._update_confirm_state()

    def _label(self, text: str, name: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName(name)
        # May name the client's account.
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setWordWrap(True)
        self.body.addWidget(label)
        return label

    def _build_row(self, item: ReviewItem) -> QWidget:
        language = self.review.language
        row = QWidget()
        row_layout = QVBoxLayout(row)
        row_layout.setContentsMargins(0, 0, 0, 0)
        row_layout.setSpacing(2)
        top = QHBoxLayout()
        badge = QLabel(i18n.risk_text(item.risk.value, language))
        badge.setObjectName("riskBadge")
        badge.setToolTip(item.risk.value)
        badge.setProperty("risk", item.risk.value)
        top.addWidget(badge)
        title = QLabel(item.label)
        title.setWordWrap(True)
        top.addWidget(title, 1)
        # Each fact next to the action it belongs to.
        for shown, key, kind in (
            (item.needs_reboot, "review_marker_restart", "REQUIRES_REBOOT"),
            (item.irreversible, "review_marker_no_undo", "NOUNDO"),
        ):
            if shown:
                marker = QLabel(self._t(key))
                marker.setObjectName("riskBadge")
                marker.setProperty("risk", kind)
                top.addWidget(marker)
        row_layout.addLayout(top)
        note = None
        if item.warning_text:
            # With the badge and the title: the exact text the audit log
            # will quote for this action (tests/test_gui_batch_review.py).
            note = QLabel(row_note(item, language))
            note.setObjectName("actionDetailDescription")
            note.setWordWrap(True)
            note.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            row_layout.addWidget(note)
        self.row_labels[item.action_id] = (badge, title, note)
        if item.risk == RiskLevel.DESTRUCTIVE:
            # Per action, unticked by default: one batch-wide "OK" must not
            # be enough for something PortableFix cannot undo.
            tick_text = self._t("review_destructive_tick" if item.irreversible else "review_destructive_undo_tick")
            checkbox = QCheckBox(tick_text)
            checkbox.setAccessibleName(f"{tick_text} - {item.label}")
            checkbox.toggled.connect(self._update_confirm_state)
            self.destructive_checkboxes[item.action_id] = checkbox
            row_layout.addWidget(checkbox)
        return row

    def _unticked(self, item: ReviewItem) -> bool:
        checkbox = self.destructive_checkboxes.get(item.action_id)
        return checkbox is not None and not checkbox.isChecked()

    def _update_confirm_state(self, *_args) -> None:
        running = [item for item in self.review.items if not self._unticked(item)]
        planned = any(item.restore_point for item in running)
        if self.hive_backup_checkbox is not None:
            # Offered while at least one DESTRUCTIVE action is still ticked.
            self.hive_backup_checkbox.setEnabled(any(item.risk == RiskLevel.DESTRUCTIVE for item in running))
        self.restore_point_label.setText(
            self._t("review_restore_point_yes" if planned else "review_restore_point_no")
        )
        # Counts of what will run; the names are on the rows.
        self.facts_label.setText("  |  ".join(
            self._t(key).format(actions=sum(1 for item in running if flag(item)))
            for key, flag in (
                ("review_irreversible_list", lambda item: item.irreversible),
                ("review_reboot_list", lambda item: item.needs_reboot),
            )
        ))
        self.confirm_button.setText(
            self._t("review_confirm_count").format(run=len(running), total=len(self.review.items))
        )
        result = self.review.preflight
        reason = ""
        if result.hard_blocked:
            reason = self._t("review_reason_hard_blocked")
        elif result.blockers and not (self.override_checkbox is not None and self.override_checkbox.isChecked()):
            reason = self._t("review_reason_override")
        # Something must be left to run: a batch whose only real work is
        # unticked DESTRUCTIVE actions would "confirm" into doing nothing.
        elif (
            self.destructive_checkboxes and len(self.destructive_checkboxes) == len(self.review.items)
            and not any(cb.isChecked() for cb in self.destructive_checkboxes.values())
        ):
            reason = self._t("review_reason_nothing_left")
        self.set_reason(reason)

    def decision(self) -> ReviewDecision:
        risky = [item for item in self.review.items if item.warning_text]
        if self.result() != QDialog.DialogCode.Accepted or not self.confirm_button.isEnabled():
            return ReviewDecision(confirmed=False, declined=risky)
        declined = [item for item in risky if self._unticked(item)]
        accepted = [item for item in risky if item not in declined]
        overrode = bool(self.review.preflight.blockers)
        hive = self.hive_backup_checkbox
        return ReviewDecision(
            confirmed=True, declined=declined, accepted=accepted, overrode_blockers=overrode,
            hive_backup=hive is not None and hive.isEnabled() and hive.isChecked(),
        )

    def ask(self) -> ReviewDecision:
        self.exec()
        return self.decision()
