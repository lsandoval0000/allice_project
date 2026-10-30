# Security policy

Allice is a Windows desktop AI companion: a Tauri 2 shell (`src-tauri/`) that hosts a UI from `dist/`
and spawns a frozen Python sidecar (`core/`) which talks to a model gateway. The trust boundary worth
knowing before you report anything:

- the sidecar listens on loopback only, and the shell's capability set (`src-tauri/capabilities/`) is
  what the UI can ask the Rust side for;
- computer control (UIA, input, screen, shell), skills and the webcam are **opt-in**, and every act is
  gated and audited (`core/allice_core/control/gate.py`, `audit.jsonl`);
- skills run in a sandboxed child process (`allice-sandbox.exe`) with a Windows job object.

## Supported versions

`0.1.0` on the default branch is the only version that receives fixes; there are no maintained release
branches. Anything older is out of scope — please reproduce on the current default branch before
reporting.

## How to report a vulnerability — privately, not in an issue

1. Open the repository's **Security** tab → **Advisories** → **Report a vulnerability** and fill in the
   private advisory form. This is the only reporting channel; it keeps the report visible to the
   maintainer alone until an advisory is published.
2. Do **not** open a public issue, a pull request or a discussion for a suspected vulnerability, and do
   not attach a working exploit to one.

What the report should contain, because a reviewer here cannot rely on automated scanning (see below):

- the commit or `Allice_0.1.0_x64-setup.exe` you reproduced on, and whether the build was packaged or
  `pnpm dev`;
- the affected surface (shell IPC command, HTTP route in `core/allice_core/app.py`, a dependency and its
  version, …);
- the exact steps, and what you observed versus what you expected;
- a severity assessment if you have one, and whether you plan to disclose publicly.

There is no bug bounty and no response-time SLA is promised. What is promised is that a report is read,
that a fix lands with the gate its area requires, and that you are credited in the advisory unless you
ask not to be.

## What is not a vulnerability here

- **Anything that requires the user's own `ALLICE_*` environment or a local attacker already running as
  that user.** The model API key is read from the environment (`src-tauri/src/main.rs`), never written to
  `settings.json`.
- **A dependency advisory whose vulnerable code is not in the shipped artefact.** Reachability is measured,
  not assumed: `.aiw/research/dependency-map-2026-10.md` §5 splits shipped / downloaded-not-shipped /
  dev-only per ecosystem, and a triage verdict of `unreachable` cites that measurement. It is still worth
  reporting — it just may be answered with the evidence rather than a bump.
- **Missing hardening that is already recorded as a held decision** (`dependabot.yml`'s `ignore` list and
  the map's do-not-bump table), unless you can show the hold's gate does not cover your case.

## Known limits, stated rather than implied

- **There is no CI in this repository.** No workflow runs on a pull request, so no automated test,
  linter or dependency scan gates a change. Every bump is validated by a pasted command transcript in
  `.aiw/worklogs/`, and `dependabot.yml` only opens the PR.
- **Dependabot alerts are triaged by hand** into `.aiw/research/dependency-alerts-2026-10.md`, one row per
  alert with a `reachable?` verdict and the gate that would prove a fix. "Zero alerts" is not the goal
  and is not claimed; "every alert patched, or documented as unreachable or held with a reason" is.
- **No secret is committed and none should be.** If you find one, treat it as a vulnerability: report it
  privately first so the credential can be rotated, and assume any key you saw is already burned.
