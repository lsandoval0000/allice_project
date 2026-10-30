// @vitest-environment happy-dom
/**
 * Skills tab — the decisions, with and without a DOM.
 *
 * The one property that matters most here is the **exact** control set per level: the ladder has no
 * `trusted → reviewed` edge, so offering a Demote button would be a button that always fails. These
 * tests are exhaustive over the four levels rather than illustrative, and they pin the two pieces of
 * copy the sidecar's answers drive: the availability line and the runner line.
 *
 * The second property is that a button is only *pressable* when the sidecar would honour it
 * (GR-035, node 8.2): a skill whose originating proposal recorded a blocking dry run answers a
 * promotion to `trusted` with a 409, so its Promote is drawn disabled and carries the same sentence
 * the row shows. Both states are pinned here — one against the pure decision, one against the DOM
 * the tab actually builds.
 */

import { beforeEach, describe, expect, it, vi } from "vitest";

import { defaultSettings } from "../../../shared/settings";
import type { SettingsSession } from "../session";
import type { Skill, SkillsListing } from "../skillsApi";
import {
  actionAvailability,
  actionsFor,
  blockedReasonLine,
  capabilitiesLine,
  lastRunLine,
  renderSkillsTab,
  rootPath,
  runAvailability,
  runnerNote,
  statusLine,
  trustClass,
  trustHint,
  trustLabel,
} from "./skills";

/**
 * The sidecar client is replaced for the DOM half: the tab's job is what it does with a listing,
 * not how it fetches one (that is `skillsApi.test.ts`'s). The pure tests never call it, so the
 * replacement is inert until a test sets `fixture.skills`.
 */
const fixture = vi.hoisted(() => ({ skills: [] as Skill[] }));

vi.mock("../skillsApi", () => ({
  loadSkills: vi.fn(async () => ({
    available: true,
    detail: null,
    runner: true,
    skills: [...fixture.skills],
  })),
  rearmSkill: vi.fn(),
  revealSkillsRoot: vi.fn(),
  runSkill: vi.fn(),
  setSkillTrust: vi.fn(),
}));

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
  dryRunBlocked: false,
  blockedReason: null,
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

describe("the dry-run block on a row", () => {
  // GR-035 / node 8.2 (d): the scan quarantines an already-trusted skill and puts the reason on the
  // row; this is the line the tab draws beside the badge.
  it("shows the row's own reason, so a quarantine is never unexplained", () => {
    const blocked: Skill = {
      ...SKILL,
      trust: "quarantined",
      dryRunBlocked: true,
      blockedReason:
        "the dry run failed: AttributeError: 'NoneType' object has no attribute 'call'",
    };

    const line = blockedReasonLine(blocked);

    expect(line).toContain("Blocked by its dry run");
    expect(line).toContain("AttributeError");
    expect(line).toContain("'NoneType' object has no attribute 'call'");
  });

  it("draws nothing for a skill with nothing to report", () => {
    expect(blockedReasonLine(SKILL)).toBeNull();
  });

  it("still says something when the sidecar sent no reason", () => {
    const blocked: Skill = { ...SKILL, dryRunBlocked: true, blockedReason: null };

    expect(blockedReasonLine(blocked)).toContain("the dry run of the proposal");
  });
});

/** The one edge a blocked skill can be refused on: `reviewed → trusted`. */
function promoteAction() {
  const action = actionsFor("reviewed").find((candidate) => candidate.kind === "promote");
  if (action === undefined) {
    throw new Error("a reviewed skill must offer a promotion");
  }
  return action;
}

const FAILED_DRY_RUN =
  "the dry run failed: AttributeError: 'NoneType' object has no attribute 'call'";

describe("a promotion the sidecar would answer with 409", () => {
  // GR-035 / node 8.6, gap 1: 8.2 made promotion to `trusted` answer 409 when the skill's
  // originating proposal recorded a blocking dry run, but the row still *offered* Promote — a
  // control that can only fail, the same untruth 8.2(d) removed from the chat card's Accept.
  it("leaves Promote offered and enabled on a clean row", () => {
    const clean: Skill = { ...SKILL, trust: "reviewed" };

    expect(actionAvailability(clean, promoteAction())).toEqual({ enabled: true, reason: null });
  });

  it("disables Promote with the same sentence the row shows", () => {
    const blocked: Skill = {
      ...SKILL,
      trust: "reviewed",
      dryRunBlocked: true,
      blockedReason: FAILED_DRY_RUN,
    };

    const availability = actionAvailability(blocked, promoteAction());

    expect(availability.enabled).toBe(false);
    // One source of truth for the words: the row's own line, not a second paraphrase.
    expect(availability.reason).toBe(blockedReasonLine(blocked));
    expect(availability.reason).toContain("Blocked by its dry run");
    expect(availability.reason).toContain("AttributeError");
  });

  it("never blocks quarantine: the ladder's other edge stays pressable", () => {
    const blocked: Skill = {
      ...SKILL,
      trust: "reviewed",
      dryRunBlocked: true,
      blockedReason: FAILED_DRY_RUN,
    };
    const quarantine = actionsFor("reviewed").find((action) => action.kind === "quarantine");
    if (quarantine === undefined) {
      throw new Error("a reviewed skill must offer quarantine");
    }

    expect(actionAvailability(blocked, quarantine)).toEqual({ enabled: true, reason: null });
  });

  it("keeps Re-arm pressable on the quarantined artefact, which has no Promote at all", () => {
    // The measured row on this machine: `notepad-write-verify-text`, quarantined by 8.2's scan.
    const measured: Skill = {
      ...SKILL,
      name: "notepad-write-verify-text",
      trust: "quarantined",
      dryRunBlocked: true,
      blockedReason: FAILED_DRY_RUN,
    };
    const rearm = actionsFor("quarantined")[0];
    if (rearm === undefined) {
      throw new Error("a quarantined skill must offer a re-arm");
    }

    expect(actionsFor("quarantined").some((action) => action.kind === "promote")).toBe(false);
    expect(actionAvailability(measured, rearm)).toEqual({ enabled: true, reason: null });
  });
});

describe("the row the tab draws", () => {
  function session(): SettingsSession {
    return {
      settings: defaultSettings(),
      path: "C:\\Users\\Luis\\AppData\\Roaming\\Allice\\settings.json",
      origin: "existing",
      writable: true,
      quarantinedFile: null,
      problem: null,
      persist: async () => {},
    };
  }

  /** Renders the tab over the mocked listing and waits for the rows to exist. */
  async function draw(skills: readonly Skill[]): Promise<HTMLElement> {
    fixture.skills = [...skills];
    const panel = document.createElement("section");
    document.body.append(panel);
    renderSkillsTab(panel, session());
    await vi.waitFor(() => {
      expect(panel.querySelector("[data-skill-name]")).not.toBeNull();
    });
    return panel;
  }

  beforeEach(() => {
    fixture.skills = [];
    document.body.replaceChildren();
  });

  it("draws one Promote enabled and one disabled, with the sentence on the blocked row", async () => {
    const clean: Skill = { ...SKILL, name: "note-writer", trust: "reviewed" };
    const blocked: Skill = {
      ...SKILL,
      name: "blocked-writer",
      trust: "reviewed",
      dryRunBlocked: true,
      blockedReason: FAILED_DRY_RUN,
    };

    const panel = await draw([clean, blocked]);

    const cleanPromote = panel.querySelector<HTMLButtonElement>(
      '[data-skill-name="note-writer"] [data-action="promote"]',
    );
    expect(cleanPromote).not.toBeNull();
    expect(cleanPromote?.disabled).toBe(false);
    expect(cleanPromote?.getAttribute("title")).toBeNull();

    const blockedRow = panel.querySelector<HTMLElement>('.skill[data-skill-name="blocked-writer"]');
    const blockedPromote = blockedRow?.querySelector<HTMLButtonElement>('[data-action="promote"]');
    const sentence = blockedRow?.querySelector<HTMLElement>(".skill__blocked")?.textContent ?? "";
    expect(sentence).toContain("Blocked by its dry run");
    expect(blockedPromote?.disabled).toBe(true);
    // The disabled control explains itself in the row's own words, not in a second sentence.
    expect(blockedPromote?.title).toBe(sentence);
    // Quarantining is still offered: the fix removes one edge, not the row's controls.
    expect(
      blockedRow?.querySelector<HTMLButtonElement>('[data-action="quarantine"]')?.disabled,
    ).toBe(false);
  });

  it("draws Re-arm enabled and no Promote for the quarantined artefact", async () => {
    const measured: Skill = {
      ...SKILL,
      name: "notepad-write-verify-text",
      trust: "quarantined",
      dryRunBlocked: true,
      blockedReason: FAILED_DRY_RUN,
    };

    const panel = await draw([measured]);

    expect(panel.querySelector('[data-action="promote"]')).toBeNull();
    expect(panel.querySelector<HTMLButtonElement>('[data-action="rearm"]')?.disabled).toBe(false);
    expect(panel.querySelector(".skill__blocked")?.textContent).toContain("Blocked by its dry run");
    expect(
      panel.querySelector<HTMLButtonElement>('[data-run="notepad-write-verify-text"]')?.disabled,
    ).toBe(true);
  });
});
