# Feature: Host the CUDA payload on the official GitHub repo

Branch: main (this repo ships from main; the user pushes releases directly).
Test runner: `uv run pytest` (Python core, `core/`). The payload tree exists locally under `release/payload/1/` (22 files + `manifest.json`, 2,474,120,478 B; largest file `nvidia/cublas/bin/cublasLt64_12.dll` at 668,673,536 B — every file is under GitHub's 2 GB per-asset cap).
Context: the v0.1.2 Release (installer-only) is live; a user installing from it has no `payload/` folder, so Settings → Voice "Add GPU acceleration" has no source today and voice stays on CPU fallback.

## Specs

Verbatim requests from the user (2026-12-04):

- S1: "is there an option where you can setup a link from official repo to get the payload ?" — the CUDA payload must be fetchable from the official GitHub repository, so an installed app can obtain GPU acceleration without a payload folder beside the installer.
- S2: "go for it, make sure that the paths work when it tries to download the payload files to a local install, so nothing breaks" — the download path must work end to end against a local install: the destination layout on disk, the manifest-driven size/sha256 verification, and the failure/detail lines must all survive unchanged; only the *source resolution* gains a GitHub Release kind.

Acceptance (agreed design, 2026-12-04):
- The payload is published as a dedicated GitHub Release tagged `payload-<version>` (version `1` today), with `manifest.json` and the 22 files as flat-named assets (asset name = the entry's relative path with `/` replaced by a separator that appears nowhere in the current tree).
- `core/allice_core/voice/payload.py` recognizes a GitHub Release source, maps each manifest entry to that Release's asset download URL, and — when the resolved local payload source has no manifest — falls back to the official repo's payload Release *visibly* (the detail must name both the local path that was absent and the URL it downloads from).
- The destination contract of `install_cuda` is untouched.
- The upload is scripted (`scripts/publish-payload.ps1`, `pnpm payload:publish`) with post-upload verification, in the repo's refuse-by-name style.
- A live end-to-end check must download the real payload from the real Release into a temp local install and verify it against the manifest before this feature is called done.

## Tasks

- T1 — `payload.py`: GitHub Release source type + flat-name mapping + visible official fallback; tests with a stubbed opener. Route: writer. Specs S1, S2.
- T2 — `scripts/publish-payload.ps1` + `pnpm payload:publish`: upload the payload tree to the `payload-<version>` Release with verification. Route: writer. Specs S1.
- T3 — Publish the real `payload-1` Release, then live end-to-end download into a temp local install via the real URL; verify sizes/sha256/destination layout. Route: parent + verification. Specs S2.
- T4 — Docs: README payload paragraph + `docs/release-checklist.md` note on the hosted payload path. Route: writer. Specs S1. Status: done — committed `94c44ec` (docs), `1fcb91b` (0-byte correction).

## Log

- L1 (2026-12-04, user): "is there an option where you can setup a link from official repo to get the payload ?" — asked whether the official repo can host the payload; parent verified every payload file fits GitHub's 2 GB per-asset cap and that the app's URL fetching needs a flat-name mapping because Release assets have no directory layout.
- L2 (2026-12-04, user): "go for it, make sure that the paths work when it tries to download the payload files to a local install, so nothing breaks" — implementation authorized; the download-to-local-install path must be verified, destination contract untouched.
- L3 (2026-12-04, T1+T2 evidence): committed `46f3713` (payload.py github:// source kind + visible fallback + tests) and `c1ca147` (scripts/publish-payload.ps1 + pnpm payload:publish). Live upload of payload-1 (3m22s): 21/23 assets, then GitHub refused the 0-byte asset (`Bad Content-Length`, confirmed against the raw upload API too). Correction committed `1fcb91b`: 0-byte entries are created locally (sha256-exact) and the script plans only non-empty entries; the missing curand64_10.dll was uploaded manually by the parent.
- L4 (2026-12-04, T3 live e2e): the anonymous download 404'd — root cause: the repository is PRIVATE (release published, not draft; the web download route 404s even with a Bearer token; only the API asset route works with auth). No code can make a private repo anonymously downloadable. Decision (user, 2026-12-05): make the repository public. Dependabot alerts fixed first (all 30 were filelock < 4.3.0; bumped to 4.3.3, commit `a220aeb`).
- L5 (2026-12-05, feature CLOSED): repository made public (`gh repo edit --visibility public`; stale edge-cache 404s cleared within ~1 min). payload-1 Release completed (22 assets: manifest + 21 non-empty; the 0-byte entry is created by the app by design — the first upload aborted at entry 21/23 because GitHub refuses 0-byte assets, and the last two entries were re-uploaded manually). Anonymous end-to-end download verified TWICE against the real Release into temp local installs (pre-correction 116 s; post-correction 949 s on a slower connection): 22/22 files, every size and sha256 verified against the manifest, empty entry created locally, `.complete` marker written. Native review (risk/resilience/reliability + refuter + validator) approved after one bounded correction (CRITICAL R4-msg-url-origin: the ' from <url>' clause now applies only to github-kind sources; url/path-kind failure messages restored byte-identical to baseline; load_manifest no longer carries the fallback — reading one source never silently reads another's). Seven commits delivered: e89c4a4..c1ac355 on origin/main. Ten informational advisories remain recorded in memory for later polish.
