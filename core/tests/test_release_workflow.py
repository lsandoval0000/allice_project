"""Release-workflow probes: S1 pwsh blocks parse, S2 setup filename, S3 tag guard, S4 output wiring, S5 no payload build input, S6 no inline `${{ }}` in pwsh text, S7 overwrite guard fails closed, S8 pinned action SHAs, S9 every manifest compared, S10 guard before the build and assets kept, S11 artifact/credential contract, S12 rust toolchain input declared, S13 refuse guard sets its own exit code."""

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
WF = ROOT / ".github/workflows/release.yml"


def _doc():
    return yaml.safe_load(WF.read_text(encoding="utf-8"))


def _steps():
    return _doc()["jobs"]["build-installer"]["steps"]


def test_pwsh_run_blocks_have_no_leading_operator_continuation():
    """S1: PowerShell does not continue a line before a binary operator;
    `throw ("a "` NL `+ 'b')` is a parse error that kills the whole step."""
    for step in _steps():
        if step.get("shell") == "pwsh":
            for line in step["run"].splitlines():
                assert not re.match(r"\s+[+\-](\s|['\"])", line), (
                    f"{step['name']}: line starts with a binary operator: {line!r}"
                )


def test_setup_name_matches_bundler_contract():
    """S2: productName_version_arch-setup.exe, and no artifactName override.

    The workflow must *derive* the name from `productName` plus the version the tag guard parsed
    out of `tauri.conf.json`, and must not carry a literal product prefix: republishing the resolved
    string (`Allice_0.1.1_x64-setup.exe`) would turn every version bump into a fake failure and pin
    the product name in the YAML, which is exactly the drift the name has to survive. So the probe
    resolves the workflow's own format string with the conf's current values and compares the
    result to the bundler's contract (ProductName_Version_Arch-setup.exe, no artifactName).
    """
    conf = yaml.safe_load((ROOT / "src-tauri/tauri.conf.json").read_text(encoding="utf-8"))
    assert "artifactName" not in (conf["bundle"].get("windows", {}))

    version = conf["version"]
    guard = next(s["run"] for s in _steps() if s.get("id") == "version")
    found = re.search(
        r"\$setupName\s*=\s*'([^']+)'\s*-f\s*\$conf\.productName,\s*\$version", guard
    )
    assert found, "the guard step must build the setup name from $conf.productName and $version"

    resolved = found.group(1).replace("{0}", conf["productName"]).replace("{1}", version)
    assert resolved == f"{conf['productName']}_{version}_x64-setup.exe", resolved
    assert "setup_name=$setupName" in guard, "the resolved name must be published as an output"

    # No artifact name may be spelled out: a rename in tauri.conf.json has to be enough.
    text = WF.read_text(encoding="utf-8")
    assert "Allice_" not in text, "artifact names must derive from productName, not a literal"
    assert text.count("_x64-setup.exe") >= 2 and "_x64-setup.zip" in text


def test_tag_guard_accepts_repository_tag_scheme_and_compares_tauri_version():
    """S3: the guard regex must accept v0.1.1 and reject v0.1 / v0.1.1-beta."""
    guard = next(s["run"] for s in _steps() if s.get("id") == "version")
    pattern = re.search(r"-notmatch '([^']+)'", guard).group(1)
    conf = yaml.safe_load((ROOT / "src-tauri/tauri.conf.json").read_text(encoding="utf-8"))
    m = re.fullmatch(pattern, f"v{conf['version']}")
    assert m and m.group(1) == conf["version"]
    for bad in ("v0.1", "v0.1.1-beta", "0.1.1"):
        assert not re.fullmatch(pattern, bad), bad


def test_github_output_producers_and_consumers_agree():
    """S4: every steps.<id>.outputs.<name> has a producer and every output is used."""
    produced, consumed = {}, set(
        re.findall(r"steps\.(\w+)\.outputs\.(\w+)", WF.read_text(encoding="utf-8"))
    )
    for step in _steps():
        if step.get("id"):
            produced[step["id"]] = set(re.findall(r'"(\w+)=', step.get("run", "")))
    for sid, name in consumed:
        assert name in produced.get(sid, set()), f"{sid}.{name} is never written"
    for sid, names in produced.items():
        for name in names:
            assert (sid, name) in consumed, f"{sid}.{name} is written but never used"


def test_payload_is_not_a_build_input():
    """S5: the installer build must never read core/dist-payload."""
    conf = yaml.safe_load((ROOT / "src-tauri/tauri.conf.json").read_text(encoding="utf-8"))
    resources = conf["bundle"]["resources"]
    assert not any("payload" in str(k) for k in resources)
    runs = "\n".join(s.get("run", "") for s in _steps())
    assert "payload:build" not in runs and "release:stage" not in runs


def test_no_github_expressions_inside_pwsh_run_blocks():
    """S6: `${{ … }}` inside a pwsh run block is `${` brace-expansion to the
    parser when the file is inspected unsubstituted (the class that broke the
    refuse step in round 1). GitHub context must reach the script via env/inputs,
    never via inline expressions inside the pwsh text."""
    for step in _steps():
        if step.get("shell") == "pwsh":
            assert "${{" not in step["run"], (
                f"{step['name']}: pwsh run block contains an inline ${{{{ }}}} expression"
            )


def test_refuse_overwrite_guard_fails_closed():
    """S7 (R4): only a confirmed 404 may pass the overwrite guard; any other
    gh api outcome (no status line, non-404/200 status) must throw."""
    refuse = next(s["run"] for s in _steps() if s["name"].startswith("Refuse to overwrite"))
    assert re.search(r"\$status -eq 404", refuse) or "-ne 404" in refuse
    assert re.search(r"\$status -eq 200", refuse)  # an existing release is refused explicitly
    assert refuse.count("throw") >= 3  # no-status and non-404 also throw
    assert "gh release view" not in refuse  # the exit-code-only check is gone


def test_every_uses_is_pinned_to_a_commit_sha():
    """S8: a tag or branch ref is mutable, so every action has to be a full commit SHA."""
    uses = [step["uses"] for step in _steps() if "uses" in step]
    assert uses, "the workflow declares no actions"
    for ref in uses:
        assert re.fullmatch(r"[^@\s]+@[0-9a-f]{40}", ref), f"{ref} is not pinned to a full commit SHA"


def test_version_guard_compares_every_manifest():
    """S9: the tag must match the version in all three manifests, not just tauri.conf.json."""
    guard = next(s["run"] for s in _steps() if s.get("id") == "version")
    for manifest in ("src-tauri/tauri.conf.json", "package.json", "core/pyproject.toml"):
        assert manifest in guard, f"the guard never reads {manifest}"
    # each manifest is compared against the tag's version, not merely read
    assert guard.count("$version -ne") == 3, "every manifest must be compared with the tag version"


def test_refuse_guard_precedes_build_and_assets_are_kept():
    """S10: the duplicate-release guard runs before the ~1 h build, and the finished
    assets are uploaded so a failed publish does not discard the build."""
    steps = _steps()

    def index(predicate):
        return next(i for i, step in enumerate(steps) if predicate(step))

    refuse = index(lambda s: s.get("name", "").startswith("Refuse to overwrite"))
    sidecar = index(lambda s: s.get("run", "").strip() == "pnpm sidecar:build")
    tauri = index(lambda s: s.get("run", "").strip() == "pnpm tauri build")
    assert refuse < sidecar, "the overwrite guard runs after the sidecar build"
    assert refuse < tauri, "the overwrite guard runs after the Tauri build"

    package = index(lambda s: s.get("id") == "package")
    upload = index(lambda s: s.get("uses", "").startswith("actions/upload-artifact@"))
    assert upload > package, "the artifact upload must follow the packaging step"


def test_artifact_upload_contract_and_credentials():
    """Claims 3/4/5: artifact path matches packaging, 7-day retention, upload before
    publish, no persisted git credential anywhere, mismatch throw joins all manifests."""
    import yaml  # already imported module-wide
    steps = _steps()
    pkg = next(s for s in steps if s.get("id") == "package")
    up = next(s for s in steps if s.get("uses", "").startswith("actions/upload-artifact@"))
    pub = next(s for s in steps if s.get("uses", "").startswith("softprops/action-gh-release@"))
    assert "$env:RUNNER_TEMP 'release-assets'" in pkg["run"]
    assert up["with"]["path"] == "${{ runner.temp }}/release-assets"
    assert up["with"]["retention-days"] == 7
    assert up["with"]["if-no-files-found"] == "error"
    assert steps.index(up) < steps.index(pub)
    co = next(s for s in steps if s.get("uses", "").startswith("actions/checkout@"))
    assert co["with"]["persist-credentials"] is False
    text = WF.read_text(encoding="utf-8")
    assert not re.search(r"\bgit (push|commit|tag|config)\b", text)
    guard = next(s["run"] for s in steps if s.get("id") == "version")
    assert "$($mismatches -join '; ')" in guard


def test_rust_toolchain_input_is_declared():
    """S12: a SHA pin cannot name a toolchain, so the step must declare `toolchain:` itself."""
    rust = next(s for s in _steps() if s.get("uses", "").startswith("dtolnay/rust-toolchain@"))
    declared = (rust.get("with") or {}).get("toolchain")
    assert declared, f"{rust['uses']} declares no toolchain input (got {declared!r})"


def test_refuse_guard_sets_its_own_exit_code():
    """S13: a pwsh step whose last native command can exit non-zero must set its own
    exit code — the shell wrapper exits with `$LASTEXITCODE` when it is set, so a
    confirmed 404 (`gh api` exits 1) would otherwise fail the step right after the
    pass line (live run 47443977763)."""
    refuse = next(s["run"] for s in _steps() if s["name"].startswith("Refuse to overwrite"))
    assert refuse.strip().endswith("exit 0"), refuse.strip().splitlines()[-1]
