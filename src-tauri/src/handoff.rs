//! The installer's GPU one-shot: `Allice.exe --gpu-setup <payload root>` (SP-10 1.2).
//!
//! The setup's finish page starts the just-installed app once with the payload folder that sits
//! beside the setup. Three pieces make that safe, and nothing else in the shell knows the flag:
//!
//! * [`parse`] - scan argv for the flag and its value, so the syntax lives in one place;
//! * [`seed`] - the pure decision behind `ALLICE_PAYLOAD_SOURCE`: a non-empty inherited value
//!   always wins (the rule `sidecar::payload_source` states), and the hand-off only fills an
//!   unset or empty one;
//! * [`note`]/[`take`] - a one-slot hand-off to the WebView, emptied by the first
//!   [`gpu_handoff`] call, so the row exists once and a reload cannot start a second install.
//!
//! The value is the payload **root**: `allice_core.voice.payload.load_manifest` reads
//! `<source>/<version>/manifest.json`, so the installer's `$EXEDIR\payload` (which holds
//! `1\manifest.json`) is passed through as-is - never `$EXEDIR\payload\1`.
//!
//! A single elevated install is not involved: the finish page uses `Exec` from a `currentUser`
//! install, so the app inherits the installer's environment and seeds its own child. Nothing here
//! routes a path through `RunAsUser`/`ShellExecuteW`.

use std::ffi::{OsStr, OsString};
use std::path::{Path, PathBuf};
use std::sync::{Mutex, MutexGuard};

/// The flag the finish page appends: `--gpu-setup "<payload root>"`.
pub const GPU_SETUP_FLAG: &str = "--gpu-setup";

/// The pending source, at most one per process. `Mutex::new` is const, so this needs no managed
/// Tauri state and cannot race with the builder.
static PENDING: Mutex<Option<PathBuf>> = Mutex::new(None);

/// The source carried by `args`, or `None` when the flag is absent, last, or has an empty value.
///
/// Windows has already unquoted `--gpu-setup "C:\Program Files\Allice\payload"` by the time the
/// process sees `args_os()`, so a path with spaces is a single argument; the test pins that shape.
pub fn parse<I: IntoIterator<Item = OsString>>(args: I) -> Option<PathBuf> {
    let mut args = args.into_iter();
    while let Some(argument) = args.next() {
        if argument == OsStr::new(GPU_SETUP_FLAG) {
            let value = args.next()?;
            if value.is_empty() {
                return None;
            }
            return Some(PathBuf::from(value));
        }
    }
    None
}

/// The value `set_var` should receive: the hand-off's `source` only when `inherited` is unset or
/// empty; `None` means "already configured, leave it untouched".
///
/// Whitespace-only counts as empty, exactly like `payload_source` here and `.strip()` in
/// `allice_core.voice.payload`, so the two processes cannot disagree about whether a source was
/// configured. The function is pure and kept separate so that rule is pinned by a test.
pub fn seed(inherited: Option<&OsStr>, source: &Path) -> Option<OsString> {
    match inherited {
        Some(value) if !value.to_string_lossy().trim().is_empty() => None,
        _ => Some(source.as_os_str().to_os_string()),
    }
}

/// Records the payload root a launch carried, for the next [`take`].
///
/// Called from `main()` and from the single-instance callback: a second launch cannot re-seed the
/// running process's sidecar, so the row reports what the engine actually resolves.
pub fn note(path: PathBuf) {
    *lock() = Some(path);
}

/// Hands the recorded source over exactly once (`None` on every later call).
pub fn take() -> Option<String> {
    lock()
        .take()
        .map(|path| path.to_string_lossy().into_owned())
}

/// The command the chat window calls: the pending payload root as text, once.
#[tauri::command]
pub fn gpu_handoff() -> Option<String> {
    take()
}

/// A poisoned lock is recovered from rather than panicking: nothing under it can leave a
/// half-written value, and losing the hand-off must never take the app down.
fn lock() -> MutexGuard<'static, Option<PathBuf>> {
    PENDING
        .lock()
        .unwrap_or_else(|poisoned| poisoned.into_inner())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn argv(items: &[&str]) -> Vec<OsString> {
        items.iter().map(OsString::from).collect()
    }

    #[test]
    fn an_argv_without_the_flag_carries_no_source() {
        assert_eq!(
            parse(argv(&["C:\\Program Files\\Allice\\allice.exe"])),
            None
        );
        assert_eq!(parse(Vec::new()), None);
    }

    #[test]
    fn a_flag_with_no_value_carries_no_source() {
        assert_eq!(
            parse(argv(&["allice.exe", GPU_SETUP_FLAG])),
            None,
            "the flag last must not be read as a path"
        );
    }

    #[test]
    fn an_empty_value_carries_no_source() {
        assert_eq!(parse(argv(&["allice.exe", GPU_SETUP_FLAG, ""])), None);
    }

    #[test]
    fn a_quoted_path_with_a_space_is_one_argument() {
        // Windows' argv already removed the quotes; this is the exact OsString the app receives.
        let args = argv(&[
            "C:\\Program Files\\Allice\\allice.exe",
            GPU_SETUP_FLAG,
            "C:\\Program Files\\Allice\\payload",
        ]);
        assert_eq!(
            parse(args),
            Some(PathBuf::from("C:\\Program Files\\Allice\\payload"))
        );
    }

    #[test]
    fn an_unrelated_argv_is_left_alone() {
        let args = argv(&["allice.exe", "--gpu", "C:\\payload", "--verbose"]);
        assert_eq!(parse(args), None);
    }

    #[test]
    fn the_flag_is_found_after_other_arguments() {
        let args = argv(&["allice.exe", "--verbose", GPU_SETUP_FLAG, "C:\\payload"]);
        assert_eq!(parse(args), Some(PathBuf::from("C:\\payload")));
    }

    #[test]
    fn an_unset_or_empty_inherited_source_is_seeded() {
        let source = Path::new("C:\\payload");
        assert_eq!(
            seed(None, source),
            Some(OsString::from("C:\\payload")),
            "unset: the hand-off fills it"
        );
        assert_eq!(
            seed(Some(OsStr::new("")), source),
            Some(OsString::from("C:\\payload")),
            "empty: the hand-off fills it"
        );
        assert_eq!(
            seed(Some(OsStr::new("   ")), source),
            Some(OsString::from("C:\\payload")),
            "whitespace counts as unset, like payload_source()"
        );
    }

    #[test]
    fn a_configured_inherited_source_is_never_overwritten() {
        assert_eq!(
            seed(
                Some(OsStr::new("https://example.invalid/payload")),
                Path::new("C:\\payload")
            ),
            None,
            "an inherited non-empty value wins"
        );
    }

    #[test]
    fn the_source_is_handed_over_exactly_once() {
        // One test owns the process-wide slot: parallel tests must not interleave note/take.
        note(PathBuf::from("C:\\payload"));
        assert_eq!(gpu_handoff(), Some("C:\\payload".to_owned()));
        assert_eq!(gpu_handoff(), None, "the second call has nothing left");

        note(PathBuf::from("C:\\second"));
        assert_eq!(take(), Some("C:\\second".to_owned()));
        assert_eq!(take(), None);
    }
}
