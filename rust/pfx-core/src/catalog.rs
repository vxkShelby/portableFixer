//! Loading `Modules/*/actions.yaml` (`portablefix/module_engine.py`).
//!
//! Stricter than Python on purpose (rust/README.md, "Deviations"): an
//! unknown key, a non-text description or a non-bool
//! `exclude_from_select_all` is an error instead of being ignored, so a
//! catalog change the Rust side does not understand fails CI instead of
//! drifting silently.

use crate::integrity::{self, Hashes, ALL_MODULES};
use crate::model::{ActionDef, ModuleDef, RiskLevel, CATEGORIES};
use crate::ops;
use crate::value::{parse_yaml, Value};
use std::collections::{HashMap, HashSet};
use std::path::{Path, PathBuf};

const ACTION_KEYS: [&str; 25] = [
    "id",
    "label_sk",
    "label_en",
    "risk",
    "command",
    "ops",
    "ops_message",
    "description_sk",
    "description_en",
    "preview_command",
    "undo_command",
    "inactivity_timeout_sec",
    "hard_cap_sec",
    "exclude_from_select_all",
    "changes_system",
    "stresses_disk",
    "needs_internet",
    "bitlocker_sensitive",
    "restarts_pc",
    "restart_before_next",
    "items_command",
    "check_command",
    "cleanup_command",
    // Retired (research G02): rejected below with their own message.
    "problem_keywords",
    "recommended_action_ids",
];
const MODULE_KEYS: [&str; 3] = ["module_id", "category", "actions"];
pub const USER_MODULES_DIR: &str = "UserModules";

type R<T> = Result<T, String>;

struct Ctx<'a> {
    path: &'a str,
    action_id: &'a str,
    raw: &'a Value,
}

impl Ctx<'_> {
    fn err(&self, what: &str) -> String {
        format!("{}: action '{}' {what}", self.path, self.action_id)
    }

    fn positive_int(&self, key: &str) -> R<Option<u64>> {
        match self.raw.get_some(key) {
            None => Ok(None),
            // A bool is not a timeout; 0 would kill the action at the first tick (K14).
            Some(v) => match v.as_int().and_then(|i| u64::try_from(i).ok()).filter(|&i| i > 0) {
                Some(i) => Ok(Some(i)),
                None => Err(self.err(&format!("has invalid {key} {}", v.describe()))),
            },
        }
    }

    fn opt_bool(&self, key: &str) -> R<Option<bool>> {
        match self.raw.get_some(key) {
            None => Ok(None),
            Some(Value::Bool(b)) => Ok(Some(*b)),
            Some(v) => Err(self.err(&format!("has invalid {key} {} (expected true or false)", v.describe()))),
        }
    }

    fn command(&self, key: &str) -> R<Option<String>> {
        match self.raw.get_some(key) {
            None => Ok(None),
            Some(Value::Str(s)) if !crate::pystr::strip(s).is_empty() => Ok(Some(s.clone())),
            Some(_) => Err(self.err(&format!("has an empty or non-text {key}"))),
        }
    }

    fn text(&self, key: &str) -> R<String> {
        match self.raw.get(key) {
            None => Ok(String::new()),
            Some(Value::Str(s)) => Ok(s.clone()),
            Some(v) => Err(self.err(&format!("has a non-text {key} {}", v.describe()))),
        }
    }
}

struct Commands {
    command: String,
    preview: Option<String>,
    undo: Option<String>,
    ops: Vec<ops::Op>,
}

/// Either the hand-written command, or everything generated from `ops:`.
fn command_or_ops(c: &Ctx, risk: RiskLevel, changes_system: Option<bool>) -> R<Commands> {
    let has_command = c.raw.get("command").is_some();
    let has_ops = c.raw.get("ops").is_some();
    if has_command == has_ops {
        return Err(c.err("must have either 'command' or 'ops' (exactly one)"));
    }
    if has_command {
        if c.raw.get("ops_message").is_some() {
            return Err(c.err("has ops_message but no ops"));
        }
        let command = match c.raw.get("command") {
            Some(Value::Str(s)) if !crate::pystr::strip(s).is_empty() => s.clone(),
            _ => return Err(c.err("has an empty command")),
        };
        return Ok(Commands {
            command,
            preview: c.command("preview_command")?,
            undo: c.command("undo_command")?,
            ops: vec![],
        });
    }
    for generated in ["preview_command", "undo_command"] {
        if c.raw.get(generated).is_some() {
            return Err(c.err(&format!("has ops, so its {generated} is generated - remove it")));
        }
    }
    if risk == RiskLevel::Safe || changes_system == Some(false) {
        return Err(c.err("has ops, which change the system - it cannot be SAFE or set changes_system: false"));
    }
    let op_list = ops::parse_ops(c.raw.get("ops").unwrap_or(&Value::Null)).map_err(|e| c.err(&format!(": {e}")))?;
    let message = ops::check_message(c.raw.get("ops_message")).map_err(|e| c.err(&format!(": {e}")))?;
    let (command, preview) = ops::build(c.action_id, &op_list, &message).map_err(|e| c.err(&format!(": {e}")))?;
    Ok(Commands { command, preview: Some(preview), undo: None, ops: op_list })
}

fn load_action(path: &str, raw: &Value) -> R<ActionDef> {
    let Value::Map(entries) = raw else {
        return Err(format!("{path}: action entry must be a mapping, got {}", raw.describe()));
    };
    let missing: Vec<&str> =
        ["id", "label_sk", "label_en", "risk"].into_iter().filter(|f| raw.get(f).is_none()).collect();
    if !missing.is_empty() {
        return Err(format!("{path}: action missing fields {missing:?}"));
    }
    let risk_raw = raw.get("risk").and_then(Value::as_str).unwrap_or("");
    let risk = RiskLevel::parse(risk_raw).ok_or_else(|| format!("{path}: unknown risk '{risk_raw}'"))?;
    let action_id = match raw.get("id") {
        Some(Value::Str(s)) if !s.is_empty() => s.as_str(),
        other => {
            let shown = other.map_or_else(String::new, Value::describe);
            return Err(format!("{path}: action id must be a non-empty string, got {shown}"));
        }
    };
    let c = Ctx { path, action_id, raw };
    for label in ["label_sk", "label_en"] {
        if !matches!(raw.get(label), Some(Value::Str(s)) if !crate::pystr::strip(s).is_empty()) {
            return Err(c.err(&format!("has an empty or non-text {label}")));
        }
    }
    for retired in ["problem_keywords", "recommended_action_ids"] {
        if raw.get(retired).is_some() {
            return Err(c.err(&format!(": {retired} was replaced by PFJSON findings (portablefix/pfjson.py)")));
        }
    }
    if let Some((k, _)) = entries.iter().find(|(k, _)| !matches!(k, Value::Str(s) if ACTION_KEYS.contains(&s.as_str())))
    {
        return Err(c.err(&format!("has unknown key {}", k.describe())));
    }
    let changes_system = c.opt_bool("changes_system")?;
    let items_command = c.command("items_command")?;
    if items_command.is_some() && raw.get("ops").is_some() {
        return Err(c.err("cannot have both items_command and ops"));
    }
    let cmds = command_or_ops(&c, risk, changes_system)?;
    let mut check_command = c.command("check_command")?;
    if !cmds.ops.is_empty() {
        if check_command.is_some() {
            return Err(c.err("has ops, so its check_command is generated - remove it"));
        }
        check_command = Some(ops::check_script(&cmds.ops));
    } else if check_command.is_some() && (risk == RiskLevel::Safe || items_command.is_some()) {
        return Err(c.err("cannot have a check_command (SAFE or per-item action)"));
    }
    if changes_system == Some(false) && risk == RiskLevel::Destructive {
        return Err(c.err("is DESTRUCTIVE and cannot set changes_system: false"));
    }
    let restarts_pc = c.opt_bool("restarts_pc")? == Some(true);
    let restart_before_next = c.opt_bool("restart_before_next")? == Some(true);
    if (restarts_pc || restart_before_next) && risk != RiskLevel::RequiresReboot {
        return Err(c.err("restarts the PC but its risk is not REQUIRES_REBOOT"));
    }
    let exclude_from_select_all = c.opt_bool("exclude_from_select_all")? == Some(true);
    let label = |k: &str| raw.get(k).and_then(Value::as_str).unwrap_or_default().to_owned();
    let has_undo = cmds.undo.is_some() || !cmds.ops.is_empty();
    Ok(ActionDef {
        id: action_id.to_owned(),
        label_sk: label("label_sk"),
        label_en: label("label_en"),
        risk,
        command: cmds.command,
        description_sk: c.text("description_sk")?,
        description_en: c.text("description_en")?,
        preview_command: cmds.preview,
        undo_command: cmds.undo,
        inactivity_timeout_sec: c.positive_int("inactivity_timeout_sec")?,
        hard_cap_sec: c.positive_int("hard_cap_sec")?,
        exclude_from_select_all,
        changes_system,
        stresses_disk: c.opt_bool("stresses_disk")? == Some(true),
        needs_internet: c.opt_bool("needs_internet")? == Some(true),
        bitlocker_sensitive: c.opt_bool("bitlocker_sensitive")? == Some(true),
        restarts_pc,
        restart_before_next,
        ops: cmds.ops,
        items_command,
        check_command,
        cleanup_command: c.command("cleanup_command")?,
        has_undo,
    })
}

/// `load_module`: one actions.yaml from its (already read, maybe verified) text.
pub fn load_module(path: &str, text: &str) -> R<ModuleDef> {
    let data = parse_yaml(text).map_err(|e| format!("{path}: {e}"))?;
    let data = if matches!(data, Value::Null) { Value::Map(vec![]) } else { data };
    let Value::Map(entries) = &data else {
        return Err(format!("{path}: top level must be a mapping"));
    };
    if let Some((k, _)) = entries.iter().find(|(k, _)| !matches!(k, Value::Str(s) if MODULE_KEYS.contains(&s.as_str())))
    {
        return Err(format!("{path}: unknown top-level key {}", k.describe()));
    }
    let module_id = match data.get("module_id") {
        Some(Value::Str(s)) if !s.is_empty() => s.clone(),
        _ => return Err(format!("{path}: missing module_id")),
    };
    let category = match data.get("category") {
        None => "DIAGNOSTICS".to_owned(),
        Some(Value::Str(s)) if CATEGORIES.contains(&s.as_str()) => s.clone(),
        Some(v) => return Err(format!("{path}: unknown category {}", v.describe())),
    };
    let actions = match data.get("actions") {
        None => vec![],
        Some(v) if !v.is_truthy() => vec![],
        Some(Value::Seq(items)) => items.iter().map(|raw| load_action(path, raw)).collect::<R<Vec<_>>>()?,
        Some(_) => return Err(format!("{path}: 'actions' must be a list")),
    };
    Ok(ModuleDef { module_id, category, custom: false, actions })
}

/// `sorted(dir.glob("*/actions.yaml"))`.
fn module_files(dir: &Path) -> Vec<PathBuf> {
    let mut files: Vec<PathBuf> = std::fs::read_dir(dir)
        .map(|rd| rd.filter_map(Result::ok).map(|e| e.path().join("actions.yaml")).filter(|p| p.is_file()).collect())
        .unwrap_or_default();
    files.sort();
    files
}

/// Which modules may load, and from which bytes (`load_all_modules`' keyword arguments).
#[derive(Debug, Default)]
pub struct LoadPolicy {
    /// Modules/ folder names not to load, or [`ALL_MODULES`].
    pub blocked: HashSet<String>,
    pub blocked_user: HashSet<String>,
    /// (base dir, signed manifest): S6 - each actions.yaml is read once and
    /// the bytes that match the manifest are the bytes parsed.
    pub verified: Option<(PathBuf, Hashes)>,
}

/// `load_all_modules`: (modules, one error line per module not loaded).
pub fn load_all_modules(
    modules_dir: &Path,
    user_modules_dir: Option<&Path>,
    policy: &LoadPolicy,
) -> (Vec<ModuleDef>, Vec<String>) {
    let mut modules = Vec::new();
    let mut errors = Vec::new();
    let mut seen_actions: HashMap<String, String> = HashMap::new();
    let mut seen_modules: HashMap<String, String> = HashMap::new();
    let mut paths: Vec<(PathBuf, bool)> = module_files(modules_dir).into_iter().map(|p| (p, false)).collect();
    if let Some(dir) = user_modules_dir {
        paths.extend(module_files(dir).into_iter().map(|p| (p, true)));
    }
    if policy.blocked.contains(ALL_MODULES) {
        errors.push(format!(
            "{}: no built-in module loaded - Data/SHA256SUMS is missing or not signed by the release key, or a \
             shared file (Vendor/, Modules/symptoms.yaml) changed",
            modules_dir.display()
        ));
        paths.retain(|(_, custom)| *custom);
    }
    for (path, custom) in paths {
        let shown = path.display().to_string();
        let folder =
            path.parent().and_then(Path::file_name).map(|n| n.to_string_lossy().into_owned()).unwrap_or_default();
        if custom && (policy.blocked_user.contains(ALL_MODULES) || policy.blocked_user.contains(&folder)) {
            errors.push(format!("{shown}: not loaded - UserModules/ is not in the signed Data/SHA256SUMS"));
            continue;
        }
        if !custom && policy.blocked.contains(&folder) {
            errors.push(format!("{shown}: not loaded - its files do not match the signed Data/SHA256SUMS"));
            continue;
        }
        let result = read_verified(&path, policy).and_then(|text| {
            let mut module = load_module(&shown, &text)?;
            module.custom = custom;
            if let Some(first) = seen_modules.get(&module.module_id) {
                return Err(format!("module_id '{}' already used by {first}", module.module_id));
            }
            let mut ids = HashSet::new();
            let mut dupes: Vec<&str> =
                module.actions.iter().filter(|a| !ids.insert(&a.id)).map(|a| a.id.as_str()).collect();
            dupes.sort();
            dupes.dedup();
            if !dupes.is_empty() {
                return Err(format!("duplicate action id(s) {dupes:?} within {shown}"));
            }
            let collisions: Vec<&str> =
                module.actions.iter().filter(|a| seen_actions.contains_key(&a.id)).map(|a| a.id.as_str()).collect();
            if let Some(first) = collisions.first() {
                return Err(format!("duplicate action id(s) {collisions:?} already used by {}", seen_actions[*first]));
            }
            Ok(module)
        });
        match result {
            Ok(module) => {
                for action in &module.actions {
                    seen_actions.insert(action.id.clone(), shown.clone());
                }
                seen_modules.insert(module.module_id.clone(), shown.clone());
                modules.push(module);
            }
            Err(e) => errors.push(if e.starts_with(&shown) { e } else { format!("{shown}: {e}") }),
        }
    }
    (modules, errors)
}

/// The file's text - with a verified policy, from the one read whose hash matched.
fn read_verified(path: &Path, policy: &LoadPolicy) -> R<String> {
    let data = std::fs::read(path).map_err(|e| e.to_string())?;
    if let Some((base, hashes)) = &policy.verified {
        let rel = integrity::rel_posix(base, path).unwrap_or_default();
        if hashes.get(&rel) != Some(integrity::sha256_hex(&data).as_str()) {
            return Err("not loaded - changed after the integrity check (signed Data/SHA256SUMS)".into());
        }
    }
    String::from_utf8(data).map_err(|e| e.to_string())
}

/// `load_catalog` for a process that trusts only signed files (S6 hardened
/// path): built-in modules that do not match the signed manifest are not
/// loaded, UserModules/ never is, and every file is parsed from the bytes
/// that were hashed. Without `verified`, everything loads (run from source).
pub fn load_catalog(app_dir: &Path, verified: bool, keys: &[[u8; 32]]) -> (Vec<ModuleDef>, Vec<String>) {
    if !verified {
        return load_all_modules(
            &app_dir.join("Modules"),
            Some(&app_dir.join(USER_MODULES_DIR)),
            &LoadPolicy::default(),
        );
    }
    let policy = LoadPolicy {
        blocked: integrity::blocked_module_dirs(app_dir, keys),
        blocked_user: integrity::blocked_user_module_dirs(app_dir, keys),
        verified: Some((app_dir.to_path_buf(), integrity::signed_hashes(app_dir, keys))),
    };
    load_all_modules(&app_dir.join("Modules"), Some(&app_dir.join(USER_MODULES_DIR)), &policy)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn module(actions: &str) -> R<ModuleDef> {
        load_module("m.yaml", &format!("module_id: m\ncategory: REPAIR\nactions:\n{actions}"))
    }

    const BASE: &str = "  - id: a\n    label_sk: A\n    label_en: A\n    risk: MODERATE\n";

    #[test]
    fn a_valid_action_loads() {
        let m = module(&format!("{BASE}    command: 'Write-Output 1'\n    undo_command: 'x'\n    hard_cap_sec: 60\n"))
            .unwrap();
        assert_eq!(m.actions[0].hard_cap_sec, Some(60));
        assert!(m.actions[0].has_undo);
    }

    #[test]
    fn malformed_actions_are_rejected() {
        for extra in [
            "",                                              // neither command nor ops
            "    command: ''\n",                             // empty command
            "    command: x\n    ops_message: m\n",          // ops_message without ops
            "    command: x\n    hard_cap_sec: 0\n",         // 0 s timeout
            "    command: x\n    hard_cap_sec: true\n",      // bool is not a timeout
            "    command: x\n    changes_system: 'false'\n", // quoted bool
            "    command: x\n    restarts_pc: true\n",       // restart outside REQUIRES_REBOOT
            "    command: x\n    problem_keywords: [a]\n",   // retired field
            "    command: x\n    typo_field: 1\n",           // unknown key (Rust-only strictness)
            "    command: x\n    label_sk: [a]\n",           // duplicate key
            "    command: x\n    undo_command: 5\n",         // non-text command
            "    command: x\n    items_command: y\n    check_command: z\n",
            "    ops: [{reg_delete: {path: 'HKLM\\X', name: V}}]\n    undo_command: u\n",
        ] {
            assert!(module(&format!("{BASE}{extra}")).is_err(), "accepted: {extra:?}");
        }
        assert!(module("  - just a string\n").is_err());
        assert!(load_module("m.yaml", "category: REPAIR\n").is_err());
        assert!(load_module("m.yaml", "module_id: m\ncategory: NOPE\n").is_err());
        let safe_ops = BASE.replace("MODERATE", "SAFE") + "    ops: [{reg_delete: {path: 'HKLM\\X', name: V}}]\n";
        assert!(module(&safe_ops).is_err());
    }

    #[test]
    fn ops_generate_command_preview_and_check() {
        let m = module(&format!("{BASE}    ops: [{{reg_delete: {{path: 'HKLM\\X', name: V}}}}]\n")).unwrap();
        let a = &m.actions[0];
        assert!(a.command.starts_with("if (-not $__pfOpsState)"));
        assert!(a.preview_command.is_some() && a.check_command.is_some() && a.undo_command.is_none());
        assert!(a.has_undo);
    }
}
