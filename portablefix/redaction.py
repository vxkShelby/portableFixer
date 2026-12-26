"""Masking personal data for a report handed to the client (research G20).

With the technician's "Redact for the client" setting on, the report and the
handoff package's own text files go out with user names in paths (and the
PC's profile names wherever else they appear), IP and MAC addresses, serial
numbers, product-key fragments and Wi-Fi network names replaced by
placeholders - and the computer's own name, when the caller passes it as
`hosts` (see local_hostnames). Applied only when those files are rendered or
exported - the audit log on the stick always keeps the full record.

Pure and Qt-free on purpose: the same functions serve the report, the
handoff zip and the tests. Everything here matches PortableFix's own output
(PowerShell property names such as SerialNumber, which are never localized)
or the shape of a value (an address, a key) - never localized Windows text.
Best effort by design: a value printed without anything that identifies it
(a serial number in a table column) cannot be told apart from any other text.
"""

import bisect
import ipaddress
import os
import re
import socket
from collections.abc import Iterable
from pathlib import Path

USER = "<user>"
IP = "<ip>"
MAC = "<mac>"
SERIAL = "<serial>"
KEY = "<key>"
SSID = "<ssid>"
DOMAIN = "<domain>"
EMAIL = "<email>"
SID = "<sid>"
KEY_ID = "<key-id>"
PC = "<pc>"
DUID = "<duid>"

# Profile folders every Windows has - naming them says nothing about the client.
_SHARED_PROFILES = {"public", "default", "default user", "all users", "defaultapppool"}
# Built-in or generic account names: masked inside a C:\Users\ path like any
# other, but never searched for across the whole document - "user" or
# "Administrator" there is ordinary text far more often than a person.
_GENERIC_ACCOUNTS = _SHARED_PROFILES | {
    "administrator", "admin", "user", "users", "guest", "owner", "defaultaccount",
    "wdagutilityaccount", "system", "local service", "network service",
}

# C:\Users\<name>\..., also with "/" or a JSON-escaped "\\" as separator. The
# name runs up to the next separator. One with nothing after it ("LocalPath
# : C:\Users\Jan Novak", a Format-Table row) may be a full name of up to three
# words when the value ends there - at the line end, a quote or a column gap
# of two spaces; otherwise it ends at whitespace, because the rest of the
# line may be ordinary text. 'C:\Users\Public' in quotes is a shared folder even
# with a "\" later on the line. '' is a quote inside a PowerShell literal (O''Brien).
_USER_PATH = re.compile(
    r"(?P<prefix>(?<![A-Za-z])(?:[A-Za-z]:|\\{2,4}[^\\/\s]+\\{1,2}[A-Za-z]\$)(?P<sep>\\\\|\\|/)Users(?P=sep))"
    r"(?!(?:public|default|default user|all users|defaultapppool)')"
    r"(?:(?P<name>[^\\/:*?\"<>|\r\n\t]+?)(?=(?P=sep))"
    r"|(?P<full>(?:[^\\/:*?\"<>|\s'&;,)\]]|'')+(?: (?:[^\\/:*?\"<>|\s'&;,)\]]|'')+){1,2})(?=[ \t]*(?:[\r\n\"']|$)|[ \t]{2})"
    r"|(?P<tail>(?:[^\\/:*?\"<>|\s'&;,)\]]|'')+))",
    re.IGNORECASE,
)

# Four dotted numbers that are not part of a longer dotted run (10.0.26100.1
# fails on 26100 anyway; 1.2.3.4.5 is a version, not an address).
# "_" is an edge: printer ports are named IP_192.168.1.50 and 192.168.1.50_1.
_IPV4 = re.compile(r"(?<![^\W_])(?<!\.)(?:\d{1,3}\.){3}\d{1,3}(?![^\W_]|\.\d)")
# A four-part version that fits in octets ("Version=2.0.0.0",
# "FileVersion : 6.3.9600.1") is named as one right before it.
_VERSION_LABEL = re.compile(r"(?:version|\bver\.?|\bbuild)\"?[ \t]*[:=]?[ \t]*\"?$", re.IGNORECASE)
# A Format-Table header line followed by its dashes - a dotted quad in the
# column under a *Version header (DriverVersion in the m10 driver lists) is a
# version too.
_TABLE_RULE = re.compile(r"[ \t]*-+(?:[ \t]+-+)*[ \t]*")

_H = r"[0-9A-Fa-f]{1,4}"
# Either all eight groups, or a "::" form with a group on each side of it
# ("fe80::1c2b:3d4e", "2001:db8::1"). Times (12:34:56), MACs (six groups,
# no "::") and PowerShell's [Type]::Member never qualify.
_IPV6 = re.compile(
    rf"(?<![\w:.])(?:(?:{_H}:){{7}}{_H}|(?:{_H}:){{1,6}}(?::{_H}){{1,6}})(?:%\w+)?(?![\w:])"
)

# 00-1A-2B-3C-4D-5E / 00:1a:2b:3c:4d:5e, one separator throughout. A GUID
# (8-4-4-4-12) or a hash never has six two-digit groups.
_MAC = re.compile(r"(?<![\w:-])[0-9A-Fa-f]{2}([:-])[0-9A-Fa-f]{2}(?:\1[0-9A-Fa-f]{2}){4}(?![\w:-])")

# XXXXX-XXXXX-XXXXX(-...): three or more five-character groups, or two when
# they mix letters and digits (a masked key "XXXXX-3V66T", a product ID).
_KEY = re.compile(r"(?<![\w-])[A-Z0-9]{5}(?:-[A-Z0-9]{5})+(?![\w-])")

# "SerialNumber : ABC123" (Format-List), "SerialNumber=..." and the JSON
# "SerialNumber": "..." form - also BIOS/disk variants like
# SerialNumberID and "Serial Number". Only the value is masked.
# The value is greedy up to its last non-blank character, never a lazy scan
# with a whitespace lookahead - that is quadratic on a long run of spaces.
# Also other machine identifiers (Dell "Service Tag", the SMBIOS UUID,
# MachineGuid, a modem's IMEI) and the Slovak/Czech serial-number labels.
_SERIAL = re.compile(
    r"(?P<key>\b(?:[A-Za-z]*SerialNumber\w*|Serial Number|Serial|Service Tag|UUID|MachineGuid|IMEI|ICCID"
    r"|IdentifyingNumber|Sériové číslo|Výrobné číslo|Výrobní číslo)\"?[ \t]*[:=][ \t]*\"?)"
    r"(?P<value>[^\s\",;](?:[^\r\n\",;]*[^\s\",;])?)(?=[^\S\r\n]*(?:[\",;\r\n]|$))",
    re.IGNORECASE,
)

# The instance part of a device path that is the device's own serial number
# (PNPDeviceID : USBSTOR\DISK&VEN_X&PROD_Y\4C530001231122115142&0). Only
# paths with a VEN_/VID_ part ("&" before the last "\") and a last part of 8+
# characters: "\\.\PHYSICALDRIVE0" and PCI's "3&11583659&0&10" stay.
_DEVICE_SERIAL = re.compile(
    r"(?P<key>\b(?:PNPDeviceID|DeviceID|InstanceId)\"?[ \t]*[:=][ \t]*\"?[^\s\",;&]*&[^\s\",;]*\\{1,2})"
    r"(?P<value>[A-Za-z0-9_.-]{8,})(?=(?:&\d+)?(?:[\s\",;]|$))",
    re.IGNORECASE,
)

# The owner Windows was registered to (systeminfo, CurrentVersion).
_REGISTERED_OWNER = re.compile(
    r"(?P<key>\bRegistered ?Owner\"?[ \t]*[:=][ \t]*\"?)"
    r"(?P<value>[^\s\",;](?:[^\r\n\",;]*[^\s\",;])?)(?=[^\S\r\n]*(?:[\",;\r\n]|$))",
    re.IGNORECASE,
)

# The partial product key line of SoftwareLicensingProduct and of Office's
# ospp.vbs /dstatus (five characters).
_PARTIAL_KEY = re.compile(
    r"(?P<key>\b(?:PartialProductKey|Last 5 characters of installed product key)\"?[ \t]*[:=][ \t]*\"?)"
    r"(?P<value>[A-Za-z0-9]{5})\b",
)

# The organisation in a work OneDrive folder name ("OneDrive - Contoso Ltd",
# m18 onedrive_sync_blockers_report and UserFolder values): up to the next
# path separator, quote, column gap, " :" or the end of the line.
_ONEDRIVE_ORG = re.compile(r"(?P<key>\bOneDrive - )(?P<value>[^\\/:*?\"<>|\r\n\t]+?)(?=[\\/\"']|[ \t]{2}|[ \t]+:|[ \t]*(?:\r|\n|$))")

# "SSID : name" as netsh wlan prints it (the field names are not localized)
# and "SSID": "..." in JSON. BSSID is a MAC and handled by _MAC. The network
# profile name Get-NetIPConfiguration (NetProfile.Name) and netsh (Profile,
# "All User Profile") print is the SSID on Wi-Fi and the AD domain on a LAN.
# "SSID name" is netsh wlan show profile name=X; the Slovak / Czech "All User
# Profile" lines are not verified on a localized Windows.
_SSID = re.compile(
    r"(?P<key>(?<![A-Za-z])(?:SSID(?: name)?|NetProfile\.Name|ProfileName|Profile"
    r"|Profil všetkých používateľov|Profil všech uživatelů)\"?[ \t]*[:=][ \t]*\"?)"
    r"(?![A-Za-z]:[\\/])(?P<value>[^\s\"](?:[^\r\n\"]*[^\s\"])?)(?=[^\S\r\n]*(?:\"|\r|\n|$))",
)

# "Domain : contoso.local" (Win32_ComputerSystem), the DNS suffixes of
# Get-DnsClient / ipconfig and the user's domain. WORKGROUP names no one.
_DOMAIN = re.compile(
    r"(?P<key>\b(?:Domain|DnsDomain|UserDomain|PrimaryDnsSuffix|ConnectionSpecificSuffix"
    r"|Connection-specific DNS Suffix|DNS Suffix Search List|Primary Dns Suffix"
    # ipconfig in Slovak / Czech: "Prípona DNS pre konkrétne pripojenie",
    # "Primárna prípona DNS", "Zoznam prípon na vyhľadávanie DNS", "Přípona
    # DNS podle připojení", "Seznam přípon pro hledání DNS".
    r"|P[rř][íi]pona DNS[^\r\n:.]*|(?:Zoznam|Seznam) p[rř][íi]pon[^\r\n:.]*)"
    # ipconfig pads its labels with ". . . :".
    r"\"?[ \t.]*[:=][ \t]*\"?)"
    r"(?P<value>[^\s\",;](?:[^\r\n\",;]*[^\s\",;])?)(?=[^\S\r\n]*(?:[\",;\r\n]|$))",
    re.IGNORECASE,
)
_WORKGROUP = "workgroup"

# Event-log output, Microsoft-account names and the intake free text.
_EMAIL = re.compile(r"(?<![\w.+-])[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
# The machine-unique part of an account SID (target_user.sid, HKU paths).
# The RID stays - it tells accounts apart. An Entra ID (AzureAD) account's
# S-1-12-1-... is all derived from its object ID: no RID to keep. "_" is an
# edge: HKU\<sid>_Classes.
_SID = re.compile(r"(?<![^\W_])S-1-(?P<auth>5-21|12-1)(?:-\d+){3}(?P<rid>-\d+)?(?![^\W_])")

# The server of a UNC path (\\FILESRV01\share, a JSON-escaped \\\\FILESRV01\\),
# where a path value starts - not \\?\ or \\.\ device paths, and not the
# "\\" of an escaped C:\\Windows. An IPv4 server is left to _IPV4.
_UNC_HOST = re.compile(
    r"(?<![^\s\"'=(,\[])(?P<lead>\\{2}|\\{4})(?P<host>[A-Za-z0-9][\w.-]*)(?=\\|[\s\"',;)\]]|$)"
)
_LOCAL_UNC_HOSTS = {"localhost", "wsl.localhost", "tsclient"}

# An account as DOMAIN\user: always for AzureAD, otherwise only as the whole
# value of a labelled field (whoami /all, Get-LocalGroupMember, a task's
# "Run As User", Owner) - unlabelled, it cannot be told from a path like
# Microsoft\Windows. Built-in groups and accounts are left readable.
_AZUREAD_USER = re.compile(r"(?<![\w\\])(?P<domain>AzureAD)(?P<sep>\\{1,2})(?P<user>[\w.@-]+)", re.IGNORECASE)
_DOMAIN_USER = re.compile(
    r"(?P<key>\b(?:[A-Za-z]*User(?:Name|Id)?|Owner|[A-Za-z]*Account(?:Name)?|Principal|Identity(?:Reference)?"
    r"|Run As User|RunAsUser|Author|Caption|Name)\"?[ \t]*[:=][ \t]*\"?)"
    r"(?P<domain><pc>|[A-Za-z0-9][\w.-]*)(?P<sep>\\{1,2})"
    r"(?P<user>[^\s\\\",;<>](?:[^\r\n\\\",;<>]*[^\s\\\",;<>])?)(?=[^\S\r\n]*(?:[\",;\r\n]|$))",
    re.IGNORECASE,
)
# "Microsoft": a "Name : Microsoft\Edge Update" path, never an account domain.
_BUILTIN_DOMAINS = {"builtin", "microsoft", "nt-autorität", "vordefiniert", "hklm", "hkcu", "hku", "hkcr", "hkcc", "registry"}


def _account_parts(match: re.Match) -> tuple[str, str] | None:
    """(domain, user) of a DOMAIN\\user match worth masking, else None."""
    domain, user = match.group("domain"), match.group("user")
    if domain.lower() in _BUILTIN_DOMAINS or domain.lower().startswith("hkey_"):
        return None
    if user.strip().lower() in _GENERIC_ACCOUNTS:
        return None
    return domain, user

# BitLocker key-protector IDs: the "Recovery key ID: <guid>[, <guid>]" line of
# m23 and a KeyProtectorId property. Matching the label (not any GUID) keeps
# ordinary GUIDs - driver, product and package IDs - readable.
_GUID = r"[0-9A-Fa-f]{8}(?:-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}"
_KEY_ID = re.compile(
    rf"(?P<key>\b(?:Recovery key ID|KeyProtectorId|TenantId|Tenant ID)\"?[ \t]*[:=][ \t]*\"?)\{{?{_GUID}\}}?(?:,[ \t]*\{{?{_GUID}\}}?)*",
    re.IGNORECASE,
)

# Secrets of a reinstall-preparation run (m18) that must never reach a report
# even if an action prints them by mistake: a Wi-Fi passphrase ("Key Content :"
# of netsh show profile key=clear, <keyMaterial> of an exported profile), the
# firmware product key and a BitLocker recovery password (label form - the
# 5x5 key shape is already caught by _KEY). Everything up to the end of the
# line (XML: up to the closing tag) is the value, a passphrase may hold spaces.
_SECRET_LABEL = re.compile(
    r"(?P<key>(?:\b(?:Key Content|Kľúčový obsah|Obsah kľúča|Obsah klíče|KeyMaterial|OA3xOriginalProductKey|RecoveryPassword)"
    r"\"?[ \t]*[:=][ \t]*\"?"
    r"|<keyMaterial>))(?P<value>[^\s<][^\r\n<]*)",
    re.IGNORECASE,
)
# BitLocker recovery password: eight groups of six digits.
_RECOVERY_PASSWORD = re.compile(r"(?<![\w-])\d{6}(?:-\d{6}){7}(?![\w-])")

# Passwords and tokens in the command lines m07/m08 print (scheduled-task
# actions, run keys) and the URLs and proxy settings of m26 (review 3 M4).
# A value is a quoted string - also JSON-escaped (\"...\") or HTML-escaped
# (&quot;...&quot;), as the handoff fallbacks redact escaped text - or a run
# up to a blank, ";" or a double quote that is not the placeholder itself,
# so a masked value is never taken for a value again (idempotent). All of
# them scan only forward from a fixed-length lookbehind or a bounded run: no
# nested unbounded repeats that could backtrack on a long line.
_QUOTED = (r"\\\"[^\"\r\n]*\\\"|&quot;(?:(?!&quot;)[^\r\n])*&quot;|&#x27;(?:(?!&#x27;)[^\r\n])*&#x27;"
           r"|\"[^\"\r\n]*\"|'[^'\r\n]*'")
_QUOTES = ('\\"', "&quot;", "&#x27;", '"', "'")
# A command-line value runs up to a blank or a double quote; in an assignment
# (a connection string) ";" ends it too, but not the ";" of an HTML entity.
# Over-masking on purpose: "--pass=a;--token=b" is masked to the blank whole.
# The runs are bounded to 512 units to keep the search linear; a value that
# reaches the bound is masked on by the rule's tail pattern (_SECRET_RULES).
_UNQUOTED_UNIT = r"(?!&quot;)[^\s\"\\]|\\(?!\")"
_UNQUOTED = rf"(?!<key>)(?:{_UNQUOTED_UNIT}){{1,512}}"
_ASSIGNED_UNIT = r"&(?:amp|lt|gt|apos|#\d+|#x[0-9a-f]+);|(?!&quot;)[^\s\";\\]|\\(?!\")"
_UNQUOTED_ASSIGNED = rf"(?!<key>)(?:;(?![\w -]+[=:])(?:{_ASSIGNED_UNIT}){{0,512}}|(?:{_ASSIGNED_UNIT}){{1,512}})"
# http://peter:Tajne123@proxy:3128 - everything up to the last "@" of the
# authority (a password may hold "@"), also an empty user or no password;
# after "user:" the password may also hold "?" and "#".
_URL_USERINFO = re.compile(r"(?<=://)(?:[^/\s:@\"'<>]*:[^/\s\"'<>]+@|[^/?#\s\"']*@)")
_PUBLIC_URL_USERS = {"git", "anonymous", "ftp"}
# ?token=, &sig= (Azure SAS), ?code= (OAuth), ?key= / ?apikey= ...
_URL_SECRET = re.compile(
    r"(?P<key>[?&](?:amp;)?(?:access_token|refresh_token|id_token|token|sig|signature|code|key|api[-_]?key"
    r"|client_secret|secret|password|passwd|pass|pwd|auth|x-amz-signature|x-amz-credential|x-goog-signature"
    r"|x-goog-credential)=)(?P<value>[^&\s\"'#<>\\]{1,512})",
    re.IGNORECASE,
)
# --password X, --ftp-pass=X, -Password X, -pw X (plink), /pass:X (cmdkey).
# After a blank, a value starting with "-" is the next option.
_CLI_SECRET = re.compile(
    r"(?P<key>(?:(?<![\w-])--?|(?<![^\s\"'(])/)(?:[A-Za-z0-9]+[-_])*"
    r"(?:password|passwd|passphrase|pass|pwd|pw|secret|token|api[-_]?key|apikey|access[-_]?key|secret[-_]?key)"
    r"(?:[ \t]*[=:][ \t]*|[ \t]+))"
    rf"(?P<value>{_QUOTED}|(?<=[=:]){_UNQUOTED}|(?!-){_UNQUOTED})",
    re.IGNORECASE,
)
# "-p" is a port or a path elsewhere: only "sshpass -p X" and mysql's "-pX".
_TOOL_PASSWORD = re.compile(
    r"(?P<key>\b(?:sshpass(?:\.exe)?[ \t]+-p[ \t]*|mysql(?:dump|admin)?(?:\.exe)?[ \t][^\r\n]{0,200}?(?<![^ \t])-p))"
    rf"(?P<value>{_QUOTED}|(?!-){_UNQUOTED})"
)
# password=X; (connection strings), DB_PASSWORD=X, "api_key": "X", token: X.
# "PasswordLastSet : ..." has no separator right after the name and stays.
_ASSIGNED_SECRET = re.compile(
    r"(?P<key>(?<![\w$?&-])(?<!&amp;)(?:[A-Za-z0-9]+_)*(?:password|passwd|pwd|client[-_]?secret|secret"
    r"|(?:access|refresh|auth|id)[-_]?token|token|api[-_]?key|apikey|access[-_]?key|secret[-_]?key|private[-_]?key"
    r"|account[-_]?key|shared[-_]?access[-_]?key|sas[-_]?token)(?:\\?[\"']|&quot;|&#x27;)?[ \t]*[:=][ \t]*)"
    rf"(?P<value>{_QUOTED}|{_UNQUOTED_ASSIGNED})",
    re.IGNORECASE,
)
# Authorization: Bearer eyJ... / Basic dXNlcjpwYXNz: anything after the
# header's scheme. Elsewhere a Bearer / Basic token needs 16+ characters with
# a digit - not the words of "Basic authentication".
_AUTH_TOKEN = re.compile(
    r"(?P<key>\b(?:Authorization\"?[ \t]*[:=][ \t]*\"?(?:Bearer|Basic|Digest|NTLM|Negotiate)[ \t]+(?=[A-Za-z0-9._~+/-])"
    r"|(?:Bearer|Basic)[ \t]+(?=[A-Za-z0-9._~+/-]*\d)(?=[A-Za-z0-9._~+/-]{16}))"
    r")(?P<value>[A-Za-z0-9._~+/-]+=*)",
    re.IGNORECASE,
)
# The secret path of a Slack, Discord or Teams incoming webhook.
_WEBHOOK = re.compile(
    r"(?P<key>\b(?:hooks\.slack\.com/(?:services|workflows|triggers)|discord(?:app)?\.com/api/webhooks"
    r"|webhook\.office\.com/webhookb2)/)(?P<value>[^\s\"'<>]{1,512})",
    re.IGNORECASE,
)
# DHCPv6 Client DUID (ipconfig /all): 14 bytes, the last six the MAC. Seven or
# more two-digit groups - a MAC has six, a GUID never two-digit groups.
_DUID = re.compile(r"(?<![\w:-])[0-9A-Fa-f]{2}([:-])[0-9A-Fa-f]{2}(?:\1[0-9A-Fa-f]{2}){6,}(?![\w:-])")
# netsh wlan add / delete profile: Profile "X" is added on interface Wi-Fi.
_SSID_ADDED = re.compile(
    r"(?P<key>\bProfile[ \t]+\"?)(?P<value>[^\r\n\"]{1,64}?)"
    r"(?=\"?[ \t]+is (?:added|deleted|saved|updated) (?:on|from|to) interface\b)"
)


def _secret_spans(match: re.Match) -> list[tuple[int, int, str]]:
    """The value of a secret match without its quotes."""
    value, start = match.group("value"), match.start("value")
    quote = next((q for q in _QUOTES if len(value) >= 2 * len(q) and value.startswith(q) and value.endswith(q)), "")
    return [(start + len(quote), match.end("value") - len(quote), KEY)]


def _userinfo_spans(match: re.Match) -> list[tuple[int, int, str]]:
    user, colon, _ = match.group(0)[:-1].partition(":")
    start, end = match.start(), match.end() - 1
    if not colon:
        return [] if not user or user.lower() in _PUBLIC_URL_USERS else [(start, end, USER)]
    spans = [(start, start + len(user), USER)] if user else []
    return spans + [(start + len(user) + 1, end, KEY)]


# Each rule with its spans, whether a match may hold another match of the
# same rule (a value running to the blank can swallow the next key: the
# search goes on from the value's start, not the match's end) and the tail
# of an unquoted value that reached the 512-unit bound.
_VALUE_LIMIT = 512
_SECRET_RULES = (
    (_URL_USERINFO, _userinfo_spans, False, None),
    (_URL_SECRET, _secret_spans, True, re.compile(r"[^&\s\"'#<>\\]*")),
    (_WEBHOOK, _secret_spans, True, re.compile(r"[^\s\"'<>]*")),
    (_TOOL_PASSWORD, _secret_spans, True, re.compile(rf"(?:{_UNQUOTED_UNIT})*")),
    (_CLI_SECRET, _secret_spans, True, re.compile(rf"(?:{_UNQUOTED_UNIT})*", re.IGNORECASE)),
    (_ASSIGNED_SECRET, _secret_spans, True, re.compile(rf"(?:{_ASSIGNED_UNIT})*", re.IGNORECASE)),
    (_AUTH_TOKEN, _secret_spans, False, None),
)


def _mask_secrets(text: str, kept: tuple[str, ...]) -> str:
    """Every secret rule runs on the original text and the union of their
    value spans is masked - one long value cannot hide the key of another
    secret. Values are searched for at most 512 characters, so the
    overlapping search stays linear; an unquoted value that reached the bound
    is masked on to its real end, once per run (a later match of the rule
    whose value starts inside an extended value is not extended again)."""
    spans = _kept_spans(text, kept)
    found: list[tuple[int, int, str]] = []
    for pattern, spans_of, nested, tail in _SECRET_RULES:
        position = extended = 0
        while (match := pattern.search(text, position)) is not None:
            if not (spans and _inside(match.start(), match.end(), spans)):
                values = spans_of(match)
                start, end = match.span("value") if tail else (0, 0)
                if end - start >= _VALUE_LIMIT and start >= extended and values == [(start, end, KEY)]:
                    extended = tail.match(text, end).end()
                    values = [(start, extended, KEY)]
                found.extend(values)
            position = max(match.start() + 1, match.start("value") if nested else match.end())
    if not found:
        return text
    found.sort()
    out, last, current = [], 0, None
    for start, end, placeholder in found:
        if current is not None and (start < current[1] or (start, end) == (current[0], current[1])):
            current = [current[0], max(current[1], end), current[2] if current[2] == placeholder else KEY]
            continue
        if current is not None:
            out.append(text[last:current[0]] + current[2])
            last = current[1]
        current = [start, end, placeholder]
    out.append(text[last:current[0]] + current[2])
    out.append(text[current[1]:])
    return "".join(out)

# Values collected once (an SSID, a serial number, a profile name) are masked
# wherever else they appear too - e.g. the Wi-Fi profile line naming the
# same network, or "PC\Jan Novak" next to C:\Users\Jan Novak\. Too short a
# value would mask ordinary words; so would a short all-letter one ("Home" as
# an SSID would turn "Windows 11 Home" into "Windows 11 <ssid>").
_MIN_COLLECTED_LENGTH = 3
_MIN_COLLECTED_WORD_LENGTH = 5
# Words of a default owner / account name ("Utilisateur Windows", "Windows
# User") never masked on their own - only the whole name is (C2-8).
_GENERIC_NAME_WORDS = frozenset({
    "windows", "microsoft", "user", "users", "owner", "admin", "administrator", "administrador",
    "administrateur", "utilisateur", "benutzer", "usuario", "utente", "uzivatel", "užívateľ",
    "používateľ", "uživatel", "gebruiker", "użytkownik", "pouzivatel", "customer", "client",
})
# BIOS/board placeholders and Windows edition words: masked on their own
# labelled line, never searched for elsewhere.
_NOT_COLLECTED = {
    "home", "pro", "professional", "enterprise", "education", "core", "windows",
    "default string", "to be filled by o.e.m.", "system serial number", "chassis serial number",
    "not specified", "not applicable", "none", "n/a", "oem", "o.e.m.", "unknown", "invalid",
    # Firewall / network-category profile names, printed under "Profile :" too.
    "domain", "private", "public", "any", _WORKGROUP,
}


def _keep_ipv4(text: str) -> bool:
    # Loopback, "no address", masks and multicast say nothing about the
    # client's network; neither do the public resolvers PortableFix itself
    # can set (net_set_public_dns).
    try:
        address = ipaddress.IPv4Address(text)
    except ValueError:
        return True  # 999.1.1.1 - not an address at all.
    if address.is_loopback or address.is_unspecified or address.is_multicast or text.startswith("255."):
        return True
    return text in {"8.8.8.8", "8.8.4.4", "1.1.1.1", "1.0.0.1", "9.9.9.9", "149.112.112.112"}


def _after_version_label(match: re.Match) -> bool:
    before = match.string[max(0, match.start() - 24):match.start()]
    return _VERSION_LABEL.search(before) is not None


# Header words of a version column, as PowerShell / winget print them in
# English, Slovak and German ("Verzia", "K dispozícii", "Verfügbar").
_VERSION_HEADER = re.compile(r"vers|verzi|verfüg|available|k dispoz", re.IGNORECASE)
_DOTTED = re.compile(r"\d+(?:\.\d+){1,3}(?![\w.])")


def _table_version_columns(header: str, body: list[str]) -> set[int]:
    columns = set()
    for match in re.finditer(r"\S+", header):
        start = match.start()
        if _VERSION_HEADER.match(header[start:]):
            columns.add(start)
        # winget localizes its headers: a column that is mostly dotted
        # numbers is a version column whatever it is called.
        elif body and sum(1 for line in body if _DOTTED.match(line[start:])) * 2 >= len(body):
            columns.add(start)
    return columns


def _version_columns(text: str) -> list[tuple[int, int, set[int]]]:
    """(start, end, columns) of each table body (a header line, its dashes,
    rows up to a blank line) and the offsets of its version columns.
    Computed once per text; PowerShell aligns a string column to its header."""
    if "-" not in text:
        return []
    tables: list[tuple[int, int, set[int]]] = []
    lines = text.splitlines(keepends=True)
    offset = 0
    previous = ""
    current: tuple[int, str, list[str]] | None = None
    for line in lines:
        bare = line.rstrip("\r\n")
        if current is not None:
            if bare.strip():
                current[2].append(bare)
            else:
                tables.append((current[0], offset, _table_version_columns(current[1], current[2])))
                current = None
        if current is None and previous.strip() and _TABLE_RULE.fullmatch(bare):
            current = (offset + len(line), previous, [])
        previous = bare
        offset += len(line)
    if current is not None:
        tables.append((current[0], offset, _table_version_columns(current[1], current[2])))
    return [table for table in tables if table[2]]


def _in_version_column(match: re.Match, tables: list[tuple[int, int, set[int]]]) -> bool:
    for start, end, columns in tables:
        if start <= match.start() < end:
            line_start = match.string.rfind("\n", 0, match.start()) + 1
            return match.start() - line_start in columns
    return False


def _keep_ipv6(text: str) -> bool:
    try:
        address = ipaddress.IPv6Address(text.split("%", 1)[0])
    except ValueError:
        return True
    return address.is_loopback or address.is_unspecified or address.is_multicast


def _kept_spans(text: str, keep: tuple[str, ...]) -> list[tuple[int, int]]:
    """Sorted, merged (start, end) of every kept term in `text`."""
    spans = []
    lowered = text.lower()
    for term in keep:
        start = lowered.find(term)
        while start != -1:
            spans.append((start, start + len(term)))
            start = lowered.find(term, start + 1)
    spans.sort()
    merged: list[tuple[int, int]] = []
    for start, end in spans:
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def _inside(start: int, end: int, spans: list[tuple[int, int]]) -> bool:
    # Merged spans never overlap, so only the last one starting at or before
    # `start` can contain the match - a linear scan was quadratic on a
    # short kept value ("12") over a large log.
    index = bisect.bisect_right(spans, (start, float("inf"))) - 1
    return index >= 0 and end <= spans[index][1]


def _sub(pattern: re.Pattern, text: str, keep: tuple[str, ...], replace) -> str:
    # The computer name and the technician/client fields were entered on
    # purpose - a match lying wholly inside one of them stays (a hostname
    # like ABCD1-EFGH2 looks like a key fragment).
    spans = _kept_spans(text, keep)

    def one(match: re.Match) -> str:
        if spans and _inside(match.start(), match.end(), spans):
            return match.group(0)
        return replace(match)

    return pattern.sub(one, text)


def _normalize_keep(keep: Iterable[str]) -> tuple[str, ...]:
    # A term shorter than any collected value cannot contain a match.
    terms = {k.strip().lower() for k in keep if isinstance(k, str)}
    return tuple(sorted((k for k in terms if len(k) >= _MIN_COLLECTED_LENGTH), key=len, reverse=True))


def redact_text(text: str, keep: Iterable[str] = (), mask: Iterable[str] = (),
                hosts: Iterable[str] = ()) -> str:
    r"""`text` with personal data replaced by placeholders (<user>, <ip>,
    <mac>, <serial>, <key>, <ssid>, <domain>, <email>, <sid>, <pc>, <duid>);
    passwords and tokens in command lines and URLs become <key>. `keep`:
    values never masked (the technician and client). `mask`: user profile
    names masked wherever they appear (see local_profile_names). `hosts`:
    computer names masked as whole words - also in \\HOST\share and
    HOST.domain - whatever `keep` says (see local_hostnames). Idempotent."""
    if not isinstance(text, str) or not text:
        return text
    collected = _Collected()
    collected.add_names(mask)
    collected.add_hosts(hosts)
    collected.add_from(text)
    return _redact(text, _normalize_keep(keep), collected.masker())


def _redact(text: str, kept: tuple[str, ...], masker: "_Masker") -> str:
    if not isinstance(text, str) or not text:
        return text
    # First: a name like ABCD1-EFGH2 would otherwise be taken for a key.
    text = masker.mask_hosts(text)

    def user(match: re.Match) -> str:
        name = next(match.group(g) for g in ("name", "full", "tail") if match.group(g) is not None)
        if name.strip().lower() in _SHARED_PROFILES:
            return match.group(0)
        return match.group("prefix") + USER

    def ipv4(match: re.Match) -> str:
        value = match.group(0)
        if _keep_ipv4(value) or _after_version_label(match) or (tables and _in_version_column(match, tables)):
            return value
        return IP

    def domain(match: re.Match) -> str:
        if match.group("value").strip().lower() == _WORKGROUP:
            return match.group(0)
        return match.group("key") + DOMAIN

    def unc_host(match: re.Match) -> str:
        host = match.group("host")
        if host.lower() in _LOCAL_UNC_HOSTS or _IPV4.fullmatch(host):
            return match.group(0)
        return match.group("lead") + PC

    def account(match: re.Match) -> str:
        # The domain part is left to the collected domains (masker.apply).
        if _account_parts(match) is None:
            return match.group(0)
        return match.string[match.start():match.start("user")] + USER

    def sid(match: re.Match) -> str:
        if match.group("auth") == "12-1":
            return f"S-1-12-1-{SID}"
        return f"S-1-5-21-{SID}{match.group('rid') or ''}"

    # Secrets before e-mail: "peter:pw@proxy.firma.sk" looks like an address.
    text = _mask_secrets(text, kept)
    text = _sub(_UNC_HOST, text, (), unc_host)
    text = _sub(_USER_PATH, text, (), user)
    text = _sub(_AZUREAD_USER, text, (), account)
    text = _sub(_DOMAIN_USER, text, (), account)
    text = _sub(_EMAIL, text, kept, lambda m: EMAIL)
    text = _sub(_SID, text, kept, sid)
    text = _sub(_KEY_ID, text, kept, lambda m: m.group("key") + KEY_ID)
    text = _sub(_SSID, text, kept, lambda m: m.group("key") + SSID)
    text = _sub(_SSID_ADDED, text, kept, lambda m: m.group("key") + SSID)
    text = _sub(_DOMAIN, text, kept, domain)
    text = _sub(_SERIAL, text, kept, lambda m: m.group("key") + SERIAL)
    text = _sub(_DEVICE_SERIAL, text, kept, lambda m: m.group("key") + SERIAL)
    text = _sub(_REGISTERED_OWNER, text, (), lambda m: m.group("key") + USER)
    text = _sub(_PARTIAL_KEY, text, kept, lambda m: m.group("key") + KEY)
    text = _sub(_ONEDRIVE_ORG, text, kept, lambda m: m.group("key") + DOMAIN)
    text = _sub(_SECRET_LABEL, text, kept, lambda m: m.group("key") + KEY)
    text = _sub(_RECOVERY_PASSWORD, text, kept, lambda m: KEY)
    text = _sub(_DUID, text, kept, lambda m: DUID)
    text = _sub(_MAC, text, kept, lambda m: MAC)
    text = _sub(_IPV6, text, kept, lambda m: m.group(0) if _keep_ipv6(m.group(0)) else IP)
    # Column offsets are taken from the text as it is now - the masks above
    # may have shortened lines.
    tables = _version_columns(text)
    text = _sub(_IPV4, text, kept, ipv4)
    text = _sub(_KEY, text, kept, lambda m: KEY if _looks_like_key(m.group(0)) else m.group(0))
    return masker.apply(text, kept)


def _looks_like_key(value: str) -> bool:
    groups = value.split("-")
    if len(groups) >= 3:
        return True
    return any(c.isdigit() for c in value) and any(c.isalpha() for c in value)


def _worth_collecting(value: str) -> bool:
    if len(value) < _MIN_COLLECTED_LENGTH or value.lower() in _NOT_COLLECTED:
        return False
    if value in (USER, SSID, SERIAL, DOMAIN):
        return False
    # "Home", "Dell": an all-letter word this short is too likely to be
    # ordinary text somewhere else in the report.
    return not (value.isalpha() and len(value) < _MIN_COLLECTED_WORD_LENGTH)


def _worth_collecting_name(name: str) -> bool:
    # Profile names are masked case-insensitively and are short more often
    # than SSIDs ("eva"), so only the length and the generic names count.
    lowered = name.strip().lower()
    return len(lowered) >= _MIN_COLLECTED_LENGTH and lowered not in _GENERIC_ACCOUNTS and "<" not in lowered


class _Collected:
    """Value -> placeholder of the SSIDs and serial numbers found by key,
    and the user profile names found in C:\\Users\\<name>\\ paths."""

    def __init__(self) -> None:
        self.kinds: dict[str, str] = {}
        self.names: set[str] = set()
        self.domains: set[str] = set()
        self.hosts: set[str] = set()

    def add_from(self, text: str) -> None:
        for pattern, placeholder in ((_SSID, SSID), (_SSID_ADDED, SSID), (_SERIAL, SERIAL), (_DEVICE_SERIAL, SERIAL)):
            for match in pattern.finditer(text):
                value = match.group("value").strip()
                if _worth_collecting(value):
                    self.kinds.setdefault(value, placeholder)
        # A domain is also the "CONTOSO\" prefix of account names: its first
        # label, case-insensitively - DNS and NetBIOS names differ in case.
        for match in _DOMAIN.finditer(text):
            value = match.group("value").strip()
            for part in (value, value.split(".", 1)[0]):
                if _worth_collecting(part):
                    self.domains.add(part.lower())
        # Only a name followed by a separator is certain to be the whole
        # folder name; a trailing one may have swallowed or lost a word.
        for match in _USER_PATH.finditer(text):
            if match.group("name") is not None:
                self.add_names((match.group("name"),))
        for match in _REGISTERED_OWNER.finditer(text):
            self.add_names((match.group("value"),))
        # The account of a DOMAIN\user value, printed elsewhere on its own.
        for pattern in (_AZUREAD_USER, _DOMAIN_USER):
            for match in pattern.finditer(text):
                parts = _account_parts(match)
                if parts is not None:
                    self.add_names((parts[1],))

    def add_names(self, names: Iterable[str]) -> None:
        for name in names:
            if isinstance(name, str) and _worth_collecting_name(name):
                self.names.add(name.strip().lower())
                # A full name ("Jan Novak"): its longer words on their own
                # too - the surname is printed without the first name.
                for word in name.split()[1:]:
                    if (word.isalpha() and len(word) >= _MIN_COLLECTED_WORD_LENGTH
                            and word.lower() not in _GENERIC_NAME_WORDS and _worth_collecting_name(word)):
                        self.names.add(word.lower())

    def add_hosts(self, hosts: Iterable[str]) -> None:
        # A computer name shorter than this ("PC") is ordinary text.
        for host in hosts:
            if isinstance(host, str) and len(host.strip()) >= _MIN_COLLECTED_LENGTH:
                self.hosts.add(host.strip().lower())

    def masker(self) -> "_Masker":
        return _Masker(self.kinds, self.names, self.domains, self.hosts)


_WORD = re.compile(r"\w+")


class _ValueSet:
    """Whole-value matching of many collected values. Each text is first
    split into words, and only the values whose first word occurs in it go
    into the regex - one alternation over every value (or one regex per
    value) made a large audit log with many values take minutes."""

    def __init__(self, values: Iterable[str], ignore_case: bool, edge: str = r"\w") -> None:
        self._edge = edge
        self._fold = str.lower if ignore_case else (lambda text: text)
        self._flags = re.IGNORECASE if ignore_case else 0
        self._by_word: dict[str, list[str]] = {}
        self._always: list[str] = []
        self._patterns: dict[tuple[str, ...], re.Pattern] = {}
        for value in values:
            # A match starts at a word boundary, so a value's first word is
            # a whole word of any text that contains it.
            first = _WORD.match(value)
            if first is None:
                self._always.append(value)
            else:
                self._by_word.setdefault(self._fold(first.group(0)), []).append(value)

    def pattern_for(self, text: str) -> re.Pattern | None:
        words = set(_WORD.findall(self._fold(text))) if self._by_word else set()
        present = list(self._always)
        for word in words & self._by_word.keys():
            present.extend(self._by_word[word])
        if not present:
            return None
        key = tuple(sorted(present, key=lambda v: (-len(v), v)))
        pattern = self._patterns.get(key)
        if pattern is None:
            # Whole values only, so a network called "Novak5G" leaves
            # "Novak5GHz"; the longest first, so "Home 5G" wins over "Home".
            pattern = re.compile(rf"(?<![{self._edge}])(?:{'|'.join(re.escape(v) for v in key)})(?![{self._edge}])", self._flags)
            if len(self._patterns) < 256:
                self._patterns[key] = pattern
        return pattern


class _Masker:
    """The collected values of one document, prepared once for all its strings."""

    def __init__(self, kinds: dict[str, str], names: Iterable[str], domains: Iterable[str] = (),
                 hosts: Iterable[str] = ()) -> None:
        self._kinds = kinds
        self._values = _ValueSet(kinds, ignore_case=False)
        # Windows compares account and folder names case-insensitively.
        self._users = _ValueSet(names, ignore_case=True)
        self._domains = _ValueSet(domains, ignore_case=True)
        # "-" is an edge too: DESKTOP-AB12C is another PC than DESKTOP.
        self._hosts = _ValueSet(hosts, ignore_case=True, edge=r"\w-")

    def mask_hosts(self, text: str) -> str:
        pattern = self._hosts.pattern_for(text)
        return text if pattern is None else pattern.sub(PC, text)

    def apply(self, text: str, kept: tuple[str, ...]) -> str:
        pattern = self._values.pattern_for(text)
        if pattern is not None:
            def one(match: re.Match[str]) -> str:
                value = match.group(0)
                return value if value.lower() in kept else self._kinds.get(value, value)

            text = _sub(pattern, text, kept, one)
        pattern = self._domains.pattern_for(text)
        if pattern is not None:
            text = _sub(pattern, text, kept, lambda m: DOMAIN)
        pattern = self._users.pattern_for(text)
        if pattern is not None:
            # A profile name is personal whatever else it matches, like the
            # C:\Users\ path it came from - the kept values do not protect it.
            text = pattern.sub(USER, text)
        return text


def local_hostnames() -> list[str]:
    """This PC's own name (COMPUTERNAME and socket.gethostname(), plus the
    short label of a dotted one), for `hosts`. [] when neither is available."""
    names: dict[str, str] = {}
    for raw in (os.environ.get("COMPUTERNAME", ""), _socket_hostname()):
        for name in (raw, raw.split(".", 1)[0]):
            if name.strip():
                names.setdefault(name.strip().lower(), name.strip())
    return sorted(names.values())


def _socket_hostname() -> str:
    try:
        return socket.gethostname()
    except OSError:
        return ""


def local_profile_names(users_dir: Path | None = None) -> list[str]:
    """The user profile folder names on this PC (C:\\Users\\*), apart from
    the shared ones - masked across a redacted document, so a name printed
    without a path after it ("PC\\Jan Novak") or at the end of a line is
    caught too. Empty off Windows or when the folder cannot be read."""
    if users_dir is None:
        if os.name != "nt":
            return []
        users_dir = Path(os.environ.get("SystemDrive", "C:") + "\\") / "Users"
    try:
        entries = list(Path(users_dir).iterdir())
    except OSError:
        return []
    names = []
    for entry in entries:
        try:
            if entry.is_dir() and entry.name.lower() not in _SHARED_PROFILES:
                names.append(entry.name)
        except OSError:
            continue
    return sorted(names)


def local_account_names() -> list[str]:
    """The local account names (NetUserEnum level 0, no subprocess) apart
    from the built-in ones - an account that never signed in, or was
    renamed, has no matching profile folder, yet "Get-LocalUser" prints it.
    [] off Windows or on any error."""
    if os.name != "nt":
        return []
    try:
        import ctypes
        from ctypes import wintypes

        class UserInfo0(ctypes.Structure):
            _fields_ = [("name", wintypes.LPWSTR)]

        netapi = ctypes.WinDLL("netapi32")
        netapi.NetUserEnum.argtypes = [
            wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.POINTER(UserInfo0)),
            wintypes.DWORD, wintypes.LPDWORD, wintypes.LPDWORD, wintypes.LPDWORD,
        ]
        netapi.NetUserEnum.restype = wintypes.DWORD
        netapi.NetApiBufferFree.argtypes = [ctypes.c_void_p]
        buffer = ctypes.POINTER(UserInfo0)()
        read, total, resume = wintypes.DWORD(), wintypes.DWORD(), wintypes.DWORD(0)
        # FILTER_NORMAL_ACCOUNT, MAX_PREFERRED_LENGTH: every account in one call.
        status = netapi.NetUserEnum(None, 0, 2, ctypes.byref(buffer), 0xFFFFFFFF,
                                    ctypes.byref(read), ctypes.byref(total), ctypes.byref(resume))
        if status not in (0, 234) or not buffer:  # 234 = ERROR_MORE_DATA
            return []
        try:
            names = [buffer[i].name for i in range(read.value)]
        finally:
            netapi.NetApiBufferFree(buffer)
    except (OSError, AttributeError, ValueError):
        return []
    return sorted(n for n in names if n and n.lower() not in _GENERIC_ACCOUNTS)


def account_names(accounts: Iterable[str]) -> list[str]:
    """The account part of "DOMAIN\\user" names (the target user of G25),
    for `mask`: an AzureAD or renamed account ("AzureAD\\JanNovak") need not
    match its profile folder ("jan.novak"), so local_profile_names alone
    would leave it readable in a redacted report."""
    names = []
    for account in accounts:
        if isinstance(account, str) and account.strip():
            names.append(account.strip().rsplit("\\", 1)[-1])
    return names


# Report fields that are structure, not content: ids, timestamps, the
# technician's own entries and the computer name, kept on purpose.
_STRUCTURAL_KEYS = frozenset({
    "run_id", "previous_run_id", "hostname", "language", "generated_at", "previous_generated_at",
    "timestamp", "taken_at", "job", "module_id", "action_id", "kind", "risk", "category",
    "decision", "key", "label_key", "trend", "redacted",
})


def _strings(value) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            if key not in _STRUCTURAL_KEYS:
                yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def redact_data(data, keep: Iterable[str] = (), mask: Iterable[str] = (), hosts: Iterable[str] = ()):
    """A copy of a JSON-like value (a report, an audit entry) with every
    string redacted, except the structural fields above. SSIDs, serial
    numbers and profile names found anywhere in it - and the profile names
    in `mask` - are masked everywhere in it, and so are the computer names
    in `hosts` (also in the structural "hostname" field)."""
    kept = _normalize_keep(keep)
    collected = _Collected()
    collected.add_names(mask)
    collected.add_hosts(hosts)
    for text in _strings(data):
        collected.add_from(text)
    masker = collected.masker()

    def structural(key, value):
        return masker.mask_hosts(value) if key == "hostname" and isinstance(value, str) else value

    def walk(value):
        if isinstance(value, str):
            return _redact(value, kept, masker)
        if isinstance(value, dict):
            return {k: (structural(k, v) if k in _STRUCTURAL_KEYS else walk(v)) for k, v in value.items()}
        if isinstance(value, list):
            return [walk(item) for item in value]
        return value

    return walk(data)
