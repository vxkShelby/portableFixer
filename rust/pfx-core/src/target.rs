//! Whose profile and hive the per-user settings belong to
//! (`portablefix/target_user.py`, research G25): the owner of explorer.exe
//! in pfx's own session, compared with the SID of pfx's process token.
//!
//! [`resolve`] and [`pick_session`] are the decision, free of Windows calls
//! (differential-tested against Python on a table); [`detect`] runs them
//! on what [`Api`] reports - the real calls are in `win.rs`.

use crate::plan::{is_valid_sid, TargetUser};

pub const SAME: &str = "same";
pub const DIFFERENT: &str = "different";
pub const AMBIGUOUS: &str = "ambiguous";
pub const NO_USER: &str = "no_user";
pub const UNKNOWN: &str = "unknown";
/// WTSGetActiveConsoleSessionId's "no session attached to the console".
pub const NO_CONSOLE_SESSION: u32 = 0xFFFF_FFFF;
/// TypeOfAdminApprovalMode = 2: Windows 11 Administrator Protection.
pub const ADMIN_PROTECTION_TYPE: u32 = 2;

/// `target_user.TargetUser`.
#[derive(Debug, Clone, PartialEq, Default)]
pub struct Detected {
    pub status: String,
    pub process_sid: Option<String>,
    pub process_user: String,
    pub target_sid: Option<String>,
    pub target_user: String,
    pub session_id: Option<u32>,
    pub admin_protection: bool,
    pub profile: String,
}

impl Detected {
    fn unknown(session_id: Option<u32>) -> Detected {
        Detected { status: UNKNOWN.into(), session_id, ..Default::default() }
    }

    /// What the plan's prelude needs; None when no valid SID is known.
    pub fn target(&self) -> Option<TargetUser> {
        let sid = self.target_sid.as_deref().filter(|s| is_valid_sid(s))?;
        Some(TargetUser { sid: sid.into(), profile: self.profile.clone(), admin_protection: self.admin_protection })
    }
}

fn valid(sid: Option<&str>) -> Option<&str> {
    sid.filter(|s| is_valid_sid(s))
}

/// `target_user.resolve`: the comparison itself.
pub fn resolve(
    process_sid: Option<&str>,
    process_user: &str,
    session_id: Option<u32>,
    explorer_sids: &[String],
    session_user_sid: Option<&str>,
    account_name: &dyn Fn(&str) -> String,
    admin_approval_type: Option<u32>,
) -> Detected {
    let Some(process_sid) = valid(process_sid) else { return Detected::unknown(session_id) };
    let mut owners: Vec<&str> = explorer_sids.iter().map(String::as_str).filter(|s| is_valid_sid(s)).collect();
    owners.sort_unstable();
    owners.dedup();
    let session_user_sid = valid(session_user_sid);
    let own = |status: &str| Detected {
        status: status.into(),
        process_sid: Some(process_sid.into()),
        process_user: process_user.into(),
        target_sid: Some(process_sid.into()),
        target_user: process_user.into(),
        session_id,
        ..Default::default()
    };
    let desktop_sid = match owners.as_slice() {
        [one] => Some(*one),
        [] => session_user_sid,
        // Several accounts own an explorer here: the session's own user owns the shell.
        _ => match session_user_sid.filter(|s| owners.contains(s)) {
            Some(s) => Some(s),
            None => return own(AMBIGUOUS),
        },
    };
    let Some(desktop_sid) = desktop_sid else { return own(NO_USER) };
    // Python's str.upper(); a valid SID is ASCII ("S-1-..."), so ASCII case folding is the same.
    if desktop_sid.eq_ignore_ascii_case(process_sid) {
        return own(SAME);
    }
    let name = account_name(desktop_sid);
    Detected {
        status: DIFFERENT.into(),
        process_sid: Some(process_sid.into()),
        process_user: process_user.into(),
        target_sid: Some(desktop_sid.into()),
        target_user: if name.is_empty() { desktop_sid.into() } else { name },
        session_id,
        admin_protection: admin_approval_type == Some(ADMIN_PROTECTION_TYPE),
        profile: String::new(),
    }
}

/// `target_user.pick_session`.
pub fn pick_session(own_session: Option<u32>, console_session: Option<u32>) -> Option<u32> {
    match (own_session, console_session) {
        (Some(own), _) if own != 0 => Some(own),
        (_, Some(console)) if console != NO_CONSOLE_SESSION => Some(console),
        _ => None,
    }
}

/// A process as WTSEnumerateProcesses reports it.
pub struct ProcessOwner {
    pub session_id: u32,
    pub name: String,
    pub sid: Option<String>,
}

/// The Windows calls `detect` needs (`target_user.Win32Api`).
pub trait Api {
    fn process_sid(&self) -> Option<String>;
    fn process_session_id(&self) -> Option<u32>;
    fn console_session_id(&self) -> Option<u32>;
    fn processes(&self) -> Vec<ProcessOwner>;
    /// "DOMAIN\\user", "" when nobody is signed in.
    fn session_user(&self, session_id: u32) -> String;
    fn account_name(&self, sid: &str) -> String;
    fn account_sid(&self, account: &str) -> Option<String>;
    fn admin_approval_type(&self) -> Option<u32>;
    fn profile_path(&self, sid: &str) -> String;
}

/// `target_user.detect`: never fails; a detection that cannot run is UNKNOWN.
pub fn detect(api: &dyn Api) -> Detected {
    let Some(process_sid) = valid(api.process_sid().as_deref()).map(str::to_owned) else {
        return Detected::unknown(None);
    };
    let session_id = pick_session(api.process_session_id(), api.console_session_id());
    let mut explorer_sids = Vec::new();
    let mut session_user_sid = None;
    if let Some(session) = session_id {
        explorer_sids = api
            .processes()
            .into_iter()
            .filter(|p| p.session_id == session && p.name.to_lowercase() == "explorer.exe")
            .filter_map(|p| p.sid.filter(|s| !s.is_empty()))
            .collect();
        let user = api.session_user(session);
        session_user_sid = if user.is_empty() { None } else { api.account_sid(&user) };
    }
    let name = api.account_name(&process_sid);
    let process_user = if name.is_empty() { process_sid.clone() } else { name };
    let account_name = |sid: &str| api.account_name(sid);
    let mut target = resolve(
        Some(&process_sid),
        &process_user,
        session_id,
        &explorer_sids,
        session_user_sid.as_deref(),
        &account_name,
        api.admin_approval_type(),
    );
    target.profile = profile_path(api, target.target_sid.as_deref());
    target
}

/// `target_user._profile_path`: "" when unknown or unusable.
fn profile_path(api: &dyn Api, sid: Option<&str>) -> String {
    let Some(sid) = valid(sid) else { return String::new() };
    let path = api.profile_path(sid);
    if path.chars().any(|c| (c as u32) < 32 || c as u32 == 127) {
        return String::new();
    }
    path
}

#[cfg(test)]
mod tests {
    use super::*;

    const ME: &str = "S-1-5-21-1-2-3-1001";
    const CLIENT: &str = "S-1-5-21-1-2-3-1002";

    struct Fake {
        explorer: Vec<(u32, &'static str)>,
        session_user: &'static str,
    }

    impl Api for Fake {
        fn process_sid(&self) -> Option<String> {
            Some(ME.into())
        }
        fn process_session_id(&self) -> Option<u32> {
            Some(1)
        }
        fn console_session_id(&self) -> Option<u32> {
            Some(1)
        }
        fn processes(&self) -> Vec<ProcessOwner> {
            let p = |(s, sid): &(u32, &str)| ProcessOwner {
                session_id: *s,
                name: "Explorer.EXE".into(),
                sid: Some((*sid).into()),
            };
            self.explorer.iter().map(p).collect()
        }
        fn session_user(&self, _: u32) -> String {
            self.session_user.into()
        }
        fn account_name(&self, sid: &str) -> String {
            if sid == CLIENT {
                "PC\\client".into()
            } else {
                "PC\\tech".into()
            }
        }
        fn account_sid(&self, account: &str) -> Option<String> {
            (account == "PC\\client").then(|| CLIENT.into())
        }
        fn admin_approval_type(&self) -> Option<u32> {
            None
        }
        fn profile_path(&self, sid: &str) -> String {
            format!("C:\\Users\\{}", &sid[sid.len() - 4..])
        }
    }

    #[test]
    fn detect_follows_the_desktop_owner() {
        let same = detect(&Fake { explorer: vec![(1, ME)], session_user: "" });
        assert_eq!((same.status.as_str(), same.target_sid.as_deref()), (SAME, Some(ME)));
        assert_eq!(same.profile, "C:\\Users\\1001");
        let other = detect(&Fake { explorer: vec![(1, CLIENT), (2, ME)], session_user: "" });
        assert_eq!((other.status.as_str(), other.target_user.as_str()), (DIFFERENT, "PC\\client"));
        let two = detect(&Fake { explorer: vec![(1, CLIENT), (1, ME)], session_user: "PC\\client" });
        assert_eq!(two.target_sid.as_deref(), Some(CLIENT));
        let none = detect(&Fake { explorer: vec![], session_user: "" });
        assert_eq!(none.status, NO_USER);
        assert_eq!(none.target().unwrap().sid, ME);
    }
}
