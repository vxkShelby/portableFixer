import ctypes
import os
import re
import socket
import subprocess
import sys
import time
import urllib.request
import winreg
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QThread, Signal

from .paths import run_bounded, run_powershell, system_tool


@dataclass
class StaticInfo:
    os_name: str
    cpu_name: str
    cpu_cores: int
    local_ip: str
    ram_speed_mhz: int | None
    disk_health_summary: str | None


@dataclass
class LiveStats:
    cpu_load_percent: float | None
    cpu_clock_mhz: float | None
    ram_used_gb: float
    ram_total_gb: float
    gpu_name: str | None
    gpu_load_percent: float | None
    gpu_temp_c: float | None
    gpu_clock_mhz: float | None
    gpu_vram_used_gb: float | None
    gpu_vram_total_gb: float | None


def _read_reg(hive, path: str, name: str) -> str | None:
    try:
        with winreg.OpenKey(hive, path) as key:
            value, _ = winreg.QueryValueEx(key, name)
            return str(value).strip()
    except OSError:
        return None


def get_static_info() -> StaticInfo:
    os_name = (
        _read_reg(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion", "ProductName")
        or "Windows"
    )
    # Microsoft never updated this registry value for Windows 11 - it still
    # literally reads "Windows 10 ..." on every Windows 11 install. The real
    # OS is determined by the build number instead (>=22000 is Windows 11).
    build_str = _read_reg(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion", "CurrentBuildNumber")
    if build_str and build_str.isdigit() and int(build_str) >= 22000:
        os_name = os_name.replace("Windows 10", "Windows 11")
    display_version = _read_reg(
        winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion", "DisplayVersion"
    )
    if display_version:
        os_name = f"{os_name} {display_version}"

    cpu_name = (
        _read_reg(
            winreg.HKEY_LOCAL_MACHINE,
            r"HARDWARE\DESCRIPTION\System\CentralProcessor\0",
            "ProcessorNameString",
        )
        or "Unknown CPU"
    )
    cpu_name = " ".join(cpu_name.split())

    local_ip = "N/A"
    # connect() on a UDP socket only asks the routing table which local
    # address would be used - no packet leaves the PC, so this stays on in
    # quiet mode (G33), unlike PingRunner and VpnStatusRunner below.
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("8.8.8.8", 80))
        local_ip = probe.getsockname()[0]
    except OSError:
        pass
    finally:
        probe.close()

    import os

    ram_speed_mhz, disk_health_summary = _get_ram_speed_and_disk_health()

    return StaticInfo(
        os_name=os_name,
        cpu_name=cpu_name,
        cpu_cores=os.cpu_count() or 1,
        local_ip=local_ip,
        ram_speed_mhz=ram_speed_mhz,
        disk_health_summary=disk_health_summary,
    )


# PowerShell writes the OEM code page (cp852 on Slovak Windows) by default:
# decoded as cp1250 a VPN name with diacritics came out as mojibake and an
# undefined byte raised. Forced to UTF-8 like winget_updates does.
_UTF8_PREFIX = "[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false); "
# A cold PowerShell start on an HDD laptop takes longer than 10 s.
_PS_TIMEOUT_SEC = 20
_HEALTH_STATUS = {"0": "Healthy", "1": "Warning", "2": "Unhealthy"}


def _get_ram_speed_and_disk_health() -> tuple[int | None, str | None]:
    # Both are one-off static facts read once at startup (neither changes
    # mid-session) - combined into one PowerShell launch instead of two,
    # since every MainWindow construction (including in tests) pays this
    # subprocess cost once per launch.
    try:
        result = run_powershell(
            _UTF8_PREFIX +
            "(Get-CimInstance Win32_PhysicalMemory | Select-Object -First 1 -ExpandProperty Speed); "
            "'---PF_SEP---'; "
            # One "Name: Health" line per drive.
            "(Get-PhysicalDisk | ForEach-Object { \"$($_.FriendlyName): $($_.HealthStatus)\" }) -join [char]10",
            _PS_TIMEOUT_SEC,
        )
        speed_part, _, health_part = (result.stdout or "").partition("---PF_SEP---")
        speed_part, health_part = speed_part.strip(), health_part.strip()
        speed = int(speed_part) if speed_part else None
        # Some builds print the enum's number.
        lines = []
        for line in health_part.splitlines():
            if not line.strip():
                continue
            name, sep, status = line.rpartition(":")
            status = _HEALTH_STATUS.get(status.strip(), status.strip())
            lines.append(f"{name.strip()}: {status}" if sep else status)
        return speed, ("\n".join(lines) or None)
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None, None


class _SYSTEM_POWER_STATUS(ctypes.Structure):
    _fields_ = [
        ("ACLineStatus", ctypes.c_ubyte),
        ("BatteryFlag", ctypes.c_ubyte),
        ("BatteryLifePercent", ctypes.c_ubyte),
        ("SystemStatusFlag", ctypes.c_ubyte),
        ("BatteryLifeTime", wintypes.DWORD),
        ("BatteryFullLifeTime", wintypes.DWORD),
    ]


def get_battery_percent() -> int | None:
    """None means no battery present (desktop) or the status is unknown -
    never guess a number in either case."""
    status = _SYSTEM_POWER_STATUS()
    if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(status)):
        return None
    if status.BatteryFlag == 128 or status.BatteryLifePercent == 255:
        return None
    return status.BatteryLifePercent


ctypes.windll.kernel32.GetTickCount64.restype = ctypes.c_uint64


def get_uptime_seconds() -> float:
    return ctypes.windll.kernel32.GetTickCount64() / 1000.0


class _FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]


def _filetime_to_int(ft: _FILETIME) -> int:
    return (ft.dwHighDateTime << 32) | ft.dwLowDateTime


class CpuLoadSampler:
    """Delta-based CPU load via GetSystemTimes - no subprocess, no WMI."""

    def __init__(self):
        self._prev_idle: int | None = None
        self._prev_kernel: int | None = None
        self._prev_user: int | None = None

    def sample(self) -> float | None:
        idle, kernel, user = _FILETIME(), _FILETIME(), _FILETIME()
        ok = ctypes.windll.kernel32.GetSystemTimes(
            ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)
        )
        if not ok:
            return None
        idle_i, kernel_i, user_i = _filetime_to_int(idle), _filetime_to_int(kernel), _filetime_to_int(user)
        if self._prev_idle is None:
            self._prev_idle, self._prev_kernel, self._prev_user = idle_i, kernel_i, user_i
            return None
        idle_delta = idle_i - self._prev_idle
        # kernel time includes idle time on Windows - total busy time is
        # (kernel + user) - idle, not kernel + user.
        total_delta = (kernel_i - self._prev_kernel) + (user_i - self._prev_user)
        self._prev_idle, self._prev_kernel, self._prev_user = idle_i, kernel_i, user_i
        if total_delta <= 0:
            return 0.0
        busy = total_delta - idle_delta
        return max(0.0, min(100.0, (busy / total_delta) * 100.0))


class _MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [
        ("dwLength", wintypes.DWORD),
        ("dwMemoryLoad", wintypes.DWORD),
        ("ullTotalPhys", ctypes.c_uint64),
        ("ullAvailPhys", ctypes.c_uint64),
        ("ullTotalPageFile", ctypes.c_uint64),
        ("ullAvailPageFile", ctypes.c_uint64),
        ("ullTotalVirtual", ctypes.c_uint64),
        ("ullAvailVirtual", ctypes.c_uint64),
        ("sullAvailExtendedVirtual", ctypes.c_uint64),
    ]


def get_ram_usage_gb() -> tuple[float, float]:
    stat = _MEMORYSTATUSEX()
    stat.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat))
    total_gb = stat.ullTotalPhys / (1024**3)
    used_gb = (stat.ullTotalPhys - stat.ullAvailPhys) / (1024**3)
    return round(used_gb, 1), round(total_gb, 1)


_hw_computer = None
_hw_init_attempted = False
_hw_init_error: str | None = None
_hw_init_assets_dir: Path | None = None


def _vendor_dir(assets_dir: Path) -> Path:
    return assets_dir / "Vendor" / "LibreHardwareMonitor"


def init_hardware_monitor(assets_dir: Path):
    """Lazily loads LibreHardwareMonitorLib via pythonnet. Returns the opened
    Computer object, or None if unavailable - every caller must treat every
    sensor as optional and degrade to 'N/A' rather than crash."""
    global _hw_computer, _hw_init_attempted, _hw_init_error, _hw_init_assets_dir
    if _hw_init_attempted and _hw_init_assets_dir == assets_dir:
        return _hw_computer
    _hw_init_attempted = True
    _hw_init_assets_dir = assets_dir
    try:
        vendor = _vendor_dir(assets_dir)
        if not (vendor / "LibreHardwareMonitorLib.dll").exists():
            _hw_init_error = "LibreHardwareMonitorLib.dll not bundled"
            return None
        # Research G32: a DLL loaded into this (often elevated) process -
        # the shipped app loads it only as the signed manifest lists it.
        if getattr(sys, "frozen", False):
            from .integrity import check_integrity

            if check_integrity(assets_dir, dirs=("Vendor",), required=True):
                _hw_init_error = "Vendor/ does not match the signed Data/SHA256SUMS - not loaded"
                return None
        if str(vendor) not in sys.path:
            sys.path.insert(0, str(vendor))
        import pythonnet

        pythonnet.load("netfx")
        import clr

        clr.AddReference("LibreHardwareMonitorLib")
        from LibreHardwareMonitor.Hardware import Computer

        computer = Computer()
        computer.IsCpuEnabled = True
        computer.IsGpuEnabled = True
        computer.Open()
        _hw_computer = computer
        return computer
    except Exception as exc:  # pythonnet/CLR failures are too varied to enumerate
        _hw_init_error = str(exc)
        return None


def hardware_monitor_error() -> str | None:
    return _hw_init_error


def read_hardware_sensors(assets_dir: Path) -> dict:
    """CPU temp/clock and full GPU stats, best-effort. Every key is present
    but any value may be None if that sensor/hardware isn't available."""
    result = {
        "cpu_clock_mhz": None,
        "gpu_name": None,
        "gpu_load_percent": None,
        "gpu_temp_c": None,
        "gpu_clock_mhz": None,
        "gpu_vram_used_gb": None,
        "gpu_vram_total_gb": None,
    }
    computer = init_hardware_monitor(assets_dir)
    if computer is None:
        return result
    # Each GPU's fields are collected into its own dict first - on a laptop
    # with an iGPU+dGPU, writing straight into `result` per-sensor would mix
    # e.g. one GPU's name with another GPU's temperature. Only the busiest
    # GPU's complete, consistent set of fields is published.
    gpu_candidates = []
    try:
        for hw in computer.Hardware:
            hw.Update()
            type_name = str(hw.HardwareType)
            if type_name == "Cpu":
                clocks = [
                    s.Value
                    for s in hw.Sensors
                    if str(s.SensorType) == "Clock" and s.Value is not None and "Core" in s.Name
                ]
                if clocks:
                    result["cpu_clock_mhz"] = round(max(clocks), 0)
            elif type_name.startswith("Gpu"):
                gpu = {
                    "gpu_name": hw.Name,
                    "gpu_load_percent": None,
                    "gpu_temp_c": None,
                    "gpu_clock_mhz": None,
                    "gpu_vram_used_gb": None,
                    "gpu_vram_total_gb": None,
                }
                for s in hw.Sensors:
                    sensor_type, name, value = str(s.SensorType), s.Name, s.Value
                    if value is None:
                        continue
                    if sensor_type == "Load" and name == "GPU Core":
                        gpu["gpu_load_percent"] = round(value, 0)
                    elif sensor_type == "Temperature" and name == "GPU Core":
                        gpu["gpu_temp_c"] = round(value, 0)
                    elif sensor_type == "Clock" and name == "GPU Core":
                        gpu["gpu_clock_mhz"] = round(value, 0)
                    elif sensor_type == "SmallData" and name == "D3D Dedicated Memory Used":
                        gpu["gpu_vram_used_gb"] = round(value / 1024, 1)
                    elif sensor_type == "SmallData" and name == "D3D Dedicated Memory Total":
                        gpu["gpu_vram_total_gb"] = round(value / 1024, 1)
                gpu_candidates.append(gpu)
    except Exception:
        pass
    if gpu_candidates:
        result.update(max(
            gpu_candidates,
            key=lambda g: g["gpu_load_percent"] if g["gpu_load_percent"] is not None else -1,
        ))
    if result["cpu_clock_mhz"] is None:
        # LibreHardwareMonitor's per-core clock sensors need its ring0
        # driver, which Windows blocks when Core Isolation/Memory Integrity
        # (HVCI) is on - common on Windows 11. WMI's CurrentClockSpeed needs
        # no driver and works either way, just less precise (no turbo).
        result["cpu_clock_mhz"] = _wmi_cpu_clock_mhz()
    return result


# The WMI query takes about 2 s; the sensor thread asks every 2.5 s (G12).
_WMI_CLOCK_CACHE_SEC = 30
_wmi_clock_cache: tuple[float, float | None] | None = None


def _wmi_cpu_clock_mhz() -> float | None:
    global _wmi_clock_cache
    now = time.monotonic()
    if _wmi_clock_cache is not None and now - _wmi_clock_cache[0] < _WMI_CLOCK_CACHE_SEC:
        return _wmi_clock_cache[1]
    value = None
    try:
        import pythoncom
        import win32com.client

        # The sensor runner's thread has no COM apartment; GetObject failed
        # there with "Invalid syntax", so the fallback always showed N/A.
        try:
            pythoncom.CoInitialize()
            initialized = True
        except pythoncom.com_error:  # already initialized in another mode
            initialized = False
        try:
            wmi = win32com.client.GetObject("winmgmts:")
            for cpu in wmi.InstancesOf("Win32_Processor"):
                if cpu.CurrentClockSpeed:
                    value = float(cpu.CurrentClockSpeed)
                    break
        finally:
            if initialized:
                pythoncom.CoUninitialize()
    except Exception:
        pass
    _wmi_clock_cache = (now, value)
    return value


# ping.exe's reply line is localized ("time=21ms", "čas=21ms", "Zeit=21ms",
# "temps=21 ms", "время=21мс", "時間 =21ms") and printed in the console's OEM
# code page - but every locale keeps the literal "TTL=" right after the
# round-trip time (an IPv4 reply always carries it; timeouts, "unreachable"
# and the statistics lines never do). So the number is the "=21" / "<1" just
# before "TTL=", whatever word and unit (glued on or, in French, spaced off)
# surround it. Matched on the raw bytes: no decoding, so no code page guess
# can garble the text or raise UnicodeDecodeError in the ping thread.
_PING_REPLY_TIME = re.compile(rb"[=<]\s*(\d+)\s*[^\s=<]*\s+TTL=")


def parse_ping_latency(output: bytes) -> float | None:
    """Round-trip time in ms from ping.exe's output in any display language,
    None when no reply came back. "<1ms" reads as 1.0, as it always did."""
    match = _PING_REPLY_TIME.search(output)
    return float(match.group(1)) if match else None


def ping_once(host: str = "8.8.8.8", timeout_ms: int = 1000) -> float | None:
    # Runs every few seconds - one ping.exe, parsed in Python, is far cheaper
    # than starting PowerShell for Test-Connection on every tick. -4: an IPv6
    # reply has no "TTL=" to anchor on (a hostname can resolve to either).
    try:
        result = run_bounded(
            [system_tool("ping"), "-4", "-n", "1", "-w", str(timeout_ms), host],
            capture_output=True, timeout=(timeout_ms / 1000) + 2,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return parse_ping_latency(result.stdout or b"")


_VPN_ADAPTER_PATTERN = (
    "WireGuard|OpenVPN|TAP-Windows|Wintun|NordLynx|NordVPN|ExpressVPN|ProtonVPN|"
    "Mullvad|Tailscale|ZeroTier|Netbird|Hamachi|Cisco AnyConnect|GlobalProtect|"
    "Surfshark|IPVanish|Private Internet Access|FortiClient"
)


def check_vpn_status() -> str | None:
    """Best-effort VPN detection, no admin rights needed. Returns the VPN's
    name if one looks active (a connected native Windows VPN profile, or an
    up virtual adapter matching a known VPN client), "" if none was found,
    or None if the check itself failed (subprocess error/timeout - shown as
    N/A, never guessed as either connected or not)."""
    script = (
        "$native = Get-VpnConnection -EA SilentlyContinue | "
        "Where-Object { $_.ConnectionStatus -eq 'Connected' } | "
        "Select-Object -First 1 -ExpandProperty Name; "
        "if ($native) { Write-Output $native; exit 0 }; "
        f"$pattern = '{_VPN_ADAPTER_PATTERN}'; "
        "$adapter = Get-NetAdapter -EA SilentlyContinue | "
        "Where-Object { $_.Status -eq 'Up' -and $_.InterfaceDescription -match $pattern } | "
        "Select-Object -First 1 -ExpandProperty InterfaceDescription; "
        "Write-Output $adapter"
    )
    try:
        result = run_powershell(_UTF8_PREFIX + script, _PS_TIMEOUT_SEC)
        return (result.stdout or "").strip()
    except (OSError, subprocess.TimeoutExpired, ValueError):
        # ValueError covers UnicodeDecodeError: VpnStatusRunner must emit.
        return None


def run_speed_test(size_bytes: int = 25_000_000, timeout: float = 20.0) -> float | None:
    """Downloads a fixed-size payload from Cloudflare's public speed-test
    endpoint and returns the measured throughput in Mbps, or None on failure."""
    url = f"https://speed.cloudflare.com/__down?bytes={size_bytes}"
    # Cloudflare's speed-test endpoint 403s requests with Python's default
    # User-Agent - a plain browser-style one is enough to pass.
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        start = time.monotonic()
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            downloaded = len(resp.read())
        elapsed = time.monotonic() - start
        if elapsed <= 0 or downloaded == 0:
            return None
        return round((downloaded * 8) / elapsed / 1_000_000, 1)
    except Exception:
        return None


def run_upload_test(size_bytes: int = 10_000_000, timeout: float = 20.0) -> float | None:
    """Uploads a fixed-size random payload to Cloudflare's public speed-test
    endpoint and returns the measured throughput in Mbps, or None on failure."""
    url = "https://speed.cloudflare.com/__up"
    payload = os.urandom(size_bytes)
    req = urllib.request.Request(url, data=payload, method="POST", headers={"User-Agent": "Mozilla/5.0"})
    try:
        start = time.monotonic()
        with urllib.request.urlopen(req, timeout=timeout):
            pass
        elapsed = time.monotonic() - start
        if elapsed <= 0:
            return None
        return round((size_bytes * 8) / elapsed / 1_000_000, 1)
    except Exception:
        return None


class StaticInfoRunner(QThread):
    """One-shot: static info includes a subprocess call (RAM speed), so it
    runs off the GUI thread even though it only happens once at startup."""

    static_info_ready = Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.finished.connect(self.deleteLater)

    def run(self) -> None:
        self.static_info_ready.emit(get_static_info())


class HardwareSensorRunner(QThread):
    """Runs read_hardware_sensors() off the GUI thread - the very first call
    cold-starts the CLR + loads the DLL (~1.5s measured), and every call
    queries live hardware/driver state, neither of which belongs on a timer
    tick that fires directly on the UI thread."""

    sensors_ready = Signal(object)

    def __init__(self, assets_dir: Path, parent=None):
        super().__init__(parent)
        self._assets_dir = assets_dir
        self.finished.connect(self.deleteLater)

    def run(self) -> None:
        self.sensors_ready.emit(read_hardware_sensors(self._assets_dir))


class PingRunner(QThread):
    """One-shot: ping shells out to ping.exe, which can block for up to
    ~1s - runs off the GUI thread so the timer tick never stalls the UI."""

    ping_ready = Signal(object)

    def __init__(self, host: str = "8.8.8.8", parent=None):
        super().__init__(parent)
        self._host = host
        self.finished.connect(self.deleteLater)

    def run(self) -> None:
        self.ping_ready.emit(ping_once(self._host))


class VpnStatusRunner(QThread):
    """One-shot: VPN detection shells out to PowerShell (Get-VpnConnection +
    Get-NetAdapter), which can take a moment - runs off the GUI thread like
    every other subprocess-backed sysinfo check."""

    vpn_status_ready = Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.finished.connect(self.deleteLater)

    def run(self) -> None:
        self.vpn_status_ready.emit(check_vpn_status())


class SpeedTestRunner(QThread):
    # Emits each stage's result as soon as it's measured (download, then
    # upload, then ping) so the UI can show live progress instead of one
    # frozen "Testing..." label for the whole ~10-15s run.
    stage_ready = Signal(str, object)
    all_finished = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.finished.connect(self.deleteLater)

    def run(self) -> None:
        self.stage_ready.emit("download", run_speed_test())
        self.stage_ready.emit("upload", run_upload_test())
        self.stage_ready.emit("ping", ping_once())
        self.all_finished.emit()
