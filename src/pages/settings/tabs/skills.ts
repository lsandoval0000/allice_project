/**
 * Skills tab: what is installed, what each skill may do, and the trust it is held at.
 *
 * The tab is the human end of the trust ladder, so it only ever offers edges the ladder actually
 * has:
 *
 * - `draft` → **Promote to reviewed** or **Quarantine**;
 * - `reviewed` → **Promote to trusted** or **Quarantine**;
 * - `trusted` → **Quarantine** only (there is no `trusted → reviewed` demotion, so there is no
 *   Demote button pretending otherwise);
 * - `quarantined` → **Re-arm to draft** only, because leaving quarantine is an explicit action
 *   rather than a rung of the ordinary ladder (GR-028).
 *
 * One edge can be drawn dead: when the skill's originating proposal recorded a blocking dry run,
 * a promotion to `trusted` answers **409** server-side, so the Promote button is disabled and
 * carries the same sentence the row shows (`actionAvailability`, GR-035 node 8.2). The button is
 * still drawn — the ladder's shape does not change — it simply no longer offers an action that can
 * only fail.
 *
 * Everything the sidecar answers is drawn as data — the library can be missing (no memory
 * database, so nowhere to keep trust) or unreadable, and the tab says so instead of failing. Run Now
 * starts a run through `POST /skills/{name}/run`; the run's own steps appear in the **chat** window's
 * task panel, not here, because that is the one renderer the `task.*` events already feed.
 */

import { h, paintStatus, statusClass, toast } from "../dom";
import type { SettingsSession } from "../session";
import {
  loadSkills,
  rearmSkill,
  revealSkillsRoot,
  runSkill,
  type Skill,
  type SkillsListing,
  type SkillTrust,
  setSkillTrust,
} from "../skillsApi";
import { formatStamp } from "./memory";

/** The three things a person can do to a skill from this page. */
export type SkillActionKind = "promote" | "quarantine" | "rearm";

/** One button: what it is called, and the level it asks the sidecar for. */
export interface SkillAction {
  readonly kind: SkillActionKind;
  readonly label: string;
  readonly target: SkillTrust;
}

/**
 * The controls each level offers — the single source of truth the DOM and the tests share.
 *
 * The set is deliberately smaller than the four levels might suggest: promotion is one rung at a
 * time, quarantine is offered from every level that can still run, and a quarantined skill has
 * exactly one way out.
 */
const ACTIONS: Readonly<Record<SkillTrust, readonly SkillAction[]>> = {
  draft: [
    { kind: "promote", label: "Promote to reviewed", target: "reviewed" },
    { kind: "quarantine", label: "Quarantine", target: "quarantined" },
  ],
  reviewed: [
    { kind: "promote", label: "Promote to trusted", target: "trusted" },
    { kind: "quarantine", label: "Quarantine", target: "quarantined" },
  ],
  trusted: [{ kind: "quarantine", label: "Quarantine", target: "quarantined" }],
  quarantined: [{ kind: "rearm", label: "Re-arm to draft", target: "draft" }],
};

/** The buttons a skill at `trust` may show, in the order they are drawn. */
export function actionsFor(trust: SkillTrust): readonly SkillAction[] {
  return ACTIONS[trust];
}

/** The level as a person reads it. */
export function trustLabel(trust: SkillTrust): string {
  switch (trust) {
    case "draft":
      return "Draft";
    case "reviewed":
      return "Reviewed";
    case "trusted":
      return "Trusted";
    case "quarantined":
      return "Quarantined";
  }
}

/** The badge's classes: BEM block/element plus one modifier per level (quarantined is red). */
export function trustClass(trust: SkillTrust): string {
  return `skill__trust skill__trust--${trust}`;
}

/** What the level means for the next run, in the words the settings document uses. */
export function trustHint(trust: SkillTrust, allowTrustedSilent: boolean): string {
  switch (trust) {
    case "draft":
      return "Draft: every run asks you before it starts.";
    case "reviewed":
      return allowTrustedSilent
        ? "Reviewed: runs without asking, because silent runs for reviewed skills are allowed in your settings. Irreversible actions still ask."
        : "Reviewed: every run asks you first, because silent runs for reviewed skills are off in your settings.";
    case "trusted":
      return "Trusted: runs without asking. Irreversible actions inside it still ask, every time.";
    case "quarantined":
      return "Quarantined: refuses to run. Nothing runs until you re-arm it, and a re-armed skill starts again as a draft.";
  }
}

/** The line at the top of the tab: is the library there, and what is in it. */
export function statusLine(listing: SkillsListing): string {
  if (!listing.available) {
    const reason = listing.detail ?? "unknown reason";
    return `The skills library is unavailable right now (${reason}). Nothing on this page can change trust until it is back.`;
  }
  if (listing.skills.length === 0) {
    return "No skills yet. A skill is a folder with a SKILL.md file inside the skills folder; it appears here as soon as it is there.";
  }
  const count = listing.skills.length;
  return `${count} skill${count === 1 ? "" : "s"} installed.`;
}

/**
 * The runner line: what this page can and cannot start.
 *
 * `runner` is the sidecar's own answer, so the copy stays true in a process that has no runner to
 * build (no memory database, so nowhere to keep the trust a run has to ask about).
 */
export function runnerNote(runner: boolean): string {
  return runner
    ? "Run Now starts a skill here; its steps appear in the chat window's task panel, where a confirmation can also be answered."
    : "Running a skill from this page is not available in this session: the sidecar has no skill runner, so this page only lists skills and manages their trust.";
}

/** Whether a skill can be started from this page, and the sidecar's reason when it cannot. */
export interface RunAvailability {
  readonly enabled: boolean;
  /** Why Run Now is disabled — always a sentence a person can act on. */
  readonly reason: string | null;
}

/**
 * The one place the Run Now button's state is decided.
 *
 * Four things can stop a run, and each is named rather than folded into a silent `disabled`:
 * the library is missing, this sidecar has no runner, the skill ships no script, or the skill is
 * quarantined. The trust check is the ladder's own rule (`quarantined` refuses to run), so the
 * button agrees with the sidecar instead of offering an action that must fail.
 */
export function runAvailability(skill: Skill, listing: SkillsListing): RunAvailability {
  if (!listing.available) {
    return {
      enabled: false,
      reason: listing.detail ?? "the skills library is unavailable right now",
    };
  }
  if (!listing.runner) {
    return {
      enabled: false,
      reason: "this sidecar has no skill runner, so no skill can be started from here",
    };
  }
  if (skill.trust === "quarantined") {
    return {
      enabled: false,
      reason: "quarantined skills refuse to run; re-arm it first",
    };
  }
  if (skill.entry === null) {
    return {
      enabled: false,
      reason: "this skill has no script to run; it only carries instructions",
    };
  }
  return { enabled: true, reason: null };
}

/** The declared capabilities, or the honest absence of them. */
export function capabilitiesLine(capabilities: readonly string[]): string {
  return capabilities.length === 0
    ? "No capabilities declared: it can only hand its instructions to a run."
    : `Capabilities: ${capabilities.join(", ")}`;
}

/** When the skill last ran, and how it went. The runner that writes this ships in node 2.2. */
export function lastRunLine(skill: Skill): string {
  if (skill.lastRunAt === null) {
    return "Never run.";
  }
  const runs = `${skill.successCount} succeeded, ${skill.failCount} failed`;
  return `Last run ${formatStamp(skill.lastRunAt)} · ${runs}.`;
}

/**
 * Why this skill's dry run blocks it, in the words the row carries (GR-035, node 8.2).
 *
 * `null` when nothing blocks. This is the reason the sidecar put on the row — the scan that
 * quarantined an already-trusted skill writes exactly this — so the tab never invents a cause and
 * never shows a bare "quarantined" without it.
 */
export function blockedReasonLine(skill: Skill): string | null {
  if (!skill.dryRunBlocked) {
    return null;
  }
  const reason = skill.blockedReason ?? "the dry run of the proposal that created it failed";
  return `Blocked by its dry run: ${reason}`;
}

/** Whether one ladder button may be pressed, and the sentence that says why not. */
export interface SkillControlState {
  readonly enabled: boolean;
  /** Why the control is disabled — always a sentence a person can act on. */
  readonly reason: string | null;
}

/**
 * The one place a trust button's state is decided (GR-035, node 8.2).
 *
 * Promotion to `trusted` is the only edge the sidecar can refuse for a reason this page already
 * knows: when the skill's originating proposal recorded a blocking dry run, `POST /skills/{name}/
 * trust` answers **409**, and the row carries that same sentence. Offering the button anyway would
 * be a control that can only fail — the untruth 8.2(d) removed from the chat card's Accept. The
 * server's 409 stays in place as the real gate; this only stops the page from promising it.
 *
 * Every other edge is never blocked here: quarantining is always allowed, and re-arming is the
 * only way out of quarantine, so a blocked row must still offer it.
 */
export function actionAvailability(skill: Skill, action: SkillAction): SkillControlState {
  if (action.kind === "promote") {
    const reason = blockedReasonLine(skill);
    if (reason !== null) {
      return { enabled: false, reason };
    }
  }
  return { enabled: true, reason: null };
}

/**
 * The library folder, derived from a skill's own path (every skill is a folder directly under it).
 *
 * `null` for an empty library: with no skill there is nothing to derive from, and inventing a path
 * would put a folder on screen that the app has not created yet. The reveal button reports the real
 * one.
 */
export function rootPath(listing: SkillsListing): string | null {
  const first = listing.skills[0];
  if (first === undefined) {
    return null;
  }
  const cut = Math.max(first.path.lastIndexOf("\\"), first.path.lastIndexOf("/"));
  return cut > 0 ? first.path.slice(0, cut) : null;
}

export function renderSkillsTab(panel: HTMLElement, session: SettingsSession): void {
  const allowTrustedSilent = session.settings.skills.allowTrustedSilent;

  const statusNote = h("p", {
    class: "hint",
    text: "Checking the skills library…",
    attrs: { id: "skills-status", role: "status" },
  });
  const list = h("div", { class: "stack", attrs: { id: "skills-list" } });
  const rootNote = h("p", {
    class: "hint",
    text: "No skills folder yet.",
    attrs: { id: "skills-root" },
  });
  const runnerLine = h("p", {
    class: "hint",
    text: "Checking whether skills can be run…",
    attrs: { id: "skills-runner" },
  });
  paintStatus(statusNote);
  paintStatus(rootNote);
  paintStatus(runnerLine);

  const refreshButton = h("button", {
    class: "button",
    text: "Refresh",
    attrs: { type: "button", id: "skills-refresh" },
  });
  const revealButton = h("button", {
    class: "button",
    text: "Open folder",
    attrs: { type: "button", id: "skills-reveal" },
  });

  const header = h("header", { class: "panel__header" }, [
    h("h2", { class: "panel__title", text: "Skills" }),
    h("p", {
      class: "panel__subtitle",
      text: "A skill is a folder of instructions, and sometimes a script, that Allice can use. You decide how much each one is trusted; nothing here starts a skill by itself.",
    }),
  ]);

  const listCard = h("section", { class: "card" }, [
    h("h3", { class: "card__title", text: "Installed skills" }),
    h("div", { class: "row" }, [refreshButton]),
    statusNote,
    list,
  ]);

  const folderCard = h("section", { class: "card" }, [
    h("h3", { class: "card__title", text: "Where they live" }),
    h("p", {
      class: "hint",
      text: "Every skill is one folder inside the skills folder, with a SKILL.md file at its root. Nothing is downloaded or copied by this page.",
    }),
    rootNote,
    h("div", { class: "row" }, [revealButton]),
    runnerLine,
  ]);

  panel.replaceChildren(header, listCard, folderCard);

  refreshButton.addEventListener("click", () => {
    void refresh();
  });

  revealButton.addEventListener("click", () => {
    revealButton.disabled = true;
    void revealSkillsRoot().then((result) => {
      revealButton.disabled = false;
      if (result.ok && result.path !== null) {
        paintStatus(rootNote, result.path);
        toast("Opened the skills folder.", "success");
        return;
      }
      toast(
        result.detail ?? "The skills folder could not be opened.",
        result.available ? "error" : "info",
      );
    });
  });

  /** Apply one button: the sidecar decides whether the ladder has that edge. */
  async function apply(
    skill: Skill,
    action: SkillAction,
    buttons: readonly HTMLButtonElement[],
  ): Promise<void> {
    for (const button of buttons) {
      button.disabled = true;
    }
    const result =
      action.kind === "rearm"
        ? await rearmSkill(skill.name)
        : await setSkillTrust(skill.name, action.target);
    if (!panel.isConnected) {
      return;
    }
    if (result.ok && result.skill !== null) {
      toast(`${skill.name} is now ${trustLabel(result.skill.trust).toLowerCase()}.`, "success");
    } else {
      toast(
        result.detail ?? "The skills library refused the change.",
        result.available ? "error" : "info",
      );
    }
    await refresh();
  }

  /**
   * Start one run. The sidecar answers "started" or "not started, because…".
   *
   * "Already running" is the ordinary answer to a second click, so a refusal from the sidecar is a
   * notice, not an error: the person's first click is still the run being reported in the chat.
   */
  async function start(skill: Skill, buttons: readonly HTMLButtonElement[]): Promise<void> {
    for (const button of buttons) {
      button.disabled = true;
    }
    const result = await runSkill(skill.name);
    if (!panel.isConnected) {
      return;
    }
    if (result.ok && result.taskId !== null) {
      toast(
        `${skill.name} is running — its steps appear in the chat window's task panel.`,
        "success",
      );
    } else {
      toast(result.detail ?? "The skill did not start.", result.available ? "error" : "info");
    }
    await refresh();
  }

  function renderSkill(skill: Skill, listing: SkillsListing): HTMLElement {
    const actions = actionsFor(skill.trust);
    const buttons = actions.map((action) => {
      const button = h("button", {
        class: action.kind === "quarantine" ? "button button--danger" : "button",
        text: action.label,
        attrs: {
          type: "button",
          "data-action": action.kind,
          "data-skill-name": skill.name,
        },
      });
      // A promotion the sidecar would answer with 409 is drawn dead, with the row's own sentence
      // as its explanation (GR-035, node 8.2) — never a button that can only fail.
      const availability = actionAvailability(skill, action);
      if (!availability.enabled) {
        button.disabled = true;
        if (availability.reason !== null) {
          button.title = availability.reason;
        }
      }
      return button;
    });
    actions.forEach((action, index) => {
      buttons[index]?.addEventListener("click", () => {
        void apply(skill, action, buttons);
      });
    });

    // A separate attribute from the ladder's `data-action`: the trust buttons are the ladder's
    // edges, and the run button is not one of them (the tests pin the exact set per level).
    const run = runAvailability(skill, listing);
    const runButton = h("button", {
      class: "button button--primary skill__run",
      text: "Run Now",
      attrs: { type: "button", "data-run": skill.name },
    });
    runButton.disabled = !run.enabled;
    if (run.reason !== null) {
      runButton.title = run.reason;
    }
    const controls = [...buttons, runButton];
    runButton.addEventListener("click", () => {
      void start(skill, controls);
    });

    const facts = [
      capabilitiesLine(skill.capabilities),
      lastRunLine(skill),
      `Folder: ${skill.path}`,
    ];
    if (skill.entry !== null) {
      facts.push(`Script: ${skill.entry}`);
    }

    const children = [
      h("div", { class: "skill__head" }, [
        h("h4", { class: "skill__name", text: skill.name }),
        h("span", {
          class: trustClass(skill.trust),
          text: trustLabel(skill.trust),
        }),
      ]),
      h("p", { class: "hint", text: skill.description }),
      // The facts carry the row's state (a run that failed, a path that is there), so each one is
      // painted with its own tone instead of reading as one more grey line.
      ...facts.map((text) => h("p", { class: statusClass(text), text })),
      h("div", { class: "row" }, controls),
      h("p", { class: "hint skill__hint", text: trustHint(skill.trust, allowTrustedSilent) }),
    ];
    if (run.reason !== null) {
      const runHint = `Run Now is off: ${run.reason}.`;
      children.push(h("p", { class: statusClass(runHint, "hint skill__run-hint"), text: runHint }));
    }
    const blocked = blockedReasonLine(skill);
    if (blocked !== null) {
      // The row's own reason, drawn beside the badge: a quarantined skill must never read as a
      // decision the person made without the cause that produced it (GR-035, node 8.2).
      children.push(
        h("p", {
          class: statusClass(blocked, "hint skill__blocked"),
          text: blocked,
          attrs: { "data-blocked": "true" },
        }),
      );
    }

    return h("div", { class: "field skill", attrs: { "data-skill-name": skill.name } }, children);
  }

  function renderList(listing: SkillsListing): void {
    if (!listing.available) {
      list.replaceChildren(
        h("p", { class: "hint", text: "Nothing to show until the skills library is back." }),
      );
      return;
    }
    if (listing.skills.length === 0) {
      list.replaceChildren(
        h("p", {
          class: "hint",
          text: "Add a folder with a SKILL.md file inside the skills folder, then refresh — or open the folder with the button below.",
        }),
      );
      return;
    }
    list.replaceChildren(...listing.skills.map((skill) => renderSkill(skill, listing)));
  }

  async function refresh(): Promise<void> {
    refreshButton.disabled = true;
    const listing = await loadSkills();
    refreshButton.disabled = false;
    if (!panel.isConnected) {
      return;
    }
    paintStatus(statusNote, statusLine(listing));
    paintStatus(runnerLine, runnerNote(listing.runner));
    paintStatus(rootNote, rootPath(listing) ?? "No skills folder yet — Open folder creates it.");
    renderList(listing);
  }

  void refresh();
}
