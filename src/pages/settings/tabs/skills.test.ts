/**
 * Skills tab — the decisions, without a DOM.
 *
 * The one property that matters most here is the **exact** control set per level: the ladder has no
 * `trusted → reviewed` edge, so offering a Demote button would be a button that always fails. These
 * tests are exhaustive over the four levels rather than illustrative, and they pin the two pieces of
 * copy the sidecar's answers drive: the availability line and the runner line.
 */

import { describe, expect, it } from "vitest";

import type { Skill, SkillsListing } from "../skillsApi";
import {
  actionsFor,
  capabilitiesLine,
  lastRunLine,
  rootPath,
  runAvailability,
  runnerNote,
  statusLine,
  trustClass,
  trustHint,
  trustLabel,
} from "./skills";

const SKILL: Skill = {
  name: "note-writer",
  description: "Writes one note into a folder.",
  trust: "draft",
  capabilities: ["fs.write", "uia.read"],
  lastRunAt: null,
  successCount: 0,
  failCount: 0,
  entry: "C:\\Allice\\skills\\note-writer\\scripts\\main.py",
  path: "C:\\Allice\\skills\\note-writer",
};

function listing(skills: readonly Skill[], overrides: Partial<SkillsListing> = {}): SkillsListing {
  return { available: true, detail: null, skills, runner: false, ...overrides };
}

describe("the controls a level offers", () => {
  it("offers a draft exactly promote-to-reviewed and quarantine", () => {
    expect(actionsFor("draft")).toEqual([
      { kind: "promote", label: "Promote to reviewed", target: "reviewed" },
      { kind: "quarantine", label: "Quarantine", target: "quarantined" },
    ]);
  });

  it("offers a reviewed skill exactly promote-to-trusted and quarantine", () => {
    expect(actionsFor("reviewed")).toEqual([
      { kind: "promote", label: "Promote to trusted", target: "trusted" },
      { kind: "quarantine", label: "Quarantine", target: "quarantined" },
    ]);
  });

  it("offers a trusted skill quarantine only — there is no demotion edge", () => {
    expect(actionsFor("trusted")).toEqual([
      { kind: "quarantine", label: "Quarantine", target: "quarantined" },
    ]);
    expect(actionsFor("trusted").some((action) => action.kind === "promote")).toBe(false);
  });

  it("offers a quarantined skill a re-arm only", () => {
    expect(actionsFor("quarantined")).toEqual([
      { kind: "rearm", label: "Re-arm to draft", target: "draft" },
    ]);
    expect(actionsFor("quarantined").some((action) => action.kind === "quarantine")).toBe(false);
  });

  it("never offers a level its own current level as a target", () => {
    for (const level of ["draft", "reviewed", "trusted", "quarantined"] as const) {
      expect(actionsFor(level).some((action) => action.target === level)).toBe(false);
    }
  });
});

describe("how a level reads", () => {
  it("labels the four levels", () => {
    expect(trustLabel("draft")).toBe("Draft");
    expect(trustLabel("reviewed")).toBe("Reviewed");
    expect(trustLabel("trusted")).toBe("Trusted");
    expect(trustLabel("quarantined")).toBe("Quarantined");
  });

  it("gives a quarantined skill its own red badge class", () => {
    expect(trustClass("quarantined")).toBe("skill__trust skill__trust--quarantined");
    expect(trustClass("draft")).toBe("skill__trust skill__trust--draft");
  });

  it("says what a run at each level does, and what the silent flag changes", () => {
    expect(trustHint("draft", true)).toContain("every run asks");
    expect(trustHint("reviewed", false)).toContain("every run asks");
    expect(trustHint("reviewed", true)).toContain("runs without asking");
    expect(trustHint("trusted", false)).toContain("Irreversible actions");
    expect(trustHint("quarantined", true)).toContain("refuses to run");
  });
});

describe("the lines the sidecar's answers drive", () => {
  it("counts the library, and names an empty one honestly", () => {
    expect(statusLine(listing([SKILL]))).toBe("1 skill installed.");
    expect(statusLine(listing([SKILL, { ...SKILL, name: "two" }]))).toBe("2 skills installed.");
    expect(statusLine(listing([]))).toContain("No skills yet");
  });

  it("reports an unavailable library with its reason instead of failing", () => {
    const line = statusLine(
      listing([], { available: false, detail: "the memory database is not open" }),
    );

    expect(line).toContain("unavailable");
    expect(line).toContain("the memory database is not open");
    expect(line).not.toContain("installed");
  });

  it("never claims a runner that does not exist", () => {
    expect(runnerNote(false)).toContain("not available in this session");
    expect(runnerNote(false)).not.toContain("Run Now");
    expect(runnerNote(true)).toContain("chat window");
  });

  it("says which capabilities a skill declared, or that it declared none", () => {
    expect(capabilitiesLine(["fs.write", "uia.read"])).toBe("Capabilities: fs.write, uia.read");
    expect(capabilitiesLine([])).toContain("No capabilities declared");
  });

  it("says when a skill has never run, and how its runs went", () => {
    expect(lastRunLine(SKILL)).toBe("Never run.");
    expect(
      lastRunLine({ ...SKILL, lastRunAt: 1_790_000_000, successCount: 2, failCount: 1 }),
    ).toContain("2 succeeded, 1 failed");
  });

  it("derives the library folder from a skill's own path", () => {
    expect(rootPath(listing([SKILL]))).toBe("C:\\Allice\\skills");
    expect(rootPath(listing([]))).toBeNull();
  });
});

describe("the Run Now button", () => {
  it("is enabled for a runnable skill when the sidecar has a runner", () => {
    const runnable = listing([SKILL], { runner: true });

    expect(runAvailability(SKILL, runnable)).toEqual({ enabled: true, reason: null });
  });

  it("names the library as the reason when it is unavailable", () => {
    const run = runAvailability(
      SKILL,
      listing([SKILL], {
        available: false,
        detail: "the memory database is not open",
        runner: true,
      }),
    );

    expect(run.enabled).toBe(false);
    expect(run.reason).toBe("the memory database is not open");
  });

  it("names the missing runner, and does not blame the skill", () => {
    const run = runAvailability(SKILL, listing([SKILL], { runner: false }));

    expect(run.enabled).toBe(false);
    expect(run.reason).toContain("no skill runner");
  });

  it("names an instructions-only skill instead of offering a button that cannot work", () => {
    const run = runAvailability({ ...SKILL, entry: null }, listing([SKILL], { runner: true }));

    expect(run.enabled).toBe(false);
    expect(run.reason).toContain("no script to run");
  });

  it("names the quarantine, because the ladder refuses that run", () => {
    const quarantined: Skill = { ...SKILL, trust: "quarantined" };
    const run = runAvailability(quarantined, listing([quarantined], { runner: true }));

    expect(run.enabled).toBe(false);
    expect(run.reason).toContain("re-arm");
  });
});
