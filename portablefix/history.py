"""Past-run history for the dashboard, read from the JSON reports in Reports/.

Every batch already writes Reports/<hostname>_<run_id>.json (see report.py);
this only reads them back, so history needs no extra state of its own and
survives copying the USB drive around.
"""

import json
import statistics
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .pfjson import METRIC_FIELDS, clean_metric

# A report is a few KB; anything this large is not one of ours.
_MAX_REPORT_BYTES = 10 * 1024 * 1024

# Reports/pc_<run_id>_client.{html,json}: the redacted copy for the client,
# written beside the technician's full <hostname>_<run_id> report.
CLIENT_SUFFIX = "_client"


@dataclass
class RunSummary:
    run_id: str
    generated_at: str
    action_count: int
    failed_count: int
    dry_run: bool
    html_path: Path | None
    json_path: Path | None = None

    def display_date(self) -> str:
        try:
            moment = datetime.fromisoformat(self.generated_at).astimezone()
        # OverflowError/OSError: .astimezone() on a corrupt far-past date on
        # Windows - this runs while the window is being built, so never raise.
        except (TypeError, ValueError, OverflowError, OSError):
            return self.generated_at or "?"
        return moment.strftime("%Y-%m-%d %H:%M")


def _summarize(json_path: Path) -> RunSummary | None:
    try:
        if json_path.stat().st_size > _MAX_REPORT_BYTES:
            return None
        data = json.loads(json_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    actions = data.get("actions")
    if not isinstance(actions, list):
        return None
    actions = [a for a in actions if isinstance(a, dict)]
    html_path = json_path.with_suffix(".html")
    return RunSummary(
        run_id=str(data.get("run_id", json_path.stem)),
        generated_at=str(data.get("generated_at", "")),
        action_count=len(actions),
        failed_count=sum(1 for a in actions if a.get("exit_code") != 0),
        # A batch is "dry-run" only if every action in it was; an empty
        # report counts as dry-run since it changed nothing either.
        dry_run=all(a.get("dry_run") is True for a in actions),
        html_path=html_path if html_path.exists() else None,
        json_path=json_path,
    )


def run_report_paths(reports_dir: Path, hostname: str, run_id: str) -> tuple[Path, Path]:
    """(html, json) report paths of one run - same naming as
    report.generate_report."""
    stem = f"{hostname}_{run_id}"
    return reports_dir / f"{stem}.html", reports_dir / f"{stem}.json"


def client_report_paths(reports_dir: Path, run_id: str) -> tuple[Path, Path]:
    """(html, json) of the redacted client copy written next to the technician's
    full report when redact_for_client is on. The name carries no computer
    name, and the suffix keeps it out of recent_runs / package_sources."""
    stem = f"pc_{run_id}{CLIENT_SUFFIX}"
    return reports_dir / f"{stem}.html", reports_dir / f"{stem}.json"


def recent_runs(reports_dir: Path, hostname: str, limit: int = 5, exclude_run_id: str | None = None) -> list[RunSummary]:
    """Newest-first summaries of this machine's past runs.

    Filtered by filename prefix, not glob(f"{hostname}_*") - a Windows
    computer name can contain glob metacharacters. Sorted by filename:
    run_ids start with a UTC timestamp, so names sort chronologically even
    after a copy/restore resets mtimes.
    """
    if limit <= 0 or not reports_dir.is_dir():
        return []
    prefix = f"{hostname}_"
    try:
        candidates = sorted(
            (p for p in reports_dir.glob("*.json") if p.name.startswith(prefix) and not p.stem.endswith(CLIENT_SUFFIX)),
            key=lambda p: p.name,
            reverse=True,
        )
    except OSError:
        return []
    runs: list[RunSummary] = []
    for path in candidates:
        summary = _summarize(path)
        if summary is None or summary.run_id == exclude_run_id:
            continue
        runs.append(summary)
        if len(runs) >= limit:
            break
    return runs


def latest_metrics(actions) -> dict[tuple[str, str], dict]:
    """(kind, device) -> the newest metrics record of a report's actions
    (P-12); later actions win, malformed entries are skipped."""
    latest: dict[tuple[str, str], dict] = {}
    for action in actions if isinstance(actions, list) else []:
        if not isinstance(action, dict) or not isinstance(action.get("metrics"), list):
            continue
        for raw in action["metrics"]:
            metric = clean_metric(raw)
            if metric is not None:
                latest[(metric["kind"], metric["device"])] = metric
    return latest


def metric_trends(reports_dir: Path, hostname: str, current: dict[tuple[str, str], dict],
                  exclude_run_id: str | None = None, limit: int = 20) -> list[dict]:
    """One row per device of `current` that an earlier report of this PC also
    measured: the values now, at that last visit, and the change (P-12).
    Devices never seen before get no row - no table without history."""
    pending = dict(current)
    rows: list[dict] = []
    for run in recent_runs(reports_dir, hostname, limit=limit, exclude_run_id=exclude_run_id):
        if not pending:
            break
        try:
            earlier = latest_metrics(json.loads(run.json_path.read_text(encoding="utf-8")).get("actions"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, AttributeError):
            continue
        for key in [k for k in pending if k in earlier]:
            now, before = pending.pop(key), earlier[key]
            values = [
                {"field": name, "now": now[name], "before": before[name], "change": round(now[name] - before[name], 2)}
                for name in METRIC_FIELDS[key[0]] if name in now and name in before
            ]
            if values:
                rows.append({"kind": key[0], "device": key[1], "name": now.get("name", ""),
                             "previous_run_id": run.run_id, "previous_generated_at": run.generated_at,
                             "values": values})
    return rows


def typical_durations(reports_dir: Path, hostname: str, limit: int = 10) -> dict[str, float]:
    """action_id -> median seconds over this machine's last `limit` reports.

    Real (non-dry-run) runs only: a preview takes no time. Feeds the batch
    progress ETA; empty when there is no history.
    """
    samples: dict[str, list[float]] = {}
    for run in recent_runs(reports_dir, hostname, limit=limit):
        try:
            data = json.loads(run.json_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            continue
        for a in data.get("actions", []):
            seconds = a.get("duration_sec") if isinstance(a, dict) else None
            if isinstance(seconds, (int, float)) and seconds > 0 and a.get("dry_run") is not True:
                samples.setdefault(str(a.get("action_id")), []).append(float(seconds))
    return {action_id: statistics.median(values) for action_id, values in samples.items()}
