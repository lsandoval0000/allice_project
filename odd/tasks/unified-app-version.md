# Unified app version (single bump, stamped copies)

Header: one bump of `package.json`'s version replicates to every manifest that
carries the app version; CI guards already enforce agreement and are extended
to cover the one file that drifted.

## Specs

- S1: "bump version only is done on this file (could be placed on the root) and then is replicated to all" — root `package.json` is the single file a human bumps; a sync script stamps the version into every other manifest.
- S2: "will this work with the ci flows that already exists?" — approved design: every manifest keeps a LITERAL `MAJOR.MINOR.PATCH` version (the path-reference Tauri trick and dynamic pyproject versions are rejected because both CI guards parse literals); the sync script keeps copies equal; both guards gain one comparison so a missed stamp refuses the tag/build exactly like a missed bump today.
- S3: "is that version on the python file needed ?" — decided: keep `core/allice_core/__init__.py`'s `__version__` and unify it to the app version (today it says `0.1.1` while every other manifest says `0.2.0`); it is informational (nothing gates on it) but earns its keep as the sidecar's identity in `/health`, logs and diagnostics.
- S4: "dont forget to check any edge cases that we are now considering right now, just in case" — the edge-case inventory below is part of the contract.

### Manifests to stamp (all literal, all must stay in sync)

| File | Line shape today |
|---|---|
| `package.json` | `"version": "0.2.0"` (SOURCE, human bumps this) |
| `src-tauri/tauri.conf.json` | `"version": "0.2.0"` |
| `src-tauri/Cargo.toml` | `version = "0.2.0"` |
| `src-tauri/Cargo.lock` | `version = "0.2.0"` under `name = "allice"` |
| `core/pyproject.toml` | `version = "0.2.0"` |
| `core/allice_core/__init__.py` | `__version__ = "0.1.1"` (drifted; unify to source) |

### Edge cases (verified, from the conversation and repository)

- E1: `core/allice_core/voice/payload.py` `PAYLOAD_VERSION: Final = "1"` is load-bearing and deliberately independent (payload manifest, `payload-<version>` release tag, `publish-payload.ps1`, NSIS `ALLICE_PAYLOAD_VERSION`). The sync must never touch it; its regexes must be too narrow to hit it.
- E2: `Cargo.toml` and `pyproject.toml` carry extensive explanatory comments; the sync must replace only the one version line per file (line-targeted), never re-serialize, so comments and formatting survive byte for byte.
- E3: `pnpm version` by default creates a commit AND a git tag; the wrapper scripts must pass `--no-git-tag-version` so the bump PR does not create a competing tag path — `.github/workflows/tag-on-merge.yml` owns tagging.
- E4: Both CI guards require `^[0-9]+\.[0-9]+\.[0-9]+$`; the sync must validate the source version against exactly that shape and refuse to stamp anything else (no prerelease suffixes) BEFORE writing any file.
- E5: The frozen PyInstaller sidecar cannot read files at runtime, so `__init__.py` must be stamped in source (which this design does); no runtime reads.
- E6: `core/tests/test_health.py` and `test_diagnostics.py` assert against the imported `__version__` (dynamic, no literal), so stamping cannot break tests.
- E7: CI runs `pnpm tauri build` without `--locked`, so a stale `Cargo.lock` would not fail CI — but the sync still updates the `allice` entry in `Cargo.lock` so local builds do not silently rewrite the lock.
- E8: Consumers read these files by exact pattern (`jq -r '.version'`, `ConvertFrom-Json`, `sed` on the TOML line, `grep` in guards): stamped line shapes must remain exactly `"version": "X"` (JSON), `version = "X"` (TOML), `__version__ = "X"` (Python).
- E9: Guard error messages tell the operator what to bump; after this change they must name the sync script (`pnpm version:sync`) as the fix, not hand-editing five files.

## Tasks

- T1 [S1,S4]: `scripts/sync-version.mjs` — reads `package.json` version, validates shape (E4), stamps the five copies (E2, E8), refuses to touch anything matching payload patterns (E1), updates the `Cargo.lock` `allice` entry (E7); `--check` mode exits non-zero listing mismatches without writing. Plus `package.json` scripts: `version:sync`, `version:check`, and `version:patch`/`version:minor`/`version:major` wrappers (`pnpm version <b> --no-git-tag-version` then sync) (E3). Test-first per the writer contract.
- T2 [S2,S4]: extend both guards — `.github/workflows/tag-on-merge.yml` (bash) and `.github/workflows/release.yml` (pwsh) — to compare `core/allice_core/__init__.py`'s `__version__` like the other manifests, with messages updated per E9; keep each file's existing style, comment conventions and single-line throw discipline.
- T3 [S1,S3]: run `pnpm version:sync` to unify the current tree (`__init__.py` 0.1.1 → 0.2.0, `Cargo.lock` refreshed); run the sync's own tests and `pnpm typecheck`/`pnpm lint`; update `README.md`'s release/version instructions if they name the old hand-bump flow.
- T4 [S4]: widen `vitest.config.ts`'s `include` so `scripts/**/*.test.mjs` is collected by plain `pnpm test` — the first writer's suite ran only via an external temp config because that file was outside its surfaces; the suite must run in the project's own test command (diagnosed by writer task mxdu63er-1-nspa, parent-verified).

## Log

- L1: "question, this project have some modules, each one with its own version, is there a way to setup a unique file with a global version and that this version then is used on all those modules so the bump version only is done on this file (could be placed on the root) and then is replicated to all?"
- L2: "is that version on the python file needed ?" → parent exploration: nothing gates on it; kept as informational identity, unified to the app version.
- L3: "will this work with the ci flows that already exists?" → parent read both workflows; guards compare three literals and would break on path-references/dynamic versions; design settled on literal copies + sync + guard extension.
- L4: "ok go with it, dont forget to check any edge cases that we are now considering right now, just in case" → authorization; E1–E9 recorded above.
- Evidence: current versions verified by parent — package.json/tauri.conf.json/Cargo.toml/pyproject.toml/Cargo.lock = 0.2.0; `__init__.py` = 0.1.1 (drift). `PAYLOAD_VERSION = "1"` independent by design.
- L5: Writer task mxdu63er-1-nspa delivered T1-T3 (17-test sync suite, five stamps, both guards extended, tree unified at 0.2.0). Parent verified: `pnpm version:check` exit 0; lint red confirmed pre-existing at HEAD for release.yml/README.md; writer's files biome-clean. Gap found: `vitest.config.ts` did not collect `scripts/*.test.mjs`.
- L6: Writer task mxduh82x-2-emd3 delivered T4 (include widened). Parent spot-check: `pnpm test` 37 files / 644 tests, all green.
- L7: Independent verifier (mxdukqa0-3-n338, Risk: item 5 CI/release) returned VERDICT: pass on all five items, with advisories: A1 pinning test still said "three manifests"; A2 zero-match message grammar; A3 sequential writes could leave an unreported partial stamp; A4 guard refusing pre-stamp tags is intended behavior, not a defect.
- L8: Writer task mxdv7dwb-4-cjia closed A1-A3 and regression-pinned the verifier's probes (unmatched-manifest refusal, CRLF preservation, PAYLOAD_VERSION target refusal, observable partial-write report with re-run recovery). Parent spot-check: `pnpm test` 37 files / 649 tests, all green; biome clean on touched files.
- L9: Committed on `feature/unified-app-version` (branch from main 80000c7) as two work units: `2a5db1e` feat(release): sync all app-version manifests from package.json (tool + 21-test suite + wiring + README + ODD doc, 877 lines — past the ~400-line slice; boundary kept because the 502-line test file is unreviewable apart from the 287-line script it pins), and `b4d5a5b` ci(release): compare the sidecar __version__ in both version guards (40 lines, Risk: item 5 — isolated so native review can take the delivery-path change alone). Push/PR left to the owner.
- L10: Native review (lineage review-67fdd9d99cfda0a8, escalated item 5, lenses risk/resilience/readability/reliability over base 80000c7 committed-only) closed **approved**; authority burned. Seven non-blocking advisory findings recorded for later work: R2-001 wrappers repeat the stamp literal three times; R3-1 tauri.conf.json pattern permits leading indentation (anchor at column 0); R3-2 chmod-based write-failure test is runner-privilege dependent (WARNING); R3-3 new guard comment says "four" while Cargo.toml/Cargo.lock are also stamped but not guarded (pre-existing scope, wording overstates); R4-001 pattern hard-requires the trailing comma; R4-002 PAYLOAD_VERSION substring guard is broader than the payload file; R4-003 wrapper bump-then-stamp order allows a double-bump recovery. None block this candidate; none reopen the review.
