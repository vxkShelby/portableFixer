"""Redaction cases for the Rust differential test (rust/README.md). Not shipped.

`cases()` runs portablefix.redaction over inputs that cover every pattern
family; scripts/rust_oracle.py stores the list under "redaction" and
rust/pfx-core/tests/redaction_differential.rs requires the Rust port to give
the same output. Platform independent: the local_* functions are not used.
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from portablefix import redaction  # noqa: E402

# (text, keep, mask, hosts)
_TEXTS = [
    # User paths: drive, forward slashes, JSON-escaped, UNC admin share, full names.
    r"Deleted C:\Users\jnovak\AppData\Local\Temp\a.tmp",
    r"C:\Users\Ján Novák\Desktop\x.txt",
    r"d:\users\eva\Documents",
    "C:/Users/eva/Downloads/setup.exe",
    r"Profile: C:\Users\jnovak",
    '"C:\\Users\\jnovak" removed',
    r"C:\Users\jnovak and more text",
    r'{"output": "C:\\Users\\jnovak\\AppData"}',
    r"C:\Users\Public\Desktop\shortcut.lnk C:\Users\Default\NTUSER.DAT C:\Users\All Users\Microsoft",
    r"C:\Windows\System32\drivers\etc\hosts C:\ProgramData\Users\x Users: 3",
    r"LocalPath : C:\Users\Jan Novak",
    "LocalPath : C:\\Users\\Ján Novák Starší\r\nLastUseTime : 1.9.2024",
    "C:\\Users\\Jan Novak     9/1/2024 10:00:00",
    '"C:\\Users\\Jan Novak"',
    "User                 Path\r\n----                 ----\r\nDESKTOP-X\\Jan Novak  C:\\Users\\Jan Novak\\\r\n"
    "Owner jan novak signed in",
    r"\\PC01\c$\Users\jano\Desktop",
    r'{"p": "\\\\PC01\\c$\\Users\\jano\\x"}',
    # IPv4: kept, masked, versions, labels, printer ports.
    "IPv4 192.168.1.10, gateway 192.168.1.1. link-local 169.254.12.3, public 85.237.1.9\n"
    "mask 255.255.255.0, loopback 127.0.0.1, none 0.0.0.0, multicast 224.0.0.251, dns 8.8.8.8 1.1.1.1",
    "DNSServer : 192.168.1.1\nDNS Server: 10.0.0.2\nFileVersion : 6.3.9600.1",
    "Version:\n10.1.2.3 and Version:\n\n10.1.2.4 and build 10.1.2.5",
    "Microsoft Windows 10.0.26100.1 OS build 10.0.19045.4291 PowerShell 5.1.22621.4391",
    "Driver 31.0.101.5186 (1.2.3.4.5) App v1.2.3.4 Version=2.0.0.0 Not an address: 999.300.1.1",
    "01.2.3.4 and 1.02.3.4 and 256.1.1.1 and 10.0.0.255",
    "PortName : IP_192.168.1.50\nName : 192.168.1.50_1",
    "FileVersion : 6.3.9600.1 file_1.2.3.4.5 KB_10.0.19041.1",
    # Version tables.
    "\r\nDeviceName             DriverVersion Manufacturer\r\n"
    "----------             ------------- ------------\r\n"
    "Intel Chipset          10.1.18.2     Intel\r\n"
    "Wi-Fi at 192.168.1.5   1.33.0.0      Realtek\r\n\r\nGateway 10.1.18.2",
    *(f"{header}\n-----------------------------------------------\n"
      "Foo      Foo.Bar  1.2.3.4  1.2.3.5    winget\n"
      "Baz      Baz.Qux  10.0.1.2 10.0.2.0   winget\n\nGateway 10.0.1.2"
      for header in ("Name     Id       Version  Available  Source",
                     "Názov    Id       Verzia   K dispozícii  Zdroj",
                     "Name     Id       Spalte3  Spalte4    Quelle")),
    "Čísla   Verzia\n------  ------\nŽltý    10.0.0.7\nab      10.0.0.8\n\n10.0.0.9",
    # IPv6.
    "Link-local fe80::1c2b:3d4e:5f60:7a8b%12\n"
    "Global 2001:db8:85a3::8a2e:370:7334 and 2a02:8308:a001:1d00:1c2b:3d4e:5f60:7a8b\nLoopback ::1",
    "0::1 ff02::1:2 1:2:3:4:5:6::7 1:2:3::4:5:6:7:8 fe80::1%eth0 12:34:56 [Math]::Abs(-1)",
    # MACs, GUIDs, hashes, times.
    "Ethernet  Up  1 Gbps  00-1A-2B-3C-4D-5E\nBSSID : aa:bb:cc:dd:ee:ff 00-1A:2B-3C-4D-5E",
    "SHA256 9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08 {6F9619FF-8B86-D011-B42D-00C04FC964FF}",
    "Started 12:34:56, took 00:01:02 2026-09-25T12:34:56.123456+00:00 0x80070005 Event ID 7031",
    # Product keys.
    "Name              : Windows(R), Professional edition\nLicenseStatus     : 1\n"
    "PartialProductKey : 3V66T\n"
    "Full key VK7JG-NPHTM-C97JM-9MPGT-3V66T, masked XXXXX-XXXXX-XXXXX-XXXXX-3V66T, product ID 00330-80000-00000-AA946",
    "DESKTOP-AB12CDE / LAPTOP-7Q2K9 Wi-Fi, x64-based PC, UTF-8, ARM64 12345-67890 ABCDE-FGHIJ",
    "OA3xOriginalProductKey : VK7JG-NPHTM-C97JM-9MPGT-3V66T\nNote: key VK7JG-NPHTM-C97JM-9MPGT-3V66T saved",
    "OA3xOriginalProductKey : AB12",
    # Serials.
    "Manufacturer      : Dell Inc.\r\nSMBIOSBIOSVersion : 1.21.0\r\nSerialNumber      : 5CD1234XYZ\r\n"
    "ReleaseDate       : 01.02.2024\r\n",
    '{"SerialNumber": "WD-WX12A3456789"}',
    "SerialNumber=ABC123\nDisk Serial Number: S4EVNX0N123456\nDiskSerialNumber : 0025_38B5_71B2_1234.",
    "SerialNumber : \r\nReleaseDate : 2024",
    "SerialNumber : 5CD1234XYZ\nService tag 5CD1234XYZ on the sticker\nSerial ports: 2\nSerial port COM1 ready",
    "SSID : Home\nOS : Windows 11 Home\nSerialNumber : Default string\nBaseBoard : Default string",
    "Service Tag: 7XK2L33\nUUID : 4C4C4544-0042-3510-8048-B7C04F4B3233\n"
    "MachineGuid : 1b2c3d4e-1111-2222-3333-444455556666\nIMEI: 356938035643809\nICCID: 8942101234567890123",
    "Sériové číslo: PF2ABCDE\nVýrobní číslo : PF2ABCDE\nVÝROBNÉ ČÍSLO = QQ77ZZ",
    r"PNPDeviceID : USBSTOR\DISK&VEN_SANDISK&PROD_ULTRA&REV_1.00\4C530001231122115142&0",
    '"DeviceID": "USB\\\\VID_0781&PID_5581\\\\4C530001231122115142"',
    r"DeviceID : \\.\PHYSICALDRIVE0" "\n" r"DeviceID : PCI\VEN_8086&DEV_A0E8\3&11583659&0&A8",
    "SerialNumber : a" + " " * 3000 + "b",
    # SSIDs and network profiles.
    "    Name                   : Wi-Fi\r\n    SSID                   : Novakovci Home 5G\r\n"
    "    BSSID                  : aa:bb:cc:dd:ee:ff\r\n    Profile                : Novakovci Home 5G\r\n"
    "    Signal                 : 92%\r\n",
    "SSID : AB\nABC and AB",
    "InterfaceAlias       : Wi-Fi\r\nNetProfile.Name      : MojaWifi-5G\r\nIPv4Address          : 192.168.1.23\r\n"
    "\r\nnetsh: Profile : MojaWifi-5G\r\n    All User Profile     : MojaWifi-5G\r\nconnected to MojaWifi-5G",
    "Profile : C:\\Users\\x\\file\nSSID : \"Cafe Net\"\nProfileName=Novak5G\nNovak5GHz and Novak5G",
    # Domains.
    "Domain              : contoso.local\r\nManufacturer        : Dell Inc.\r\nPartOfDomain        : True\r\n"
    "DomainRole          : 1\r\nUserName            : CONTOSO\\jnovak\r\nPrimaryDnsSuffix : contoso.local\r\n"
    "Connection-specific DNS Suffix  . : contoso.local\r\n",
    "Domain : WORKGROUP\nProfile : Public",
    "Domain : WORKGROUP\nC:\\Users\\Public\\x",
    "Primary Dns Suffix  . . . . . . . : corp.contoso.com\nCORP\\eva logged on to corp",
    "Prípona DNS pre konkrétne pripojenie . . : contoso.local\nPrimárna prípona DNS . . . : contoso.local",
    "Přípona DNS podle připojení . . . : contoso.local\nSeznam přípon pro hledání DNS . : contoso.local",
    # Emails, SIDs.
    "UserEmail : jan.novak@firma.sk\ncall jan+pc@firma-x.co.uk today, not user@host",
    "User SID S-1-5-21-1234567890-987654321-55555-1001 here",
    r"HKU\S-1-5-21-1234567890-987654321-55555\Software S-1-5-18 and S-1-5-32-544 S-1-12-1",
    "SID : S-1-12-1-1234567890-1234567890-1234567890-1234567890",
    r"HKU\S-1-12-1-11-22-33-44_Classes 'C:\Users\Public' 'a\b'",
    # BitLocker.
    "BitLocker protects C: - have the recovery key at hand. Recovery key ID: "
    "{1A2B3C4D-0000-1111-2222-333344445555}, 9f8e7d6c-aaaa-bbbb-cccc-ddddeeeeffff\n"
    "KeyProtectorId : {1A2B3C4D-0000-1111-2222-333344445555}\n"
    "Driver class {4d36e967-e325-11ce-bfc1-08002be10318} stays",
    "Recovery key ID: no recovery password protector",
    "RecoveryPassword : 123456-234567-345678-456789-567890-678901-789012-890123\n"
    "typed 123456-234567-345678-456789-567890-678901-789012-890123 here\n"
    "123456-234567-345678-456789-567890-678901-789012\n"
    "123456-234567-345678-456789-567890-678901-789012-890123-111111",
    # Secrets.
    "    Key Content            : My pass phrase 1!\n<keyMaterial>s3cr3t pw</keyMaterial>\n"
    "KeyMaterial : hunter2\nAuthentication         : WPA2-Personal",
    "Kľúčový obsah          : tajneheslo123\nObsah klíče : tajneheslo123\nObsah kľúča : tajne heslo",
    # UNC hosts.
    r"Path: \\FILESRV01\share\docs Root : \\nas-01.contoso.local\backup",
    r'{"p": "\\\\FILESRV01\\share"}',
    r"Server : \\FILESRV01" "\n" r"\\192.168.1.20\scans",
    r"Get-ChildItem \\?\C:\Windows and \\.\pipe\x and \\localhost\c$ and \\wsl.localhost\Ubuntu",
    r'{"p": "C:\\Windows\\System32"}',
    r"Share \FILESRV\data mapped",
    "Fetch https://example.com/dl?token=abc123SECRET&x=1 http://user:pw@host/path",
    # Accounts.
    r"Owner : CONTOSO\jnovak",
    r'"UserName": "CONTOSO\\jnovak"',
    r"Run As User: CONTOSO\Jan Novak",
    r"signed in as AzureAD\JanNovak today, azuread\\eva.k@x",
    r"NT AUTHORITY\SYSTEM  BUILTIN\Administrators  NT SERVICE\TrustedInstaller  Window Manager\DWM-1",
    "Owner : BUILTIN\\Administrators\nOwner : NT AUTHORITY\\SYSTEM\nUser : PC\\Administrator\nName : HKLM\\Software",
    r"HKLM\SOFTWARE\Microsoft HKCU\Software C:\Windows\System32 Microsoft\Windows",
    r"copied Microsoft\Windows to backup",
    "Owner : CONTOSO\\jnovak\nlast logon by jnovak",
    "Name : Microsoft\\Edge Update\nEdge Update ok",
    "Name : CONTOSO\\jnovak\nIdentityReference : HKEY_USERS\\x\nAuthor = WS01\\marta",
    # Registered owner.
    "RegisteredOwner : Jan Novak\nOwner of Jan Novak's PC",
    "Registered Owner:          Jan Novak",
    "RegisteredOwner : Utilisateur Windows\nOS Name: Microsoft Windows 11 Pro\nC:\\Windows\\System32",
    "RegisteredOwner : Windows User\nWindows Update by Windows User",
    "RegisteredOwner : Jane Doe\nsigned Jane Doe",
    "RegisteredOwner : Jan Novakova\nfile of Novakova",
    # Non-ASCII words and Python \w details.
    "Používateľ Ľubomír: C:\\Users\\Ľubo\\x Ľubo² and Ľubo_x ľubo",
    "IP ١٩٢.١٦٨.١.١ and x²192.168.1.1",
    # Office licence output and work OneDrive folder names (wave 3 WP4).
    "Last 5 characters of installed product key: 2WC00\n"
    '"UserPrincipalName":  "jan.novak@contoso.sk",\n"TenantId":  "72f988bf-86f1-41af-91ab-2d7cd011db47",\n'
    "Tenant ID : 72f988bf-86f1-41af-91ab-2d7cd011db47",
    r"OneDrive folder: C:\Users\jnovak\OneDrive - Contoso Ltd" "\n"
    r"  C:\Users\jnovak\OneDrive - Contoso Ltd\Plans\CON.txt  <- reserved name" "\n"
    r"Documents = D:\Data\OneDrive - Contoso Ltd\Documents : inside OneDrive" "\n"
    r"OneDrive - Contoso Ltd : inside OneDrive" "\n" r"C:\Users\jnovak\OneDrive\Documents",
    # Secrets in command lines and URLs, SSID forms, DUID (review 3 M4, L1).
    "curl --password Tajne123 ftp://x\nwget --ftp-pass X1 --user=a\ncmd --api-key=abc123 --verbose",
    'tool --token "a b c" next\ncmdkey /add:srv /user:jan /pass:Tajne123\nplink -ssh -pw Tajne123 root@host',
    "New-LocalUser -Name x -Password Tajne123\nsshpass -p Tajne123 ssh x\nmysqldump -u root -pTajne123 db",
    "password=X; server=db\nServer=db;User Id=sa;Password=Tajne123;\nDB_PASSWORD=hunter2 AWS_SECRET_ACCESS_KEY=abcd",
    '{"api_key": "abc 123", "x": 1} {\'secret\': \'x y\'} token: abc',
    "https://x/api?apikey=abc123&q=1 https://a.blob.core.windows.net/c/f?sv=2022-11-02&sig=AbC%2Bd%3D&se=1",
    "https://app/cb?code=4/0AY0e&state=x&access_token=ya29.x&X-Amz-Signature=abc",
    "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.abc\nAuthorization: Basic dXNlcjpUYWpuZTEyMw==\n"
    "Proxy-Authorization: NTLM TlRMTVNTUAAB\ncurl -H 'bearer 0123456789abcdefXYZ'",
    "POST https://hooks.slack.com/services/T000/B000/XXXXXXXX ok https://discord.com/api/webhooks/1/abc "
    "https://x.webhook.office.com/webhookb2/a@b/IncomingWebhook/c/d",
    "http://peter:Tajne123@proxy:3128\nProxyServer : http://peter:Tajne123@proxy.firma.sk:3128",
    '    SSID name              : "Novakovci 5G"\n    Profil všetkých používateľov : Novakovci 5G\n'
    "    Profil všech uživatelů : Novakovci 5G",
    "Profile Novakovci 5G is added on interface Wi-Fi.\nconnected to Novakovci 5G\n"
    'Profile "Novakovci 5G" is deleted from interface "Wi-Fi".',
    "   DHCPv6 Client DUID. . . . . . . . : 00-01-00-01-2C-3D-4E-5F-00-1A-2B-3C-4D-5E\n"
    "DUID 00:03:00:01:00:1a:2b:3c:4d:5e:6f MAC 00-1A-2B-3C-4D-5E",
    "PasswordLastSet : 1.1.2024\nPassword last set   1/1/2024\nPasswordRequired : True",
    "Basic authentication enabled, Microsoft Basic Display Adapter, Bearer token required",
    "Get-Item -PassThru -Passive; $pwd = Get-Location\n--pass-file C:\\x --no-password --verbose --password",
    "mysql -u root -p -P 3306\nhttps://example.com/path/token/x?page=2&lang=sk",
    "Number of SSIDs : 1\nProfile Novakovci is good\nStarted 12:34:56, Key: value, ssh://git@host/repo, http://host:8080/a@b",
    # Security review: quoted tool passwords, escaped quotes, userinfo forms, ";,&-" in values.
    "sshpass -p 'Taj ne' ssh x; mysql -u r -p\"a b\" db",
    r'{"output": "--password \"a b\" -x, password=\"c d\", \"api_key\": \"e f\""}',
    "password=&quot;a b&quot; x.cgi?a=1&amp;token=abc&amp;b=2 &#x27;secret&#x27;: &#x27;g h&#x27;",
    "http://:Tajne123@proxy:3128 http://jan:p@ss@proxy/x http://jan@proxy ssh://git@host/r http://@h http://Git@h",
    "password=a,b&c!;x token: -abc,def --password=-xyz --pass=a;b --token -next pwd=a\\b\\\"",
    "sshpass -p a;b ssh x; password=a&amp;b&#x27;c;Server=db --pass=a;b\n"
    "http://jan:p#ss?w@proxy/x http://:a?b#c@proxy http://host:8080?x=a@b http://jan:p@ss#w@proxy/x",
    "--pass=a;--token=b x --pass=a;/pwd:b y --pass=a;password=b z --pass=a;sshpass -p b\n"
    "password=;a;b x password=; y sshpass -p a;--token=b mysql -u r -pa;b\n"
    '--pass=a;--token b x --pass=a;--token "b c" y --pass=a;password="b c" z --pass=a;--token=b\n'
    'password=;secret="x y" token: "" https://x/api?apikey=abc123&q=1 a&amp;token=b&amp;c=1\n'
    "--token " + "x" * 600 + " ?token=" + "y" * 600 + "\n"
    "password=a&b;c=1 password=a&lt;b;c=1 password=a&#39;b&#X27;c&quot;d PASSWORD=a&AMP;b\n"
    "--pass=" + "a;" * 2000 + " --pass=" + ";" * 2000 + "x",
    "password=&quot;" + "a" * 2000 + "password=&" + "a" * 2000 + " " + "://a:" + "?" * 2000 +" password=" + "\\" * 2000 + " ://" + "a@" * 2000 + " " + "&amp;token=" * 500,
    "--" + "a-" * 3000 +" ://" + "a" * 3000 + ":" + "b" * 3000 + " mysql" + " -p" * 3000 + " " + "Profile " * 3000,
    # Values past the 512-character search bound are masked to their real end.
    "--password " + "a" * 2000 + " x ?sig=" + "b" * 2000 + "&se=1#f Password=" + "c&amp;" * 600 + ";Server=db\n"
    "hooks.slack.com/services/" + "d" * 2000 + " y sshpass -p " + "ä" * 2000 + " ssh password=" + "ž" * 512 + ";z\n"
    + "password=" * 100 + "e" * 1000 + " --pass=" + "f" * 600 + ";--token=" + "g" * 600 + " token: \"" + "h" * 2000 + "\"i\n"
    + "--token " + "j" * 511 + " --token " + "k" * 513 + "&quot;l --token=" + "m" * 600 + "\\\"n",
    "--token " + "a" * 200000,
]

_WITH_ARGS = [
    ("Computer ABCD1-EFGH2 checked, client ABC12-DEF34, other ZZZZ1-YYYY2", ["abcd1-efgh2", "ABC12-DEF34"], [], []),
    ("User                 Path\r\n----                 ----\r\nDESKTOP-X\\Jan Novak  C:\\Users\\Jan Novak\\\r\n"
     "Owner jan novak signed in", ["DESKTOP-X"], [], []),
    (r"User : DESKTOP-X\Jan Novak", [], ["Jan Novak"], []),
    (r"C:\Users\Administrator\Desktop - Administrator, user and Public stay", [],
     ["Administrator", "user", "Public", "ab"], []),
    ("1.2.3.4 " * 200, ["1"], [], []),
    ("Novak signed in; Jan said hi; Novakova; Test-Path ok", [], ["Jan Novak", "John Test"], []),
    ("on ABCD1-EFGH2, key VK7JG-NPHTM-C97JM", ["ABCD1-EFGH2"], [], ["ABCD1-EFGH2"]),
    ("mail jan@x.sk, kept JAN@X.SK at 10.1.1.1 and 10.1.1.2", [" Jan@x.sk ", "10.1.1.2"], [], []),
    *((text, [], [], ["JAN-LAPTOP"]) for text in (
        r"\\JAN-LAPTOP\share\file.txt",
        r"\\JAN-LAPTOP\C$\Windows",
        "JAN-LAPTOP.contoso.local is up",
        "ping jan-laptop.lan",
        "Jan-Laptop and jan-LAPTOP",
        r"JAN-LAPTOP\Administrator",
        "Computer: JAN-LAPTOP, checked",
        "JAN-LAPTOP2 and JAN-LAPTOP-OLD and XJAN-LAPTOP",
        "MYJAN-LAPTOPS",
        r"\\JAN-LAPTOP\share JAN-LAPTOP.lan",
    )),
    ("DESKTOP-AB12C, Desktops, desktop folder, DESKTOP", [], [], ["desktop"]),
    *((r"PC pc A, PC\share", [], [], [host]) for host in ("", "A", "PC", "  ")),
]

_DATA = [
    ({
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
    }, [], [], []),
    ({"hostname": "PC-AB123-CD456", "output": "Computer PC-AB123-CD456 at 192.168.0.5"}, ["PC-AB123-CD456"], [], []),
    ([{"output": r"DESKTOP-X\eva"}, {"output": r"C:\Users\eva\Desktop"}], [], [], []),
    ([{"output": "SSID : Home"}, {"output": "OS : Windows 11 Home"}], [], [], []),
    ({"hostname": "JAN-LAPTOP", "run_id": "r1", "job": {"note": "JAN-LAPTOP"},
      "output": r"Connected \\JAN-LAPTOP\share from 192.168.0.5"}, ["JAN-LAPTOP"], [], ["jan-laptop"]),
    ({"hostname": "JAN-LAPTOP", "output": r"\\JAN-LAPTOP\x"}, [], [], []),
    ({"results": [{"output": "Key Content : pw123\nOA3xOriginalProductKey : VK7JG-NPHTM-C97JM-9MPGT-3V66T"}]}, [], [], []),
    ([{"output": f"SSID : net{i:05d}\nSerialNumber : SN{i:06d}\n" + "data C:\\Users\\jan\\x " * 3} for i in range(20)]
     + [{"output": "joined net00007 and net00019, Domain : corp.example\nCORP\\x and corp"}], [], ["Marienka"], []),
]


def cases() -> list:
    out = [{"text": t, "keep": [], "mask": [], "hosts": [], "out": redaction.redact_text(t)} for t in _TEXTS]
    out += [{"text": t, "keep": k, "mask": m, "hosts": h, "out": redaction.redact_text(t, keep=k, mask=m, hosts=h)}
            for t, k, m, h in _WITH_ARGS]
    out += [{"data": d, "keep": k, "mask": m, "hosts": h, "out": redaction.redact_data(d, keep=k, mask=m, hosts=h)}
            for d, k, m, h in _DATA]
    return out


if __name__ == "__main__":
    import json

    # Standalone: rust_redaction_oracle.py <out.json> writes just the "redaction" key.
    Path(sys.argv[1]).write_text(json.dumps({"redaction": cases()}, ensure_ascii=False, indent=1), encoding="utf-8")
