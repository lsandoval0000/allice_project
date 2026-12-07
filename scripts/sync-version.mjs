#!/usr/bin/env node
/**
 * One bump, every manifest: stamps `package.json`'s version into the five copies that carry it.
 *
 * `package.json` is the single source (S1). The copies stay *literals* on purpose: both CI guards
 * (`.github/workflows/tag-on-merge.yml`, `release.yml`) read a literal `MAJOR.MINOR.PATCH` from each
 * manifest, so a path reference or a dynamically computed version would break the release chain
 * instead of protecting it (S2). This script is what keeps the literals equal, and each guard gained
 * one comparison so a missed stamp refuses the tag exactly like a missed bump does.
 *
 * The rules this file exists to honour:
 *
 *   - Validate first, write second (E4). A source version that is not `MAJOR.MINOR.PATCH` — a
 *     prerelease suffix, a `v` prefix, a bare `MAJOR.MINOR` — is refused before a single byte moves,
 *     because both guards accept exactly `^[0-9]+\.[0-9]+\.[0-9]+$`. Every target is also read and
 *     matched before anything is written, so a missing or ambiguous manifest cannot leave a
 *     half-synced tree behind.
 *   - A write that fails is reported, never swallowed. Validation is all-or-nothing, but stamping is
 *     five sequential writes: a full disk or a read-only manifest can stop the run part-way, so the
 *     error names the targets already stamped and those still to do, and re-running finishes the
 *     same tree once the cause is gone.
 *   - Line-targeted, never re-serialised (E2, E8). `Cargo.toml` and `pyproject.toml` carry
 *     paragraphs of explanatory comments and nothing here parses or re-emits them: one narrow regex
 *     per file locates the version literal, and only those characters are replaced. The stamped line
 *     shapes stay exactly what the consumers read — `"version": "X"` (JSON), `version = "X"` (TOML),
 *     `__version__ = "X"` (Python).
 *   - `core/allice_core/voice/payload.py` is never touched (E1). Its `PAYLOAD_VERSION` is a separate
 *     contract (payload manifest, `payload-<version>` release tag, NSIS `ALLICE_PAYLOAD_VERSION`) and
 *     the target list below is a closed allowlist; the guard in `assertNotPayload` refuses rather
 *     than trusting that.
 *   - `Cargo.lock`'s `allice` entry is stamped too (E7). CI builds without `--locked`, so a stale
 *     lock would not fail there — it would only make the next local `cargo build` silently rewrite
 *     the file. Anchoring on `name = "allice"` is what keeps the other hundreds of `version = ` lines
 *     in the lock untouched.
 *
 * Usage:
 *   node scripts/sync-version.mjs                 # stamp every copy from package.json
 *   node scripts/sync-version.mjs --check         # list drift, write nothing, exit 1 on drift
 *   node scripts/sync-version.mjs --root <dir>    # operate on another tree (the tests' fixture)
 *
 * `pnpm version:sync`, `pnpm version:check` and the `version:{patch,minor,major}` wrappers are the
 * intended entry points; the wrappers pass `--no-git-tag-version` because `tag-on-merge.yml` owns
 * tagging (E3).
 */

import { readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

/** The only shape both CI guards accept, so the only shape that may be stamped (E4). */
const VERSION_SHAPE = /^\d+\.\d+\.\d+$/;

/** The crate whose `Cargo.lock` entry carries the app version (E7). */
const PACKAGE_NAME = "allice";

/** Repository root by default: this file lives in `<root>/scripts/`. */
const DEFAULT_ROOT = fileURLToPath(new URL("../", import.meta.url));

/**
 * The five copies, each with the one regex that finds its version literal.
 *
 * `head` and `tail` surround the `version` capture, so a replacement touches the version characters
 * and nothing else. Each pattern must match exactly once in its file: zero matches is a renamed or
 * restructured manifest, more than one is an ambiguity this script refuses to guess at.
 */
const TARGETS = [
  {
    file: "src-tauri/tauri.conf.json",
    label: `the top-level "version" key`,
    pattern:
      /^(?<head>[ \t]*"version"[ \t]*:[ \t]*")(?<version>[^"]*)(?<tail>"[ \t]*,[ \t]*)\r?$/dm,
  },
  {
    file: "src-tauri/Cargo.toml",
    label: "the [package] version line",
    pattern: /^(?<head>version[ \t]*=[ \t]*")(?<version>[^"]*)(?<tail>"[ \t]*)\r?$/dm,
  },
  {
    file: "src-tauri/Cargo.lock",
    label: `the ${PACKAGE_NAME} package entry`,
    pattern: new RegExp(
      `^(?<head>name = "${PACKAGE_NAME}"\\r?\\nversion = ")(?<version>[^"]*)(?<tail>")\\r?$`,
      "dm",
    ),
  },
  {
    file: "core/pyproject.toml",
    label: "the [project] version line",
    pattern: /^(?<head>version[ \t]*=[ \t]*")(?<version>[^"]*)(?<tail>"[ \t]*)\r?$/dm,
  },
  {
    file: "core/allice_core/__init__.py",
    label: "the __version__ assignment",
    pattern: /^(?<head>__version__[ \t]*=[ \t]*")(?<version>[^"]*)(?<tail>"[ \t]*)\r?$/dm,
  },
];

/** The source manifest, relative to the root. */
const SOURCE_FILE = "package.json";

/** Anything the payload contract owns, refused by name rather than merely left out of `TARGETS` (E1). */
const PAYLOAD_PATH_GUARD = /payload/i;

/**
 * The payload *version identifier* (E1). The bare word is deliberately not enough: `Cargo.toml` names
 * "command payloads" in a comment and `release.yml` explains why the GPU payload is not shipped, so a
 * guard on the word would refuse manifests that have to be stamped.
 */
const PAYLOAD_VERSION_GUARD = /PAYLOAD_VERSION/;

/** A refusal: the message is what the operator reads, so it says which file and what to do. */
class SyncError extends Error {}

/** Reads a file or fails with the path in the message, so a missing manifest is never a stack trace. */
function read(path, relative) {
  try {
    return readFileSync(path, "utf8");
  } catch (error) {
    throw new SyncError(`cannot read ${relative}: ${error.message}`);
  }
}

/**
 * Locates the version literal in `text` and returns it with the exact offsets that hold it.
 *
 * Offsets come from the `d` flag rather than a second string search: a `head` that itself contains
 * the version digits (nothing today does, but a comment could) can never shift the replacement.
 */
function locate(text, target) {
  const pattern = new RegExp(target.pattern.source, `${target.pattern.flags}g`);
  const matches = [...text.matchAll(pattern)];
  if (matches.length === 0) {
    throw new SyncError(
      `${target.file}: no match for ${target.label} - the manifest was restructured, so nothing was stamped`,
    );
  }
  if (matches.length > 1) {
    throw new SyncError(
      `${target.file}: ${matches.length} ${target.label} candidates matched - refusing to guess which one is the app version`,
    );
  }
  const [match] = matches;
  const [start, end] = match.indices.groups.version;
  return { version: match.groups.version, start, end };
}

/** E1 as an invariant: no target may ever be a payload file, whatever anyone adds to `TARGETS`. */
function assertNotPayload(target, text) {
  if (PAYLOAD_PATH_GUARD.test(target.file) || PAYLOAD_VERSION_GUARD.test(text)) {
    throw new SyncError(
      `${target.file}: carries a payload version, which is deliberately independent of the app version - refusing to stamp it`,
    );
  }
}

/** `package.json`'s version, validated against the shape both guards accept (E4). */
function readSourceVersion(root) {
  const text = read(join(root, SOURCE_FILE), SOURCE_FILE);
  let manifest;
  try {
    manifest = JSON.parse(text);
  } catch (error) {
    throw new SyncError(`${SOURCE_FILE} is not valid JSON: ${error.message}`);
  }
  const version = manifest.version;
  if (typeof version !== "string") {
    throw new SyncError(`${SOURCE_FILE} has no "version" string to replicate`);
  }
  if (!VERSION_SHAPE.test(version)) {
    throw new SyncError(
      `${SOURCE_FILE} says version '${version}', which is not MAJOR.MINOR.PATCH (both CI guards accept only digits and two dots, so a prerelease or a 'v' prefix would refuse the release) - fix ${SOURCE_FILE} and re-run`,
    );
  }
  return version;
}

/**
 * Reads and matches every target *before* any write: an unreadable or ambiguous manifest aborts the
 * whole run instead of leaving the tree half-stamped.
 */
function plan(root, version) {
  return TARGETS.map((target) => {
    const path = join(root, target.file);
    const text = read(path, target.file);
    assertNotPayload(target, text);
    const found = locate(text, target);
    return {
      target,
      path,
      from: found.version,
      next:
        found.version === version
          ? text
          : text.slice(0, found.start) + version + text.slice(found.end),
    };
  });
}

/** `--check`: report every disagreement, write nothing, exit non-zero when anything drifted. */
function check(steps, version) {
  const drifted = steps.filter((step) => step.from !== version);
  const manifests = TARGETS.length + 1;
  if (drifted.length === 0) {
    console.log(`sync-version: all ${manifests} manifests say ${version}`);
    return 0;
  }
  console.log(`sync-version: ${SOURCE_FILE} says ${version}, but these disagree:`);
  for (const step of drifted) {
    console.log(`  ${step.target.file}: ${step.from}`);
  }
  console.log(
    `${drifted.length} of ${manifests} manifests drifted - run \`pnpm version:sync\` and commit every stamped file`,
  );
  return 1;
}

/** Stamp every drifted copy; unchanged files are neither rewritten nor reported as work. */
function stamp(steps, version) {
  const stamped = steps.filter((step) => step.from !== version);
  const written = [];
  for (const [index, step] of stamped.entries()) {
    try {
      writeFileSync(step.path, step.next);
    } catch (error) {
      // Five targets are five writes, so this is the one failure validation cannot pre-empt. Naming
      // both halves of the split is what tells the operator the tree is partial — and that a fix plus
      // a re-run finishes it, since stamping is idempotent.
      const pending = stamped.slice(index).map((entry) => entry.target.file);
      const done = written.length > 0 ? written.join(", ") : "none";
      throw new SyncError(
        `${step.target.file}: could not be written (${error.message}) - already stamped: ${done}; not stamped: ${pending.join(", ")} - the tree is partial, so fix the cause and re-run \`pnpm version:sync\` to finish it`,
      );
    }
    written.push(step.target.file);
  }
  for (const step of steps) {
    const verb = step.from === version ? "unchanged" : "stamped  ";
    const detail = step.from === version ? `already ${version}` : `${step.from} -> ${version}`;
    console.log(`  ${verb} ${step.target.file}: ${detail}`);
  }
  const manifests = TARGETS.length + 1;
  console.log(
    `sync-version: ${version} from ${SOURCE_FILE}; ${stamped.length} stamped, ${manifests} manifests in sync`,
  );
  return 0;
}

/** Parses the two accepted flags; anything else is a usage error rather than a guess. */
function parseArgs(argv) {
  const options = { check: false, root: DEFAULT_ROOT };
  for (let index = 0; index < argv.length; index += 1) {
    const arg = argv[index];
    if (arg === "--check") {
      options.check = true;
    } else if (arg === "--root") {
      const value = argv[index + 1];
      if (value === undefined) {
        throw new SyncError("--root needs a directory");
      }
      options.root = value;
      index += 1;
    } else {
      throw new SyncError(
        `unknown argument '${arg}'; usage: node scripts/sync-version.mjs [--check] [--root <dir>]`,
      );
    }
  }
  return options;
}

/** Reads, validates, then either checks or stamps. Nothing is written before all five are matched. */
function main(argv) {
  const options = parseArgs(argv);
  const version = readSourceVersion(options.root);
  const steps = plan(options.root, version);
  return options.check ? check(steps, version) : stamp(steps, version);
}

try {
  process.exitCode = main(process.argv.slice(2));
} catch (error) {
  if (!(error instanceof SyncError)) {
    throw error;
  }
  console.error(`sync-version: ${error.message}`);
  process.exitCode = 1;
}
