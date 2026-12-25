//! What a run of one action would hand to `powershell.exe`
//! (`executor.build_execution_plan`, `action_service.prepare_plan`,
//! `check_plan`, the item listing and the plain undo step). Pure string
//! building: nothing here runs, reads or writes anything ([`crate::exec`] runs).
//!
//! Security: every value that is not catalog text (paths, the profile
//! folder, item ids) reaches the script through [`ps_str`] or is validated
//! first (SID, item ids); the target user's SID goes in only when it is a
//! well-formed SID.

use crate::model::{ActionDef, Provenance, RiskLevel};
use crate::ops::{ps_str, STATE_VARIABLE};
use crate::ps_helpers::helpers_for;
use crate::resources::ps_text;
use serde::Serialize;

/// `paths.powershell_argv()` after the executable.
pub const POWERSHELL_FLAGS: [&str; 4] = ["-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass"];
/// How plans show it; [`crate::exec::powershell_executable`] resolves it from
/// GetSystemDirectoryW at run time, never from %PATH% or %WINDIR%.
pub const POWERSHELL_EXE: &str = r"<System32>\WindowsPowerShell\v1.0\powershell.exe";
/// Fail closed well below CreateProcess's 32,767-character command line
/// (the executable path and the flags share it). Python has no such guard;
/// the longest real plan today is about 18,500 characters.
pub const MAX_SCRIPT_UTF16: usize = 30_000;
pub const ITEMS_VARIABLE: &str = "$__pfItems";
const ITEMS_FILE_VARIABLE: &str = "$__pfItemsFile";
const UTF8_OUTPUT: &str = "[Console]::OutputEncoding=[Text.Encoding]::UTF8; ";
pub const SCANNERS_LIB_VARIABLE: &str = "__pfScannersLib";
/// `action_service.SCANNERS_LIB_REL`.
pub const SCANNERS_LIB_REL: &str = "Modules/m24_scanners/scanners.ps1";
const MAX_ITEMS: usize = 500;

#[derive(Debug, Clone, Default, PartialEq, Serialize)]
pub struct ExecutionPlan {
    /// "run" or "dry_run" (a DRY-RUN without a preview runs nothing).
    pub mode: &'static str,
    pub display_command: String,
    /// powershell.exe arguments after the executable: flags, "-Command", script.
    /// Set by this crate only, like `provenance`: another one can neither put its
    /// own text into a verified plan nor mark its own plan as verified.
    pub(crate) args: Option<Vec<String>>,
    /// The same prelude with the cleanup_command, run after a kill.
    pub(crate) cleanup_args: Option<Vec<String>>,
    /// What the caller writes before the run ([`items_file_text`]): the ids
    /// whose SHA-256 is in the script.
    #[serde(skip)]
    pub items: Option<ItemsFile>,
    /// The action's risk when this plan applies it ([`prepare_plan`], not a
    /// DRY-RUN); None for read-only plans (check, items, preview) and raw
    /// scripts. [`crate::exec::run`] refuses a plan above SAFE unless
    /// [`ExecutionPlan::accept_risk`] covers it (review M3).
    #[serde(skip)]
    pub(crate) risk: Option<RiskLevel>,
    /// See [`ExecutionPlan::accept_risk`].
    #[serde(skip)]
    pub accepted_risk: Option<RiskLevel>,
    /// The action's; an elevated [`crate::exec::run`] refuses an unverified plan.
    #[serde(skip)]
    pub(crate) provenance: Provenance,
}

impl ExecutionPlan {
    /// The arguments after the executable; None = nothing would run.
    pub fn args(&self) -> Option<&[String]> {
        self.args.as_deref()
    }

    /// The action's risk when this plan applies it; None when it only reads.
    pub fn risk(&self) -> Option<RiskLevel> {
        self.risk
    }

    pub fn cleanup_args(&self) -> Option<&[String]> {
        self.cleanup_args.as_deref()
    }

    /// An unverified plan with any arguments, for this crate's executor tests.
    #[cfg(feature = "elevated-tests")]
    pub fn stub(display: &str, args: Vec<String>, cleanup_args: Option<Vec<String>>) -> ExecutionPlan {
        ExecutionPlan {
            mode: "run",
            display_command: display.into(),
            args: Some(args),
            cleanup_args,
            ..Default::default()
        }
    }

    /// The same plan as if an action of this risk made it, for this crate's executor tests.
    #[cfg(feature = "elevated-tests")]
    pub fn stub_risk(self, risk: RiskLevel) -> ExecutionPlan {
        ExecutionPlan { risk: Some(risk), ..self }
    }

    /// The risk the person accepted for this run (the review dialog, or
    /// `--accept-risk`). Call it only with an answer the caller also writes
    /// to the audit log - never with the action's own risk by default.
    pub fn accept_risk(self, up_to: RiskLevel) -> ExecutionPlan {
        ExecutionPlan { accepted_risk: Some(up_to), ..self }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum PlanError {
    /// The script would not fit the command line.
    TooLong(usize),
    /// An item id that may not reach PowerShell (`items.check_ids`).
    BadItems(String),
}

impl std::fmt::Display for PlanError {
    fn fmt(&self, f: &mut std::fmt::Formatter) -> std::fmt::Result {
        match self {
            PlanError::TooLong(n) => write!(f, "the script is {n} UTF-16 units long (at most {MAX_SCRIPT_UTF16})"),
            PlanError::BadItems(e) => f.write_str(e),
        }
    }
}

/// `target_user.is_valid_sid`: `S-1-<n>(-<n>)+`, ASCII digits only.
pub fn is_valid_sid(sid: &str) -> bool {
    let Some(rest) = sid.strip_prefix("S-1-") else {
        return false;
    };
    let parts: Vec<&str> = rest.split('-').collect();
    parts.len() >= 2 && parts.iter().all(|p| !p.is_empty() && p.bytes().all(|b| b.is_ascii_digit()))
}

/// The signed-in user whose profile and hive the action targets (research G25).
#[derive(Debug, Clone, Default)]
pub struct TargetUser {
    pub sid: String,
    /// ProfileList\<sid>\ProfileImagePath, "" when unknown.
    pub profile: String,
    pub admin_protection: bool,
}

impl TargetUser {
    /// `TargetUser.prelude()`: "" when the SID is not a valid one.
    pub fn prelude(&self) -> String {
        if !is_valid_sid(&self.sid) {
            return String::new();
        }
        let sid = &self.sid;
        let mut prelude = format!("$__pfUserHive = 'Registry::HKEY_USERS\\{sid}'; $__pfUserSid = '{sid}'; ");
        if !self.profile.is_empty() {
            prelude += &format!("$__pfUserProfile = {}; ", ps_str(&self.profile));
        }
        if self.admin_protection {
            prelude += "$__pfUserAdminProt = $true; ";
        }
        prelude
    }
}

/// `backup_acl.references_backup_dir`.
pub fn references_backup_dir(text: &str) -> bool {
    let low = text.to_lowercase();
    low.contains("programdata") && low.contains("portablefix")
}

/// What `items.write_items_file` writes: UTF-8 without BOM, one id per line.
pub fn items_file_text(ids: &[String]) -> String {
    ids.iter().map(|id| format!("{id}\n")).collect()
}

/// `items.prelude`: the selected ids (research G05) are read from a file at run
/// time, never pasted into the command. The SHA-256 is that of `ids`, never of
/// the file, which is read once: the bytes that are checked are the bytes that
/// are used. Any failure ends the run before the command.
fn items_prelude(items: &ItemsFile) -> String {
    let sha256 = crate::integrity::sha256_hex(items_file_text(&items.ids).as_bytes());
    format!(
        "{ITEMS_FILE_VARIABLE} = {}; \
         try {{ $__pfItemsRaw = [IO.File]::ReadAllBytes({ITEMS_FILE_VARIABLE}); \
         if (([BitConverter]::ToString((New-Object Security.Cryptography.SHA256CryptoServiceProvider)\
         .ComputeHash($__pfItemsRaw)) -replace '-') -ne '{sha256}') {{ throw 'it was changed after it was written' }} }} \
         catch {{ Write-Output ('[PortableFix] The list of chosen items ' + {ITEMS_FILE_VARIABLE} + \
         ' cannot be used, the action was not run: ' + $_.Exception.Message); exit 1 }}; \
         {ITEMS_VARIABLE} = [string[]]@([Text.Encoding]::UTF8.GetString($__pfItemsRaw) -split '\\n' | Where-Object {{ $_ }}); ",
        ps_str(&items.path)
    )
}

/// The items file: its path and the ids it holds.
#[derive(Debug, Clone, PartialEq)]
pub struct ItemsFile {
    pub path: String,
    pub ids: Vec<String>,
}

#[derive(Debug, Clone, Default)]
pub struct PlanInputs<'a> {
    pub temp_protect: Option<&'a str>,
    pub ops_state: Option<&'a str>,
    pub target_user: Option<&'a TargetUser>,
    pub items: Option<&'a ItemsFile>,
    pub variables: Vec<(String, String)>,
    pub harden_backups: bool,
    pub cleanup_command: Option<&'a str>,
}

fn utf16_len(s: &str) -> usize {
    s.encode_utf16().count()
}

fn command_args(script: String) -> Result<Vec<String>, PlanError> {
    if utf16_len(&script) > MAX_SCRIPT_UTF16 {
        return Err(PlanError::TooLong(utf16_len(&script)));
    }
    let mut args: Vec<String> = POWERSHELL_FLAGS.iter().map(|s| s.to_string()).collect();
    args.push("-Command".into());
    args.push(script);
    Ok(args)
}

/// `executor.build_execution_plan`.
pub fn build_execution_plan(command: &str, dry_run: bool, inputs: &PlanInputs) -> Result<ExecutionPlan, PlanError> {
    if dry_run {
        let mut display = command.to_owned();
        if let Some(items) = inputs.items {
            let ids = if items.ids.is_empty() { "-".to_owned() } else { items.ids.join(", ") };
            display += &format!("  # {ITEMS_VARIABLE} = {ids}");
        }
        let items = inputs.items.cloned();
        return Ok(ExecutionPlan { mode: "dry_run", display_command: display, items, ..Default::default() });
    }
    // First, so that what the prefix itself prints (a path in a refusal) is UTF-8 too.
    let mut prefix = UTF8_OUTPUT.to_owned();
    if inputs.harden_backups && references_backup_dir(command) {
        // Lock %ProgramData%\PortableFix to SYSTEM/Administrators first, fail closed.
        // It starts with the same line.
        prefix = ps_text().harden_ps.clone();
    }
    if let Some(items) = inputs.items {
        prefix += &items_prelude(items);
    }
    if let Some(user) = inputs.target_user {
        prefix += &user.prelude();
    }
    if let Some(path) = inputs.temp_protect {
        prefix += &format!("$__pfProtect = {}; ", ps_str(path));
    }
    if let Some(path) = inputs.ops_state {
        prefix += &format!("{STATE_VARIABLE} = {}; ", ps_str(path));
    }
    for (name, value) in &inputs.variables {
        prefix += &format!("${name} = {}; ", ps_str(value));
    }
    prefix += &helpers_for(&format!("{command}\n{}", inputs.cleanup_command.unwrap_or("")));
    let cleanup_args = match inputs.cleanup_command.filter(|c| !c.is_empty()) {
        Some(cleanup) => Some(command_args(format!("{prefix}{cleanup}"))?),
        None => None,
    };
    Ok(ExecutionPlan {
        mode: "run",
        display_command: command.to_owned(),
        args: Some(command_args(format!("{prefix}{command}"))?),
        cleanup_args,
        items: inputs.items.cloned(),
        ..Default::default()
    })
}

/// `pathlib` join for a Windows path given as text.
pub fn win_join(base: &str, parts: &[&str]) -> String {
    let mut out = base.replace('/', "\\");
    while out.len() > 3 && out.ends_with('\\') {
        out.pop();
    }
    for part in parts {
        for piece in part.split(['/', '\\']).filter(|p| !p.is_empty()) {
            if !out.ends_with('\\') {
                out.push('\\');
            }
            out.push_str(piece);
        }
    }
    out
}

/// `_SAFE_FILE_CHARS.sub("_", action_id) or "action"`.
fn file_stem(action_id: &str) -> String {
    let stem: String =
        action_id.chars().map(|c| if c.is_ascii_alphanumeric() || "_.-".contains(c) { c } else { '_' }).collect();
    if stem.is_empty() {
        "action".into()
    } else {
        stem
    }
}

/// `items.ITEM_ID_RE`: 1-200 characters of `[A-Za-z0-9 _.:{}()#@+\-\\]`, no space at either end.
pub fn is_item_id(id: &str) -> bool {
    let edge = |c: char| c.is_ascii_alphanumeric() || "_.:{}()#@+-\\".contains(c);
    let chars: Vec<char> = id.chars().collect();
    let n = chars.len();
    (1..=200).contains(&n) && edge(chars[0]) && edge(chars[n - 1]) && chars.iter().all(|&c| c == ' ' || edge(c))
}

/// `items.check_ids`: valid, de-duplicated, at most 500.
pub fn check_ids(ids: &[String]) -> Result<Vec<String>, PlanError> {
    let mut result: Vec<String> = Vec::new();
    for id in ids {
        if !is_item_id(id) {
            return Err(PlanError::BadItems(format!("invalid item id {id:?}")));
        }
        if !result.contains(id) {
            result.push(id.clone());
        }
    }
    if result.len() > MAX_ITEMS {
        return Err(PlanError::BadItems(format!("at most {MAX_ITEMS} items per action")));
    }
    Ok(result)
}

/// `items.items_file_path` (first candidate): Backups/<run_id>/items/<id>.txt.
pub fn items_file_path(state_dir: &str, run_id: &str, action_id: &str) -> String {
    win_join(state_dir, &["Backups", run_id, "items", &format!("{}.txt", file_stem(action_id))])
}

/// `ops.state_file_path` (first candidate): Backups/<run_id>/state/<id>.json.
pub fn ops_state_path(state_dir: &str, run_id: &str, action_id: &str) -> String {
    win_join(state_dir, &["Backups", run_id, "state", &format!("{}.json", file_stem(action_id))])
}

/// `items.parse_items`, ids only: one JSON object per line, other lines
/// ignored, invalid or repeated ids dropped, at most 500.
pub fn parse_item_ids(lines: &[String]) -> Vec<String> {
    let mut found: Vec<String> = Vec::new();
    for line in lines {
        let line = crate::pystr::strip(line);
        if !line.starts_with('{') {
            continue;
        }
        let Ok(raw) = crate::pyjson::loads(line) else { continue };
        let Some(id) = raw.get("id").and_then(crate::value::Value::as_str) else { continue };
        if !is_item_id(id) || found.iter().any(|f| f == id) {
            continue;
        }
        found.push(id.to_owned());
        if found.len() >= MAX_ITEMS {
            break;
        }
    }
    found
}

/// Where a run keeps its files (`action_service.prepare_plan`'s arguments).
#[derive(Debug, Clone)]
pub struct RunContext<'a> {
    pub app_dir: &'a str,
    pub state_dir: &'a str,
    pub run_id: &'a str,
    pub target_user: Option<&'a TargetUser>,
    pub temp_protect: Option<&'a str>,
    pub item_ids: &'a [String],
    /// The verified copy of scanners.ps1 ([`crate::integrity::verified_scanners_copy`]);
    /// None = the app folder's file.
    pub scanners_lib: Option<&'a str>,
}

/// `action_service.scanner_variables`: the app folder's scanners.ps1, or
/// the verified copy when the caller made one (S6 G4).
pub fn scanner_variables(action: &ActionDef, ctx: &RunContext) -> Vec<(String, String)> {
    let marker = format!("${SCANNERS_LIB_VARIABLE}");
    let preview = action.preview_command.as_deref().unwrap_or("");
    if !action.command.contains(&marker) && !preview.contains(&marker) {
        return Vec::new();
    }
    vec![
        (
            SCANNERS_LIB_VARIABLE.into(),
            ctx.scanners_lib.map_or_else(|| win_join(ctx.app_dir, &[SCANNERS_LIB_REL]), str::to_owned),
        ),
        ("__pfScannerCache".into(), win_join(ctx.state_dir, &["ScannerCache"])),
        ("__pfJobDir".into(), win_join(ctx.state_dir, &["Backups", ctx.run_id, "scanners", &action.id])),
    ]
}

/// `action_service.prepare_plan`. The items file and the ops state file
/// get their first candidate name: a run id is fresh per run, so the "-2"
/// suffix Python adds next to an existing file never applies (the caller
/// writes [`ExecutionPlan::items`]).
pub fn prepare_plan(action: &ActionDef, dry_run: bool, ctx: &RunContext) -> Result<ExecutionPlan, PlanError> {
    let variables = scanner_variables(action, ctx);
    // S6 G4: scanners.ps1 of a signed catalog runs elevated only as the verified copy.
    let reread = !variables.is_empty() && ctx.scanners_lib.is_none() && action.provenance.is_signed();
    let provenance = if reread { Provenance::default() } else { action.provenance };
    let items = match &action.items_command {
        Some(_) => Some(ItemsFile {
            path: items_file_path(ctx.state_dir, ctx.run_id, &action.id),
            ids: check_ids(ctx.item_ids)?,
        }),
        None => None,
    };
    let base = PlanInputs {
        temp_protect: ctx.temp_protect,
        target_user: ctx.target_user,
        items: items.as_ref(),
        variables,
        ..Default::default()
    };
    if let (true, Some(preview)) = (dry_run, &action.preview_command) {
        return Ok(ExecutionPlan { provenance, ..build_execution_plan(preview, false, &base)? });
    }
    let ops_state = (!action.ops.is_empty() && !dry_run).then(|| ops_state_path(ctx.state_dir, ctx.run_id, &action.id));
    let inputs = PlanInputs {
        ops_state: ops_state.as_deref(),
        harden_backups: true,
        cleanup_command: action.cleanup_command.as_deref(),
        ..base
    };
    let plan = build_execution_plan(&action.command, dry_run, &inputs)?;
    Ok(ExecutionPlan { risk: (!dry_run).then_some(action.risk), provenance, ..plan })
}

type ReadOnlyPlan = Option<Result<ExecutionPlan, PlanError>>;

fn read_only_plan(action: &ActionDef, script: Option<&String>, target_user: Option<&TargetUser>) -> ReadOnlyPlan {
    let inputs = PlanInputs { target_user, ..Default::default() };
    let plan = build_execution_plan(script?, false, &inputs);
    Some(plan.map(|plan| ExecutionPlan { provenance: action.provenance, ..plan }))
}

/// `action_service.check_plan`: the read-only "already applied?" check
/// (G09); None when the action has none.
pub fn check_plan(action: &ActionDef, target_user: Option<&TargetUser>) -> ReadOnlyPlan {
    read_only_plan(action, action.check_command.as_ref(), target_user)
}

/// The read-only item listing (G05); None when the action has no items.
pub fn items_plan(action: &ActionDef, target_user: Option<&TargetUser>) -> ReadOnlyPlan {
    read_only_plan(action, action.items_command.as_ref(), target_user)
}

/// The undo.ps1 step of a plain `undo_command` after a successful run
/// (`action_service.undo_outcome`; per-item and `ops:` undo: [`crate::undo`]).
pub fn undo_step(undo_command: &str, target_user: Option<&TargetUser>) -> String {
    let mut step = String::new();
    if undo_command.contains("$__pfUser") {
        // undo.ps1 may run later as someone else: restore the same profile.
        // Always clear what an earlier step left in undo.ps1's one scope (M22).
        step += "Remove-Variable __pfUserHive,__pfUserSid,__pfUserProfile,__pfUserAdminProt -EA SilentlyContinue; ";
        step += &target_user.map(TargetUser::prelude).unwrap_or_default();
    }
    step + &helpers_for(undo_command) + undo_command
}

#[cfg(test)]
mod tests {
    use super::*;

    fn user() -> TargetUser {
        TargetUser {
            sid: "S-1-5-21-1-2-3-1001".into(),
            profile: "C:\\Users\\D\u{2019}Arcy".into(),
            admin_protection: true,
        }
    }

    #[test]
    fn sid_is_validated_before_it_reaches_the_prelude() {
        for bad in ["", "S-1-5", "S-1-5-", "S-1-5-21-x", "S-1-5-21'; calc; '", "S-1-5-21-1\n", "s-1-5-21-1", "S-1-5-٣"]
        {
            assert!(!is_valid_sid(bad), "{bad:?}");
            assert_eq!(TargetUser { sid: bad.into(), ..user() }.prelude(), "");
        }
        assert!(is_valid_sid("S-1-5-18"));
    }

    #[test]
    fn only_a_real_run_carries_the_actions_risk() {
        let yaml = "module_id: m\ncategory: REPAIR\nactions:\n  - id: a\n    label_sk: A\n    label_en: A\n    \
                    risk: MODERATE\n    command: 'Write-Output 1'\n    preview_command: 'Write-Output p'\n    \
                    check_command: 'Write-Output APPLIED'\n";
        let mut action = crate::catalog::load_module("m.yaml", yaml).unwrap().actions.remove(0);
        let ctx = RunContext {
            app_dir: "C:\\A",
            state_dir: "C:\\S",
            run_id: "r",
            target_user: None,
            temp_protect: None,
            item_ids: &[],
            scanners_lib: None,
        };
        assert_eq!(prepare_plan(&action, false, &ctx).unwrap().risk, Some(RiskLevel::Moderate));
        assert_eq!(prepare_plan(&action, true, &ctx).unwrap().risk, None, "the preview only reads");
        assert_eq!(check_plan(&action, None).unwrap().unwrap().risk, None);
        assert!(items_plan(&action, None).is_none());

        // Every plan of an action carries where its text came from.
        action.provenance = Provenance::SIGNED;
        for plan in [prepare_plan(&action, false, &ctx), prepare_plan(&action, true, &ctx)] {
            assert!(plan.unwrap().provenance.is_signed());
        }
        assert!(check_plan(&action, None).unwrap().unwrap().provenance.is_signed());
        // ... except one that would read scanners.ps1 from the app folder again (S6 G4).
        action.command = format!(". ${SCANNERS_LIB_VARIABLE}");
        assert!(!prepare_plan(&action, false, &ctx).unwrap().provenance.may_run_elevated());
        let copied = RunContext { scanners_lib: Some("C:\\Windows\\Temp\\x.ps1"), ..ctx };
        assert!(prepare_plan(&action, false, &copied).unwrap().provenance.is_signed());
    }

    #[test]
    fn prelude_quotes_the_profile() {
        let p = user().prelude();
        assert!(p.starts_with(
            "$__pfUserHive = 'Registry::HKEY_USERS\\S-1-5-21-1-2-3-1001'; $__pfUserSid = 'S-1-5-21-1-2-3-1001'; "
        ));
        assert!(p.contains("$__pfUserProfile = ([Text.Encoding]::UTF8.GetString("));
        assert!(p.ends_with("$__pfUserAdminProt = $true; "));
    }

    #[test]
    fn command_assembly_order_and_hardening() {
        let tu = user();
        let items = ItemsFile { path: "C:\\S\\i.txt".into(), ids: vec!["a".into()] };
        let inputs = PlanInputs {
            temp_protect: Some("C:\\T\\x'y"),
            ops_state: Some("C:\\S\\s.json"),
            target_user: Some(&tu),
            items: Some(&items),
            variables: vec![("v".into(), "C:\\V".into())],
            harden_backups: true,
            cleanup_command: Some("Remove-PfSafe $x"),
        };
        let plan = build_execution_plan("dir $env:ProgramData\\PortableFix", false, &inputs).unwrap();
        let args = plan.args.unwrap();
        assert_eq!(&args[..5], ["-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command"]);
        let script = &args[5];
        let order = [
            "[Console]::OutputEncoding=[Text.Encoding]::UTF8; $__pfDir",
            "$__pfItemsFile = 'C:\\S\\i.txt'; try { ",
            // SHA-256 of "a\n".
            "-ne '87428fc522803d31065e7bce3cf03fe475096631e5e07bbd7a0fde60c4cf25c7') { throw ",
            "exit 1 }; $__pfItems = [string[]]@(",
            "$__pfUserHive",
            "$__pfProtect = 'C:\\T\\x''y'; ",
            "$__pfOpsState = 'C:\\S\\s.json'; ",
            "$v = 'C:\\V'; ",
            "function Remove-PfSafe",
            "; dir $env:ProgramData",
        ];
        let positions: Vec<usize> = order.iter().map(|s| script.find(s).unwrap_or_else(|| panic!("{s}"))).collect();
        assert!(positions.windows(2).all(|w| w[0] < w[1]), "{positions:?}");
        assert!(plan.cleanup_args.unwrap()[5].ends_with("; Remove-PfSafe $x"));
        assert!(script.starts_with(UTF8_OUTPUT) && script.matches(UTF8_OUTPUT).count() == 1);
        assert_eq!(plan.items.as_ref().unwrap().ids, ["a"]);
        // Read-only callers never get the ACL step.
        let ro = build_execution_plan("dir $env:ProgramData\\PortableFix", false, &PlanInputs::default()).unwrap();
        assert!(!ro.args.unwrap()[5].contains("$__pfDir"));
    }

    #[test]
    fn dry_run_runs_nothing() {
        let items = ItemsFile { path: "x".into(), ids: vec![] };
        let plan =
            build_execution_plan("Remove-Item x", true, &PlanInputs { items: Some(&items), ..Default::default() })
                .unwrap();
        assert_eq!(plan.mode, "dry_run");
        assert!(plan.args.is_none() && plan.cleanup_args.is_none());
        assert_eq!(plan.display_command, "Remove-Item x  # $__pfItems = -");
    }

    #[test]
    fn oversized_scripts_are_refused() {
        let long = "x".repeat(MAX_SCRIPT_UTF16);
        assert!(matches!(build_execution_plan(&long, false, &PlanInputs::default()), Err(PlanError::TooLong(_))));
    }

    #[test]
    fn item_ids_are_checked() {
        assert!(check_ids(&["a b".into(), "{G}".into(), "C:\\x".into()]).is_ok());
        for bad in [" a", "a ", "", "a'b", "a$b", "a\nb", "a;b", "a`b"] {
            assert!(check_ids(&[bad.into()]).is_err(), "{bad:?}");
        }
        assert_eq!(check_ids(&["a".into(), "a".into()]).unwrap(), ["a"]);
        assert!(check_ids(&(0..501).map(|i| i.to_string()).collect::<Vec<_>>()).is_err());
    }

    #[test]
    fn windows_join() {
        assert_eq!(win_join("C:\\PF\\", &["Backups", "R1", "x.txt"]), "C:\\PF\\Backups\\R1\\x.txt");
        assert_eq!(win_join("C:\\", &["a/b"]), "C:\\a\\b");
    }
}
