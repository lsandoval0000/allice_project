# PRP: Base de compilación macOS (Rust compila, deps Python, ruta de settings, cierre del sidecar)

> **Version:** 1.0
> **Created:** 2026-10-27
> **Status:** In Progress — código hecho; faltan las comprobaciones manuales (ver `.aiw/worklogs/macos-port.md`)
> **Sub-plan:** none (port macOS, rama `dev_o`) — precede a SP-8
> **Layers touched:** [ ] Frontend (TS) · [x] Rust shell (`src-tauri/`) · [x] Python core (`core/`)

---

## Goal

En un Mac Apple Silicon (macOS 26, arm64), `pnpm tauri dev` arranca Allice: el shell Rust
compila, `uv sync` instala el core, el chip de estado llega a `backend: connected` y el chat
responde. Shell y core leen **el mismo** `settings.json`. Al salir de Allice no queda ningún
proceso `uv`/`python` huérfano. **Windows sigue comportándose exactamente igual.**

Fuera de alcance (PRPs posteriores): voz acelerada en Mac (Metal/CoreML/mlx), permisos TCC
(micrófono, Accesibilidad), overlay transparente (`macOSPrivateApi`), equivalente macOS del
"caret restore", iconos `.icns`, empaquetado `.app`.

## Why

- Es el paso mínimo para poder desarrollar y probar Allice en macOS.
- Hoy fallan dos cosas de forma verificada en esta máquina (2026-10-27):
  - `cargo check` → 6 errores, todos en `src-tauri/src/windows.rs` (`windows_sys` sin cfg + `WebviewWindow::hwnd()`).
  - `uv sync` → `onnxruntime-gpu==1.26.0` no tiene wheel para `macosx_26_0_arm64`.
- Y hay un bug latente: Tauri guarda settings en `~/Library/Application Support/Allice/`, el core
  Python los busca en `~/.config/Allice/` → el selector de modelo no tendría efecto.

## What

### Success Criteria

- [ ] `cargo check`, `cargo clippy --all-targets -- -D warnings` y `cargo test` pasan en macOS.
- [ ] El código Win32 queda tras `#[cfg(windows)]` sin cambiar su comportamiento (revisión de diff: solo movimiento + cfg; ninguna línea de lógica Win32 modificada).
- [ ] `cd core && uv sync` funciona en macOS arm64; el `uv.lock` sigue resolviendo `onnxruntime-gpu` + wheels `nvidia-*` en `win_amd64`.
- [ ] `uv run ruff check .`, `uv run mypy .`, `uv run pytest -q` pasan en macOS.
- [ ] En macOS el core resuelve `~/Library/Application Support/Allice/settings.json`, la misma ruta que `settings_snapshot` del shell. En Windows sigue siendo `%APPDATA%\Allice\settings.json`.
- [ ] En macOS, Quit desde la bandeja (y cerrar con Ctrl+C `pnpm tauri dev`) no deja procesos: `pgrep -fl allice_core` vacío.
- [ ] Un crash simulado (`kill -9` al python) sigue provocando reinicio del supervisor en macOS.
- [ ] Gates TS sin cambios (`pnpm lint`, `pnpm typecheck`, `pnpm test`).

---

## All Needed Context

### Documentation & References

```yaml
- file: README.md
  why: Arquitectura, contrato IPC, "Known limitations", tabla de quality gates
- file: .aiw/global-plan.md
  why: GR-001..GR-006 vinculantes (opencode-go only, audio local, Live2D, sin wake word)
- file: src-tauri/src/windows.rs
  why: Todo el código Win32 a aislar (ver mapa abajo)
- file: src-tauri/src/sidecar.rs
  why: spawn(), Job (mod job, cfg(windows)), abandon(), kill_tree_fallback(), Drop del proceso
- file: src-tauri/src/settings.rs
  why: roaming_root() = app.path().data_dir() → en macOS ~/Library/Application Support
- file: src-tauri/Cargo.toml
  why: windows-sys ya está en [target.'cfg(windows)'.dependencies]
- file: core/pyproject.toml
  why: deps GPU, [tool.uv] exclude-dependencies = ["onnxruntime"]
- file: core/allice_core/config.py # settings_path(), línea ~219
- file: core/allice_core/voice/assets.py # _app_base(), línea ~132 (misma lógica duplicada)
- file: core/tests/test_entrypoint.py
  why: Aísla settings con APPDATA + XDG_CONFIG_HOME → hay que darle una vía hermética en macOS
- file: core/allice_core/voice/tts.py
  why: KOKORO_PROVIDERS ya cae a CPUExecutionProvider; no requiere cambios aquí

- url: https://docs.astral.sh/uv/reference/settings/#override-dependencies
  why: Sustituir el requisito transitivo de onnxruntime con marcador de plataforma
- url: https://docs.astral.sh/uv/reference/settings/#required-environments
  why: Obligar a que el lock tenga wheels para darwin-arm64 y win-amd64
- url: https://docs.astral.sh/uv/concepts/resolution/#platform-markers
- url: https://doc.rust-lang.org/std/os/unix/process/trait.CommandExt.html#tymethod.process_group
  why: Command::process_group(0) (estable desde Rust 1.64) — sin unsafe pre_exec
- url: https://docs.rs/libc/latest/libc/fn.killpg.html
- url: https://v2.tauri.app/reference/javascript/api/namespacepath/#datadir
  why: dataDir = ~/Library/Application Support en macOS
```

### Mapa de `windows.rs` (qué es Win32 y qué no)

```text
PORTABLE (se queda igual): CHAT/SETTINGS/OVERLAY consts, show_chat, open_settings_window,
  create_or_focus_settings, focus_existing_settings, bring_to_front, open_overlay_window,
  create_or_focus_overlay (salvo su llamada a caret_target), restore_click_through,
  SETTINGS_PENDING/OVERLAY_PENDING/DRAG_GENERATION, OVERLAY_DRAG_SECS, tests.

WIN32 (aislar): imports windows_sys (l.12-19), OVERLAY_FRAME_BITS/EDGE_BITS (l.105-109),
  CARET_WATCH_INTERVAL, CARET_HOLDER, TAURI_WINDOW_CLASS, NON_USER_WINDOW_CLASSES,
  watch_caret (pub, llamada en tray.rs:118), foreground_window, window_class, window_title,
  is_own_process, is_helper_surface, is_user_surface, record_caret_holder, caret_target,
  restore_caret, strip_overlay_frame, y los `.hwnd()` en toggle_overlay (l.295),
  begin_drag_mode (l.335), reveal_overlay (l.436).
  `reveal_overlay(app, window, previous: HWND)` tiene HWND en su firma.
```

### Desired Structure

```text
src-tauri/
  Cargo.toml                 # + [target.'cfg(unix)'.dependencies] libc = "0.2"
  src/windows.rs             # lógica portable; usa `caret::` en vez de Win32 directo
  src/windows/caret.rs       # NUEVO: #[cfg(windows)] — todo el Win32 movido tal cual
                             #        #[cfg(not(windows))] — stubs no-op con la misma API
  src/sidecar.rs             # + process group en unix, kill del grupo en abandon/Drop/fallback
core/
  pyproject.toml             # markers de plataforma, override onnxruntime, required-environments
  uv.lock                    # regenerado
  allice_core/paths.py       # NUEVO: app_base() único (win32 / darwin / XDG)
  allice_core/config.py      # settings_path() usa paths.app_base()
  allice_core/voice/assets.py# _app_base() delega en paths.app_base()
  tests/test_paths.py        # NUEVO
  tests/test_entrypoint.py   # aislamiento hermético también en macOS
README.md                    # prerequisitos/limitaciones macOS
```

### Known Gotchas & Project Rules

```text
# CRITICAL: No cambiar NI UNA línea de lógica Win32. Solo mover + cfg. El overlay tiene
#   arreglos medidos a mano (orden show→restore_caret→strip_frame, re-strip tras cada
#   set_ignore_cursor_events). Romperlo solo se ve en Windows real.
# CRITICAL: `WebviewWindow::hwnd()` solo existe en Windows → nunca llamarlo fuera de caret.rs.
#   Diseño: la API del módulo trabaja con un tipo opaco `caret::Target` (HWND como isize en
#   Windows, `()` en macOS) y helpers que reciben `&WebviewWindow`, no HWND.
# CRITICAL: `windows.rs` es un nombre de módulo, no la crate; `mod caret` dentro necesita que
#   windows.rs declare `mod caret;` y el fichero vaya en src/windows/caret.rs (Rust 2018+).
# CRITICAL: settings.rs ya resuelve bien en macOS (data_dir). El core Python es el que debe
#   cambiar. No tocar appDirectoriesOverride.
# CRITICAL: `[tool.uv] exclude-dependencies = ["onnxruntime"]` excluye onnxruntime en TODAS las
#   plataformas → en macOS kokoro-onnx quedaría sin runtime. Hay que sustituirlo por
#   override-dependencies con marcador, no añadir onnxruntime al lado (uv lo seguiría excluyendo).
# CRITICAL: Las wheels nvidia-* ya llevan `sys_platform == 'win32'`; onnxruntime-gpu NO.
# GOTCHA: onnxruntime-gpu 1.26 también publica manylinux x86_64; usar marker
#   `sys_platform != 'darwin'` (preserva Linux) en lugar de `== 'win32'`.
# GOTCHA: faster-whisper/ctranslate2 tienen wheels macOS arm64 (CPU). stt.py ya devuelve () fuera
#   de win32 en register_cuda_libraries y su "ladder" cae a CPU: no tocar en este PRP.
# GOTCHA: `uv` reenvía SIGTERM/SIGINT a su hijo en Unix, pero un SIGKILL a uv deja python vivo:
#   por eso el grupo de procesos, no solo Child::kill().
# GOTCHA: process_group(0) hace al hijo líder de su grupo → Ctrl+C en el terminal de
#   `pnpm tauri dev` YA NO le llega al python. Correcto (el supervisor es quien lo mata), pero
#   el Drop/salida del shell debe matar el grupo siempre, también en salida por señal.
# GOTCHA: test_entrypoint usa XDG_CONFIG_HOME para ser hermético; en darwin la nueva ruta no
#   lo mira → añadir override explícito ALLICE_CONFIG_DIR (solo tests/tooling) y que el test lo fije.
# GOTCHA: Biome no mira src-tauri/ ni core/ — los gates de esas capas son cargo y ruff/mypy.
# RULE: el core sigue ligado a 127.0.0.1; ningún cambio IPC en este PRP.
```

---

## Implementation Blueprint

### Contratos

```rust
// src/windows/caret.rs — misma API en ambas plataformas
#[derive(Clone, Copy)] pub struct Target(/* isize en windows, () fuera */);
pub fn watch_caret();                                  // no-op fuera de windows
pub fn caret_target() -> Target;                       // Target::none() fuera
pub fn own_target(window: &WebviewWindow) -> Target;   // envuelve .hwnd()
pub fn restore_caret(target: Target, own: Target);     // no-op fuera
pub fn strip_overlay_frame(window: &WebviewWindow);    // no-op fuera
// Target debe ser Send (cruza run_on_main_thread): en windows guardar isize, no HWND.
```
```python
# core/allice_core/paths.py
CONFIG_DIR_ENV: Final = "ALLICE_CONFIG_DIR"   # override para tests/tooling
def app_base() -> Path:
    """Per-user config root: %APPDATA% (win32), ~/Library/Application Support (darwin),
    $XDG_CONFIG_HOME or ~/.config (else). ALLICE_CONFIG_DIR wins when set."""
```

### Tasks (in execution order)

```yaml
Task 1: Aislar Win32 en windows.rs (paso 1)
  - CREATE: src-tauri/src/windows/caret.rs
  - MOVE (verbatim, bajo #[cfg(windows)] mod imp): imports windows_sys, OVERLAY_*_BITS,
    CARET_*, TAURI_WINDOW_CLASS, NON_USER_WINDOW_CLASSES, watch_caret, foreground_window,
    window_class, window_title, is_own_process, is_helper_surface, is_user_surface,
    record_caret_holder, caret_target, restore_caret, strip_overlay_frame
  - ADD: #[cfg(not(windows))] mod imp con stubs no-op (comentario de una línea: "macOS: ver PRP
    de overlay")
  - ADD: Target opaco + own_target(); re-export `pub use imp::*`
  - MODIFY: windows.rs → `mod caret;`, sustituir los tres `.hwnd()...map_or(null)` por
    `caret::own_target(&window)`, `reveal_overlay(.., previous: caret::Target)`
    (quitar el cast isize manual: Target ya es Send)
  - MODIFY: tray.rs:118 → `windows::watch_caret()` sigue existiendo (re-export) o llamar
    `windows::caret::watch_caret()` — preferir re-export para no tocar tray.rs
  - KEEP: tests existentes de windows.rs; si alguno usa símbolos Win32, ponerlo bajo cfg(windows)
  - VALIDATE: cargo check && cargo clippy --all-targets -- -D warnings && cargo test (macOS)

Task 2: Cierre del sidecar en Unix (paso 4)
  - MODIFY: Cargo.toml → [target.'cfg(unix)'.dependencies] libc = "0.2"
  - MODIFY: sidecar.rs spawn(): `#[cfg(unix)] { use std::os::unix::process::CommandExt;
    command.process_group(0); }`
  - MODIFY: kill_tree_fallback(): rama #[cfg(unix)] → `unsafe { libc::killpg(pid as i32,
    libc::SIGTERM) }`, espera corta acotada (p.ej. 500 ms sondeando `killpg(pid, 0)`), luego
    SIGKILL al grupo. Mantener la rama windows idéntica.
  - VERIFY: en Unix `Job::assign` devuelve None (stub existente) → abandon()/Drop ya llaman a
    kill_tree_fallback; confirmar leyendo mod job / su stub no-windows.
  - ADD test (#[cfg(all(test, unix))]): lanzar `sh -c 'sleep 30 & wait'` con process_group(0),
    kill_tree_fallback(pid), comprobar que el nieto murió (`kill(grandchild, 0)` → ESRCH).
  - UPDATE: doc del módulo (l.1-20) mencionando grupo de procesos en Unix.

Task 3: Dependencias Python multiplataforma (paso 2)
  - MODIFY core/pyproject.toml:
      "onnxruntime-gpu[cuda,cudnn]>=1.26,<1.27; sys_platform != 'darwin'",
      [tool.uv]
      # quitar exclude-dependencies; en su lugar:
      override-dependencies = ["onnxruntime>=1.26; sys_platform == 'darwin'"]
      required-environments = [
        "sys_platform == 'darwin' and platform_machine == 'arm64'",
        "sys_platform == 'win32' and platform_machine == 'AMD64'",
      ]
    Reescribir el comentario existente explicando por qué (GPU en win/linux, CPU en darwin).
  - RUN: cd core && uv lock && uv sync
  - VERIFY lock: `grep -A3 'name = "onnxruntime-gpu"' uv.lock` conserva marker y wheel win_amd64;
    `uv tree --python-platform windows | grep -i onnxruntime` → solo onnxruntime-gpu;
    `uv tree --python-platform macos | grep -i onnxruntime` → solo onnxruntime.
  - CHECK: si override-dependencies no basta para eliminar onnxruntime en Windows, alternativa
    documentada: `override-dependencies = ["onnxruntime; sys_platform == 'darwin'"]` + que la
    resolución en win use onnxruntime-gpu; registrar en Notes lo que se eligió y por qué.

Task 4: Ruta de settings unificada (paso 3)
  - CREATE: core/allice_core/paths.py (app_base con override ALLICE_CONFIG_DIR, rama darwin)
  - MODIFY: config.py settings_path() → `paths.app_base() / "Allice" / SETTINGS_FILE_NAME`
  - MODIFY: voice/assets.py _app_base() → delegar en paths.app_base() (o eliminarla y usar
    paths directamente, ajustando su docstring)
  - CREATE: core/tests/test_paths.py — monkeypatch de sys.platform y env para win32/darwin/linux
    y override; ninguno toca el FS real
  - MODIFY: tests/test_entrypoint.py → además de APPDATA/XDG, fijar ALLICE_CONFIG_DIR=scratch
  - DOCS: docstring de config.py y assets.py (mencionan solo %APPDATA%)

Task 5: Docs + worklog
  - MODIFY README.md: Prerequisites (macOS arm64 + Xcode CLT), sección "macOS (en curso)" en
    Known limitations: voz en CPU, sin caret restore, overlay sin transparencia probada,
    sin permisos TCC aún, `CREATE_NO_WINDOW` no aplica.
  - APPEND: .aiw/worklogs/ (crear macos-port.md si no existe) con resultados de gates.
```

### Pseudocode (críticos)

```rust
// windows.rs, antes
let own = window.hwnd().ok().map_or(std::ptr::null_mut(), |hwnd| hwnd.0);
restore_caret(caret_target(), own);
// después
caret::restore_caret(caret::caret_target(), caret::own_target(&window));

// caret.rs (windows)
#[derive(Clone, Copy)] pub struct Target(isize);   // isize ⇒ Send, igual que el cast actual
pub fn own_target(w: &WebviewWindow) -> Target {
    Target(w.hwnd().ok().map_or(0, |h| h.0 as isize))
}
// dentro, convertir a HWND con `self.0 as HWND` exactamente donde antes estaba el cast.

// sidecar.rs (unix)
fn kill_tree_fallback(pid: u32) {
    #[cfg(unix)] {
        let pgid = pid as libc::pid_t;
        unsafe { libc::killpg(pgid, libc::SIGTERM) };   // uv + python salen limpio
        for _ in 0..10 {
            if unsafe { libc::killpg(pgid, 0) } != 0 { return; }  // grupo vacío
            std::thread::sleep(Duration::from_millis(50));
        }
        unsafe { libc::killpg(pgid, libc::SIGKILL) };
    }
}
```
```python
def app_base() -> Path:
    override = os.environ.get(CONFIG_DIR_ENV)
    if override:
        return Path(override)
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        return Path(appdata) if appdata else Path.home() / "AppData" / "Roaming"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support"   # = Tauri dataDir
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
```

### Integration Points

```yaml
SETTINGS: src-tauri/src/settings.rs (data_dir) ↔ core/allice_core/paths.py — deben coincidir
SIDECAR: spawn() / abandon() / Drop en sidecar.rs
TRAY: tray.rs:118 watch_caret (no-op en macOS)
IPC: sin cambios
```

---

## Validation Loop

### Level 1

```bash
cd src-tauri && cargo fmt --check && cargo clippy --all-targets -- -D warnings; cd ..
cd core && uv lock && uv sync && uv run ruff check . && uv run ruff format --check . && uv run mypy .; cd ..
pnpm lint && pnpm typecheck
```

### Level 2

```bash
cd src-tauri && cargo test; cd ..
cd core && uv run pytest -q; cd ..
pnpm test
```

### Level 3 (macOS, manual)

```bash
export ALLICE_OPEN_CODE_SUBSCRIPTION_KEY=...   # catálogo sincronizado; modelo mimo-v2.6-flash (GR-003)
pnpm tauri dev
# 1. chip → "backend: connected" en ~3–5 s; enviar un mensaje → respuesta en streaming
# 2. Cambiar modelo en Settings → GET /health refleja el modelo (misma settings.json)
ls ~/Library/Application\ Support/Allice/settings.json
# 3. Crash: pkill -9 -f allice_core.main → el supervisor reinicia (restarting (1/3) → connected)
# 4. Quit desde la bandeja → pgrep -fl 'allice_core|uv run' vacío
# 5. Repetir 4 cerrando con Ctrl+C en el terminal de pnpm tauri dev
```

### Level 3 (Windows — HUMAN check, no verificable desde este Mac)

```text
- cargo clippy/test + uv sync en Windows: lock sigue instalando onnxruntime-gpu y nvidia-*
- Overlay: toggle, "Drag avatar" y caret restore se comportan igual que en main
- Quit no deja python.exe (job object intacto)
```

---

## Final Checklist

- [ ] Gates Rust limpios en macOS
- [ ] Gates Python limpios en macOS; lock válido para win_amd64 y darwin arm64
- [ ] Gates TS sin cambios
- [ ] Diff de la lógica Win32 = solo movimiento + cfg
- [ ] Shell y core coinciden en la ruta de settings en macOS
- [ ] Sin procesos huérfanos tras Quit/Ctrl+C/crash en macOS
- [ ] README + worklog actualizados; comprobaciones solo de Windows listadas como HUMAN

---

## Anti-Patterns to Avoid

- ❌ Reescribir o "mejorar" la lógica Win32 del overlay mientras se mueve
- ❌ Esparcir `#[cfg(windows)]` por todo windows.rs en vez de concentrarlo en caret.rs
- ❌ Añadir `onnxruntime` junto a `exclude-dependencies` (sigue excluido)
- ❌ Fijar la ruta de macOS a `~/.config` "porque es Unix" — debe coincidir con Tauri
- ❌ `unsafe pre_exec(setsid)` cuando `process_group(0)` es estable y seguro
- ❌ Dar por verificado en Windows algo que solo se ejecutó en macOS

---

## Notes

- Evidencia de partida (2026-10-27, macOS 26 arm64): `cargo check` → 6 errores en windows.rs
  (2× E0433 `windows_sys`, 4× E0599 `hwnd`); `uv sync --dry-run` → onnxruntime-gpu sin wheel.
- Siguientes PRPs propuestos: 002 voz en macOS (CPU int8 vs mlx-whisper, CoreML para Kokoro,
  permiso de micrófono); 003 overlay macOS (transparencia `macOSPrivateApi`, click-through,
  equivalente de caret restore con NSWorkspace/NSRunningApplication); 004 empaquetado `.app`.
- Confianza de implementación en una pasada: **8/10** (el riesgo está en la resolución de uv
  con markers y en el cambio de firma de reveal_overlay).
