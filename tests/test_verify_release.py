"""scripts/verify_release.py: the gate between a build and a published
release. Every broken package here must give a non-zero exit."""
import hashlib
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from signing_keys import sign_for_tests
from update_fixtures import release_files, sums_for, write_release_zip

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import verify_release  # noqa: E402


def _good_files() -> dict[str, bytes]:
    files = release_files()
    del files["Data/settings.json"]
    files["portablefix.ico"] = b"icon"
    files["App/pfx.exe"] = b"engine"
    return files


def _release(tmp_path: Path, files=None, *, sums=None, extra_names=None, sidecar=True) -> Path:
    zip_path = write_release_zip(
        tmp_path / "Output" / "PortableFix-Portable.zip",
        _good_files() if files is None else files,
        sums=sums,
        extra_names=extra_names,
    )
    if sidecar:
        digest = hashlib.sha256(zip_path.read_bytes()).hexdigest()
        Path(str(zip_path) + ".sha256").write_bytes(sign_for_tests(f"{digest}  PortableFix-Portable.zip\n".encode()))
    return zip_path


def _tree(tmp_path: Path, files=None, *, sums=None) -> Path:
    root = tmp_path / "repo"
    files = _good_files() if files is None else dict(files)
    files["Data/SHA256SUMS"] = sums_for(files) if sums is None else sums
    for rel, data in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return root


def _without(name: str) -> dict[str, bytes]:
    return {rel: data for rel, data in _good_files().items() if not rel.startswith(name)}


def test_a_good_release_passes_and_the_zip_is_kept(tmp_path, capsys):
    zip_path = _release(tmp_path)
    tree = _tree(tmp_path)

    assert verify_release.main(["--tree", str(tree), "--zip", str(zip_path)]) == 0
    # Staging deletes the zip it is given - verification must work on a copy.
    assert zip_path.is_file()
    assert "OK" in capsys.readouterr().out


def test_the_script_runs_standalone_and_checks_the_real_release_key(tmp_path):
    # Its own process trusts only the key built into the app, not the
    # conftest's test key - so this test-signed release must be refused.
    zip_path = _release(tmp_path)
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "verify_release.py"), "--zip", str(zip_path)],
        capture_output=True, text=True, timeout=120,
    )
    assert result.returncode == 1
    assert "PortableFix-Portable.zip.sha256 is not signed" in result.stderr
    assert "SHA256SUMS is not signed" in result.stderr


def test_nothing_to_check_is_a_usage_error():
    with pytest.raises(SystemExit) as exc:
        verify_release.main([])
    assert exc.value.code == 2


SETUP_HASH = hashlib.sha256(b"installer bytes").hexdigest()


def _setup(tmp_path: Path, sha_text="", *, sha_name="PortableFix-Setup.exe.sha256") -> Path:
    """sha_text "" = the correct file, None = no checksum file at all."""
    exe = tmp_path / "Output" / "PortableFix-Setup.exe"
    exe.parent.mkdir(parents=True, exist_ok=True)
    exe.write_bytes(b"installer bytes")
    if sha_text is not None:
        body = sha_text or f"{SETUP_HASH}  PortableFix-Setup.exe\n"
        (exe.parent / sha_name).write_bytes(body.encode())
    return exe


def test_a_good_setup_checksum_passes(tmp_path, capsys):
    assert verify_release.main(["--setup", str(_setup(tmp_path))]) == 0
    assert "OK" in capsys.readouterr().out


def test_setup_sha_can_name_the_checksum_file(tmp_path):
    exe = _setup(tmp_path, sha_name="elsewhere.txt")
    assert verify_release.main(["--setup", str(exe)]) == 1
    assert verify_release.main(["--setup", str(exe), "--setup-sha", str(exe.parent / "elsewhere.txt")]) == 0


def test_setup_sha_without_setup_is_a_usage_error():
    with pytest.raises(SystemExit) as exc:
        verify_release.main(["--setup-sha", "x.sha256"])
    assert exc.value.code == 2


@pytest.mark.parametrize(
    "sha_text, expected",
    [
        (None, "PortableFix-Setup.exe.sha256 is missing"),
        ("0" * 64 + "  PortableFix-Setup.exe\n", "does not match"),
        (SETUP_HASH + "  Other.exe\n", "does not match"),
        (SETUP_HASH + "  PortableFix-Setup.exe\r\n", "LF line ending"),
        (SETUP_HASH + "  PortableFix-Setup.exe", "LF line ending"),
        (SETUP_HASH.upper() + "  PortableFix-Setup.exe\n", "LF line ending"),
        ("\n", "LF line ending"),
    ],
    ids=["missing", "wrong-hash", "wrong-name", "crlf", "no-newline", "uppercase", "empty"],
)
def test_a_bad_setup_checksum_fails(tmp_path, capsys, sha_text, expected):
    assert verify_release.main(["--setup", str(_setup(tmp_path, sha_text))]) == 1
    assert expected in capsys.readouterr().err


def test_a_missing_setup_fails(tmp_path, capsys):
    assert verify_release.main(["--setup", str(tmp_path / "nope.exe")]) == 1
    assert "does not exist" in capsys.readouterr().err


ASSETS = [
    "PortableFix-Portable.zip",
    "PortableFix-Portable.zip.sha256",
    "PortableFix-Setup.exe",
    "PortableFix-Setup.exe.sha256",
]


def _release_jobs() -> dict:
    import yaml

    text = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    return yaml.safe_load(text)["jobs"]


def _step(job: dict, name: str) -> dict:
    return next(step for step in job["steps"] if step.get("name") == name)


def test_the_release_workflow_ships_the_setup_checksum_as_a_fourth_asset():
    text = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert "verify_release.py --setup" in text
    jobs = _release_jobs()
    # The zip leaves the signing job, the installer its own job ...
    uploaded = [_step(jobs["sign"], "Keep the zip"), _step(jobs["installer"], "Keep the installer")]
    assert [path for step in uploaded for path in step["with"]["path"].split()] == [f"Output/{name}" for name in ASSETS]
    # ... and the draft gets exactly those four.
    draft = _step(jobs["publish"], "Draft the release")["run"]
    assert "gh release create" in draft
    assert all(name in draft for name in ASSETS)
    assert draft.rstrip().endswith(" ".join(ASSETS))
    # The hashes are on the release page too, not only in the asset files.
    assert "--notes-file" in draft and "### SHA-256" in draft


@pytest.mark.parametrize(
    "files, sums, expected",
    [
        # A zip holding the build machine's settings would overwrite nothing
        # (the swap skips it), but the installer used to - and it leaks them.
        ({**_good_files(), "Data/settings.json": b"{}"}, None, "Data/settings.json must not ship"),
        ({**_good_files(), "Data/update_status.txt": b"ok"}, None, "Data/update_status.txt must not ship"),
        (_without("Vendor/"), None, "Vendor"),
        (_without("portablefix.ico"), None, "portablefix.ico is missing"),
        (_without("App/pfx.exe"), None, "App/pfx.exe is missing"),
        (_good_files(), sums_for({**_good_files(), "App/pfx.exe": b"other"}), "refuse this package: App/pfx.exe"),
        # Clients install any file the signed manifest lists; the release does not.
        ({**_good_files(), "App/version.dll": b"x"}, None, "App/version.dll must not ship"),
        # Signed (or rebuilt) after the manifest was generated.
        (_good_files(), sums_for({**_good_files(), "App/PortableFix.exe": b"unsigned"}), "refuse"),
        (_good_files(), sums_for(_good_files(), skip=("App/PortableFix.exe",)), "App/PortableFix.exe"),
        # Refused by the clients themselves since 1.17 (stage_update).
        (_good_files(), sums_for(_good_files(), skip=("Modules/m01_diagnostics/actions.yaml",)),
         "refuse this package: Modules/m01_diagnostics/actions.yaml is in the package but not in SHA256SUMS"),
    ],
    ids=["settings", "update-status", "no-vendor", "no-icon", "no-engine", "stale-engine", "extra-dll", "stale-sums", "no-exe-in-sums", "unlisted-file"],
)
def test_a_broken_zip_fails(tmp_path, capsys, files, sums, expected):
    zip_path = _release(tmp_path, files, sums=sums)

    assert verify_release.main(["--zip", str(zip_path)]) == 1
    assert expected in capsys.readouterr().err


def test_a_zip_with_two_top_level_folders_fails(tmp_path, capsys):
    zip_path = _release(tmp_path, extra_names={"Other\\readme.txt": b"x"})

    assert verify_release.main(["--zip", str(zip_path)]) == 1
    assert "more than one top-level folder" in capsys.readouterr().err


@pytest.mark.parametrize("sidecar_text, expected", [
    (None, "PortableFix-Portable.zip.sha256 is missing"),
    ("0" * 64 + "  PortableFix-Portable.zip\n", "PortableFix-Portable.zip.sha256 does not match"),
    ("", "PortableFix-Portable.zip.sha256 "),
])
def test_a_missing_or_wrong_sha256_file_fails(tmp_path, capsys, sidecar_text, expected):
    zip_path = _release(tmp_path, sidecar=False)
    if sidecar_text is not None:
        Path(str(zip_path) + ".sha256").write_bytes(sign_for_tests(sidecar_text.encode()))

    assert verify_release.main(["--zip", str(zip_path)]) == 1
    assert expected in capsys.readouterr().err


def test_an_unsigned_sha256_file_fails(tmp_path, capsys):
    zip_path = _release(tmp_path)
    sidecar = Path(str(zip_path) + ".sha256")
    sidecar.write_bytes(sidecar.read_bytes().split(b"ed25519:")[0])

    assert verify_release.main(["--zip", str(zip_path)]) == 1
    assert "PortableFix-Portable.zip.sha256 is not signed" in capsys.readouterr().err


@pytest.mark.parametrize(
    "files, sums, expected",
    [
        (_good_files(), sums_for({**_good_files(), "App/PortableFix.exe": b"unsigned"}),
         "App/PortableFix.exe changed after Data/SHA256SUMS was generated"),
        (_good_files(), sums_for(_good_files(), skip=("App/PortableFix.exe",)),
         "Data/SHA256SUMS does not list App/PortableFix.exe"),
        (_without("Vendor/"), None, "Vendor/ is missing or empty"),
        (_without("App/pfx.exe"), None, "App/pfx.exe is missing"),
        ({**_good_files(), "App/version.dll": b"x"}, None, "App/version.dll must not ship"),
        (_good_files(), sums_for({**_good_files(), "App/gone.dll": b"x"}),
         "App/gone.dll is listed in Data/SHA256SUMS but missing"),
        # The shipped app refuses a package whose signed manifest names no
        # version (it could be any older release under a newer tag).
        (_good_files(), sums_for(_good_files(), version=None), "Data/SHA256SUMS names no version"),
    ],
    ids=["stale-sums", "no-exe-in-sums", "no-vendor", "no-engine", "extra-dll", "listed-but-missing", "no-version"],
)
def test_a_broken_tree_fails(tmp_path, capsys, files, sums, expected):
    tree = _tree(tmp_path, files, sums=sums)

    assert verify_release.main(["--tree", str(tree)]) == 1
    assert expected in capsys.readouterr().err


def test_only_a_development_tree_may_lack_the_engine(tmp_path):
    tree = _tree(tmp_path, _without("App/pfx.exe"))

    assert verify_release.main(["--tree", str(tree), "--no-engine"]) == 0
    with pytest.raises(SystemExit):
        verify_release.main(["--tree", str(tree), "--no-engine", "--zip", str(_release(tmp_path))])


def test_signed_requires_the_release_keys_signature_on_the_trees_manifest(tmp_path, capsys):
    tree = _tree(tmp_path)
    sums = tree / "Data" / "SHA256SUMS"
    signed = sign_for_tests(sums.read_bytes())

    sums.write_bytes(signed)
    assert verify_release.main(["--tree", str(tree), "--signed"]) == 0
    # The hashes still match in both: only the signature is gone or wrong.
    for bad in (signed[: signed.rindex(b"ed25519:")], b"# changed\n" + signed):
        sums.write_bytes(bad)
        assert verify_release.main(["--tree", str(tree)]) == 0
        assert verify_release.main(["--tree", str(tree), "--signed"]) == 1
        assert "Data/SHA256SUMS is not signed" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        verify_release.main(["--zip", str(_release(tmp_path)), "--signed"])
    step = _step(_release_jobs()["installer"], "The tree matches the signed SHA256SUMS")
    assert step["run"] == "python scripts/verify_release.py --tree . --signed"


def test_a_tree_without_a_manifest_fails(tmp_path, capsys):
    tree = _tree(tmp_path)
    (tree / "Data" / "SHA256SUMS").unlink()

    assert verify_release.main(["--tree", str(tree)]) == 1
    assert "generate_sha256sums.py" in capsys.readouterr().err


def test_the_build_machines_own_data_files_do_not_fail_the_tree(tmp_path):
    # They are real on the build machine (the app runs from the repo too);
    # the zip and the installer take Data\ by allowlist, and --zip checks it.
    tree = _tree(tmp_path)
    (tree / "Data" / "settings.json").write_text("{}", encoding="utf-8")

    assert verify_release.main(["--tree", str(tree)]) == 0


# --- scripts/build.ps1 and the packaging scripts ---------------------------


def _powershell_or_skip() -> str:
    exe = os.environ.get("PORTABLEFIX_TEST_PWSH") or shutil.which("powershell") or shutil.which("pwsh")
    if not exe:
        pytest.skip("no PowerShell available")
    return exe


# The target is Windows PowerShell 5.1: pwsh parses ??, ?., ternaries and
# &&/|| that 5.1 rejects, so those are flagged explicitly.
_PARSE_CHECK = (
    "$t = $null; $e = $null; "
    "$ast = [System.Management.Automation.Language.Parser]::ParseFile($env:PF_PARSE_FILE, [ref]$t, [ref]$e); "
    "foreach ($x in @($e)) { if ($x) { Write-Output ('ERR ' + $x.Message) } }; "
    "$ps7 = @($t | Where-Object { [string]$_.Kind -in @('QuestionQuestion','QuestionQuestionEquals','QuestionDot','QuestionLBracket','AndAnd','OrOr') }); "
    "$ps7 += @($ast.FindAll({ param($n) $n.GetType().Name -in @('TernaryExpressionAst','PipelineChainAst') }, $true)); "
    "if ($ps7.Count) { Write-Output 'ERR PowerShell 7-only syntax' }; "
    "Write-Output PARSE_DONE"
)


@pytest.mark.parametrize("script", ["build.ps1", "build_release_zip.ps1", "install_cargo_auditable.ps1"])
def test_packaging_scripts_parse_on_windows_powershell(script):
    env = dict(os.environ, PF_PARSE_FILE=str(ROOT / "scripts" / script))
    result = subprocess.run(
        [_powershell_or_skip(), "-NoProfile", "-NonInteractive", "-Command", _PARSE_CHECK],
        env=env, capture_output=True, text=True, timeout=60,
    )
    assert "PARSE_DONE" in result.stdout, result.stderr
    assert [line for line in result.stdout.splitlines() if line.startswith("ERR")] == []


def test_build_refuses_a_tag_that_does_not_match_the_version_before_building():
    result = subprocess.run(
        [_powershell_or_skip(), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
         "-File", str(ROOT / "scripts" / "build.ps1"), "-Tag", "v0.0.0-not-this-version"],
        capture_output=True, text=True, timeout=120,
    )
    output = result.stdout + result.stderr
    assert result.returncode != 0
    assert "Version mismatch" in output
    assert "==> PyInstaller" not in output


def test_a_release_build_refuses_to_leave_out_the_engine():
    from portablefix.version import APP_VERSION

    result = subprocess.run(
        [_powershell_or_skip(), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
         "-File", str(ROOT / "scripts" / "build.ps1"), "-Tag", f"v{APP_VERSION}", "-Phase", "build", "-NoEngine"],
        capture_output=True, text=True, timeout=120,
    )
    assert result.returncode != 0
    assert "-NoEngine is for development builds only" in result.stdout + result.stderr


def test_version_py_and_the_installer_agree():
    # build.ps1 enforces it too; this catches a half-done bump on every run.
    from portablefix.version import APP_VERSION

    iss = (ROOT / "installer" / "PortableFix.iss").read_text(encoding="utf-8")
    assert re.search(r'#define\s+MyAppVersion\s+"([^"]+)"', iss).group(1) == APP_VERSION


def test_build_runs_its_steps_in_the_release_order():
    text = (ROOT / "scripts" / "build.ps1").read_text(encoding="utf-8")
    code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    steps = [
        "Version mismatch",
        "requirements-build.txt pins",
        "cargo auditable build --locked --release -p pfx",
        'check_exe_budget.py" "$distStage\\pfx.exe"',
        'Invoke-Signing "$distStage\\pfx.exe"',
        '"PyInstaller" {',
        'Invoke-Signing "$distStage\\PortableFix.exe"',
        "generate_sha256sums.py",
        'sign_release.py" "$root\\Data\\SHA256SUMS"',
        "verify_release.py\" --tree",
        "build_release_zip.ps1",
        'sign_release.py" "$zipPath.sha256"',
        "verify_release.py\" --zip",
        "/DMyAppVersion=$appVersion",
        'Invoke-Signing "$root\\Output\\PortableFix-Setup.exe"',
    ]
    positions = [code.index(step) for step in steps]
    assert positions == sorted(positions)


def test_the_build_pins_the_pyinstaller_it_checks():
    lines = (ROOT / "requirements-build.txt").read_text(encoding="utf-8").splitlines()
    assert "-r requirements.txt" in lines
    assert "pyinstaller==6.22.3" in lines
    # Its hooks run in the release's build job.
    assert any(re.fullmatch(r"pyinstaller-hooks-contrib==\d{4}\.\d+", line) for line in lines)


@pytest.mark.parametrize("workflow", ["release.yml", "tests.yml"])
def test_workflows_pin_third_party_code_the_signing_job_runs(workflow):
    # A tag like @v4 can be moved to any commit; the release workflow holds
    # the key every client trusts, so what runs there is pinned by SHA.
    text = (ROOT / ".github" / "workflows" / workflow).read_text(encoding="utf-8")
    uses = re.findall(r"^\s*(?:-\s*)?uses:\s*(\S+)", text, re.MULTILINE)
    assert uses
    for ref in uses:
        assert re.fullmatch(r"[\w./-]+@[0-9a-f]{40}", ref), ref
    for line in text.splitlines():
        if "choco install" in line:
            assert re.search(r"--version=\d+\.\d+\.\d+", line), line


def test_the_signing_key_secret_reaches_only_the_two_sign_steps():
    text = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    # Two references to the secret in the whole file (comments aside) ...
    code = chr(10).join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    assert code.count("secrets.") == 2
    assert code.count("secrets.PORTABLEFIX_RELEASE_SIGNING_KEY") == 2
    jobs = _release_jobs()
    # ... each in the env of a step that runs sign_release.py and nothing of
    # the build (review S4: never next to PyInstaller or Inno Setup).
    assert all("env" not in job for job in jobs.values())
    signing = [_step(jobs["sign"], "Sign SHA256SUMS"), _step(jobs["sign"], "Sign the zip's .sha256")]
    for step in signing:
        assert "secrets.PORTABLEFIX_RELEASE_SIGNING_KEY" in str(step["env"])
        assert "sign_release.py" in step["run"]
        assert "build.ps1" not in step["run"] and "pip" not in step["run"]
    for name, job in jobs.items():
        for step in job["steps"]:
            if not any(step is s for s in signing):
                assert "secrets." not in str(step), (name, step.get("name"))


def test_the_signing_job_runs_no_third_party_code_but_pynacl():
    # Review M6: PyInstaller, its hooks and Chocolatey run as administrator,
    # so the key is used on a machine none of them ever touched.
    job = _release_jobs()["sign"]
    text = str(job)
    assert [step["run"] for step in job["steps"] if "pip" in step.get("run", "")] == [
        "pip install --require-hashes --only-binary :all: -r requirements-sign.lock"]
    assert "choco" not in text and "-Phase build" not in text and "-Phase installer" not in text
    assert {step["uses"].split("@")[0] for step in job["steps"] if "uses" in step} == {
        "actions/checkout", "actions/setup-python", "actions/download-artifact", "actions/upload-artifact"}
    assert "cargo" not in text and "rustup" not in text and "-Phase engine" not in text
    # It takes over the two exes alone and hashes its own checkout.
    names = [step.get("name") for step in job["steps"]]
    assert _step(_release_jobs()["build"], "Hand over the exe")["with"]["path"] == "App/PortableFix.exe"
    assert _step(_release_jobs()["engine"], "Hand over pfx.exe")["with"]["path"] == "App/pfx.exe"
    # pfx.exe never lands in App\ straight from its artifact, and is copied last.
    assert _step(job, "Get pfx.exe")["with"]["path"] == "${{ runner.temp }}/engine"
    order = ["Get the exe", "Take pfx.exe from the engine job alone", "Write SHA256SUMS", "Sign SHA256SUMS"]
    assert [names.index(name) for name in order] == sorted(names.index(name) for name in order)


def test_the_scripts_the_signing_job_runs_need_only_pynacl():
    code = (
        "import sys; sys.path.insert(0, sys.argv[1])\n"
        "import scripts.generate_sha256sums, scripts.verify_release, scripts.sign_release\n"
        "print(sorted({m.split('.')[0] for m in sys.modules} & {'PySide6', 'shiboken6', 'yaml', 'clr', 'win32api', 'PyInstaller'}))"
    )
    result = subprocess.run([sys.executable, "-c", code, str(ROOT)], capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "[]"


def test_the_release_jobs_hold_only_the_permissions_they_use():
    import yaml

    text = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert yaml.safe_load(text)["permissions"] == {}
    jobs = _release_jobs()
    assert jobs["publish"]["permissions"] == {"contents": "write"}
    assert jobs["attest"]["permissions"] == {"id-token": "write", "attestations": "write"}
    # Only the attesting job may mint tokens or write attestations.
    assert jobs["sign"]["permissions"] == jobs["installer"]["permissions"] == jobs["engine"]["permissions"] == {"contents": "read"}
    for name in ("build", "publish"):
        assert not {"id-token", "attestations"} & set(jobs[name]["permissions"])
    # The job that runs build code never creates the release, and the job that
    # creates it never runs a build.
    assert "gh release create" not in str([jobs["engine"], jobs["build"], jobs["sign"], jobs["installer"]])
    assert "build.ps1" not in str(jobs["publish"]) + str(jobs["attest"])
    assert not any("checkout" in step.get("uses", "") for step in jobs["publish"]["steps"] + jobs["attest"]["steps"])


def test_the_release_jobs_hand_the_assets_over_in_order():
    jobs = _release_jobs()
    assert "needs" not in jobs["build"]
    assert jobs["sign"]["needs"] == ["build", "engine"]
    assert jobs["installer"]["needs"] == "sign"
    assert jobs["attest"]["needs"] == ["sign", "installer"]
    # A failed attestation stops the draft.
    assert set(jobs["publish"]["needs"]) == {"sign", "installer", "attest"}
    handovers = [
        ("build", "Hand over the exe", "sign", "Get the exe", "App"),
        ("engine", "Hand over pfx.exe", "sign", "Get pfx.exe", "${{ runner.temp }}/engine"),
        ("sign", "Hand over the signed tree", "installer", "Get the signed tree", "."),
        ("sign", "Hand over the signed tree", "attest", "Get the signed tree", "tree"),
        ("sign", "Keep the zip", "installer", "Get the zip", "Output"),
        ("sign", "Keep the zip", "attest", "Get the zip", "Output"),
        ("sign", "Keep the zip", "publish", "Get the zip", "Output"),
        ("installer", "Keep the installer", "attest", "Get the installer", "Output"),
        ("installer", "Keep the installer", "publish", "Get the installer", "Output"),
    ]
    downloads = [step for job in jobs.values() for step in job["steps"] if "download-artifact@" in step.get("uses", "")]
    assert len(downloads) == len(handovers)
    for source, sent, target, got, path in handovers:
        upload, download = _step(jobs[source], sent), _step(jobs[target], got)
        # By id, not by name: any job's code can replace an artifact under its
        # name. An expression that names nothing is empty, and an empty id
        # downloads every artifact - so each link of the chain is checked.
        output = upload["id"]
        assert jobs[source]["outputs"][output] == f"${{{{ steps.{output}.outputs.artifact-id }}}}"
        assert source in jobs[target]["needs"]
        assert download["uses"].startswith("actions/download-artifact@")
        assert download["with"] == {"artifact-ids": f"${{{{ needs.{source}.outputs.{output} }}}}", "path": path}


def test_the_release_attests_the_zip_the_installer_and_the_engine():
    step = _step(_release_jobs()["attest"], "Attest build provenance")
    assert step["uses"].startswith("actions/attest-build-provenance@")
    assert step["with"]["subject-path"].split() == [
        "Output/PortableFix-Portable.zip",
        "Output/PortableFix-Setup.exe",
        "tree/App/pfx.exe",
    ]


def test_the_build_keeps_every_release_guard():
    jobs = _release_jobs()
    build = jobs["build"]
    assert build["if"] == jobs["engine"]["if"] == "github.ref == 'refs/heads/main'"
    assert '"tests.yml", "rust.yml"' in _step(build, "Tests passed for this commit")["run"]
    names = [step.get("name") for step in build["steps"]]
    assert names.index("Tests passed for this commit") < names.index("Build the app (no key)")
    assert names.index("The tag is new") < names.index("Build the app (no key)")
    # Review L5: "1.24.0" would pass as new next to v1.24.0.
    assert r"-cnotmatch '\Av[0-9]+\.[0-9]+\.[0-9]+\z'" in _step(build, "The tag is new")["run"]
    for job, order in {
        "sign": ["Sign SHA256SUMS", "Build the zip (no key)", "Sign the zip's .sha256", "Keep the zip"],
        "installer": ["Install the pinned Inno Setup", "The tree matches the signed SHA256SUMS",
                      "Verify the zip and build the installer (no key)", "Checksum the installer", "Keep the installer"],
    }.items():
        names = [step.get("name") for step in jobs[job]["steps"]]
        assert [names.index(n) for n in order] == sorted(names.index(n) for n in order)
    for job, phase in {"engine": "engine", "build": "build", "sign": "zip", "installer": "installer"}.items():
        assert f"-Phase {phase}" in str(jobs[job]["steps"])
    assert "--draft" in _step(jobs["publish"], "Draft the release")["run"]


def test_a_build_phase_refuses_to_run_with_the_signing_key_set():
    # Review S4: the phases run PyInstaller and Inno Setup; the key belongs
    # only to the sign_release.py steps between them.
    from portablefix.signing import KEY_ENV_VAR

    result = subprocess.run(
        [_powershell_or_skip(), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
         "-File", str(ROOT / "scripts" / "build.ps1"), "-Phase", "build"],
        capture_output=True, text=True, timeout=120, env=dict(os.environ, **{KEY_ENV_VAR: "AAAA"}),
    )
    output = result.stdout + result.stderr
    assert result.returncode != 0
    assert KEY_ENV_VAR in output
    assert "==> PyInstaller" not in output


def test_a_release_build_refuses_to_start_without_the_signing_key():
    from portablefix.signing import KEY_ENV_VAR
    from portablefix.version import APP_VERSION

    env = {k: v for k, v in os.environ.items() if k != KEY_ENV_VAR}
    result = subprocess.run(
        [_powershell_or_skip(), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
         "-File", str(ROOT / "scripts" / "build.ps1"), "-Tag", f"v{APP_VERSION}"],
        capture_output=True, text=True, timeout=120, env=env,
    )
    output = result.stdout + result.stderr
    assert result.returncode != 0
    assert KEY_ENV_VAR in output
    assert "==> PyInstaller" not in output
