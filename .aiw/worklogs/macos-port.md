# Worklog: macOS port

## 2026-10-27 — PRP 001 macOS build baseline (branch dev_o)

- Rust: Win32 caret/overlay-frame code moved verbatim into `src-tauri/src/windows/caret.rs`
  under `#[cfg(windows)]`, no-op stand-ins elsewhere; `windows.rs` uses an opaque
  `caret::Target`. Windows-literal path tests in `settings.rs` gated to Windows, macOS twins added.
- Sidecar: `process_group(0)` on Unix; `kill_tree_fallback` does `killpg` SIGTERM → 500 ms →
  SIGKILL. New test `the_group_kill_reaches_grandchildren`.
- Python: `onnxruntime-gpu` marked `sys_platform != 'darwin'`; `exclude-dependencies` replaced by
  `override-dependencies = onnxruntime; darwin` + `required-environments` (darwin arm64, win
  AMD64). `uv tree --python-platform windows` still shows only onnxruntime-gpu + nvidia-*.
- Settings path: new `allice_core/paths.py` (`app_base`, `ALLICE_CONFIG_DIR` override);
  macOS → `~/Library/Application Support`, matching Tauri `data_dir()`.

Gates on macOS 26 arm64:
- cargo clippy --all-targets -D warnings: clean · cargo test: 55 passed
- cargo fmt --check: NOT RUN (rustfmt not installed on this toolchain; long code lines wrapped by hand)
- ruff check: clean · mypy: 1 pre-existing error (stt.py:189 unreachable off Windows)
- pytest: 403 passed, 1 pre-existing failure (prefetch --check needs Kokoro weights in the user dir)
- pnpm lint / typecheck: clean · pnpm test: 18 files / 281 tests
- Core smoke: `uv run python -m allice_core.main` → `/health` 200

HUMAN / pending:
- macOS: `pnpm tauri dev` end-to-end, Quit leaves no `allice_core` process, `kill -9` restart.
- Windows: cargo fmt/clippy/test, `uv sync` (onnxruntime-gpu), overlay toggle / drag / caret
  hand-back unchanged, Quit leaves no python.exe.
