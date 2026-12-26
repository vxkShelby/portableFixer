"""redaction.py - masking personal data for the client (research G20)."""

import json
import time

import pytest

from portablefix.redaction import (
    DOMAIN, DUID, EMAIL, IP, KEY, KEY_ID, MAC, PC, SERIAL, SID, SSID, USER, account_names, local_profile_names, redact_data, redact_text,
)


@pytest.mark.parametrize(("text", "expected"), [
    (r"Deleted C:\Users\jnovak\AppData\Local\Temp\a.tmp", rf"Deleted C:\Users\{USER}\AppData\Local\Temp\a.tmp"),
    # Spaces and diacritics in the profile folder name.
    (r"C:\Users\Ján Novák\Desktop\x.txt", rf"C:\Users\{USER}\Desktop\x.txt"),
    # Other drive letter, lower case, forward slashes.
    (r"d:\users\eva\Documents", rf"d:\users\{USER}\Documents"),
    ("C:/Users/eva/Downloads/setup.exe", f"C:/Users/{USER}/Downloads/setup.exe"),
    # The profile folder itself, at the end of a line / before a quote.
    (r"Profile: C:\Users\jnovak", rf"Profile: C:\Users\{USER}"),
    ('"C:\\Users\\jnovak" removed', f'"C:\\Users\\{USER}" removed'),
    (r"C:\Users\jnovak and more text", rf"C:\Users\{USER} and more text"),
    # JSON-escaped backslashes in text that could not be parsed.
    (r'{"output": "C:\\Users\\jnovak\\AppData"}', rf'{{"output": "C:\\Users\\{USER}\\AppData"}}'),
])
def test_user_names_in_paths_are_masked(text, expected):
    assert redact_text(text) == expected


@pytest.mark.parametrize("text", [
    r"C:\Users\Public\Desktop\shortcut.lnk",
    r"C:\Users\Default\NTUSER.DAT",
    r"C:\Users\All Users\Microsoft",
    r"C:\Windows\System32\drivers\etc\hosts",
    r"C:\ProgramData\Users\x",
    "Users: 3",
])
def test_shared_profiles_and_other_paths_stay(text):
    assert redact_text(text) == text


def test_ipv4_addresses_are_masked_but_not_loopback_masks_or_public_resolvers():
    text = ("IPv4 192.168.1.10, gateway 192.168.1.1. link-local 169.254.12.3, public 85.237.1.9\n"
            "mask 255.255.255.0, loopback 127.0.0.1, none 0.0.0.0, multicast 224.0.0.251, dns 8.8.8.8 1.1.1.1")
    assert redact_text(text) == (
        f"IPv4 {IP}, gateway {IP}. link-local {IP}, public {IP}\n"
        "mask 255.255.255.0, loopback 127.0.0.1, none 0.0.0.0, multicast 224.0.0.251, dns 8.8.8.8 1.1.1.1"
    )


def test_an_address_after_a_word_ending_in_ver_is_still_masked():
    # "Server" ends in "ver" - only a real version label keeps the number.
    out = redact_text("DNSServer : 192.168.1.1\nDNS Server: 10.0.0.2\nFileVersion : 6.3.9600.1")
    assert out == f"DNSServer : {IP}\nDNS Server: {IP}\nFileVersion : 6.3.9600.1"


@pytest.mark.parametrize("text", [
    # Windows and file versions - never addresses.
    "Microsoft Windows 10.0.26100.1",
    "OS build 10.0.19045.4291",
    "PowerShell 5.1.22621.4391",
    "Driver 31.0.101.5186 (1.2.3.4.5)",
    "App v1.2.3.4",
    "Version=2.0.0.0",
    "Not an address: 999.300.1.1",
    "KB5034441 installed 2026-09-25",
    # Hex hashes and GUIDs.
    "SHA256 9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08",
    "{6F9619FF-8B86-D011-B42D-00C04FC964FF}",
    "ApplicationID='55c92734-d682-4d71-983e-d6ec3f16059f'",
    "0x80070005 HRESULT, Event ID 7031",
    # Times, timestamps and PowerShell's static member syntax.
    "Started 12:34:56, took 00:01:02",
    "2026-09-25T12:34:56.123456+00:00",
    "[System.Net.Dns]::GetHostEntry($ip); [Math]::Abs(-1); [Environment]::Exit(1)",
    # Computer names, product names and words with dashes.
    "DESKTOP-AB12CDE / LAPTOP-7Q2K9",
    "Wi-Fi, x64-based PC, UTF-8, ARM64",
    "Serial ports: 2",
    "12345-67890",
])
def test_no_false_positives(text):
    assert redact_text(text) == text


def test_ipv6_addresses_are_masked_but_not_loopback():
    text = ("Link-local fe80::1c2b:3d4e:5f60:7a8b%12\n"
            "Global 2001:db8:85a3::8a2e:370:7334 and 2a02:8308:a001:1d00:1c2b:3d4e:5f60:7a8b\n"
            "Loopback ::1")
    assert redact_text(text) == f"Link-local {IP}\nGlobal {IP} and {IP}\nLoopback ::1"


def test_mac_addresses_are_masked_in_both_notations():
    text = "Ethernet  Up  1 Gbps  00-1A-2B-3C-4D-5E\nBSSID : aa:bb:cc:dd:ee:ff"
    assert redact_text(text) == f"Ethernet  Up  1 Gbps  {MAC}\nBSSID : {MAC}"


def test_serial_numbers_are_masked_by_their_property_name():
    text = (
        "Manufacturer      : Dell Inc.\r\n"
        "SMBIOSBIOSVersion : 1.21.0\r\n"
        "SerialNumber      : 5CD1234XYZ\r\n"
        "ReleaseDate       : 01.02.2024\r\n"
    )
    out = redact_text(text)
    assert f"SerialNumber      : {SERIAL}\r\n" in out
    assert "5CD1234XYZ" not in out
    # Everything else, the BIOS version included, stays.
    assert "Dell Inc." in out and "1.21.0" in out and "01.02.2024" in out


@pytest.mark.parametrize(("text", "expected"), [
    ('{"SerialNumber": "WD-WX12A3456789"}', f'{{"SerialNumber": "{SERIAL}"}}'),
    ("SerialNumber=ABC123", f"SerialNumber={SERIAL}"),
    ("Disk Serial Number: S4EVNX0N123456", f"Disk Serial Number: {SERIAL}"),
    ("DiskSerialNumber : 0025_38B5_71B2_1234.", f"DiskSerialNumber : {SERIAL}"),
])
def test_serial_number_variants(text, expected):
    assert redact_text(text) == expected


def test_empty_serial_number_does_not_swallow_the_next_line():
    text = "SerialNumber : \r\nReleaseDate : 2024"
    assert redact_text(text) == text


def test_a_serial_number_is_masked_wherever_it_repeats():
    text = "SerialNumber : 5CD1234XYZ\nService tag 5CD1234XYZ on the sticker"
    assert redact_text(text) == f"SerialNumber : {SERIAL}\nService tag {SERIAL} on the sticker"


def test_product_keys_and_fragments_are_masked():
    text = (
        "Name              : Windows(R), Professional edition\n"
        "LicenseStatus     : 1\n"
        "PartialProductKey : 3V66T\n"
        "Full key VK7JG-NPHTM-C97JM-9MPGT-3V66T, masked XXXXX-XXXXX-XXXXX-XXXXX-3V66T, product ID 00330-80000-00000-AA946"
    )
    out = redact_text(text)
    assert f"PartialProductKey : {KEY}\n" in out
    assert out.endswith(f"Full key {KEY}, masked {KEY}, product ID {KEY}")
    assert "LicenseStatus     : 1" in out


def test_wifi_ssid_and_the_profile_naming_it_are_masked():
    text = (
        "    Name                   : Wi-Fi\r\n"
        "    SSID                   : Novakovci Home 5G\r\n"
        "    BSSID                  : aa:bb:cc:dd:ee:ff\r\n"
        "    Profile                : Novakovci Home 5G\r\n"
        "    Signal                 : 92%\r\n"
    )
    out = redact_text(text)
    assert "Novakovci" not in out
    assert f"SSID                   : {SSID}\r\n" in out
    assert f"Profile                : {SSID}\r\n" in out
    assert f"BSSID                  : {MAC}\r\n" in out
    assert "Name                   : Wi-Fi" in out and "92%" in out


def test_a_short_ssid_is_not_masked_everywhere():
    # A two-letter network name would eat ordinary words elsewhere.
    out = redact_text("SSID : AB\nABC and AB")
    assert out == f"SSID : {SSID}\nABC and AB"


def test_kept_values_are_never_masked():
    # A computer name can look like a product-key fragment, and the
    # technician/client typed their fields on purpose.
    text = "Computer ABCD1-EFGH2 checked, client ABC12-DEF34, other ZZZZ1-YYYY2"
    out = redact_text(text, keep=["abcd1-efgh2", "ABC12-DEF34"])
    assert out == f"Computer ABCD1-EFGH2 checked, client ABC12-DEF34, other {KEY}"


def test_redaction_is_idempotent():
    text = (r"C:\Users\jnovak\x 192.168.1.10 00-1A-2B-3C-4D-5E SerialNumber : ABC123 "
            "VK7JG-NPHTM-C97JM-9MPGT-3V66T fe80::1c2b:3d4e")
    once = redact_text(text)
    assert redact_text(once) == once
    for secret in ("jnovak", "192.168.1.10", "00-1A-2B", "ABC123", "VK7JG", "fe80"):
        assert secret not in once


@pytest.mark.parametrize("value", ["", None, 5])
def test_non_text_passes_through(value):
    assert redact_text(value) == value


def test_redact_data_walks_json_and_keeps_structure():
    data = {
        "run_id": "20260925T100000-abcd",
        "hostname": "DESKTOP-AB12C",
        "generated_at": "2026-09-25T10:00:00+00:00",
        "job": {"technician": "Ján", "client": r"C:\Users\ignored-on-purpose", "note": "192.168.1.10"},
        "snapshot_before": {"free_gb": 10.5, "temp_bytes": 123},
        "actions": [
            {"timestamp": "2026-09-25T10:00:01+00:00", "module_id": "m06_network", "action_id": "net_wifi_diagnostics",
             "exit_code": 0, "dry_run": False, "output": "SSID : CafeNet\nBSSID : aa:bb:cc:dd:ee:ff"},
            {"timestamp": "2026-09-25T10:00:02+00:00", "module_id": "m06_network", "action_id": "net_ip_config_report",
             "exit_code": 0, "dry_run": False, "output": "Connected to CafeNet with 10.0.0.23", "warned": None},
        ],
    }
    out = redact_data(data)
    assert out is not data
    # Untouched input: redaction never changes what it was given.
    assert data["actions"][0]["output"].startswith("SSID : CafeNet")
    assert out["run_id"] == data["run_id"] and out["hostname"] == data["hostname"]
    assert out["job"] == data["job"]
    assert out["snapshot_before"] == {"free_gb": 10.5, "temp_bytes": 123}
    assert out["actions"][0]["output"] == f"SSID : {SSID}\nBSSID : {MAC}"
    # The SSID named by key in one action is masked in the other one too.
    assert out["actions"][1]["output"] == f"Connected to {SSID} with {IP}"
    assert out["actions"][1]["warned"] is None and out["actions"][1]["exit_code"] == 0
    json.dumps(out)


def test_redact_data_keeps_the_hostname_inside_command_output():
    data = {"hostname": "PC-AB123-CD456", "output": "Computer PC-AB123-CD456 at 192.168.0.5"}
    out = redact_data(data, keep=["PC-AB123-CD456"])
    assert out["output"] == f"Computer PC-AB123-CD456 at {IP}"


@pytest.mark.parametrize(("text", "expected"), [
    # Format-List (m02 stale-profile preview): a full name ends the line.
    (r"LocalPath : C:\Users\Jan Novak", rf"LocalPath : C:\Users\{USER}"),
    ("LocalPath : C:\\Users\\Ján Novák Starší\r\nLastUseTime : 1.9.2024", f"LocalPath : C:\\Users\\{USER}\r\nLastUseTime : 1.9.2024"),
    # Format-Table row: the column gap ends it.
    ("C:\\Users\\Jan Novak     9/1/2024 10:00:00", f"C:\\Users\\{USER}     9/1/2024 10:00:00"),
    ('"C:\\Users\\Jan Novak"', f'"C:\\Users\\{USER}"'),
])
def test_a_profile_name_with_a_space_at_the_end_of_a_value_is_masked_whole(text, expected):
    assert redact_text(text) == expected


def test_profile_names_from_paths_are_masked_everywhere_in_the_document():
    # m04 ProfileList check: the User column prints COMPUTER\name.
    text = ("User                 Path\r\n"
            "----                 ----\r\n"
            "DESKTOP-X\\Jan Novak  C:\\Users\\Jan Novak\\\r\n"
            "Owner jan novak signed in")
    out = redact_text(text, keep=["DESKTOP-X"])
    assert "Novak" not in out and "novak" not in out
    assert f"DESKTOP-X\\{USER}  C:\\Users\\{USER}\\" in out
    assert out.endswith(f"Owner {USER} signed in")


def test_profile_names_passed_in_are_masked_everywhere():
    assert redact_text(r"User : DESKTOP-X\Jan Novak", mask=["Jan Novak"]) == rf"User : DESKTOP-X\{USER}"
    # Across a whole report / audit log too, the path in another entry.
    out = redact_data([{"output": r"DESKTOP-X\eva"}, {"output": r"C:\Users\eva\Desktop"}])
    assert out == [{"output": rf"DESKTOP-X\{USER}"}, {"output": rf"C:\Users\{USER}\Desktop"}]


def test_generic_account_names_are_not_masked_outside_paths():
    text = r"C:\Users\Administrator\Desktop - Administrator, user and Public stay"
    assert redact_text(text, mask=["Administrator", "user", "Public", "ab"]) == (
        rf"C:\Users\{USER}\Desktop - Administrator, user and Public stay")


def test_local_profile_names_lists_the_folders_but_not_the_shared_ones(tmp_path):
    for name in ("Jan Novak", "eva", "Public", "Default", "All Users"):
        (tmp_path / name).mkdir()
    (tmp_path / "desktop.ini").write_text("x", encoding="utf-8")
    assert local_profile_names(tmp_path) == ["Jan Novak", "eva"]
    assert local_profile_names(tmp_path / "missing") == []


def test_versions_in_a_driver_version_table_column_stay():
    # m10 drv_stale_report / drv_unsigned_report: Format-Table with DriverVersion.
    text = ("\r\nDeviceName             DriverVersion Manufacturer\r\n"
            "----------             ------------- ------------\r\n"
            "Intel Chipset          10.1.18.2     Intel\r\n"
            "Wi-Fi at 192.168.1.5   1.33.0.0      Realtek\r\n"
            "\r\n"
            "Gateway 10.1.18.2")
    out = redact_text(text)
    assert "Intel Chipset          10.1.18.2     Intel" in out
    assert f"Wi-Fi at {IP}   1.33.0.0      Realtek" in out
    # Outside the table the same number is an address again.
    assert out.endswith(f"Gateway {IP}")


@pytest.mark.parametrize("header", [
    "Name     Id       Version  Available  Source",
    "Názov    Id       Verzia   K dispozícii  Zdroj",
    "Name     Id       Spalte3  Spalte4    Quelle",  # unknown header words: by the cells
])
def test_winget_version_and_available_columns_are_not_addresses(header):
    # m20 winget list / upgrade: every 4-part version <= 255 became <ip>
    # under the "Available" column and under localized headers.
    text = (f"{header}\n"
            "-----------------------------------------------\n"
            "Foo      Foo.Bar  1.2.3.4  1.2.3.5    winget\n"
            "Baz      Baz.Qux  10.0.1.2 10.0.2.0   winget\n"
            "\nGateway 10.0.1.2")
    out = redact_text(text)
    assert IP not in out.split("\n\n")[0]
    assert out.endswith(f"Gateway {IP}")


def test_a_common_word_as_ssid_or_serial_is_masked_only_on_its_own_line():
    text = ("SSID : Home\nOS : Windows 11 Home\n"
            "SerialNumber : Default string\nBaseBoard : Default string")
    assert redact_text(text) == (
        f"SSID : {SSID}\nOS : Windows 11 Home\nSerialNumber : {SERIAL}\nBaseBoard : Default string")
    out = redact_data([{"output": "SSID : Home"}, {"output": "OS : Windows 11 Home"}])
    assert out[1]["output"] == "OS : Windows 11 Home"


def test_pathological_inputs_stay_fast():
    started = time.monotonic()
    assert redact_text("SerialNumber : a" + " " * 40000 + "b") == f"SerialNumber : {SERIAL}"
    assert redact_text("SSID : a" + " " * 40000 + "b") == f"SSID : {SSID}"
    # Many collected values over a large log: one regex per value per
    # string used to take minutes.
    entries = [{"output": f"SSID : net{i:05d}\nSerialNumber : SN{i:06d}\n" + "data C:\\Users\\jan\\x " * 50}
               for i in range(1000)]
    entries.append({"output": "joined net00007 and net00999"})
    out = redact_data(entries)
    assert out[-1]["output"] == f"joined {SSID} and {SSID}"
    assert time.monotonic() - started < 20


def test_job_tooltip_says_the_undo_ps1_copy_is_for_reading_only():
    from portablefix.i18n import translate

    assert "undo.ps1 v balíku je len na čítanie" in translate("job_redact_tooltip", "sk")
    assert "copy of undo.ps1 is for reading only" in translate("job_redact_tooltip", "en")


def test_account_names_takes_the_account_part_of_domain_names():
    assert account_names(["AzureAD\\JanNovak", "PC\\klient", "eva", "", "  ", None]) == [
        "JanNovak", "klient", "eva",
    ]


def test_network_profile_name_is_masked_like_the_ssid():
    # Get-NetIPConfiguration | Format-List (m06 net_ip_config_report).
    text = ("InterfaceAlias       : Wi-Fi\r\n"
            "InterfaceIndex       : 12\r\n"
            "InterfaceDescription : Intel(R) Wi-Fi 6 AX201 160MHz\r\n"
            "NetProfile.Name      : MojaWifi-5G\r\n"
            "IPv4Address          : 192.168.1.23\r\n"
            "IPv4DefaultGateway   : 192.168.1.1\r\n"
            "DNSServer            : 192.168.1.1\r\n"
            "\r\nnetsh: Profile : MojaWifi-5G\r\n    All User Profile     : MojaWifi-5G\r\n"
            "connected to MojaWifi-5G")
    out = redact_text(text)
    assert "MojaWifi" not in out
    assert f"NetProfile.Name      : {SSID}" in out
    assert out.endswith(f"connected to {SSID}")


def test_domain_is_masked_with_its_netbios_prefix_but_workgroup_stays():
    # Get-CimInstance Win32_ComputerSystem | Format-List (m01 computer_info).
    text = ("Domain              : contoso.local\r\n"
            "Manufacturer        : Dell Inc.\r\n"
            "PartOfDomain        : True\r\n"
            "DomainRole          : 1\r\n"
            "UserName            : CONTOSO\\jnovak\r\n"
            "PrimaryDnsSuffix : contoso.local\r\n"
            "Connection-specific DNS Suffix  . : contoso.local\r\n")
    out = redact_text(text)
    assert "contoso" not in out.lower()
    assert f"Domain              : {DOMAIN}" in out
    assert f"UserName            : {DOMAIN}\\{USER}" in out
    assert "DomainRole          : 1" in out
    assert redact_text("Domain : WORKGROUP\nProfile : Public") == f"Domain : WORKGROUP\nProfile : {SSID}"
    assert redact_text("Domain : WORKGROUP\nC:\\Users\\Public\\x") == "Domain : WORKGROUP\nC:\\Users\\Public\\x"


def test_a_short_kept_value_does_not_make_redaction_quadratic():
    # keep=["1"] (a job number) over a log of addresses took minutes.
    started = time.monotonic()
    out = redact_text("1.2.3.4 " * 50000, keep=["1"])
    assert time.monotonic() - started < 3
    assert out == f"{IP} " * 50000


@pytest.mark.parametrize(("text", "expected"), [
    ("UserEmail : jan.novak@firma.sk", f"UserEmail : {EMAIL}"),
    ("call jan+pc@firma-x.co.uk today", f"call {EMAIL} today"),
    ("User SID S-1-5-21-1234567890-987654321-55555-1001 here", f"User SID S-1-5-21-{SID}-1001 here"),
    (r"HKU\S-1-5-21-1234567890-987654321-55555\Software", rf"HKU\S-1-5-21-{SID}\Software"),
    # The well-known SIDs name no one.
    ("S-1-5-18 and S-1-5-32-544", "S-1-5-18 and S-1-5-32-544"),
    (r"\\PC01\c$\Users\jano\Desktop", rf"\\{PC}\c$\Users\{USER}\Desktop"),
    (r'{"p": "\\\\PC01\\c$\\Users\\jano\\x"}', rf'{{"p": "\\\\{PC}\\c$\\Users\\{USER}\\x"}}'),
])
def test_emails_sids_and_admin_share_paths_are_masked(text, expected):
    assert redact_text(text) == expected


def test_local_account_names_are_masked_in_the_report_by_default(monkeypatch):
    # Get-LocalUser lists accounts without a profile folder too.
    from portablefix import redaction
    from portablefix.report import redact_report_data

    monkeypatch.setattr(redaction, "local_profile_names", lambda: [])
    monkeypatch.setattr(redaction, "local_account_names", lambda: ["Marienka"])
    table = "Name      Enabled\n----      -------\nMarienka  True\nGuest     False"
    out = redact_report_data({"run_id": "r", "hostname": "PC", "job": {}, "actions": [{"output": table}]})
    assert out["actions"][0]["output"] == f"Name      Enabled\n----      -------\n{USER}  True\nGuest     False"


def test_local_account_names_returns_strings_or_nothing():
    from portablefix.redaction import local_account_names

    names = local_account_names()
    assert all(isinstance(n, str) and n for n in names)
    assert "Administrator" not in names and "Guest" not in names


def test_report_target_user_sid_is_masked():
    from portablefix.report import redact_report_data

    data = {"run_id": "r", "hostname": "PC", "job": {},
            "target_user": {"status": "same", "user": "CONTOSO\\jnovak", "sid": "S-1-5-21-111-222-333-1001"}}
    out = redact_report_data(data, mask=[])
    assert out["target_user"]["sid"] == f"S-1-5-21-{SID}-1001"
    assert out["target_user"]["user"] == f"CONTOSO\\{USER}"


def test_bitlocker_key_protector_ids_are_masked():
    text = ("BitLocker protects C: - have the recovery key at hand. Recovery key ID: "
            "{1A2B3C4D-0000-1111-2222-333344445555}, 9f8e7d6c-aaaa-bbbb-cccc-ddddeeeeffff\n"
            "KeyProtectorId : {1A2B3C4D-0000-1111-2222-333344445555}\n"
            "Driver class {4d36e967-e325-11ce-bfc1-08002be10318} stays")
    out = redact_text(text)
    assert out == (f"BitLocker protects C: - have the recovery key at hand. Recovery key ID: {KEY_ID}\n"
                   f"KeyProtectorId : {KEY_ID}\n"
                   "Driver class {4d36e967-e325-11ce-bfc1-08002be10318} stays")
    assert redact_text(out) == out


def test_a_missing_recovery_key_id_line_is_left_alone():
    text = "Recovery key ID: no recovery password protector"
    assert redact_text(text) == text


@pytest.mark.parametrize("text", [
    # Documents CURRENT behaviour, not a promise: masking these classes is an open privacy-policy
    # decision. If one starts being masked, update this test together with the README.
    r"Share \FILESRV\data mapped",
])
def test_known_not_masked_unc_server_names_and_urls(text):
    assert redact_text(text) == text


# --- the computer's own name (hosts=) ---------------------------------------


@pytest.mark.parametrize(("text", "expected"), [
    # in a path / UNC share
    (r"\\JAN-LAPTOP\share\file.txt", rf"\\{PC}\share\file.txt"),
    (r"\\JAN-LAPTOP\C$\Windows", rf"\\{PC}\C$\Windows"),
    # FQDN: only the host label goes, the domain is another rule's business
    ("JAN-LAPTOP.contoso.local is up", f"{PC}.contoso.local is up"),
    ("ping jan-laptop.lan", f"ping {PC}.lan"),
    # mixed case and the NetBIOS "HOST\account" form
    ("Jan-Laptop and jan-LAPTOP", f"{PC} and {PC}"),
    (r"JAN-LAPTOP\Administrator", rf"{PC}\Administrator"),
    # punctuation around it
    ("Computer: JAN-LAPTOP, checked", f"Computer: {PC}, checked"),
])
def test_hostname_is_masked_as_a_whole_word(text, expected):
    assert redact_text(text, hosts=["JAN-LAPTOP"]) == expected


@pytest.mark.parametrize("text", [
    "JAN-LAPTOP2 and JAN-LAPTOP-OLD and XJAN-LAPTOP",  # another name that contains it
    "MYJAN-LAPTOPS",
])
def test_a_name_inside_another_word_is_not_masked(text):
    assert redact_text(text, hosts=["JAN-LAPTOP"]) == text


def test_a_plain_word_hostname_does_not_hit_longer_words_or_hyphenated_names():
    out = redact_text("DESKTOP-AB12C, Desktops, desktop folder, DESKTOP", hosts=["desktop"])
    assert out == f"DESKTOP-AB12C, Desktops, {PC} folder, {PC}"


@pytest.mark.parametrize("host", ["", "A", "PC", "  ", None, 5])
def test_short_or_empty_hostnames_are_ignored(host):
    text = r"PC pc A, PC\share"
    assert redact_text(text, hosts=[host]) == text


def test_hostname_wins_over_keep_and_the_key_rule():
    # A hostname that looks like a product-key fragment, once kept on purpose.
    out = redact_text("on ABCD1-EFGH2, key VK7JG-NPHTM-C97JM", keep=["ABCD1-EFGH2"], hosts=["ABCD1-EFGH2"])
    assert out == f"on {PC}, key {KEY}"


def test_hostname_masking_is_idempotent_and_off_without_hosts():
    text = r"\\JAN-LAPTOP\share JAN-LAPTOP.lan"
    # A UNC server is masked anyway (review S7); the bare name only with hosts.
    assert redact_text(text) == rf"\\{PC}\share JAN-LAPTOP.lan"
    once = redact_text(text, hosts=["JAN-LAPTOP"])
    assert redact_text(once, hosts=["JAN-LAPTOP"]) == once


def test_redact_data_masks_the_hostname_field_and_the_text_only_with_hosts():
    data = {"hostname": "JAN-LAPTOP", "run_id": "r1", "job": {"note": "JAN-LAPTOP"},
            "output": r"Connected \\JAN-LAPTOP\share from 192.168.0.5"}
    assert redact_data(data)["hostname"] == "JAN-LAPTOP"
    out = redact_data(data, keep=["JAN-LAPTOP"], hosts=["jan-laptop"])
    assert out["hostname"] == PC and out["run_id"] == "r1"
    assert out["job"] == data["job"]  # the technician's own entry
    assert out["output"] == rf"Connected \\{PC}\share from {IP}"


def test_local_hostnames_reads_the_environment_and_the_socket(monkeypatch):
    from portablefix import redaction

    monkeypatch.setenv("COMPUTERNAME", "JAN-LAPTOP")
    monkeypatch.setattr(redaction.socket, "gethostname", lambda: "jan-laptop.contoso.local")
    assert redaction.local_hostnames() == ["JAN-LAPTOP", "jan-laptop.contoso.local"]
    monkeypatch.delenv("COMPUTERNAME")

    def broken():
        raise OSError

    monkeypatch.setattr(redaction.socket, "gethostname", broken)
    assert redaction.local_hostnames() == []


def test_redacted_report_masks_this_pcs_name_everywhere_but_not_when_unredacted(monkeypatch):
    from portablefix import redaction
    from portablefix.report import redact_report_data

    monkeypatch.setattr(redaction, "local_hostnames", lambda: ["JAN-LAPTOP"])
    data = {"run_id": "r", "hostname": "JAN-LAPTOP", "job": {"technician": "Ján"},
            "actions": [{"output": r"Share \\JAN-LAPTOP\scans, host jan-laptop.contoso.local"}]}
    out = redact_report_data(data, mask=[])
    assert out["hostname"] == PC
    assert out["actions"][0]["output"] == rf"Share \\{PC}\scans, host {PC}.contoso.local"
    assert data["hostname"] == "JAN-LAPTOP"  # the input is never changed


def test_wifi_key_material_is_masked_in_every_form_netsh_prints_it():
    text = (
        "    Key Content            : My pass phrase 1!\n"
        "<keyMaterial>s3cr3t pw</keyMaterial>\n"
        "KeyMaterial : hunter2\n"
        "Authentication         : WPA2-Personal"
    )
    out = redact_text(text)
    assert out == (
        f"    Key Content            : {KEY}\n"
        f"<keyMaterial>{KEY}</keyMaterial>\n"
        f"KeyMaterial : {KEY}\n"
        "Authentication         : WPA2-Personal"
    )
    assert redact_text(out) == out


def test_firmware_product_key_is_masked_by_label_and_by_shape():
    out = redact_text("OA3xOriginalProductKey : VK7JG-NPHTM-C97JM-9MPGT-3V66T\nNote: key VK7JG-NPHTM-C97JM-9MPGT-3V66T saved")
    assert out == f"OA3xOriginalProductKey : {KEY}\nNote: key {KEY} saved"
    # A value the 5x5 shape would miss still goes when it follows the label.
    assert redact_text("OA3xOriginalProductKey : AB12") == f"OA3xOriginalProductKey : {KEY}"


def test_bitlocker_recovery_password_is_masked_but_not_a_longer_number():
    password = "123456-234567-345678-456789-567890-678901-789012-890123"
    assert redact_text(f"RecoveryPassword : {password}") == f"RecoveryPassword : {KEY}"
    assert redact_text(f"typed {password} here") == f"typed {KEY} here"
    # Seven groups, or a ninth one, are not a recovery password.
    seven = "123456-234567-345678-456789-567890-678901-789012"
    assert redact_text(seven) == seven
    assert redact_text(password + "-111111") == password + "-111111"


def test_redact_data_masks_the_reinstall_secrets_inside_action_output():
    report = {"results": [{"output": "Key Content : pw123\nOA3xOriginalProductKey : VK7JG-NPHTM-C97JM-9MPGT-3V66T"}]}
    out = redact_data(report)
    assert out["results"][0]["output"] == f"Key Content : {KEY}\nOA3xOriginalProductKey : {KEY}"


# --- review S7: gaps found by running redact_text ----------------------------


@pytest.mark.parametrize(("text", "expected"), [
    # Printer port names (m14): "_" is no longer a word edge for an address.
    ("PortName : IP_192.168.1.50", f"PortName : IP_{IP}"),
    ("Name : 192.168.1.50_1", f"Name : {IP}_1"),
    # UNC servers, also JSON-escaped; an IPv4 server is an <ip>.
    (r"Path: \\FILESRV01\share\docs", rf"Path: \\{PC}\share\docs"),
    (r"Root : \\nas-01.contoso.local\backup", rf"Root : \\{PC}\backup"),
    (r'{"p": "\\\\FILESRV01\\share"}', rf'{{"p": "\\\\{PC}\\share"}}'),
    (r"Server : \\FILESRV01", rf"Server : \\{PC}"),
    (r"\\192.168.1.20\scans", rf"\\{IP}\scans"),
    # Entra ID SIDs: no RID to keep.
    ("SID : S-1-12-1-1234567890-1234567890-1234567890-1234567890", f"SID : S-1-12-1-{SID}"),
    (r"HKU\S-1-12-1-11-22-33-44_Classes", rf"HKU\S-1-12-1-{SID}_Classes"),
    (r"cd 'C:\Users\O''Brien'", rf"cd 'C:\Users\{USER}'"),
    (r"'C:\Users\Public' 'a\b'", r"'C:\Users\Public' 'a\b'"),
    # DOMAIN\user as a labelled value, AzureAD\Name anywhere.
    (r"Owner : CONTOSO\jnovak", rf"Owner : CONTOSO\{USER}"),
    (r'"UserName": "CONTOSO\\jnovak"', rf'"UserName": "CONTOSO\\{USER}"'),
    (r"Run As User: CONTOSO\Jan Novak", rf"Run As User: CONTOSO\{USER}"),
    (r"signed in as AzureAD\JanNovak today", rf"signed in as AzureAD\{USER} today"),
    # Machine identifiers and the Slovak/Czech serial and Wi-Fi key labels.
    ("Service Tag: 7XK2L33", f"Service Tag: {SERIAL}"),
    ("UUID : 4C4C4544-0042-3510-8048-B7C04F4B3233", f"UUID : {SERIAL}"),
    ("MachineGuid : 1b2c3d4e-1111-2222-3333-444455556666", f"MachineGuid : {SERIAL}"),
    ("IMEI: 356938035643809", f"IMEI: {SERIAL}"),
    ("Sériové číslo: PF2ABCDE", f"Sériové číslo: {SERIAL}"),
    ("Výrobní číslo : PF2ABCDE", f"Výrobní číslo : {SERIAL}"),
    ("Kľúčový obsah          : tajneheslo123", f"Kľúčový obsah          : {KEY}"),
    ("Obsah klíče : tajneheslo123", f"Obsah klíče : {KEY}"),
    # ipconfig's dotted labels, English, Slovak and Czech.
    ("Connection-specific DNS Suffix  . : contoso.local", f"Connection-specific DNS Suffix  . : {DOMAIN}"),
    ("Primary Dns Suffix  . . . . . . . : corp.contoso.com", f"Primary Dns Suffix  . . . . . . . : {DOMAIN}"),
    ("Prípona DNS pre konkrétne pripojenie . . : contoso.local",
     f"Prípona DNS pre konkrétne pripojenie . . : {DOMAIN}"),
    ("Primárna prípona DNS . . . : contoso.local", f"Primárna prípona DNS . . . : {DOMAIN}"),
    ("Přípona DNS podle připojení . . . : contoso.local", f"Přípona DNS podle připojení . . . : {DOMAIN}"),
    ("Seznam přípon pro hledání DNS . : contoso.local", f"Seznam přípon pro hledání DNS . : {DOMAIN}"),
])
def test_review_s7_gaps_are_masked(text, expected):
    out = redact_text(text)
    assert out == expected
    assert redact_text(out) == out


@pytest.mark.parametrize("text", [
    # Device paths, the loopback share and an escaped local path are no UNC servers.
    r"Get-ChildItem \\?\C:\Windows and \\.\pipe\x and \\localhost\c$ and \\wsl.localhost\Ubuntu",
    r'{"p": "C:\\Windows\\System32"}',
    # Built-in accounts and groups name no one; neither do registry and paths.
    r"NT AUTHORITY\SYSTEM  BUILTIN\Administrators  NT SERVICE\TrustedInstaller  Window Manager\DWM-1",
    r"Owner : BUILTIN\Administrators",
    r"Owner : NT AUTHORITY\SYSTEM",
    r"User : PC\Administrator",
    r"Name : HKLM\Software",
    r"HKLM\SOFTWARE\Microsoft HKCU\Software C:\Windows\System32 Microsoft\Windows",
    # Unlabelled DOMAIN\user is not told from a path.
    r"copied Microsoft\Windows to backup",
    # Well-known SIDs, versions and ordinary underscores.
    "S-1-5-18 S-1-5-32-544 S-1-12-1",
    "FileVersion : 6.3.9600.1 file_1.2.3.4.5 KB_10.0.19041.1",
    "Serial port COM1 ready",
])
def test_review_s7_does_not_over_redact(text):
    assert redact_text(text) == text


def test_the_surname_of_a_full_profile_name_is_masked_on_its_own():
    out = redact_text("Novak signed in; Jan said hi; Novakova; Test-Path ok", mask=["Jan Novak", "John Test"])
    # The surname alone goes; the short first name and short words stay.
    assert out == f"{USER} signed in; Jan said hi; Novakova; Test-Path ok"


def test_a_labelled_domain_account_is_masked_elsewhere_too():
    out = redact_text("Owner : CONTOSO\\jnovak\nlast logon by jnovak")
    assert out == f"Owner : CONTOSO\\{USER}\nlast logon by {USER}"


@pytest.mark.parametrize(("text", "expected"), [
    # K15 leftovers: the registered owner, also where else it is printed.
    ("RegisteredOwner : Jan Novak\nOwner of Jan Novak's PC", f"RegisteredOwner : {USER}\nOwner of {USER}'s PC"),
    ("Registered Owner:          Jan Novak", f"Registered Owner:          {USER}"),
    # C2-8: generic words of a default owner ("Windows") are not masked
    # alone; the whole owner and a real surname still are.
    ("RegisteredOwner : Utilisateur Windows\nOS Name: Microsoft Windows 11 Pro\nC:\\Windows\\System32",
     f"RegisteredOwner : {USER}\nOS Name: Microsoft Windows 11 Pro\nC:\\Windows\\System32"),
    ("RegisteredOwner : Windows User\nWindows Update by Windows User",
     f"RegisteredOwner : {USER}\nWindows Update by {USER}"),
    ("RegisteredOwner : Jane Doe\nsigned Jane Doe", f"RegisteredOwner : {USER}\nsigned {USER}"),
    ("RegisteredOwner : Jan Novakova\nfile of Novakova", f"RegisteredOwner : {USER}\nfile of {USER}"),
    # The serial inside a device instance path, not the rest of the path.
    (r"PNPDeviceID : USBSTOR\DISK&VEN_SANDISK&PROD_ULTRA&REV_1.00\4C530001231122115142&0",
     rf"PNPDeviceID : USBSTOR\DISK&VEN_SANDISK&PROD_ULTRA&REV_1.00\{SERIAL}&0"),
    ('"DeviceID": "USB\\\\VID_0781&PID_5581\\\\4C530001231122115142"',
     f'"DeviceID": "USB\\\\VID_0781&PID_5581\\\\{SERIAL}"'),
    (r"DeviceID : \\.\PHYSICALDRIVE0", r"DeviceID : \\.\PHYSICALDRIVE0"),
    (r"DeviceID : PCI\VEN_8086&DEV_A0E8\3&11583659&0&A8", r"DeviceID : PCI\VEN_8086&DEV_A0E8\3&11583659&0&A8"),
    ("ICCID: 8942101234567890123", f"ICCID: {SERIAL}"),
    ("Obsah kľúča : tajne heslo", f"Obsah kľúča : {KEY}"),
    # Over-masking: a Microsoft\ path under "Name" is not an account.
    ("Name : Microsoft\\Edge Update\nEdge Update ok", "Name : Microsoft\\Edge Update\nEdge Update ok"),
    ("Name : CONTOSO\\jnovak", f"Name : CONTOSO\\{USER}"),
])
def test_redaction_leftovers(text, expected):
    assert redact_text(text) == expected


# --- review 3 M4 / L1: secrets in command lines and URLs, SSID forms, DUID ---

_SECRET_CASES = [
    ("curl --password Tajne123 ftp://x", f"curl --password {KEY} ftp://x"),
    ("wget --ftp-pass X1 --user=a", f"wget --ftp-pass {KEY} --user=a"),
    ("cmd --api-key=abc123 --verbose", f"cmd --api-key={KEY} --verbose"),
    ('tool --token "a b c" next', f'tool --token "{KEY}" next'),
    ("cmdkey /add:srv /user:jan /pass:Tajne123", f"cmdkey /add:srv /user:jan /pass:{KEY}"),
    ("plink -ssh -pw Tajne123 root@host", f"plink -ssh -pw {KEY} root@host"),
    ("New-LocalUser -Name x -Password Tajne123", f"New-LocalUser -Name x -Password {KEY}"),
    ("sshpass -p Tajne123 ssh x", f"sshpass -p {KEY} ssh x"),
    ("mysqldump -u root -pTajne123 db", f"mysqldump -u root -p{KEY} db"),
    ("password=X; server=db", f"password={KEY}; server=db"),
    ("Server=db;User Id=sa;Password=Tajne123;", f"Server=db;User Id=sa;Password={KEY};"),
    ("DB_PASSWORD=hunter2 AWS_SECRET_ACCESS_KEY=abcd", f"DB_PASSWORD={KEY} AWS_SECRET_ACCESS_KEY={KEY}"),
    ('{"api_key": "abc 123", "x": 1}', f'{{"api_key": "{KEY}", "x": 1}}'),
    ("{'secret': 'x y'} token: abc", f"{{'secret': '{KEY}'}} token: {KEY}"),
    ("https://x/api?apikey=abc123&q=1", f"https://x/api?apikey={KEY}&q=1"),
    ("Fetch https://example.com/dl?token=abc123SECRET&x=1", f"Fetch https://example.com/dl?token={KEY}&x=1"),
    ("https://a.blob.core.windows.net/c/f?sv=2022-11-02&sig=AbC%2Bd%3D&se=1",
     f"https://a.blob.core.windows.net/c/f?sv=2022-11-02&sig={KEY}&se=1"),
    ("https://app/cb?code=4/0AY0e&state=x&access_token=ya29.x",
     f"https://app/cb?code={KEY}&state=x&access_token={KEY}"),
    ("Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.abc", f"Authorization: Bearer {KEY}"),
    ("Authorization: Basic dXNlcjpUYWpuZTEyMw==", f"Authorization: Basic {KEY}"),
    ("curl -H 'bearer 0123456789abcdefXYZ'", f"curl -H 'bearer {KEY}'"),
    ("POST https://hooks.slack.com/services/T000/B000/XXXXXXXX ok", f"POST https://hooks.slack.com/services/{KEY} ok"),
    ("http://peter:Tajne123@proxy:3128", f"http://{USER}:{KEY}@proxy:3128"),
    # Masked by accident through the e-mail rule before.
    ("ProxyServer : http://peter:Tajne123@proxy.firma.sk:3128",
     f"ProxyServer : http://{USER}:{KEY}@proxy.firma.sk:3128"),
    # Security review: quoted tool passwords, escaped quotes, userinfo forms,
    # secrets holding ";" "," "&" or a leading "-".
    ("sshpass -p 'Taj ne' ssh x; mysql -u r -p\"a b\" db", f"sshpass -p '{KEY}' ssh x; mysql -u r -p\"{KEY}\" db"),
    (r'{"output": "--password \"a b\" -x, password=\"c d\", \"api_key\": \"e f\""}',
     rf'{{"output": "--password \"{KEY}\" -x, password=\"{KEY}\", \"api_key\": \"{KEY}\""}}'),
    ("password=&quot;a b&quot; x.cgi?a=1&amp;token=abc&amp;b=2",
     f"password=&quot;{KEY}&quot; x.cgi?a=1&amp;token={KEY}&amp;b=2"),
    ("http://:Tajne123@proxy:3128 http://jan:p@ss@proxy/x http://jan@proxy ssh://git@host/r",
     f"http://:{KEY}@proxy:3128 http://{USER}:{KEY}@proxy/x http://{USER}@proxy ssh://git@host/r"),
    ("password=a,b&c!;x token: -abc,def --password=-xyz --pass=a;b",
     f"password={KEY};x token: {KEY} --password={KEY} --pass={KEY}"),
    ("sshpass -p a;b ssh x; password=a&amp;b&#x27;c;Server=db", f"sshpass -p {KEY} ssh x; password={KEY};Server=db"),
    ("http://jan:p#ss?w@proxy/x http://:a?b#c@proxy", f"http://{USER}:{KEY}@proxy/x http://:{KEY}@proxy"),
    ("http://jan:p@ss#w@proxy/x", f"http://{USER}:{KEY}@proxy/x"),
    # A command-line value runs to the blank: a following secret is masked with it.
    ("--pass=a;--token=b x --pass=a;/pwd:b y --pass=a;password=b z --pass=a;sshpass -p b",
     f"--pass={KEY} x --pass={KEY} y --pass={KEY} z --pass={KEY} -p {KEY}"),
    ("password=;a;b x", f"password={KEY};b x"),
    # Round 5: every rule runs on the original text and the union is masked.
    ('--pass=a;--token b x --pass=a;--token "b c" y --pass=a;password="b c" z --pass=a;--token=b',
     f'--pass={KEY} {KEY} x --pass={KEY} "{KEY}" y --pass={KEY}"{KEY}" z --pass={KEY}'),
    ('password=;secret="x y" token: ""', f'password=;secret="{KEY}" token: "{KEY}"'),
    ("password=a&b;c=1 password=a&lt;b;c=1", f"password={KEY};c=1 password={KEY};c=1"),
    ('    SSID name              : "Novakovci 5G"', f'    SSID name              : "{SSID}"'),
    ("Profile Novakovci 5G is added on interface Wi-Fi.\nconnected to Novakovci 5G",
     f"Profile {SSID} is added on interface Wi-Fi.\nconnected to {SSID}"),
    ('Profile "Novakovci 5G" is deleted from interface "Wi-Fi".', f'Profile "{SSID}" is deleted from interface "Wi-Fi".'),
    ("    Profil všetkých používateľov : Novakovci 5G", f"    Profil všetkých používateľov : {SSID}"),
    ("   DHCPv6 Client DUID. . . . . . . . : 00-01-00-01-2C-3D-4E-5F-00-1A-2B-3C-4D-5E",
     f"   DHCPv6 Client DUID. . . . . . . . : {DUID}"),
]


@pytest.mark.parametrize(("text", "expected"), _SECRET_CASES)
def test_review3_secrets_ssids_and_duid_are_masked(text, expected):
    assert redact_text(text) == expected
    assert redact_text(expected) == expected


@pytest.mark.parametrize("text", [
    "PasswordLastSet : 1.1.2024\nPassword last set   1/1/2024\nPasswordRequired : True",
    "Basic authentication enabled, Microsoft Basic Display Adapter, Bearer token required",
    "Get-Item -PassThru -Passive; $pwd = Get-Location",
    "--pass-file C:\\x --no-password --verbose --password",
    "mysql -u root -p -P 3306",
    r"C:\Program Files\App\token.dll v1.2.3.4 {6F9619FF-8B86-D011-B42D-00C04FC964FF}",
    "https://example.com/path/token/x?page=2&lang=sk",
    "Number of SSIDs : 1\nProfile Novakovci is good",
    "SHA256 9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08",
    "Started 12:34:56, Key: value, ssh://git@host/repo, http://host:8080/a@b",
])
def test_review3_rules_do_not_over_redact(text):
    assert redact_text(text) == text


def test_review3_rules_are_idempotent_on_a_whole_report():
    text = "\n".join(t for t, _ in _SECRET_CASES)
    once = redact_text(text)
    assert redact_text(once) == once


def test_review3_rules_stay_linear_on_adversarial_input():
    started = time.monotonic()
    for text in ("--" + "a-" * 40000, "://" + "a" * 80000 + ":" + "b" * 80000, "Bearer " + "a" * 80000,
                 "mysql" + " -p" * 40000, "Profile " * 40000, "a_" * 80000 + "=", "?token" * 40000,
                 "x://a:" * 40000, "00-" * 60000, "-pw " * 40000, "/pass " * 40000, "password=" * 40000,
                 "hooks.slack.com/services/" * 20000, "password=&quot;" + "a" * 80000, "password=" + "\\" * 80000,
                 "://" + "a@" * 40000, 'token=\\"' + "a" * 80000, "x://a" * 40000, "sshpass -p '" * 20000,
                 "&amp;token=" * 20000, "password=&quot;" * 20000, "password=&" + "a" * 80000,
                 "password=" + "&a" * 40000, "://a:" + "?" * 80000, "://:" * 40000, "--pass=" + "a;" * 40000,
                 "--pass=a;" + "b" * 80000, "://a:" + "@" * 80000, "password=" + "a" * 2000,
                 "--token " + "a" * 200000, "?sig=" + "a" * 200000, "--password=" + "a" * 2000 * 100):
        redact_text(text)
    assert time.monotonic() - started < 20


# A value longer than the 512-character search bound is masked to its end.
@pytest.mark.parametrize(("text", "expected"), [
    ("--password " + "a" * 2000 + " --verbose", f"--password {KEY} --verbose"),
    ("sshpass -p " + "a" * 2000 + " ssh", f"sshpass -p {KEY} ssh"),
    ("https://x.blob.core.windows.net/c?sv=1&sig=" + "a" * 2000 + "&se=2#top",
     f"https://x.blob.core.windows.net/c?sv=1&sig={KEY}&se=2#top"),
    ("Password=" + "a&amp;" * 600 + ";Server=db", f"Password={KEY};Server=db"),
    ("https://hooks.slack.com/services/" + "a" * 2000 + " sent", f"https://hooks.slack.com/services/{KEY} sent"),
    ('token: "' + "a" * 2000 + '" next', f'token: "{KEY}" next'),
    ("--token " + "a" * 200000, f"--token {KEY}"),
])
def test_long_secret_values_leave_no_tail(text, expected):
    assert redact_text(text) == expected
    assert redact_text(expected) == expected


# Wave 3 WP4: Office licence output and work OneDrive folder names.
@pytest.mark.parametrize(("text", "expected"), [
    ("Last 5 characters of installed product key: 2WC00", f"Last 5 characters of installed product key: {KEY}"),
    ('"UserPrincipalName":  "jan.novak@contoso.sk",', f'"UserPrincipalName":  "{EMAIL}",'),
    ('"TenantId":  "72f988bf-86f1-41af-91ab-2d7cd011db47",', f'"TenantId":  "{KEY_ID}",'),
    (r"OneDrive folder: C:\Users\jnovak\OneDrive - Contoso Ltd",
     rf"OneDrive folder: C:\Users\{USER}\OneDrive - {DOMAIN}"),
    (r"  C:\Users\jnovak\OneDrive - Contoso Ltd\Plans\CON.txt  <- reserved name",
     rf"  C:\Users\{USER}\OneDrive - {DOMAIN}\Plans\CON.txt  <- reserved name"),
    (r"Documents = D:\Data\OneDrive - Contoso Ltd\Documents : inside OneDrive",
     rf"Documents = D:\Data\OneDrive - {DOMAIN}\Documents : inside OneDrive"),
    (r"OneDrive - Contoso Ltd : inside OneDrive", rf"OneDrive - {DOMAIN} : inside OneDrive"),
    # The personal OneDrive folder carries no organisation.
    (r"C:\Users\jnovak\OneDrive\Documents", rf"C:\Users\{USER}\OneDrive\Documents"),
])
def test_office_licence_and_onedrive_org_are_masked(text, expected):
    assert redact_text(text) == expected
