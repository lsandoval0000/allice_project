/** Placeholder panel for the settings sections that arrive in later milestones. */

import { h } from "../dom";

export const PLACEHOLDER_MESSAGE = "Configured in a later milestone.";

export function renderPlaceholderTab(panel: HTMLElement, label: string): void {
  panel.replaceChildren(
    h("header", { class: "panel__header" }, [h("h2", { class: "panel__title", text: label })]),
    h("p", { class: "hint", text: PLACEHOLDER_MESSAGE }),
  );
}
