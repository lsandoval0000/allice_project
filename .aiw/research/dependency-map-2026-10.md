# Dependency map — Allice, as built (measured 2026-10-30)

Owner: explorer (SP-8 node 7.1). Status of this document: **reference for 7.2–7.5**. Nothing in it
bumps a version, changes a manifest or touches a lockfile.

Machine and tools used for every number below (one machine, one session, 2026-10-30):

| tool | version | command |
|---|---|---|
| pnpm | 11.22.0 | `pnpm -v` |
| node | v24.18.1 | `node -v` |
| cargo / rustc | 1.98.1 (797e8a9bc 2026-08-05) / 1.98.1 (48a229cea 2026-09-01) | `cargo --version`, `rustc --version` |
| uv | 0.13.1 (62faed335 2026-10-13 x86_64-pc-windows-msvc) | `uv --version` |
| Python (venv) | 3.13.16 | `core/.venv/Scripts/python.exe -V` |
| git HEAD | `6ee7ab3` "feat(skills): route a turn to a skill… (SP-7 branches 3-4)", 2026-10-28, 12 commits total | `git log --oneline -1` |

Working tree state matters for the counts: **`core/uv.lock`, `core/pyproject.toml`,
`src-tauri/Cargo.toml` and `package.json` are modified but uncommitted** (`git status --short`), so
"today" ≠ "HEAD". Both numbers are given wherever they differ.

---

## 1. Inventory — every manifest and lockfile

| path | kind | count today | GR-010 (2026-10-27) | how measured |
|---|---|---|---|---|
| `package.json` | npm manifest | **5 runtime + 7 dev** (lines 31-36 / 22-29) | 5 + 7 | read; `Select-String -Path package.json -Pattern 'pixi\|tauri\|biome'` |
| `pnpm-lock.yaml` | npm lock | **129 package entries + 129 snapshots**, `lockfileVersion: "9.0"` (line 1) | 129 packages | section slice count, see §2 |
| `pnpm-workspace.yaml` | pnpm settings | **`minimumReleaseAgeExclude` only (line 1)** — no `minimumReleaseAge` anywhere in the repo | same | `Select-String -Pattern 'minimumReleaseAge'` over all non-ignored `*.yaml/*.yml/*.json/*.npmrc` → one hit |
| `src-tauri/Cargo.toml` | cargo manifest | **7 normal + 1 windows-only normal + 1 build-dep + 0 dev-deps** | same shape | read; `[dev-dependencies]` is a comment saying "Nothing test-only today" (line 48) |
| `src-tauri/Cargo.lock` | cargo lock | **507 crates** (`version = 3`) | 507 | `(Select-String -Path src-tauri\Cargo.lock -Pattern '^name = ').Count` |
| `core/pyproject.toml` | uv manifest | **20 runtime + 6 dev** declared (lines 7-50 / 52-63) | 12 runtime + 5 dev (at `38cbb29`) | read; `git show 38cbb29:core/pyproject.toml` for the baseline |
| `core/uv.lock` | uv lock | **119 packages** (`version = 1`, `revision = 5`) — **111 at HEAD** | 85 | `(Select-String -Path core\uv.lock -Pattern '^\[\[package\]\]').Count`; `uv tree` prints `Resolved 119 packages`; `uv lock --check` → exit 0 |
| `core/.python-version` | interpreter pin | **3.13** | 3.13 | read (line 1) |

Absent, checked today (`Test-Path` → False): `rust-toolchain.toml`, `.nvmrc`, `.npmrc`,
`requirements*.txt` (root and `core/`), any `packageManager`/`engines` field in `package.json`,
`Makefile`/`justfile`, `.pre-commit-config.yaml`, and **`.github/`** (also no `.gitlab-ci.yml`,
`azure-pipelines.yml`, `Jenkinsfile`, `.circleci`, `.travis.yml`). See §8.

---

## 2. npm ecosystem

Commands and what each one is good for:

| command | output here | note |
|---|---|---|
| `pnpm list --depth Infinity` | tail line **`147 packages`** | pnpm's own counter: it reports optional platform variants as children (all 10 `@biomejs/cli-*`, all 11 `@tauri-apps/cli-*`, 20 `@typescript/typescript-*`, …) |
| `pnpm list --depth Infinity --json` → walk | **118** unique `name@version` instances | the same tree, de-duplicated |
| lock `packages:` section (lines 48-1179) / `snapshots:` (1180-end) | **129 / 129** | authoritative |
| `node_modules/.pnpm` directories | **68** | what is actually installed for win32-x64; `Get-ChildItem node_modules\.pnpm -Directory -Filter '*darwin*'` → **none** |

Runtime vs dev, from the lock's `importers..` graph (16 vs 113, no overlap at all):

- **Runtime (16 instances, all shipped into `dist/`):** `pixi.js 8.22.0`, `@jannchie/pixi-live2d-display 1.4.0`,
  `@tauri-apps/api 2.12.4`, `@tauri-apps/plugin-http 2.8.3`, `@tauri-apps/plugin-store 2.5.0`,
  plus pixi's own tree: `@pixi/colord 2.9.6`, `@types/earcut 3.2.4`, `@webgpu/types 0.1.74`,
  `@xmldom/xmldom 0.8.15`, `earcut 3.2.4`, `eventemitter3 5.0.4`, `gifuct-js 2.1.2`,
  `js-binary-schema-parser 2.0.3`, `ismobilejs 1.1.1`, `parse-svg-path 0.2.0`, `tiny-lru 11.4.7`.
- **Dev (113 instances):** `@biomejs/biome 2.6.3`, `@tauri-apps/cli 2.12.4`, `typescript 7.0.2`,
  `vite 8.3.5`, `vitest 5.0.5`, `happy-dom 21.0.4`, `@types/node 26.6.5` and their trees.

Shipped npm artefact: `vite build` → **`dist/` = 83 files, 18.6 MB**, embedded into the binary by
`tauri-codegen`. Largest members are the bundled Live2D pack (`dist/models/allice/textures/*.png`
5.7 MB + 4.6 MB, `allice.moc3` 3.7 MB) and **`.js.map` source maps** — `vite.config.ts:24` sets
`sourcemap: true`, so the maps ship too (an adjacent observation, not a dependency fact: nothing here
changes it).

---

## 3. Rust / cargo ecosystem

`cargo tree -d` on the host target (`x86_64-pc-windows-msvc`) prints **44 duplicate blocks covering
21 distinct crate names**. That pair of numbers is the baseline batch 4's "`cargo tree -d` must not
grow" is measured against — quote both, because most duplicate blocks are the *same* version reached
through two feature-sets (`bitflags 2.13.2`, `foldhash 0.2.0`, `idna 1.1.0`, `percent-encoding 2.3.2`,
`semver 1.0.28`, `serde_core 1.0.229`, `serde_json 1.0.154`, `smallvec 1.16.4`, `tauri-utils 2.10.2`,
`time 0.3.55`, `uuid 1.29.0`, `windows-sys 0.61.2`).

Direct dependencies (`src-tauri/Cargo.toml`):

| crate | version | line | role |
|---|---|---|---|
| `serde` | 1.0.229 | 13 | settings / command payloads |
| `serde_json` | 1 (`preserve_order`) | 20 | document order preserved for the one-shot migration |
| `tauri` | 2 (`tray-icon`) | 23 | shell |
| `tauri-plugin-global-shortcut` | 2 (→ 2.4.1) | 26 | push-to-talk |
| `tauri-plugin-http` | 2 (→ 2.8.3) | 27 | model gateway |
| `tauri-plugin-single-instance` | 2.5.4 | 30 | second launch focuses |
| `tauri-plugin-store` | 2 (→ 2.5.0) | 31 | `settings.json` |
| `windows-sys` | 0.61 (→ 0.61.2), 4 features | 40-45 | job objects, window styles, Run key |
| `tauri-build` | 2 (→ 2.7.4) | 10 | build-dep only |

Shipped: everything reachable from `allice` is statically linked into `Allice.exe`; the build-dep tree
(`tauri-build`, `tauri-codegen`, `tauri-macros`, `cargo_toml`, `embed-resource`, …) runs at build time
only. There are **no dev-dependencies** today.

Version skew worth knowing before "move Tauri together" (batch 3): the crate `tauri` resolves to
**2.12.5** (`Cargo.lock`), while the JS side is **`@tauri-apps/api 2.12.4` and `@tauri-apps/cli 2.12.4`**
(`pnpm-lock.yaml` importers). The plugin pairs are aligned today (`plugin-http` 2.8.3 both sides,
`plugin-store` 2.5.0 both sides).

---

## 4. Python / uv ecosystem

| count | value | command |
|---|---|---|
| lock entries | **119** | `grep -c '^\[\[package\]\]' core/uv.lock` (PowerShell equivalent above) |
| distinct names | **117** | `av` and `numpy` appear twice |
| runtime-reachable at 3.13/win32 | **91** | marker walk over the lock (script below) |
| dev-only reachable | **17** | same walk, dev group added |
| unreachable on Windows | **10** | same walk (details §6) |
| installed in `core/.venv` | **108** third-party (109 `*.dist-info` incl. the editable project) | `(Get-ChildItem core\.venv\Lib\site-packages -Directory -Filter *.dist-info).Count` → 109 |

The runtime/dev walk was a ~40-line script that evaluates each edge's PEP 508 marker against
`{"sys_platform":"win32","platform_system":"Windows","os_name":"nt","python_version":"3.13",…}` and
follows `extra = [...]` on the edges — `runtime 91 + dev-only 17 + unreachable 10 + the project = 119`.
It is reproducible as: `python` + `tomllib` + `packaging.markers.Marker` over `core/uv.lock`; the
one-line sanity check is that `uv tree` itself prints `Resolved 119 packages` and 108 of them are
installed.

Declared runtime (20, `core/pyproject.toml`): `fastapi>=0.115`:8, `fastembed==0.9.1`:10,
`faster-whisper>=1.2`:11, `kokoro-onnx>=0.6.1`:12, `misaki>=0.9.4`:13, `numpy>=2.4.6`:14,
`nvidia-cublas-cu12>=12.4 (win32)`:18, `nvidia-cudnn-cu12>=9.1 (win32)`:19,
`onnxruntime-gpu[cuda,cudnn]>=1.26,<1.27`:24, `opencv-python-headless>=4.10,<5`:29, `pydantic>=2.10`:30,
`pydantic-ai-slim[openai,anthropic]==2.61.0`:31, `pyyaml>=6`:36, `sounddevice>=0.5.6`:37,
`sqlite-vec==0.1.9`:38, `uvicorn>=0.34`:39, `mss==10.2.0`:46, `pyautogui==0.9.54`:47,
`pyperclip==1.11.0`:48, `pywinauto==0.6.9`:49.

Declared dev (6, `[dependency-groups] dev`): `httpx>=0.28`:54, `mypy>=1.15`:55, `pyinstaller>=6.11`:59,
`pytest>=8.3`:60, `pytest-asyncio>=0.25`:61, `ruff>=0.11`:62.

Pytest configuration that matters to every gate transcript in 7.2–7.5 (`core/pyproject.toml:171`):
`addopts = "-ra -m \"not gpu and not embedding and not live and not notepad and not e2e\" --strict-markers"`
with the five markers at 172-178. So `uv run pytest -q` is **the suite minus five deselected classes**;
`-m gpu`, `-m notepad`, `-m live`, `-m e2e` are separate, named runs.

---

## 5. What "shipped" means now — the spec, not `pyproject.toml`

The installer carries a frozen onedir sidecar whose contents are decided by `core/allice-core.spec`
(`COLLECT_ALL` 89-111, `COPY_METADATA` 115-160, the CUDA filter 216-218 and 279-282, `EXCLUDES`
240-258) and asserted after the build by `scripts/build-sidecar.ps1` (`$requiredFiles` 77-97,
`$forbiddenFiles` 102-105). `src-tauri/tauri.conf.json:35-38` copies
`../core/dist-sidecar/allice-core/` → `sidecar/` and `../assets/vad` → `assets/vad`, `targets: ["nsis"]`.

Measured bundle on disk today (`core/dist-sidecar/allice-core/`):

| item | measured |
|---|---|
| whole tree | **1,047 files, 0.43 GB** |
| `allice-core.exe` | 28,229,838 B |
| `allice-sandbox.exe` (skill child, onefile) | 8,436,860 B |
| `site-packages/` top-level entries | **76** = 33 real dirs + **43 `*.dist-info`** |
| biggest subtrees | `cv2` 109.9 MB, `av.libs` 64.1, `ctranslate2` 61.0, `onnxruntime` 33.6, `numpy.libs` 20.2, `espeakng_loader` 17.9, `misaki` 14.0, `PIL` 12.9, `hf_xet` 8.9, `tokenizers` 7.5 |
| absent, as designed | `nvidia/` (0 dirs), `onnxruntime/capi/onnxruntime_providers_cuda.dll` |
| absent, verified by probe | `pytest`, `mypy`, `ruff`, `PyInstaller`, `tkinter` → `Test-Path` False for all |
| present but only as PyInstaller's shim | `setuptools/` — its sole child is `_vendor/` (see consequence 1 below) |

The 43 distributions that carry metadata in the tree: `anthropic, anyio, av, click, comtypes,
ctranslate2, espeakng_loader, fastapi, fastembed, faster_whisper, genai_prices, griffelib, hf_xet,
httpcore2, httpx2, huggingface_hub, kokoro_onnx, logfire_api, misaki, mss, numpy, onnxruntime_gpu,
openai, opencv_python_headless, opentelemetry_api, phonemizer, pillow, pyautogui, pydantic,
pydantic_ai_slim, pydantic_core, pydantic_graph, pyperclip, pywin32, pywinauto, pyyaml, sounddevice,
sqlite_vec, starlette, tiktoken, tokenizers, tqdm, uvicorn`.
(The remaining pure-Python runtime packages live inside the PYZ archive inside `allice-core.exe`; a
missing `dist-info` is *not* proof of a missing module — only a missing *directory* is, which is how
the dev stack was ruled out.)

### The three-way split, per ecosystem

| ecosystem | **shipped** | **downloaded, not shipped** | **dev-only (never ships)** |
|---|---|---|---|
| npm | the **16** runtime instances → `dist/` (83 files, 18.6 MB) | — | the **113** dev instances |
| cargo | everything reachable from `allice` → `Allice.exe` | — | build-dep tree (build time only); 0 dev-deps |
| uv | **84** = 91 runtime-reachable − 7 `nvidia-*`; 43 with metadata in the tree | **7 `nvidia-*`** = `dist-payload/` **23 files, 2,359.51 MB** (`nvidia/` in the venv is 171 files / 2,456.32 MB) | **17**: `altgraph, ast-serialize, iniconfig, librt, mypy, mypy-extensions, pathspec, pefile, pluggy, pygments, pyinstaller, pyinstaller-hooks-contrib, pytest, pytest-asyncio, pywin32-ctypes, ruff, setuptools` |

Two consequences the builder should carry into 7.3/7.4:

1. **A dev-declared package can ship.** `setuptools 84.2.1` enters only through `pyinstaller`
   (`uv.lock` reverse edge: `setuptools <- pyinstaller`), yet a `setuptools/` directory exists in the
   shipped tree. Any uv dev-only bump must therefore re-run `powershell -File scripts/build-sidecar.ps1`
   — not just pytest.
2. **A runtime package can be excluded by the spec.** The 7 `nvidia-*` packages are runtime
   dependencies in `pyproject.toml:18-19` and in `onnxruntime-gpu[cuda,cudnn]`'s extras, and the spec
   deliberately drops them (`allice-core.spec:85-88, 216-218`). Reachability alone does not tell you
   what a user receives.

---

## 6. Cross-platform-only packages — unreachable on Windows

Python (**10** entries, none installed, none in the bundle; `uv.lock` markers cited):

| package | version | marker / why | lock evidence |
|---|---|---|---|
| `pyobjc-core` | 12.2.2 | `sys_platform == 'darwin'` | uv.lock:1987, 2263 |
| `pyobjc-framework-cocoa` | 12.2.2 | dependency of `pyobjc-framework-quartz` | uv.lock:2279 |
| `pyobjc-framework-quartz` | 12.2.2 | `sys_platform == 'darwin'` (pyautogui's macOS Quartz backend) | uv.lock:1988, 2298 |
| `rubicon-objc` | 0.5.7 | `sys_platform == 'darwin'` — `mouseinfo`'s macOS backend (pyautogui → mouseinfo) | uv.lock:1362 |
| `python-xlib` | 0.33 | `sys_platform == 'linux'` — `pywinauto`'s Linux backend | uv.lock:2431 |
| `python3-xlib` | 0.15 | `sys_platform == 'linux'` — `mouseinfo`'s Linux backend | uv.lock:1361, 2390 |
| `macholib` | 1.16.4 | `pyinstaller`'s macOS-only dependency | §5, `uv.lock` reverse edge |
| `av 18.1.0` | 18.1.0 | interpreter fork (`python_full_version < '3.12'`); 3.13 gets `av 19.0.2` | uv.lock:235-236, 706-707 |
| `numpy 2.4.6` | 2.4.6 | interpreter fork (`python_full_version < '3.12'`); 3.13 gets 2.5.4 | uv.lock:38 vs 39 |
| `httpx2-jsfetch` | 1.0 | `sys_platform == 'emscripten'` (wasm-only variant of `httpx2`) | uv.lock:846 |

The accept line names `pyobjc-*`, `python-xlib`, `python3-xlib` — all present as named, and the list
above adds the four the same rule catches (`rubicon-objc`, `macholib`, and the two interpreter forks).

npm: **57 lock entries are `os:`/`cpu:`-gated away from Windows** (68 entries carry `os:`/`cpu:` at
all; 11 allow win32). Families: `@biomejs/cli-{android,linux,darwin}-*` (8), `@rolldown/binding-*`
non-win32 (13), `@tauri-apps/cli-{darwin,linux}-*` (8), `@typescript/typescript-*` non-win32 (18),
`lightningcss-*` non-win32 (9), and `fsevents 2.3.3` (`os: ['darwin']`, vite's optional). None is
installed on this machine — `node_modules/.pnpm` contains no `*darwin*` directory.

cargo: `windows-sys 0.45.0` (← `jni` ← `tao`, Android) and `windows-sys 0.52.0` (← `ring`, non-Windows
edge) exist in `Cargo.lock` but are **not compiled for win32-msvc** (`cargo tree -i windows-sys@0.45.0`
→ "nothing to print"; they appear only under `--target all`). `reqwest 0.13.5` (← `tauri`) is in the
same class.

---

## 7. Structural hazards — and which of them are actually in the binary

| hazard | in `Cargo.lock` | **compiled into Allice.exe (win32-msvc)** | who pulls it | what breaks if you "just bump it" |
|---|---|---|---|---|
| `reqwest` | **0.12.28 + 0.13.5** | **0.12.28 only** | 0.12.28 ← `tauri-plugin-http`; 0.13.5 ← `tauri` (non-Windows edge, absent under `cargo tree -i reqwest@0.13.5`) | `cargo update -p reqwest` is ambiguous in a workspace with two majors; the live HTTPS path (`/health`, one `mimo-v2.6-flash` turn) is carried by 0.12.28 through `plugin-http` |
| `windows-sys` | **0.45.0 / 0.52.0 / 0.59.0 / 0.61.2** | **0.59.0 + 0.61.2** | 0.45 ← `jni`/android; 0.52 ← `ring` (non-Windows); 0.59 ← `global-hotkey`; 0.61.2 ← `allice` + `tokio`/`mio`/`tray-icon`/`window-vibrancy`/`winreg`… | bumping 0.61 duplicates the one the app calls directly (`Cargo.toml:40-45`) and adds a fifth major to the lock; the do-not-bump row is the *app's* 0.61, not the transitive ones |
| `indexmap` | **1.9.3 + 2.14.2** | **both** (1.9.3 ← `schemars 0.8`/`serde_with`; 2.14.2 ← `serde_json`, `h2`, `plist`, `toml`) | two hashbrown majors too (`0.12.3`, `0.17.1`) | `serde_json`'s `preserve_order` (`Cargo.toml:20`) depends on indexmap 2.x staying; a leaf bump that drags schemars forward would collapse both — good, but it must be *measured*, not assumed |
| `numpy` | **2.4.6 + 2.5.4** | n/a (Python) | interpreter fork: `<3.12` vs `>=3.12` (`uv.lock:38-39`) | the lock is interpreter-forked, so a bump's diff is bigger than one entry; `av` forks the same way (18.1.0 / 19.0.2) |
| `base64` / `syn` / `getrandom` | 3 versions each | 2 / 2 / 3 | `swift-rs`, `proc-macro-error`, `ring`/`tauri`/`uuid` | plain noise; do not "clean up" by hand |
| `pnpm-workspace.yaml` quarantine | `minimumReleaseAgeExclude` with **no `minimumReleaseAge`** (line 1) | n/a | — | the exclusion list currently excludes nothing, because the delay it excludes from does not exist → batch 1 (node 7.2) |
| no `packageManager` field, no `.npmrc`, no `rust-toolchain.toml` | — | — | — | the toolchain is whatever the machine has (pnpm 11.22.0, node v24.18.1, rustc 1.98.1 vs `rust-version = "1.77.2"` at `Cargo.toml:7`); Dependabot's npm updater will use its own pnpm |

Not a hazard but a fact to quote when a bump diff looks large: `core/uv.lock` is `version = 1`,
`revision = 5`, `requires-python = ">=3.11"` while the machine runs **3.13.16** and `core/.python-version`
pins **3.13**. Every native wheel (`numpy`, `av`, `ctranslate2`, `onnxruntime-gpu`, `cv2`, `pywin32`,
`pydantic-core`, `py_rust_stemmers`) is per-ABI, which is why Python 3.13 is a hold and not a bump.

---

## 8. No CI, and what that costs

- `.github/` **does not exist** (`Test-Path .github` → False) and neither does any other CI config
  (§1). Consequence for this branch: **an alert can exist while no update PR can be opened**, and
  **no gate runs on a bump**. Every batch's evidence is a pasted command transcript in the worklog —
  exactly as the worklogs already record validation.
- Do not claim test automation anywhere. The suites exist and are real
  (`uv run pytest -q`, `pnpm vitest run`, `cargo test`), but *nothing runs them automatically*.
- Last recorded gate figures, for reference only (**not re-run in this pass**):
  `ruff` clean, `mypy` 139 files, **1375 pytest / 14 deselected**, biome 90, tsc clean,
  **492 vitest / 30 files**, fmt/clippy clean, **82 cargo** (GR-030, `.aiw/global-plan.md:55`);
  **1380 pytest** after the `MAX_TASK_ERRORS` pass (GR-032, `.aiw/global-plan.md:58`).
  Known standing red: `ruff format --check` was red repo-wide at 19 files (GR-017,
  `.aiw/global-plan.md:42`) — a formatting debt the hygiene pass inherits, not a dependency fact.
- Node 7.2 creates `.github/` (`dependabot.yml` with exactly three `updates:` — npm `/`, cargo
  `/src-tauri`, uv `/core`; `SECURITY.md`; `CODEOWNERS`) and joins
  `minimumReleaseAgeExclude` with a real `minimumReleaseAge` (or removes it and records why).

### The one unnamed advisory

GitHub reports **one moderate Dependabot advisory on the default branch** — observed from the push
banner and recorded as such (`.aiw/worklogs/allice-avatar-overlay.md:141`, GR-010
`.aiw/global-plan.md:35`). It is **not identifiable from the tree**: no manifest, lockfile, worklog or
plan names the package or ecosystem. Who must look: whoever has the repository's **Security tab**
(the maintainer — the orchestrator cannot read GitHub from the repo). Until then node 7.5's row reads
`not identifiable from the tree — needs the security tab`, with `reachable?` left open rather than
guessed.

---

## 9. Do-not-bump list (verbatim from GR-010 / SP-8 R-013) with file:line evidence

Every row is a **hold**, not a "never touch": each carries the gate that would catch a regression if
it is ever deliberately moved (batch 9, one at a time, with a recorded decision).

| # | held | evidence (file:line) | reason | gate if ever moved |
|---|---|---|---|---|
| 1 | `@jannchie/pixi-live2d-display` **1.4.0** | `package.json:32`; reason in `src/pages/overlay/model.ts:161-188` | Cubism 6 moved `drawables.renderOrders` to the model root; `model.ts` aliases it back (`drawables.renderOrders = raw.renderOrders`, line 188) and binds raw `WebGLTexture` handles (`model.ts:20`) — a bump can move both | launch the overlay: model renders, mood/lip-sync/`idle` still drive it, no `renderOrders` crash |
| 2 | `pixi.js` **8.x** | `package.json:36` (`^8.22.0`), resolved `8.22.0`; peer `^8` from the live2d package | the live2d package peers on `^8`; Pixi 9 is a major with a texture-system change | `pnpm vitest run` + the overlay live check (same as row 1) |
| 3 | the **`tauri` 2.x family, JS in lockstep** | `src-tauri/Cargo.toml:10,23,26,27,30,31`; `package.json:24,33,34,35`; today `tauri 2.12.5` vs `@tauri-apps/api`/`cli` `2.12.4` | never half a pair; a crate/JS skew is the failure mode this rule exists for | `cargo test` + `pnpm tauri build --no-bundle` + a capability smoke pass (every window still opens with its permissions) |
| 4 | `windows-sys` **0.61** | `src-tauri/Cargo.toml:40-45` (4 features incl. `Win32_System_Registry`) | the app calls it directly for job objects, window styles and the Run key; 0.61.2 is what Tauri 2 already links, so it adds no crate | `cargo test` (the sidecar-spawn and `settings` pins) + `autostart_get/set` round-trip in a release build |
| 5 | `onnxruntime-gpu` **< 1.27** | `core/pyproject.toml:20-24` | 1.26.x is the last PyPI build linked against CUDA 12; 1.27+ wants CUDA 13 | `uv run pytest -q -m gpu` + one live voice turn on the packaged build (`/voice/status` reports `sttDevice`) |
| 6 | the **cu12 stack** (`nvidia-cublas-cu12`, `nvidia-cudnn-cu12`, and the `[cuda,cudnn]` extras) | `core/pyproject.toml:15-19`; `onnxruntime-gpu[cuda,cudnn]` at `:24`; DLL registration in `core/allice_core/voice/stt.py` | `ctranslate2` links cuBLAS 12 / cuDNN 9 at run time; the payload is *downloaded*, so a different major silently breaks a downloaded tree | `pnpm payload:build` + `-m gpu` + `GET /voice/prefetch` reaching `cuda:"done"` |
| 7 | `pydantic-ai-slim` **==2.61.0** | `core/pyproject.toml:31` | exact pin; the agent layer, tool registry and `capture_run_messages` grounding all sit on its API | `uv run pytest -q` (agent/control/skills suites) + one live turn |
| 8 | `[tool.uv] exclude-dependencies = ["onnxruntime"]` | `core/pyproject.toml:72-77` | two ONNX Runtime distributions in one venv leave the CPU build's files in `site-packages` next to the GPU package | after any uv change: `uv sync --locked` into a clean venv, then `python -c "import onnxruntime; print(onnxruntime.get_available_providers())"` must list the CUDA provider (not the CPU-only build) |
| 9 | **Python 3.13** | `core/.python-version:1`; `core/pyproject.toml:6` (`>=3.11`) | every native wheel is per-ABI, and the frozen tree is built against 3.13 | rebuild the sidecar (`pnpm sidecar:build`) and re-run the full Python gate on the new interpreter |
| 10 | `rust-version = "1.77.2"` (carried from GR-010, not in R-013's list) | `src-tauri/Cargo.toml:7` | MSRV is a promise to the build machine, not a lock entry | `cargo build` on the pinned toolchain — note today's machine is rustc 1.98.1, so the promise is untested here |

---

## 10. Added since 2026-10-27 (85 → 119)

Baseline = **85 packages**, the count GR-010 mapped (`.aiw/global-plan.md:35`), verified at commits
`38cbb29` (2026-10-24, base) and `7e0c58b` (SP-4/SP-9): both `core/uv.lock` files hold exactly 85
`[[package]]` blocks. Declared dependencies went **12 runtime → 20** and **5 dev → 6** in the same
window (`git show 38cbb29:core/pyproject.toml` vs `core/pyproject.toml`). Attribution below is by
**first commit whose lock contains the package** (a walk over all 12 commits), cross-checked against
the comments in `core/pyproject.toml`.

| added | version | first in | declared by | shipped? |
|---|---|---|---|---|
| `fastembed` | 0.9.1 | `2b2e1eb` SP-5 (memory) | `pyproject.toml:10` | yes (COLLECT_ALL) |
| `sqlite-vec` | 0.1.9 | `2b2e1eb` SP-5 | `pyproject.toml:38` | yes (`sqlite_vec/vec0.dll`) |
| `huggingface-hub` | 1.33.0 | `2b2e1eb` SP-5 | transitive (fastembed) | yes |
| `pillow` | 13.0.0 | `2b2e1eb` SP-5 | transitive (fastembed → also `pyscreeze`) | yes (`PIL` 12.9 MB) |
| `loguru`, `mmh3`, `py-rust-stemmers`, `win32-setctime` | — | `2b2e1eb` SP-5 | transitive (fastembed) | yes (loguru/win32-setctime are pure-Python in the PYZ) |
| `pywinauto` | 0.6.9 | `314bff4` SP-6 branch 3 | `pyproject.toml:49` | yes |
| `pyautogui` | 0.9.54 | `314bff4` SP-6 b3 | `pyproject.toml:47` | yes |
| `pyperclip` | 1.11.0 | `314bff4` SP-6 b3 | `pyproject.toml:48` | yes |
| `mss` | 10.2.0 | `314bff4` SP-6 b3 | `pyproject.toml:46` | yes |
| `pywin32` | 312 | `314bff4` SP-6 b3 | transitive (pywinauto) | yes (`win32/`, `pythonwin/`, `pywin32_system32/`) |
| `comtypes` | 1.4.17 | `314bff4` SP-6 b3 | transitive (pywinauto) | yes |
| `pyscreeze` | 1.0.1 | `314bff4` SP-6 b3 | transitive (pyautogui) | yes |
| `pygetwindow`, `pymsgbox`, `pytweening`, `pyrect`, `mouseinfo`, `six` | — | `314bff4` SP-6 b3 | transitive (pyautogui/pywin32) | yes |
| `pyobjc-core`, `pyobjc-framework-cocoa`, `pyobjc-framework-quartz`, `rubicon-objc`, `python-xlib`, `python3-xlib` | 12.2.2 / 0.5.7 / 0.33 / 0.15 | `314bff4` SP-6 b3 | transitive (pyautogui/pywinauto's mac/linux backends) | **no — unreachable on Windows** (§6) |
| **`opencv-python-headless`** | **4.14.0.94** | **uncommitted** (worktree) | `pyproject.toml:25-29`, comment names **SP-7 node 5.1** (webcam) | yes (`cv2` 109.9 MB — the single largest shipped package) |
| `pyinstaller` | 6.22.3 | uncommitted | `pyproject.toml:56-59`, comment names **SP-8 node 4.1** | no (EXCLUDES), but see setuptools below |
| `altgraph` | 0.17.5 | uncommitted | transitive (pyinstaller, via macholib) | no |
| `macholib` | 1.16.4 | uncommitted | transitive (pyinstaller) | no — darwin-only |
| `pefile` | 2024.8.26 | uncommitted | transitive (pyinstaller) | no |
| `pyinstaller-hooks-contrib` | 2026.9 | uncommitted | transitive (pyinstaller) | no |
| `pywin32-ctypes` | 0.2.3 | uncommitted | transitive (pyinstaller) | no |
| `setuptools` | 84.2.1 | uncommitted | transitive (pyinstaller) | **yes — PyInstaller's `_vendor` shim ends up in `site-packages/`** |

Two corrections to the accept line's "added since 2026-10-27" list, both measured:

- **`pyyaml` was not added.** `pyyaml 6.0.3` is present in the 85-package baseline lock (transitive
  via `ctranslate2`). What changed in SP-7 was that it became a **declared direct** dependency
  (`core/pyproject.toml:32-36`) — the lock entry predates 2026-10-27. Same class: `pillow`
  (`fastembed`), `pywin32`/`comtypes`/`pyscreeze` (transitive, not declared).
- **`opencv-python-headless` is declared but not committed**: the `pyproject.toml` line and the lock
  entry are both in the working tree only (`git status --short` shows `M core/pyproject.toml`,
  `M core/uv.lock`; `git show 6ee7ab3:core/uv.lock` has no `opencv-python-headless`).

Rust and npm added nothing in this window: `Cargo.lock` is 507 at **every one of the 12 commits**, and
`pnpm-lock.yaml` is unmodified (`git status` clean for it). The only Rust change is a **feature** —
`Win32_System_Registry` added to the existing `windows-sys` (`src-tauri/Cargo.toml:43`), no new crate.

---

## 11. Counts that differ from the accept line / sub-plan (read this before quoting numbers)

| source says | measured today | delta and why |
|---|---|---|
| `uv.lock` **112** packages (SP-8 7.1 accept, R-013) | **119** | +7 = the PyInstaller chain (`pyinstaller 6.22.3`, `altgraph`, `macholib`, `pefile`, `pyinstaller-hooks-contrib`, `pywin32-ctypes`, `setuptools`). 112 is consistent with **committed HEAD 111 + the uncommitted `opencv-python-headless`** — probably the lock's state when the sub-plan was written; node 4.1 landed the PyInstaller chain afterwards. (Inference, not a recorded measurement: no intermediate lock survives.) |
| `Cargo.lock` **507** crates | **507** | unchanged, at every commit |
| `package.json` 5 runtime + 7 dev | **5 + 7** | unchanged |
| `pnpm-lock.yaml` "129 packages" (GR-010) | **129 entries / 129 snapshots** | unchanged; `pnpm list` prints 147 because it counts optional platform variants as children — quote the lockfile when a number must be exact |
| `numpy` "2.4.6/2.5.4" | **2.4.6 (<3.12) and 2.5.4 (≥3.12)** | confirmed; a third fork exists in `av` (18.1.0/19.0.2) that the accept line does not name |
| "the CUDA payload (~2.4 GB)" | `dist-payload` **23 files / 2,359.51 MB**; venv `nvidia/` **2,456.32 MB** | two different numbers for two different trees — use the payload's when talking about the download, the venv's when talking about the freeze |
| "packaged tree ~0.43 GB" | **0.43 GB / 1,047 files** | confirmed |
| `cv2` ~110 MB, `onnxruntime` ~34 MB, `av.libs` ~64 MB, `ctranslate2` ~61 MB | **109.9 / 33.6 / 64.1 / 61.0 MB** | confirmed |

---

## 12. What to do, in which order (matches GR-010's batches and SP-8 nodes 7.2-7.5)

GR-010's ten-batch order (`.aiw/worklogs/planning.md:107`) mapped onto this branch. One commit per
batch; no lockfile regeneration outside its batch; every gate pasted, because there is no CI (§8).

| batch | content | SP-8 node | gate that must pass (transcript pasted) | why it sits here |
|---|---|---|---|---|
| **0** | baseline: record today's numbers **before** any bump | 7.3/7.4 preamble | `uv run pytest -q`; `uv run ruff check .`; `uv run mypy .`; `pnpm biome check .`; `pnpm exec tsc --noEmit`; `pnpm vitest run`; `cargo test`; `cargo tree -d` (must print 21 names / 44 blocks, §3) | you cannot prove "did not grow" without the before-picture; also the last recorded figures in §8 are stale relative to the tree |
| **1** | arm the net: `.github/dependabot.yml` (3 ecosystems), `SECURITY.md`, `CODEOWNERS`, real `minimumReleaseAge` | **7.2** | `pnpm install --frozen-lockfile` still resolves; YAML parses; the three `updates:` dirs exist (`/`, `/src-tauri`, `/core`) | without it, no PR can exist for the unnamed advisory and no future bump has a reviewer |
| **2** | npm **dev-only** patch/minor (`biome`, `typescript`, `vite`, `vitest`, `happy-dom`, `@types/node`) | **7.3** | `pnpm biome check .` + `pnpm exec tsc --noEmit` + `pnpm vitest run` green | touches 113 dev instances, 0 shipped ones — the cheapest possible first bump |
| **3** | **Tauri JS + Rust in lockstep** (`tauri`, `tauri-build`, `tauri-plugin-*`, `@tauri-apps/api`/`cli`/`plugin-*`) | **7.3** | `cargo test` + `pnpm tauri build --no-bundle` + capability smoke (every window opens with its permissions) | the family must move together; today's 2.12.5-vs-2.12.4 skew (§3) is exactly what this batch removes — or keeps, deliberately |
| **4** | cargo **leaf** crates | **7.3** | `cargo tree -d` must not grow past 21 names / 44 blocks; `cargo test` + `cargo clippy --all-targets -- -D warnings` | leaves are safe only if the duplicate count is held as a number |
| **5** | cargo **runtime-critical** (`rustls`, `ring`, `reqwest`, `serde`, `tokio`) | **7.3** | `cargo test` + one live HTTPS path: `/health` plus one `mimo-v2.6-flash` turn | 0.12.28 is the only reqwest compiled on Windows (§7); TLS changes show up as a live failure, not a test failure |
| **6** | uv **dev-only** (`httpx`, `mypy`, `pytest`, `pytest-asyncio`, `ruff`, and **`pyinstaller`**) | **7.4** | `uv run pytest -q` + `uv run mypy .` + `uv run ruff check .`; **and** `powershell -File scripts/build-sidecar.ps1 -VerifyOnly` if `pyinstaller` moved, because its `setuptools` shim lands in the bundle (§5) | dev-only in `pyproject.toml`, not inert in the artefact |
| **7** | uv **runtime** (`fastapi`, `uvicorn`, `pydantic`, `openai`/`anthropic` extras, `fastembed`, `faster-whisper`, …) | **7.4** | `uv run pytest -q` + `/health` + one live `mimo-v2.6-flash` turn | the HTTP surface and the model gateway are what a live turn exercises |
| **8** | uv **native/CUDA** (`onnxruntime-gpu` stays `<1.27`, cu12 wheels stay, `pydantic-ai-slim` stays `==2.61.0`, guard stays, Python stays 3.13) | **7.4** | `uv run pytest -q -m gpu` (or BLOCKED with the reason) + one live voice turn + `uv sync --locked` from a clean venv | the only batch that can silently break the *downloaded* payload, which no unit test covers |
| **9** | majors as recorded decisions (tauri 3, pixi 9, pydantic 3, Python 3.14, vite 9, typescript 8, numpy 3, onnxruntime 1.27+) | **not in SP-8** | one at a time, each with the row-1..10 gate of §9 | crossing the do-not-bump list is a decision with evidence, never a bump |
| — | triage record | **7.5** | `.aiw/research/dependency-alerts-2026-10.md`, one row per alert, `reachable?` from §5, verdict `patched`/`unreachable`/`held` + gate; the moderate advisory from §8 stays `not identifiable from the tree` until someone reads the security tab | ships last because `reachable?` needs this map |

Batch 1 is a hard predecessor of 2-8 (no gate exists to paste otherwise). Batches 2-5 and 6-8 are
independent of each other and can interleave; within 6-8 the order matters because batch 8's gate is
the expensive one.

---

## 13. What this map does not know

1. **The moderate advisory's package and ecosystem.** Not in the tree (§8). Needs the Security tab.
2. **Whether any *published* advisory is reachable.** `pnpm audit` needs the network and is not a gate
   (GR-010); nothing here claims a vulnerability status for any package — only reachability.
3. **The per-module contents of the PYZ.** `allice-core.exe` (28.2 MB) holds the pure-Python runtime;
   only distributions with `dist-info` are individually confirmed (§5). Directory probes are the
   limit of what "shipped" was measured to.
4. **Gate numbers on today's tree.** §8's figures are the last recorded ones; nothing was executed in
   this pass beyond the read-only commands quoted inline.
5. **`src-tauri/gen/` and `capabilities/`** are generated/config surfaces, not dependency manifests —
   deliberately out of scope here.

---

## 14. Batch 1 landed (SP-8 node 7.2, 2026-10-30) — the net is armed, and there is still **no CI**

Appended by the builder after arming the tooling. §8's fact is unchanged and is repeated here because
every later batch depends on it: **this repository has no CI.** `.github/workflows/` was not created and
must not be described as a gate. `dependabot.yml` can open a pull request; **nothing runs on it.** There is
no automatic test, lint or audit step, so **every bump's evidence is a pasted command transcript in
`.aiw/worklogs/allice-integration-polish.md`** — a green-looking PR means nothing until someone has run the
gate named in §12 and pasted the output.

What exists now, and what it does *not* do:

| added | what it is | what it is not |
|---|---|---|
| `.github/dependabot.yml` | three `updates:` entries — npm `/`, cargo `/src-tauri`, uv `/core` — each `weekly` (Monday 06:00 `Etc/UTC`), grouped (`tauri-2x-js` → `npm-development` → `npm-production`; `tauri-2x-crates` → `cargo-crates`; `uv-development` → `uv-runtime`) with the §9 holds as `ignore` entries (`>1.4.0` live2d, `>=9` pixi.js, `>=3` `@tauri-apps/*` and `tauri*`, `>=0.62` windows-sys, `>=1.27` onnxruntime-gpu, `>=13` cuBLAS / `>=10` cuDNN, `>2.61.0` pydantic-ai-slim) | it does not run anything, does not test, does not bump a lockfile by itself, and does not open the alert-driven PR for the unnamed advisory (§8) — that needs the security tab and a human |
| `.github/SECURITY.md` | the private reporting path (Security tab → Advisories → Report a vulnerability), supported version, the shipped/dev trust boundary, and the three "not a vulnerability here" classes | it promises no SLA and no bounty; it does not claim a scanner exists |
| `.github/CODEOWNERS` | `* @lsandoval0000` (derived from `git remote -v` → `lsandoval0000/allice_project`), with the manifests and lockfiles listed explicitly | it does not request review until branch protection exists, which needs the GitHub UI |
| `pnpm-workspace.yaml` | `minimumReleaseAge: 10080` (minutes = 7 days), so the existing `minimumReleaseAgeExclude` list finally excludes from a declared rule | it is not a gate on the lockfile's *content* provenance: it only delays newly published versions |

Two measured facts worth carrying into batches 2-8:

1. **The release-age rule is live, not decorative.** `pnpm install --frozen-lockfile` now prints
   `Verifying lockfile against supply-chain policies (129 entries)` → `✓ Lockfile passes` (exit 0), while
   the same command with `--config.minimumReleaseAge=600000` **fails** and names the offending entries
   (e.g. `@rolldown/binding-win32-x64-msvc@1.2.15 was published at 2026-10-21T13:01:16.798Z, within the
   minimumReleaseAge cutoff`). So the 129 locked entries all age past 7 days today, with **the youngest
   two days inside the window**: a bump resolved today is installable only from 2026-11-06 onward unless
   it is added to `minimumReleaseAgeExclude`.
2. **A security fix and a 7-day delay conflict, deliberately.** A patch published this morning cannot be
   installed for a week. The documented bypass is the `minimumReleaseAgeExclude` list, edited in the same
   commit as the fix (advisory in the message, gate in the worklog) — an explicit, reviewed action rather
   than a number quietly set to `0`. If batches 2-8 find the window blocks a legitimately urgent bump, the
   value is the thing to renegotiate, in a commit that says so.

---

## 15. Batches landed (SP-8 node 7.3, 2026-10-30) — two commits, two batches at a hard ceiling

Appended by the builder. Batches 3 and 4 of §12 landed; batches 2 and the npm half produced **no
commit** because nothing on this machine could legally move (evidence in
`.aiw/worklogs/allice-integration-polish.md`). Version facts only — the tables above are not rewritten.

| batch | outcome | before → after | duplicate gate |
|---|---|---|---|
| 1 · npm dev-only | **held** (7-day window) | `@biomejs/biome` 2.6.3 (2.6.4 published 2026-10-28, installable 2026-11-04); `@types/node` 26.6.5 (26.6.6 same day); `happy-dom` 21.0.4, `typescript` 7.0.2, `vite` 8.3.5, `vitest` 5.0.5 already newest | n/a (npm) |
| 2 · Tauri 2.x family | **held** (one member alone) | JS at max: `@tauri-apps/api`/`cli` 2.12.4, `plugin-http` 2.8.3, `plugin-store` 2.5.0. Rust at max: `tauri` 2.12.5, `tauri-build` 2.7.4, `plugin-global-shortcut` 2.4.1, `plugin-http` 2.8.3, `plugin-store` 2.5.0. Only delta: `tauri-plugin-single-instance` 2.5.4 → 2.5.5 (2026-10-28) | 44 → **45** blocks if taken |
| 3 · cargo leaves | **landed** `a8875fa` | `brotli` 9.0.0 → 9.1.1, `brotli-decompressor` 6.0.1 → 6.2.0, `erased-serde` 0.4.10 → 0.4.11, `utf8_iter` 1.0.4 → 1.1.0 (+ `utf_types` 1.0.0), `zcheapstr` 1.1.0 → 1.2.0 | 44 / 21 names → **44 / 21** |
| 4 · cargo runtime | **landed** `e663449` | `encoding_rs` 0.8.42 → 0.8.44 (reqwest 0.12.28's decoder). `reqwest` 0.12.28 (last 0.12), `rustls` 0.23.46, `ring` 0.17.14, `serde` 1.0.229, `tokio` 1.54.1 already at max | 44 / 21 → **44 / 21** |

`Cargo.lock` went **507 → 508** crates (one new transitive, `utf_types 1.0.0`). The `windows-sys` row of §9
is intact: `allice` still links `0.61.2`, and the lock still holds the same four majors
(0.45.0 / 0.52.0 / 0.59.0 / 0.61.2).

Two toolchain facts discovered while doing this, which the next batch's reader needs:

1. **cargo 1.98.1 re-derives the `windows-sys` edges of the lock on some writes.** The committed lock
   unified seven crates onto `0.61.2`; updating `rustix` (1.1.5 → 1.1.6) or `wasm-bindgen-futures`
   (0.4.79 → 0.4.80) makes the resolver hand them back their declared majors (`tempfile`,
   `winapi-util`, `rustix`, `errno`, `quinn-udp` → 0.52; `dirs-sys`, `winreg` → 0.59), which pulls a
   fifth `windows-sys` copy into the Windows build and splits one duplicate block (**44 → 45**). A
   `--precise` re-pin of an unchanged version does not do this. Both of those updates are therefore held,
   and the hold is why batch 3's tree stays at 44.
2. **`cssparser-macros` 0.7.1 declares `syn 2`, and the committed lock said `syn 3.0.9`.** Any lockfile
   write re-derives that one edge (`syn 3.0.9` → `syn 2.0.119`, both majors remain in the tree). It is
   cargo's opinion of a stale edge, not a bump, and it rode along with batch 3.

---

## 16. Batches landed (SP-8 node 7.4, 2026-10-30) — four commits, three batches, a Python tree that stayed at 119

Appended by the builder. Batches **6, 7 and 8** of §12 landed, plus the pre-batch commit the tree was
owed (first row below). Nothing above is rewritten: §4's counts, §9's hold table and §12's order stay as
measured, and every delta is here. **`core/uv.lock` is still 119 `[[package]]` blocks / 117 names, 108
installed**, `requires-python` is untouched and `core/.python-version` still pins **3.13** (3.13.16 in the
working venv and in the clean environment the last gate built).

| commit | batch | before → after |
|---|---|---|
| `cd2376c` | **pre-batch** — the declarations §10 row 16 and §11 already flagged as uncommitted, committed as themselves rather than folded into a bump | `opencv-python-headless 4.14.0.94` and the `pyinstaller 6.22.3` chain (`altgraph 0.17.5`, `macholib 1.16.4`, `pefile 2024.8.26`, `pyinstaller-hooks-contrib 2026.9`, `pywin32-ctypes 0.2.3`, `setuptools 84.2.1`) moved from the working tree into `HEAD`; the lock's 8 added entries are exactly those |
| `6aee636` | **6 · uv dev-only** | `mypy` 2.4.0 → 2.4.1, `pytest` 9.1.1 → 9.2.0, `pytest-asyncio` 1.4.0 → 1.4.1, `ruff` 0.17.2 → 0.17.3 |
| `e69169c` | **7 · uv runtime** | `pydantic` 2.14.1 → 2.14.2 (with `pydantic-core` 2.50.1 → 2.50.2, which pydantic pins exactly), `openai` 3.37.0 → 3.41.0, `logfire-api` 5.3.0 → 5.4.0, `opentelemetry-api` 1.45.1 → 1.45.2, `genai-prices` 0.1.13 → 0.2.0 |
| `0d37bee` | **8 · uv native/CUDA** | `hf-xet` 1.7.0 → 1.8.0. Every other package in the batch is immovable and was measured, not assumed (table below) |

### The hold list after this pass, per package

Every row below was handed to `uv lock --upgrade-package` and the resolver returned the lock
byte-identical; the "why" column is the measured reason, not a guess:

| held / native | version after | why it did not move |
|---|---|---|
| `onnxruntime-gpu` | **1.26.0** | 1.26.0 is the **only** 1.26.x on PyPI (1.27.0 → 1.31.1 are the CUDA 13 line), so `>=1.26,<1.27` is a ceiling, not a range |
| `nvidia-cublas-cu12` / `nvidia-cudnn-cu12` | 12.9.2.10 / 9.27.0.42 | both already the newest published overall, and the cu12 pair is the §9 row |
| `ctranslate2`, `av`, `tokenizers`, `numpy`, `pillow`, `pywin32`, `sqlite-vec`, `fastembed`, `mss`, `pyautogui`, `pyperclip`, `pywinauto`, `sounddevice`, `faster-whisper`, `kokoro-onnx`, `misaki`, `pyyaml` | 4.6.0 / 19.0.2 / 0.23.3 / 2.5.4 / 13.0.0 / 312 / 0.1.9 / 0.9.1 / 10.2.0 / 0.9.54 / 1.11.0 / 0.6.9 / 0.5.6 / 1.2.1 / 0.6.1 / 0.9.4 / 6.0.3 | no newer release exists — `uv tree --outdated` lists no row for any of them |
| `opencv-python-headless` | 4.14.0.94 | the newest 4.x; 5.0.0.93 is outside the `<5` cap and a major |
| `pydantic-ai-slim` / `pydantic-graph` | **2.61.0** / 2.61.0 | the exact pin at `pyproject.toml:31`; 2.63.0 is a §9 row and `pydantic-graph` follows the pin |
| `huggingface-hub` | 1.33.0 | **fastembed 0.9.1 declares `huggingface-hub>=0.20,<2.0`**, so 2.4.0 is out of range — and a major besides |
| `hf-xet` | **1.7.0 → 1.8.0** | the one movable native wheel: `huggingface-hub 1.33.0` allows `<2.0.0,>=1.6.0` |

### The opencv disposition (recorded, because the defect was real)

`opencv-python-headless` was declared in `core/pyproject.toml`, resolved in `core/uv.lock` and absent
from `HEAD` — a `git checkout` of either file would have deleted a dependency the running code imports.
It is a **landed feature dependency**, not a probe: `create_app` always builds a `WebcamService`
(`app.py:1553`), hands the plain `import cv2` to `DEFAULT_OPENCV_WARMUP` (`app.py:1566`), and mounts the
five `/vision` routes on it, and `cv2` is the largest member of the frozen tree (109.9 MB). It was
committed first, as its own commit (`cd2376c`), together with the rest of that file's uncommitted state
(the `pyinstaller` dev declaration, the `cv2` mypy override, the `e2e` marker) because a lockfile cannot
be split between two declarations without hand-editing it.

### What a later reader needs from this pass

1. **`pytest -m gpu` needs `ALLICE_MODELS_DIR` in this tree.** `tests/conftest.py`'s autouse
   `_isolated_data_home` points `ALLICE_DATA_DIR` at `tmp_path`, and `discover_assets()` derives the model
   cache from `paths.data_dir()`, so the two Kokoro tests (`test_tts.py:1104`, `:1124`) fail with
   `assets.tts is None` unless the documented `ALLICE_MODELS_DIR` override points at the real cache. That
   failure **reproduces unchanged on the pre-batch lock** (measured both ways), so it is a pre-existing
   harness defect — the tests re-discover inside the body instead of taking the session `assets` fixture —
   and not a dependency regression. With the override, **5/5 pass on the real weights**.
2. **`setuptools` never moved**, so §5's `setuptools/_vendor` consequence never fired:
   `scripts/build-sidecar.ps1 -VerifyOnly` still reports **1,047 files / 0.43 GB** and the CPU shape (no
   `nvidia/` tree, no CUDA provider DLL) after every batch.
3. **`hf-xet` is a native extension, not pure-Python** — it is the one bump since §15 that changes bytes
   near the frozen tree, which is why it sits in batch 8 and not in batch 7.

