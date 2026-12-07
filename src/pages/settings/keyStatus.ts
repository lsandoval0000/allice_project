/**
 * Subscription-key presence check for the Settings header.
 *
 * The WebView cannot read the process environment, so the Rust side exposes `key_status`,
 * which reduces `ALLICE_OPEN_CODE_SUBSCRIPTION_KEY` to a boolean. That boolean is all this
 * module can ever render: the key value never crosses the IPC boundary and is never part of
 * the copy, the tooltip or a log line.
 *
 * A missing key does not break Settings — the window stays fully usable — but every model
 * call will fail, so the state belongs in the header where it cannot be missed, not buried
 * in a tab.
 */

import { type StatusTone, toneClass } from "./dom";

export const SUBSCRIPTION_KEY_ENV = "ALLICE_OPEN_CODE_SUBSCRIPTION_KEY";
/** Element id the tests and the runtime evidence scripts read. */
export const KEY_STATUS_ID = "key-status";

export type KeyStatusKind = "present" | "missing" | "unknown";

/**
 * The tone the header pill paints each state with.
 *
 * Explicit rather than inferred from the copy: the three states are a typed enum, and the header
 * must agree with the green/amber the pill already carried — a key that is still to be configured
 * is amber (set it), one whose check could not run at all is red (the window does not know).
 */
export function keyStatusTone(kind: KeyStatusKind): StatusTone {
  switch (kind) {
    case "present":
      return "good";
    case "missing":
      return "warning";
    case "unknown":
      return "error";
  }
}

export interface KeyStatusView {
  readonly kind: KeyStatusKind;
  readonly text: string;
  /** Tooltip: the consequence, spelled out without ever naming a value. */
  readonly detail: string;
}

/** Pure copy for each state; exported so the wording is unit-tested, not eyeballed. */
export function keyStatusView(kind: KeyStatusKind): KeyStatusView {
  switch (kind) {
    case "present":
      return {
        kind,
        text: "subscription key detected",
        detail: `${SUBSCRIPTION_KEY_ENV} is set for this session.`,
      };
    case "missing":
      return {
        kind,
        text: `subscription key missing — set ${SUBSCRIPTION_KEY_ENV} and restart Allice`,
        detail: "Chat and vision requests will fail until the key is present.",
      };
    case "unknown":
      return {
        kind,
        text: `subscription key status unavailable — check ${SUBSCRIPTION_KEY_ENV}`,
        detail: "The key-status command did not answer; the environment may still be set.",
      };
  }
}

/**
 * Asks Rust whether the key is present.
 *
 * Resolves to `"unknown"` rather than throwing: the header must always have something to
 * say, and an unreachable command is a state worth showing, not a crash.
 */
export async function readKeyStatus(): Promise<KeyStatusKind> {
  try {
    const { invoke } = await import("@tauri-apps/api/core");
    const present = await invoke<boolean>("key_status");
    return present === true ? "present" : "missing";
  } catch (error) {
    console.warn("[allice] subscription key status unavailable", error);
    return "unknown";
  }
}

/**
 * The header element, rendered at once in its "checking" state and updated in place.
 *
 * `role="status"` + `aria-live="polite"` announces the flip without stealing focus.
 */
export function createKeyStatus(): HTMLElement {
  const node = document.createElement("p");
  node.id = KEY_STATUS_ID;
  // "checking" is a wait, not a verdict: the pill starts amber and settles on its own tone.
  node.className = `key-status key-status--unknown ${toneClass("warning")}`;
  node.setAttribute("role", "status");
  node.setAttribute("aria-live", "polite");
  node.textContent = "checking subscription key…";

  void readKeyStatus().then((kind) => {
    if (!node.isConnected) {
      return;
    }
    const view = keyStatusView(kind);
    node.className = `key-status key-status--${view.kind} ${toneClass(keyStatusTone(view.kind))}`;
    node.textContent = view.text;
    node.title = view.detail;
  });

  return node;
}
