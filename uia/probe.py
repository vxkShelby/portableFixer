"""probe.py probe|cdb <builds dir> <out dir> <rounds>: starts read through UI Automation while the window opens."""
import collections
import ctypes
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import psutil
import win32con
import win32gui
import win32process
from pywinauto import Desktop

MODE, BUILDS, OUT, ROUNDS = sys.argv[1], Path(sys.argv[2]).resolve(), Path(sys.argv[3]).resolve(), int(sys.argv[4])
OUT.mkdir(parents=True, exist_ok=True)
CDB = r"C:\Program Files (x86)\Windows Kits\10\Debuggers\x64\cdb.exe"
ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))


def pids(root):
    root, found = os.path.normcase(str(root)), set()
    for p in psutil.process_iter(["pid", "name"]):
        if (p.info["name"] or "").lower() == "portablefix.exe":
            try:
                if os.path.normcase(p.exe()).startswith(root):
                    found.add(p.info["pid"])
            except psutil.Error:
                pass
    return found


def windows(root):
    ours, found = pids(root), []

    def each(h, _):
        try:
            if win32gui.IsWindowVisible(h) and win32process.GetWindowThreadProcessId(h)[1] in ours:
                r = win32gui.GetWindowRect(h)
                if r[2] - r[0] > 60 and r[3] - r[1] > 60:
                    found.append(h)
        except win32gui.error:
            pass
        return True
    win32gui.EnumWindows(each, None)
    return found


def is_main(h):
    try:
        r = win32gui.GetWindowRect(h)
        return win32gui.GetWindow(h, win32con.GW_OWNER) == 0 and r[2] - r[0] > 700 and r[3] - r[1] > 450
    except win32gui.error:
        return False


def close(root, p):
    end = time.time() + 40
    while p.poll() is None and time.time() < end:
        for h in windows(root):
            if is_main(h):
                win32gui.PostMessage(h, win32con.WM_CLOSE, 0, 0)
        time.sleep(1)
    for pid in {p.pid} | pids(root):
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True)


SETTINGS = {"language": "en", "dry_run": True, "winget_auto_check_minutes": 0, "first_run_seen": True, "theme": "dark"}
tally = collections.defaultdict(collections.Counter)
env = {k: v for k, v in os.environ.items() if k.upper() not in ("PSMODULEANALYSISCACHEPATH", "PSMODULEPATH")}
for n in range(ROUNDS):
    for v in ("before", "after") if MODE == "probe" else ("before",):
        root = Path(r"C:\pfa") / v
        if not root.exists():
            shutil.copytree(BUILDS / v, root)
        shutil.rmtree(root / "Logs", ignore_errors=True)
        (root / "Data/settings.json").write_text(json.dumps(SETTINGS))
        argv = [str(root / "App/PortableFix.exe")]
        if MODE == "cdb":
            cmds = OUT / "cmds.txt"
            cmds.write_text('sxn ibp\nsxn epr\nsxd eh\nsxd 8001010d\nsxd e0434352\nsxd c0000008\n'
                            f'sxe -c ".echo ==AV==; .lastevent; r rip; kn 60; gn" av\n'
                            f'sxe -c ".echo ==CALLBACK==; .lastevent; kn 80; .dump /ma /o {OUT}\\\\cb{n}.dmp; gn" c000041d\ng\n')
            argv = [CDB, "-o", "-G", "-logo", str(OUT / f"cdb{n}.txt"), "-y",
                    r"C:\pysym;SRV*C:\sym*https://msdl.microsoft.com/download/symbols", "-cf", str(cmds), *argv]
        # stdin stays open and empty: cdb reads its next command from it
        p = subprocess.Popen(argv, cwd=root, env=env, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        begun, shown = time.time(), None
        while time.time() - begun < (60 if MODE == "probe" else 240) and p.poll() is None:
            for h in windows(root):
                try:
                    Desktop(backend="uia").window(handle=h).descendants()
                except Exception:
                    pass
                if is_main(h):
                    shown = shown or time.time()
            if shown and time.time() - shown > (5 if MODE == "probe" else 20):
                break
            time.sleep(0.02)
        code = p.poll()
        result = "stays" if code is None and shown else "no window" if code is None else f"{code & 0xffffffff:#x}"
        tally[v][result] += 1
        log = root / "Logs/native_crash.log"
        text = log.read_text(errors="replace") if log.exists() else ""
        # Shows the probe still raised the COM error: without it "stays" proves nothing.
        tally[v]["8001010d seen"] += "0x8001010d" in text
        tally[v]["fault inside the dump"] += "0x8001010d" in text and "access violation" in text
        print(n, v, result, f"{time.time() - begun:.1f}s", "com error" * ("0x8001010d" in text), flush=True)
        if result != "stays":
            (OUT / f"{v}{n}.log").write_text(text)
            print("   tail:", repr(text[-300:]), flush=True)
        close(root, p)
for v, t in tally.items():
    print("RESULT", v, dict(t), flush=True)
(OUT / "tally.json").write_text(json.dumps(tally))
