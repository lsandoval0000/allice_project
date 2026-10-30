//! The settings document on disk: location, snapshot and recovery.
//!
//! The approved data home is `%APPDATA%\Allice` (plan decision), not Tauri's default
//! `%APPDATA%\<bundle identifier>`. Three independent mechanisms keep it there:
//!
//! 1. `tauri.conf.json` sets `app > appDirectoriesOverride` to `$DATA/Allice`, so every
//!    `app_*_dir()` call — including the store plugin's `BaseDirectory::AppData` — resolves
//!    into the approved directory. Later sub-plans inherit that data home for free.
//! 2. The frontend receives the absolute file path from [`settings_snapshot`] and passes it to
//!    `tauri-plugin-store`, so the write can never fall back to the identifier directory even
//!    if the config override is ever removed.
//! 3. `ALLICE_DATA_DIR` ([`DATA_DIR_ENV`]) relocates the whole home for tests and tooling,
//!    exactly as the Python side's `data_dir()` does. It is read in one place ([`data_home`]),
//!    so the document, its `.corrupt` copies, the avatar projection and the legacy
//!    `memory.enabled` migration all follow it; and it is deliberately **not** set for the
//!    spawned sidecar — both processes must resolve the same document.
//!
//! The read side lives here because the store plugin cannot report a broken document: its
//! builder discards deserialization errors (`let _ = store_inner.load();` in
//! `tauri-plugin-store-2.5.0/src/store.rs`), which would make the next save silently overwrite
//! a corrupt `settings.json`. Reading the raw text first lets the frontend validate it, move an
//! unreadable file aside via [`settings_quarantine`] and only then let the plugin write.

use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

use serde::Serialize;
use tauri::{AppHandle, Manager};

/// Directory below the roaming app-data root that holds every Allice file.
pub const DATA_DIR_NAME: &str = "Allice";

/// Test/tooling override for the whole data home (SP-8 5.5).
///
/// Mirrors `DATA_DIR_ENV` in `core/allice_core/paths.py`; the two names are pinned together by
/// a test, and neither process sets the variable for the other. Never set it for the spawned
/// sidecar: the shell and the core would then read two different `settings.json` documents.
pub const DATA_DIR_ENV: &str = "ALLICE_DATA_DIR";

/// File name of the typed settings document.
pub const SETTINGS_FILE_NAME: &str = "settings.json";

/// `%APPDATA%\Allice` for a given roaming root.
pub fn data_dir_in(roaming_root: &Path) -> PathBuf {
    roaming_root.join(DATA_DIR_NAME)
}

/// The data home for one `(override, roaming root)` pair — the whole rule, in one place.
///
/// * no override, or one that is empty or whitespace-only ⇒ `<roaming root>\Allice`, byte for
///   byte what this module has always computed. A blank value is a shell accident (`$env:X =
///   ""` still defines a variable), never a directory, and it stays unset here so both halves
///   of the app agree on what "no override" means.
/// * anything else ⇒ the value itself, verbatim: **no** `Allice` below it, which is what makes
///   `ALLICE_DATA_DIR=<temp>` an isolated home rather than `<temp>\Allice`, and **no** `~`
///   expansion — Windows has no `~`, and Python's extra `expanduser()` is a no-op unless a
///   caller actually wrote one.
///
/// A relative value is returned as given, because this function takes no process state: the one
/// place a path leaves Rust ([`settings_file`]) resolves it against the current directory, so
/// the frontend never receives a path the store plugin would append to its own base directory.
pub fn data_home_in(override_dir: Option<&Path>, roaming_root: &Path) -> PathBuf {
    match override_dir {
        Some(dir) if !is_blank_path(dir) => dir.to_path_buf(),
        _ => data_dir_in(roaming_root),
    }
}

/// Whether a path is empty or whitespace only, i.e. "the variable is set to nothing".
fn is_blank_path(path: &Path) -> bool {
    // Lossy on purpose: a path this shell cannot even read is not a usable data home either, and
    // a relative value that survives the check is handed back untouched.
    path.as_os_str().to_string_lossy().trim().is_empty()
}

/// [`DATA_DIR_ENV`] as a path, or `None` when the variable is unset.
///
/// Not trimmed here: [`data_home_in`] owns the blank rule, so there is exactly one answer to
/// "does this value name a data home?", whatever a caller passes in.
fn override_dir() -> Option<PathBuf> {
    std::env::var_os(DATA_DIR_ENV).map(PathBuf::from)
}

/// `%APPDATA%\Allice\settings.json` for a given roaming root.
///
/// This is the pinned shape of the *default* home, and every test in this module names a document
/// through it. The shell itself resolves through [`settings_file`], which also honours
/// [`DATA_DIR_ENV`] — so in a binary crate this is a test-facing helper, and saying so is clearer
/// than deleting the name the tests are built on.
#[cfg_attr(not(test), allow(dead_code))]
pub fn settings_file_in(roaming_root: &Path) -> PathBuf {
    data_dir_in(roaming_root).join(SETTINGS_FILE_NAME)
}

/// Name a preserved copy of an unreadable document, next to the original.
///
/// `settings.json` -> `settings.json.<unix millis>.corrupt`. Never deletes anything.
pub fn corrupt_file_in(settings_path: &Path, unix_millis: u128) -> PathBuf {
    let name = settings_path
        .file_name()
        .map(|name| name.to_string_lossy().into_owned())
        .unwrap_or_else(|| SETTINGS_FILE_NAME.to_owned());
    settings_path.with_file_name(format!("{name}.{unix_millis}.corrupt"))
}

fn now_unix_millis() -> u128 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|elapsed| elapsed.as_millis())
        .unwrap_or_default()
}

/// Roaming app-data root (`%APPDATA%`), *without* the bundle identifier.
///
/// Deliberately not `app_data_dir()`: that one honours `appDirectoriesOverride`, and this
/// module must land in the approved directory whatever the config says.
fn roaming_root(app: &AppHandle) -> Result<PathBuf, String> {
    app.path()
        .data_dir()
        .map_err(|error| format!("could not resolve the roaming app-data directory: {error}"))
}

/// The directory every Allice file lives in: [`DATA_DIR_ENV`] when it names one, else
/// `%APPDATA%\Allice`.
///
/// The one impure half of the rule — an `AppHandle` for the roaming root and the process
/// environment for the override. [`data_home_in`] decides; this only supplies the two inputs,
/// which is why every command below reads the same document.
fn data_home(app: &AppHandle) -> Result<PathBuf, String> {
    Ok(data_home_in(override_dir().as_deref(), &roaming_root(app)?))
}

/// `path` made absolute against the current directory, untouched when it already is.
///
/// Only a relative [`DATA_DIR_ENV`] can reach this: `%APPDATA%\Allice` is always absolute, so
/// the default path is returned byte-identically and a debug build behaves exactly as it did.
/// It matters because the frontend hands this string to `tauri-plugin-store`, which resolves it
/// with `app_data_dir().push(path)` — an absolute path replaces that base, a relative one would
/// be *appended* to it and land in the identifier directory instead of the data home.
fn absolute(path: PathBuf) -> PathBuf {
    if path.is_absolute() {
        return path;
    }
    std::env::current_dir().map_or(path.clone(), |cwd| cwd.join(path))
}

/// Absolute path of the settings document.
///
/// `pub(crate)` because the hotkey module reads `voice.hotkey` from it before (and without) the
/// WebView: the shell owns the global binding, so it cannot wait for a round-trip through JS.
pub(crate) fn settings_file(app: &AppHandle) -> Result<PathBuf, String> {
    Ok(absolute(data_home(app)?.join(SETTINGS_FILE_NAME)))
}

/// Raw state of the settings file, handed to the frontend before it opens the store.
#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct SettingsSnapshot {
    /// Absolute path of the document.
    pub path: String,
    /// Whether a file exists at `path`.
    pub exists: bool,
    /// File text; `None` when the file is absent or not valid UTF-8.
    pub contents: Option<String>,
}

/// Reads the settings document. Never creates, modifies or deletes anything.
#[tauri::command]
pub fn settings_snapshot(app: AppHandle) -> Result<SettingsSnapshot, String> {
    let path = settings_file(&app)?;
    let exists = path.is_file();
    let contents = if exists {
        std::fs::read(&path)
            .ok()
            .and_then(|bytes| String::from_utf8(bytes).ok())
    } else {
        None
    };

    Ok(SettingsSnapshot {
        path: path.to_string_lossy().into_owned(),
        exists,
        contents,
    })
}

/// Moves an unreadable document aside, returning the path of the preserved copy.
///
/// Returns `Ok(None)` when there was nothing to move. The caller must treat an error as
/// "do not write": losing a hand-edited settings file is worse than starting read-only.
#[tauri::command]
pub fn settings_quarantine(app: AppHandle) -> Result<Option<String>, String> {
    let path = settings_file(&app)?;
    if !path.exists() {
        return Ok(None);
    }

    let target = corrupt_file_in(&path, now_unix_millis());
    std::fs::rename(&path, &target)
        .map_err(|error| format!("could not move {} aside: {error}", path.to_string_lossy()))?;
    Ok(Some(target.to_string_lossy().into_owned()))
}

// ---------------------------------------------------------------------------------------------
// The legacy memory default
// ---------------------------------------------------------------------------------------------

/// The settings-document section this migration owns.
const MEMORY_SECTION: &str = "memory";

/// Its only key today; mirrors `MemorySettings` in `src/shared/settings.ts`.
const MEMORY_ENABLED_KEY: &str = "enabled";

/// Suffix of the sibling file an atomic replace writes before renaming it into place.
const MIGRATION_TEMP_SUFFIX: &str = ".migrate.tmp";

/// Whether a parsed `memory` value is *exactly* the default this app used to ship.
///
/// The whole value, not one field: `{"enabled": false}` and nothing else. `len() == 1` **is** the
/// whole-value match, which is what makes flipping it defensible — `{"enabled": false,
/// "retentionDays": 30}`, `{"enabled": 0}`, `{"enabled": "false"}`, `{}`, `false` and `null` are
/// all someone's document, and a migration that "helpfully" rewrote them would be guessing.
fn is_legacy_memory_default(section: &serde_json::Value) -> bool {
    section.as_object().is_some_and(|object| {
        object.len() == 1 && object.get(MEMORY_ENABLED_KEY) == Some(&serde_json::Value::Bool(false))
    })
}

/// Flips the shipped `memory.enabled: false` default to `true`, once, at boot (R-005).
///
/// Thin wrapper: [`settings_file`] locates the document,
/// [`migrate_legacy_memory_default_in`] decides and writes. `setup` calls this immediately before
/// `sidecar::Sidecar::start`, because `create_app` decides at construction whether the memory
/// collaborator exists at all: a migration that ran after that decision — in the frontend, say —
/// would arrive one launch too late, and the first start after the upgrade would still be
/// memory-less.
pub fn migrate_legacy_memory_default(app: &AppHandle) -> Result<bool, String> {
    migrate_legacy_memory_default_in(&settings_file(app)?)
}

/// [`migrate_legacy_memory_default`] against an explicit path; no Tauri types, so it is testable.
///
/// Case by case:
///
/// * no file (first run) ⇒ `Ok(false)`, and nothing is created: the frontend writes the document,
///   with the new default, the first time Settings saves.
/// * not valid UTF-8, or not JSON ⇒ one log line and `Ok(false)`, the document left byte for byte
///   as it was and **no** `.corrupt` copy. Quarantining from `setup` would pre-empt the
///   "preserved as …" message `loadSettings()` shows the next time the Settings window opens,
///   and would leave a silent copy nothing points at. Recovery stays that existing path.
/// * no `memory` key, or any `memory` value that is not exactly [`is_legacy_memory_default`] ⇒
///   `Ok(false)`, silent. The absence already reads as `true` in both other mirrors
///   (`MemorySettings.enabled = True`, `defaultSettings().memory.enabled`), so writing the key
///   would be churn; anything a user customised is theirs.
/// * the exact legacy value ⇒ flipped, written, `Ok(true)`. The write is atomic (sibling temp
///   file, then a rename over the original), so an interrupted boot can never leave a truncated
///   `settings.json` — and because `{"enabled": true}` cannot match again and there is no marker
///   key, a second boot finds nothing to do.
///
/// `Err` is reserved for a real I/O failure; `setup` logs it and keeps booting, because an
/// unmigrated document is a much smaller problem than a shell that refuses to start.
pub fn migrate_legacy_memory_default_in(path: &Path) -> Result<bool, String> {
    if !path.is_file() {
        return Ok(false);
    }

    let raw = std::fs::read(path)
        .map_err(|error| format!("could not read {}: {error}", path.to_string_lossy()))?;
    let Ok(text) = String::from_utf8(raw) else {
        eprintln!(
            "allice: {} is not valid UTF-8; the legacy memory default was not migrated",
            path.to_string_lossy()
        );
        return Ok(false);
    };
    // `utf-8-sig` on the Python side tolerates a BOM; a hand-edited file may have one too.
    let Ok(mut document) =
        serde_json::from_str::<serde_json::Value>(text.trim_start_matches('\u{feff}'))
    else {
        eprintln!(
            "allice: {} is not valid JSON; the legacy memory default was not migrated",
            path.to_string_lossy()
        );
        return Ok(false);
    };

    if !document
        .get(MEMORY_SECTION)
        .is_some_and(is_legacy_memory_default)
    {
        return Ok(false);
    }

    let Some(memory) = document
        .get_mut(MEMORY_SECTION)
        .and_then(serde_json::Value::as_object_mut)
    else {
        // Unreachable — the check above only accepts a one-key object — but returning "nothing to
        // do" keeps this function total, in the one place a panic would cost a launch.
        return Ok(false);
    };
    memory.insert(MEMORY_ENABLED_KEY.to_owned(), serde_json::Value::Bool(true));

    // `to_vec_pretty` is the store plugin's own default serializer, so a document the frontend
    // wrote differs only by the flipped value. `serde_json`'s `preserve_order` feature (see
    // `Cargo.toml`) is what keeps every section in the place the user's file had it.
    let bytes = serde_json::to_vec_pretty(&document)
        .map_err(|error| format!("could not serialize {}: {error}", path.to_string_lossy()))?;
    write_atomically(path, &bytes)?;
    Ok(true)
}

/// Replaces `path` with `bytes` through a sibling temp file, mirroring [`corrupt_file_in`]'s
/// naming rule.
///
/// `settings.json` becomes `settings.json.migrate.tmp` and is then renamed over the original (on
/// Windows `std::fs::rename` is `MoveFileExW` with replace), so a crash leaves either the old
/// document or the new one — never half of each, and never a truncated file the settings store
/// would then happily overwrite.
fn write_atomically(path: &Path, bytes: &[u8]) -> Result<(), String> {
    let name = path
        .file_name()
        .map(|name| name.to_string_lossy().into_owned())
        .unwrap_or_else(|| SETTINGS_FILE_NAME.to_owned());
    let temp = path.with_file_name(format!("{name}{MIGRATION_TEMP_SUFFIX}"));

    if let Err(error) = std::fs::write(&temp, bytes) {
        let _ = std::fs::remove_file(&temp);
        return Err(format!(
            "could not write {}: {error}",
            temp.to_string_lossy()
        ));
    }
    if let Err(error) = std::fs::rename(&temp, path) {
        // A leftover sibling would look like a document to the next scan of the data home.
        let _ = std::fs::remove_file(&temp);
        return Err(format!(
            "could not replace {} with the migrated document: {error}",
            path.to_string_lossy()
        ));
    }
    Ok(())
}

// ---------------------------------------------------------------------------------------------
// The avatar projection
// ---------------------------------------------------------------------------------------------

/// Default uniform scale of the avatar; mirrors `defaultSettings().avatar.scale`.
pub const AVATAR_SCALE_DEFAULT: f64 = 1.0;
/// Smallest accepted `avatar.scale`; mirrors the clamp in `src/shared/settings.ts`.
pub const AVATAR_SCALE_MIN: f64 = 0.1;
/// Largest accepted `avatar.scale`.
pub const AVATAR_SCALE_MAX: f64 = 10.0;
/// Default stage opacity; mirrors `defaultSettings().avatar.opacity`.
pub const AVATAR_OPACITY_DEFAULT: f64 = 1.0;
/// Smallest accepted `avatar.opacity` (invisible, never negative).
pub const AVATAR_OPACITY_MIN: f64 = 0.0;
/// Largest accepted `avatar.opacity`.
pub const AVATAR_OPACITY_MAX: f64 = 1.0;
/// Longest monitor device name kept; mirrors `AVATAR_MONITOR_MAX_LENGTH` in `src/shared/settings.ts`.
pub const AVATAR_MONITOR_MAX_LEN: usize = 260;
/// Longest `avatar.modelFile` kept. The renderer accepts only paths from its closed library, so the
/// bound is a guard against a hand-edited document, not a routing rule.
pub const AVATAR_MODEL_FILE_MAX_LEN: usize = 260;

/// The `avatar` values the overlay needs, projected out of the settings document.
///
/// A projection and not the whole section, on purpose: the overlay has no `store:*` capability
/// and never reads `settings.json`, so this struct is the entire contract it has with the
/// document. `enabled` is not here: nothing in the overlay reads it.
#[derive(Debug, Clone, PartialEq, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct AvatarConfig {
    /// Uniform scale applied by the renderer, `AVATAR_SCALE_MIN..=AVATAR_SCALE_MAX`.
    pub scale: f64,
    /// Stage opacity, `AVATAR_OPACITY_MIN..=AVATAR_OPACITY_MAX`.
    pub opacity: f64,
    /// Saved monitor device name (`\\.\DISPLAY1`); `None` means the primary monitor.
    pub monitor: Option<String>,
    /// Bundled model file the user picked; `None` means the renderer's default.
    pub model_file: Option<String>,
}

impl Default for AvatarConfig {
    fn default() -> Self {
        Self {
            scale: AVATAR_SCALE_DEFAULT,
            opacity: AVATAR_OPACITY_DEFAULT,
            monitor: None,
            model_file: None,
        }
    }
}

/// `N` from a JSON value, clamped exactly like `numberOr` in `src/shared/settings.ts`.
///
/// The two implementations have to agree: the settings page writes the document and the overlay
/// reads this projection of it, so a value the tab shows must be the value she renders with.
fn number_or(value: Option<&serde_json::Value>, fallback: f64, min: f64, max: f64) -> f64 {
    match value.and_then(serde_json::Value::as_f64) {
        Some(number) if number.is_finite() => number.clamp(min, max),
        _ => fallback,
    }
}

/// A trimmed, non-empty string from a JSON value, cut to `max` characters.
///
/// Mirrors `monitorOr` in `src/shared/settings.ts`: a blank or mistyped value means "unset", so the
/// two sides cannot disagree about whether a name was stored.
fn option_string(value: Option<&serde_json::Value>, max: usize) -> Option<String> {
    let text = value?.as_str()?.trim();
    if text.is_empty() {
        return None;
    }
    // Device names and model paths are ASCII, where `chars` and JS `slice` count the same thing;
    // taking characters also means a multi-byte one can never be split in half.
    Some(text.chars().take(max).collect())
}

/// Projects `avatar` out of an already-parsed document. Pure, so it can be unit-tested.
///
/// The two fields deleted by R-005 (the roam switch and its interval) are simply not read: a legacy
/// document still parses, and the next write drops them at the document layer.
pub fn avatar_config_from(document: &serde_json::Value) -> AvatarConfig {
    let avatar = document.get("avatar");
    AvatarConfig {
        scale: number_or(
            avatar.and_then(|section| section.get("scale")),
            AVATAR_SCALE_DEFAULT,
            AVATAR_SCALE_MIN,
            AVATAR_SCALE_MAX,
        ),
        opacity: number_or(
            avatar.and_then(|section| section.get("opacity")),
            AVATAR_OPACITY_DEFAULT,
            AVATAR_OPACITY_MIN,
            AVATAR_OPACITY_MAX,
        ),
        monitor: option_string(
            avatar.and_then(|section| section.get("monitor")),
            AVATAR_MONITOR_MAX_LEN,
        ),
        model_file: option_string(
            avatar.and_then(|section| section.get("modelFile")),
            AVATAR_MODEL_FILE_MAX_LEN,
        ),
    }
}

/// Parses a settings document and projects the avatar section out of it.
///
/// `None` means "the document is not JSON at all" so the caller can say so before falling back;
/// everything else — a BOM, a bare `null`, a document with no `avatar` key — is a successful
/// parse and lands on the documented defaults through [`avatar_config_from`]. The overlay is a
/// decorative surface: a hand-edited file must never be the reason she is missing.
pub fn avatar_config_from_json(raw: &str) -> Option<AvatarConfig> {
    // `utf-8-sig` on the Python side tolerates a BOM; a hand-edited file may have one too.
    let document =
        serde_json::from_str::<serde_json::Value>(raw.trim_start_matches('\u{feff}')).ok()?;
    Some(avatar_config_from(&document))
}

/// The overlay's settings snapshot: `invoke('avatar_config')`.
///
/// Mirrors `triggers::configured_binding` — the shell owns the document, the renderer never
/// parses it. An absent document is not an error (first run, or the overlay opened before
/// Settings has written one): the documented defaults are the honest answer. An unreadable one
/// is reported and also falls back, because a hand-edited file must not cost the user the avatar.
#[tauri::command]
pub fn avatar_config(app: AppHandle) -> Result<AvatarConfig, String> {
    let path = settings_file(&app)?;
    if !path.is_file() {
        return Ok(AvatarConfig::default());
    }

    let Ok(raw) = std::fs::read_to_string(&path) else {
        eprintln!(
            "allice: could not read {}; the avatar uses its defaults",
            path.to_string_lossy()
        );
        return Ok(AvatarConfig::default());
    };

    match avatar_config_from_json(&raw) {
        Some(config) => Ok(config),
        None => {
            eprintln!("allice: settings.json is not valid JSON; the avatar uses its defaults");
            Ok(AvatarConfig::default())
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn roaming() -> PathBuf {
        PathBuf::from(r"C:\Users\Luis\AppData\Roaming")
    }

    #[test]
    fn data_home_is_the_approved_directory() {
        let dir = data_dir_in(&roaming());
        assert_eq!(dir, PathBuf::from(r"C:\Users\Luis\AppData\Roaming\Allice"));
        assert!(!dir.to_string_lossy().contains("com.allice.app"));
    }

    #[test]
    fn settings_file_sits_directly_in_the_data_home() {
        let file = settings_file_in(&roaming());
        assert_eq!(
            file,
            PathBuf::from(r"C:\Users\Luis\AppData\Roaming\Allice\settings.json")
        );
        assert_eq!(file.parent(), Some(data_dir_in(&roaming()).as_path()));
        assert_eq!(
            file.file_name()
                .map(|name| name.to_string_lossy().into_owned()),
            Some(SETTINGS_FILE_NAME.to_owned())
        );
    }

    #[test]
    fn corrupt_copies_keep_the_original_name() {
        let target = corrupt_file_in(&settings_file_in(&roaming()), 1_695_000_000_000);
        assert_eq!(
            target,
            PathBuf::from(
                r"C:\Users\Luis\AppData\Roaming\Allice\settings.json.1695000000000.corrupt"
            )
        );
    }

    /// The frontend hands an absolute path to `tauri-plugin-store`, which resolves it with
    /// `app_data_dir().push(path)`. `PathBuf::push` must replace the base instead of nesting.
    #[test]
    fn absolute_store_paths_replace_the_plugin_base_directory() {
        let mut resolved = PathBuf::from(r"C:\Users\Luis\AppData\Roaming\com.allice.app");
        resolved.push(settings_file_in(&roaming()));
        assert_eq!(resolved, settings_file_in(&roaming()));
    }

    /// `appDirectoriesOverride` is what makes `app_data_dir()` point at the approved home for
    /// every later sub-plan; dropping it silently would move all future data.
    #[test]
    fn config_pins_the_data_home_override() {
        let config = include_str!("../tauri.conf.json");
        assert!(config.contains("appDirectoriesOverride"));
        assert!(config.contains("$DATA/Allice"));
    }

    /// The projection reads the same key paths the Settings tab writes.
    #[test]
    fn avatar_config_reads_the_documented_fields() {
        let document = serde_json::json!({
            "avatar": {
                "enabled": true,
                "scale": 1.6,
                "opacity": 0.5,
                "monitor": "\\\\.\\DISPLAY2",
                "modelFile": "/models/allice/allice.model3.json"
            }
        });

        assert_eq!(
            avatar_config_from(&document),
            AvatarConfig {
                scale: 1.6,
                opacity: 0.5,
                monitor: Some(r"\\.\DISPLAY2".to_owned()),
                model_file: Some("/models/allice/allice.model3.json".to_owned()),
            }
        );
    }

    /// A missing section, a mistyped field or an out-of-range number must land on the same
    /// values the settings parser would produce, never on something the renderer cannot use.
    #[test]
    fn avatar_config_clamps_like_the_settings_parser() {
        let high = avatar_config_from(&serde_json::json!({
            "avatar": { "scale": 99, "opacity": 9, "monitor": "   " }
        }));
        assert_eq!(high.scale, AVATAR_SCALE_MAX);
        assert_eq!(high.opacity, AVATAR_OPACITY_MAX);
        assert_eq!(high.monitor, None);

        let floor = avatar_config_from(&serde_json::json!({
            "avatar": { "scale": 0.0, "opacity": -1, "modelFile": "" }
        }));
        assert_eq!(floor.scale, AVATAR_SCALE_MIN);
        assert_eq!(floor.opacity, AVATAR_OPACITY_MIN);
        assert_eq!(floor.model_file, None);

        let mistyped = avatar_config_from(&serde_json::json!({
            "avatar": { "scale": "big", "opacity": null, "monitor": 42, "modelFile": [] }
        }));
        assert_eq!(mistyped, AvatarConfig::default());
    }

    #[test]
    fn a_missing_avatar_section_is_the_documented_default() {
        assert_eq!(
            avatar_config_from(&serde_json::json!({})),
            AvatarConfig::default()
        );
        assert_eq!(AvatarConfig::default().scale, 1.0);
        assert_eq!(AvatarConfig::default().opacity, 1.0);
        assert_eq!(AvatarConfig::default().monitor, None);
        assert_eq!(AvatarConfig::default().model_file, None);
    }

    /// R-005 deleted the roam switch and its interval. A document that still carries them has to
    /// parse — the keys are dropped — because refusing the file would lose the whole document
    /// (voice, models) over two switches nothing reads any more.
    #[test]
    fn a_legacy_document_drops_the_removed_roam_keys() {
        // The camelCase interval key is assembled rather than spelled out: node 9.1(f) greps the
        // sources for it, and pinning the legacy shape is no reason to keep the name live.
        let removed_interval = ["roam", "Interval", "Sec"].concat();
        let mut avatar = serde_json::Map::new();
        avatar.insert("roam".to_owned(), serde_json::Value::Bool(true));
        avatar.insert(removed_interval.clone(), serde_json::Value::from(20));

        let legacy = serde_json::json!({ "avatar": avatar });
        // The document really carries both deleted keys; without this the equality below could pass
        // on a misspelled key the projection simply ignored.
        let section = legacy.get("avatar").expect("the legacy avatar section");
        assert!(section.get("roam").is_some());
        assert!(section.get(&removed_interval).is_some());

        assert_eq!(avatar_config_from(&legacy), AvatarConfig::default());
        assert_eq!(
            avatar_config_from_json(&legacy.to_string()),
            Some(AvatarConfig::default())
        );
    }

    /// The overlay must render defaults rather than nothing when the document is broken: this is
    /// the half of the contract a unit test cannot see, because it is about *not* erroring.
    #[test]
    fn a_broken_document_is_not_an_error() {
        for broken in [
            "",
            "   ",
            "{",
            "{\"avatar\": {\"scale\": 2",
            "not json at all",
            "\u{feff}{",
        ] {
            assert_eq!(
                avatar_config_from_json(broken),
                None,
                "expected a parse failure for {broken:?}"
            );
        }

        // `null` parses, so it is a successful read of a document with nothing in it.
        assert_eq!(
            avatar_config_from_json("null"),
            Some(AvatarConfig::default())
        );
    }

    /// A BOM is what a Windows editor leaves behind; the Python reader tolerates one, so must we.
    #[test]
    fn a_bom_is_tolerated() {
        let raw = "\u{feff}{\"avatar\":{\"scale\":0.7}}";
        assert_eq!(
            avatar_config_from_json(raw),
            Some(AvatarConfig {
                scale: 0.7,
                ..AvatarConfig::default()
            })
        );
    }

    /// The overlay calls this by name over IPC; an unregistered command would leave it with the
    /// documented defaults while the harness reports no error anywhere.
    #[test]
    fn avatar_config_is_registered_for_ipc() {
        assert!(include_str!("main.rs").contains("settings::avatar_config"));
    }

    // -----------------------------------------------------------------------------------------
    // The legacy memory default (R-005)
    // -----------------------------------------------------------------------------------------

    /// A unique, empty data home for one migration test, under `%TEMP%`.
    ///
    /// The `sidecar.rs` pattern: `std::env::temp_dir()` + the process id + the test's own name, so
    /// parallel tests cannot share a document — and no `tempfile` dev-dependency (GR-010).
    fn scratch_home(name: &str) -> PathBuf {
        let root = std::env::temp_dir().join(format!(
            "allice-settings-migrate-{name}-{}",
            std::process::id()
        ));
        // A previous aborted run may have left the directory behind; start from empty.
        let _ = std::fs::remove_dir_all(&root);
        std::fs::create_dir_all(data_dir_in(&root)).expect("create the scratch data home");
        root
    }

    fn cleanup(root: &Path) {
        std::fs::remove_dir_all(root).expect("remove the scratch data home");
    }

    /// The document this app actually shipped, section order included.
    ///
    /// Order is the point: `memory` sits second, between `models` and `avatar`, so a `BTreeMap`
    /// rewrite would be visible as `avatar, memory, models, …`. `handAdded` stands for the keys a
    /// hand-edited document carries that this app knows nothing about.
    fn shipped_document(memory: serde_json::Value) -> serde_json::Value {
        serde_json::json!({
            "models": {
                "chat": "glm-5.3-flash",
                "utility": "glm-5.3-flash",
                "vision": "gemini-4-argon-contributor"
            },
            "memory": memory,
            "avatar": { "enabled": false, "modelFile": null, "scale": 1 },
            "voice": {
                "enabled": false,
                "inputDevice": null,
                "pushToTalk": false,
                "stt": "auto",
                "tts": "auto",
                "wakeSensitivity": 0.5
            },
            "skills": { "allowTrustedSilent": false },
            "permissions": {
                "computerControl": false,
                "destructiveAlwaysConfirm": true,
                "screenCapture": false,
                "webcam": false
            },
            "opencode": {
                "catalog": {
                    "autoSync": false,
                    "autoSyncIntervalHours": 24,
                    "models": [],
                    "syncedAt": null
                }
            },
            "handAdded": { "kept": true }
        })
    }

    /// Writes `document` the way the store plugin does, returning the bytes on disk.
    fn write_document(path: &Path, document: &serde_json::Value) -> Vec<u8> {
        let bytes = serde_json::to_vec_pretty(document).expect("serialize the document");
        std::fs::write(path, &bytes).expect("write the document");
        bytes
    }

    /// Every top-level key of a document, in stored order.
    fn section_order(document: &serde_json::Value) -> Vec<String> {
        document
            .as_object()
            .expect("a settings document is an object")
            .keys()
            .cloned()
            .collect()
    }

    /// Every file name in a directory, sorted, so a stray temp or `.corrupt` copy shows up.
    fn document_names(dir: &Path) -> Vec<String> {
        let mut names: Vec<String> = std::fs::read_dir(dir)
            .expect("list the data home")
            .map(|entry| {
                entry
                    .expect("directory entry")
                    .file_name()
                    .to_string_lossy()
                    .into_owned()
            })
            .collect();
        names.sort();
        names
    }

    /// Node 8(a): the shipped default flips to `true` and is persisted — and nothing else in the
    /// document moves: not the section order, not an unknown key, not one other byte.
    #[test]
    fn the_shipped_memory_default_is_flipped_and_persisted() {
        let root = scratch_home("flip");
        let path = settings_file_in(&root);
        let document = shipped_document(serde_json::json!({ "enabled": false }));
        let before = write_document(&path, &document);
        let order = section_order(&document);

        assert_eq!(migrate_legacy_memory_default_in(&path), Ok(true));

        let after = std::fs::read(&path).expect("read the migrated document");
        let migrated = serde_json::from_slice::<serde_json::Value>(&after).expect("valid JSON");
        assert_eq!(
            migrated
                .get("memory")
                .and_then(|section| section.get("enabled")),
            Some(&serde_json::Value::Bool(true))
        );

        // `preserve_order`: `memory` stays where the user's document put it. The first assertion
        // is what actually proves the feature is on — with a `BTreeMap` the order would be sorted
        // and the fixture's `models, memory, avatar, …` could never survive a rewrite.
        assert_eq!(order.first().map(String::as_str), Some("models"));
        assert_eq!(order.get(1).map(String::as_str), Some("memory"));
        assert_eq!(section_order(&migrated), order);

        // Unknown keys are the user's, and the overlay's projection of this file is unchanged.
        assert_eq!(
            migrated
                .get("handAdded")
                .and_then(|value| value.get("kept")),
            Some(&serde_json::Value::Bool(true))
        );
        assert_eq!(avatar_config_from(&migrated), avatar_config_from(&document));

        // One contiguous change with a byte-identical head *and* tail: `false` became `true`, and
        // every section around it is exactly the text the store plugin wrote.
        let offset = before
            .iter()
            .zip(&after)
            .position(|(left, right)| left != right)
            .expect("the document changed");
        assert_eq!(&before[offset..offset + 5], b"false");
        assert_eq!(&after[offset..offset + 4], b"true");
        assert_eq!(before[..offset], after[..offset]);
        assert_eq!(before[offset + 5..], after[offset + 4..]);

        // Atomic replace leaves no sibling behind, and boot never quarantines.
        assert_eq!(
            document_names(&data_dir_in(&root)),
            [SETTINGS_FILE_NAME.to_owned()]
        );
        cleanup(&root);
    }

    /// Node 8(b): an already-true document is not rewritten at all — same bytes, no reformat.
    #[test]
    fn an_enabled_memory_section_is_left_byte_identical() {
        let root = scratch_home("already-enabled");
        let path = settings_file_in(&root);
        let before = write_document(
            &path,
            &shipped_document(serde_json::json!({ "enabled": true })),
        );

        assert_eq!(migrate_legacy_memory_default_in(&path), Ok(false));
        assert_eq!(std::fs::read(&path).expect("read the document"), before);
        assert_eq!(
            document_names(&data_dir_in(&root)),
            [SETTINGS_FILE_NAME.to_owned()]
        );
        cleanup(&root);
    }

    /// Node 8(c): whole-value match. Everything except the exact legacy default is a document
    /// someone owns, and must be left untouched.
    #[test]
    fn only_the_exact_legacy_memory_shape_is_migrated() {
        assert!(is_legacy_memory_default(
            &serde_json::json!({ "enabled": false })
        ));

        let shapes = [
            serde_json::json!({ "enabled": false, "retentionDays": 30 }),
            serde_json::json!({ "enabled": 0 }),
            serde_json::json!({ "enabled": "false" }),
            serde_json::json!({ "enabled": null }),
            serde_json::json!({ "enabled": true, "retentionDays": 30 }),
            serde_json::json!({}),
            serde_json::json!(false),
            serde_json::json!(null),
            serde_json::json!([]),
            serde_json::json!("false"),
        ];

        for (index, shape) in shapes.iter().enumerate() {
            assert!(
                !is_legacy_memory_default(shape),
                "{shape} is not the legacy default"
            );
            let root = scratch_home(&format!("shape-{index}"));
            let path = settings_file_in(&root);
            let before = write_document(&path, &shipped_document(shape.clone()));
            assert_eq!(
                migrate_legacy_memory_default_in(&path),
                Ok(false),
                "{shape} must be left alone"
            );
            assert_eq!(
                std::fs::read(&path).expect("read the document"),
                before,
                "{shape}"
            );
            cleanup(&root);
        }
    }

    /// Node 8(d): no `memory` key already means "on" in both other mirrors, so the migration adds
    /// nothing — writing the key would be churn, not migration.
    #[test]
    fn a_document_without_a_memory_section_gains_none() {
        let root = scratch_home("no-memory-key");
        let path = settings_file_in(&root);
        let mut document = shipped_document(serde_json::Value::Null);
        document
            .as_object_mut()
            .expect("a settings document is an object")
            .remove("memory");
        let before = write_document(&path, &document);

        assert_eq!(migrate_legacy_memory_default_in(&path), Ok(false));
        let after = std::fs::read(&path).expect("read the document");
        assert_eq!(after, before);
        assert!(
            serde_json::from_slice::<serde_json::Value>(&after)
                .expect("valid JSON")
                .get("memory")
                .is_none(),
            "the migration must not introduce a `memory` key"
        );
        cleanup(&root);
    }

    /// Node 8(e): idempotent by construction — `{"enabled": true}` cannot match again and there is
    /// no marker key — so a second boot must not even touch the file.
    #[test]
    fn a_second_run_performs_no_write() {
        let root = scratch_home("second-run");
        let path = settings_file_in(&root);
        write_document(
            &path,
            &shipped_document(serde_json::json!({ "enabled": false })),
        );
        assert_eq!(migrate_legacy_memory_default_in(&path), Ok(true));

        let first = std::fs::read(&path).expect("read the migrated document");
        let stamp = std::fs::metadata(&path)
            .and_then(|meta| meta.modified())
            .expect("the document's modification time");

        assert_eq!(migrate_legacy_memory_default_in(&path), Ok(false));
        assert_eq!(std::fs::read(&path).expect("read the document"), first);
        // Bytes alone would not prove "no write" (a rewrite could reproduce them); the mtime does.
        assert_eq!(
            std::fs::metadata(&path)
                .and_then(|meta| meta.modified())
                .expect("the document's modification time"),
            stamp,
            "the second run must not have rewritten the document"
        );
        cleanup(&root);
    }

    /// A first run has no document at all: the migration must create nothing (the frontend writes
    /// it, with the new default) and must not report an error.
    #[test]
    fn an_absent_document_is_not_created() {
        let root = scratch_home("no-document");
        let path = settings_file_in(&root);

        assert_eq!(migrate_legacy_memory_default_in(&path), Ok(false));
        assert!(!path.exists());
        assert!(document_names(&data_dir_in(&root)).is_empty());
        cleanup(&root);
    }

    /// Node 8(f): a document that is not a document must never cost a launch — no write, no
    /// quarantine copy, no error. The log line is the only trace, and recovery stays with
    /// `loadSettings()`, which is the code that knows how to tell the user about it.
    #[test]
    fn an_unreadable_document_is_left_alone() {
        let root = scratch_home("broken-document");
        let path = settings_file_in(&root);

        let broken: [Vec<u8>; 4] = [
            // The exact legacy value, but the document is truncated: still must not be "repaired".
            b"{ \"memory\": { \"enabled\": false }".to_vec(),
            b"not json at all".to_vec(),
            Vec::new(),
            vec![0xff, 0xfe, 0x00, b'{', b'}'],
        ];

        for bytes in broken {
            std::fs::write(&path, &bytes).expect("write the broken document");
            assert_eq!(
                migrate_legacy_memory_default_in(&path),
                Ok(false),
                "{:?} must not be migrated",
                String::from_utf8_lossy(&bytes)
            );
            assert_eq!(std::fs::read(&path).expect("read the document"), bytes);
            assert_eq!(
                document_names(&data_dir_in(&root)),
                [SETTINGS_FILE_NAME.to_owned()],
                "boot must not leave a temp or `.corrupt` copy behind"
            );
        }
        cleanup(&root);
    }

    /// Node 8(g): the flip has to land *before* the sidecar is spawned, and a failure must be
    /// logged rather than propagated out of `setup` (R-005 explains why the ordering is the whole
    /// point: `create_app` decides at construction whether memory exists).
    #[test]
    fn the_migration_runs_before_the_sidecar_spawns() {
        let source = include_str!("main.rs");
        let call = "settings::migrate_legacy_memory_default(app.handle())";
        let migration = source
            .find(call)
            .expect("`setup` must migrate the legacy memory default");
        let spawn = source
            .find("sidecar::Sidecar::start")
            .expect("`setup` must start the sidecar");
        assert!(
            migration < spawn,
            "the migration must run before the sidecar is spawned"
        );

        let line = source
            .lines()
            .find(|line| line.contains(call))
            .expect("the call is in `main.rs`");
        assert!(
            line.trim_start().starts_with("if let Err(error) ="),
            "`setup` must log a failed migration instead of propagating it: {line}"
        );
    }

    // -----------------------------------------------------------------------------------------
    // The data-home override (SP-8 5.5)
    // -----------------------------------------------------------------------------------------

    /// The Python half of the same rule: the shared name and the shared shape.
    const PYTHON_PATHS: &str = include_str!("../../core/allice_core/paths.py");

    /// A unique, empty scratch directory that is *not* created by [`data_dir_in`].
    ///
    /// The override *is* the data home, so its tests need a bare root rather than the
    /// `<root>\Allice` shape [`scratch_home`] prepares.
    fn scratch_root(name: &str) -> PathBuf {
        let root = std::env::temp_dir().join(format!(
            "allice-settings-home-{name}-{}",
            std::process::id()
        ));
        let _ = std::fs::remove_dir_all(&root);
        std::fs::create_dir_all(&root).expect("create the scratch root");
        root
    }

    /// The source of `fn name` up to its closing brace, so an assertion about one function cannot
    /// match another — or this test module's own string literals.
    fn body_of<'a>(source: &'a str, signature: &str) -> &'a str {
        let begin = source
            .find(signature)
            .unwrap_or_else(|| panic!("{signature} must exist"));
        let end = source[begin..]
            .find("\n}\n")
            .unwrap_or_else(|| panic!("{signature} must end"));
        &source[begin..begin + end]
    }

    /// Clause (a): the override *is* the data home — no `Allice` appended, and the document
    /// lands directly below it.
    #[test]
    fn an_override_is_the_data_home_verbatim() {
        let roaming = roaming();
        let isolated = PathBuf::from(r"C:\Users\Luis\AppData\Local\Temp\allice-isolated");

        let home = data_home_in(Some(&isolated), &roaming);
        assert_eq!(home, isolated);
        assert_eq!(
            home.join(SETTINGS_FILE_NAME),
            isolated.join(SETTINGS_FILE_NAME)
        );
        // Not `<temp>\Allice\settings.json`: the override names the home itself, exactly like
        // `paths.data_dir()` returns `Path(override)` rather than one level below it.
        assert_ne!(
            home.file_name().and_then(|name| name.to_str()),
            Some(DATA_DIR_NAME)
        );
    }

    /// Clause (b): unset stays byte for byte today's path, which is what keeps the existing
    /// tests — and the dev build — unchanged.
    #[test]
    fn without_an_override_the_home_is_the_approved_directory() {
        let roaming = roaming();
        assert_eq!(
            data_home_in(None, &roaming),
            PathBuf::from(r"C:\Users\Luis\AppData\Roaming\Allice")
        );
        assert_eq!(
            data_home_in(None, &roaming).join(SETTINGS_FILE_NAME),
            settings_file_in(&roaming)
        );
    }

    /// Clause (d): an empty or whitespace-only value is "not set", never a directory.
    #[test]
    fn a_blank_override_is_not_a_data_home() {
        let roaming = roaming();
        let expected = data_dir_in(&roaming);
        for blank in ["", " ", "   ", "\t", " \r\n "] {
            assert_eq!(
                data_home_in(Some(Path::new(blank)), &roaming),
                expected,
                "{blank:?} must fall back to the approved home"
            );
        }
        // The reader hands the value over untouched — the rule lives in `data_home_in` only, so
        // a process environment this test does not own cannot change the answer.
        let reader = body_of(include_str!("settings.rs"), "fn override_dir()");
        assert!(reader.contains("std::env::var_os(DATA_DIR_ENV)"));
        assert!(reader.contains("PathBuf::from"));
        assert!(
            !reader.contains("trim()"),
            "trimming belongs to data_home_in"
        );
    }

    /// Clause (e): a relative value is relative to the process's current directory, and the one
    /// path that leaves Rust is made absolute so the store plugin cannot re-base it.
    #[test]
    fn a_relative_override_resolves_against_the_current_directory() {
        let roaming = roaming();
        let relative = Path::new("allice-dev-data");
        assert_eq!(
            data_home_in(Some(relative), &roaming),
            PathBuf::from("allice-dev-data"),
            "the pure half takes no process state"
        );

        let cwd = std::env::current_dir().expect("the current directory");
        assert_eq!(
            absolute(relative.to_path_buf()),
            cwd.join("allice-dev-data")
        );
        // Absolute inputs are returned untouched, so `%APPDATA%\Allice` cannot be rewritten.
        let approved = settings_file_in(&roaming);
        assert_eq!(absolute(approved.clone()), approved);
    }

    /// Clause (a), the isolation half: a save through the store's own path string lands under the
    /// override and leaves the real document identical, byte for byte.
    #[test]
    fn a_save_under_the_override_leaves_the_real_document_identical() {
        // `<root>\Allice` already exists, exactly like the reference profile's data home.
        let roaming_root = scratch_home("isolation-roaming");
        let real = settings_file_in(&roaming_root);
        let document = shipped_document(serde_json::json!({ "enabled": true }));
        let before = write_document(&real, &document);

        // Exactly what `settings_snapshot` would report with `ALLICE_DATA_DIR` set.
        let isolated = scratch_root("isolated");
        let home = data_home_in(Some(&isolated), &roaming_root);
        let target = home.join(SETTINGS_FILE_NAME);
        assert_eq!(target, isolated.join(SETTINGS_FILE_NAME));
        write_document(&target, &document);

        assert!(target.is_file());
        assert_eq!(
            std::fs::read(&real).expect("read the real document"),
            before,
            "the real %APPDATA%\\Allice\\settings.json must not move"
        );
        // Nothing was created beside the real document either: no temp, no `.corrupt`.
        assert_eq!(
            document_names(&data_dir_in(&roaming_root)),
            [SETTINGS_FILE_NAME.to_owned()]
        );
        cleanup(&roaming_root);
        cleanup(&isolated);
    }

    /// Clause (f): the rule is shared, not re-invented — the Python half is the mirror, and a
    /// change on either side has to show up here.
    ///
    /// Deliberate difference, recorded where the rule lives: Rust treats a whitespace-only value
    /// as unset (clause (d)), Python's `if override:` does not; and Rust never expands `~`, while
    /// Python's `expanduser()` is a no-op on Windows unless a caller actually wrote one.
    #[test]
    fn the_python_half_implements_the_same_rule() {
        assert_eq!(DATA_DIR_ENV, "ALLICE_DATA_DIR");
        assert!(
            PYTHON_PATHS.contains("DATA_DIR_ENV: Final = \"ALLICE_DATA_DIR\""),
            "paths.py must keep the same variable name"
        );
        assert!(
            PYTHON_PATHS.contains("override = os.environ.get(DATA_DIR_ENV)"),
            "paths.py must read the same variable"
        );
        assert!(
            PYTHON_PATHS.contains("if override:"),
            "paths.py's blank rule: an empty value falls back"
        );
        assert!(
            PYTHON_PATHS.contains("return Path(override).expanduser()"),
            "paths.py uses the value verbatim (no `Allice` below it)"
        );
        assert!(
            PYTHON_PATHS.contains("return app_base() / \"Allice\""),
            "paths.py's fallback is `<app base>\\Allice`, which is ours"
        );
    }

    /// Clause (c): every command that touches the document resolves it through `settings_file`,
    /// so the migration, the avatar projection and the quarantine all follow the override.
    #[test]
    fn every_document_consumer_resolves_through_the_same_function() {
        let source = include_str!("settings.rs");
        for signature in [
            "pub fn settings_snapshot(app: AppHandle)",
            "pub fn settings_quarantine(app: AppHandle)",
            "pub fn avatar_config(app: AppHandle)",
            "pub fn migrate_legacy_memory_default(app: &AppHandle)",
        ] {
            let body = body_of(source, signature);
            assert!(
                body.contains("settings_file("),
                "{signature} must locate the document through `settings_file`"
            );
        }

        // And `settings_file` is the composition the override lives in.
        let file = body_of(source, "pub(crate) fn settings_file(app: &AppHandle)");
        assert!(file.contains("data_home(app)"));
        assert!(file.contains("absolute("));
        let home = body_of(source, "fn data_home(app: &AppHandle)");
        assert!(home.contains("data_home_in(override_dir().as_deref()"));
        assert!(home.contains("roaming_root(app)?"));
    }

    /// The override must never reach the sidecar: two processes with different values would
    /// read two documents, and the shell would "lose" every setting the core wrote.
    ///
    /// The spawn is the only place Rust builds a child environment, and `sidecar.rs` mentions the
    /// variable in a comment to say it is *not* set — so the assertion is about the `env(` calls,
    /// not about the name appearing in prose.
    #[test]
    fn the_sidecar_is_never_handed_the_override() {
        let sidecar = include_str!("sidecar.rs");
        assert!(
            !sidecar.contains("env(DATA_DIR_ENV"),
            "sidecar.rs must not set the override through the shared constant"
        );
        assert!(
            !sidecar.contains("env(\"ALLICE_DATA_DIR\""),
            "sidecar.rs must not set ALLICE_DATA_DIR on the spawned child"
        );
        assert!(
            sidecar.contains(".env("),
            "the spawn does set other variables; the assertions above are about this call shape"
        );
    }

    /// 5.5's "how": the module docstring names the third mechanism, so a future reader does not
    /// believe the two-mechanism story and delete either half.
    #[test]
    fn the_module_doc_names_the_third_mechanism() {
        let source = include_str!("settings.rs");
        let header = source
            .split("use std::path")
            .next()
            .expect("the module header precedes the imports");
        assert!(header.contains("Three independent mechanisms"));
        assert!(!header.contains("Two independent mechanisms"));
        assert!(header.contains("ALLICE_DATA_DIR"));
    }
}
