/**
 * Key state of the chat slot's provider, for the Settings header (GR-007).
 *
 * The WebView cannot read the process environment or the keychain, so the core reduces both to
 * `configured` + `keySource` in `GET /providers`. That is all this module can ever render: the
 * key value never crosses into the WebView and is never part of the copy, the tooltip or a log
 * line. (The Rust `key_status` command still answers for opencode-go, for compatibility; the
 * window no longer calls it.)
 *
 * A missing key does not break Settings — the window stays fully usable — but every chat turn
 * will fail, so the state belongs in the header where it cannot be missed. It follows the chat
 * slot only: a provider nobody selected has nothing to warn about.
 */

import { PROVIDER_META, type ProviderId } from "../../shared/providers";
import { listProviders, type ProviderStatus, type ProvidersApiDeps } from "./providersApi";

/** Element id the tests and the runtime evidence scripts read. */
export const KEY_STATUS_ID = "key-status";

/** Fired on `window` after a key, a provider switch or a slot's provider changes. */
export const PROVIDERS_CHANGED_EVENT = "allice:providers-changed";

export type KeyStatusKind = "present" | "missing" | "unknown";

export interface KeyStatusView {
  readonly kind: KeyStatusKind;
  readonly text: string;
  /** Tooltip: the consequence, spelled out without ever naming a value. */
  readonly detail: string;
}

/**
 * Pure copy for the chat provider's state; exported so the wording is unit-tested.
 *
 * `status` is `null` when the core could not be asked — then nothing is guessed.
 */
export function keyStatusView(provider: ProviderId, status: ProviderStatus | null): KeyStatusView {
  const meta = PROVIDER_META[provider];
  if (status === null) {
    return {
      kind: "unknown",
      text: `${meta.label} key status unavailable — Allice core is not running`,
      detail: "The status is read from the core; it will show once the core is up.",
    };
  }
  if (!status.needsKey) {
    return {
      kind: "present",
      text: `${meta.label} runs locally — no key needed`,
      detail: `Chat is answered by ${meta.label} at ${status.baseUrl}.`,
    };
  }
  if (status.configured) {
    const where =
      status.keySource === "env"
        ? `from ${meta.keyEnv ?? "the environment"}`
        : "in the system keychain";
    return {
      kind: "present",
      text: `${meta.label} key detected`,
      detail: `The ${meta.label} key is read ${where}.`,
    };
  }
  return {
    kind: "missing",
    text: `${meta.label} key missing — add it in Providers${meta.keyEnv === null ? "" : ` or set ${meta.keyEnv}`}`,
    detail: "Chat requests will fail until the key is present.",
  };
}

/** Asks the core for `provider`'s status; `null` when it cannot answer. Never rejects. */
export async function readProviderStatus(
  provider: ProviderId,
  deps: ProvidersApiDeps = {},
): Promise<ProviderStatus | null> {
  const result = await listProviders(deps);
  if (!result.available) {
    return null;
  }
  return result.value.find((status) => status.id === provider) ?? null;
}

/**
 * The header element, rendered at once in its "checking" state and updated in place — again
 * whenever {@link PROVIDERS_CHANGED_EVENT} fires.
 *
 * `role="status"` + `aria-live="polite"` announces the flip without stealing focus.
 */
export function createKeyStatus(chatProvider: () => ProviderId): HTMLElement {
  const node = document.createElement("p");
  node.id = KEY_STATUS_ID;
  node.className = "key-status key-status--unknown";
  node.setAttribute("role", "status");
  node.setAttribute("aria-live", "polite");
  node.textContent = "checking provider key…";

  let generation = 0;
  const refresh = (): void => {
    const current = ++generation;
    const provider = chatProvider();
    void readProviderStatus(provider).then((status) => {
      // A newer refresh (or a closed window) wins over a slow answer.
      if (current !== generation || !node.isConnected) {
        return;
      }
      const view = keyStatusView(provider, status);
      node.className = `key-status key-status--${view.kind}`;
      node.textContent = view.text;
      node.title = view.detail;
    });
  };

  const onChange = (): void => {
    if (!node.isConnected) {
      // The shell was re-rendered: this node is gone for good.
      window.removeEventListener(PROVIDERS_CHANGED_EVENT, onChange);
      return;
    }
    refresh();
  };
  window.addEventListener(PROVIDERS_CHANGED_EVENT, onChange);
  refresh();
  return node;
}

/** Tells the header (and anything else listening) that provider state changed. */
export function announceProvidersChanged(): void {
  window.dispatchEvent(new Event(PROVIDERS_CHANGED_EVENT));
}
