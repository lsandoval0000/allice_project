# Dependency alerts — the triage record (2026-10-30)

Owner: documenter (SP-8 node 7.5). Companion to `.aiw/research/dependency-map-2026-10.md` (the map:
what ships, what is dev-only, what is deliberately held). This file answers the other question —
**what happened to every alert**, one row each, with reachability and a verdict.

Nothing here bumps a version. Every "patched" row names the commit that moved it; every "held" row
names the reason and the test or live check that would catch a regression; every "unreachable" row
names the evidence that the package is not in the shipped program.

## 0. The success condition, quoted verbatim from GR-010

> so the success condition is "every alert is patched, or documented as unreachable or deliberately held with a reason and a gate", never "zero alerts".

(`.aiw/global-plan.md`, GR-010, 2026-10-27.)

Read literally: this record is **not** a claim that no vulnerabilities exist, and the sentence "zero
alerts" is not a goal. What follows is the accounting.

## 1. What could be checked, and what could not

All checks were run on this tree on 2026-10-30, read-only (no install, no lockfile write).

| check | command | result |
| --- | --- | --- |
| npm advisories | `pnpm audit --json` | **exit 0 · 0 advisories** · `{"info":0,"low":0,"moderate":0,"high":0,"critical":0}` over `totalDependencies: 129` (16 prod, 113 dev, 68 optional) |
| Python advisories | OSV.dev `querybatch` over all 118 `name@version` pairs in `core/uv.lock`, driven from the venv's own interpreter with the standard library (`urllib`) — no tool installed | **0 advisories** for the pinned set |
| Rust advisories | OSV.dev `querybatch` over all 508 `name@version` pairs in `src-tauri/Cargo.lock`, same method | **6 records** over 5 crates (`glib`, `proc-macro-error`, `zbus_names`, `zvariant`, `zvariant_derive`) |
| GitHub Dependabot alerts | — | **could not be read from this tree.** GitHub reports one moderate advisory on the default branch (recorded from the push banner, `.aiw/worklogs/allice-avatar-overlay.md:141`, and GR-010); no manifest, lockfile, worklog or plan names the package or the ecosystem |

Two commands could not run, recorded verbatim rather than replaced by a guess:

```text
$ cargo audit --version
error: no such command: `audit`
help: a command with a similar name exists: `add`

$ uv run --project core python -c "import importlib.util as u; print('pip_audit', u.find_spec('pip_audit') is not None); print('safety', u.find_spec('safety') is not None)"
pip_audit False
safety False
```

`cargo audit` is not installed on this machine and installing it was out of scope; the OSV pass above
is the substitute, and it is **not** the same tool — `cargo audit` reads the RustSec advisory-db's
own ignore reasons and yanked flags, which OSV does not report.

## 2. Alert rows — one per finding

`reachable?` is measured against the shipped shape: everything reachable from `allice` is statically
linked into `Allice.exe`; the frozen sidecar is the onedir tree `core/dist-sidecar/allice-core/`
(1 047 files / 0.43 GB); "cross-platform-only" means the crate is in `Cargo.lock` but not compiled for
`x86_64-pc-windows-msvc`.

| # | package | ecosystem | version | severity | reachable? | verdict |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | **not named** (GitHub Dependabot, default branch) | unknown | unknown | **moderate** (as reported) | unknown | **not identifiable from the tree** — needs the Security tab; see §5 |
| 2 | `glib` | cargo | 0.18.5 | **moderate** (`GHSA-wrw7-89jp-8q8g` = `RUSTSEC-2024-0429`, unsound `VariantStrIter`) | **cross-platform-only** | **unreachable** — pulled by `atk → gtk → libappindicator → tray-icon → tauri`, the Linux tray backend; `cargo tree -i glib` prints "nothing to print" for the host target. Fix is `glib 0.20.0`, i.e. a gtk-rs major we do not control |
| 3 | `proc-macro-error` | cargo | 1.0.4 | none published — `RUSTSEC-2024-0370` "unmaintained" | **cross-platform-only** | **unreachable** — `glib-macros (proc-macro) → glib → atk → gtk`, Linux only; absent from the win32 graph (`cargo tree -i proc-macro-error` → "nothing to print") |
| 4 | `zbus_names` | cargo | 4.3.5 | none published — `RUSTSEC-2026-0371` "unmaintained" | **cross-platform-only** | **unreachable** — `zbus → tauri-plugin-single-instance`, the Linux single-instance backend; absent from the win32 graph |
| 5 | `zvariant` | cargo | 5.15.1 | none published — `RUSTSEC-2026-0370` "unmaintained" | **cross-platform-only** | **unreachable** — same `zbus` path; absent from the win32 graph |
| 6 | `zvariant_derive` | cargo | 5.15.1 | none published — `RUSTSEC-2026-0372` "unmaintained" | **cross-platform-only** | **unreachable** — proc-macro of the same `zbus` path; absent from the win32 graph |

Notes that keep rows 2–6 honest:

- "Unreachable" here means **not compiled into this build**, not "harmless". If the project ever grows
  a Linux target, rows 2–6 become live and need their own decision; the `dependabot.yml` cargo
  ecosystem would then see them too.
- The four "unmaintained" records carry no severity because RustSec does not assign one: they are
  lifecycle warnings about a dependency of a dependency, not vulnerabilities. They are listed anyway
  because a scanner surfaced them and hiding them would be the same dishonesty as inflating them.
- Both `pnpm audit` and the Python scan returned **zero**: there is no npm or PyPI alert to triage on
  this tree, and that is a measurement, not an omission.

## 3. Held — updates that were deliberately not taken

Each row is a legal newer version that the pass of 2026-10-30 measured and left in place. "Gate" is
the command that would catch a regression the moment the hold is released.

| # | package | ecosystem | available → held at | reachable? | held because | gate if it moves |
| --- | --- | --- | --- | --- | --- | --- |
| 7 | `@biomejs/biome` | npm | 2.6.4 (published 2026-10-28) → **2.6.3** | dev | the repository's own `minimumReleaseAge: 10080` (7 days, `pnpm-workspace.yaml`); installable from **2026-11-04**. A freshness bump does not qualify for `minimumReleaseAgeExclude` | `pnpm biome check .` + `pnpm exec tsc --noEmit` + `pnpm test` |
| 8 | `@types/node` | npm | 26.6.6 (published 2026-10-28) → **26.6.5** | dev | same 7-day window, same 2026-11-04 date | `pnpm exec tsc --noEmit` + `pnpm test` |
| 9 | `tauri-plugin-single-instance` | cargo | 2.5.5 (published 2026-10-28) → **2.5.4** | **shipped** | the Tauri 2.x family moves in lockstep (§9 hold 3 of the map) and this crate has no JS half to pair with; taken alone it moves `cargo tree -d` from 44 blocks / 21 names to **45** and splits the `windows-sys` duplicate block | `cargo test` (the single-instance focus test) + `pnpm tauri build --no-bundle` + a live second-launch check (a second `allice.exe` focuses the running chat window, one tray icon) + `cargo tree -d` back to 44 / 21 |
| 10 | `rustix` | cargo | 1.1.6 → **1.1.5** | cross-platform-only | cargo 1.98.1 re-derives the lock's `windows-sys` edges on this write: `tempfile`, `winapi-util`, `rustix`, `errno`, `quinn-udp` fall back to `0.52`, pulling a **fifth** `windows-sys` copy into the Windows build and splitting one duplicate block (44 → 45) | `cargo tree -d` = 44 / 21 and `cargo tree -i windows-sys@0.52.0` still empty on the host target; `cargo test` |
| 11 | `wasm-bindgen-futures` | cargo | 0.4.80 → **0.4.79** | cross-platform-only | the same resolver re-derivation as row 10, same fifth `windows-sys` copy | identical to row 10 |

The holds in rows 9–11 are **hygiene** holds, not security holds: none of the three has an advisory
against it. They are in this table because GR-010's condition covers "held with a reason and a gate",
and because a hold that lives only in a worklog entry is a hold nobody can audit.

## 4. Patched — the updates that landed

One row per package, with the commit. Gate column = what ran in the same batch, pasted into
`.aiw/worklogs/allice-integration-polish.md` (there is no CI; see §5).

### Cargo (`a8875fa` leaves, `e663449` runtime)

| # | package | before → after | reachable? | commit | gate |
| --- | --- | --- | --- | --- | --- |
| 12 | `brotli` | 9.0.0 → 9.1.1 | dev (build-time: `tauri-codegen`) | `a8875fa` | `cargo test` + `cargo clippy -D warnings` + `cargo tree -d` 44 / 21 |
| 13 | `brotli-decompressor` | 6.0.1 → 6.2.0 | dev (build-time) | `a8875fa` | same |
| 14 | `erased-serde` | 0.4.10 → 0.4.11 | shipped (`tauri-utils`) | `a8875fa` | same |
| 15 | `utf8_iter` | 1.0.4 → 1.1.0 | shipped (`icu_*` → `idna` → `reqwest`) | `a8875fa` | same. Brought one new transitive, `utf_types 1.0.0`: `Cargo.lock` 507 → 508 |
| 16 | `zcheapstr` | 1.1.0 → 1.2.0 | cross-platform-only (not in the win32 graph) | `a8875fa` | same |
| 17 | `encoding_rs` | 0.8.42 → 0.8.44 | shipped (`reqwest 0.12.28`'s decoder) | `e663449` | `cargo test` + one live HTTPS path (`/health` and a `mimo-v2.6-flash` turn); `cargo tree -d` 44 / 21 |

Untouched by design, measured rather than skipped: `reqwest` 0.12.28, `rustls` 0.23.46, `ring`
0.17.14, `serde` 1.0.229 and `tokio` 1.54.1 were already the newest in their lines.

### uv (`6aee636` dev, `e69169c` runtime, `0d37bee` native)

| # | package | before → after | reachable? | commit | gate |
| --- | --- | --- | --- | --- | --- |
| 18 | `mypy` | 2.4.0 → 2.4.1 | dev | `6aee636` | `pytest -q`, `ruff`, `mypy` |
| 19 | `pytest` | 9.1.1 → 9.2.0 | dev | `6aee636` | same |
| 20 | `pytest-asyncio` | 1.4.0 → 1.4.1 | dev | `6aee636` | same |
| 21 | `ruff` | 0.17.2 → 0.17.3 | dev | `6aee636` | same |
| 22 | `pydantic` | 2.14.1 → 2.14.2 | shipped | `e69169c` | `pytest -q` + `/health` + one live turn |
| 23 | `pydantic-core` | 2.50.1 → 2.50.2 | shipped | `e69169c` | same (pinned exactly by `pydantic`) |
| 24 | `openai` | 3.37.0 → 3.41.0 | shipped | `e69169c` | same |
| 25 | `logfire-api` | 5.3.0 → 5.4.0 | shipped | `e69169c` | same |
| 26 | `opentelemetry-api` | 1.45.1 → 1.45.2 | shipped | `e69169c` | same |
| 27 | `genai-prices` | 0.1.13 → 0.2.0 | shipped | `e69169c` | same |
| 28 | `hf-xet` | 1.7.0 → 1.8.0 | shipped (`hf_xet` 8.9 MB in the frozen tree) | `0d37bee` | `pytest -q -m gpu` (5 passed with `ALLICE_MODELS_DIR`) + `uv sync --locked` from a clean venv + `scripts/build-sidecar.ps1 -VerifyOnly` (1 047 files / 0.43 GB, CPU shape) |

`cd2376c` is not a bump and is listed for provenance only: it committed the `opencv-python-headless`
declaration and the `pyinstaller` chain that had been sitting uncommitted, so the lock a bump starts
from is the lock in `HEAD`.

Nothing was patched in npm: every dev-only candidate was inside the 7-day window (rows 7 and 8) and
every runtime package was already at its newest, so batch 2 produced no commit.

## 5. What is still open, and who must look

1. **Row 1 — the moderate Dependabot advisory.** It cannot be named from this repository: no
   manifest, lockfile, plan or worklog carries its package or ecosystem, and the orchestrator cannot
   read GitHub. **The repository owner (`@lsandoval0000`, per `.github/CODEOWNERS`) must open the
   repository's Security tab → Dependabot alerts and name the package, ecosystem and version.** Until
   then this row stays open; it must not be guessed from the counts, because `pnpm audit`, the Python
   scan and the OSV Rust scan above all found nothing that matches it — which is consistent with the
   advisory being already dismissed, already patched on the default branch, or scoped to a manifest
   this scan does not cover, and those three possibilities cannot be told apart from the tree.
2. **There is no CI, so nothing above re-runs itself.** `.github/` holds `dependabot.yml`,
   `SECURITY.md` and `CODEOWNERS` only; `.github/workflows/` does not exist. A Dependabot pull request
   is therefore ungated until a person runs the gate in the row and pastes the transcript —
   `.github/dependabot.yml` says so in its own header.
3. **The four "unmaintained" Rust records (rows 3–6) will resolve themselves only if the Linux
   dependency chain moves.** They are not tracked by any gate because no gate compiles a Linux
   target. Recorded, not actioned.

## 6. Sign-off

- **28 rows**: 1 open (row 1), 5 unreachable (rows 2–6), 5 held (rows 7–11), 17 patched (rows 12–28).
- Every "held" row names a gate; every "unreachable" row names the `cargo tree -i` result that
  excludes it from the win32 build; every "patched" row names its commit and the gate that ran with
  it.
- No entry on the map's do-not-bump list (§9) moved during this pass: `@jannchie/pixi-live2d-display`
  1.4.0, `pixi.js` 8.22.0, the `tauri` 2.x family, `windows-sys` 0.61.2, `onnxruntime-gpu` 1.26.0, the
  cu12 pair, `pydantic-ai-slim` 2.61.0, the `exclude-dependencies` guard and Python 3.13 are exactly
  where they were measured.
- Evidence for every number in §1 and §3–§4 is in
  `.aiw/worklogs/allice-integration-polish.md` (entries 7.2 at 10:26, 7.3 at 11:05, 7.4 at 11:18) and
  `.aiw/research/dependency-map-2026-10.md` §14–§16; the OSV/`pnpm audit` output above was produced in
  this pass (2026-10-30) and is not re-quoted from those entries.
