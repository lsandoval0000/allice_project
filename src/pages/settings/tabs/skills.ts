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
 * Everything the sidecar answers is drawn as data — the library can be missing (no memory
 * database, so nowhere to keep trust) or unreadable, and the tab says so instead of failing. The
 * runner is deliberately **not** here: node 2.2 ships it, so the page says running is not available
 * yet and changes only trust.
 */

import { h, toast } from "../dom";
import type { SettingsSession } from "../session";
import {
  loadSkills,
  rearmSkill,
  revealSkillsRoot,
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
 * `runner` is the sidecar's own answer, so the copy stays true if branch 2 ever flips it — and it
 * never claims a Run button that does not exist.
 */
export function runnerNote(runner: boolean): string {
  return runner
    ? "Skills can be started from the chat window. This page manages trust only."
    : "Running a skill from this page is not available yet: the sandboxed runner that would start one is not built, so this page only lists skills and manages their trust.";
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
    text: "Running a skill from this page is not available yet.",
    attrs: { id: "skills-runner" },
  });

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
        rootNote.textContent = result.path;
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

  function renderSkill(skill: Skill): HTMLElement {
    const actions = actionsFor(skill.trust);
    const buttons = actions.map((action) =>
      h("button", {
        class: action.kind === "quarantine" ? "button button--danger" : "button",
        text: action.label,
        attrs: {
          type: "button",
          "data-action": action.kind,
          "data-skill-name": skill.name,
        },
      }),
    );
    actions.forEach((action, index) => {
      buttons[index]?.addEventListener("click", () => {
        void apply(skill, action, buttons);
      });
    });

    const facts = [
      capabilitiesLine(skill.capabilities),
      lastRunLine(skill),
      `Folder: ${skill.path}`,
    ];
    if (skill.entry !== null) {
      facts.push(`Script: ${skill.entry}`);
    }

    return h("div", { class: "field skill", attrs: { "data-skill-name": skill.name } }, [
      h("div", { class: "skill__head" }, [
        h("h4", { class: "skill__name", text: skill.name }),
        h("span", {
          class: trustClass(skill.trust),
          text: trustLabel(skill.trust),
        }),
      ]),
      h("p", { class: "hint", text: skill.description }),
      ...facts.map((text) => h("p", { class: "hint", text })),
      h("div", { class: "row" }, buttons),
      h("p", { class: "hint skill__hint", text: trustHint(skill.trust, allowTrustedSilent) }),
    ]);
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
    list.replaceChildren(...listing.skills.map(renderSkill));
  }

  async function refresh(): Promise<void> {
    refreshButton.disabled = true;
    const listing = await loadSkills();
    refreshButton.disabled = false;
    if (!panel.isConnected) {
      return;
    }
    statusNote.textContent = statusLine(listing);
    runnerLine.textContent = runnerNote(listing.runner);
    rootNote.textContent = rootPath(listing) ?? "No skills folder yet — Open folder creates it.";
    renderList(listing);
  }

  void refresh();
}
