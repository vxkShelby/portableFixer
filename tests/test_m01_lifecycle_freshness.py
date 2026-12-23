"""P-16: the Windows 11 lifecycle table in m01 os_edition_eol cannot age
silently. When the first test warns, re-check learn.microsoft.com/lifecycle (Windows 11
Home and Pro, Enterprise and Education), add the new release and update
$tableUpdated - then also the ESU date in m05 os_win10_esu_status."""

import re
from datetime import date, timedelta
from pathlib import Path

from portablefix.module_engine import load_module

CATALOG_PATH = Path(__file__).resolve().parent.parent / "Modules" / "m01_diagnostics" / "actions.yaml"
MIN_RUNWAY = timedelta(days=183)


def _table():
    command = next(a for a in load_module(CATALOG_PATH).actions if a.id == "os_edition_eol").command
    rows = re.findall(r"(\d{5}) = @\('(\w+)', '(\d{4}-\d\d-\d\d)', '(\d{4}-\d\d-\d\d)'\)", command)
    assert len(rows) >= 7, rows
    return {int(build): (name, date.fromisoformat(home), date.fromisoformat(ent)) for build, name, home, ent in rows}


def test_newest_home_pro_end_date_is_at_least_six_months_ahead(capsys):
    # Home/Pro, not Enterprise: the consumer column is the one that runs out
    # first, and most client PCs are Home or Pro.
    newest = max(home for _, home, _ in _table().values())
    if newest - date.today() < MIN_RUNWAY:
        # A warning on the CI run, not a failure: main must not turn red on a
        # date with no code change, that would block a hotfix release (review M9).
        with capsys.disabled():
            print(f"\n::warning title=Lifecycle table is old::newest Home/Pro end date {newest} is less than 6 months away - see {Path(__file__).name}")


def test_table_rows_are_consistent():
    for build, (name, home, ent) in _table().items():
        # Enterprise/Education always get 12 months more than Home/Pro, and
        # every end date is a Patch Tuesday (second Tuesday of the month).
        assert ent > home, build
        for day in (home, ent):
            assert day.weekday() == 1 and 8 <= day.day <= 14, (build, name, day)
