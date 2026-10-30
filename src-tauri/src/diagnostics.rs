//! The Windows sign-in entry — the Diagnostics tab's Startup card.
//!
//! One key and one value: `HKCU\Software\Microsoft\Windows\CurrentVersion\Run`, value name
//! `Allice`, data `"C:\…\Allice.exe"` — **quoted**, because an install path may contain spaces and
//! an unquoted path would be split into a program and an argument. Nothing else is written: no
//! service, no scheduled task, no elevation, and no second value name this app has to remember to
//! clean up.
//!
//! Three rules this module exists to enforce:
//!
//! * **A debug build refuses to write.** Its executable lives in `target\debug`, which is not the
//!   one the installer puts in place; registering it would leave a sign-in entry that points at a
//!   directory a `cargo clean` deletes. `#[cfg(debug_assertions)]` is the discriminator used
//!   everywhere else in this crate, and the card says the reason instead of offering a dead switch.
//!   Reading is still allowed there, because "is this profile registered?" is a fact worth seeing
//!   in either build.
//! * **Write, then read back.** [`autostart_set`] never trusts that `RegSetValueExW` did what it
//!   said: it re-reads the value and fails if the stored command differs from the requested one.
//!   A refusal is an `Err`, never a silent no-op — the card puts the checkbox where the registry
//!   says it is.
//! * **The registry is the only state.** There is no cached copy in the settings document, so an
//!   entry removed with `regedit`, by another tool or by a Windows upgrade is seen immediately.
//!
//! The API is two commands (`autostart_get`, `autostart_set`) registered in `main.rs`, returning
//! [`AutostartState`] serialised as camelCase for the tab.

use std::path::Path;

use serde::Serialize;

/// The sign-in key, relative to `HKEY_CURRENT_USER`.
///
/// Per-user on purpose: the app installs for the current user (NSIS `currentUser`), so registering
/// the entry under `HKEY_LOCAL_MACHINE` would need administrator rights for no benefit.
pub const RUN_SUBKEY: &str = r"Software\Microsoft\Windows\CurrentVersion\Run";

/// The value name this app owns inside the Run key.
pub const RUN_VALUE: &str = "Allice";

/// The reason a debug build cannot register itself, in the card's own words.
pub const DEBUG_BUILD_DETAIL: &str = "This is a development build, so its executable is not the one the installer puts in place. Sign-in registration is disabled here; the installed build can enable it.";

/// What the Startup card draws: the registry's answer, and whether it may be changed here.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct AutostartState {
    /// Whether the Run entry exists — as the registry says, not as this app last wrote it.
    pub enabled: bool,
    /// The command that would run at sign-in, exactly as stored (quoted), when there is one.
    pub command: Option<String>,
    /// Whether the switch may be used in this build.
    pub available: bool,
    /// Why it may not, or `None` when it may.
    pub detail: Option<String>,
}

impl AutostartState {
    /// The state for a command the registry is (or is not) holding in this build.
    pub fn describe(command: Option<String>) -> Self {
        if cfg!(debug_assertions) {
            return Self {
                enabled: command.is_some(),
                command,
                available: false,
                detail: Some(DEBUG_BUILD_DETAIL.to_string()),
            };
        }
        Self {
            enabled: command.is_some(),
            command,
            available: true,
            detail: None,
        }
    }
}

/// The command a Run entry should hold for `exe`: the path, quoted.
///
/// Quoting is not cosmetic: `CreateProcess` reads an unquoted
/// `C:\Program Files\Allice\Allice.exe` as the program `C:\Program` with an argument, which is the
/// classic unquoted-service-path failure. The installer's default directory has a space in it.
pub fn run_command(exe: &Path) -> String {
    format!("\"{}\"", exe.display())
}

/// Reports the current sign-in entry.
///
/// `Err` only when the registry itself could not be read (no permission, an API failure): that is
/// "unknown", which the card disables with the error rather than drawing as "off". A missing key or
/// value is `Ok` with `enabled: false`, because that is the ordinary answer on a fresh profile.
#[tauri::command]
pub fn autostart_get() -> Result<AutostartState, String> {
    let command = platform::read_command(RUN_SUBKEY, RUN_VALUE)?;
    Ok(AutostartState::describe(command))
}

/// Enables or removes the sign-in entry, then reads it back to confirm.
///
/// The check after the write is the whole point: a policy, a redirection or a race that silently
/// drops the value must surface as an error instead of a checkbox that lies until the next launch.
#[tauri::command]
pub fn autostart_set(enabled: bool) -> Result<AutostartState, String> {
    if cfg!(debug_assertions) {
        return Err(DEBUG_BUILD_DETAIL.to_string());
    }
    if enabled {
        let exe = std::env::current_exe()
            .map_err(|error| format!("Allice could not find its own executable: {error}"))?;
        let command = run_command(&exe);
        platform::write_command(RUN_SUBKEY, RUN_VALUE, &command)?;
        let observed = platform::read_command(RUN_SUBKEY, RUN_VALUE)?;
        if observed.as_deref() != Some(command.as_str()) {
            return Err(format!(
                "Windows stored a different command than the one requested (found {}); the sign-in entry was not set.",
                observed.as_deref().unwrap_or("nothing")
            ));
        }
        Ok(AutostartState::describe(observed))
    } else {
        platform::delete_value(RUN_SUBKEY, RUN_VALUE)?;
        let observed = platform::read_command(RUN_SUBKEY, RUN_VALUE)?;
        if observed.is_some() {
            return Err(format!(
                "the sign-in entry is still there after removing it (found {}).",
                observed.as_deref().unwrap_or("nothing")
            ));
        }
        Ok(AutostartState::describe(None))
    }
}

#[cfg(windows)]
mod platform {
    //! The three registry calls this module needs, each opening and closing its own key handle.
    //!
    //! `RegCreateKeyW` is used for writes instead of `RegCreateKeyExW` on purpose: the extended
    //! form's signature needs `Win32_Security` (a `SECURITY_ATTRIBUTES` pointer this code would
    //! always pass as null), and the legacy form creates-or-opens the same key with `KEY_ALL_ACCESS`
    //! under `HKEY_CURRENT_USER`, which is exactly what a per-user entry needs.

    use std::ffi::OsStr;
    use std::os::windows::ffi::OsStrExt;

    use windows_sys::Win32::Foundation::{ERROR_FILE_NOT_FOUND, ERROR_SUCCESS};
    use windows_sys::Win32::System::Registry::{
        RegCloseKey, RegCreateKeyW, RegDeleteValueW, RegOpenKeyExW, RegQueryValueExW,
        RegSetValueExW, HKEY, HKEY_CURRENT_USER, KEY_QUERY_VALUE, KEY_SET_VALUE, REG_SZ,
    };

    /// A UTF-16, NUL-terminated copy of `value` — what every `…W` call expects.
    fn wide(value: &str) -> Vec<u16> {
        OsStr::new(value)
            .encode_wide()
            .chain(std::iter::once(0))
            .collect()
    }

    /// The Windows message for a registry status code, so an error names the cause.
    fn error_text(status: u32) -> String {
        std::io::Error::from_raw_os_error(status as i32).to_string()
    }

    /// An open key, closed when it goes out of scope.
    struct Key(HKEY);

    impl Drop for Key {
        fn drop(&mut self) {
            // SAFETY: the handle came from a successful `RegOpenKeyExW`/`RegCreateKeyW` and is
            // closed exactly once, here.
            unsafe {
                RegCloseKey(self.0);
            }
        }
    }

    /// Reads `name` from `subkey` under `HKEY_CURRENT_USER`; `None` when it is not there.
    pub fn read_command(subkey: &str, name: &str) -> Result<Option<String>, String> {
        let path = wide(subkey);
        let mut handle: HKEY = std::ptr::null_mut();
        // SAFETY: `path` outlives the call and `handle` is a valid out-parameter. The handle is
        // owned by `Key` only after the status check.
        let status = unsafe {
            RegOpenKeyExW(
                HKEY_CURRENT_USER,
                path.as_ptr(),
                0,
                KEY_QUERY_VALUE,
                &mut handle,
            )
        };
        if status == ERROR_FILE_NOT_FOUND {
            return Ok(None);
        }
        if status != ERROR_SUCCESS {
            return Err(format!(
                "the sign-in key could not be opened for reading: {}",
                error_text(status)
            ));
        }
        let key = Key(handle);
        let value = wide(name);
        let mut kind = 0u32;
        let mut size = 0u32;
        // SAFETY: a size query (null data pointer) is the documented two-call pattern; `value` is
        // NUL-terminated and both out-parameters are valid for the call.
        let status = unsafe {
            RegQueryValueExW(
                key.0,
                value.as_ptr(),
                std::ptr::null(),
                &mut kind,
                std::ptr::null_mut(),
                &mut size,
            )
        };
        if status == ERROR_FILE_NOT_FOUND {
            return Ok(None);
        }
        if status != ERROR_SUCCESS {
            return Err(format!(
                "the sign-in entry could not be read: {}",
                error_text(status)
            ));
        }
        if kind != REG_SZ {
            return Err(format!(
                "the sign-in entry is not a string value (registry type {kind})"
            ));
        }
        let mut buffer = vec![0u8; size.max(2) as usize];
        let mut read = size;
        // SAFETY: `buffer` holds `size` bytes, which is what the previous call asked for.
        let status = unsafe {
            RegQueryValueExW(
                key.0,
                value.as_ptr(),
                std::ptr::null(),
                &mut kind,
                buffer.as_mut_ptr(),
                &mut read,
            )
        };
        if status != ERROR_SUCCESS {
            return Err(format!(
                "the sign-in entry could not be read: {}",
                error_text(status)
            ));
        }
        let text = units_to_string(&buffer[..read as usize]);
        let trimmed = text.trim_end_matches('\0');
        if trimmed.is_empty() {
            // An empty string is not a command: Windows would create nothing at sign-in, so it is
            // reported as absent rather than as "enabled with an empty value".
            return Ok(None);
        }
        Ok(Some(trimmed.to_string()))
    }

    /// UTF-16 little-endian bytes to a `String` (lossy: an invalid surrogate is not a reason to
    /// fail a read the user only wanted to look at).
    fn units_to_string(bytes: &[u8]) -> String {
        let units: Vec<u16> = bytes
            .chunks_exact(2)
            .map(|pair| u16::from_le_bytes([pair[0], pair[1]]))
            .collect();
        String::from_utf16_lossy(&units)
    }

    /// Writes `command` as a `REG_SZ` under `subkey`, creating the key when it is absent.
    pub fn write_command(subkey: &str, name: &str, command: &str) -> Result<(), String> {
        let path = wide(subkey);
        let mut handle: HKEY = std::ptr::null_mut();
        // SAFETY: `path` outlives the call and `handle` is a valid out-parameter.
        let status = unsafe { RegCreateKeyW(HKEY_CURRENT_USER, path.as_ptr(), &mut handle) };
        if status != ERROR_SUCCESS {
            return Err(format!(
                "the sign-in key could not be opened for writing: {}",
                error_text(status)
            ));
        }
        let key = Key(handle);
        let value = wide(name);
        let bytes: Vec<u8> = OsStr::new(command)
            .encode_wide()
            .chain(std::iter::once(0))
            .flat_map(u16::to_le_bytes)
            .collect();
        // SAFETY: `value` is NUL-terminated and `bytes` holds `bytes.len()` bytes of UTF-16 for the
        // duration of the call, which is what `REG_SZ` requires.
        let status = unsafe {
            RegSetValueExW(
                key.0,
                value.as_ptr(),
                0,
                REG_SZ,
                bytes.as_ptr(),
                bytes.len() as u32,
            )
        };
        if status != ERROR_SUCCESS {
            return Err(format!(
                "Windows refused the sign-in entry: {}",
                error_text(status)
            ));
        }
        Ok(())
    }

    /// Removes `name` from `subkey`; absent is success (nothing to remove).
    pub fn delete_value(subkey: &str, name: &str) -> Result<(), String> {
        let path = wide(subkey);
        let mut handle: HKEY = std::ptr::null_mut();
        // SAFETY: `path` outlives the call and `handle` is a valid out-parameter.
        let status = unsafe {
            RegOpenKeyExW(
                HKEY_CURRENT_USER,
                path.as_ptr(),
                0,
                KEY_SET_VALUE,
                &mut handle,
            )
        };
        if status == ERROR_FILE_NOT_FOUND {
            return Ok(());
        }
        if status != ERROR_SUCCESS {
            return Err(format!(
                "the sign-in key could not be opened for writing: {}",
                error_text(status)
            ));
        }
        let key = Key(handle);
        let value = wide(name);
        // SAFETY: `value` is NUL-terminated and the handle is open for `KEY_SET_VALUE`.
        let status = unsafe { RegDeleteValueW(key.0, value.as_ptr()) };
        if status != ERROR_SUCCESS && status != ERROR_FILE_NOT_FOUND {
            return Err(format!(
                "the sign-in entry could not be removed: {}",
                error_text(status)
            ));
        }
        Ok(())
    }

    /// Deletes a scratch test key (`HKCU\Software\Allice\…`); the tests clean up after themselves.
    #[cfg(test)]
    pub fn delete_key(subkey: &str) -> Result<(), String> {
        use windows_sys::Win32::System::Registry::RegDeleteKeyW;

        let path = wide(subkey);
        // SAFETY: `path` is NUL-terminated and the key is a subkey of `HKEY_CURRENT_USER`.
        let status = unsafe { RegDeleteKeyW(HKEY_CURRENT_USER, path.as_ptr()) };
        if status != ERROR_SUCCESS && status != ERROR_FILE_NOT_FOUND {
            return Err(format!(
                "the test key could not be removed: {}",
                error_text(status)
            ));
        }
        Ok(())
    }
}

#[cfg(not(windows))]
mod platform {
    //! Off Windows there is no `Run` key: the card says so instead of pretending support exists.

    const UNSUPPORTED: &str = "the Windows sign-in entry does not exist on this platform";

    pub fn read_command(_subkey: &str, _name: &str) -> Result<Option<String>, String> {
        Err(UNSUPPORTED.to_string())
    }

    pub fn write_command(_subkey: &str, _name: &str, _command: &str) -> Result<(), String> {
        Err(UNSUPPORTED.to_string())
    }

    pub fn delete_value(_subkey: &str, _name: &str) -> Result<(), String> {
        Err(UNSUPPORTED.to_string())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A scratch value name: a test must never touch the entry a person's profile owns.
    const TEST_VALUE: &str = "AlliceAutostartTest";

    #[test]
    fn the_run_key_is_the_documented_one() {
        // A typo here would register nothing, silently: the key is a Windows contract, not a string
        // of ours, so it is pinned.
        assert_eq!(
            RUN_SUBKEY,
            "Software\\Microsoft\\Windows\\CurrentVersion\\Run"
        );
        assert_eq!(RUN_VALUE, "Allice");
    }

    #[test]
    fn the_command_is_the_quoted_executable() {
        let command = run_command(Path::new(r"C:\Program Files\Allice\Allice.exe"));

        assert_eq!(command, "\"C:\\Program Files\\Allice\\Allice.exe\"");
        assert!(command.starts_with('"') && command.ends_with('"'));
    }

    /// `cargo test` is a debug build, which is the path this test exists to pin: reading works,
    /// writing is refused with the reason the card draws.
    #[cfg(debug_assertions)]
    #[test]
    fn a_debug_build_reads_but_refuses_to_write() {
        let state = AutostartState::describe(Some(r#""C:\Allice\Allice.exe""#.to_string()));
        assert!(state.enabled, "the registry's answer is still reported");
        assert!(!state.available);
        assert_eq!(state.detail.as_deref(), Some(DEBUG_BUILD_DETAIL));

        let refused = autostart_set(true);
        assert_eq!(refused, Err(DEBUG_BUILD_DETAIL.to_string()));
        let refused_off = autostart_set(false);
        assert_eq!(refused_off, Err(DEBUG_BUILD_DETAIL.to_string()));
    }

    #[test]
    fn autostart_states_describe_the_registry_not_a_cache() {
        let empty = AutostartState::describe(None);
        assert!(!empty.enabled);
        assert_eq!(empty.command, None);

        let (enabled, command, available) = {
            let state = AutostartState::describe(Some("\"C:\\Allice\\Allice.exe\"".to_string()));
            (state.enabled, state.command, state.available)
        };
        assert!(enabled);
        assert_eq!(command.as_deref(), Some("\"C:\\Allice\\Allice.exe\""));
        assert_eq!(available, !cfg!(debug_assertions));
    }

    #[cfg(windows)]
    #[test]
    fn a_value_round_trips_through_the_real_registry_and_is_removed() {
        // A scratch subkey, so even a failure cannot touch the Run key a person's profile uses.
        let subkey = r"Software\Allice\diagnostics-test";
        let command = run_command(Path::new(r"C:\Program Files\Allice\Allice.exe"));

        platform::write_command(subkey, TEST_VALUE, &command).expect("write");
        let read = platform::read_command(subkey, TEST_VALUE).expect("read");
        assert_eq!(read.as_deref(), Some(command.as_str()));

        platform::delete_value(subkey, TEST_VALUE).expect("delete");
        let after = platform::read_command(subkey, TEST_VALUE).expect("read after delete");
        assert_eq!(
            after, None,
            "the value is really gone, not just reported gone"
        );

        platform::delete_key(subkey).expect("cleanup");
    }

    #[cfg(windows)]
    #[test]
    fn the_real_run_key_takes_a_scratch_value_and_gives_it_back() {
        // The same functions against the key the feature writes, with a name that cannot collide
        // with an installed entry; the value is removed before the test ends.
        let command = run_command(Path::new(r"C:\Program Files\Allice\Allice.exe"));
        let key = r"Software\Microsoft\Windows\CurrentVersion\Run";

        platform::write_command(key, TEST_VALUE, &command).expect("write");
        let read = platform::read_command(key, TEST_VALUE).expect("read");
        assert_eq!(read.as_deref(), Some(command.as_str()));
        platform::delete_value(key, TEST_VALUE).expect("delete");
        assert_eq!(
            platform::read_command(key, TEST_VALUE).expect("read after delete"),
            None
        );
        // The real entry is untouched by this test.
        let real = platform::read_command(key, RUN_VALUE);
        assert!(real.is_ok(), "reading the real entry must never fail");
    }

    /// Both commands must stay registered in `main.rs`: an unregistered handler makes the Startup
    /// card draw "unavailable" forever with no error anywhere.
    #[test]
    fn both_commands_are_registered_for_ipc() {
        let main = include_str!("main.rs");
        assert!(main.contains("diagnostics::autostart_get,"));
        assert!(main.contains("diagnostics::autostart_set,"));
    }
}
