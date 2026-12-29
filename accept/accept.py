"""Acceptance of a release's real files on a throwaway runner. Branch test/accept-1.27.0 only.

    python accept/accept.py <scenario> <new assets dir> <old assets dir> <out dir>
"""
import ctypes
import datetime
import glob
import hashlib
import http.server
import json
import os
import re
import shutil
import socket
import ssl
import subprocess
import sys
import threading
import time
import traceback
import urllib.parse
import urllib.request
import winreg
import zipfile
from pathlib import Path

import psutil
import win32con
import win32gui
import win32process
import win32security
import yaml
from PIL import ImageGrab
from pywinauto import Desktop

(SCENARIO, OLDV), NEW, OLD, OUT = sys.argv[1].split("@"), *(Path(p).resolve() for p in sys.argv[2:5])
OUT.mkdir(parents=True, exist_ok=True)
WORK = Path(r"C:\pfa")
WORK.mkdir(exist_ok=True)
ZIP_NEW, ZIP_OLD = NEW / "PortableFix-Portable.zip", OLD / "PortableFix-Portable.zip"
REPO = Path(__file__).resolve().parent.parent
HOSTILE = "Jano’s PF [2024] ľščť"
VERSION = "1.27.0"
RESULTS = []
NOT_TESTED = object()
PS = r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"


def log(*args):
    print(time.strftime("%H:%M:%S"), *args, flush=True)


def check(name, ok, detail=""):
    """ok: NOT_TESTED, or a truth value; None is a failure (a window that never came)."""
    state = "not tested" if ok is NOT_TESTED else "passed" if ok else "FAILED"
    RESULTS.append({"name": name, "state": state, "detail": str(detail)[:1500]})
    log(f"[{state}] {name}", "" if ok else str(detail)[:6000])
    return ok is not NOT_TESTED and bool(ok)


# --- GitHub and the report relay, on this PC ---------------------------------
# The hosts file sends their names here, so the released app's own update check, download and
# "Send report" run against the draft's files and nothing ever reaches the real ones.

RELAY = "portablefix-report-relay.portablefix.workers.dev"
HOSTS = Path(r"C:\Windows\System32\drivers\etc\hosts")


class GitHub:
    release, files, relay_status = None, {}, 201
    requests, posts = [], []

    @classmethod
    def serve(cls, version, files=None, notes=None):
        base = f"https://github.com/vxkShelby/portableFixer/releases/download/v{version}/"
        cls.files = files or {n: NEW / n for n in ("PortableFix-Portable.zip", "PortableFix-Portable.zip.sha256")}
        body = (NEW / "body.md").read_text(encoding="utf-8") if notes is None else notes
        cls.release = {"tag_name": f"v{version}", "body": body,
                       "assets": [{"name": n, "browser_download_url": base + n} for n in cls.files]}


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, code, data=b"", kind="application/octet-stream"):
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        host = self.headers.get("Host", "").split(":")[0]
        GitHub.requests.append((host, self.path))
        log("GET", host, self.path[:200])
        name = self.path.rsplit("/", 1)[-1]
        if host == "api.github.com" and self.path.endswith("/releases/latest") and GitHub.release:
            self.reply(200, json.dumps(GitHub.release).encode(), "application/json")
        elif host == "github.com" and "/releases/download/" in self.path and name in GitHub.files:
            self.reply(200, Path(GitHub.files[name]).read_bytes())
        else:
            self.reply(404)

    def do_POST(self):
        data = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        GitHub.posts.append((self.headers.get("Host"), dict(self.headers), data))
        log("POST", self.headers.get("Host"), len(data), "->", GitHub.relay_status)
        self.reply(GitHub.relay_status)


def intercept():
    """Returns what undoes it."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
    names = ["api.github.com", "github.com", RELAY]
    now = datetime.datetime.now(datetime.timezone.utc)

    def cert(subject, key, issuer, signer, extensions):
        b = (x509.CertificateBuilder().subject_name(subject).issuer_name(issuer).public_key(key.public_key())
             .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(days=1))
             .not_valid_after(now + datetime.timedelta(days=2))
             .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), False)
             .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(signer.public_key()), False))
        for extension, critical in extensions:
            b = b.add_extension(extension, critical)
        return b.sign(signer, hashes.SHA256()).public_bytes(serialization.Encoding.PEM)
    ca_key, key = ec.generate_private_key(ec.SECP256R1()), ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "PortableFix acceptance, throwaway runner")])
    usage = dict.fromkeys(("content_commitment", "key_encipherment", "data_encipherment", "key_agreement", "encipher_only", "decipher_only"), False)
    ca = cert(ca_name, ca_key, ca_name, ca_key, [(x509.BasicConstraints(True, None), True),
              (x509.KeyUsage(digital_signature=True, key_cert_sign=True, crl_sign=True, **usage), True)])
    leaf = cert(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "github.com")]), key, ca_name, ca_key,
                [(x509.SubjectAlternativeName([x509.DNSName(n) for n in names]), False),
                 (x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), False)])
    (WORK / "ca.cer").write_bytes(ca)
    (WORK / "leaf.pem").write_bytes(leaf + key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                             serialization.NoEncryption()))
    subprocess.run(["certutil", "-addstore", "-f", "Root", str(WORK / "ca.cer")], check=True, capture_output=True)
    subprocess.run(["net", "stop", "W3SVC"], capture_output=True)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 443), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(WORK / "leaf.pem")
    server.socket = context.wrap_socket(server.socket, server_side=True, do_handshake_on_connect=False)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    before = HOSTS.read_bytes()
    HOSTS.write_bytes(before + b"".join(f"\r\n127.0.0.1 {n}".encode() for n in names) + b"\r\n")
    subprocess.run(["ipconfig", "/flushdns"], capture_output=True)
    got = {n: sorted({a[4][0] for a in socket.getaddrinfo(n, 443)}) for n in names}
    if any(v != ["127.0.0.1"] for v in got.values()):
        raise RuntimeError(f"not sent to this PC: {got}")
    GitHub.serve("0.0.1", notes="")
    with urllib.request.urlopen("https://api.github.com/repos/vxkShelby/portableFixer/releases/latest", timeout=10) as r:
        assert json.load(r)["tag_name"] == "v0.0.1"
    GitHub.release = None
    GitHub.requests.clear()
    return lambda: HOSTS.write_bytes(before)


# --- processes -------------------------------------------------------------

def lua_token():
    """This user without administrator rights: what UAC gives a program that was
    not started as administrator (admin groups deny-only, medium integrity)."""
    me = win32security.OpenProcessToken(win32process.GetCurrentProcess(), win32con.MAXIMUM_ALLOWED)
    token = win32security.CreateRestrictedToken(me, 4, None, None, None)  # LUA_TOKEN
    user = win32security.GetTokenInformation(me, win32security.TokenUser)[0]
    medium = win32security.ConvertStringSidToSid("S-1-16-8192")
    win32security.SetTokenInformation(token, win32security.TokenIntegrityLevel, (medium, 0x20))
    win32security.SetTokenInformation(token, win32security.TokenOwner, user)
    acl = win32security.ACL()
    for sid in (user, win32security.ConvertStringSidToSid("S-1-5-18")):
        acl.AddAccessAllowedAce(win32security.ACL_REVISION, 0x10000000, sid)
    win32security.SetTokenInformation(token, win32security.TokenDefaultDacl, acl)
    return token


def start(argv, lua=False, env=None, cwd=None, output=None):
    """Starts argv and returns its psutil.Process."""
    full = {k: v for k, v in os.environ.items() if k.upper() not in ("PSMODULEANALYSISCACHEPATH", "PSMODULEPATH")}
    full.update(env or {})
    line = argv if isinstance(argv, str) else subprocess.list2cmdline([str(a) for a in argv])
    handle = open(output, "wb") if output else subprocess.DEVNULL
    if not lua:
        p = subprocess.Popen(line, env=full, cwd=cwd, stdin=subprocess.DEVNULL, stdout=handle, stderr=handle)
        return p
    import msvcrt
    import win32api
    info = win32process.STARTUPINFO()
    inherit = False
    if output:
        h = msvcrt.get_osfhandle(handle.fileno())
        win32api.SetHandleInformation(h, 1, 1)
        info.dwFlags |= win32con.STARTF_USESTDHANDLES
        info.hStdOutput = info.hStdError = h
        inherit = True
    hp, ht, pid, _ = win32process.CreateProcessAsUser(
        lua_token(), None, line, None, None, inherit, win32con.CREATE_UNICODE_ENVIRONMENT, full, cwd, info)

    class P:
        def __init__(self):
            self.pid, self.returncode = pid, None

        def wait(self, timeout=None):
            import win32event
            if win32event.WaitForSingleObject(hp, int((timeout or 1e6) * 1000)):
                raise subprocess.TimeoutExpired(line, timeout)
            self.returncode = win32process.GetExitCodeProcess(hp)
            return self.returncode

        def kill(self):
            win32process.TerminateProcess(hp, 1)
    return P()


_n = 0


def run(argv, lua=False, env=None, cwd=None, timeout=300):
    """(exit code, output). A windowed exe writes to a redirected stdout."""
    global _n
    _n += 1
    path = OUT / f"cmd{_n:03}.txt"
    log("run" + (" (not elevated)" if lua else ""), argv if isinstance(argv, str) else [str(a) for a in argv])
    p = start(argv, lua, env, cwd, path)
    try:
        code = p.wait(timeout)
    except subprocess.TimeoutExpired:
        p.kill()
        code = "timeout"
    text = path.read_bytes().decode("utf-8", "replace").replace("\r\n", "\n")
    log("  exit", code, "|", text[-300:].replace("\n", " / "))
    return code, text


def ps(script, timeout=600):
    r = subprocess.run([PS, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
                       capture_output=True, text=True, timeout=timeout, errors="replace", stdin=subprocess.DEVNULL,
                       env={k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"})
    return r.returncode, (r.stdout + r.stderr).strip()


class Watch:
    """The command lines of processes named `name` seen while it is open."""

    def __init__(self, name):
        self.name, self.seen, self._stop = name, {}, False

    def __enter__(self):
        def loop():
            while not self._stop:
                for p in psutil.process_iter(["name", "pid"]):
                    if (p.info["name"] or "").lower() == self.name and p.info["pid"] not in self.seen:
                        try:
                            self.seen[p.info["pid"]] = p.exe()
                        except psutil.Error:
                            pass
                time.sleep(0.1)
        self._thread = threading.Thread(target=loop, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *_):
        self._stop = True
        self._thread.join()


def app_pids(root):
    root = os.path.normcase(str(root))
    found = []
    for p in psutil.process_iter(["pid", "name"]):
        if (p.info["name"] or "").lower() == "portablefix.exe":
            try:
                if os.path.normcase(p.exe()).startswith(root):
                    found.append(p.info["pid"])
            except psutil.Error:
                pass
    return found


# --- windows ---------------------------------------------------------------

def windows(root):
    pids, found = set(app_pids(root)), []

    def each(hwnd, _):
        try:
            if not (win32gui.IsWindowVisible(hwnd) and win32process.GetWindowThreadProcessId(hwnd)[1] in pids):
                return True
            rect = win32gui.GetWindowRect(hwnd)
            if rect[2] - rect[0] > 60 and rect[3] - rect[1] > 60:
                found.append(hwnd)
        except win32gui.error:  # gone meanwhile
            pass
        return True
    win32gui.EnumWindows(each, None)
    return found


def answers(hwnd):
    """Its thread handles messages: UI Automation is not let into a window still being built."""
    try:
        win32gui.SendMessageTimeout(hwnd, win32con.WM_NULL, 0, 0, win32con.SMTO_ABORTIFHUNG, 3000)
        return True
    except win32gui.error:
        return False


def controls(hwnd):
    """[(type, name, wrapper)] of a window; [] when it went away meanwhile."""
    if not answers(hwnd):
        return []
    try:
        return [(c.element_info.control_type, c.element_info.name or "", c)
                for c in Desktop(backend="uia").window(handle=hwnd).descendants()]
    except Exception:
        return []


def press(control):
    try:
        control.invoke()
    except Exception:
        control.click_input()


def shot(name):
    try:
        ImageGrab.grab(all_screens=True).save(OUT / f"{name}.png")
    except Exception as exc:
        log("no screenshot:", exc)


def texts(hwnd):
    """[] for a window without any control yet: not a dialog somebody could read."""
    names = [n for _, n, _ in controls(hwnd) if n]
    return [win32gui.GetWindowText(hwnd)] + names if names else []


def is_main(hwnd):
    try:
        r = win32gui.GetWindowRect(hwnd)
    except win32gui.error:
        return False
    return win32gui.GetWindow(hwnd, win32con.GW_OWNER) == 0 and r[2] - r[0] > 700 and r[3] - r[1] > 450


def wait_main(root, seconds=120):
    """(main window, [texts of dialogs that opened and were closed])."""
    said, end = [], time.time() + seconds
    while time.time() < end:
        found = windows(root)
        if [h for h in found if not is_main(h)]:
            time.sleep(3)  # a window that is just being built or closed is no dialog
            found = [h for h in windows(root) if h in found]
        dialogs = [h for h in found if not is_main(h)]
        for h in dialogs:
            text = texts(h)
            if text and text not in said:
                said.append(text)
                shot(f"dialog_{time.strftime('%H%M%S')}")
                log("dialog:", text)
            for kind, name, c in controls(h):
                if kind == "Button" and name.replace("&", "") in ("OK", "Skip", "Preskočiť", "Close"):
                    press(c)
                    break
        main = [h for h in found if is_main(h)]
        if main and not dialogs:
            time.sleep(4)  # the integrity check answers after the window is there
            if not [h for h in windows(root) if not is_main(h)]:
                return main[0], said
        time.sleep(0.5)
    shot(f"no_window_{time.strftime('%H%M%S')}")
    log("NO MAIN WINDOW, processes:", app_pids(root))
    evidence("")
    return None, said


def close(root, seconds=120):
    end = time.time() + seconds
    while app_pids(root) and time.time() < end:
        for h in windows(root):
            if is_main(h):
                win32gui.PostMessage(h, win32con.WM_CLOSE, 0, 0)
        time.sleep(1)
    left = app_pids(root)
    for pid in left:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True)
    return not left


# --- installs --------------------------------------------------------------

def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def tree(root, tops):
    root, found = Path(root), {}
    for top in tops:
        for p in ([root / top] if (root / top).is_file() else sorted((root / top).rglob("*"))):
            if p.is_file():
                found[p.relative_to(root).as_posix()] = sha(p)
    return found


def zip_tree(path):
    with zipfile.ZipFile(path) as z:
        return {n.replace("\\", "/").split("/", 1)[1]: hashlib.sha256(z.read(n)).hexdigest()
                for n in z.namelist() if not n.endswith(("/", "\\"))}


FILES = {ZIP_NEW: zip_tree(ZIP_NEW), ZIP_OLD: zip_tree(ZIP_OLD)}
BODY = ("App/", "Modules/", "Vendor/")


def is_release(root, zip_path):
    """[] when App, Modules, Vendor and the shipped single files are that release's, byte for byte."""
    want = FILES[zip_path]
    have = tree(root, ["App", "Modules", "Vendor"])
    body = {k: v for k, v in want.items() if k.startswith(BODY)}
    diff = [k for k in body.keys() | have.keys() if body.get(k) != have.get(k)]
    for k, v in want.items():
        if not k.startswith(BODY) and k in ("Data/SHA256SUMS", "PortableFix.cmd", "portablefix.ico"):
            if not (Path(root) / k).is_file() or sha(Path(root) / k) != v:
                diff.append(k)
    return sorted(diff)


def unpack(zip_path, parent, name="PortableFix"):
    parent.mkdir(parents=True, exist_ok=True)
    tmp = parent / "_x"
    with zipfile.ZipFile(zip_path) as z:
        for i in z.infolist():
            i.filename = i.filename.replace("\\", "/")
            z.extract(i, tmp)
    root = parent / name
    (tmp / "PortableFix").rename(root)
    tmp.rmdir()
    return root


SETTINGS = {
    "language": "en", "dry_run": False, "winget_ignored_ids": ["Acme.Editor"],
    "winget_updated_unknown": {"Acme.Player": "2.0"}, "winget_auto_check_minutes": 0,
    "custom_presets": {"Moja sada ’1": ["os_info", "volumes", "sec_uac_status"]}, "technician_name": "Ján Vzorový",
    "quiet_mode": True, "redact_for_client": True, "branding_company": "Vzorový servis s.r.o.",
    "branding_company_id": "IČO 00000000", "branding_contact": "servis@example.com", "sysinfo_collapsed": False,
    "first_run_seen": True, "home_mode": False, "theme": "dark",
}


def settings(root, **more):
    path = Path(root) / "Data" / "settings.json"
    path.write_text(json.dumps({**SETTINGS, **more}), encoding="utf-8")


def fill_state(root, lua):
    """Settings, a preset, reports and undo as somebody who used 1.25.0 has them: a real live run
    of 1.25.0, and a visit with undo.ps1 made by v1.23.0's code (tests/fixtures/state_1x)."""
    # From 1.26 on "Apply changes" stays on, on the PC it was last used on.
    settings(root, **({} if OLDV == "1.25.0" else {"last_host": socket.gethostname()}))
    for name in ("Backups", "Logs", "Reports"):
        shutil.copytree(REPO / "tests/fixtures/state_1x/v1.23.0" / name, Path(root) / name, dirs_exist_ok=True)
    code, text = run([Path(root) / "App/PortableFix.exe", "--preset", "Moja sada ’1", "--live"], lua=lua, cwd=str(root))
    if code not in (0, 2):
        raise RuntimeError(f"{OLDV} could not make its own state: {code} {text}")
    return {k: v for k, v in tree(root, ["Backups", "Logs", "Reports"]).items() if not k.endswith(".gitkeep")}


def update_logs(tag):
    for src in [Path(os.environ["TEMP"]) / "PortableFixUpdate", *Path(r"C:\Windows\Temp").glob("PortableFixUpdateLog-*")]:
        if src.exists():
            shutil.copytree(src, OUT / "updatelogs" / tag / src.name, dirs_exist_ok=True)


def find_button(root, *names, seconds=60):
    _, b = button(root, *names, seconds=seconds)
    if b is None:
        shot(f"no_button_{time.strftime('%H%M%S')}")
        for h in windows(root):
            dump(h, f"no_button_{h}")
        raise RuntimeError(f"no button {names}")
    return b


def update_dialog(root):
    for h in windows(root):
        if not is_main(h):
            text = texts(h)
            if "Download update" in text:
                for kind, _, c in controls(h):
                    if kind in ("Edit", "Document"):
                        try:
                            text.append(c.get_value())
                        except Exception:
                            text.append(c.window_text())
                return text
    return []


def open_update_details(root):
    """The window as started, its own update check, "Update": the dialog's texts."""
    main, said = wait_main(root)
    if not main or said:
        raise RuntimeError(f"no clean window: {main} {said}")
    press(find_button(root, "Details…", "Update PortableFix"))
    end = time.time() + 30
    while time.time() < end:
        text = update_dialog(root)
        if text:
            shot(f"update_dialog_{time.strftime('%H%M%S')}")
            return main, text
        time.sleep(0.5)
    raise RuntimeError("no update dialog")


def begin_update(root, lua):
    """The old version updates itself as a user's does: its own check, download, signature
    check, staging and question - GitHub's answers come from the draft's files."""
    GitHub.serve(VERSION)
    path = Path(root) / "Data" / "settings.json"
    path.write_text(json.dumps({**json.loads(path.read_text(encoding="utf-8")), "quiet_mode": False}), encoding="utf-8")
    start(f'C:\\Windows\\System32\\cmd.exe /d /c ""{Path(root) / "PortableFix.cmd"}""', lua=lua, cwd=r"C:\Windows")
    _, said = open_update_details(root)
    log(OLDV, "offers:", said)
    if not any(VERSION in t for t in said):
        raise RuntimeError(f"the dialog does not name {VERSION}: {said}")
    press(find_button(root, "Download update"))
    press(find_button(root, "Restart and update", seconds=300))
    return [said]


def use(tag, root, lua):
    """The app at root as a user has it: every module loads, pfx.exe works."""
    exe, pfx = Path(root) / "App/PortableFix.exe", Path(root) / "App/pfx.exe"
    code, text = run([exe, "--list-actions", "--json", "--language", "en"], lua=lua, cwd=str(root))
    try:
        data = json.loads(text)
    except ValueError:
        data = {}
    loaded = {a["module"] for a in data.get("actions", [])}
    want = set()
    for path in (Path(root) / "Modules").glob("*/actions.yaml"):
        want.add(yaml.safe_load(path.read_text(encoding="utf-8")).get("module_id", path.parent.name))
    check(f"{tag}: every built-in module loads", code == 0 and loaded == want and want and not data.get("messages") or
          (code == 0 and loaded == want and bool(want) and not [m for m in data["messages"] if "not loaded" in m]),
          f"exit {code}, missing {want - loaded}, extra {loaded - want}, {data.get('messages', text)[:3]}")
    code, text = run([pfx, "verify"], lua=lua, cwd=str(root))
    code2, text2 = run([pfx, "check", "tune_foreground_priority"], lua=lua, cwd=str(root))
    check(f"{tag}: App\\pfx.exe works", code == 0 and re.search(r"APPLIED|UNKNOWN", text2), f"{code} {text[-500:]} / {code2} {text2[-500:]}")
    with Watch("pfx.exe") as seen:
        code, text = run([exe, "--preset", "Moja sada ’1", "--live"], lua=lua, cwd=str(root))
    check(f"{tag}: a SAFE batch runs through a copy of pfx.exe", code in (0, 2) and seen.seen and "cannot be used" not in text
          and text.count(": OK") == 3, f"{code} {seen.seen} {text[-1500:]}")
    return data


def update(tag, root, lua, before=None):
    root = Path(root)
    state = before or fill_state(root, lua)
    begin_update(root, lua)
    end = time.time() + 240
    exe, new = root / "App/PortableFix.exe", FILES[ZIP_NEW]["App/PortableFix.exe"]
    while time.time() < end:
        try:
            if sha(exe) == new:
                break
        except OSError:
            pass  # being replaced
        time.sleep(1)
    main, said = wait_main(root, 180)
    shot(f"updated_{re.sub(r'[^A-Za-z0-9]+', '_', tag)}")
    check(f"{tag}: the updated app starts again by itself, no warning", main and not said, f"window {main}, dialogs {said}")
    shut = close(root)
    time.sleep(3)
    end = time.time() + 60
    while time.time() < end and any((root / n).exists() for n in ("_update_stage", "App.old", "Modules.old", "Vendor.old")):
        time.sleep(1)
    left = [p.name for p in root.iterdir() if p.name == "_update_stage" or p.name.endswith((".old", ".failed"))]
    diff = is_release(root, ZIP_NEW)
    check(f"{tag}: the files are the draft's, nothing left over", not diff and not left and shut, f"different {diff[:10]}, left {left}, closed {shut}")
    now = {k: v for k, v in tree(root, ["Backups", "Logs", "Reports"]).items()}
    lost = [k for k, v in state.items() if now.get(k) != v]
    check(f"{tag}: reports, logs and undo survive", not lost and any("undo.ps1" in k for k in state), f"changed or gone: {lost}")
    have = json.loads((root / "Data/settings.json").read_text(encoding="utf-8"))
    changed = {k: have.get(k) for k, v in {**SETTINGS, "quiet_mode": False}.items() if k != "dry_run" and have.get(k) != v}
    preview = OLDV == "1.25.0"
    check(f"{tag}: settings and presets survive, {'first start in preview' if preview else 'the mode stays on the same PC'}",
          not changed and have.get("dry_run") is preview,
          f"changed {changed}, dry_run {have.get('dry_run')}")
    update_logs(re.sub(r"[^A-Za-z0-9]+", "_", tag))
    use(tag, root, lua)


def disk(letter, fs, mb=900):
    vhd = WORK / f"{letter}.vhd"
    script = WORK / "dp.txt"
    script.write_text(f"create vdisk file={vhd} maximum={mb} type=expandable\nselect vdisk file={vhd}\nattach vdisk\n"
                      f"create partition primary\nformat fs={fs} quick label=PFTEST\nassign letter={letter}\n")
    r = subprocess.run(["diskpart", "/s", str(script)], capture_output=True, text=True)
    for _ in range(30):
        if os.path.exists(f"{letter}:\\"):
            break
        time.sleep(1)
    got = ps(f"(Get-Volume -DriveLetter {letter}).FileSystem")[1]
    if got.upper() != fs.upper():
        raise RuntimeError(f"no {fs} disk: {got} {r.stdout}")
    if fs == "ntfs":
        subprocess.run(["icacls", f"{letter}:\\", "/grant", "*S-1-5-32-545:(OI)(CI)M"], capture_output=True)
    return Path(f"{letter}:\\")


def eject(letter):
    script = WORK / "dp.txt"
    script.write_text(f"select vdisk file={WORK / (letter + '.vhd')}\ndetach vdisk\n")
    subprocess.run(["diskpart", "/s", str(script)], capture_output=True)


def evidence(tag):
    """Why a program ended by itself: Windows' own error events and the app's crash.log files."""
    print(ps("Get-WinEvent -FilterHashtable @{LogName='Application'; Id=1000,1001,1026} -MaxEvents 5 -EA SilentlyContinue | Format-List TimeCreated,Message")[1])
    for base in (WORK, Path(os.environ["LOCALAPPDATA"]) / "Programs/PortableFix", Path(os.environ["ProgramFiles"]) / "PortableFix",
                 *(Path(f"{d}:/") for d in "NRS" if os.path.exists(f"{d}:/"))):
        for path in base.rglob("*crash*.log"):
            print("---", path, path.read_text(encoding="utf-8", errors="replace")[-3000:])


def attempt(tag, func, *args):
    try:
        return func(tag, *args)
    except Exception as exc:
        shot(f"error_{re.sub(r'[^A-Za-z0-9]+', '_', tag)}")
        update_logs("error_" + re.sub(r"[^A-Za-z0-9]+", "_", tag))
        traceback.print_exc()
        evidence(tag)
        check(f"{tag}: ran to its end", False, repr(exc))
    finally:
        for p in psutil.process_iter(["name", "pid"]):
            if (p.info["name"] or "").lower() in ("portablefix.exe", "pfx.exe"):
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.info["pid"])], capture_output=True)


# --- scenarios -------------------------------------------------------------

def token_facts():
    probe = "import ctypes,os;print(ctypes.windll.shell32.IsUserAnAdmin());" \
            "\ntry:\n open(r'C:\\Windows\\pfa_probe.txt','w');print('can write')\nexcept OSError: print('denied')"
    path = WORK / "probe.py"
    path.write_text(probe)
    _, elevated = run([sys.executable, path])
    _, limited = run([sys.executable, path], lua=True)
    ok = elevated.split()[:1] == ["1"] and limited.split() == ["0", "denied"]
    check("harness: 'not elevated' has no administrator rights", ok, f"{elevated} / {limited}")


def portable(fs):
    letter = {"ntfs": "N", "fat32": "R", "exfat": "S"}[fs]
    volume = disk(letter, fs)
    for lua in (True, False):
        def one(tag):
            root = unpack(ZIP_OLD, volume / ("u" if lua else "a"), HOSTILE)
            update(tag, root, lua)
        attempt(f"{OLDV} portable on {fs.upper()}, {'not elevated' if lua else 'as administrator'}", one)


def setup_install(tag, all_users, lua_setup, lua_update):
    target = Path(os.environ["ProgramFiles"] if all_users else os.path.join(os.environ["LOCALAPPDATA"], "Programs")) / "PortableFix"
    code, _ = run([OLD / "PortableFix-Setup.exe", "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART",
                   "/ALLUSERS" if all_users else "/CURRENTUSER", f"/LOG={OUT / 'setup-old.log'}"], lua=lua_setup)
    if code != 0 or is_release(target, ZIP_OLD):
        raise RuntimeError(f"Setup {OLDV}: {code} {is_release(target, ZIP_OLD)[:5]}")
    update(tag, target, lua_update)
    hive = winreg.HKEY_LOCAL_MACHINE if all_users else winreg.HKEY_CURRENT_USER
    key = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\{B4E6C6A0-3F5D-4B7C-9E1A-2C8D6F0A1B3E}_is1"
    with winreg.OpenKey(hive, key, 0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as k:
        shown = winreg.QueryValueEx(k, "DisplayVersion")[0]
    check(f"{tag}: Apps & Features shows {VERSION}", shown == VERSION, shown)
    uninstall(tag, target, lua_setup)


def uninstall(tag, target, lua):
    run([next(target.glob("unins*.exe")), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"], lua=lua)
    end = time.time() + 90
    while time.time() < end and any((target / n).exists() for n in ("App", "Modules", "Vendor")):
        time.sleep(1)
    left = [n for n in ("App", "Modules", "Vendor") if (target / n).exists()]
    check(f"{tag}: uninstall removes the program", not left, left)
    shutil.rmtree(target, ignore_errors=True)


def new_setup(tag, all_users):
    lua = not all_users
    target = Path(os.environ["ProgramFiles"] if all_users else os.path.join(os.environ["LOCALAPPDATA"], "Programs")) / "PortableFix"
    code, _ = run([NEW / "PortableFix-Setup.exe", "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART",
                   "/ALLUSERS" if all_users else "/CURRENTUSER", f"/LOG={OUT / 'setup-new.log'}"], lua=lua)
    diff = is_release(target, ZIP_NEW)
    check(f"{tag}: Setup installs the same files as the ZIP", code == 0 and not diff, f"{code} {diff[:10]}")
    settings(target)
    use(tag, target, lua)
    uninstall(tag, target, lua)


def over_setup(tag, all_users):
    lua = not all_users
    target = Path(os.environ["ProgramFiles"] if all_users else os.path.join(os.environ["LOCALAPPDATA"], "Programs")) / "PortableFix"
    args = ["/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/ALLUSERS" if all_users else "/CURRENTUSER"]
    code, _ = run([OLD / "PortableFix-Setup.exe", *args], lua=lua)
    if code != 0 or is_release(target, ZIP_OLD):
        raise RuntimeError(f"Setup {OLDV}: {code} {is_release(target, ZIP_OLD)[:5]}")
    state = fill_state(target, lua)
    code, _ = run([NEW / "PortableFix-Setup.exe", *args, f"/LOG={OUT / f'setup-over-{all_users}.log'}"], lua=lua)
    diff = is_release(target, ZIP_NEW)
    check(f"{tag}: the files are the draft's", code == 0 and not diff, f"{code} {diff[:10]}")
    now = tree(target, ["Backups", "Logs", "Reports"])
    lost = [k for k, v in state.items() if now.get(k) != v]
    check(f"{tag}: reports, logs and undo survive", not lost and any("undo.ps1" in k for k in state), lost)
    have = json.loads((target / "Data/settings.json").read_text(encoding="utf-8"))
    changed = {k: have.get(k) for k, v in SETTINGS.items() if have.get(k) != v and k != "dry_run"}
    check(f"{tag}: settings and presets survive", not changed, changed)
    hive = winreg.HKEY_LOCAL_MACHINE if all_users else winreg.HKEY_CURRENT_USER
    key = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\{B4E6C6A0-3F5D-4B7C-9E1A-2C8D6F0A1B3E}_is1"
    with winreg.OpenKey(hive, key, 0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as k:
        shown = winreg.QueryValueEx(k, "DisplayVersion")[0]
    check(f"{tag}: Apps & Features shows {VERSION}", shown == VERSION, shown)
    use(tag, target, lua)
    start([target / "App/PortableFix.exe"], lua=lua, cwd=str(target))
    main, said = wait_main(target)
    shot(f"over_setup_{all_users}")
    check(f"{tag}: the window opens without a warning", main and not said, said)
    close(target)
    uninstall(tag, target, lua)


def reg_value(hive, key, name):
    try:
        with winreg.OpenKey(hive, key) as k:
            return winreg.QueryValueEx(k, name)
    except OSError:
        return None


MODERATE = {
    "tune_foreground_priority": [(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\PriorityControl", "Win32PrioritySeparation")],
    "tune_disable_game_dvr": [(winreg.HKEY_CURRENT_USER, r"System\GameConfigStore", "GameDVR_Enabled"),
                              (winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\GameDVR", "AppCaptureEnabled")],
}


class Engine:
    """App\\pfx.exe engine, spoken to as the window does."""

    def __init__(self, root, state=None):
        self.p = subprocess.Popen([str(Path(root) / "App/pfx.exe"), "engine", "--root", str(root), "--state-dir", str(state or root)],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.seq = 0
        self.hello = json.loads(self.p.stdout.readline() or b"{}")

    def send(self, kind, **fields):
        self.seq += 1
        self.p.stdin.write(json.dumps({"type": kind, "seq": self.seq, **fields}).encode() + b"\n")
        self.p.stdin.flush()
        return self.seq

    def end(self, seq, on_started=None):
        run_id = None
        for line in self.p.stdout:
            reply = json.loads(line)
            if reply["type"] == "started" and reply["seq"] == seq:
                run_id = reply["run_id"]
                if on_started:
                    threading.Thread(target=on_started, args=(run_id,), daemon=True).start()
            if reply["type"] in ("result", "error") and reply["seq"] == seq:
                return run_id, reply
        return run_id, {"type": "died", "text": self.p.stderr.read().decode("utf-8", "replace")}

    def close(self):
        self.p.stdin.close()
        return self.p.wait(120)


def engine(tag):
    root = unpack(ZIP_NEW, WORK / "engine", HOSTILE)
    settings(root)
    exe = root / "App/PortableFix.exe"
    with Watch("pfx.exe") as seen:
        code, text = run([exe, "--preset", "full_diagnostic", "--live", "--language", "en"], cwd=str(root), timeout=1200)
    lines = re.findall(r"^\[PortableFix\] (\w+): (OK|FAILED.*|already.*|refused.*)$", text, re.M)
    copies = set(seen.seen.values())
    failed = {n for n, state in lines if state != "OK"}
    known = {}
    if failed:
        # Is it the action on this Windows, or the new engine? The published 1.25.0 says, on the same PC.
        old = unpack(ZIP_OLD, WORK / "engine-old")
        settings(old)
        _, before = run([old / "App/PortableFix.exe", "--preset", "full_diagnostic", "--live", "--language", "en"], cwd=str(old), timeout=1200)
        known = dict(re.findall(r"^\[PortableFix\] (\w+): (OK|FAILED.*|already.*|refused.*)$", before, re.M))
        log("SecurityCenter2:", ps("Get-CimInstance -Namespace root\\SecurityCenter2 -ClassName AntiVirusProduct")[1])
    same = {n for n in failed if known.get(n) == dict(lines)[n]}
    check(f"Rust engine: SAFE batch (full_diagnostic) live as administrator, {23 - len(failed)} of 23 OK"
          + (f"; {', '.join(sorted(same))} fails the same in {OLDV} on this Windows" if same else ""),
          len(lines) == 23 and failed == same and len(failed) < 3 and code in ((1,) if failed else (0, 2)) and copies, f"{code} {lines} {OLDV}: {known} {copies}")
    check("Rust engine: it runs from an administrators-only copy in Windows\\Temp, removed afterwards",
          copies and all(c.lower().startswith(r"c:\windows\temp\portablefix-engine-") for c in copies)
          and not list(Path(r"C:\Windows\Temp").glob("PortableFix-engine-*")), copies)

    # The restore point does not exist on Windows Server: say what the CLI does with a MODERATE action there.
    preset = WORK / "moderate.json"
    preset.write_text(json.dumps({"name": "m", "actions": list(MODERATE)}))
    was = {n: [reg_value(*v) for v in vs] for n, vs in MODERATE.items()}
    code, text = run([exe, "--preset", preset, "--live", "--accept-risk", "MODERATE"], cwd=str(root))
    now = {n: [reg_value(*v) for v in vs] for n, vs in MODERATE.items()}
    if "System Restore Point created" in text:
        check("Rust engine: MODERATE preset with a real restore point", code == 0 and now != was, text)
        ps("& '" + str(next(iter(sorted((root / 'Backups').glob('*/undo.ps1'))))).replace("'", "''").replace("’", "’’") + "'")
    else:
        check("MODERATE action with a real System Restore point", NOT_TESTED, "Windows Server has no System Restore")
        check("Rust engine: without a restore point an unattended MODERATE batch changes nothing and says why",
              now == was and code != 0 and "creation failed" in text, f"{code} {was} {now} {text}")

    e = Engine(root)
    check("Rust engine: greeting", (e.hello.get("type"), e.hello.get("version"), e.hello.get("errors")) == ("hello", VERSION, []), e.hello)
    for name, values in MODERATE.items():
        was = [reg_value(*v) for v in values]
        _, refused = e.end(e.send("run", action=name))
        check(f"Rust engine: {name} is refused without the accepted risk", refused["type"] == "error" and [reg_value(*v) for v in values] == was, refused)
        run_id, reply = e.end(e.send("run", action=name, accept_risk="MODERATE", restore_point="declined_confirmed"))
        changed = [reg_value(*v) for v in values]
        script = root / "Backups" / str(run_id) / "undo.ps1"
        ok = reply.get("exit_code") == 0 and reply.get("recorded") is True and changed != was and script.is_file()
        check(f"Rust engine: MODERATE {name} changes the PC", ok, f"{was} -> {changed} {str(reply)[:1500]}")
        code, text = run([root / "App/pfx.exe", "undo", str(run_id)], cwd=str(root))
        log(text[-1500:])
        code, text = run([PS, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", script])
        after = [reg_value(*v) for v in values]
        check(f"Rust engine: undo.ps1 of {name} puts every value back", code == 0 and after == was and "FAILED" not in text, f"{code} {was} -> {changed} -> {after} {text}")

    def cancel(run_id):
        time.sleep(15)
        cancel.running = [p.pid for p in psutil.process_iter(["name"]) if p.info["name"].lower() == "sfc.exe"]
        cancel.at = time.time()
        e.send("cancel", run_id=run_id)
    run_id, reply = e.end(e.send("run", action="sfc_verifyonly"), cancel)
    took = time.time() - cancel.at
    time.sleep(2)
    alive = [p for p in cancel.running if psutil.pid_exists(p)]
    check("Rust engine: Cancel ends a running action and its processes",
          reply.get("exit_code") == -3 and cancel.running and not alive and took < 60, f"sfc {cancel.running}, left {alive}, {took:.0f} s, {str(reply)[:800]}")
    audit = (root / "Logs" / f"{run_id}.jsonl").read_text(encoding="utf-8")
    check("Rust engine: the cancelled run is on record", '"exit_code": -3' in audit, audit[-1500:])
    _, reply = e.end(e.send("run", action="os_info"))
    check("Rust engine: runs on after a Cancel", reply.get("exit_code") == 0, str(reply)[:500])
    check("Rust engine: ends when its input ends", e.close() == 0)

    settings(root, rust_engine=False)
    with Watch("pfx.exe") as seen:
        code, text = run([exe, "--preset", "Moja sada ’1", "--live"], cwd=str(root))
    check('"rust_engine": false runs the batch in Python, pfx.exe is not started', code in (0, 2) and text.count(": OK") == 3 and not seen.seen, f"{code} {seen.seen} {text}")
    settings(root)
    (root / "App/pfx.exe").rename(root / "App/pfx.gone")
    code, text = run([exe, "--preset", "Moja sada ’1", "--live"], cwd=str(root))
    check("without App\\pfx.exe the Python engine takes over and says so", code in (0, 2) and text.count(": OK") == 3 and "Python engine" in text, f"{code} {text}")
    (root / "App/pfx.gone").rename(root / "App/pfx.exe")
    with open(root / "App/pfx.exe", "ab") as f:
        f.write(b"x")
    with Watch("pfx.exe") as seen:
        code, text = run([exe, "--preset", "Moja sada ’1", "--live"], cwd=str(root))
    check("a changed App\\pfx.exe is never started", not seen.seen and "does not match" in text, f"{code} {seen.seen} {text}")


def defender(tag):
    log(ps("Get-Service WinDefend | Format-List Status,StartType; Get-MpComputerStatus | Format-List AMRunningMode,*Enabled,AntivirusSignature*")[1])
    log(ps(r"""Remove-ItemProperty 'HKLM:\SOFTWARE\Policies\Microsoft\Windows Advanced Threat Protection' ForceDefenderPassiveMode -EA SilentlyContinue
      Remove-ItemProperty 'HKLM:\SOFTWARE\Policies\Microsoft\Windows Defender' * -EA SilentlyContinue
      Set-Service WinDefend -StartupType Automatic -EA SilentlyContinue; Start-Service WinDefend -EA SilentlyContinue
      $p = Get-MpPreference; foreach ($x in $p.ExclusionPath) { Remove-MpPreference -ExclusionPath $x }
      foreach ($x in $p.ExclusionProcess) { Remove-MpPreference -ExclusionProcess $x }; foreach ($x in $p.ExclusionExtension) { Remove-MpPreference -ExclusionExtension $x }
      Set-MpPreference -DisableRealtimeMonitoring $false -DisableIOAVProtection $false -DisableBehaviorMonitoring $false -DisableArchiveScanning $false -DisableScriptScanning $false -DisableBlockAtFirstSeen $false -MAPSReporting Advanced -SubmitSamplesConsent NeverSend -PUAProtection Enabled
      Update-MpSignature""")[1])
    time.sleep(20)
    status = ps("Get-MpComputerStatus | Format-List AMRunningMode,RealTimeProtectionEnabled,AntivirusEnabled,AntivirusSignatureVersion,AntivirusSignatureLastUpdated; Get-MpPreference | Format-List Exclusion*,MAPSReporting")[1]
    log(status)
    cmd = r"C:\Program Files\Windows Defender\MpCmdRun.exe"
    newest = sorted(glob.glob(r"C:\ProgramData\Microsoft\Windows Defender\Platform\*\MpCmdRun.exe"))
    cmd = newest[-1] if newest else cmd

    def scan(path):
        r = subprocess.run([cmd, "-Scan", "-ScanType", "3", "-File", str(path), "-DisableRemediation"], capture_output=True, text=True, errors="replace")
        return r.returncode, r.stdout.strip()
    # The control: the harmless EICAR test text, put together only here. Without a hit a clean scan proves nothing.
    eicar = WORK / "control"
    eicar.mkdir()
    try:
        (eicar / "e.txt").write_text("X5O!P%@AP[4\\PZX54(P^)7CC)7}$" + "EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*")
    except OSError as exc:
        log("control file:", exc)
    time.sleep(3)
    control = scan(eicar)
    threats = ps("Get-MpThreatDetection | ForEach-Object { $_.Resources }")[1]
    works = control[0] == 2 or "pfa\\control" in threats
    check("Defender works on this runner (control file found)", True if works else NOT_TESTED, f"{control} {threats} {status}")
    root = unpack(ZIP_NEW, WORK / "av")
    copy = WORK / "av" / "files"
    copy.mkdir()
    for f in ("PortableFix-Portable.zip", "PortableFix-Setup.exe"):
        shutil.copyfile(NEW / f, copy / f)
    for name, path in (("ZIP", copy / "PortableFix-Portable.zip"), ("Setup", copy / "PortableFix-Setup.exe"), ("unpacked folder", root),
                       ("App\\pfx.exe", root / "App/pfx.exe"), ("App\\PortableFix.exe", root / "App/PortableFix.exe")):
        code, text = scan(path)
        check(f"Defender scan of the {name}", (code == 0 and "no threats" in text) if works else NOT_TESTED, f"{code} {text}")
    realtime = "RealTimeProtectionEnabled     : True" in status or re.search(r"RealTimeProtectionEnabled\s*: True", status)
    settings(root)
    code, text = run([root / "App/PortableFix.exe", "--preset", "Moja sada ’1", "--live"], cwd=str(root))
    with_pfx = code in (0, 2) and text.count(": OK") == 3 and "cannot be used" not in text
    start([root / "App/PortableFix.exe"], cwd=str(root))
    main, said = wait_main(root)
    close(root)
    found = ps("Get-MpThreatDetection | ForEach-Object { $_.Resources }; Get-WinEvent -LogName 'Microsoft-Windows-Windows Defender/Operational' -MaxEvents 60 | Where-Object Id -in 1116,1117,1121,1006 | Format-List TimeCreated,Message")[1]
    log(found)
    ours = [l for l in found.splitlines() if re.search(r"pfa\\av|PortableFix|pfx", l, re.I)]
    check("Defender real-time protection lets the app and pfx.exe from Windows\\Temp run", (with_pfx and main and not said and not ours) if realtime else NOT_TESTED,
          f"realtime {bool(realtime)}, {code} {text[-600:]} {said} {ours}")


def interrupted(tag):
    def stage(root):
        """The staged package as launch_swap leaves it."""
        unpack(ZIP_NEW, root / "_update_stage")
        (root / "_update_stage/version.txt").write_text(VERSION)
        (root / "Data/update_status.txt").write_text("in_progress\n")

    def swap(root, names):
        for name in names:
            (root / name).rename(root / f"{name}.old")
            (root / "_update_stage/PortableFix" / name).rename(root / name)

    def finished(tag, root, lua):
        diff = is_release(root, ZIP_NEW)
        check(f"{tag}: finished at the next start", not diff, f"different: {diff[:12]}")
        use(tag, root, lua)

    for lua in (True, False):
        who = "not elevated" if lua else "as administrator"
        for names in (["App"], ["App", "Modules"], ["App", "Modules", "Vendor"]):
            def cut(tag):
                root = unpack(ZIP_OLD, WORK / f"cut{len(names)}{lua}", HOSTILE)
                settings(root)
                stage(root)
                swap(root, names)
                start(f'C:\\Windows\\System32\\cmd.exe /d /c ""{root / "PortableFix.cmd"}""', lua=lua, cwd=r"C:\Windows")
                main, said = wait_main(root)
                shot("interrupted_" + "_".join(names))
                log("said:", said)
                if not check(f"{tag}: the app starts", main, said):
                    return
                close(root)
                finished(tag, root, lua)
            attempt(f"update cut after {'+'.join(names)}, {who}", cut)

    def by_cli(tag):
        root = unpack(ZIP_OLD, WORK / "cutcli", HOSTILE)
        settings(root)
        stage(root)
        swap(root, ["App"])
        code, text = run([root / "App/PortableFix.exe", "--preset", "Moja sada ’1"], cwd=str(root))
        log(code, text[-500:])
        finished(tag, root, False)
    attempt("update cut after App, next start is a command line", by_cli)

    def locked(tag):
        """The fix of PR #187: a repair that failed (a file held by an antivirus) is tried again."""
        root = unpack(ZIP_OLD, WORK / "cutlocked", HOSTILE)
        settings(root)
        stage(root)
        swap(root, ["App"])
        victim = next((root / "Modules").glob("*/actions.yaml"))
        import win32file
        handle = win32file.CreateFile(str(victim), win32con.GENERIC_READ, 0, None, win32con.OPEN_EXISTING, 0, None)
        start([root / "App/PortableFix.exe"], cwd=str(root))
        main, said = wait_main(root)
        log("with a held file:", said)
        close(root)
        kept = (root / "_update_stage").exists()
        handle.Close()
        start([root / "App/PortableFix.exe"], cwd=str(root))
        main, said = wait_main(root)
        close(root)
        check(f"{tag}: the new files were kept", kept)
        finished(tag, root, False)
    attempt("update repair blocked by a held file, then a second start", locked)

    for lua, when in ((True, "App.old"), (False, "Modules.old"), (True, "Modules.old"), (True, "Vendor.old"), (False, "Vendor.old")):
        def killed(tag, tries=4):
            """1.25.0's real updater, killed in the middle of its swap."""
            root = unpack(ZIP_OLD, WORK / f"kill{when}{lua}{tries}", HOSTILE)
            settings(root)
            begin_update(root, lua)
            swaps, end = [], time.time() + 120
            while time.time() < end and not (root / when).exists():
                if not swaps:
                    # The command line only of a PowerShell: asked of every process it is slower than the swap.
                    swaps = [p for p in psutil.process_iter(["name"]) if (p.info["name"] or "").lower() == "powershell.exe"
                             and re.search(r"swap_|PORTAB~|PortableFixUpdate", " ".join(p.cmdline()))]
            for p in swaps:
                p.kill()
            state = sorted(p.name for p in root.iterdir())
            status = (root / "Data/update_status.txt").read_text() if (root / "Data/update_status.txt").exists() else None
            log("killed", swaps, "left:", state, status)
            if not swaps or not (root / when).exists() or status is None or "in_progress" not in status:
                # The swap went on: its new app must be gone before the next try.
                time.sleep(20)
                close(root)
                if tries > 1:
                    return killed(tag, tries - 1)
                check(f"{tag}: caught in the middle", NOT_TESTED, f"{swaps} {state} {status}")
                return
            time.sleep(2)
            start(f'C:\\Windows\\System32\\cmd.exe /d /c ""{root / "PortableFix.cmd"}""', lua=lua, cwd=r"C:\Windows")
            main, said = wait_main(root)
            log("said:", said)
            close(root)
            new, old = is_release(root, ZIP_NEW), is_release(root, ZIP_OLD)
            # Before the new App was in place there is nothing to finish: the old version is put back whole.
            check(f"{tag}: whole afterwards ({VERSION if not new else OLDV if not old else 'MIXED'})", main and (not new or not old),
                  f"{state} {status} dialogs {said} new {new[:8]} old {old[:8]}")
        attempt(f"{OLDV}'s updater killed when {when} appears, {'not elevated' if lua else 'as administrator'}", killed)


def drives(tag):
    """A read-only or full drive blocks changes, with a reason."""
    root = unpack(ZIP_NEW, WORK / "drives")
    settings(root)
    exe = root / "App/PortableFix.exe"
    preset = WORK / "m.json"
    preset.write_text(json.dumps({"name": "m", "actions": ["tune_foreground_priority"]}))
    value = MODERATE["tune_foreground_priority"][0]

    def blocked(tag, state):
        was = reg_value(*value)
        for engine_on in (True, False):
            settings(root, rust_engine=engine_on)
            code, text = run([exe, "--preset", preset, "--live", "--accept-risk", "MODERATE", "--out", state], cwd=str(root))
            why = re.search(r"undo\.ps1|audit log|read-only|not enough space|write.?protect|os error 19|os error 112|WinError 19|Errno 28", text)
            check(f"{tag}: {'Rust' if engine_on else 'Python'} command line changes nothing and says why",
                  code not in (0, "timeout") and reg_value(*value) == was and why, f"{code} {was} {reg_value(*value)} {text}")
        e = Engine(root, state)
        if e.hello.get("type") == "hello":
            _, reply = e.end(e.send("run", action="tune_foreground_priority", accept_risk="MODERATE", restore_point="done"))
            e.close()
        else:
            reply = {"type": "error", "text": e.p.stderr.read().decode("utf-8", "replace")}
        check(f"{tag}: the window's engine refuses the change with a reason", reply["type"] == "error" and reply.get("text") and reg_value(*value) == was, reply)

    def readonly(tag):
        volume = disk("T", "ntfs", 200)
        (volume / "state").mkdir()
        print(ps("Set-Partition -DriveLetter T -IsReadOnly $true; Get-Partition -DriveLetter T | Format-List IsReadOnly")[1])
        try:
            (volume / "x").write_text("x")
            raise RuntimeError("the volume is not read-only")
        except PermissionError:
            pass
        except OSError as exc:
            log(exc)
        blocked(tag, volume / "state")
    attempt("read-only drive", readonly)

    def full(tag):
        volume = disk("U", "fat32", 100)
        (volume / "state").mkdir()
        size = 1 << 20
        with open(volume / "fill.bin", "wb", buffering=0) as f:
            while size:
                try:
                    if f.write(b"\0" * size) != size:
                        size //= 2
                except OSError:
                    size //= 2
        log("free:", shutil.disk_usage(volume).free)
        blocked(tag, volume / "state")
    attempt("full drive", full)

    def readonly_app(tag):
        volume = disk("V", "ntfs", 400)
        app = unpack(ZIP_NEW, volume)
        settings(app)
        ps("Set-Partition -DriveLetter V -IsReadOnly $true")
        start([app / "App/PortableFix.exe"], cwd=str(app))
        main, said = wait_main(app)
        shot("readonly_app")
        close(app)
        check(f"{tag}: starts and says where the records go", main and any("not writable" in t or "nedostupný na zápis" in t for d in said for t in d)
              and any("AppData\\Local\\PortableFix" in t for d in said for t in d), said)
    attempt("app on a read-only drive", readonly_app)


def fips(tag):
    with winreg.CreateKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Lsa\FipsAlgorithmPolicy") as k:
        winreg.SetValueEx(k, "Enabled", 0, winreg.REG_DWORD, 1)
    on = ps("[System.Security.Cryptography.CryptoConfig]::AllowOnlyFipsAlgorithms")[1]
    if not check("harness: the FIPS policy is on", on.strip() == "True", on):
        return
    for lua in (True, False):
        attempt(f"FIPS on, {OLDV} portable, {'not elevated' if lua else 'as administrator'}",
                lambda tag: update(tag, unpack(ZIP_OLD, WORK / f"fips{lua}", HOSTILE), lua))

    def undo(tag):
        root = unpack(ZIP_NEW, WORK / "fipsundo", HOSTILE)
        name, values = "tune_foreground_priority", MODERATE["tune_foreground_priority"]
        was = [reg_value(*v) for v in values]
        e = Engine(root)
        run_id, reply = e.end(e.send("run", action=name, accept_risk="MODERATE", restore_point="declined_confirmed"))
        e.close()
        changed = [reg_value(*v) for v in values]
        code, text = run([PS, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", root / "Backups" / str(run_id) / "undo.ps1"])
        after = [reg_value(*v) for v in values]
        check(f"{tag}: MODERATE action and undo", changed != was and after == was and code == 0, f"{was} {changed} {after} {code} {text} {str(reply)[:600]}")
    attempt("FIPS on", undo)


def probe(tag):
    """Did 1.25.0 lose its window by itself, or because the harness looked into one still being built?
    The same starts with and without UI Automation; only Win32 calls watch the second kind."""
    dumps = OUT / "dumps"
    with winreg.CreateKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\Windows Error Reporting\LocalDumps\PortableFix.exe") as k:
        winreg.SetValueEx(k, "DumpFolder", 0, winreg.REG_EXPAND_SZ, str(dumps))
        winreg.SetValueEx(k, "DumpType", 0, winreg.REG_DWORD, 1)
        winreg.SetValueEx(k, "DumpCount", 0, winreg.REG_DWORD, 20)
    roots = {OLDV: unpack(ZIP_OLD, WORK / "probe-old"), VERSION: unpack(ZIP_NEW, WORK / "probe-new")}
    lost = {}
    for n in range(25):
        for version, root in roots.items():
            for looked in (False, True):
                settings(root, dry_run=True)
                p, begun, shown = start([root / "App/PortableFix.exe"], cwd=str(root)), time.time(), None
                while time.time() - begun < 60 and p.poll() is None:
                    for h in windows(root):
                        if looked:
                            try:
                                Desktop(backend="uia").window(handle=h).descendants()
                            except Exception:
                                pass
                        if is_main(h):
                            shown = shown or time.time()
                    if shown and time.time() - shown > 5:
                        break
                    time.sleep(0.02)
                code = p.poll()
                if code is not None or not shown:
                    lost.setdefault((version, looked), []).append((n, code, bool(shown), round(time.time() - begun, 1)))
                    log("LOST", version, "probed" if looked else "left alone", code, bool(shown))
                close(root, 40)
    for version in roots:
        for looked in (False, True):
            bad = lost.get((version, looked), [])
            check(f"25 starts of {version}, {'probed while the window is built' if looked else 'left alone'}: the window stays", not bad, bad)
    cdb = Path(os.environ["ProgramFiles(x86)"]) / r"Windows Kits\10\Debuggers\x64\cdb.exe"
    for dump in sorted(dumps.glob("*.dmp"))[:4]:
        if cdb.exists():
            r = subprocess.run([str(cdb), "-z", str(dump), "-c", ".ecxr; kn 40; q"], capture_output=True, text=True, errors="replace", timeout=300)
            log(dump.name, r.stdout[-5000:])
    evidence(tag)


def signatures(tag):
    """What a 1.25.0 or 1.26.0 client checks, with PyNaCl and with the published 1.26.0's own pfx.exe."""
    import base64
    from nacl.exceptions import BadSignatureError
    from nacl.signing import VerifyKey
    key = re.search(r'b64decode\("([^"]{44})"\)', (REPO / "portablefix/signing.py").read_text(encoding="utf-8")).group(1)

    def signed(data):
        body, line = data.rstrip(b"\r\n").rsplit(b"\n", 1)
        if not line.startswith(b"ed25519:"):
            return None
        try:
            VerifyKey(base64.b64decode(key)).verify(body + b"\n", base64.b64decode(line[8:]))
        except BadSignatureError:
            return None
        return body
    outer = (NEW / "PortableFix-Portable.zip.sha256").read_bytes()
    body = signed(outer)
    check("signature of PortableFix-Portable.zip.sha256 verifies with the key in signing.py", body, outer)
    check("the signed hash is the ZIP's", body and body.split()[0].decode().lower() == sha(ZIP_NEW), body)
    with zipfile.ZipFile(ZIP_NEW) as z:
        name = next(n for n in z.namelist() if n.replace("\\", "/").endswith("Data/SHA256SUMS"))
        inner = z.read(name)
    sums = signed(inner)
    check("signature of Data\\SHA256SUMS verifies with the key in signing.py", sums, inner[-200:])
    text = (sums or b"").decode("utf-8")
    listed = {}
    for line in text.splitlines():
        m = re.match(r"([0-9a-fA-F]{64})\s+\*?(.+)$", line)
        if m:
            listed[m.group(2).replace("\\", "/")] = m.group(1).lower()
    shipped = {k: v for k, v in FILES[ZIP_NEW].items() if k.startswith(BODY)}
    check("Data\\SHA256SUMS lists exactly the shipped files, and its version is " + VERSION, {k: v for k, v in listed.items() if k.startswith(BODY)} == shipped
          and VERSION in text[:400], f"{len(listed)} {len(shipped)} {text[:300]}")
    check("harness: a changed list does not verify", not signed(outer.replace(outer[:1], b"0" if outer[:1] != b"0" else b"1", 1)) and not signed(inner.replace(b"App", b"Apq", 1)))
    setup = (NEW / "PortableFix-Setup.exe.sha256").read_text().split()[0].lower()
    check("PortableFix-Setup.exe.sha256 is the hash of Setup", setup == sha(NEW / "PortableFix-Setup.exe"), setup)

    old, new = unpack(ZIP_OLD, WORK / "sig-old"), unpack(ZIP_NEW, WORK / "sig-new")
    release = WORK / "release.json"
    base = f"https://github.com/vxkShelby/portableFixer/releases/download/v{VERSION}/"
    release.write_text(json.dumps({"tag_name": f"v{VERSION}", "body": "", "assets": [
        {"name": n, "browser_download_url": base + n} for n in ("PortableFix-Portable.zip", "PortableFix-Portable.zip.sha256", "PortableFix-Setup.exe")]}))
    args = [old / "App/pfx.exe", "update-verify", release, NEW / "PortableFix-Portable.zip.sha256", "--current", OLDV, "--file", ZIP_NEW, "--stage", new]
    code, out = run(args)
    check(f"the published {OLDV}'s pfx.exe accepts the release (tag, signatures, hashes, every file)", code == 0, out)
    bad = WORK / "bad.sha256"
    bad.write_bytes(outer.replace(b"ed25519:", b"ed25519:A", 1))
    args[3] = bad
    code, out = run(args)
    check(f"harness: the published {OLDV}'s pfx.exe refuses a broken signature", code != 0, out)


def refusals(tag):
    """The real window of the old and of the new version against releases it must not install."""
    bad = WORK / "bad"
    bad.mkdir()
    zipped, sums = NEW / "PortableFix-Portable.zip", NEW / "PortableFix-Portable.zip.sha256"
    tampered = bad / "PortableFix-Portable.zip"
    tampered.write_bytes(zipped.read_bytes() + b"x")
    rehashed = bad / "rehashed.sha256"
    rehashed.write_bytes(sums.read_bytes().replace(sha(zipped).encode(), sha(tampered).encode()))
    assert rehashed.read_bytes() != sums.read_bytes()
    name, sign = zipped.name, sums.name
    download, stage = "Downloading the update failed", "could not be prepared"
    cases = [("a changed package", VERSION, {name: tampered, sign: sums}, download),
             ("a changed package with its hash rewritten, signature no longer valid", VERSION, {name: tampered, sign: rehashed}, download),
             ("a release without a signature file", VERSION, {name: zipped}, download),
             ("a signed package under another version's tag", "9.9.9", {name: zipped, sign: sums}, stage),
             ("an older signed release offered as newer", "9.9.9", {name: ZIP_OLD, sign: OLD / sign}, stage)]
    for client, package in ((OLDV, ZIP_OLD), (VERSION, ZIP_NEW)):
        for n, (what, version, files, expected) in enumerate(cases):
            def one(tag):
                root = unpack(package, WORK / f"no{client}{n}")
                settings(root, quiet_mode=False, last_host=socket.gethostname())
                # For a client of the new version the tag must be newer than it, or nothing is offered.
                GitHub.serve("9.9.9" if client == VERSION else version, files)
                start([root / "App/PortableFix.exe"], cwd=str(root))
                open_update_details(root)
                press(find_button(root, "Download update"))
                said, end = [], time.time() + 240
                while time.time() < end and not any(expected in t for t in said):
                    said = [t for h in windows(root) for t in texts(h)]
                    if any("Restart and update" in t for t in said):
                        break
                    time.sleep(1)
                shot(f"refused_{client}_{n}")
                offered = any("Restart and update" in t for t in said)
                reason = [t for t in said if expected in t]
                close(root)
                diff = is_release(root, package)
                check(f"{tag}: refused, nothing changed", reason and not offered and not diff and not (root / "_update_stage").exists(),
                      f"offered {offered}, {reason or said[-30:]}, different {diff[:5]}")
            attempt(f"{client} and {what}", one)


def notes(tag):
    """1.27.0: the update dialog leaves the release page's checksum block out."""
    block = f"### SHA-256\n\n```\n{sha(ZIP_NEW)}  PortableFix-Portable.zip\n```\n"
    for n, (what, body) in enumerate((("notes and a checksum block", "- A line of the notes\n\n" + block),
                                      ("the draft's own release text", (NEW / "body.md").read_text(encoding="utf-8")))):
        def one(tag):
            root = unpack(ZIP_NEW, WORK / f"notes{n}")
            settings(root, quiet_mode=False, last_host=socket.gethostname())
            GitHub.serve("9.9.9", notes=body)
            start([root / "App/PortableFix.exe"], cwd=str(root))
            _, text = open_update_details(root)
            log(text)
            joined = "\n".join(text)
            first = body.strip().splitlines()[0]
            check(f"{tag}: the dialog shows the text and no checksum", first in joined and "SHA-256\n" not in joined
                  and "###" not in joined and sha(ZIP_NEW) not in joined, joined)
            press(find_button(root, "Not now"))
            close(root)
        attempt(f"update dialog, {what}", one)


def startup(tag):
    """1.27.0's "Startup failed" box: an app on a read-only drive with no usable folder elsewhere."""
    volume = disk("X", "ntfs", 400)
    root = unpack(ZIP_NEW, volume / "Firma Novak s.r.o", HOSTILE)
    ps("Set-Partition -DriveLetter X -IsReadOnly $true")
    for base in (os.environ["LOCALAPPDATA"], os.environ["TEMP"], os.environ["USERPROFILE"]):
        folder = Path(base) / "PortableFix"
        shutil.rmtree(folder, ignore_errors=True)
        folder.write_text("a file where the app wants its folder")
    labels = ("Copy error", "Report on GitHub", "Send report to the author", "Close")

    def box(tag, lua):
        GitHub.posts.clear()
        GitHub.requests.clear()
        ps("Set-Clipboard -Value 'empty'")
        p = start([root / "App/PortableFix.exe"], lua=lua, cwd=str(root))
        h = None
        end = time.time() + 120
        while time.time() < end and not h:
            h = next((w for w in windows(root) if any("Startup failed" in t for t in texts(w))), None)
            time.sleep(1)
        shot(f"startup_{lua}")
        if not check(f"{tag}: the box appears", h, f"exit {p.wait(1) if not app_pids(root) else 'running'}"):
            return
        said = texts(h)
        dump(h, f"startup_{lua}")
        names = [n for k, n, _ in controls(h) if k == "Button"]
        check(f"{tag}: the four buttons and where a report goes", all(x in names for x in labels)
              and any("Cloudflare" in t and "90 days" in t for t in said), f"{names} {said}")

        press(find_button(root, "Copy error"))
        find_button(root, "Copied")
        report = ps("Get-Clipboard -Raw")[1].replace("\r\n", "\n").strip()
        log(report)
        (OUT / f"report_{lua}.txt").write_text(report, encoding="utf-8")
        private = [os.environ["USERNAME"], os.environ["COMPUTERNAME"], "Firma", "Novak", "Jano", "X:\\", "C:\\", "pfa", "AppData"]
        found = [x for x in private if x.lower() in report.lower()]
        check(f"{tag}: Copy error copies a report with version, Windows, error and source lines",
              report.startswith(f"PortableFix {VERSION}\nWindows-") and "Error: " in report and re.search(r"main\.py:\d+ in main", report), report)
        check(f"{tag}: the report names no account, PC, client folder or drive", report != "empty" and "<path>" in report and not found, f"{found} {report}")
        check(f"{tag}: nothing is sent before a button asks for it", not GitHub.posts and not GitHub.requests, f"{GitHub.posts} {GitHub.requests}")

        press(find_button(root, "Show Details..."))
        time.sleep(1)
        shot(f"startup_details_{lua}")

        press(find_button(root, "Report on GitHub"))
        url, end = "", time.time() + 90
        while time.time() < end and not url:
            url = next((path for host, path in GitHub.requests if host == "github.com" and "issues/new" in path), "")
            if not url:
                for proc in psutil.process_iter(["name"]):
                    try:
                        url = next((a for a in proc.cmdline() if "issues/new" in a), url)
                    except psutil.Error:
                        pass
            time.sleep(0.5)
        time.sleep(3)
        shot(f"startup_github_{lua}")
        body = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).get("body", [""])[0].replace("\r\n", "\n")
        check(f"{tag}: Report on GitHub opens a new issue with the report, and says it is public",
              report in body and "This issue is public" in body, f"{url[:600]} | {body[:600]}")
        subprocess.run(["taskkill", "/F", "/T", "/IM", "msedge.exe"], capture_output=True)

        GitHub.relay_status = 500
        press(find_button(root, "Send report to the author"))
        retry = find_button(root, "Not sent - try again")
        check(f"{tag}: a relay that fails is said, and can be tried again", len(GitHub.posts) == 1 and retry.is_enabled(), len(GitHub.posts))
        GitHub.relay_status = 201
        press(retry)
        sent, end = None, time.time() + 30
        while time.time() < end and not sent:
            sent = next((c for w in windows(root) for k, n, c in controls(w) if k == "Button" and n == "Sent"), None)
            time.sleep(0.5)
        shot(f"startup_sent_{lua}")
        host, headers, data = GitHub.posts[-1] if GitHub.posts else ("", {}, b"{}")
        got = json.loads(data)
        check(f"{tag}: Send report posts exactly the shown report to the relay", len(GitHub.posts) == 2 and host == RELAY
              and set(got) == {"version", "report"} and got["version"] == VERSION and got["report"].strip() == report
              and headers.get("Content-Type") == "application/json", f"{len(GitHub.posts)} {host} {headers} {data[:600]}")
        check(f"{tag}: the button says Sent and cannot send again", sent and not sent.is_enabled(), sent)
        press(find_button(root, "Close"))
        end = time.time() + 40
        while time.time() < end and app_pids(root):
            time.sleep(1)
        check(f"{tag}: Close ends the app", not app_pids(root), app_pids(root))

    os.startfile("https://github.com/pfa-control")
    end = time.time() + 90
    while time.time() < end and ("github.com", "/pfa-control") not in GitHub.requests:
        time.sleep(1)
    check("harness: a link opens in this runner's browser", ("github.com", "/pfa-control") in GitHub.requests, GitHub.requests)
    subprocess.run(["taskkill", "/F", "/T", "/IM", "msedge.exe"], capture_output=True)
    for lua in (True, False):
        attempt(f"startup failed, {'not elevated' if lua else 'as administrator'}", box, lua)


def new_in_127(tag):
    """The rest of 1.27.0's changes that a runner can show."""
    root = unpack(ZIP_NEW, WORK / "new127", HOSTILE)
    settings(root)

    def act(action, **more):
        e = Engine(root)
        try:
            run_id, r = e.end(e.send("run", action=action, **{"accept_risk": "DESTRUCTIVE", "restore_point": "declined_confirmed",
                                                               "hive_backup": "declined_confirmed", **more}))
        finally:
            e.close()
        text = "\n".join(r.get("output") or []) or str(r)
        log(action, r.get("exit_code"), text[-1500:])
        return run_id, r, text

    def undo(run_id):
        script = root / "Backups" / str(run_id) / "undo.ps1"
        return run([PS, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", script]) if script.is_file() else ("none", "")

    def drivers(tag):
        _, r, text = act("drv_export_backup")
        check(f"{tag}: the driver backup is made", r.get("exit_code") == 0, text[-1500:])
        _, r, text = act("drv_restore_backup")
        check(f"{tag}: the restore says Windows keeps a better or newer driver and how to go back",
              r.get("exit_code") == 0 and "Windows keeps a driver it ranks better or newer" in text and "Roll Back Driver" in text, text[-1800:])
    attempt("drivers", drivers)

    def managed(tag):
        base = r"HKLM:\SOFTWARE\Microsoft\Enrollments"
        log(ps(f"Get-ChildItem {base} | ForEach-Object {{ $_.PSChildName + ' ' + (Get-ItemProperty -LiteralPath $_.PSPath).ProviderID }}")[1])
        ps(f"Get-ChildItem {base} | Where-Object {{ (Get-ItemProperty -LiteralPath $_.PSPath -EA SilentlyContinue).ProviderID }} | Remove-ItemProperty -Name ProviderID")
        ps("New-Item -Force 'HKLM:\\SOFTWARE\\Policies\\Microsoft\\Windows\\WindowsUpdate' | New-ItemProperty -Name PfaMark -Value x -Force")
        for n, provider in enumerate(("Local Authority", "Cloud Authority", "Deploy Authority")):
            ps(f"New-Item -Force '{base}\\pfa{n}' | New-ItemProperty -Name ProviderID -Value '{provider}' -Force")
        _, _, text = act("wu_policy_leftovers_report")
        check(f"{tag}: a PC with only the Authority entries is not called managed", "LEFTOVER" in text, text[-1500:])
        ps(f"New-Item -Force '{base}\\pfa9' | New-ItemProperty -Name ProviderID -Value 'MS DM Server' -Force")
        _, _, text = act("wu_policy_leftovers_report")
        check(f"{tag}: a real MDM enrollment still is", "MANAGED" in text and "LEFTOVER" not in text, text[-1500:])
        ps(f"Remove-Item -Recurse '{base}\\pfa*', 'HKLM:\\SOFTWARE\\Policies\\Microsoft\\Windows\\WindowsUpdate'")
    attempt("home PC and MDM", managed)

    def paused(tag):
        was = ps("(Get-Service SysMain).StartType")[1].strip()
        ps("Set-Service SysMain -StartupType Manual; Start-Service SysMain")
        run_id, r, text = act("tune_pause_background_services")
        ps("Set-Service SysMain -StartupType Disabled")
        code, out = undo(run_id)
        check(f"{tag}: undo does not fail on a service disabled since", "Paused: " in text and "SysMain" in text and code == 0
              and "Could not restart" not in out, f"{text[-600:]} {code} {out[-900:]}")
        ps(f"Set-Service SysMain -StartupType {was or 'Manual'}")
    attempt("paused services", paused)

    def leftovers(tag):
        base = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"
        for name, location in (("PfaQuotedThere", '"C:\\Windows\\System32"'), ("PfaQuotedGone", '"C:\\pfa\\not there"')):
            with winreg.CreateKeyEx(winreg.HKEY_LOCAL_MACHINE, f"{base}\\{name}", 0, winreg.KEY_SET_VALUE | winreg.KEY_WOW64_64KEY) as k:
                winreg.SetValueEx(k, "DisplayName", 0, winreg.REG_SZ, name)
                winreg.SetValueEx(k, "InstallLocation", 0, winreg.REG_SZ, location)
        _, _, text = act("leftover_uninstall_keys_report")
        check(f"{tag}: a quoted folder that exists is no leftover, a missing one is", "PfaQuotedThere" not in text and "PfaQuotedGone" in text, text[-1500:])
    attempt("uninstall leftovers", leftovers)

    def exclusions(tag):
        key = r"HKLM:\SOFTWARE\Policies\Microsoft\Windows Defender\Exclusions"
        read = "(Get-MpPreference).ExclusionPath -join ';'"
        ps(f"New-Item -Force '{key}\\Paths' | New-ItemProperty -Name 'C:\\pfa\\by_policy' -Value '0' -Force; New-ItemProperty '{key}' -Name Exclusions_Paths -PropertyType DWord -Value 1 -Force")
        ps("Add-MpPreference -ExclusionPath C:\\pfa\\by_hand")
        time.sleep(10)
        was = ps(read)[1]
        if "by_policy" not in was or "by_hand" not in was:
            check(f"{tag}: undo after Group Policy kept some", NOT_TESTED, f"Defender did not take the exclusions: {was}")
        else:
            run_id, r, text = act("hard_defender_clear_exclusions")
            now = ps(read)[1]
            code, out = undo(run_id)
            after = ps(read)[1]
            check(f"{tag}: undo after Group Policy kept some", r.get("exit_code") == 0 and "by_policy" in now and "by_hand" not in now
                  and "by_hand" in after and code == 0, f"{was} | {now} | {after} | {text[-900:]} {code} {out[-600:]}")
        ps(f"Remove-Item -Recurse '{key}'; Remove-MpPreference -ExclusionPath C:\\pfa\\by_hand")
    attempt("Defender exclusions", exclusions)


def user_backup(tag):
    """m18 from another drive than C:, through the engine the window uses, and the command line."""
    docs = Path(os.environ["USERPROFILE"]) / "Documents"
    docs.mkdir(exist_ok=True)
    marker = docs / "pfa záloha ľščť.txt"
    host = os.environ["COMPUTERNAME"]

    def out(reply):
        return "\n".join(reply.get("output") or []) or str(reply)

    def full(tag, drive, app):
        marker.write_text("obsah zálohy", encoding="utf-8")
        settings(app)
        e = Engine(app)
        risk = {"accept_risk": "MODERATE", "restore_point": "declined_confirmed"}
        _, r = e.end(e.send("run", action="backup_user_data_external", **risk))
        made = list((Path(drive) / "PortableFix_Backups").glob(f"{host}_*"))
        check(f"{tag}: 'Back up user data to another drive' writes to {drive}", r.get("exit_code") == 0 and len(made) == 1
              and any(p.name == marker.name for p in made[0].rglob("*.txt")), f"{made} {out(r)[-1500:]}")
        _, r = e.end(e.send("run", action="backup_verify_external"))
        check(f"{tag}: 'Verify backup' finds it and it matches", r.get("exit_code") == 0 and "VERDICT: OK" in out(r), out(r)[-1200:])
        _, r = e.end(e.send("run", action="backup_list_existing"))
        check(f"{tag}: 'List existing backups' lists it", made and made[0].name in out(r), out(r)[-1200:])
        _, r = e.end(e.send("items", action="backup_restore_from_other_pc"))
        ids = r.get("items") or []
        check(f"{tag}: 'Restore a backup' offers it", made and made[0].name in ids, r)
        marker.unlink()
        run_id, r = e.end(e.send("run", action="backup_restore_from_other_pc", items=[made[0].name] if made else ["none"], **risk))
        back = [p for p in Path(os.environ["USERPROFILE"]).rglob(marker.name)]
        check(f"{tag}: 'Restore a backup' brings a deleted file back", r.get("exit_code") == 0 and back and back[0].read_text(encoding="utf-8") == "obsah zálohy",
              f"{back} {out(r)[-1500:]}")
        _, r = e.end(e.send("run", action="backup_wifi_profiles", **risk))
        check(f"{tag}: Wi-Fi export goes to {drive}, not refused (the runner has no Wi-Fi)", "REFUSED" not in out(r) and f"Folder: {drive}PortableFix_ReinstallPrep" in out(r), out(r)[-800:])
        _, r = e.end(e.send("run", action="backup_oem_product_key", **risk))
        log("OEM key:", out(r)[-500:])
        e.close()
        preset = WORK / "m18.json"
        preset.write_text(json.dumps({"name": "m18", "actions": ["backup_list_existing", "backup_verify_external"]}))
        for lua in (False, True):
            for rust in (True, False):
                settings(app, rust_engine=rust)
                code, text = run([app / "App/PortableFix.exe", "--preset", preset, "--live"], lua=lua, cwd=r"C:\Windows")
                who = f"{tag}: command line, {'Rust' if rust else 'Python'} engine, {'not elevated' if lua else 'as administrator'}"
                check(f"{who}: verifies the backup", "VERDICT: OK" in text, f"{code} {text[-1500:]}")
                if lua:
                    # Listing also reads C:\\ProgramData\\PortableFix, whose rights only an administrator may set.
                    old = next(iter(Path(drive).glob("old/App/PortableFix.exe")), None)
                    before = run([old, "--preset", preset, "--live"], lua=True, cwd=r"C:\Windows")[1] if old else ""
                    why = "Could not secure the backup folder"
                    check(f"{who}: listing works, or needs an administrator as in {OLDV}", made and made[0].name in text
                          and "backup_list_existing: OK" in text or why in text and why in before, f"{text[:900]} | {OLDV}: {before[:900]}")
                else:
                    check(f"{who}: lists the backup", "backup_list_existing: OK" in text and made and made[0].name in text, f"{code} {text[-1500:]}")

    def vhd(tag, letter, fs):
        volume = disk(letter, fs, 3000)
        settings(unpack(ZIP_OLD, volume, "old"))
        full(tag, f"{letter}:\\", unpack(ZIP_NEW, volume, HOSTILE))
    attempt("m18 from an NTFS drive", vhd, "M", "ntfs")
    attempt("m18 from an exFAT drive", vhd, "O", "exfat")

    def subst(tag):
        """The app works with the real path behind a subst letter, so that is where the backup goes."""
        volume = disk("T", "ntfs", 3000)
        (volume / "folder").mkdir()
        settings(unpack(ZIP_OLD, volume, "old"))
        subprocess.run(["subst", "Q:", str(volume / "folder")], check=True)
        try:
            full(tag, "T:\\", unpack(ZIP_NEW, Path("Q:\\"), HOSTILE))
        finally:
            subprocess.run(["subst", "Q:", "/D"])
    attempt("m18 from a subst letter of another drive", subst)

    def subst_c(tag):
        target = WORK / "substroot"
        target.mkdir()
        subprocess.run(["subst", "Q:", str(target)], check=True)
        try:
            e = Engine(unpack(ZIP_NEW, Path("Q:\\"), HOSTILE))
            _, r = e.end(e.send("run", action="backup_user_data_external", accept_risk="MODERATE", restore_point="declined_confirmed"))
            e.close()
            check(f"{tag}: refused, it is the system drive", r.get("exit_code") != 0 and "system drive" in out(r), out(r)[-600:])
        finally:
            subprocess.run(["subst", "Q:", "/D"])
    attempt("m18 from a subst letter of C:", subst_c)

    def control(tag):
        e = Engine(Path("M:\\old"))
        _, r = e.end(e.send("run", action="backup_verify_external"))
        e.close()
        check(f"harness: {OLDV} shows the regression on the same drive", "VERDICT: OK" not in out(r), out(r)[-600:])
    if OLDV == "1.25.0":
        attempt("m18, the old release", control)

    def system_drive(tag):
        app = unpack(ZIP_NEW, WORK / "m18c")
        e = Engine(app)
        _, r = e.end(e.send("run", action="backup_user_data_external", accept_risk="MODERATE", restore_point="declined_confirmed"))
        e.close()
        check(f"{tag}: still refused", r.get("exit_code") != 0 and "system drive" in out(r), out(r)[-600:])
    attempt("m18 backup from C:", system_drive)


def changes(tag):
    """The CHANGELOG's undo fixes, for real on this throwaway PC."""
    root = unpack(ZIP_NEW, WORK / "changes", HOSTILE)
    settings(root)
    exe = root / "App/PortableFix.exe"
    ALL = {"accept_risk": "DESTRUCTIVE", "restore_point": "declined_confirmed", "hive_backup": "declined_confirmed"}

    def act(action, risk=None):
        e = Engine(root)  # its own: attempt() ends every pfx.exe
        try:
            return e.end(e.send("run", action=action, **(risk or {**ALL, "accept_risk": "MODERATE"})))
        finally:
            e.close()

    def undo(run_id):
        script = root / "Backups" / str(run_id) / "undo.ps1"
        if not script.is_file():
            return "none", ""
        return run([PS, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", script])

    hives = {"HKLM": winreg.HKEY_LOCAL_MACHINE, "HKCU": winreg.HKEY_CURRENT_USER}
    folder = Path(os.environ["ProgramData"]) / "PortableFix"

    def write(place, value):
        with winreg.CreateKeyEx(place[0], place[1], 0, winreg.KEY_SET_VALUE) as k:
            if value is None:
                try:
                    winreg.DeleteValue(k, place[2])
                except FileNotFoundError:
                    pass
            else:
                winreg.SetValueEx(k, place[2], 0, winreg.REG_SZ if isinstance(value, str) else winreg.REG_DWORD, value)

    catalog = {a["id"]: a for a in yaml.safe_load((root / "Modules/m13_debloat/actions.yaml").read_text(encoding="utf-8"))["actions"]}
    policies = {}
    for name in ("telemetry", "widgets", "recall_clicktodo", "activity_history", "location", "lockscreen_spotlight", "tailored_experiences", "feedback"):
        action = f"debloat_disable_{name}"
        policies[action] = [((hives[o["reg_set"]["path"][:4]], o["reg_set"]["path"][5:], o["reg_set"]["name"]), o["reg_set"]["value"]) for o in catalog[action]["ops"]]
    policies["debloat_disable_copilot"] = [((winreg.HKEY_CURRENT_USER, r"Software\Policies\Microsoft\Windows\WindowsCopilot", "TurnOffWindowsCopilot"), 1)]
    policies["debloat_block_app_reinstall"] = [((winreg.HKEY_CURRENT_USER, "Software\\Microsoft\\Windows\\CurrentVersion\\UScheduler_Oobe\\" + n, "workCompleted"), 1)
                                               for n in ("OutlookUpdate", "DevHomeUpdate")]
    for action, targets in policies.items():
        def policy(tag):
            for prior in ("set by an administrator", "not set"):
                for place, value in targets:
                    write(place, None if prior == "not set" else 1 - value)
                was = [reg_value(*p) for p, _ in targets]
                run_id, r = act(action)
                now = [reg_value(*p) for p, _ in targets]
                code, text = undo(run_id)
                after = [reg_value(*p) for p, _ in targets]
                check(f"undo of {action} restores a value that was {prior}", r.get("exit_code") == 0 and code == 0 and after == was
                      and [v and v[0] for v in now] == [v for _, v in targets], f"{was} {now} {after} {code} {text[-800:]} {str(r)[:500]}")
        attempt(action, policy)

    def firewall(tag):
        state = "(Get-NetFirewallProfile | Sort-Object Name | ForEach-Object { $_.Name + '=' + $_.Enabled }) -join ' '"
        ps("Set-NetFirewallProfile -Name Domain,Private -Enabled True; Set-NetFirewallProfile -Name Public -Enabled False")
        was = ps(state)[1]
        run_id, r = act("hard_firewall_enable_all")
        now = ps(state)[1]
        code, text = undo(run_id)
        after = ps(state)[1]
        check("undo of 'Enable firewall on all profiles' works", "Public=False" in was and "False" not in now and after == was and code == 0, f"{was} | {now} | {after} | {code} {text}")
    attempt("firewall", firewall)

    def services(tag):
        state = "(Get-Service DiagTrack,dmwappushservice -EA SilentlyContinue | ForEach-Object { $_.Name + '=' + $_.StartType }) -join ' '"
        ps("Set-Service DiagTrack -StartupType Automatic; Set-Service dmwappushservice -StartupType Manual -EA SilentlyContinue")
        was = ps(state)[1]
        act("debloat_disable_diagtrack")
        ps("Set-Service DiagTrack -StartupType Manual")  # the first run only partly worked
        run_id, r = act("debloat_disable_diagtrack")
        now = ps(state)[1]
        code, text = undo(run_id)
        after = ps(state)[1]
        check("telemetry services: two runs in one visit, undo restores the first state", "DiagTrack=Automatic" in was and "DiagTrack=Disabled" in now and after == was, f"{was} | {now} | {after} | {code} {text}")
    attempt("services", services)

    def tasks(tag):
        state = r"(Get-ScheduledTask -TaskPath '\Microsoft\Windows\Application Experience\','\Microsoft\Windows\Customer Experience Improvement Program\','\Microsoft\Windows\Feedback\Siuf\' -EA SilentlyContinue | Sort-Object TaskName | ForEach-Object { $_.TaskName + '=' + ($_.State -ne 'Disabled') }) -join '; '"
        ps(r"Enable-ScheduledTask -TaskPath '\Microsoft\Windows\Customer Experience Improvement Program\' -TaskName Consolidator; Enable-ScheduledTask -TaskPath '\Microsoft\Windows\Customer Experience Improvement Program\' -TaskName UsbCeip")
        was = ps(state)[1]
        act("debloat_disable_ceip_tasks")
        ps(r"Enable-ScheduledTask -TaskPath '\Microsoft\Windows\Customer Experience Improvement Program\' -TaskName Consolidator")
        run_id, r = act("debloat_disable_ceip_tasks")
        now = ps(state)[1]
        code, text = undo(run_id)
        after = ps(state)[1]
        check("CEIP tasks: two runs in one visit, undo restores the first state", "Consolidator=True" in was and "UsbCeip=True" in was and "Consolidator=False" in now and after == was, f"{was} | {now} | {after} | {code} {text}")
    attempt("tasks", tasks)

    chrome = (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Policies\Google\Chrome", "HomepageLocation")
    windows_update = (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate", "PfaMark")
    # Who does "Clear Windows Update policy leftovers" think manages this runner? Shown, then cleared, so its undo can be tested.
    enrolled = r"Get-ChildItem HKLM:\SOFTWARE\Microsoft\Enrollments -EA SilentlyContinue | Where-Object { [string](Get-ItemProperty -LiteralPath $_.PSPath -EA SilentlyContinue).ProviderID }"
    log("managed?", ps(enrolled + " | ForEach-Object { Get-ItemProperty -LiteralPath $_.PSPath } | Format-List PSChildName, ProviderID, EnrollmentType, EnrollmentState, UPN; "
                   "(Get-CimInstance Win32_ComputerSystem).PartOfDomain; dsregcmd /status | Select-String Joined"))
    ps(enrolled + " | Remove-ItemProperty -Name ProviderID")
    for label, action, place, saved, risk in (("Chrome/Edge policy keys", "browser_clear_policy_keys", chrome, "browser_policy", ALL),
                                              ("Windows Update policy", "wu_policy_leftovers_clear", windows_update, "wu_policy_backup", None)):
        def twice(tag):
            write(place, "https://first.example")
            act(action, risk)
            gone = reg_value(*place)
            write(place, "https://second.example")
            time.sleep(1.2)
            run_id, r = act(action, risk)
            code, text = undo(run_id)
            after = reg_value(*place)
            check(f"{label}: cleared twice in one visit, undo restores the first state", gone is None and after and after[0] == "https://first.example", f"{gone} {after} {code} {text[-900:]} {str(r)[:900]}")

        def earlier(tag):
            write(place, "https://weeks-ago.example")
            act(action, risk)
            kept = [p for p in (folder / saved).rglob("*") if p.is_file()]
            for p in kept:
                os.utime(p, (time.time() - 20 * 86400,) * 2)
            run_id, r = act(action, risk)  # nothing to change now
            code, text = undo(run_id)
            check(f"{label}: nothing to change, undo leaves an earlier visit's backup alone", kept and r.get("exit_code") == 0 and reg_value(*place) is None, f"{kept} {reg_value(*place)} {code} {text[-900:]} {str(r)[:900]}")
        attempt(label, twice)
        attempt(label + ", earlier visit", earlier)

    was = reg_value(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon", "AutoAdminLogon")
    _, r = act("hard_disable_autologon")
    check("'Disable autologon' is refused with only the MODERATE risk accepted", r["type"] == "error"
          and reg_value(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon", "AutoAdminLogon") == was, r)
    code, text = run([exe, "--list-actions", "--json"], cwd=str(root))
    check("'Disable autologon' is listed as DESTRUCTIVE", next(a["risk"] for a in json.loads(text)["actions"] if a["id"] == "hard_disable_autologon") == "DESTRUCTIVE")

    for rust in (True, False):
        settings(root, rust_engine=rust)
        before = tree(root, ["Backups", "Logs", "Reports"])
        for argv in (["--pc", ""], ["--pc="], ["--pc", " "]):
            code, text = run([exe, "--purge-client-data", *argv, "--yes"], cwd=str(root))
            check(f"--purge-client-data {argv} --yes is refused, {'Rust' if rust else 'Python'} engine", code == 1 and before and tree(root, ["Backups", "Logs", "Reports"]) == before, f"{code} {text[-600:]}")
    for name, why in (("a batch not continued after a restart keeps its undo steps", "needs a restart of the PC in the middle of a batch"),
                      ("undo of System Protection and Windows features from an earlier visit", "Windows Server has no System Restore; features need restarts"),
                      ("'Select all' skips 'Disable autologon' in the window", "not automated")):
        check(name, NOT_TESTED, why)


# --- the window ------------------------------------------------------------

def dump(hwnd, name):
    lines = [f"{k}: {n}" for k, n, _ in controls(hwnd) if n]
    (OUT / f"tree_{name}.txt").write_text("\n".join(lines), encoding="utf-8")
    return lines


def button(root, *names, seconds=30, partial=False, contains=""):
    end = time.time() + seconds
    while time.time() < end:
        for h in windows(root):
            for kind, name, c in controls(h):
                plain = name.replace("&", "")
                if kind in ("Button", "RadioButton", "CheckBox", "SplitButton", "MenuItem") and (
                        plain in names or partial and any(n in plain for n in names)) and contains in plain and c.is_enabled():
                    return h, c
        time.sleep(0.5)
    return None, None


def page(main, label):
    for kind, name, c in controls(main):
        if kind == "ListItem" and name.split("   ")[0].split(", selected")[0] == label:
            c.click_input()
            time.sleep(1.5)
            return True
    return False


def tick(main, label):
    """Finds the action with the window's own search and ticks it."""
    for kind, name, c in controls(main):
        if kind == "Edit" and name.startswith("Search actions"):
            c.set_edit_text(label)
            break
    time.sleep(2)
    for kind, name, c in controls(main):
        if kind == "CheckBox" and label in name:
            if c.get_toggle_state() == 0:
                c.click_input()
            time.sleep(1)
            return c.get_toggle_state() == 1
    return False


def batch(root, main, label, tag, cancel_after=0, close_after=0, before_run=None):
    """Ticks one action, runs it live and answers what the window asks. Returns the dialogs' texts."""
    for _ in range(2):  # a page button may still show the previous run
        if tick(main, label):
            break
    shot(f"{tag}_ticked")
    if before_run:
        before_run()
    _, b = button(root, "Apply 1 selected")
    if b is None:
        dump(main, f"{tag}_no_run")
        raise RuntimeError("no button 'Apply 1 selected'")
    press(b)
    said, end, begun, acted = [], time.time() + 420, None, False
    while time.time() < end:
        others = [h for h in windows(root) if h != main]
        for h in others:
            text = texts(h)
            if text and text not in said:
                said.append(text)
                log("dialog:", text)
                shot(f"{tag}_dialog{len(said)}")
            names = {n.replace("&", ""): c for k, n, c in controls(h) if k == "Button"}
            for k, n, c in controls(h):
                if k == "CheckBox" and "I understand" in n and c.get_toggle_state() == 0:
                    c.click_input()
                    time.sleep(0.5)
            for wanted in names:
                if re.fullmatch(r"Run \d+ of \d+ actions|Run actions|Continue without a restore point|Interrupt and close", wanted):
                    press(names[wanted])
                    time.sleep(1)
                    begun = begun or time.time()
                    break
            else:
                if any("Report" in n or "report" in n for n in names):  # the summary
                    press(names.get("Close") or next(iter(names.values())))
                    time.sleep(1)
                    return said
                for wanted in ("OK", "Close"):
                    if wanted in names:
                        press(names[wanted])
                        break
                if any("undo.ps1 could not be written" in t for t in text):
                    time.sleep(5)  # no summary follows: there is no report on a full stick
                    return said
        if not others and begun is None:
            begun = time.time()
        if cancel_after and not acted and time.time() - begun > cancel_after if begun else False:
            acted = True
            _, c = button(root, "Cancel", seconds=5)
            if c:
                press(c)
        if close_after and not acted and time.time() - begun > close_after if begun else False:
            acted = True
            win32gui.PostMessage(main, win32con.WM_CLOSE, 0, 0)
        if not app_pids(root):
            return said
        time.sleep(0.7)
    shot(f"{tag}_timeout")
    dump(main, f"{tag}_timeout")
    raise RuntimeError(f"the batch did not end: {said}")


def newest_log(root):
    return max((Path(root) / "Logs").glob("*.jsonl"), key=lambda p: p.stat().st_mtime).read_text(encoding="utf-8")


def set_scale(steps):
    """The display scale of the first monitor, `steps` above the recommended one (100 -> 125 % is 1)."""
    user32 = ctypes.windll.user32
    n, m = ctypes.c_uint32(), ctypes.c_uint32()
    user32.GetDisplayConfigBufferSizes(2, ctypes.byref(n), ctypes.byref(m))
    paths, modes = (ctypes.c_byte * (72 * n.value))(), (ctypes.c_byte * (64 * m.value))()
    if user32.QueryDisplayConfig(2, ctypes.byref(n), paths, ctypes.byref(m), modes, None):
        return False
    packet = (ctypes.c_int32 * 6)()
    packet[0], packet[1] = -4, 24
    ctypes.memmove(ctypes.byref(packet, 8), paths, 12)
    packet[5] = steps
    return user32.DisplayConfigSetDeviceInfo(packet) == 0


def gui(tag):
    host = socket.gethostname()
    root = unpack(ZIP_NEW, WORK / "gui", HOSTILE)
    settings(root, last_host=host)
    exe = root / "App/PortableFix.exe"

    def pages(tag):
        start([exe], cwd=str(root))
        main, said = wait_main(root)
        if not check("window: starts without a warning", main and not said, said):
            return
        log(dump(main, "main")[:60])
        labels = [n for k, n, _ in controls(main) if k == "ListItem" and n.strip()]
        bad = []
        for i, label in enumerate(labels):
            name = label.split("   ")[0]
            if not page(main, name):
                bad.append(name)
                continue
            shot(f"page{i:02}_{re.sub(r'[^A-Za-z0-9]+', '_', name)}")
            if not app_pids(root) or [h for h in windows(root) if h != main]:
                bad.append((name, [texts(h) for h in windows(root) if h != main]))
        check(f"window: every page opens ({len(labels)})", len(labels) > 8 and not bad, f"{labels} {bad}")
        crash = [str(p) for p in root.rglob("crash*.log") if p.stat().st_size]
        check("window: closes, no crash.log", close(root) and not crash, crash)

    attempt("window pages", pages)

    values = MODERATE["tune_foreground_priority"]

    def live(tag):
        values = MODERATE["tune_disable_game_dvr"]  # HKCU: its undo.ps1 names the account's SID
        settings(root, last_host=host)
        was = [reg_value(*v) for v in values]
        start([exe], cwd=str(root))
        main, _ = wait_main(root)
        with Watch("pfx.exe") as seen:
            said = batch(root, main, "Disable Xbox Game Bar background recording", "moderate")
        changed = [reg_value(*v) for v in values]
        entries = [json.loads(x) for x in newest_log(root).splitlines()]
        check("window: a MODERATE action live through pfx.exe", changed != was and seen.seen and any(x.get("engine_run") for x in entries),
              f"{was} {changed} {seen.seen} {said}")
        script = max((root / "Backups").glob("*/undo.ps1"), key=lambda p: p.stat().st_mtime)
        run_id = script.parent.name
        dump(main, "after_batch")
        page(main, "Reports")
        shot("reports")
        dump(main, "reports")
        h, b = button(root, "Undo…", partial=True)
        command = ""
        if b:
            press(b)
            time.sleep(3)
            shot("undo_view")
            for h in windows(root):
                for kind, name, c in controls(h):
                    if kind == "Edit":
                        try:
                            value = c.get_value()
                        except Exception:
                            continue
                        if "ReadAllBytes" in value:
                            command = value
            _, b = button(root, "Close")
            if b:
                press(b)
        check("window: Undo... shows the command of a verified script", command, "no command found")
        (WORK / "undo_cmd.ps1").write_text(command, encoding="utf-8-sig")
        code, text = run([PS, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", WORK / "undo_cmd.ps1"])
        after = [reg_value(*v) for v in values]
        check("window: that command restores the PC", after == was and "FAILED" not in text, f"{was} {changed} {after} {code} {text}")
        package(main, script)
        close(root)

    def package(main, original):
        page(main, "Reports")
        time.sleep(2)
        _, b = button(root, "Save client package", partial=True)
        press(b)
        time.sleep(2)
        shot("package_dialog")
        h, b = button(root, "Save package")
        log(texts(h))
        press(b)
        time.sleep(10)
        made = sorted((root / "Reports").glob("*.zip"), key=lambda p: p.stat().st_mtime)
        if not check("window: saves the client package", made, list((root / "Reports").iterdir())):
            return
        accounts = {host.lower(), os.environ["USERNAME"].lower(), os.environ["COMPUTERNAME"].lower()}
        hits = []
        with zipfile.ZipFile(made[-1]) as z:
            listing = z.namelist()
            for n in listing:
                raw = z.read(n)
                for text in (n, raw.decode("utf-8", "replace"), raw.decode("utf-16-le", "replace"), raw[1:].decode("utf-16-le", "replace")):
                    hits += [(n, a, text.lower()[max(0, text.lower().find(a) - 60):][:140]) for a in accounts if a in text.lower()]
        shutil.copyfile(made[-1], OUT / "client-package.zip")
        log(made[-1].name, listing)
        source = newest_log(root).lower()
        check("harness: the technician's own log does name the account or the PC", any(a in source for a in accounts))
        in_name = any(a in made[-1].name.lower() for a in accounts)
        check("client package: no account or PC name in the report, the log, the README and the file name",
              not in_name and not [x for x in hits if x[0] != "undo.ps1"], f"{made[-1].name} {hits[:10]}")
        check("client package: no account or PC name in undo.ps1", not [x for x in hits if x[0] == "undo.ps1"], hits[:10])
        with zipfile.ZipFile(made[-1]) as z:
            (WORK / "package_undo.ps1").write_bytes(z.read("undo.ps1"))
        masked = (WORK / "package_undo.ps1").read_text(encoding="utf-8-sig")
        sid = ps("[Security.Principal.WindowsIdentity]::GetCurrent().User.Value")[1].strip()
        whole = original.read_text(encoding="utf-8-sig")
        check("client package: the account's SID is in the original undo.ps1 and masked in the copy", sid.startswith("S-1-5-21-") and sid in whole
              and sid not in masked, f"{sid} {sid in whole} {masked[:600]}")
        values = MODERATE["tune_disable_game_dvr"]
        before = [reg_value(*v) for v in values]
        code, text = run([PS, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", WORK / "package_undo.ps1"])
        check("client package: its undo.ps1 refuses to run, says why, changes nothing", code != 0 and "reading only" in text
              and [reg_value(*v) for v in values] == before, f"{code} {text}")

    attempt("window, MODERATE action", live)

    def cancelled(tag):
        settings(root, last_host=host)
        start([exe], cwd=str(root))
        main, _ = wait_main(root)
        batch(root, main, "System File Checker (verify only)", "cancel", cancel_after=15)
        text = newest_log(root)
        time.sleep(2)
        left = [p.pid for p in psutil.process_iter(["name"]) if p.info["name"].lower() == "sfc.exe"]
        check("window: Cancel ends a running action", '"exit_code": -3' in text and not left, f"{left} {text[-1500:]}")
        close(root)
    attempt("window, Cancel", cancelled)

    def closed(tag):
        settings(root, last_host=host)
        start([exe], cwd=str(root))
        main, _ = wait_main(root)
        said = batch(root, main, "System File Checker (verify only)", "close", close_after=15)
        end = time.time() + 90
        while app_pids(root) and time.time() < end:
            time.sleep(1)
        left = [p.info["name"] for p in psutil.process_iter(["name"]) if p.info["name"].lower() in ("sfc.exe", "pfx.exe", "portablefix.exe")]
        check("window: closed during a run it asks, then ends the action and itself", not left and said, f"{left} {said}")
    attempt("window closed during a run", closed)

    def full(tag):
        volume = disk("W", "fat32", 500)
        app = unpack(ZIP_NEW, volume)
        settings(app, last_host=host)
        was = [reg_value(*v) for v in values]
        start([app / "App/PortableFix.exe"], cwd=str(app))
        main, _ = wait_main(app)

        def fill():
            with open(volume / "fill.bin", "wb", buffering=0) as f:
                size = 1 << 22
                while size:
                    try:
                        if f.write(b"\0" * size) != size:
                            size //= 2
                    except OSError:
                        size //= 2
        said = batch(app, main, "Foreground app priority boost", "full", before_run=fill)
        lines = dump(main, "full_after") + [t for d in said for t in d]
        after = [reg_value(*v) for v in values]
        why = [t for t in lines if re.search(r"undo\.ps1 could not|audit log|free space|full", t, re.I)]
        check("window: a stick that fills up blocks the change and says why", after == was and why, f"{was} {after} {said} {why}")
        close(app)
    attempt("window, full stick", full)

    def scaled(tag):
        done = set_scale(1)
        time.sleep(3)
        dpi = ctypes.windll.user32.GetDpiForSystem()
        settings(root, last_host=host)
        env = {}
        if not done:
            env = {"QT_SCALE_FACTOR": "1.25"}
        start([exe], cwd=str(root), env=env)
        main, said = wait_main(root)
        win_dpi = ctypes.windll.user32.GetDpiForWindow(main) if main else 0
        opened = [page(main, n) for n in ("All actions", "Reports")] if main else []
        for n in ("All actions", "Reports"):
            page(main, n)
            shot(f"scale125_{n.replace(' ', '_')}")
        r = win32gui.GetWindowRect(main)
        screen = (ctypes.windll.user32.GetSystemMetrics(0), ctypes.windll.user32.GetSystemMetrics(1))
        log("scale: windows", done, "system dpi", dpi, "window dpi", win_dpi, r, screen)
        check(f"window at 125 % ({'Windows display scale' if win_dpi == 120 else 'emulated by QT_SCALE_FACTOR' if env else 'NOT scaled'}): starts, pages open",
              (main and not said and all(opened)) if win_dpi == 120 or env else NOT_TESTED, f"{done} {win_dpi} {said} {opened}")
        close(root)
    attempt("window at 125 %", scaled)


def main():
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    log(sys.getwindowsversion(), "user", os.environ["USERNAME"], "session", win32process.GetCurrentProcessId())
    for f in sorted(NEW.iterdir()):
        log("tested:", f.name, sha(f) if f.is_file() else "")
    log("old:", {f.name: sha(f) for f in OLD.iterdir()})
    # The first PowerShell of a runner scans its modules for a long time; a PC has that cache.
    ps("Get-Module -ListAvailable | Out-Null; Get-Command -Name Get-Volume, Get-NetAdapter | Out-Null; Start-Sleep 15")
    token_facts()
    restore = intercept()
    if SCENARIO.startswith("portable-"):
        portable(SCENARIO.split("-")[1])
    elif SCENARIO == "setup":
        attempt(f"Setup {OLDV} per user, not elevated", setup_install, False, True, True)
        attempt(f"Setup {OLDV} in Program Files, as administrator", setup_install, True, False, False)
        if OLDV != "1.25.0":
            attempt(f"Setup {VERSION} over {OLDV}, per user", over_setup, False)
            attempt(f"Setup {VERSION} over {OLDV}, Program Files", over_setup, True)
            attempt(f"Setup {VERSION} per user", new_setup, False)
            attempt(f"Setup {VERSION} in Program Files", new_setup, True)
    else:
        attempt(SCENARIO, {"engine": engine, "defender": defender, "interrupted": interrupted, "drives": drives, "fips": fips, "gui": gui, "probe": probe,
                           "signatures": signatures, "user_backup": user_backup, "changes": changes,
                           "refusals": refusals, "notes": notes, "startup": startup, "new127": new_in_127}[SCENARIO])
    restore()
    (OUT / "results.json").write_text(json.dumps(RESULTS, indent=1, ensure_ascii=False), encoding="utf-8")
    with open(os.environ.get("GITHUB_STEP_SUMMARY", OUT / "summary.md"), "a", encoding="utf-8") as f:
        f.write(f"### {SCENARIO} (from {OLDV})\n\n| check | result |\n|---|---|\n")
        for r in RESULTS:
            f.write(f"| {r['name']} | {r['state']} |\n")
    print("\n=== RESULTS")
    for r in RESULTS:
        print(r["state"], "|", r["name"], "" if r["state"] == "passed" else "| " + r["detail"][:400].replace("\n", " "))
    return 1 if any(r["state"] == "FAILED" for r in RESULTS) else 0


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    os._exit(code)
