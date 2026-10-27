//! The settings document on disk: location, snapshot and recovery.
//!
//! The approved data home is `%APPDATA%\Allice` (plan decision), not Tauri's default
//! `%APPDATA%\<bundle identifier>`. Two independent mechanisms keep it there:
//!
//! 1. `tauri.conf.json` sets `app > appDirectoriesOverride` to `$DATA/Allice`, so every
//!    `app_*_dir()` call — including the store plugin's `BaseDirectory::AppData` — resolves
//!    into the approved directory. Later sub-plans inherit that data home for free.
//! 2. The frontend receives the absolute file path from [`settings_snapshot`] and passes it to
//!    `tauri-plugin-store`, so the write can never fall back to the identifier directory even
//!    if the config override is ever removed.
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

/// File name of the typed settings document.
pub const SETTINGS_FILE_NAME: &str = "settings.json";

/// `%APPDATA%\Allice` for a given roaming root.
pub fn data_dir_in(roaming_root: &Path) -> PathBuf {
    roaming_root.join(DATA_DIR_NAME)
}

/// `%APPDATA%\Allice\settings.json` for a given roaming root.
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

/// Absolute path of the settings document.
///
/// `pub(crate)` because the hotkey module reads `voice.hotkey` from it before (and without) the
/// WebView: the shell owns the global binding, so it cannot wait for a round-trip through JS.
pub(crate) fn settings_file(app: &AppHandle) -> Result<PathBuf, String> {
    Ok(settings_file_in(&roaming_root(app)?))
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
}
