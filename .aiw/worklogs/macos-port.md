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

## 2026-10-27 — Orphaned cores after Ctrl+C on `tauri dev` (macOS)

- Symptom: `allice_core.main` processes reparented to launchd (ppid 1, own pgid) piling up.
- Cause: Ctrl+C sends SIGINT to the terminal's foreground group; the shell dies without
  `RunEvent::Exit`, and the core — in its own process group since PRP 001 (`process_group(0)`
  for `killpg`) — never gets the signal. Windows is covered by the job object.
- Fix: the shell spawns the core with a piped stdin it never writes to (+ `ALLICE_PARENT_PIPE=1`);
  `main.watch_parent_pipe` triggers uvicorn's graceful shutdown on EOF. Works through `uv run`.
- Verified: process-level test (close the pipe ⇒ exit 0, lifespan ran) and a manual `kill -9` of
  the parent ⇒ uv + python gone in ~1 s.

## 2026-10-27 — PRP 006 voice on macOS

- Whisper: `load_attempts` gives darwin a single `cpu/int8` rung (not degraded), `cpu_threads`
  = `hw.perflevel0.physicalcpu`. Default size per platform (`default_stt_model_size`):
  `small` on darwin after measuring medium 5.4 s / small 1.6 s / base 0.5 s per phrase (M4).
- Kokoro: CPU vs CoreML measured (0.80 vs 0.84 s); stays CPU.
- Digital-silence detector (2 s of exact zeros) ⇒ TCC hint in `/voice/status` detail.
- `src-tauri/Info.plist` with `NSMicrophoneUsageDescription`.
- mypy is now clean on macOS (the pre-existing `stt.py` unreachable branch is fixed).
- Gates (macOS): ruff clean · mypy clean · pytest 498 passed · `-m gpu` 2 passed, 3 skipped (no CUDA).
- HUMAN: TCC prompt in a bundled `.app`; a spoken turn end-to-end in `tauri dev`.
