//! `portablefix/redaction.py`: masking personal data for a report handed to
//! the client (research G20). Pure functions; the Python module stays the
//! source of truth and `tests/redaction_differential.rs` compares the two.
//!
//! The patterns are written in Python `re` syntax and translated by [`py`]:
//! `\w` becomes `[\p{L}\p{N}_]` (Python: `str.isalnum()` or "_"; Rust's own
//! `\w` also takes combining marks and every connector punctuation), `\s`
//! also takes \x1c..\x1f like `str.isspace()`, `\b` is spelled with
//! lookarounds over that `\w`, and `$` becomes `(?=\n?\z)` (Python's `$`
//! also matches before one trailing "\n").
//!
//! Deviations from Python that remain:
//! * IGNORECASE: Rust uses simple case folding. Python's `[A-Za-z]` also
//!   matches "İ" and "ı" under IGNORECASE; Rust's does not (it does match
//!   "ſ" and the Kelvin sign, like Python).
//! * `str.isalpha()` is approximated by `char::is_alphabetic` (Unicode
//!   Alphabetic: letters plus Nl and some marks) and `str.lower()` by
//!   `str::to_lowercase`; both differ only on rare non-Latin characters.
//! * The backtracking limit is lifted like Python's, but should fancy-regex
//!   still fail at run time, the rest of that string from the failed search
//!   on is replaced by `<redacted>` (masks more); a failed collecting pass
//!   collects less. A collected-value regex that fails to compile (an
//!   enormous set) masks nothing.
//! * Patterns are built with fancy-regex's `seek` pre-filter (documented as
//!   never skipping a true match, but still marked experimental upstream):
//!   without it the lookbehind-led patterns ran the backtracking VM at
//!   every position and a large log took ~10x longer.
//! * `local_account_names` says when the accounts cannot be read (Python
//!   then masks less and tells nobody). `account_names` takes `&[&str]`, so
//!   there is no `None` to skip.

use crate::pystr::{is_space, split_whitespace, strip};
use crate::value::Value;
use fancy_regex::Regex;
use std::cell::RefCell;
use std::collections::{HashMap, HashSet};
use std::net::{Ipv4Addr, Ipv6Addr};
use std::path::{Path, PathBuf};
use std::rc::Rc;
use std::sync::LazyLock;

type Caps<'t> = fancy_regex::Captures<'t, str>;

pub const USER: &str = "<user>";
pub const IP: &str = "<ip>";
pub const MAC: &str = "<mac>";
pub const SERIAL: &str = "<serial>";
pub const KEY: &str = "<key>";
pub const SSID: &str = "<ssid>";
pub const DOMAIN: &str = "<domain>";
pub const EMAIL: &str = "<email>";
pub const SID: &str = "<sid>";
pub const KEY_ID: &str = "<key-id>";
pub const PC: &str = "<pc>";
pub const DUID: &str = "<duid>";
const FAILED: &str = "<redacted>";

/// Python's `\w` inside a character class.
const W: &str = r"\p{L}\p{N}_";
/// Python's `\s` inside a character class.
const S: &str = r"\s\x1c-\x1f";

const SHARED_PROFILES: &[&str] = &["public", "default", "default user", "all users", "defaultapppool"];
const GENERIC_ACCOUNTS: &[&str] = &[
    "administrator",
    "admin",
    "user",
    "users",
    "guest",
    "owner",
    "defaultaccount",
    "wdagutilityaccount",
    "system",
    "local service",
    "network service",
];
const BUILTIN_DOMAINS: &[&str] =
    &["builtin", "microsoft", "nt-autorität", "vordefiniert", "hklm", "hkcu", "hku", "hkcr", "hkcc", "registry"];
const LOCAL_UNC_HOSTS: &[&str] = &["localhost", "wsl.localhost", "tsclient"];
const PUBLIC_DNS: &[&str] = &["8.8.8.8", "8.8.4.4", "1.1.1.1", "1.0.0.1", "9.9.9.9", "149.112.112.112"];
const WORKGROUP: &str = "workgroup";
const MIN_COLLECTED_LENGTH: usize = 3;
const MIN_COLLECTED_WORD_LENGTH: usize = 5;
const GENERIC_NAME_WORDS: &[&str] = &[
    "windows",
    "microsoft",
    "user",
    "users",
    "owner",
    "admin",
    "administrator",
    "administrador",
    "administrateur",
    "utilisateur",
    "benutzer",
    "usuario",
    "utente",
    "uzivatel",
    "užívateľ",
    "používateľ",
    "uživatel",
    "gebruiker",
    "użytkownik",
    "pouzivatel",
    "customer",
    "client",
];
const NOT_COLLECTED: &[&str] = &[
    "home",
    "pro",
    "professional",
    "enterprise",
    "education",
    "core",
    "windows",
    "default string",
    "to be filled by o.e.m.",
    "system serial number",
    "chassis serial number",
    "not specified",
    "not applicable",
    "none",
    "n/a",
    "oem",
    "o.e.m.",
    "unknown",
    "invalid",
    "domain",
    "private",
    "public",
    "any",
    WORKGROUP,
];
const STRUCTURAL_KEYS: &[&str] = &[
    "run_id",
    "previous_run_id",
    "hostname",
    "language",
    "generated_at",
    "previous_generated_at",
    "timestamp",
    "taken_at",
    "job",
    "module_id",
    "action_id",
    "kind",
    "risk",
    "category",
    "decision",
    "key",
    "label_key",
    "trend",
    "redacted",
];

fn is_generic_account(name: &str) -> bool {
    SHARED_PROFILES.contains(&name) || GENERIC_ACCOUNTS.contains(&name)
}

/// Compiles a pattern written in Python `re` syntax (see the module doc).
fn py(pattern: &str, ignore_case: bool) -> Regex {
    let mut out = String::from(if ignore_case { "(?i)" } else { "" });
    let mut in_class = false;
    let mut chars = pattern.chars();
    while let Some(c) = chars.next() {
        match c {
            '\\' => match (chars.next(), in_class) {
                (Some('w'), false) => out += &format!("[{W}]"),
                (Some('w'), true) => out += W,
                // A nested class is a union inside a class: [^\W_] = [^[^w]_].
                (Some('W'), _) => out += &format!("[^{W}]"),
                (Some('s'), false) => out += &format!("[{S}]"),
                (Some('s'), true) => out += S,
                (Some('S'), _) => out += &format!("[^{S}]"),
                (Some('b'), false) => out += &format!("(?:(?<=[{W}])(?![{W}])|(?<![{W}])(?=[{W}]))"),
                (Some(n), _) => {
                    out.push('\\');
                    out.push(n);
                }
                (None, _) => out.push('\\'),
            },
            '[' if !in_class => {
                in_class = true;
                out.push(c);
            }
            ']' if in_class => {
                in_class = false;
                out.push(c);
            }
            '$' if !in_class => out += r"(?=\n?\z)",
            _ => out.push(c),
        }
    }
    compile(&out).unwrap_or_else(|e| panic!("redaction pattern {pattern:?}: {e}"))
}

/// Python's `re` has no backtracking limit; fancy-regex counts one per
/// search over the whole text, so a long log would hit its default.
fn compile(source: &str) -> Result<Regex, fancy_regex::Error> {
    fancy_regex::RegexBuilder::new(source).backtrack_limit(usize::MAX).seek(true).build()
}

macro_rules! pattern {
    ($name:ident, $ignore_case:expr, $source:expr) => {
        static $name: LazyLock<Regex> = LazyLock::new(|| py(&$source, $ignore_case));
    };
}

pattern!(
    USER_PATH,
    true,
    concat!(
        r#"(?P<prefix>(?<![A-Za-z])(?:[A-Za-z]:|\\{2,4}[^\\/\s]+\\{1,2}[A-Za-z]\$)(?P<sep>\\\\|\\|/)Users(?P=sep))"#,
        r#"(?!(?:public|default|default user|all users|defaultapppool)')"#,
        r#"(?:(?P<name>[^\\/:*?"<>|\r\n\t]+?)(?=(?P=sep))"#,
        r#"|(?P<full>(?:[^\\/:*?"<>|\s'&;,)\]]|'')+(?: (?:[^\\/:*?"<>|\s'&;,)\]]|'')+){1,2})(?=[ \t]*(?:[\r\n"']|$)|[ \t]{2})"#,
        r#"|(?P<tail>(?:[^\\/:*?"<>|\s'&;,)\]]|'')+))"#,
    )
);
const IPV4_SRC: &str = r"(?<![^\W_])(?<!\.)(?:\d{1,3}\.){3}\d{1,3}(?![^\W_]|\.\d)";
pattern!(IPV4, false, IPV4_SRC);
pattern!(IPV4_FULL, false, format!(r"\A(?:{IPV4_SRC})\z"));
pattern!(VERSION_LABEL, true, r#"(?:version|\bver\.?|\bbuild)"?[ \t]*[:=]?[ \t]*"?$"#);
pattern!(TABLE_RULE_FULL, false, r"\A[ \t]*-+(?:[ \t]+-+)*[ \t]*\z");
const H: &str = "[0-9A-Fa-f]{1,4}";
pattern!(IPV6, false, format!(r"(?<![\w:.])(?:(?:{H}:){{7}}{H}|(?:{H}:){{1,6}}(?::{H}){{1,6}})(?:%\w+)?(?![\w:])"));
pattern!(MAC_RE, false, r"(?<![\w:-])[0-9A-Fa-f]{2}([:-])[0-9A-Fa-f]{2}(?:\1[0-9A-Fa-f]{2}){4}(?![\w:-])");
pattern!(KEY_RE, false, r"(?<![\w-])[A-Z0-9]{5}(?:-[A-Z0-9]{5})+(?![\w-])");
/// A labelled value up to its last non-blank character (greedy, see redaction.py).
const VALUE: &str = r#"(?P<value>[^\s",;](?:[^\r\n",;]*[^\s",;])?)(?=[^\S\r\n]*(?:[",;\r\n]|$))"#;
pattern!(
    SERIAL_RE,
    true,
    concat!(
        r#"(?P<key>\b(?:[A-Za-z]*SerialNumber\w*|Serial Number|Serial|Service Tag|UUID|MachineGuid|IMEI|ICCID"#,
        r#"|IdentifyingNumber|Sériové číslo|Výrobné číslo|Výrobní číslo)"?[ \t]*[:=][ \t]*"?)"#,
    )
    .to_owned()
        + VALUE
);
pattern!(
    DEVICE_SERIAL,
    true,
    concat!(
        r#"(?P<key>\b(?:PNPDeviceID|DeviceID|InstanceId)"?[ \t]*[:=][ \t]*"?[^\s",;&]*&[^\s",;]*\\{1,2})"#,
        r#"(?P<value>[A-Za-z0-9_.-]{8,})(?=(?:&\d+)?(?:[\s",;]|$))"#,
    )
);
pattern!(REGISTERED_OWNER, true, r#"(?P<key>\bRegistered ?Owner"?[ \t]*[:=][ \t]*"?)"#.to_owned() + VALUE);
// Also the "Last 5 characters" line of Office's ospp.vbs /dstatus.
pattern!(
    PARTIAL_KEY,
    false,
    concat!(
        r#"(?P<key>\b(?:PartialProductKey|Last 5 characters of installed product key)"?[ \t]*[:=][ \t]*"?)"#,
        r"(?P<value>[A-Za-z0-9]{5})\b",
    )
);
// The organisation in a work OneDrive folder name ("OneDrive - Contoso Ltd").
pattern!(
    ONEDRIVE_ORG,
    false,
    r#"(?P<key>\bOneDrive - )(?P<value>[^\\/:*?"<>|\r\n\t]+?)(?=[\\/"']|[ \t]{2}|[ \t]+:|[ \t]*(?:\r|\n|$))"#
);
pattern!(
    SSID_RE,
    false,
    concat!(
        r#"(?P<key>(?<![A-Za-z])(?:SSID(?: name)?|NetProfile\.Name|ProfileName|Profile"#,
        r#"|Profil všetkých používateľov|Profil všech uživatelů)"?[ \t]*[:=][ \t]*"?)"#,
        r#"(?![A-Za-z]:[\\/])(?P<value>[^\s"](?:[^\r\n"]*[^\s"])?)(?=[^\S\r\n]*(?:"|\r|\n|$))"#,
    )
);
pattern!(
    DOMAIN_RE,
    true,
    concat!(
        r#"(?P<key>\b(?:Domain|DnsDomain|UserDomain|PrimaryDnsSuffix|ConnectionSpecificSuffix"#,
        r#"|Connection-specific DNS Suffix|DNS Suffix Search List|Primary Dns Suffix"#,
        r#"|P[rř][íi]pona DNS[^\r\n:.]*|(?:Zoznam|Seznam) p[rř][íi]pon[^\r\n:.]*)"#,
        r#""?[ \t.]*[:=][ \t]*"?)"#,
    )
    .to_owned()
        + VALUE
);
pattern!(EMAIL_RE, false, r"(?<![\w.+-])[\w.+-]+@[\w-]+(?:\.[\w-]+)+");
pattern!(SID_RE, false, r"(?<![^\W_])S-1-(?P<auth>5-21|12-1)(?:-\d+){3}(?P<rid>-\d+)?(?![^\W_])");
pattern!(UNC_HOST, false, r#"(?<![^\s"'=(,\[])(?P<lead>\\{2}|\\{4})(?P<host>[A-Za-z0-9][\w.-]*)(?=\\|[\s"',;)\]]|$)"#);
pattern!(AZUREAD_USER, true, r"(?<![\w\\])(?P<domain>AzureAD)(?P<sep>\\{1,2})(?P<user>[\w.@-]+)");
pattern!(
    DOMAIN_USER,
    true,
    concat!(
        r#"(?P<key>\b(?:[A-Za-z]*User(?:Name|Id)?|Owner|[A-Za-z]*Account(?:Name)?|Principal|Identity(?:Reference)?"#,
        r#"|Run As User|RunAsUser|Author|Caption|Name)"?[ \t]*[:=][ \t]*"?)"#,
        r#"(?P<domain><pc>|[A-Za-z0-9][\w.-]*)(?P<sep>\\{1,2})"#,
        r#"(?P<user>[^\s\\",;<>](?:[^\r\n\\",;<>]*[^\s\\",;<>])?)(?=[^\S\r\n]*(?:[",;\r\n]|$))"#,
    )
);
const GUID: &str = r"[0-9A-Fa-f]{8}(?:-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}";
pattern!(
    KEY_ID_RE,
    true,
    format!(
        r#"(?P<key>\b(?:Recovery key ID|KeyProtectorId|TenantId|Tenant ID)"?[ \t]*[:=][ \t]*"?)\{{?{GUID}\}}?(?:,[ \t]*\{{?{GUID}\}}?)*"#
    )
);
pattern!(
    SECRET_LABEL,
    true,
    concat!(
        r#"(?P<key>(?:\b(?:Key Content|Kľúčový obsah|Obsah kľúča|Obsah klíče|KeyMaterial|OA3xOriginalProductKey"#,
        r#"|RecoveryPassword)"?[ \t]*[:=][ \t]*"?|<keyMaterial>))(?P<value>[^\s<][^\r\n<]*)"#,
    )
);
pattern!(RECOVERY_PASSWORD, false, r"(?<![\w-])\d{6}(?:-\d{6}){7}(?![\w-])");
// Passwords and tokens in command lines and URLs (redaction.py, review 3 M4).
/// A quoted value, also JSON- or HTML-escaped; an unquoted one up to a blank,
/// ";" or a double quote, never the placeholder itself.
const QUOTED: &str = concat!(
    r#"\\"[^"\r\n]*\\"|&quot;(?:(?!&quot;)[^\r\n])*&quot;|&#x27;(?:(?!&#x27;)[^\r\n])*&#x27;"#,
    r#"|"[^"\r\n]*"|'[^'\r\n]*'"#,
);
const QUOTES: [&str; 5] = ["\\\"", "&quot;", "&#x27;", "\"", "'"];
/// Over-masking on purpose: "--pass=a;--token=b" is masked to the blank whole.
/// Searched for at most 512 characters: the overlapping search of
/// `mask_secrets` stays linear; a value that reached the bound is masked on
/// by the rule's tail pattern.
const UNQUOTED: &str = r#"(?!<key>)(?:(?!&quot;)[^\s"\\]|\\(?!")){1,512}"#;
const UNQUOTED_TAIL: &str = r#"(?:(?!&quot;)[^\s"\\]|\\(?!"))*"#;
const ASSIGNED_TAIL: &str = r#"(?:&(?:amp|lt|gt|apos|#\d+|#x[0-9a-f]+);|(?!&quot;)[^\s";\\]|\\(?!"))*"#;
pattern!(URL_SECRET_TAIL, true, r#"[^&\s"'#<>\\]*"#);
pattern!(WEBHOOK_TAIL, true, r#"[^\s"'<>]*"#);
pattern!(TOOL_PASSWORD_TAIL, false, UNQUOTED_TAIL);
pattern!(CLI_SECRET_TAIL, true, UNQUOTED_TAIL);
pattern!(ASSIGNED_SECRET_TAIL, true, ASSIGNED_TAIL);
/// In an assignment ";" ends the value too (a leading one is part of it
/// unless another assignment follows), but not the ";" of an HTML entity.
const UNQUOTED_ASSIGNED: &str = concat!(
    r#"(?!<key>)(?:;(?![\w -]+[=:])(?:&(?:amp|lt|gt|apos|#\d+|#x[0-9a-f]+);|(?!&quot;)[^\s";\\]|\\(?!")){0,512}"#,
    r#"|(?:&(?:amp|lt|gt|apos|#\d+|#x[0-9a-f]+);|(?!&quot;)[^\s";\\]|\\(?!")){1,512})"#,
);
const PUBLIC_URL_USERS: &[&str] = &["git", "anonymous", "ftp"];
pattern!(URL_USERINFO, false, r#"(?<=://)(?:[^/\s:@"'<>]*:[^/\s"'<>]+@|[^/?#\s"']*@)"#);
pattern!(
    URL_SECRET,
    true,
    concat!(
        r"(?P<key>[?&](?:amp;)?(?:access_token|refresh_token|id_token|token|sig|signature|code|key|api[-_]?key",
        r"|client_secret|secret|password|passwd|pass|pwd|auth|x-amz-signature|x-amz-credential|x-goog-signature",
        r#"|x-goog-credential)=)(?P<value>[^&\s"'#<>\\]{1,512})"#,
    )
);
pattern!(
    CLI_SECRET,
    true,
    format!(
        "{}(?P<value>{QUOTED}|(?<=[=:]){UNQUOTED}|(?!-){UNQUOTED})",
        concat!(
            r#"(?P<key>(?:(?<![\w-])--?|(?<![^\s"'(])/)(?:[A-Za-z0-9]+[-_])*"#,
            r"(?:password|passwd|passphrase|pass|pwd|pw|secret|token|api[-_]?key|apikey|access[-_]?key|secret[-_]?key)",
            r"(?:[ \t]*[=:][ \t]*|[ \t]+))",
        )
    )
);
pattern!(
    TOOL_PASSWORD,
    false,
    format!(
        "{}(?P<value>{QUOTED}|(?!-){UNQUOTED})",
        r"(?P<key>\b(?:sshpass(?:\.exe)?[ \t]+-p[ \t]*|mysql(?:dump|admin)?(?:\.exe)?[ \t][^\r\n]{0,200}?(?<![^ \t])-p))"
    )
);
pattern!(
    ASSIGNED_SECRET,
    true,
    format!(
        "{}(?P<value>{QUOTED}|{UNQUOTED_ASSIGNED})",
        concat!(
            r"(?P<key>(?<![\w$?&-])(?<!&amp;)(?:[A-Za-z0-9]+_)*(?:password|passwd|pwd|client[-_]?secret|secret",
            r"|(?:access|refresh|auth|id)[-_]?token|token|api[-_]?key|apikey|access[-_]?key|secret[-_]?key|private[-_]?key",
            r#"|account[-_]?key|shared[-_]?access[-_]?key|sas[-_]?token)(?:\\?["']|&quot;|&#x27;)?[ \t]*[:=][ \t]*)"#,
        )
    )
);
pattern!(
    AUTH_TOKEN,
    true,
    concat!(
        r#"(?P<key>\b(?:Authorization"?[ \t]*[:=][ \t]*"?(?:Bearer|Basic|Digest|NTLM|Negotiate)[ \t]+(?=[A-Za-z0-9._~+/-])"#,
        r"|(?:Bearer|Basic)[ \t]+(?=[A-Za-z0-9._~+/-]*\d)(?=[A-Za-z0-9._~+/-]{16}))",
        r")(?P<value>[A-Za-z0-9._~+/-]+=*)",
    )
);
pattern!(
    WEBHOOK,
    true,
    concat!(
        r"(?P<key>\b(?:hooks\.slack\.com/(?:services|workflows|triggers)|discord(?:app)?\.com/api/webhooks",
        r#"|webhook\.office\.com/webhookb2)/)(?P<value>[^\s"'<>]{1,512})"#,
    )
);
pattern!(DUID_RE, false, r"(?<![\w:-])[0-9A-Fa-f]{2}([:-])[0-9A-Fa-f]{2}(?:\1[0-9A-Fa-f]{2}){6,}(?![\w:-])");
pattern!(
    SSID_ADDED,
    false,
    concat!(
        r#"(?P<key>\bProfile[ \t]+"?)(?P<value>[^\r\n"]{1,64}?)"#,
        r#"(?="?[ \t]+is (?:added|deleted|saved|updated) (?:on|from|to) interface\b)"#,
    )
);
pattern!(VERSION_HEADER_AT, true, r"\A(?:vers|verzi|verfüg|available|k dispoz)");
pattern!(DOTTED_AT, false, r"\A\d+(?:\.\d+){1,3}(?![\w.])");
pattern!(WORD, false, r"\w+");
pattern!(WORD_AT, false, r"\A\w+");

fn group<'t>(caps: &Caps<'t>, name: &str) -> Option<&'t str> {
    caps.name(name).map(|m| m.as_str())
}

fn whole<'t>(caps: &Caps<'t>) -> &'t str {
    caps.get(0).map_or("", |m| m.as_str())
}

fn chars(s: &str) -> usize {
    s.chars().count()
}

/// `s[n:]` with a char index.
fn from_char(s: &str, n: usize) -> &str {
    s.char_indices().nth(n).map_or("", |(i, _)| &s[i..])
}

fn is_alpha(s: &str) -> bool {
    !s.is_empty() && s.chars().all(char::is_alphabetic)
}

fn found(re: &Regex, text: &str) -> bool {
    re.is_match(text).unwrap_or(false)
}

fn account_parts<'t>(caps: &Caps<'t>) -> Option<(&'t str, &'t str)> {
    let (domain, user) = (group(caps, "domain")?, group(caps, "user")?);
    let lowered = domain.to_lowercase();
    if BUILTIN_DOMAINS.contains(&lowered.as_str()) || lowered.starts_with("hkey_") {
        return None;
    }
    if is_generic_account(&strip(user).to_lowercase()) {
        return None;
    }
    Some((domain, user))
}

/// Python's `ipaddress.IPv4Address` parser: four ASCII decimal octets, no
/// leading zeros, each at most 255.
fn parse_ipv4(text: &str) -> Option<Ipv4Addr> {
    let parts: Vec<&str> = text.split('.').collect();
    if parts.len() != 4 {
        return None;
    }
    let mut octets = [0u8; 4];
    for (octet, part) in octets.iter_mut().zip(&parts) {
        if part.is_empty() || part.len() > 3 || !part.bytes().all(|b| b.is_ascii_digit()) {
            return None;
        }
        if part.len() > 1 && part.starts_with('0') {
            return None;
        }
        *octet = part.parse().ok()?;
    }
    Some(Ipv4Addr::from(octets))
}

fn keep_ipv4(text: &str) -> bool {
    // Loopback, "no address", masks and multicast say nothing about the
    // client's network; neither do the public resolvers PortableFix sets.
    let Some(address) = parse_ipv4(text) else { return true };
    address.is_loopback()
        || address.is_unspecified()
        || address.is_multicast()
        || text.starts_with("255.")
        || PUBLIC_DNS.contains(&text)
}

/// Python's `ipaddress.IPv6Address` for the shapes `IPV6` matches: eight
/// groups, or groups on both sides of one "::" standing for at least one.
fn parse_ipv6(text: &str) -> Option<Ipv6Addr> {
    let hextets = |part: &str| -> Option<Vec<u16>> {
        part.split(':')
            .map(|g| {
                let ok = (1..=4).contains(&g.len()) && g.bytes().all(|b| b.is_ascii_hexdigit());
                ok.then(|| u16::from_str_radix(g, 16).ok()).flatten()
            })
            .collect()
    };
    let groups = match text.split_once("::") {
        None => hextets(text)?,
        Some((hi, lo)) => {
            let (hi, lo) = (hextets(hi)?, hextets(lo)?);
            if hi.len() + lo.len() > 7 {
                return None;
            }
            let mut all = hi;
            all.resize(8 - lo.len(), 0);
            all.extend(lo);
            all
        }
    };
    <[u16; 8]>::try_from(groups).ok().map(Ipv6Addr::from)
}

fn keep_ipv6(text: &str) -> bool {
    let address = text.split('%').next().unwrap_or(text);
    parse_ipv6(address).is_none_or(|a| a.is_loopback() || a.is_unspecified() || a.is_multicast())
}

fn after_version_label(text: &str, start: usize) -> bool {
    let before = &text[..start];
    let before = &before[before.char_indices().rev().nth(23).map_or(0, |(i, _)| i)..];
    // Cheap exact pre-check: the label holds "ver" or "build".
    let lowered = before.to_lowercase();
    (lowered.contains("ver") || lowered.contains("build")) && found(&VERSION_LABEL, before)
}

/// (char offsets of) each table body - a header line, its dashes, rows up
/// to a blank line - and the char columns of its version columns.
type Table = (usize, usize, HashSet<usize>);

fn table_version_columns(header: &str, body: &[&str]) -> HashSet<usize> {
    let mut columns = HashSet::new();
    let mut previous_space = true;
    for (start, (i, c)) in header.char_indices().enumerate() {
        let space = is_space(c);
        if !space && previous_space {
            if found(&VERSION_HEADER_AT, &header[i..]) {
                columns.insert(start);
            } else if !body.is_empty()
                && body.iter().filter(|line| found(&DOTTED_AT, from_char(line, start))).count() * 2 >= body.len()
            {
                // winget localizes its headers: a column of mostly dotted
                // numbers is a version column whatever it is called.
                columns.insert(start);
            }
        }
        previous_space = space;
    }
    columns
}

/// `str.splitlines(keepends=True)`, from the line starts `pystr::splitlines` gives.
fn splitlines_keepends(text: &str) -> Vec<&str> {
    let starts: Vec<usize> =
        crate::pystr::splitlines(text).iter().map(|line| line.as_ptr() as usize - text.as_ptr() as usize).collect();
    starts.iter().enumerate().map(|(n, &s)| &text[s..starts.get(n + 1).copied().unwrap_or(text.len())]).collect()
}

fn version_columns(text: &str) -> Vec<Table> {
    if !text.contains('-') {
        return Vec::new();
    }
    let mut tables: Vec<Table> = Vec::new();
    let mut offset = 0;
    let mut previous = "";
    let mut current: Option<(usize, &str, Vec<&str>)> = None;
    for line in splitlines_keepends(text) {
        let bare = line.trim_end_matches(['\r', '\n']);
        if let Some((start, header, body)) = &mut current {
            if !strip(bare).is_empty() {
                body.push(bare);
            } else {
                tables.push((*start, offset, table_version_columns(header, body)));
                current = None;
            }
        }
        if current.is_none() && !strip(previous).is_empty() && found(&TABLE_RULE_FULL, bare) {
            current = Some((offset + chars(line), previous, Vec::new()));
        }
        previous = bare;
        offset += chars(line);
    }
    if let Some((start, header, body)) = current {
        tables.push((start, offset, table_version_columns(header, &body)));
    }
    tables.retain(|table| !table.2.is_empty());
    tables
}

fn in_version_column(text: &str, start: usize, char_start: usize, tables: &[Table]) -> bool {
    for (begin, end, columns) in tables {
        if *begin <= char_start && char_start < *end {
            let line_start = text[..start].rfind('\n').map_or(0, |i| i + 1);
            return columns.contains(&chars(&text[line_start..start]));
        }
    }
    false
}

/// Sorted, merged (start, end) char spans of every kept term in `text`.
fn kept_spans(text: &str, keep: &[String]) -> Vec<(usize, usize)> {
    let lowered = text.to_lowercase();
    let mut spans = Vec::new();
    for term in keep {
        let length = chars(term);
        let (mut from, mut counted, mut at) = (0, 0, 0);
        while let Some(found) = lowered[from..].find(term.as_str()) {
            let start = from + found;
            counted += chars(&lowered[at..start]);
            at = start;
            spans.push((counted, counted + length));
            // Overlapping occurrences too, like str.find(term, start + 1).
            from = start + lowered[start..].chars().next().map_or(1, char::len_utf8);
        }
    }
    spans.sort_unstable();
    let mut merged: Vec<(usize, usize)> = Vec::new();
    for (start, end) in spans {
        match merged.last_mut() {
            Some(last) if start <= last.1 => last.1 = last.1.max(end),
            _ => merged.push((start, end)),
        }
    }
    merged
}

fn inside(start: usize, end: usize, spans: &[(usize, usize)]) -> bool {
    let index = spans.partition_point(|span| span.0 <= start);
    index > 0 && end <= spans[index - 1].1
}

/// `pattern.sub` where a match lying wholly inside a kept value stays. The
/// replacement gets the match and its start as a char index.
fn sub(pattern: &Regex, text: &str, keep: &[String], mut replace: impl FnMut(&Caps, usize) -> String) -> String {
    let spans = if keep.is_empty() { Vec::new() } else { kept_spans(text, keep) };
    let mut out = String::with_capacity(text.len());
    let (mut last, mut char_last) = (0, 0);
    for caps in pattern.captures_iter(text) {
        let Ok(caps) = caps else {
            out.push_str(FAILED);
            return out;
        };
        let Some(m) = caps.get(0) else { continue };
        let start = char_last + chars(&text[last..m.start()]);
        let end = start + chars(m.as_str());
        out.push_str(&text[last..m.start()]);
        if !spans.is_empty() && inside(start, end, &spans) {
            out.push_str(m.as_str());
        } else {
            out.push_str(&replace(&caps, start));
        }
        (last, char_last) = (m.end(), end);
    }
    out.push_str(&text[last..]);
    out
}

fn normalize_keep(keep: &[&str]) -> Vec<String> {
    // A term shorter than any collected value cannot contain a match.
    let terms: HashSet<String> = keep.iter().map(|k| strip(k).to_lowercase()).collect();
    let mut terms: Vec<String> = terms.into_iter().filter(|k| chars(k) >= MIN_COLLECTED_LENGTH).collect();
    terms.sort_by_key(|k| std::cmp::Reverse(chars(k)));
    terms
}

/// `text` with personal data replaced by placeholders (<user>, <ip>, <mac>,
/// <serial>, <key>, <ssid>, <domain>, <email>, <sid>, <pc>). `keep`: values
/// never masked (the technician and client). `mask`: user profile names
/// masked wherever they appear. `hosts`: computer names masked as whole
/// words - also in \\HOST\share and HOST.domain - whatever `keep` says.
/// Idempotent.
pub fn redact_text(text: &str, keep: &[&str], mask: &[&str], hosts: &[&str]) -> String {
    if text.is_empty() {
        return String::new();
    }
    let mut collected = Collected::default();
    collected.add_names(mask);
    collected.add_hosts(hosts);
    collected.add_from(text);
    redact(text, &normalize_keep(keep), &collected.masker())
}

fn redact(text: &str, kept: &[String], masker: &Masker) -> String {
    if text.is_empty() {
        return String::new();
    }
    // First: a name like ABCD1-EFGH2 would otherwise be taken for a key.
    let text = masker.mask_hosts(text);
    // Secrets before e-mail: "peter:pw@proxy.firma.sk" looks like an address.
    let text = mask_secrets(&text, kept);
    let text = sub(&UNC_HOST, &text, &[], |caps, _| {
        let host = group(caps, "host").unwrap_or("");
        if LOCAL_UNC_HOSTS.contains(&host.to_lowercase().as_str()) || found(&IPV4_FULL, host) {
            return whole(caps).to_owned();
        }
        format!("{}{PC}", group(caps, "lead").unwrap_or(""))
    });
    let text = sub(&USER_PATH, &text, &[], |caps, _| {
        let name = ["name", "full", "tail"].iter().find_map(|g| group(caps, g)).unwrap_or("");
        if SHARED_PROFILES.contains(&strip(name).to_lowercase().as_str()) {
            return whole(caps).to_owned();
        }
        format!("{}{USER}", group(caps, "prefix").unwrap_or(""))
    });
    let text = sub(&AZUREAD_USER, &text, &[], account);
    let text = sub(&DOMAIN_USER, &text, &[], account);
    let text = sub(&EMAIL_RE, &text, kept, |_, _| EMAIL.to_owned());
    let text = sub(&SID_RE, &text, kept, |caps, _| {
        if group(caps, "auth") == Some("12-1") {
            return format!("S-1-12-1-{SID}");
        }
        format!("S-1-5-21-{SID}{}", group(caps, "rid").unwrap_or(""))
    });
    let text = sub(&KEY_ID_RE, &text, kept, labelled(KEY_ID));
    let text = sub(&SSID_RE, &text, kept, labelled(SSID));
    let text = sub(&SSID_ADDED, &text, kept, labelled(SSID));
    let text = sub(&DOMAIN_RE, &text, kept, |caps, _| {
        if strip(group(caps, "value").unwrap_or("")).to_lowercase() == WORKGROUP {
            return whole(caps).to_owned();
        }
        format!("{}{DOMAIN}", group(caps, "key").unwrap_or(""))
    });
    let text = sub(&SERIAL_RE, &text, kept, labelled(SERIAL));
    let text = sub(&DEVICE_SERIAL, &text, kept, labelled(SERIAL));
    let text = sub(&REGISTERED_OWNER, &text, &[], labelled(USER));
    let text = sub(&PARTIAL_KEY, &text, kept, labelled(KEY));
    let text = sub(&ONEDRIVE_ORG, &text, kept, labelled(DOMAIN));
    let text = sub(&SECRET_LABEL, &text, kept, labelled(KEY));
    let text = sub(&RECOVERY_PASSWORD, &text, kept, |_, _| KEY.to_owned());
    let text = sub(&DUID_RE, &text, kept, |_, _| DUID.to_owned());
    let text = sub(&MAC_RE, &text, kept, |_, _| MAC.to_owned());
    let text =
        sub(&IPV6, &text, kept, |caps, _| if keep_ipv6(whole(caps)) { whole(caps).to_owned() } else { IP.to_owned() });
    // Column offsets are taken from the text as it is now - the masks above
    // may have shortened lines.
    let tables = version_columns(&text);
    let text = sub(&IPV4, &text, kept, |caps, char_start| {
        let value = whole(caps);
        let start = caps.get(0).map_or(0, |m| m.start());
        if keep_ipv4(value)
            || after_version_label(&text, start)
            || (!tables.is_empty() && in_version_column(&text, start, char_start, &tables))
        {
            return value.to_owned();
        }
        IP.to_owned()
    });
    let text =
        sub(
            &KEY_RE,
            &text,
            kept,
            |caps, _| {
                if looks_like_key(whole(caps)) {
                    KEY.to_owned()
                } else {
                    whole(caps).to_owned()
                }
            },
        );
    masker.apply(&text, kept)
}

/// A byte span of the text and its placeholder.
type Span = (usize, usize, &'static str);
type SpansOf = fn(&Caps) -> Vec<Span>;
/// The bound, in characters, of an unquoted value searched for.
const VALUE_LIMIT: usize = 512;

/// The value of a secret match without its quotes.
fn secret_spans(caps: &Caps) -> Vec<Span> {
    let Some(value) = caps.name("value") else { return Vec::new() };
    let text = value.as_str();
    let quote = QUOTES
        .into_iter()
        .find(|q| text.len() >= 2 * q.len() && text.starts_with(q) && text.ends_with(q))
        .unwrap_or("");
    vec![(value.start() + quote.len(), value.end() - quote.len(), KEY)]
}

/// URL userinfo: the user and the password, an empty user stays empty and a
/// public user name ("git") without a password stays.
fn userinfo_spans(caps: &Caps) -> Vec<Span> {
    let Some(m) = caps.get(0) else { return Vec::new() };
    let (start, end) = (m.start(), m.end() - 1);
    let info = &m.as_str()[..m.as_str().len() - 1];
    match info.split_once(':') {
        None if info.is_empty() || PUBLIC_URL_USERS.contains(&info.to_lowercase().as_str()) => Vec::new(),
        None => vec![(start, end, USER)],
        Some((user, _)) => {
            let mut spans = if user.is_empty() { Vec::new() } else { vec![(start, start + user.len(), USER)] };
            spans.push((start + user.len() + 1, end, KEY));
            spans
        }
    }
}

/// Every secret rule runs on the original text and the union of their value
/// spans is masked - one long value cannot hide the key of another secret. A
/// rule whose value can hold its own key searches on from the value's start;
/// values are searched for at most 512 characters, so that stays linear. An
/// unquoted value that reached the bound is masked on to its real end by the
/// rule's tail, once per run (a later match whose value starts inside an
/// extended value is not extended again).
fn mask_secrets(text: &str, kept: &[String]) -> String {
    let spans = if kept.is_empty() { Vec::new() } else { kept_spans(text, kept) };
    let (secret, userinfo): (SpansOf, SpansOf) = (secret_spans, userinfo_spans);
    let rules: [(&Regex, SpansOf, bool, Option<&Regex>); 7] = [
        (&*URL_USERINFO, userinfo, false, None),
        (&*URL_SECRET, secret, true, Some(&*URL_SECRET_TAIL)),
        (&*WEBHOOK, secret, true, Some(&*WEBHOOK_TAIL)),
        (&*TOOL_PASSWORD, secret, true, Some(&*TOOL_PASSWORD_TAIL)),
        (&*CLI_SECRET, secret, true, Some(&*CLI_SECRET_TAIL)),
        (&*ASSIGNED_SECRET, secret, true, Some(&*ASSIGNED_SECRET_TAIL)),
        (&*AUTH_TOKEN, secret, false, None),
    ];
    let mut found: Vec<Span> = Vec::new();
    for (pattern, spans_of, nested, tail) in rules {
        let (mut position, mut byte_at, mut char_at, mut extended) = (0, 0, 0, 0);
        while position <= text.len() {
            let caps = match pattern.captures_from_pos(text, position) {
                Ok(Some(caps)) => caps,
                Ok(None) => break,
                // A failed search masks the whole text rather than less.
                Err(_) => return FAILED.to_owned(),
            };
            let Some(m) = caps.get(0) else { break };
            char_at += chars(&text[byte_at..m.start()]);
            byte_at = m.start();
            if spans.is_empty() || !inside(char_at, char_at + chars(m.as_str()), &spans) {
                let mut values = spans_of(&caps);
                if let (Some(tail), Some(value)) = (tail, caps.name("value")) {
                    let (start, end) = (value.start(), value.end());
                    if end - start >= VALUE_LIMIT
                        && start >= extended
                        && values == [(start, end, KEY)]
                        && chars(value.as_str()) >= VALUE_LIMIT
                    {
                        extended = match tail.find_from_pos(text, end) {
                            Ok(Some(t)) if t.start() == end => t.end(),
                            Ok(_) => end,
                            Err(_) => return FAILED.to_owned(),
                        };
                        values = vec![(start, extended, KEY)];
                    }
                }
                found.extend(values);
            }
            let next = m.start() + text[m.start()..].chars().next().map_or(1, char::len_utf8);
            let resume = if nested { caps.name("value").map_or(m.end(), |v| v.start()) } else { m.end() };
            position = next.max(resume);
        }
    }
    if found.is_empty() {
        return text.to_owned();
    }
    found.sort_unstable();
    let mut out = String::with_capacity(text.len());
    let mut last = 0;
    let mut current: Option<Span> = None;
    for (start, end, placeholder) in found {
        if let Some(cur) = &mut current {
            if start < cur.1 || (start, end) == (cur.0, cur.1) {
                cur.1 = cur.1.max(end);
                if cur.2 != placeholder {
                    cur.2 = KEY;
                }
                continue;
            }
            out.push_str(&text[last..cur.0]);
            out.push_str(cur.2);
            last = cur.1;
        }
        current = Some((start, end, placeholder));
    }
    if let Some(cur) = current {
        out.push_str(&text[last..cur.0]);
        out.push_str(cur.2);
        last = cur.1;
    }
    out.push_str(&text[last..]);
    out
}

fn labelled(placeholder: &'static str) -> impl Fn(&Caps, usize) -> String {
    move |caps, _| format!("{}{placeholder}", group(caps, "key").unwrap_or(""))
}

/// The domain part is left to the collected domains (Masker::apply).
fn account(caps: &Caps, _: usize) -> String {
    match (account_parts(caps), caps.get(0), caps.name("user")) {
        (Some(_), Some(m), Some(user)) => format!("{}{USER}", &m.as_str()[..user.start() - m.start()]),
        _ => whole(caps).to_owned(),
    }
}

fn looks_like_key(value: &str) -> bool {
    value.split('-').count() >= 3
        || (value.chars().any(|c| c.is_ascii_digit()) && value.chars().any(|c| c.is_ascii_alphabetic()))
}

fn worth_collecting(value: &str) -> bool {
    if chars(value) < MIN_COLLECTED_LENGTH || NOT_COLLECTED.contains(&value.to_lowercase().as_str()) {
        return false;
    }
    if [USER, SSID, SERIAL, DOMAIN].contains(&value) {
        return false;
    }
    // "Home", "Dell": an all-letter word this short is too likely to be
    // ordinary text somewhere else in the report.
    !(is_alpha(value) && chars(value) < MIN_COLLECTED_WORD_LENGTH)
}

fn worth_collecting_name(name: &str) -> bool {
    let lowered = strip(name).to_lowercase();
    chars(&lowered) >= MIN_COLLECTED_LENGTH && !is_generic_account(&lowered) && !lowered.contains('<')
}

/// Value -> placeholder of the SSIDs and serial numbers found by key, and
/// the user profile names, domains and computer names to mask everywhere.
#[derive(Default)]
struct Collected {
    kinds: HashMap<String, &'static str>,
    names: HashSet<String>,
    domains: HashSet<String>,
    hosts: HashSet<String>,
}

impl Collected {
    fn add_from(&mut self, text: &str) {
        for (pattern, placeholder) in
            [(&*SSID_RE, SSID), (&*SSID_ADDED, SSID), (&*SERIAL_RE, SERIAL), (&*DEVICE_SERIAL, SERIAL)]
        {
            for caps in pattern.captures_iter(text).flatten() {
                let value = strip(group(&caps, "value").unwrap_or(""));
                if worth_collecting(value) {
                    self.kinds.entry(value.to_owned()).or_insert(placeholder);
                }
            }
        }
        // A domain is also the "CONTOSO\" prefix of account names: its first
        // label, case-insensitively - DNS and NetBIOS names differ in case.
        for caps in DOMAIN_RE.captures_iter(text).flatten() {
            let value = strip(group(&caps, "value").unwrap_or(""));
            for part in [value, value.split('.').next().unwrap_or(value)] {
                if worth_collecting(part) {
                    self.domains.insert(part.to_lowercase());
                }
            }
        }
        // Only a name followed by a separator is certain to be the whole
        // folder name; a trailing one may have swallowed or lost a word.
        for caps in USER_PATH.captures_iter(text).flatten() {
            if let Some(name) = group(&caps, "name") {
                self.add_names(&[name]);
            }
        }
        for caps in REGISTERED_OWNER.captures_iter(text).flatten() {
            self.add_names(&[group(&caps, "value").unwrap_or("")]);
        }
        // The account of a DOMAIN\user value, printed elsewhere on its own.
        for pattern in [&*AZUREAD_USER, &*DOMAIN_USER] {
            for caps in pattern.captures_iter(text).flatten() {
                if let Some((_, user)) = account_parts(&caps) {
                    self.add_names(&[user]);
                }
            }
        }
    }

    fn add_names(&mut self, names: &[&str]) {
        for name in names {
            if !worth_collecting_name(name) {
                continue;
            }
            self.names.insert(strip(name).to_lowercase());
            // A full name ("Jan Novak"): its longer words on their own too -
            // the surname is printed without the first name.
            for word in split_whitespace(name).into_iter().skip(1) {
                let lowered = word.to_lowercase();
                if is_alpha(word)
                    && chars(word) >= MIN_COLLECTED_WORD_LENGTH
                    && !GENERIC_NAME_WORDS.contains(&lowered.as_str())
                    && worth_collecting_name(word)
                {
                    self.names.insert(lowered);
                }
            }
        }
    }

    fn add_hosts(&mut self, hosts: &[&str]) {
        // A computer name shorter than this ("PC") is ordinary text.
        for host in hosts {
            if chars(strip(host)) >= MIN_COLLECTED_LENGTH {
                self.hosts.insert(strip(host).to_lowercase());
            }
        }
    }

    fn masker(self) -> Masker {
        let word_or_dash = format!("{W}-");
        Masker {
            values: ValueSet::new(self.kinds.keys().cloned(), false, W.to_owned()),
            kinds: self.kinds,
            // Windows compares account and folder names case-insensitively.
            users: ValueSet::new(self.names, true, W.to_owned()),
            domains: ValueSet::new(self.domains, true, W.to_owned()),
            // "-" is an edge too: DESKTOP-AB12C is another PC than DESKTOP.
            hosts: ValueSet::new(self.hosts, true, word_or_dash),
        }
    }
}

/// Whole-value matching of many collected values: only the values whose
/// first word occurs in a text go into its regex (one alternation over
/// every value made a large audit log take minutes).
struct ValueSet {
    edge: String,
    ignore_case: bool,
    by_word: HashMap<String, Vec<String>>,
    always: Vec<String>,
    patterns: RefCell<HashMap<Vec<String>, Rc<Regex>>>,
}

impl ValueSet {
    fn new(values: impl IntoIterator<Item = String>, ignore_case: bool, edge: String) -> Self {
        let mut set =
            ValueSet { edge, ignore_case, by_word: HashMap::new(), always: Vec::new(), patterns: RefCell::default() };
        for value in values {
            // A match starts at a word boundary, so a value's first word is
            // a whole word of any text that contains it.
            match WORD_AT.find(&value) {
                Ok(Some(first)) => {
                    let first = set.fold(first.as_str());
                    set.by_word.entry(first).or_default().push(value);
                }
                _ => set.always.push(value),
            }
        }
        set
    }

    fn fold(&self, text: &str) -> String {
        if self.ignore_case {
            text.to_lowercase()
        } else {
            text.to_owned()
        }
    }

    fn pattern_for(&self, text: &str) -> Option<Rc<Regex>> {
        let mut present = self.always.clone();
        if !self.by_word.is_empty() {
            let folded = self.fold(text);
            let mut seen = HashSet::new();
            for word in WORD.find_iter(&folded).flatten() {
                if seen.insert(word.as_str()) {
                    present.extend(self.by_word.get(word.as_str()).into_iter().flatten().cloned());
                }
            }
        }
        if present.is_empty() {
            return None;
        }
        present.sort_by(|a, b| chars(b).cmp(&chars(a)).then_with(|| a.cmp(b)));
        if let Some(pattern) = self.patterns.borrow().get(&present) {
            return Some(Rc::clone(pattern));
        }
        // Whole values only, so a network called "Novak5G" leaves
        // "Novak5GHz"; the longest first, so "Home 5G" wins over "Home".
        let alternatives: Vec<_> = present.iter().map(|v| fancy_regex::escape(v)).collect();
        let source = format!(
            "{}(?<![{edge}])(?:{})(?![{edge}])",
            if self.ignore_case { "(?i)" } else { "" },
            alternatives.join("|"),
            edge = self.edge
        );
        let pattern = Rc::new(compile(&source).ok()?);
        let mut patterns = self.patterns.borrow_mut();
        if patterns.len() < 256 {
            patterns.insert(present, Rc::clone(&pattern));
        }
        Some(pattern)
    }
}

/// The collected values of one document, prepared once for all its strings.
struct Masker {
    kinds: HashMap<String, &'static str>,
    values: ValueSet,
    users: ValueSet,
    domains: ValueSet,
    hosts: ValueSet,
}

impl Masker {
    fn mask_hosts(&self, text: &str) -> String {
        match self.hosts.pattern_for(text) {
            Some(pattern) => sub(&pattern, text, &[], |_, _| PC.to_owned()),
            None => text.to_owned(),
        }
    }

    fn apply(&self, text: &str, kept: &[String]) -> String {
        let mut text = text.to_owned();
        if let Some(pattern) = self.values.pattern_for(&text) {
            text = sub(&pattern, &text, kept, |caps, _| {
                let value = whole(caps);
                if kept.contains(&value.to_lowercase()) {
                    return value.to_owned();
                }
                self.kinds.get(value).map_or(value, |kind| kind).to_owned()
            });
        }
        if let Some(pattern) = self.domains.pattern_for(&text) {
            text = sub(&pattern, &text, kept, |_, _| DOMAIN.to_owned());
        }
        if let Some(pattern) = self.users.pattern_for(&text) {
            // A profile name is personal whatever else it matches, like the
            // C:\Users\ path it came from - the kept values do not protect it.
            text = sub(&pattern, &text, &[], |_, _| USER.to_owned());
        }
        text
    }
}

/// The user profile folder names in `users_dir` (default: C:\Users on
/// Windows, nothing elsewhere), apart from the shared ones, sorted.
/// Empty when the folder cannot be read.
pub fn local_profile_names(users_dir: Option<&Path>) -> Vec<String> {
    let users_dir = match users_dir {
        Some(dir) => dir.to_path_buf(),
        None if cfg!(windows) => {
            PathBuf::from(std::env::var("SystemDrive").unwrap_or_else(|_| "C:".into()) + "\\").join("Users")
        }
        None => return Vec::new(),
    };
    let Ok(entries) = std::fs::read_dir(users_dir) else { return Vec::new() };
    let mut names: Vec<String> = entries
        .flatten()
        .filter(|entry| entry.path().is_dir())
        .map(|entry| entry.file_name().to_string_lossy().into_owned())
        .filter(|name| !SHARED_PROFILES.contains(&name.to_lowercase().as_str()))
        .collect();
    names.sort();
    names
}

/// This PC's own name (COMPUTERNAME and the host name, plus the short label
/// of a dotted one), for `hosts`.
pub fn local_hostnames() -> Vec<String> {
    let computer = std::env::var_os("COMPUTERNAME").unwrap_or_default();
    host_names(&[&computer.to_string_lossy(), &crate::audit::hostname()])
}

/// [`local_hostnames`] of the names given; of two that differ only in case, the first.
pub fn host_names(names: &[&str]) -> Vec<String> {
    let mut found: Vec<String> = Vec::new();
    for raw in names {
        for name in [strip(raw), strip(raw.split('.').next().unwrap_or(raw))] {
            if !name.is_empty() && !found.iter().any(|f| f.to_lowercase() == name.to_lowercase()) {
                found.push(name.to_owned());
            }
        }
    }
    found.sort();
    found
}

/// The local account names apart from the built-in ones: an account that
/// never signed in, or was renamed, has no matching profile folder. Empty off
/// Windows; None when they cannot be read, so they could not be masked.
pub fn local_account_names() -> Option<Vec<String>> {
    #[cfg(windows)]
    let mut names = crate::win::local_accounts()?;
    #[cfg(not(windows))]
    let mut names: Vec<String> = Vec::new();
    names.retain(|name| !name.is_empty() && !GENERIC_ACCOUNTS.contains(&name.to_lowercase().as_str()));
    names.sort();
    Some(names)
}

/// The account part of "DOMAIN\user" names, for `mask`: an AzureAD or
/// renamed account need not match its profile folder.
pub fn account_names(accounts: &[&str]) -> Vec<String> {
    accounts
        .iter()
        .map(|account| strip(account))
        .filter(|account| !account.is_empty())
        .map(|account| account.rsplit('\\').next().unwrap_or(account).to_owned())
        .collect()
}

fn is_structural(key: &Value) -> bool {
    key.as_str().is_some_and(|k| STRUCTURAL_KEYS.contains(&k))
}

fn strings<'v>(value: &'v Value, out: &mut Vec<&'v str>) {
    match value {
        Value::Str(s) => out.push(s),
        Value::Map(entries) => entries.iter().filter(|(k, _)| !is_structural(k)).for_each(|(_, v)| strings(v, out)),
        Value::Seq(items) => items.iter().for_each(|v| strings(v, out)),
        _ => {}
    }
}

/// A copy of a JSON-like value with every string redacted, except the
/// structural fields (ids, timestamps, the technician's own entries). The
/// values collected anywhere in it - and `mask` - are masked everywhere in
/// it, and so are the computer names in `hosts` (also in "hostname").
pub fn redact_data(data: &Value, keep: &[&str], mask: &[&str], hosts: &[&str]) -> Value {
    let kept = normalize_keep(keep);
    let mut collected = Collected::default();
    collected.add_names(mask);
    collected.add_hosts(hosts);
    let mut texts = Vec::new();
    strings(data, &mut texts);
    for text in texts {
        collected.add_from(text);
    }
    let masker = collected.masker();

    fn walk(value: &Value, kept: &[String], masker: &Masker) -> Value {
        match value {
            Value::Str(s) => Value::Str(redact(s, kept, masker)),
            Value::Map(entries) => Value::Map(
                entries
                    .iter()
                    .map(|(k, v)| {
                        let v = match (k.as_str(), v) {
                            (Some("hostname"), Value::Str(s)) => Value::Str(masker.mask_hosts(s)),
                            _ if is_structural(k) => v.clone(),
                            _ => walk(v, kept, masker),
                        };
                        (k.clone(), v)
                    })
                    .collect(),
            ),
            Value::Seq(items) => Value::Seq(items.iter().map(|v| walk(v, kept, masker)).collect()),
            other => other.clone(),
        }
    }
    walk(data, &kept, &masker)
}

#[cfg(test)]
mod tests {
    //! tests/test_redaction.py, test by test (the report, i18n and
    //! local_hostnames / local_account_names tests have no Rust counterpart).
    use super::*;
    use serde_json::{json, Value as Json};
    use std::time::Instant;

    fn rt(text: &str) -> String {
        redact_text(text, &[], &[], &[])
    }

    fn same(texts: &[&str]) {
        for text in texts {
            assert_eq!(rt(text), *text);
        }
    }

    fn pairs(cases: &[(&str, &str)]) {
        for (text, expected) in cases {
            assert_eq!(rt(text), *expected, "input {text:?}");
        }
    }

    fn val(j: Json) -> Value {
        match j {
            Json::Null => Value::Null,
            Json::Bool(b) => Value::Bool(b),
            Json::Number(n) => n.as_i64().map_or_else(|| Value::Float(n.as_f64().unwrap()), |i| Value::Int(i.into())),
            Json::String(s) => Value::Str(s),
            Json::Array(a) => Value::Seq(a.into_iter().map(val).collect()),
            Json::Object(o) => Value::Map(o.into_iter().map(|(k, v)| (Value::Str(k), val(v))).collect()),
        }
    }

    fn rd(data: Json, keep: &[&str], hosts: &[&str]) -> Value {
        redact_data(&val(data), keep, &[], hosts)
    }

    fn out_of(v: &Value, key: &str) -> String {
        v.get(key).and_then(Value::as_str).unwrap().to_owned()
    }

    #[test]
    fn user_names_in_paths_are_masked() {
        pairs(&[
            (r"Deleted C:\Users\jnovak\AppData\Local\Temp\a.tmp", r"Deleted C:\Users\<user>\AppData\Local\Temp\a.tmp"),
            (r"C:\Users\Ján Novák\Desktop\x.txt", r"C:\Users\<user>\Desktop\x.txt"),
            (r"d:\users\eva\Documents", r"d:\users\<user>\Documents"),
            ("C:/Users/eva/Downloads/setup.exe", "C:/Users/<user>/Downloads/setup.exe"),
            (r"Profile: C:\Users\jnovak", r"Profile: C:\Users\<user>"),
            (r#""C:\Users\jnovak" removed"#, r#""C:\Users\<user>" removed"#),
            (r"C:\Users\jnovak and more text", r"C:\Users\<user> and more text"),
            (r#"{"output": "C:\\Users\\jnovak\\AppData"}"#, r#"{"output": "C:\\Users\\<user>\\AppData"}"#),
        ]);
    }

    #[test]
    fn shared_profiles_and_other_paths_stay() {
        same(&[
            r"C:\Users\Public\Desktop\shortcut.lnk",
            r"C:\Users\Default\NTUSER.DAT",
            r"C:\Users\All Users\Microsoft",
            r"C:\Windows\System32\drivers\etc\hosts",
            r"C:\ProgramData\Users\x",
            "Users: 3",
        ]);
    }

    #[test]
    fn ipv4_addresses_are_masked_but_not_loopback_masks_or_public_resolvers() {
        let text = "IPv4 192.168.1.10, gateway 192.168.1.1. link-local 169.254.12.3, public 85.237.1.9\n\
                    mask 255.255.255.0, loopback 127.0.0.1, none 0.0.0.0, multicast 224.0.0.251, dns 8.8.8.8 1.1.1.1";
        assert_eq!(
            rt(text),
            "IPv4 <ip>, gateway <ip>. link-local <ip>, public <ip>\n\
             mask 255.255.255.0, loopback 127.0.0.1, none 0.0.0.0, multicast 224.0.0.251, dns 8.8.8.8 1.1.1.1"
        );
    }

    #[test]
    fn an_address_after_a_word_ending_in_ver_is_still_masked() {
        let out = rt("DNSServer : 192.168.1.1\nDNS Server: 10.0.0.2\nFileVersion : 6.3.9600.1");
        assert_eq!(out, "DNSServer : <ip>\nDNS Server: <ip>\nFileVersion : 6.3.9600.1");
    }

    #[test]
    fn no_false_positives() {
        same(&[
            "Microsoft Windows 10.0.26100.1",
            "OS build 10.0.19045.4291",
            "PowerShell 5.1.22621.4391",
            "Driver 31.0.101.5186 (1.2.3.4.5)",
            "App v1.2.3.4",
            "Version=2.0.0.0",
            "Not an address: 999.300.1.1",
            "KB5034441 installed 2026-09-25",
            "SHA256 9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08",
            "{6F9619FF-8B86-D011-B42D-00C04FC964FF}",
            "ApplicationID='55c92734-d682-4d71-983e-d6ec3f16059f'",
            "0x80070005 HRESULT, Event ID 7031",
            "Started 12:34:56, took 00:01:02",
            "2026-09-25T12:34:56.123456+00:00",
            "[System.Net.Dns]::GetHostEntry($ip); [Math]::Abs(-1); [Environment]::Exit(1)",
            "DESKTOP-AB12CDE / LAPTOP-7Q2K9",
            "Wi-Fi, x64-based PC, UTF-8, ARM64",
            "Serial ports: 2",
            "12345-67890",
        ]);
    }

    #[test]
    fn ipv6_addresses_are_masked_but_not_loopback() {
        let text = "Link-local fe80::1c2b:3d4e:5f60:7a8b%12\n\
                    Global 2001:db8:85a3::8a2e:370:7334 and 2a02:8308:a001:1d00:1c2b:3d4e:5f60:7a8b\nLoopback ::1";
        assert_eq!(rt(text), "Link-local <ip>\nGlobal <ip> and <ip>\nLoopback ::1");
    }

    #[test]
    fn mac_addresses_are_masked_in_both_notations() {
        let text = "Ethernet  Up  1 Gbps  00-1A-2B-3C-4D-5E\nBSSID : aa:bb:cc:dd:ee:ff";
        assert_eq!(rt(text), "Ethernet  Up  1 Gbps  <mac>\nBSSID : <mac>");
    }

    #[test]
    fn serial_numbers_are_masked_by_their_property_name() {
        let out = rt("Manufacturer      : Dell Inc.\r\nSMBIOSBIOSVersion : 1.21.0\r\n\
                      SerialNumber      : 5CD1234XYZ\r\nReleaseDate       : 01.02.2024\r\n");
        assert!(out.contains("SerialNumber      : <serial>\r\n"));
        assert!(!out.contains("5CD1234XYZ"));
        assert!(out.contains("Dell Inc.") && out.contains("1.21.0") && out.contains("01.02.2024"));
    }

    #[test]
    fn serial_number_variants() {
        pairs(&[
            (r#"{"SerialNumber": "WD-WX12A3456789"}"#, r#"{"SerialNumber": "<serial>"}"#),
            ("SerialNumber=ABC123", "SerialNumber=<serial>"),
            ("Disk Serial Number: S4EVNX0N123456", "Disk Serial Number: <serial>"),
            ("DiskSerialNumber : 0025_38B5_71B2_1234.", "DiskSerialNumber : <serial>"),
        ]);
    }

    #[test]
    fn empty_serial_number_does_not_swallow_the_next_line() {
        same(&["SerialNumber : \r\nReleaseDate : 2024"]);
    }

    #[test]
    fn a_serial_number_is_masked_wherever_it_repeats() {
        assert_eq!(
            rt("SerialNumber : 5CD1234XYZ\nService tag 5CD1234XYZ on the sticker"),
            "SerialNumber : <serial>\nService tag <serial> on the sticker"
        );
    }

    #[test]
    fn product_keys_and_fragments_are_masked() {
        let out = rt("Name              : Windows(R), Professional edition\nLicenseStatus     : 1\n\
                      PartialProductKey : 3V66T\nFull key VK7JG-NPHTM-C97JM-9MPGT-3V66T, masked \
                      XXXXX-XXXXX-XXXXX-XXXXX-3V66T, product ID 00330-80000-00000-AA946");
        assert!(out.contains("PartialProductKey : <key>\n"));
        assert!(out.ends_with("Full key <key>, masked <key>, product ID <key>"));
        assert!(out.contains("LicenseStatus     : 1"));
    }

    #[test]
    fn wifi_ssid_and_the_profile_naming_it_are_masked() {
        let out = rt("    Name                   : Wi-Fi\r\n    SSID                   : Novakovci Home 5G\r\n    \
                      BSSID                  : aa:bb:cc:dd:ee:ff\r\n    Profile                : Novakovci Home 5G\r\n    \
                      Signal                 : 92%\r\n");
        assert!(!out.contains("Novakovci"));
        assert!(out.contains("SSID                   : <ssid>\r\n"));
        assert!(out.contains("Profile                : <ssid>\r\n"));
        assert!(out.contains("BSSID                  : <mac>\r\n"));
        assert!(out.contains("Name                   : Wi-Fi") && out.contains("92%"));
    }

    #[test]
    fn a_short_ssid_is_not_masked_everywhere() {
        assert_eq!(rt("SSID : AB\nABC and AB"), "SSID : <ssid>\nABC and AB");
    }

    #[test]
    fn kept_values_are_never_masked() {
        let text = "Computer ABCD1-EFGH2 checked, client ABC12-DEF34, other ZZZZ1-YYYY2";
        let out = redact_text(text, &["abcd1-efgh2", "ABC12-DEF34"], &[], &[]);
        assert_eq!(out, "Computer ABCD1-EFGH2 checked, client ABC12-DEF34, other <key>");
    }

    #[test]
    fn redaction_is_idempotent() {
        let once = rt(
            r"C:\Users\jnovak\x 192.168.1.10 00-1A-2B-3C-4D-5E SerialNumber : ABC123 VK7JG-NPHTM-C97JM-9MPGT-3V66T fe80::1c2b:3d4e",
        );
        assert_eq!(rt(&once), once);
        for secret in ["jnovak", "192.168.1.10", "00-1A-2B", "ABC123", "VK7JG", "fe80"] {
            assert!(!once.contains(secret), "{secret} in {once}");
        }
    }

    #[test]
    fn empty_text_passes_through() {
        assert_eq!(rt(""), "");
    }

    #[test]
    fn redact_data_walks_json_and_keeps_structure() {
        let data = json!({
            "run_id": "20260925T100000-abcd",
            "hostname": "DESKTOP-AB12C",
            "generated_at": "2026-09-25T10:00:00+00:00",
            "job": {"technician": "Ján", "client": r"C:\Users\ignored-on-purpose", "note": "192.168.1.10"},
            "snapshot_before": {"free_gb": 10.5, "temp_bytes": 123},
            "actions": [
                {"timestamp": "2026-09-25T10:00:01+00:00", "module_id": "m06_network", "action_id": "net_wifi_diagnostics",
                 "exit_code": 0, "dry_run": false, "output": "SSID : CafeNet\nBSSID : aa:bb:cc:dd:ee:ff"},
                {"timestamp": "2026-09-25T10:00:02+00:00", "module_id": "m06_network", "action_id": "net_ip_config_report",
                 "exit_code": 0, "dry_run": false, "output": "Connected to CafeNet with 10.0.0.23", "warned": null},
            ],
        });
        let input = val(data.clone());
        let out = redact_data(&input, &[], &[], &[]);
        assert_eq!(input, val(data), "the input is never changed");
        for key in ["run_id", "hostname", "job", "snapshot_before"] {
            assert_eq!(out.get(key), input.get(key));
        }
        let Some(Value::Seq(actions)) = out.get("actions") else { panic!() };
        assert_eq!(out_of(&actions[0], "output"), "SSID : <ssid>\nBSSID : <mac>");
        assert_eq!(out_of(&actions[1], "output"), "Connected to <ssid> with <ip>");
        assert_eq!(actions[1].get("warned"), Some(&Value::Null));
        assert_eq!(actions[1].get("exit_code"), Some(&Value::Int(0)));
    }

    #[test]
    fn redact_data_keeps_the_hostname_inside_command_output() {
        let data = json!({"hostname": "PC-AB123-CD456", "output": "Computer PC-AB123-CD456 at 192.168.0.5"});
        assert_eq!(out_of(&rd(data, &["PC-AB123-CD456"], &[]), "output"), "Computer PC-AB123-CD456 at <ip>");
    }

    #[test]
    fn a_profile_name_with_a_space_at_the_end_of_a_value_is_masked_whole() {
        pairs(&[
            (r"LocalPath : C:\Users\Jan Novak", r"LocalPath : C:\Users\<user>"),
            (
                "LocalPath : C:\\Users\\Ján Novák Starší\r\nLastUseTime : 1.9.2024",
                "LocalPath : C:\\Users\\<user>\r\nLastUseTime : 1.9.2024",
            ),
            ("C:\\Users\\Jan Novak     9/1/2024 10:00:00", "C:\\Users\\<user>     9/1/2024 10:00:00"),
            (r#""C:\Users\Jan Novak""#, r#""C:\Users\<user>""#),
        ]);
    }

    #[test]
    fn profile_names_from_paths_are_masked_everywhere_in_the_document() {
        let text = "User                 Path\r\n----                 ----\r\n\
                    DESKTOP-X\\Jan Novak  C:\\Users\\Jan Novak\\\r\nOwner jan novak signed in";
        let out = redact_text(text, &["DESKTOP-X"], &[], &[]);
        assert!(!out.contains("Novak") && !out.contains("novak"));
        assert!(out.contains(r"DESKTOP-X\<user>  C:\Users\<user>\"));
        assert!(out.ends_with("Owner <user> signed in"));
    }

    #[test]
    fn profile_names_passed_in_are_masked_everywhere() {
        assert_eq!(redact_text(r"User : DESKTOP-X\Jan Novak", &[], &["Jan Novak"], &[]), r"User : DESKTOP-X\<user>");
        let out = rd(json!([{"output": r"DESKTOP-X\eva"}, {"output": r"C:\Users\eva\Desktop"}]), &[], &[]);
        assert_eq!(out, val(json!([{"output": r"DESKTOP-X\<user>"}, {"output": r"C:\Users\<user>\Desktop"}])));
    }

    #[test]
    fn generic_account_names_are_not_masked_outside_paths() {
        let text = r"C:\Users\Administrator\Desktop - Administrator, user and Public stay";
        assert_eq!(
            redact_text(text, &[], &["Administrator", "user", "Public", "ab"], &[]),
            r"C:\Users\<user>\Desktop - Administrator, user and Public stay"
        );
    }

    #[test]
    fn local_profile_names_lists_the_folders_but_not_the_shared_ones() {
        let dir = std::env::temp_dir().join(format!("pfx-redaction-{}", std::process::id()));
        for name in ["Jan Novak", "eva", "Public", "Default", "All Users"] {
            std::fs::create_dir_all(dir.join(name)).unwrap();
        }
        std::fs::write(dir.join("desktop.ini"), "x").unwrap();
        let names = local_profile_names(Some(&dir));
        let missing = local_profile_names(Some(&dir.join("missing")));
        std::fs::remove_dir_all(&dir).unwrap();
        assert_eq!(names, ["Jan Novak", "eva"]);
        assert!(missing.is_empty());
    }

    #[test]
    fn versions_in_a_driver_version_table_column_stay() {
        let out = rt("\r\nDeviceName             DriverVersion Manufacturer\r\n\
                      ----------             ------------- ------------\r\n\
                      Intel Chipset          10.1.18.2     Intel\r\n\
                      Wi-Fi at 192.168.1.5   1.33.0.0      Realtek\r\n\r\nGateway 10.1.18.2");
        assert!(out.contains("Intel Chipset          10.1.18.2     Intel"));
        assert!(out.contains("Wi-Fi at <ip>   1.33.0.0      Realtek"));
        assert!(out.ends_with("Gateway <ip>"));
    }

    #[test]
    fn winget_version_and_available_columns_are_not_addresses() {
        for header in [
            "Name     Id       Version  Available  Source",
            "Názov    Id       Verzia   K dispozícii  Zdroj",
            "Name     Id       Spalte3  Spalte4    Quelle",
        ] {
            let out = rt(&format!(
                "{header}\n-----------------------------------------------\n\
                 Foo      Foo.Bar  1.2.3.4  1.2.3.5    winget\nBaz      Baz.Qux  10.0.1.2 10.0.2.0   winget\n\
                 \nGateway 10.0.1.2"
            ));
            assert!(!out.split("\n\n").next().unwrap().contains(IP), "{out}");
            assert!(out.ends_with("Gateway <ip>"));
        }
    }

    #[test]
    fn a_common_word_as_ssid_or_serial_is_masked_only_on_its_own_line() {
        let text = "SSID : Home\nOS : Windows 11 Home\nSerialNumber : Default string\nBaseBoard : Default string";
        assert_eq!(
            rt(text),
            "SSID : <ssid>\nOS : Windows 11 Home\nSerialNumber : <serial>\nBaseBoard : Default string"
        );
        let out = rd(json!([{"output": "SSID : Home"}, {"output": "OS : Windows 11 Home"}]), &[], &[]);
        let Value::Seq(items) = out else { panic!() };
        assert_eq!(out_of(&items[1], "output"), "OS : Windows 11 Home");
    }

    #[test]
    fn pathological_inputs_stay_fast() {
        let started = Instant::now();
        assert_eq!(rt(&format!("SerialNumber : a{}b", " ".repeat(40000))), "SerialNumber : <serial>");
        assert_eq!(rt(&format!("SSID : a{}b", " ".repeat(40000))), "SSID : <ssid>");
        let path = r"data C:\Users\jan\x ".repeat(50);
        let mut entries: Vec<Json> = (0..1000)
            .map(|i| json!({"output": format!("SSID : net{i:05}\nSerialNumber : SN{i:06}\n{path}")}))
            .collect();
        entries.push(json!({"output": "joined net00007 and net00999"}));
        let Value::Seq(out) = rd(Json::Array(entries), &[], &[]) else { panic!() };
        assert_eq!(out_of(out.last().unwrap(), "output"), "joined <ssid> and <ssid>");
        // The command-line and URL secret rules (review 3 M4).
        for text in [
            format!("--{}", "a-".repeat(40000)),
            format!("://{}:{}", "a".repeat(80000), "b".repeat(80000)),
            format!("Bearer {}", "a".repeat(80000)),
            format!("mysql{}", " -p".repeat(40000)),
            "Profile ".repeat(40000),
            format!("{}=", "a_".repeat(80000)),
            "?token".repeat(40000),
            "x://a:".repeat(40000),
            "00-".repeat(60000),
            "-pw ".repeat(40000),
            "/pass ".repeat(40000),
            "password=".repeat(40000),
            format!("password=&quot;{}", "a".repeat(80000)),
            format!("password={}", "\\".repeat(80000)),
            format!("://{}", "a@".repeat(40000)),
            format!("token=\\\"{}", "a".repeat(80000)),
            "x://a".repeat(40000),
            "sshpass -p '".repeat(20000),
            "&amp;token=".repeat(20000),
            "password=&quot;".repeat(20000),
            format!("password=&{}", "a".repeat(80000)),
            format!("password={}", "&a".repeat(40000)),
            format!("://a:{}", "?".repeat(80000)),
            "://:".repeat(40000),
            format!("--pass={}", "a;".repeat(40000)),
            format!("--pass=a;{}", "b".repeat(80000)),
            format!("://a:{}", "@".repeat(80000)),
        ] {
            rt(&text);
        }
        // Python allows 20 s; an unoptimized test build gets more room.
        assert!(started.elapsed().as_secs() < 60, "{:?}", started.elapsed());
    }

    #[test]
    fn account_names_takes_the_account_part_of_domain_names() {
        assert_eq!(account_names(&["AzureAD\\JanNovak", "PC\\klient", "eva", "", "  "]), ["JanNovak", "klient", "eva"]);
    }

    #[test]
    fn network_profile_name_is_masked_like_the_ssid() {
        let out = rt("InterfaceAlias       : Wi-Fi\r\nInterfaceIndex       : 12\r\n\
                      InterfaceDescription : Intel(R) Wi-Fi 6 AX201 160MHz\r\nNetProfile.Name      : MojaWifi-5G\r\n\
                      IPv4Address          : 192.168.1.23\r\nIPv4DefaultGateway   : 192.168.1.1\r\n\
                      DNSServer            : 192.168.1.1\r\n\r\nnetsh: Profile : MojaWifi-5G\r\n    \
                      All User Profile     : MojaWifi-5G\r\nconnected to MojaWifi-5G");
        assert!(!out.contains("MojaWifi"));
        assert!(out.contains("NetProfile.Name      : <ssid>"));
        assert!(out.ends_with("connected to <ssid>"));
    }

    #[test]
    fn domain_is_masked_with_its_netbios_prefix_but_workgroup_stays() {
        let out = rt("Domain              : contoso.local\r\nManufacturer        : Dell Inc.\r\n\
                      PartOfDomain        : True\r\nDomainRole          : 1\r\nUserName            : CONTOSO\\jnovak\r\n\
                      PrimaryDnsSuffix : contoso.local\r\nConnection-specific DNS Suffix  . : contoso.local\r\n");
        assert!(!out.to_lowercase().contains("contoso"));
        assert!(out.contains("Domain              : <domain>"));
        assert!(out.contains(r"UserName            : <domain>\<user>"));
        assert!(out.contains("DomainRole          : 1"));
        assert_eq!(rt("Domain : WORKGROUP\nProfile : Public"), "Domain : WORKGROUP\nProfile : <ssid>");
        same(&["Domain : WORKGROUP\nC:\\Users\\Public\\x"]);
    }

    #[test]
    fn a_short_kept_value_does_not_make_redaction_quadratic() {
        let started = Instant::now();
        let out = redact_text(&"1.2.3.4 ".repeat(50000), &["1"], &[], &[]);
        assert!(started.elapsed().as_secs() < 30, "{:?}", started.elapsed());
        assert_eq!(out, "<ip> ".repeat(50000));
    }

    #[test]
    fn emails_sids_and_admin_share_paths_are_masked() {
        pairs(&[
            ("UserEmail : jan.novak@firma.sk", "UserEmail : <email>"),
            ("call jan+pc@firma-x.co.uk today", "call <email> today"),
            ("User SID S-1-5-21-1234567890-987654321-55555-1001 here", "User SID S-1-5-21-<sid>-1001 here"),
            (r"HKU\S-1-5-21-1234567890-987654321-55555\Software", r"HKU\S-1-5-21-<sid>\Software"),
            (r"HKU\S-1-12-1-11-22-33-44_Classes", r"HKU\S-1-12-1-<sid>_Classes"),
            (r"'C:\Users\Public' 'a\b' 'C:\Users\Ján Kováč\x'", r"'C:\Users\Public' 'a\b' 'C:\Users\<user>\x'"),
            ("S-1-5-18 and S-1-5-32-544", "S-1-5-18 and S-1-5-32-544"),
            (r"\\PC01\c$\Users\jano\Desktop", r"\\<pc>\c$\Users\<user>\Desktop"),
            (r#"{"p": "\\\\PC01\\c$\\Users\\jano\\x"}"#, r#"{"p": "\\\\<pc>\\c$\\Users\\<user>\\x"}"#),
        ]);
    }

    #[test]
    fn bitlocker_key_protector_ids_are_masked() {
        let text = "BitLocker protects C: - have the recovery key at hand. Recovery key ID: \
                    {1A2B3C4D-0000-1111-2222-333344445555}, 9f8e7d6c-aaaa-bbbb-cccc-ddddeeeeffff\n\
                    KeyProtectorId : {1A2B3C4D-0000-1111-2222-333344445555}\n\
                    Driver class {4d36e967-e325-11ce-bfc1-08002be10318} stays";
        let out = rt(text);
        assert_eq!(
            out,
            "BitLocker protects C: - have the recovery key at hand. Recovery key ID: <key-id>\n\
             KeyProtectorId : <key-id>\nDriver class {4d36e967-e325-11ce-bfc1-08002be10318} stays"
        );
        assert_eq!(rt(&out), out);
    }

    #[test]
    fn a_missing_recovery_key_id_line_is_left_alone() {
        same(&["Recovery key ID: no recovery password protector"]);
    }

    #[test]
    fn known_not_masked_unc_server_names_and_urls() {
        same(&[r"Share \FILESRV\data mapped"]);
    }

    #[test]
    fn hostname_is_masked_as_a_whole_word() {
        for (text, expected) in [
            (r"\\JAN-LAPTOP\share\file.txt", r"\\<pc>\share\file.txt"),
            (r"\\JAN-LAPTOP\C$\Windows", r"\\<pc>\C$\Windows"),
            ("JAN-LAPTOP.contoso.local is up", "<pc>.contoso.local is up"),
            ("ping jan-laptop.lan", "ping <pc>.lan"),
            ("Jan-Laptop and jan-LAPTOP", "<pc> and <pc>"),
            (r"JAN-LAPTOP\Administrator", r"<pc>\Administrator"),
            ("Computer: JAN-LAPTOP, checked", "Computer: <pc>, checked"),
        ] {
            assert_eq!(redact_text(text, &[], &[], &["JAN-LAPTOP"]), expected);
        }
    }

    #[test]
    fn a_name_inside_another_word_is_not_masked() {
        for text in ["JAN-LAPTOP2 and JAN-LAPTOP-OLD and XJAN-LAPTOP", "MYJAN-LAPTOPS"] {
            assert_eq!(redact_text(text, &[], &[], &["JAN-LAPTOP"]), text);
        }
    }

    #[test]
    fn a_plain_word_hostname_does_not_hit_longer_words_or_hyphenated_names() {
        let out = redact_text("DESKTOP-AB12C, Desktops, desktop folder, DESKTOP", &[], &[], &["desktop"]);
        assert_eq!(out, "DESKTOP-AB12C, Desktops, <pc> folder, <pc>");
    }

    #[test]
    fn short_or_empty_hostnames_are_ignored() {
        let text = r"PC pc A, PC\share";
        for host in ["", "A", "PC", "  "] {
            assert_eq!(redact_text(text, &[], &[], &[host]), text);
        }
    }

    #[test]
    fn hostname_wins_over_keep_and_the_key_rule() {
        let out = redact_text("on ABCD1-EFGH2, key VK7JG-NPHTM-C97JM", &["ABCD1-EFGH2"], &[], &["ABCD1-EFGH2"]);
        assert_eq!(out, "on <pc>, key <key>");
    }

    #[test]
    fn hostname_masking_is_idempotent_and_off_without_hosts() {
        let text = r"\\JAN-LAPTOP\share JAN-LAPTOP.lan";
        assert_eq!(rt(text), r"\\<pc>\share JAN-LAPTOP.lan");
        let once = redact_text(text, &[], &[], &["JAN-LAPTOP"]);
        assert_eq!(redact_text(&once, &[], &[], &["JAN-LAPTOP"]), once);
    }

    #[test]
    fn redact_data_masks_the_hostname_field_and_the_text_only_with_hosts() {
        let data = json!({"hostname": "JAN-LAPTOP", "run_id": "r1", "job": {"note": "JAN-LAPTOP"},
                          "output": r"Connected \\JAN-LAPTOP\share from 192.168.0.5"});
        assert_eq!(out_of(&rd(data.clone(), &[], &[]), "hostname"), "JAN-LAPTOP");
        let out = rd(data.clone(), &["JAN-LAPTOP"], &["jan-laptop"]);
        assert_eq!(out_of(&out, "hostname"), PC);
        assert_eq!(out_of(&out, "run_id"), "r1");
        assert_eq!(out.get("job"), val(data).get("job"));
        assert_eq!(out_of(&out, "output"), r"Connected \\<pc>\share from <ip>");
    }

    #[test]
    fn wifi_key_material_is_masked_in_every_form_netsh_prints_it() {
        let out = rt("    Key Content            : My pass phrase 1!\n<keyMaterial>s3cr3t pw</keyMaterial>\n\
                      KeyMaterial : hunter2\nAuthentication         : WPA2-Personal");
        assert_eq!(
            out,
            "    Key Content            : <key>\n<keyMaterial><key></keyMaterial>\n\
             KeyMaterial : <key>\nAuthentication         : WPA2-Personal"
        );
        assert_eq!(rt(&out), out);
    }

    #[test]
    fn firmware_product_key_is_masked_by_label_and_by_shape() {
        assert_eq!(
            rt("OA3xOriginalProductKey : VK7JG-NPHTM-C97JM-9MPGT-3V66T\nNote: key VK7JG-NPHTM-C97JM-9MPGT-3V66T saved"),
            "OA3xOriginalProductKey : <key>\nNote: key <key> saved"
        );
        assert_eq!(rt("OA3xOriginalProductKey : AB12"), "OA3xOriginalProductKey : <key>");
    }

    #[test]
    fn bitlocker_recovery_password_is_masked_but_not_a_longer_number() {
        let password = "123456-234567-345678-456789-567890-678901-789012-890123";
        assert_eq!(rt(&format!("RecoveryPassword : {password}")), "RecoveryPassword : <key>");
        assert_eq!(rt(&format!("typed {password} here")), "typed <key> here");
        same(&["123456-234567-345678-456789-567890-678901-789012", &format!("{password}-111111")]);
    }

    #[test]
    fn redact_data_masks_the_reinstall_secrets_inside_action_output() {
        let report = json!({"results": [{"output": "Key Content : pw123\nOA3xOriginalProductKey : VK7JG-NPHTM-C97JM-9MPGT-3V66T"}]});
        let Some(Value::Seq(results)) = rd(report, &[], &[]).get("results").cloned() else { panic!() };
        assert_eq!(out_of(&results[0], "output"), "Key Content : <key>\nOA3xOriginalProductKey : <key>");
    }

    #[test]
    fn review_s7_gaps_are_masked() {
        let cases = [
            ("PortName : IP_192.168.1.50", "PortName : IP_<ip>"),
            ("Name : 192.168.1.50_1", "Name : <ip>_1"),
            (r"Path: \\FILESRV01\share\docs", r"Path: \\<pc>\share\docs"),
            (r"Root : \\nas-01.contoso.local\backup", r"Root : \\<pc>\backup"),
            (r#"{"p": "\\\\FILESRV01\\share"}"#, r#"{"p": "\\\\<pc>\\share"}"#),
            (r"Server : \\FILESRV01", r"Server : \\<pc>"),
            (r"\\192.168.1.20\scans", r"\\<ip>\scans"),
            ("SID : S-1-12-1-1234567890-1234567890-1234567890-1234567890", "SID : S-1-12-1-<sid>"),
            (r"Owner : CONTOSO\jnovak", r"Owner : CONTOSO\<user>"),
            (r#""UserName": "CONTOSO\\jnovak""#, r#""UserName": "CONTOSO\\<user>""#),
            (r"Run As User: CONTOSO\Jan Novak", r"Run As User: CONTOSO\<user>"),
            (r"signed in as AzureAD\JanNovak today", r"signed in as AzureAD\<user> today"),
            ("Service Tag: 7XK2L33", "Service Tag: <serial>"),
            ("UUID : 4C4C4544-0042-3510-8048-B7C04F4B3233", "UUID : <serial>"),
            ("MachineGuid : 1b2c3d4e-1111-2222-3333-444455556666", "MachineGuid : <serial>"),
            ("IMEI: 356938035643809", "IMEI: <serial>"),
            ("Sériové číslo: PF2ABCDE", "Sériové číslo: <serial>"),
            ("Výrobní číslo : PF2ABCDE", "Výrobní číslo : <serial>"),
            ("Kľúčový obsah          : tajneheslo123", "Kľúčový obsah          : <key>"),
            ("Obsah klíče : tajneheslo123", "Obsah klíče : <key>"),
            ("Connection-specific DNS Suffix  . : contoso.local", "Connection-specific DNS Suffix  . : <domain>"),
            ("Primary Dns Suffix  . . . . . . . : corp.contoso.com", "Primary Dns Suffix  . . . . . . . : <domain>"),
            (
                "Prípona DNS pre konkrétne pripojenie . . : contoso.local",
                "Prípona DNS pre konkrétne pripojenie . . : <domain>",
            ),
            ("Primárna prípona DNS . . . : contoso.local", "Primárna prípona DNS . . . : <domain>"),
            ("Přípona DNS podle připojení . . . : contoso.local", "Přípona DNS podle připojení . . . : <domain>"),
            ("Seznam přípon pro hledání DNS . : contoso.local", "Seznam přípon pro hledání DNS . : <domain>"),
        ];
        pairs(&cases);
        same(&cases.map(|(_, expected)| expected));
    }

    #[test]
    fn review_s7_does_not_over_redact() {
        same(&[
            r"Get-ChildItem \\?\C:\Windows and \\.\pipe\x and \\localhost\c$ and \\wsl.localhost\Ubuntu",
            r#"{"p": "C:\\Windows\\System32"}"#,
            r"NT AUTHORITY\SYSTEM  BUILTIN\Administrators  NT SERVICE\TrustedInstaller  Window Manager\DWM-1",
            r"Owner : BUILTIN\Administrators",
            r"Owner : NT AUTHORITY\SYSTEM",
            r"User : PC\Administrator",
            r"Name : HKLM\Software",
            r"HKLM\SOFTWARE\Microsoft HKCU\Software C:\Windows\System32 Microsoft\Windows",
            r"copied Microsoft\Windows to backup",
            "S-1-5-18 S-1-5-32-544 S-1-12-1",
            "FileVersion : 6.3.9600.1 file_1.2.3.4.5 KB_10.0.19041.1",
            "Serial port COM1 ready",
        ]);
    }

    #[test]
    fn the_surname_of_a_full_profile_name_is_masked_on_its_own() {
        let out =
            redact_text("Novak signed in; Jan said hi; Novakova; Test-Path ok", &[], &["Jan Novak", "John Test"], &[]);
        assert_eq!(out, "<user> signed in; Jan said hi; Novakova; Test-Path ok");
    }

    #[test]
    fn a_labelled_domain_account_is_masked_elsewhere_too() {
        assert_eq!(
            rt("Owner : CONTOSO\\jnovak\nlast logon by jnovak"),
            "Owner : CONTOSO\\<user>\nlast logon by <user>"
        );
    }

    #[test]
    fn redaction_leftovers() {
        pairs(&[
            ("RegisteredOwner : Jan Novak\nOwner of Jan Novak's PC", "RegisteredOwner : <user>\nOwner of <user>'s PC"),
            ("Registered Owner:          Jan Novak", "Registered Owner:          <user>"),
            (
                "RegisteredOwner : Utilisateur Windows\nOS Name: Microsoft Windows 11 Pro\nC:\\Windows\\System32",
                "RegisteredOwner : <user>\nOS Name: Microsoft Windows 11 Pro\nC:\\Windows\\System32",
            ),
            (
                "RegisteredOwner : Windows User\nWindows Update by Windows User",
                "RegisteredOwner : <user>\nWindows Update by <user>",
            ),
            ("RegisteredOwner : Jane Doe\nsigned Jane Doe", "RegisteredOwner : <user>\nsigned <user>"),
            ("RegisteredOwner : Jan Novakova\nfile of Novakova", "RegisteredOwner : <user>\nfile of <user>"),
            (
                r"PNPDeviceID : USBSTOR\DISK&VEN_SANDISK&PROD_ULTRA&REV_1.00\4C530001231122115142&0",
                r"PNPDeviceID : USBSTOR\DISK&VEN_SANDISK&PROD_ULTRA&REV_1.00\<serial>&0",
            ),
            (
                r#""DeviceID": "USB\\VID_0781&PID_5581\\4C530001231122115142""#,
                r#""DeviceID": "USB\\VID_0781&PID_5581\\<serial>""#,
            ),
            (r"DeviceID : \\.\PHYSICALDRIVE0", r"DeviceID : \\.\PHYSICALDRIVE0"),
            (r"DeviceID : PCI\VEN_8086&DEV_A0E8\3&11583659&0&A8", r"DeviceID : PCI\VEN_8086&DEV_A0E8\3&11583659&0&A8"),
            ("ICCID: 8942101234567890123", "ICCID: <serial>"),
            ("Obsah kľúča : tajne heslo", "Obsah kľúča : <key>"),
            ("Name : Microsoft\\Edge Update\nEdge Update ok", "Name : Microsoft\\Edge Update\nEdge Update ok"),
            ("Name : CONTOSO\\jnovak", "Name : CONTOSO\\<user>"),
        ]);
    }

    #[test]
    fn python_regex_details_are_kept() {
        // `$` also matches before one trailing newline; \w is Python's.
        assert!(found(&VERSION_LABEL, "Version:\n"));
        assert!(!found(&VERSION_LABEL, "Version:\n\n"));
        assert!(found(&WORD_AT, "\u{b2}") && !found(&WORD_AT, "\u{301}"));
        assert_eq!(parse_ipv4("01.2.3.4"), None);
        assert!(parse_ipv6("1:2:3:4:5:6:7:8").is_some() && parse_ipv6("1:2:3::4:5:6:7:8").is_none());
        assert!(keep_ipv6("0::1") && keep_ipv6("ff02::1%3") && !keep_ipv6("fe80::1"));
    }
}
