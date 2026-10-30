# Worklog: GPU Payload Add-on & Release Output
> Sub-plan: SP-10 · allice-gpu-addon-release · Created 2026-10-30 · Goal: let the installer offer the 2.47 GB GPU payload from the finish page (never embedded in the setup), and stage the shipped artifacts into a git-ignored `release/` at the project root.

## Session 2026-10-30 23:55 — indexed and started (orchestrator)

- SP-10 indexed into `.aiw/global-plan.md` (registry row `[ ]`, execution-order note 3) under **GR-038**; this worklog created.
- Baseline: `git status` clean on `3afafe0`, tag `v0.1.0` on `b70fd93`; SP-1…SP-9 all `[x]`.
- Execution plan: 1.1 (builder: template fork + `nsis/allice-finish.nsh`) → 1.2 (builder: `--gpu-setup` one-shot) → 1.3 (tester: three measured installs + `/S`) → 2.1 (builder: `pnpm bundle` stages `release/`) → 2.2 (tester: proof on a real build) → 2.3 (documenter: docs).
- Four questions raised with the user before delegation (copy language, copy vs hard-link of the payload, install-cycle budget, accepted installer edges). Answers, if they change node text, are applied by the planner and recorded as an SP-10 ruling.

## Session 2026-10-31 00:35 — planning closed, execution paused (orchestrator)

- Answers recorded as **GR-039**: release moves to **0.1.1** (tag `v0.1.1` later, `v0.1.0` untouched), `stage-release.ps1` refuses by name on a missing payload, the full install set is authorised on this machine, finish-page copy is English.
- Planner amendment applied under **R-002**: node **1.0** ("Bump the release version to 0.1.1, everywhere it lives") added at the head of branch 1; 1.3(e) and 2.2 corrected; tree now **2 branches / 7 nodes**, order `1.0 -> 1.1 -> 1.2 -> 1.3 ; 2.1 -> 2.2 -> 2.3`. GR-038's "6 nodes" phrase is superseded on that clause by **GR-040** (rulings are append-only, so the count was corrected by a new ruling rather than an edit).
- Plan-integrity check PASSED (tester, 7/7 checks with pasted commands): only four `.aiw/` paths changed, `git status --porcelain -- src-tauri src core scripts package.json .gitignore README.md docs` empty, HEAD `3afafe0`, `v0.1.0` → `b70fd93`, no `v0.1.1` tag, sub-plan structurally valid (`Status: Draft`).
- **Execution is paused at the user's request after planning**: no node has run, no setup built, no installer forked. Resume starts at node 1.0.

