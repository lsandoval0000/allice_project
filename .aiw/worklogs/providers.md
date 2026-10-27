# Worklog: model providers (GR-007)

## 2026-10-27 — PRP 002 provider foundation (branch dev_o)

- Core: `llm/providers.py` (registry, `ALLICE_*` key vars), `llm/keys.py` (env > keychain, lazy
  `keyring`, `redact()`), `llm/factory.py` (dispatch; opencode unchanged, others raise
  `ProviderNotAvailableError`), `ModelResolver.resolve_slot()` (kept `resolve()` as is so opencode
  tests are untouched), `config.py` (`models.providers`, `providers.<id>`, mistyped sections
  repaired, never fatal), `app.py` (`/providers` GET/PUT/DELETE, `backend.status` by chat provider,
  CORS methods + PUT/DELETE), agent redacts every provider key.
- `keys.NoKeyError` subclasses the opencode one so the agent's existing guard catches both.
- Key request model has no length constraint: a pydantic 422 would echo the key back.
- TS: `src/shared/providers.ts`; `settings.ts` schema/normalise/document; tests updated for the
  new `providers` section (8 store sets instead of 7).
- Biome: `PRPs/` excluded (it reformatted the markdown, turning `[ ]` into `[]`).

Deviation from the PRP: `keyring` is NOT added to `pyproject.toml` — the machine had no internet
(DNS failure to PyPI). `keys._backend()` imports it lazily; mypy override added. TODO when online:
add `"keyring>=25"` to dependencies, `uv lock`, check `uv tree --python-platform windows` (pywin32-ctypes).

Incident: a `git checkout pyproject.toml uv.lock` during that attempt reverted PRP 001's
uncommitted dependency changes; re-applied with the same script and relocked offline (identical
diff, onnxruntime-gpu on windows / onnxruntime on macos).

Gates (macOS): ruff clean · mypy 1 pre-existing (stt.py:189) · pytest 431 passed + 1 pre-existing
(Kokoro prefetch) · pnpm lint/typecheck clean · pnpm test 19 files / 286 tests.
Smoke: real core with `ALLICE_OPENROUTER_API_KEY` → `/providers` shows `env`, key absent from body;
`PUT` → 503 (no keyring), as designed.

2026-10-27 (later): network back — `keyring>=25` added and locked (windows pulls pywin32-ctypes;
onnxruntime split unchanged); mypy override for keyring removed. Gates unchanged.
