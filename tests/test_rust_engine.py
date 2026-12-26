"""portablefix/rust_engine.py against a stand-in for pfx.exe (fake_pfx.py). The
real one: tests/conftest.py (PFX_TEST_ENGINE) and `rust_oracle.py compare-cli`."""
import hashlib
import json
import subprocess
import sys
import threading
import time
import types
from pathlib import Path

import pytest

from portablefix import elevation, executor, rust_engine
from portablefix.models import ActionDef, RiskLevel
from portablefix.target_user import TargetUser
from portablefix.version import APP_VERSION
from signing_keys import sign_for_tests

SID = "S-1-5-21-1-2-3-1001"
EXE = b"MZ the engine"


@pytest.fixture
def engine(tmp_path, monkeypatch):
    """make(action_id, **job) -> an EngineRun over a signed app folder in tmp_path; Python's own run says "python ran"."""
    base = tmp_path / "app"
    (base / "App").mkdir(parents=True)
    (base / "Data").mkdir()
    (base / "App" / "pfx.exe").write_bytes(EXE)
    sign(base)
    state = tmp_path / "state"
    state.mkdir()
    copies = []

    def popen(argv, **kwargs):
        exe = Path(argv[0])
        assert exe.read_bytes() == EXE and exe.parent != base / "App"
        assert sorted(p.name for p in exe.parent.iterdir()) == ["pfx.exe", "stderr.txt"]
        copies.append(exe)
        return subprocess.Popen([sys.executable, str(Path(__file__).with_name("fake_pfx.py")), *argv[1:]], **kwargs)

    shim = types.SimpleNamespace(**{k: v for k, v in vars(subprocess).items() if not k.startswith("__")})
    shim.Popen = popen
    monkeypatch.setattr(rust_engine, "subprocess", shim)
    monkeypatch.setattr(rust_engine, "_current", None)
    monkeypatch.setattr(rust_engine, "_failed", None)
    monkeypatch.setattr(elevation, "is_admin", lambda: False)
    monkeypatch.setattr(executor.PlanRun, "run", lambda self, emit=None: emit("python ran") or 0)

    def make(action_id="ok", risk=RiskLevel.SAFE, action=None, **job):
        action = action or ActionDef(id=action_id, label_sk="A", label_en="A", risk=risk, command="x")
        job = {"dry_run": False, "language": "en", "target_user": TargetUser(target_sid=SID, profile="C:\\Users\\k"), **job}
        return rust_engine.EngineRun(
            rust_engine.EngineJob(action=action, base_dir=base, state_dir=state, run_id="window", **job),
            executor.ExecutionPlan("run", "x", ["never started"]),
        )

    make.base, make.state, make.copies = base, state, copies
    make.requests = lambda: [json.loads(line) for line in (state / "requests.txt").read_text().splitlines()]
    make.starts = lambda: len((state / "starts.txt").read_text().splitlines())
    yield make
    rust_engine.stop()


def sign(base: Path, listed: bytes = EXE, name: str = "App/pfx.exe", version: str = APP_VERSION) -> None:
    line = f"#portablefix-version:{version}\n{hashlib.sha256(listed).hexdigest()}  {name}\n".encode()
    (base / "Data" / "SHA256SUMS").write_bytes(sign_for_tests(line))


def run(core) -> tuple[int, list[str]]:
    lines = []
    return core.run(lines.append), lines


def test_a_run_goes_through_the_engine(engine):
    core = engine(risk=RiskLevel.DESTRUCTIVE, item_ids=["i"], accept_risk="DESTRUCTIVE",
                  restore_point="declined_confirmed", hive_backup="declined")
    assert run(core) == (0, ["[PortableFix] Rust engine, run engine-1", "50 %"])
    assert (core.captured_output, core.pfjson, core.check_state, core.recorded) == (["done"], [{"undo": {}}], "APPLIED", True)
    assert core.undo.steps == ["Write-Output undo"] and core.undo.verified
    assert engine.requests() == [{
        "type": "run", "seq": 1, "action": "ok", "items": ["i"], "language": "en", "accept_risk": "DESTRUCTIVE",
        "restore_point": "declined_confirmed", "hive_backup": "declined",
    }]
    [args] = [json.loads(line) for line in (engine.state / "starts.txt").read_text().splitlines()]
    assert args == ["--root", str(engine.base), "--state-dir", str(engine.state), "--language", "en", "--user", SID,
                    "--profile", "C:\\Users\\k"]
    # The audit log names it for the hand-over package; no file is copied to the window's run.
    assert core.engine_run_id == "engine-1"
    assert not (engine.state / "Backups" / "window").exists()


def test_nothing_is_said_about_risk_or_backup_that_was_not_confirmed(engine):
    run(engine(dry_run=True))
    run(engine(risk=RiskLevel.MODERATE))
    assert engine.requests() == [
        {"type": "preview", "seq": 1, "action": "ok"}, {"type": "run", "seq": 2, "action": "ok", "language": "en"}]


def test_one_engine_until_the_user_or_the_settings_change(engine):
    run(engine())
    run(engine())
    assert engine.starts() == 1
    first = rust_engine._current
    run(engine(target_user=TargetUser(target_sid=SID, profile="D:\\k")))
    assert engine.starts() == 2 and first.process.poll() == 0
    run(engine(language="sk"))
    run(engine(language="sk", allow_modified_modules=True))
    assert engine.starts() == 4
    rust_engine._current.process.kill()
    rust_engine._current.process.wait()
    assert run(engine(language="sk", allow_modified_modules=True))[0] == 0
    assert engine.starts() == 5
    last = rust_engine._current
    rust_engine.stop()
    assert last.process.poll() == 0 and rust_engine._current is None
    last._reader.join(10)
    assert not any(copy.parent.exists() for copy in engine.copies)


@pytest.mark.parametrize("broken", ["missing", "changed", "unsigned", "older", "not_listed", "blocked", "no_user"])
def test_python_takes_over_when_the_engine_cannot_be_used(engine, monkeypatch, broken):
    job = {}
    if broken == "missing":
        (engine.base / "App" / "pfx.exe").unlink()
    elif broken == "changed":
        (engine.base / "App" / "pfx.exe").write_bytes(EXE + b"!")
    elif broken == "unsigned":
        sums = engine.base / "Data" / "SHA256SUMS"
        sums.write_bytes(b"\n".join(sums.read_bytes().splitlines()[:2]) + b"\n")
    elif broken == "older":
        # Both files of an older release, with its good signature.
        sign(engine.base, version="1.0.0")
    elif broken == "not_listed":
        sign(engine.base, name="App/PortableFix.exe")
    elif broken == "blocked":
        def blocked(*args, **kwargs):
            raise OSError("blocked by policy")
        monkeypatch.setattr(rust_engine.subprocess, "Popen", blocked)
    else:
        job["target_user"] = TargetUser()
    core = engine(**job)
    code, lines = run(core)
    assert code == 0 and lines[-1] == "python ran" and "the Python engine runs this action" in lines[0]
    assert core.undo is None and core.recorded
    assert not (engine.state / "starts.txt").exists()


@pytest.mark.parametrize("hello, said", [
    ("crash", "cannot start"), ("text", "no valid greeting"),
    ('{"protocol": 2}', "no valid greeting"), ('{"version": "0.0.1"}', "no valid greeting"),
])
def test_python_takes_over_after_a_bad_greeting_and_it_is_not_tried_again(engine, monkeypatch, hello, said):
    monkeypatch.setenv("FAKE_PFX_HELLO", hello)
    for _ in range(2):
        code, lines = run(engine())
        assert said in lines[0] and lines[-1] == "python ran"
    assert engine.starts() == 1 and not engine.copies[0].parent.exists()


def test_a_refusal_instead_of_a_greeting_is_final_but_asked_again(engine, monkeypatch):
    monkeypatch.setenv("FAKE_PFX_HELLO", "exit")
    core = engine()
    code, [line] = run(core)
    assert code == rust_engine.REFUSED_EXIT_CODE and "An update is being installed" in line
    assert core.undo.steps == [] and not (engine.state / "requests.txt").exists()
    monkeypatch.delenv("FAKE_PFX_HELLO")
    assert run(engine())[0] == 0 and engine.starts() == 2


def test_modules_the_engine_could_not_load_are_named_once(engine, monkeypatch):
    monkeypatch.setenv("FAKE_PFX_HELLO", '{"errors": ["m05: changed"]}')
    assert run(engine())[1][0] == "[PortableFix] Rust engine: m05: changed"
    assert "m05" not in " ".join(run(engine())[1])


def test_stop_waits_for_a_run_in_progress(engine):
    core = engine("waits")
    worker = threading.Thread(target=lambda: run(core), daemon=True)
    worker.start()
    until = time.monotonic() + 30
    while "50 %" not in core.captured_output and time.monotonic() < until:
        time.sleep(0.05)
    assert rust_engine._current.busy
    rust_engine.stop()
    assert core._engine.process.poll() is not None
    worker.join(30)
    assert not worker.is_alive()


def test_a_refusal_is_final(engine):
    core = engine("refused")
    code, lines = run(core)
    assert code == rust_engine.REFUSED_EXIT_CODE
    assert core.captured_output == [lines[-1]] and "nothing was changed: refused: not today" in lines[-1]
    assert (core.undo.steps, core.undo.irreversible) == ([], "")
    assert run(engine())[0] == 0 and engine.starts() == 1


@pytest.mark.parametrize("how", ["dies", "dies_silent", "bug"])
def test_a_lost_run_never_reaches_python_and_is_listed_as_not_reversible(engine, how):
    core = engine(how, risk=RiskLevel.MODERATE)
    code, lines = run(core)
    assert code == -1 and "python ran" not in lines
    assert "may have changed something" in lines[-1] and core.captured_output[-1] == lines[-1]
    assert core.undo.irreversible == f"[MODERATE] A ({how}) - exit -1"
    # The next action gets a new engine.
    assert run(engine())[0] == 0 and engine.starts() == 2


def test_the_state_a_lost_run_had_saved_is_used_for_its_undo(engine, monkeypatch):
    seen = {}
    monkeypatch.setattr(rust_engine.action_service, "undo_outcome", lambda action, code, **kw: seen.update(kw))
    run(engine("ops"))
    assert seen["ops_state"] == engine.state / "Backups" / "engine-1" / "state" / "ops.json"


def test_an_engine_that_is_late_is_killed(engine, monkeypatch):
    monkeypatch.setattr(rust_engine.action_service, "ITEMS_LIST_HARD_CAP_SEC", -10_000)
    core = engine("waits")
    code, lines = run(core)
    assert code == executor.TIMEOUT_EXIT_CODE and "did not end in time" in lines[-1]
    assert core._engine.process.poll() is not None


def test_a_console_that_fails_does_not_start_python(engine):
    def emit(line):
        raise RuntimeError("the window is gone")

    core = engine(risk=RiskLevel.MODERATE)
    assert core.run(emit) == -1
    assert core.undo.irreversible and core._engine.process.poll() is not None


def test_cancel_names_the_run_and_is_sent_once(engine):
    core = engine("waits")
    result = []
    worker = threading.Thread(target=lambda: result.append(run(core)), daemon=True)
    worker.start()
    until = time.monotonic() + 30
    while "50 %" not in core.captured_output and time.monotonic() < until:
        time.sleep(0.05)
    core.cancel()
    worker.join(30)
    assert result[0][0] == executor.CANCELLED_EXIT_CODE and core.captured_output == ["stopped"]
    assert engine.requests()[1:] == [{"type": "cancel", "seq": 2, "run_id": "engine-1"}]
    # The answer to the cancel itself is still in the queue.
    assert run(engine())[0] == 0


def test_a_cancel_before_the_request_starts_nothing(engine):
    core = engine()
    core.cancel()
    assert run(core)[0] == executor.CANCELLED_EXIT_CODE
    assert not (engine.state / "requests.txt").exists()


def test_a_run_that_was_not_recorded_says_so(engine):
    core = engine("unrecorded")
    assert run(core)[0] == 0 and core.recorded is False


def test_elevated_the_copy_goes_to_an_administrators_folder_or_nowhere(engine, tmp_path, monkeypatch):
    windows_temp = tmp_path / "Windows Temp"
    windows_temp.mkdir()
    monkeypatch.setattr(elevation, "is_admin", lambda: True)
    monkeypatch.setattr(rust_engine.paths, "resolve_windir_temp_root", lambda: windows_temp)
    asked = []
    monkeypatch.setattr(rust_engine.paths, "admin_only", lambda path: asked.append(sorted(Path(path).iterdir())) or False)
    with pytest.raises(rust_engine.EngineUnavailable, match="not for administrators only"):
        rust_engine.verified_copy(engine.base)
    assert asked == [[]] and list(windows_temp.iterdir()) == []
    monkeypatch.setattr(rust_engine.paths, "admin_only", lambda path: True)
    assert rust_engine.verified_copy(engine.base).parent.parent == windows_temp
    monkeypatch.setattr(rust_engine.paths, "resolve_windir_temp_root", lambda: None)
    with pytest.raises(rust_engine.EngineUnavailable):
        rust_engine.verified_copy(engine.base)
