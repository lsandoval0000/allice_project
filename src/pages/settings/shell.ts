/**
 * Settings window shell: the header strip, the left tab rail and the panel host.
 *
 * The Models, Voice, Avatar, Memory, Skills, Permissions and Diagnostics tabs are implemented; the
 * shared placeholder remains the fallback for any tab that has no panel yet. The header carries the
 * subscription-key state for the whole window, and the footer carries the absolute document path
 * plus "Run setup again" — the first-run wizard's re-entry point, so it is never a one-shot trap.
 * The tab rail follows the WAI-ARIA tabs pattern (vertical orientation, roving focus with the
 * arrow keys) so it is usable from the keyboard alone.
 */

import { h, toast } from "./dom";
import { createKeyStatus } from "./keyStatus";
import type { SettingsSession } from "./session";
import { renderAvatarTab } from "./tabs/avatar";
import { renderDiagnosticsTab } from "./tabs/diagnostics";
import { renderMemoryTab } from "./tabs/memory";
import { renderModelsTab } from "./tabs/models";
import { renderPermissionsTab } from "./tabs/permissions";
import { renderPlaceholderTab } from "./tabs/placeholder";
import { renderSkillsTab } from "./tabs/skills";
import { renderVoiceTab } from "./tabs/voice";
import { runSetupAgain } from "./wizard";

export const TABS = [
  { id: "models", label: "Models" },
  { id: "voice", label: "Voice" },
  { id: "avatar", label: "Avatar" },
  { id: "memory", label: "Memory" },
  { id: "skills", label: "Skills" },
  { id: "permissions", label: "Permissions" },
  { id: "diagnostics", label: "Diagnostics" },
] as const;

export type TabId = (typeof TABS)[number]["id"];

/** Renders the whole settings window into `root`. */ export function renderSettingsShell(
  root: HTMLElement,
  session: SettingsSession,
): void {
  const panel = h("section", {
    class: "panel",
    attrs: {
      id: "settings-panel",
      role: "tabpanel",
      tabindex: "0",
      "aria-labelledby": `tab-models`,
    },
  });

  const buttons: HTMLButtonElement[] = [];
  let modelsRendered = false;

  const tablist = h("div", {
    class: "rail__tabs",
    attrs: { role: "tablist", "aria-orientation": "vertical", "aria-label": "Settings sections" },
  });

  const selectTab = (id: TabId, focus = false): void => {
    for (const button of buttons) {
      const active = button.dataset.tab === id;
      button.setAttribute("aria-selected", active ? "true" : "false");
      button.tabIndex = active ? 0 : -1;
      button.classList.toggle("rail__tab--active", active);
      if (active && focus) {
        button.focus();
      }
    }
    panel.setAttribute("aria-labelledby", `tab-${id}`);
    if (id === "models") {
      renderModelsTab(panel, session, { autoSync: !modelsRendered });
      modelsRendered = true;
      return;
    }
    if (id === "voice") {
      renderVoiceTab(panel, session);
      return;
    }
    if (id === "avatar") {
      renderAvatarTab(panel, session);
      return;
    }
    if (id === "memory") {
      renderMemoryTab(panel, session);
      return;
    }
    if (id === "skills") {
      renderSkillsTab(panel, session);
      return;
    }
    if (id === "permissions") {
      renderPermissionsTab(panel, session);
      return;
    }
    if (id === "diagnostics") {
      renderDiagnosticsTab(panel, session);
      return;
    }
    renderPlaceholderTab(panel, TABS.find((tab) => tab.id === id)?.label ?? id);
  };

  for (const tab of TABS) {
    const button = h("button", {
      class: "rail__tab",
      text: tab.label,
      attrs: {
        type: "button",
        role: "tab",
        id: `tab-${tab.id}`,
        "aria-controls": "settings-panel",
        "aria-selected": "false",
      },
    });
    button.dataset.tab = tab.id;
    button.tabIndex = -1;
    button.addEventListener("click", () => {
      selectTab(tab.id);
    });
    buttons.push(button);
    tablist.append(button);
  }

  tablist.addEventListener("keydown", (event: KeyboardEvent) => {
    if (event.key !== "ArrowDown" && event.key !== "ArrowUp") {
      return;
    }
    const index = buttons.indexOf(document.activeElement as HTMLButtonElement);
    if (index < 0) {
      return;
    }
    event.preventDefault();
    const step = event.key === "ArrowDown" ? 1 : buttons.length - 1;
    const next = buttons[(index + step) % buttons.length];
    const tab = TABS.find((candidate) => candidate.id === next.dataset.tab);
    if (tab !== undefined) {
      selectTab(tab.id, true);
    }
  });

  const rail = h("aside", { class: "rail" }, [
    h("div", { class: "rail__brand" }, [
      h("span", { class: "rail__name", text: "Allice" }),
      h("span", { class: "rail__subtitle", text: "Settings" }),
    ]),
    tablist,
  ]);

  // Header strip first: the subscription-key state applies to the whole window, so it is
  // rendered above every tab rather than inside one.
  const children: (Node | string)[] = [createKeyStatus()];
  if (session.problem !== null) {
    children.push(
      h("p", {
        class: "banner banner--warning",
        text: session.problem,
        attrs: { role: "status" },
      }),
    );
  }
  children.push(panel);
  children.push(
    h("footer", { class: "footer" }, [
      h("span", { class: "footer__label", text: "Settings file" }),
      h("code", { class: "footer__path", text: session.path }),
      h("span", {
        class: "footer__state",
        text: session.writable ? "writable" : "read-only",
      }),
      runSetupButton(),
    ]),
  );

  root.replaceChildren(
    h("div", { class: "settings" }, [rail, h("main", { class: "content" }, children)]),
  );

  selectTab("models");
}

/**
 * "Run setup again": the first-run flow is never a one-shot trap.
 *
 * The wizard is a window of its own (`wizard.html`), so this only asks the shell to open it — the
 * page reads the document it needs itself. A refusal is a toast, never a silent no-op: the shell
 * command is the one thing here that can fail.
 */
function runSetupButton(): HTMLButtonElement {
  const button = h("button", {
    class: "button",
    text: "Run setup again",
    attrs: { type: "button", id: "run-setup", title: "Open the first-time setup flow again" },
  });
  button.addEventListener("click", () => {
    button.disabled = true;
    void runSetupAgain().then((result) => {
      button.disabled = false;
      if (!result.ok) {
        toast(`Setup could not be opened (${result.detail}).`, "error");
      }
    });
  });
  return button;
}
