/**
 * Permissions tab: the six switches that decide what Allice may do — here, and on the web.
 *
 * The tab is the human end of the sidecar's gate, so the copy is part of the contract: a switch
 * that is off has to read as *off with a reason*, never as something that might still work. Each
 * row therefore says what the switch covers, what happens while it is off, and — for the ones that
 * are easy to over-read — what it deliberately does **not** change:
 *
 * - **Computer control** is the master switch for *actions*: while it is off the gate refuses every
 *   capability a click, a keystroke, a screenshot or a command would need, so the switches that
 *   feed those actions add nothing until it is on. The state line at the top says exactly that
 *   instead of leaving the switches looking live. Two switches are deliberately not behind it — the
 *   **Webcam** has its own gate, and **Web search** asks a provider rather than this machine — so
 *   the state line names them as the exceptions rather than implying a dead switch that still
 *   takes photos or still searches.
 * - **Vision grounding** costs one vision-model request per step and sends a screenshot to the
 *   configured provider. Off by default, and off means a step that cannot be read fails with a
 *   reason rather than guessing.
 * - **Always confirm destructive actions** covers destructive-but-reversible actions only.
 *   Irreversible ones (delete, process kill, registry write) always ask and cannot be switched off
 *   (R-011), which is why the copy says so instead of implying the switch covers everything.
 * - **Webcam** is the camera's own switch. With it off every camera request — a still, a clip, a
 *   watch — is refused; with it on the camera still opens only when you ask for it, and the tray
 *   icon shows a camera while it is in use. The copy says that instead of the reservation note it
 *   carried while nothing could open the camera.
 * - **Web search** is one of the two switches here that ship **on** — the other is **Always
 *   confirm destructive actions** — so four of the six ship off. It ships on because the feature
 *   was asked for (S1): a fresh install searches until the person turns it off. It is read on
 *   every turn, and with it off the reply is the reply she gave before she could search at all —
 *   no tool is declared, so no query leaves the machine.
 *
 * Writes follow the same contract as the Voice and Avatar tabs: persist first, roll the widget back
 * and show the error when the write fails, so what is on screen is always what is on disk.
 */

import type { PermissionSettings, Settings } from "../../../shared/settings";
import { h, messageOf, type StatusTone, toast, toneClass } from "../dom";
import type { SettingsSession } from "../session";

/** One row: the document key it writes, the element id, and the words the user reads. */
export interface PermissionSwitch {
  readonly key: keyof PermissionSettings;
  readonly id: string;
  readonly label: string;
  readonly hint: string;
}

/** The id of the line that says whether the master switch makes the rest live. */
export const PERMISSION_STATE_ID = "permissions-state";

/** `computerControl` → `permission-computer-control`, deriving the id so it cannot drift. */
export function switchId(key: keyof PermissionSettings): string {
  return `permission-${key.replace(/[A-Z]/g, (letter) => `-${letter.toLowerCase()}`)}`;
}

/** The six switches, in the order a person should meet them: master first, exceptions last. */
export const PERMISSION_SWITCHES: readonly PermissionSwitch[] = [
  {
    key: "computerControl",
    id: switchId("computerControl"),
    label: "Computer control",
    hint: "The master switch. While it is off, every action is refused before it runs, whatever the switches below say. Turning it on does not make Allice act on her own: deleting, killing a process or writing to the registry still asks you first, every time.",
  },
  {
    key: "screenCapture",
    id: switchId("screenCapture"),
    label: "Screen capture",
    hint: "Lets Allice take a screenshot to work out what is on screen when a window cannot describe itself. The image is used for that one step and is never written to disk. Off by default, and nothing is captured while Computer control is off.",
  },
  {
    key: "webcam",
    id: switchId("webcam"),
    label: "Webcam",
    hint: "Lets Allice look through the camera when you ask her what she sees: one photo, a five-second clip, or a watch while you talk. The camera is opened only for that request and released as soon as it is done, and a still is used for the one answer and never written to disk — only a clip you asked for is saved, in the Allice folder under your user profile. While the camera is in use the tray icon shows a camera. Off by default, and with it off every camera request is refused.",
  },
  {
    key: "webSearch",
    id: switchId("webSearch"),
    label: "Web search",
    hint: "Lets Allice search the public web when an answer needs current information — a release, a price, a schedule — and cite the pages she used. A search sends your question to the search provider (Exa) and needs EXA_API_KEY in your environment. This switch ships on, and it is read on every turn, so turning it off applies to your next message. With it off — and also with no key, or when the service fails — she answers without web context and says she could not search. Computer control does not gate it: nothing is clicked, run or captured.",
  },
  {
    key: "grounding",
    id: switchId("grounding"),
    label: "Vision grounding",
    hint: "When a window's accessibility tree is unusable, Allice can ask the vision model to find the buttons and fields in one screenshot. That costs one vision-model request for such a step and sends the screenshot to the provider you configured. Off by default. With it off, that step fails with the reason instead of guessing.",
  },
  {
    key: "destructiveAlwaysConfirm",
    id: switchId("destructiveAlwaysConfirm"),
    label: "Always confirm destructive actions",
    hint: "Destructive but undoable actions — overwriting a file, sending a message, closing a window — ask before they run while this is on. Turning it off lets those run without asking. Irreversible actions (deleting a file, killing a process, writing to the registry) always ask and ignore this switch.",
  },
];

/** The sentence at the top of the tab: what is live right now, and why. */
export function permissionStateLine(permissions: PermissionSettings): string {
  if (!permissions.computerControl) {
    // The camera is not behind this switch: `permissions.webcam` alone decides, and a still, a clip
    // and a watch all work with computer control off. Saying every switch below went dead made the
    // webcam row read as dead while it was live (GR-030), so the exception is named instead.
    const camera = permissions.webcam
      ? "The camera is the exception: its own switch is on, so a photo, a clip or a watch still works when you ask for one."
      : "The camera is the exception, and its own switch is off, so every camera request is refused until you turn it on.";
    // Web search is the second switch that is not about this machine, so it stays live too — the
    // state line names it instead of repeating GR-030's "dead row" mistake for the newest switch.
    return `Computer control is off. Nothing is clicked, typed, captured from the screen or run on this machine, and the other switches add nothing until it is on. ${camera} Web search is also its own switch: it asks a search provider, never this machine, so only that switch decides whether she searches.`;
  }
  if (permissions.destructiveAlwaysConfirm) {
    return "Computer control is on. Undoable actions run, destructive ones ask first, and irreversible ones always ask.";
  }
  return "Computer control is on. Irreversible actions still ask; destructive ones no longer do, so a mis-click can overwrite a file.";
}

/**
 * The tone of that sentence, decided from the switches rather than from the words.
 *
 * Three states, three meanings: the master switch off is the one every action depends on, so it is
 * amber (nothing on this page is live yet); on with destructive actions still asking is the state
 * the copy calls for, so it is green; on with those confirmations skipped is amber too, because the
 * copy's own point is that a mis-click can now overwrite a file.
 */
export function permissionStateTone(permissions: PermissionSettings): StatusTone {
  if (!permissions.computerControl) {
    return "warning";
  }
  return permissions.destructiveAlwaysConfirm ? "good" : "warning";
}

export function renderPermissionsTab(panel: HTMLElement, session: SettingsSession): void {
  const state = h("p", {
    class: toneClass(permissionStateTone(session.settings.permissions)),
    text: permissionStateLine(session.settings.permissions),
    attrs: { id: PERMISSION_STATE_ID, role: "status" },
  });

  const header = h("header", { class: "panel__header" }, [
    h("h2", { class: "panel__title", text: "Permissions" }),
    h("p", {
      class: "panel__subtitle",
      text: "Allice can act on this machine only through the permissions you grant here. Every action goes through them, and every action is written to a log beside the settings file.",
    }),
  ]);

  const showState = (): void => {
    state.textContent = permissionStateLine(session.settings.permissions);
    state.className = toneClass(permissionStateTone(session.settings.permissions));
  };

  const rows = PERMISSION_SWITCHES.map((entry) => {
    const input = h("input", { attrs: { type: "checkbox", id: entry.id } });
    input.checked = session.settings.permissions[entry.key];

    /** Restore the widget from the last document that actually reached the disk. */
    const revert = (): void => {
      input.checked = session.settings.permissions[entry.key];
      showState();
    };

    input.addEventListener("change", () => {
      void persist(entry, input.checked, revert);
    });

    return h("div", { class: "field" }, [
      h("div", { class: "field field--inline" }, [
        h("label", { class: "field__label", text: entry.label, attrs: { for: entry.id } }),
        input,
      ]),
      h("p", { class: "hint", text: entry.hint, attrs: { id: `${entry.id}-hint` } }),
    ]);
  });

  async function persist(
    entry: PermissionSwitch,
    next: boolean,
    revert: () => void,
  ): Promise<void> {
    const document: Settings = {
      ...session.settings,
      permissions: { ...session.settings.permissions, [entry.key]: next },
    };
    try {
      // One write of the whole document: the sidecar reads every section, and a partial write is
      // how a switch and the rest of the settings end up disagreeing.
      await session.persist(document);
      showState();
      toast(`${entry.label} is now ${next ? "on" : "off"}.`, "success");
    } catch (error) {
      revert();
      toast(
        `Could not save ${entry.label} (${messageOf(error)}). The switch is unchanged.`,
        "error",
      );
    }
  }

  const switchesCard = h("section", { class: "card" }, [
    h("h3", { class: "card__title", text: "What Allice may do" }),
    state,
    ...rows,
  ]);

  const gateCard = h("section", { class: "card" }, [
    h("h3", { class: "card__title", text: "How the gate works" }),
    h("p", {
      class: "hint",
      text: "Three things decide whether an action runs: the capability it needs (these switches), whether it can be undone, and your answer when Allice asks. A refusal is shown in the chat window with the reason, and nothing is retried silently.",
    }),
    h("p", {
      class: "hint",
      text: "A change here applies to her next action, not the next launch. Every decision — allowed, approved, denied or timed out — is appended to audit.jsonl in the Allice folder under your user profile.",
    }),
  ]);

  panel.replaceChildren(header, switchesCard, gateCard);
}
