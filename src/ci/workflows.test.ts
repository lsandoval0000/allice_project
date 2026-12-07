/**
 * The auto-release chain, pinned as text.
 *
 * `tag-on-merge.yml` is the answer to "so all in one, no extra steps?": merging the version-bump PR
 * is the only act a person takes, and the release follows. That promise rests on properties no type
 * checker can see — a merged-PR-only guard, a skip decided by the remote, an annotated tag on the
 * merge commit, a dispatch standing in for the tag push that cannot fire, and SHA-pinned actions —
 * so both workflow files are read here and those properties asserted, the way `layout.test.ts`
 * reads stylesheets.
 *
 * This is a pinning test over content that is already reviewed and correct: it is born green by
 * design. A failure means a workflow changed, not that the assertion should be relaxed. No
 * assertion is a snapshot, so rewording a comment stays free as long as the contract holds.
 */

import { existsSync, readdirSync, readFileSync } from "node:fs";
import { extname } from "node:path";

import { describe, expect, it } from "vitest";

/** The repository root: this file lives in `src/ci/`. */
const ROOT = new URL("../../", import.meta.url);

function read(relative: string): string {
  return readFileSync(new URL(relative, ROOT), "utf8");
}

const TAG_ON_MERGE = read(".github/workflows/tag-on-merge.yml");
const RELEASE = read(".github/workflows/release.yml");

/**
 * A workflow's text without its comment-only lines.
 *
 * A comment may *describe* what the workflow must not do (the `tag-on-merge.yml` header explains
 * `git ls-remote`, and one step comment quotes `git tag -l` as history), so an assertion about what
 * the workflow executes reads code lines only.
 */
function code(text: string): string {
  return text
    .split("\n")
    .filter((line) => !line.trimStart().startsWith("#"))
    .join("\n");
}

/** The events declared under a workflow's top-level `on:` key, in file order. */
function triggers(text: string): string[] {
  const keys: string[] = [];
  for (const line of text.split("\n").slice(text.split("\n").indexOf("on:") + 1)) {
    if (!line.startsWith(" ")) {
      break; // a column-0 key ends the `on:` block
    }
    const key = /^ {2}([a-z_]+):$/.exec(line);
    if (key) {
      keys.push(key[1]);
    }
  }
  return keys;
}

/** Every action `uses:` line, split into its pin and its trailing ref comment. */
function usesPins(text: string): { pin: string; ref: string }[] {
  return text
    .split("\n")
    .filter((line) => /^\s*(?:-\s+)?uses:/.test(line))
    .map((line) => {
      const match = /^\s*(?:-\s+)?uses:\s*(\S+)(?:\s+#\s*(\S.*?))?\s*$/.exec(line);
      if (!match) {
        throw new Error(`unparsable uses line: ${line}`);
      }
      return { pin: match[1], ref: match[2] ?? "" };
    });
}

/** Hand-written text a dangling `.aiw/` path could survive in. */
const TEXT_EXTENSIONS = new Set([
  ".md",
  ".yml",
  ".yaml",
  ".json",
  ".ts",
  ".tsx",
  ".toml",
  ".ps1",
  ".py",
  ".rs",
  ".html",
  ".css",
]);

/** Directories holding generated or vendored content, never a hand-written path reference. */
const GENERATED = new Set([
  ".git",
  ".codegraph",
  ".atl",
  "node_modules",
  "dist",
  "release",
  "target",
  "gen",
  "build",
  "dist-sidecar",
  "dist-payload",
  ".venv",
  "__pycache__",
  ".mypy_cache",
  ".pytest_cache",
  ".ruff_cache",
]);

/**
 * Every hand-written text file in the tree, except this test: it names `.aiw` on purpose — that is
 * the path it forbids — so it cannot be part of its own scan.
 */
function textFiles(directory: URL): URL[] {
  const files: URL[] = [];
  for (const entry of readdirSync(directory, { withFileTypes: true })) {
    const child = new URL(entry.name + (entry.isDirectory() ? "/" : ""), directory);
    if (entry.isDirectory()) {
      if (!GENERATED.has(entry.name)) {
        files.push(...textFiles(child));
      }
    } else if (TEXT_EXTENSIONS.has(extname(entry.name)) && entry.name !== "workflows.test.ts") {
      files.push(child);
    }
  }
  return files;
}

describe("tag-on-merge: a merged pull request into main, and nothing else", () => {
  it("(a) runs on `pull_request: closed` for `main` only", () => {
    expect(triggers(TAG_ON_MERGE)).toEqual(["pull_request"]);
    expect(code(TAG_ON_MERGE)).toContain("  pull_request:\n    types: [closed]");
    expect(code(TAG_ON_MERGE)).toContain("    branches: [main]");
  });

  it("(a) does nothing for a pull request that closed without merging", () => {
    // The job-level guard is the whole of it: a closed-unmerged PR still fires `pull_request:
    // closed`, so without this line a rejected PR would tag whatever `merge_commit_sha` holds.
    expect(code(TAG_ON_MERGE)).toContain("if: github.event.pull_request.merged == true");
  });
});

describe("tag-on-merge: the skip is decided by the remote", () => {
  it("(b) asks `git ls-remote` for the tag instead of listing local tags", () => {
    // A hosted runner has never fetched the tags, so a local list would answer "absent" every time
    // and re-tag a released version. `--refs` drops the peeled `^{}` lines of annotated tags.
    expect(code(TAG_ON_MERGE)).toContain(
      'if git ls-remote --tags --refs origin "refs/tags/$tag" | grep -q .; then',
    );
    expect(code(TAG_ON_MERGE)).toContain('echo "$tag already released; nothing to do"');
    // No executable line may consult a local tag list for the decision.
    expect(code(TAG_ON_MERGE)).not.toMatch(/git tag (?:-l|--list)\b/);
  });

  it("(b) gates the tag and the dispatch on a version the remote does not have", () => {
    expect(code(TAG_ON_MERGE)).toContain('echo "tagged=false" >> "$GITHUB_OUTPUT"');
    expect(code(TAG_ON_MERGE)).toContain('echo "tagged=true" >> "$GITHUB_OUTPUT"');
    expect(code(TAG_ON_MERGE).match(/if: steps\.version\.outputs\.tagged == 'true'/g)).toHaveLength(
      2,
    );
  });

  it("(b) compares the sidecar's `__version__` with the four manifests before it tags", () => {
    // A tag that `release.yml` then refuses is a tag that exists, keeps the version from ever being
    // released again (the skip above), and leaves the cleanup to a person — so this workflow refuses
    // the same four manifests first. `core/allice_core/__init__.py` is the fourth: it drifted to
    // `0.1.1` while every manifest said `0.2.0`, and `pnpm version:sync` is what stamps it now.
    expect(code(TAG_ON_MERGE)).toContain(
      'initPy=$(sed -n \'s/^__version__[[:space:]]*=[[:space:]]*"\\([^"]*\\)".*/\\1/p\' core/allice_core/__init__.py | head -1)',
    );
    expect(code(TAG_ON_MERGE)).toContain(
      `mismatches="$mismatches core/allice_core/__init__.py says '$initPy';"`,
    );
    // The refusal names the fix, exactly as `release.yml`'s does (E9).
    expect(code(TAG_ON_MERGE)).toContain("pnpm version:sync");
  });
});

describe("tag-on-merge: the tag names the merge commit", () => {
  it("(c) checks out the PR's merge commit and refuses to tag any other tree", () => {
    // biome-ignore lint/suspicious/noTemplateCurlyInString: GitHub Actions expression pinned as literal YAML text, not a JS placeholder
    expect(code(TAG_ON_MERGE)).toContain("ref: ${{ github.event.pull_request.merge_commit_sha }}");
    expect(code(TAG_ON_MERGE)).toContain(
      // biome-ignore lint/suspicious/noTemplateCurlyInString: GitHub Actions expression pinned as literal YAML text, not a JS placeholder
      "MERGE_SHA: ${{ github.event.pull_request.merge_commit_sha }}",
    );
    expect(code(TAG_ON_MERGE)).toContain('if [ "$(git rev-parse HEAD)" != "$MERGE_SHA" ]; then');
  });

  it("(c) creates an annotated tag and pushes it with `contents: write`", () => {
    // Annotated, because every existing tag carries a message (`Allice 0.1.3`); lightweight would
    // lose what shipped.
    // biome-ignore lint/suspicious/noTemplateCurlyInString: shell parameter expansion in the run block, pinned as literal text, not a JS placeholder
    expect(code(TAG_ON_MERGE)).toContain('git tag -a "$TAG" -m "Allice ${TAG#v}"');
    expect(code(TAG_ON_MERGE)).toContain('git push origin "refs/tags/$TAG"');
    expect(code(TAG_ON_MERGE)).toContain("  contents: write # push the annotated tag");
  });
});

describe("tag-on-merge: the release is started by a dispatch at the tag ref", () => {
  it("(d) POSTs `release.yml` at the tag with `actions: write`", () => {
    // A tag pushed by the workflow's own `GITHUB_TOKEN` fires no tag-push run, so the dispatch is
    // the one entry point that token can open — and it is what makes "merge and it ships" true.
    expect(code(TAG_ON_MERGE)).toContain("  actions: write # dispatch release.yml");
    expect(code(TAG_ON_MERGE)).toContain("--request POST");
    expect(code(TAG_ON_MERGE)).toContain('--data "$(printf \'{"ref":"%s"}\' "$TAG")"');
    // `--fail-with-body` is what makes a silently refused dispatch a failed step instead of a green
    // run that released nothing.
    expect(code(TAG_ON_MERGE)).toContain("--fail-with-body");
    expect(code(TAG_ON_MERGE)).toContain(
      '"$GITHUB_API_URL/repos/$GITHUB_REPOSITORY/actions/workflows/release.yml/dispatches"',
    );
  });
});

describe("release: one trigger added, the guard unchanged", () => {
  it("(f) keeps the `v*` tag push and gains only `workflow_dispatch`", () => {
    expect(triggers(RELEASE)).toEqual(["push", "workflow_dispatch"]);
    expect(code(RELEASE)).toContain("  push:\n    tags:\n      - 'v*'");
  });

  it("(f) reads the same four manifests and the same `github.ref_name` a tag push gave it", () => {
    // A dispatch at ref `v<version>` sets `github.ref_name` exactly as the tag push did, and that is
    // the only ref context this file reads. The guard compares all four manifests, so neither
    // entry point can publish an installer whose name contradicts the app inside it.
    expect(code(RELEASE)).toContain("Get-Content -LiteralPath 'src-tauri/tauri.conf.json' -Raw");
    expect(code(RELEASE)).toContain("Get-Content -LiteralPath 'package.json' -Raw");
    expect(code(RELEASE)).toContain("Get-Content -LiteralPath 'core/pyproject.toml' -Raw");
    // The fourth: the sidecar's `__version__`, read the same line-targeted way as the TOML.
    expect(code(RELEASE)).toContain("Get-Content -LiteralPath 'core/allice_core/__init__.py' -Raw");
    expect(code(RELEASE)).toContain("if ($version -ne $initVersion)");
    // ... and refused with the fix named, so nobody hand-edits five files (E9).
    expect(code(RELEASE)).toContain("pnpm version:sync");
    expect(code(RELEASE)).toContain("  contents: write");
    // biome-ignore lint/suspicious/noTemplateCurlyInString: GitHub Actions expression pinned as literal YAML text, not a JS placeholder
    expect(code(RELEASE)).toContain("group: release-${{ github.ref_name }}");
    // biome-ignore lint/suspicious/noTemplateCurlyInString: GitHub Actions expression pinned as literal YAML text, not a JS placeholder
    expect(code(RELEASE)).toContain("TAG: ${{ github.ref_name }}");
    // biome-ignore lint/suspicious/noTemplateCurlyInString: GitHub Actions expression pinned as literal YAML text, not a JS placeholder
    expect(code(RELEASE)).toContain("tag_name: ${{ github.ref_name }}");
  });
});

describe("both workflows: supply chain and the removed planning folder", () => {
  it("(e) pins every `uses:` to a 40-hex commit with a readable ref comment", () => {
    for (const [name, text] of [
      ["tag-on-merge.yml", TAG_ON_MERGE],
      ["release.yml", RELEASE],
    ] as const) {
      const pins = usesPins(text);
      expect(pins.length, name).toBeGreaterThan(0);
      for (const { pin, ref } of pins) {
        // A tag or branch is mutable, and a re-pointed ref between review and run is the hole.
        expect(pin, name).toMatch(/^[\w.-]+\/[\w.-]+@[0-9a-f]{40}$/i);
        expect(ref, `${name} comments ${pin}`).not.toBe("");
      }
    }
  });

  it("(g) leaves no `.aiw` folder and no dangling reference to it", () => {
    expect(existsSync(new URL(".aiw", ROOT))).toBe(false);

    const offenders = textFiles(ROOT)
      .filter((file) => readFileSync(file, "utf8").includes(".aiw"))
      .map((file) => file.pathname);
    expect(offenders).toEqual([]);
  });

  it("(g) keeps biome.json valid and out of the removed folder's scope", () => {
    const biome: { files: { includes: string[] } } = JSON.parse(read("biome.json"));
    expect(biome.files.includes).not.toContain("!.aiw");
    expect(biome.files.includes.filter((entry) => entry.includes(".aiw"))).toEqual([]);
  });
});
