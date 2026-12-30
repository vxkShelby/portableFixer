import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import branding

DEFAULT_LANGUAGE = "sk"
SUPPORTED_LANGUAGES = ("sk", "en")
# "auto" follows the OS light/dark setting (see gui/style.py).
DEFAULT_THEME = "auto"
SUPPORTED_THEMES = ("auto", "light", "dark")
MAX_CUSTOM_PRESETS = 20
MAX_PRESET_NAME_LENGTH = 40
MAX_TECHNICIAN_NAME_LENGTH = 60

# Built-in presets - the window's preset buttons and the headless
# `--preset <name>` (research G21) share them.
PRESETS: dict[str, list[str]] = {
    "quick_clean": [
        "user_temp", "system_temp", "recycle_bin", "prefetch", "wer_reports",
        "thumbnail_cache", "directx_shader_cache", "browser_cache_sweep",
    ],
    "full_diagnostic": [
        "os_info", "computer_info", "bios_info", "cpu_info", "memory_info",
        "volumes", "physical_disks", "recent_hotfixes", "pending_reboot",
        "eventlog_critical_7d", "bsod_summary", "crash_bugcheck_triage",
        "whea_hardware_errors", "disk_reliability_counters",
        "defender_status", "top_cpu_processes", "sec_defender_status",
        "sec_firewall_status", "sec_uac_status",
        # The rest of the dashboard's health areas (research G02).
        "battery_wear", "boot_safe_mode_status", "drv_problem_devices", "drv_gpu_info",
    ],
    "privacy_debloat": [
        "debloat_disable_telemetry", "debloat_disable_suggestions",
        "debloat_disable_web_search", "debloat_disable_copilot",
        "debloat_disable_widgets", "debloat_disable_advertising_id",
        "debloat_disable_diagtrack", "debloat_disable_ceip_tasks",
    ],
}


@dataclass
class Settings:
    language: str = DEFAULT_LANGUAGE
    dry_run: bool = True
    winget_ignored_ids: list[str] = field(default_factory=list)
    # Package id -> the available version that was installed while winget
    # could not read the installed one ("Unknown"). winget relists such a
    # package on every scan, so it stays hidden until it offers another
    # version. A separate list from the ignored ids: not the user's choice.
    winget_updated_unknown: dict[str, str] = field(default_factory=dict)
    winget_auto_check_minutes: int = 0
    # User-saved action selections, name -> action ids (insertion-ordered).
    custom_presets: dict[str, list[str]] = field(default_factory=dict)
    # Remembered across runs (it's the same person on every client visit);
    # the client/ticket and note are per-run and deliberately not stored here.
    technician_name: str = ""
    # Quiet/offline mode (research G33): no network traffic the technician
    # did not click for - no periodic ping, no VPN polling, no update check
    # at start and no automatic winget scan. Off by default so an upgrade
    # keeps today's behaviour; on a client's corporate network a ping to a
    # public IP every few seconds can trip EDR alerts.
    quiet_mode: bool = False
    # "Redact for the client" (research G20): the report and the handoff
    # package's own text files mask user names in paths, addresses, serial
    # numbers, key fragments and SSIDs. Off by default - the technician's
    # own copy should be complete unless they ask otherwise.
    redact_for_client: bool = False
    # The technician's branding in the report header (research G20), all
    # optional. The logo is the image itself as base64 (PNG/JPEG, at most
    # branding.MAX_LOGO_BYTES), not a path - see branding.py.
    branding_company: str = ""
    branding_company_id: str = ""
    branding_contact: str = ""
    branding_logo: str = ""
    # Research G32: the shipped app does not load a built-in module whose
    # files do not match the signed Data/SHA256SUMS. A technician who edits
    # a catalog on purpose sets this by hand in settings.json - there is no
    # checkbox, so the protection cannot be switched off by a stray click.
    allow_modified_modules: bool = False
    # The right-hand system panel folded to a slim rail (small screens).
    sysinfo_collapsed: bool = False
    # The dashboard's one-time "start here" hint was dismissed.
    first_run_seen: bool = False
    # Home mode (wave 3 U1): a beginner view that lists SAFE actions only and
    # hides the uninstaller and the job forms. Off by default, so an upgrade
    # keeps today's full ("Tech") view; the CLI ignores it.
    home_mode: bool = False
    theme: str = DEFAULT_THEME
    # The PC of the last session, so a stick last used live does not open
    # live on the next client's PC (start_on_host).
    last_host: str = ""
    # Actions of the window run through App\pfx.exe, the engine rewritten in
    # Rust (rust_engine.py). false, set by hand in settings.json, is the Python
    # engine, which also takes over when pfx.exe cannot start.
    rust_engine: bool = True

    def start_on_host(self, host: str) -> bool:
        """Back to DRY-RUN on another (or an unknown) PC; the same PC keeps
        the saved mode. True when a saved live mode was switched off."""
        same = bool(host) and host.casefold() == self.last_host.casefold()
        self.last_host = host
        if same or self.dry_run:
            return False
        self.dry_run = True
        return True

    def branding_info(self) -> dict:
        """The branding as report.py takes it (see branding.clean_branding)."""
        return branding.clean_branding({
            "company": self.branding_company,
            "company_id": self.branding_company_id,
            "contact": self.branding_contact,
            "logo": self.branding_logo,
        })


def settings_path(base_dir: Path) -> Path:
    return base_dir / "Data" / "settings.json"


# Files that are there but could not be read: never written over in this run.
_leave_alone: set[Path] = set()


def _set_aside(path: Path) -> None:
    """A damaged file is kept under another name before anything is saved."""
    try:
        os.replace(path, path.with_name(path.name + ".bad"))
    except OSError:
        _leave_alone.add(path)


def load_settings(base_dir: Path) -> Settings:
    path = settings_path(base_dir)
    _leave_alone.discard(path)
    if not path.exists():
        return Settings()
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))  # an editor may add a BOM
    except OSError:  # held by a scanner, a bad sector: the file may be fine
        _leave_alone.add(path)
        return Settings()
    # ValueError: not JSON, not UTF-8, or a number of thousands of digits.
    except (ValueError, RecursionError):
        _set_aside(path)
        return Settings()
    if not isinstance(data, dict):
        _set_aside(path)
        return Settings()
    # Validate every field by type instead of trusting the file: a hand-edited
    # "dry_run": "false" is a truthy string, and a non-bool here must never
    # silently switch DRY-RUN off - fall back to the safe default instead.
    language = data.get("language")
    dry_run = data.get("dry_run")
    ignored = data.get("winget_ignored_ids")
    updated_unknown = data.get("winget_updated_unknown")
    minutes = data.get("winget_auto_check_minutes")
    presets = data.get("custom_presets")
    technician = data.get("technician_name")
    quiet_mode = data.get("quiet_mode")
    redact = data.get("redact_for_client")
    allow_modified = data.get("allow_modified_modules")
    last_host = data.get("last_host")
    logo = branding.decode_logo(data.get("branding_logo"))
    return Settings(
        language=language if language in SUPPORTED_LANGUAGES else DEFAULT_LANGUAGE,
        dry_run=dry_run if isinstance(dry_run, bool) else True,
        winget_ignored_ids=[i for i in ignored if isinstance(i, str)] if isinstance(ignored, list) else [],
        winget_updated_unknown=(
            {k: v for k, v in updated_unknown.items() if isinstance(k, str) and isinstance(v, str)}
            if isinstance(updated_unknown, dict) else {}
        ),
        winget_auto_check_minutes=(
            minutes if isinstance(minutes, int) and not isinstance(minutes, bool) and minutes >= 0 else 0
        ),
        custom_presets=_valid_custom_presets(presets),
        technician_name=technician.strip()[:MAX_TECHNICIAN_NAME_LENGTH] if isinstance(technician, str) else "",
        # Strictly a bool: a hand-edited "quiet_mode": "false" must not be
        # read as truthy and silently change what the app sends on the wire.
        quiet_mode=quiet_mode if isinstance(quiet_mode, bool) else False,
        redact_for_client=redact if isinstance(redact, bool) else False,
        # Strictly True: a hand-edited "false" string must not lift the block.
        allow_modified_modules=allow_modified is True,
        sysinfo_collapsed=data.get("sysinfo_collapsed") is True,
        first_run_seen=data.get("first_run_seen") is True,
        home_mode=data.get("home_mode") is True,
        theme=data.get("theme") if data.get("theme") in SUPPORTED_THEMES else DEFAULT_THEME,
        last_host=last_host if isinstance(last_host, str) else "",
        # Not in the file (1.25 and older): the default. Anything but true there: off.
        rust_engine=data.get("rust_engine", True) is True,
        branding_company=branding.clean_text(data.get("branding_company"), branding.MAX_COMPANY_LENGTH),
        branding_company_id=branding.clean_text(data.get("branding_company_id"), branding.MAX_COMPANY_ID_LENGTH),
        branding_contact=branding.clean_text(data.get("branding_contact"), branding.MAX_CONTACT_LENGTH),
        # A logo that is not a valid PNG/JPEG within the limit (hand-edited,
        # cut short) is dropped rather than put into every report.
        branding_logo=logo[1] if logo is not None else "",
    )


def _valid_custom_presets(raw) -> dict[str, list[str]]:
    if not isinstance(raw, dict):
        return {}
    presets: dict[str, list[str]] = {}
    for name, ids in raw.items():
        if len(presets) >= MAX_CUSTOM_PRESETS:
            break
        if not isinstance(name, str) or not name.strip() or len(name) > MAX_PRESET_NAME_LENGTH:
            continue
        if not isinstance(ids, list):
            continue
        clean_ids = [i for i in ids if isinstance(i, str)]
        if clean_ids:
            presets[name] = clean_ids
    return presets


def save_settings(base_dir: Path, settings: Settings) -> None:
    path = settings_path(base_dir)
    if path in _leave_alone:
        # The caller says so: a new preset must not vanish without a word.
        raise OSError(f"{path.name} could not be read at start, so it is not written over")
    path.parent.mkdir(parents=True, exist_ok=True)
    # Write-then-rename so a crash or a yanked USB stick mid-write leaves the
    # previous settings.json intact instead of a truncated file.
    tmp_path = path.with_name(path.name + ".tmp")
    data = asdict(settings)
    if settings.rust_engine:
        del data["rust_engine"]  # only the user's "off" is saved, so a release can still change the default
    with open(tmp_path, "w", encoding="utf-8") as f:
        f.write(json.dumps(data, indent=2))
        f.flush()
        os.fsync(f.fileno())  # a yanked stick must not leave an empty file behind the rename
    os.replace(tmp_path, path)
