"""The hash-locked installs (requirements-build.lock for the release,
requirements-dev.lock for the test jobs) and the environment check stay in
step with the plain requirements files."""
import re
from pathlib import Path

import pytest

from scripts import check_env

ROOT = Path(__file__).resolve().parent.parent
LOCK = ROOT / "requirements-build.lock"
DEV_LOCK = ROOT / "requirements-dev.lock"
SIGN_LOCK = ROOT / "requirements-sign.lock"
DEV_ONLY = ("pytest", "pytest-qt", "pytest-timeout", "ruff")


def _lock_entries(lock: Path = LOCK) -> dict[str, tuple[str, int]]:
    """name -> (version, number of --hash entries) of the lock."""
    entries = {}
    for block in re.split(r"\n(?=\S)", lock.read_text(encoding="utf-8")):
        match = re.match(r"([A-Za-z0-9._-]+)==(\S+)", block)
        if match:
            entries[check_env._norm(match.group(1))] = (match.group(2), block.count("--hash=sha256:"))
    return entries


@pytest.mark.parametrize("lock", [LOCK, DEV_LOCK, SIGN_LOCK], ids=lambda p: p.name)
def test_every_lock_entry_carries_hashes(lock):
    entries = _lock_entries(lock)
    assert entries
    assert [name for name, (_, hashes) in entries.items() if hashes == 0] == []


@pytest.mark.parametrize("lock", [LOCK, DEV_LOCK], ids=lambda p: p.name)
def test_the_lock_covers_every_pin_of_the_requirements(lock):
    # pip install --require-hashes -r <lock> is what the release and the test
    # jobs install; a bump in requirements*.txt that is not re-locked would
    # silently install the old version (or fail).
    entries = _lock_entries(lock)
    pins = {
        name: version
        for name, version in check_env.read_pins().items()
        if lock == DEV_LOCK or name not in DEV_ONLY
    }
    assert pins
    stale = {name: (version, entries.get(name, ("missing",))[0]) for name, version in pins.items() if entries.get(name, ("",))[0] != version}
    assert stale == {}, f"regenerate {lock.name} (command in its header, or run the Lock refresh workflow)"


def test_the_test_jobs_install_what_the_release_builds_with():
    # requirements-dev.lock is the build lock plus the dev tools: every
    # package both hold has the same version, so CI tests what ships.
    build, dev = _lock_entries(LOCK), _lock_entries(DEV_LOCK)
    assert {name: (build[name][0], dev.get(name, ("missing",))[0]) for name in build if dev.get(name, ("",))[0] != build[name][0]} == {}


def test_the_signing_job_installs_pynacl_alone_at_the_build_locks_versions():
    build, sign = _lock_entries(LOCK), _lock_entries(SIGN_LOCK)
    assert set(sign) == {"pynacl", "cffi", "pycparser"}
    assert {name: version for name, (version, _) in sign.items()} == {name: build[name][0] for name in sign}


def test_release_workflow_installs_the_locked_requirements():
    text = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert "pip install --require-hashes -r requirements-build.lock" in text


def test_no_test_job_installs_without_hashes():
    text = (ROOT / ".github" / "workflows" / "tests.yml").read_text(encoding="utf-8")
    installs = re.findall(r"pip install .*", text)
    assert installs
    assert [line for line in installs if "--require-hashes" not in line] == []


def test_the_test_jobs_run_every_part_of_the_split_suite():
    # tests.yml deals the test files out by "KofN": a part missing from a
    # list would silently drop its tests.
    text = (ROOT / ".github" / "workflows" / "tests.yml").read_text(encoding="utf-8")
    lists = re.findall(r"\[[^\[\]]*unit-\d+of[^\[\]]*\]", text)
    assert len(lists) == 3  # test; test-py314 on a pull request and on main
    for parts in lists:
        found = re.findall(r"(unit|gui)-(\d+)of(\d+)", parts)
        for kind in {kind for kind, _, _ in found}:
            numbers = [int(k) for name, k, _ in found if name == kind]
            assert {int(n) for name, _, n in found if name == kind} == {len(numbers)}
            assert sorted(numbers) == list(range(1, len(numbers) + 1))
    assert [("gui-" in parts) for parts in lists] == [True, False, True]


def test_find_drift_names_a_missing_and_a_different_version(tmp_path):
    (tmp_path / "requirements.txt").write_text("pytest==0.0.1\nno-such-package-xyz==1.0  # c\n-r other.txt\n", encoding="utf-8")

    drift = check_env.find_drift(tmp_path)

    assert any(line.startswith("pytest: installed ") and line.endswith("pinned 0.0.1") for line in drift)
    assert "no-such-package-xyz: not installed (pinned 1.0)" in drift
