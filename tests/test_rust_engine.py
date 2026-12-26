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

from portablefix import cli, elevation, executor, paths, rust_engine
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


def test_an_engine_that_does_not_know_the_action_is_replaced(engine):
    lines = []
    assert engine("unknown").run(lines.append) == rust_engine.REFUSED_EXIT_CODE
    assert "python ran" not in lines
    assert engine("ok").run() == 0 and engine.starts() == 2


# --- cli.forward: PortableFix.exe's own command line ------------------------

FAKE_COMMAND = """import json, sys
print(json.dumps(sys.argv[1:]), flush=True)
print("  two  ", flush=True)
if "--purge-client-data" in sys.argv:
    print("why", file=sys.stderr)
    sys.exit(77)
sys.exit(2)
"""


@pytest.fixture
def forward(tmp_path, monkeypatch):
    """call(*args) -> (exit code or None, the lines printed); `rust_engine` is on."""
    base = tmp_path / "app"
    for folder in ("App", "Data"):
        (base / folder).mkdir(parents=True)
    (base / "App" / "pfx.exe").write_bytes(EXE)
    sign(base)
    (base / "Data" / "settings.json").write_text('{"rust_engine": true}', encoding="utf-8")
    fake = tmp_path / "fake.py"
    fake.write_text(FAKE_COMMAND, encoding="utf-8")
    started, said = [], []

    def popen(argv, **kwargs):
        assert Path(argv[0]).read_bytes() == EXE and Path(argv[0]).parent != base / "App"
        started.append(subprocess.Popen([sys.executable, str(fake), *argv[1:]], **kwargs))
        return started[-1]

    shim = types.SimpleNamespace(**{k: v for k, v in vars(subprocess).items() if not k.startswith("__")})
    shim.Popen = popen
    monkeypatch.setattr(rust_engine, "subprocess", shim)
    monkeypatch.setattr(elevation, "is_admin", lambda: False)
    monkeypatch.setattr(paths, "get_base_dir", lambda: base)
    monkeypatch.setattr(cli, "say", said.append)

    def call(*args, **kwargs):
        said.clear()
        return cli.forward(["PortableFix.exe", *args], **kwargs), list(said)

    call.base, call.started, call.shim = base, started, shim
    return call


def test_a_command_line_goes_to_pfx_as_it_is(forward):
    order = []
    code, lines = forward("--preset", "a b.json", "--live", before_start=lambda: order.append(len(forward.started)))
    assert (code, lines) == (2, [json.dumps(["--root", str(forward.base), "--preset", "a b.json", "--live"]), "  two  "])
    assert order == [0]  # the mutex is let go before pfx wants it


def test_pfx_is_the_default_where_it_runs_what_python_runs(forward, monkeypatch):
    settings = forward.base / "Data" / "settings.json"
    settings.unlink()
    assert forward("--list-actions")[0] == 2
    settings.write_text('{"allow_modified_modules": true}', encoding="utf-8")
    assert forward("--list-actions") == (None, [])
    settings.unlink()
    own = forward.base / "UserModules" / "shop" / "actions.yaml"
    own.parent.mkdir(parents=True)
    own.write_text("module_id: shop\nactions: []\n", encoding="utf-8")
    assert forward("--list-actions") == (None, [])
    # As administrator both take the same catalogs.
    monkeypatch.setattr(elevation, "is_admin", lambda: True)
    assert rust_engine.chosen(cli.load_settings(forward.base), forward.base)
    # A checkout has no pfx.exe and says nothing; the shipped app says why Python runs it.
    (forward.base / "App" / "pfx.exe").unlink()
    assert not rust_engine.chosen(cli.load_settings(forward.base), forward.base)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert rust_engine.chosen(cli.load_settings(forward.base), forward.base)


def test_python_does_it_when_pfx_cannot_be_used(forward):
    released = []
    settings = forward.base / "Data" / "settings.json"
    settings.write_text('{"rust_engine": false}', encoding="utf-8")
    assert forward("--list-actions") == (None, [])
    settings.write_text('{"rust_engine": true}', encoding="utf-8")
    # pfx's own options are refused by Python, never a way to another catalog.
    for own in ("--root", "--root=C:\\x", "--unverified"):
        assert forward("--list-actions", own) == (None, [])
    sign(forward.base, b"another file")
    code, [line] = forward("--list-actions", before_start=lambda: released.append(1))
    assert code is None and "does not match" in line
    assert forward("--list-actions", "--json") == (None, [])  # stdout stays one JSON document
    assert not released and not forward.started
    sign(forward.base)

    def blocked(argv, **kwargs):
        raise PermissionError("blocked by policy")

    forward.shim.Popen = blocked
    code, [line] = forward("--list-actions")
    assert code is None and "blocked by policy" in line


@pytest.mark.parametrize("code, falls_back", [(0xC0000135, True), (0xC0000142, True), (0xC0000022, True), (0xC0000005, False), (0, False), (1, False)])
def test_a_silent_pfx_is_replaced_only_when_windows_could_not_load_it(forward, monkeypatch, code, falls_back):
    monkeypatch.setattr(rust_engine, "run_command_line", lambda *a: (code, ""))
    got, [line] = forward("--list-actions")
    assert (got, f"{code:#x}" in line) == (None if falls_back else cli.EXIT_ERROR, True)
    # --json is silent until the end: a live run may have changed the PC already.
    assert forward("--list-actions", "--json")[0] == (None if falls_back else cli.EXIT_ERROR)
    got, [line] = forward("--preset", "quick_clean", "--live", "--json")
    assert got == json.loads(line)["exit_code"] == cli.EXIT_ERROR
    # Something said, or an error: it ran.
    monkeypatch.setattr(rust_engine, "run_command_line", lambda *a: (code or 1, "why"))
    assert forward("--list-actions")[0] == cli.EXIT_ERROR


def test_a_pfx_that_dies_is_an_error_and_is_not_run_again(forward):
    code, lines = forward("--purge-client-data")
    assert code == cli.EXIT_ERROR and "ended unexpectedly (exit 0x4d)" in lines[-1] and lines[-1].endswith("why")
    assert len(forward.started) == 1


@pytest.mark.skipif(sys.platform != "win32", reason="a Job Object")
def test_pfx_ends_with_this_process(tmp_path):
    child = "import subprocess, sys, time; from portablefix import rust_engine as r; "
    child += "p = r._start_tied([sys.executable, '-c', 'print(1, flush=True); import time; time.sleep(60)'], 0, stdout=subprocess.PIPE); "
    child += "p.stdout.readline(); print(p.pid, flush=True); time.sleep(60)"
    parent = subprocess.Popen(
        [sys.executable, "-c", child], stdout=subprocess.PIPE, cwd=Path(__file__).resolve().parents[1],
        creationflags=subprocess.CREATE_NO_WINDOW)
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.OpenProcess.restype = ctypes.c_void_p
    handle = ctypes.c_void_p(kernel32.OpenProcess(0x100000, False, int(parent.stdout.readline())))
    try:
        assert handle.value and kernel32.WaitForSingleObject(handle, 0) == 0x102  # it runs
        parent.kill()
        assert kernel32.WaitForSingleObject(handle, 10000) == 0
    finally:
        kernel32.CloseHandle(handle)
        parent.kill()
        parent.communicate()
