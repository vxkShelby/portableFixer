"""P-12: disk and battery trends across visits - the PFJSON metrics records,
history.metric_trends over earlier reports, the report table and the
re-hashed device ids in the client copy."""

import json
import socket

from portablefix import history, pfjson
from portablefix.audit_log import append_entry, make_entry
from portablefix.models import ActionDef, ModuleDef, RiskLevel
from portablefix.report import build_report_data, generate_report

DISK = "0123456789abcdef"
BATTERY = "fedcba9876543210"
OTHER_DISK = "1111111111111111"


def _disk(device=DISK, **values):
    return {"kind": "disk", "device": device, "name": "WDC WD10EZEX", **values}


def _battery(device=BATTERY, **values):
    return {"kind": "battery", "device": device, "name": "SMP DELL 1VX1H", **values}


def _write_report(reports_dir, run_id, generated_at, metrics, hostname=None, suffix=""):
    reports_dir.mkdir(exist_ok=True)
    data = {"run_id": run_id, "generated_at": generated_at,
            "actions": [{"action_id": "x", "exit_code": 0, "metrics": metrics}]}
    name = f"{hostname or socket.gethostname()}_{run_id}{suffix}.json"
    (reports_dir / name).write_text(json.dumps(data), encoding="utf-8")


# --- pfjson.metrics ---------------------------------------------------------


def test_metrics_keeps_valid_records_and_drops_the_rest():
    payloads = [
        {"metrics": [_disk(wear_pct=12, power_on_hours=100, temperature_c=None, read_errors_uncorrected=True)]},
        # PowerShell 5.1 writes a one-element array as a bare object.
        {"metrics": _battery(wear_pct=8.5, cycle_count=300, serial="ABC")},
        {"metrics": [_disk(device="RAW-SERIAL-123", wear_pct=1)]},     # not a hash
        {"metrics": [{"kind": "gpu", "device": DISK, "wear_pct": 1}]},  # unknown kind
        {"metrics": [_disk(device=OTHER_DISK)]},                        # no values
        {"metrics": [_disk(wear_pct=99)]},                              # duplicate device
        {"findings": []},
    ]
    assert pfjson.metrics(payloads) == [
        {"kind": "disk", "device": DISK, "name": "WDC WD10EZEX", "wear_pct": 12, "power_on_hours": 100},
        {"kind": "battery", "device": BATTERY, "name": "SMP DELL 1VX1H", "wear_pct": 8.5, "cycle_count": 300},
    ]


def test_make_entry_carries_metrics():
    entry = make_entry("m03_disk", "disk_health_verdict", "cmd", 0, "", False, "r", metrics=[_disk(wear_pct=1)])
    assert entry.metrics == [_disk(wear_pct=1)]


# --- history.metric_trends over three earlier reports ------------------------


def test_trends_compare_each_device_with_the_last_visit_that_measured_it(tmp_path):
    reports = tmp_path / "Reports"
    _write_report(reports, "20260101T000000Z_a", "2026-01-01T10:00:00+00:00",
                  [_disk(wear_pct=12, power_on_hours=1000), _battery(wear_pct=5.0, cycle_count=100)])
    _write_report(reports, "20260301T000000Z_b", "2026-03-01T10:00:00+00:00", [_battery(wear_pct=9.5, cycle_count=180)])
    _write_report(reports, "20260501T000000Z_c", "2026-05-01T10:00:00+00:00", [])
    # Neither the client copy nor another PC's report counts.
    _write_report(reports, "20260601T000000Z_d", "2026-06-01T10:00:00+00:00", [_disk(wear_pct=50)], suffix="_client")
    _write_report(reports, "20260601T000000Z_e", "2026-06-01T10:00:00+00:00", [_disk(wear_pct=60)], hostname="OTHERPC")

    current = history.latest_metrics([{"metrics": [
        _disk(wear_pct=19, power_on_hours=1500, temperature_c=40),
        _battery(wear_pct=11.0, cycle_count=200),
        _disk(device=OTHER_DISK, wear_pct=3),
    ]}])
    rows = history.metric_trends(reports, socket.gethostname(), current)

    by_kind = {row["kind"]: row for row in rows}
    assert set(by_kind) == {"disk", "battery"}  # the new disk has no history
    disk = by_kind["disk"]
    assert disk["previous_run_id"] == "20260101T000000Z_a"
    assert disk["values"] == [
        {"field": "wear_pct", "now": 19, "before": 12, "change": 7},
        {"field": "power_on_hours", "now": 1500, "before": 1000, "change": 500},
    ]
    battery = by_kind["battery"]
    assert battery["previous_run_id"] == "20260301T000000Z_b"
    assert battery["previous_generated_at"] == "2026-03-01T10:00:00+00:00"
    assert battery["values"][0] == {"field": "wear_pct", "now": 11.0, "before": 9.5, "change": 1.5}


def test_trends_skip_the_current_run_and_unreadable_reports(tmp_path):
    reports = tmp_path / "Reports"
    _write_report(reports, "20260101T000000Z_a", "2026-01-01T10:00:00+00:00", [_disk(wear_pct=10)])
    _write_report(reports, "20260201T000000Z_now", "2026-02-01T10:00:00+00:00", [_disk(wear_pct=20)])
    (reports / f"{socket.gethostname()}_20260115T000000Z_bad.json").write_bytes(b"\xff\xfe not json")
    current = history.latest_metrics([{"metrics": [_disk(wear_pct=20)]}])
    rows = history.metric_trends(reports, socket.gethostname(), current, exclude_run_id="20260201T000000Z_now")
    assert [r["previous_run_id"] for r in rows] == ["20260101T000000Z_a"]
    assert history.metric_trends(tmp_path / "missing", socket.gethostname(), current) == []


# --- the report -------------------------------------------------------------


def _modules():
    action = ActionDef(id="disk_health_verdict", label_sk="Disk", label_en="Disk", risk=RiskLevel.SAFE, command="x")
    return [ModuleDef(module_id="m03_disk", actions=[action])]


def _log_run(tmp_path, run_id, metrics):
    append_entry(tmp_path, run_id, make_entry("m03_disk", "disk_health_verdict", "x", 0, "ok", False, run_id, metrics=metrics))


def test_report_has_no_trend_table_without_an_earlier_value(tmp_path):
    _log_run(tmp_path, "20260201T000000Z_r", [_disk(wear_pct=19)])
    html_path, json_path = generate_report(tmp_path, "20260201T000000Z_r", _modules(), "en", {}, {})
    data = json.loads(json_path.read_text(encoding="utf-8"))
    assert data["actions"][0]["metrics"] == [_disk(wear_pct=19)]
    assert "trends" not in data
    assert "pf-h-trends" not in html_path.read_text(encoding="utf-8")


def test_report_shows_the_trend_table_against_the_last_visit(tmp_path):
    _write_report(tmp_path / "Reports", "20260101T000000Z_a", "2026-01-01T10:00:00+00:00", [_disk(wear_pct=12)])
    _log_run(tmp_path, "20260601T000000Z_r", [_disk(wear_pct=19)])
    data = build_report_data(tmp_path, "20260601T000000Z_r", _modules(), "sk", {}, {})
    assert data["trends"][0]["values"] == [{"field": "wear_pct", "now": 19, "before": 12, "change": 7}]
    html_path, _ = generate_report(tmp_path, "20260601T000000Z_r", _modules(), "sk", {}, {})
    page = html_path.read_text(encoding="utf-8")
    assert '<h3 id="pf-h-trends">Vývoj od poslednej návštevy</h3>' in page
    assert "Disk WDC WD10EZEX: opotrebenie (%)" in page
    assert '<td class="n">19</td><td class="n">12</td><td class="n delta">+7</td>' in page


def test_client_report_rehashes_the_device_ids(tmp_path):
    _write_report(tmp_path / "Reports", "20260101T000000Z_a", "2026-01-01T10:00:00+00:00", [_disk(wear_pct=12)])
    _log_run(tmp_path, "20260601T000000Z_r", [_disk(wear_pct=19)])
    _, tech_json = generate_report(tmp_path, "20260601T000000Z_r", _modules(), "en", {}, {}, redact=True)
    tech = json.loads(tech_json.read_text(encoding="utf-8"))
    assert tech["trends"][0]["device"] == DISK
    client_html, client_json = history.client_report_paths(tmp_path / "Reports", "20260601T000000Z_r")
    client = json.loads(client_json.read_text(encoding="utf-8"))
    devices = {client["actions"][0]["metrics"][0]["device"], client["trends"][0]["device"]}
    assert len(devices) == 1
    (client_device,) = devices
    assert len(client_device) == 16 and client_device != DISK
    assert DISK not in client_json.read_text(encoding="utf-8")
    assert DISK not in client_html.read_text(encoding="utf-8")
    # Salted per report: another run's client copy gets another id.
    _log_run(tmp_path, "20260701T000000Z_s", [_disk(wear_pct=20)])
    generate_report(tmp_path, "20260701T000000Z_s", _modules(), "en", {}, {}, redact=True)
    other = json.loads(history.client_report_paths(tmp_path / "Reports", "20260701T000000Z_s")[1].read_text(encoding="utf-8"))
    assert other["actions"][0]["metrics"][0]["device"] != client_device
