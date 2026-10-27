/**
 * Providers tab: one card per model provider (GR-007).
 *
 * Each card switches the provider on, takes a key, overrides the endpoint, tests the connection
 * and syncs the model list. What lives in the settings document (the switch, the base URL, the
 * synced list) is written immediately, one save per action; keys never touch it. A key goes
 * straight from the password field to `PUT /providers/{id}/key` — the core stores it in the
 * system keychain — and the field is cleared before the request is even answered. Nothing ever
 * reads a key back: the card only knows *whether* one is set and *where* it comes from.
 *
 * Settings stays usable with the core down: the switch and base URL still save; keys, tests
 * and syncs say the core is not running.
 */

import { PROVIDER_IDS, PROVIDER_META, type ProviderId } from "../../../shared/providers";
import type { Settings } from "../../../shared/settings";
import { h, messageOf, toast } from "../dom";
import { announceProvidersChanged } from "../keyStatus";
import {
  type ApiResult,
  deleteProviderKey,
  fetchProviderModels,
  listProviders,
  type ProviderStatus,
  setProviderKey,
  testProvider,
} from "../providersApi";
import type { SettingsSession } from "../session";
import { syncCatalog } from "./catalogSync";
import { formatSyncedAt } from "./models";

export type ProviderStateKind = "ok" | "missing" | "neutral" | "unknown";

export interface ProviderStateView {
  readonly kind: ProviderStateKind;
  readonly text: string;
}

/**
 * The card's state pill. `status` is `null` while loading or when the core is down;
 * `reachable` is the last connection test's verdict, when one ran.
 */
export function providerStateView(
  status: ProviderStatus | null,
  reachable: boolean | null = null,
): ProviderStateView {
  if (status === null) {
    return { kind: "unknown", text: "Status unavailable" };
  }
  if (!status.needsKey) {
    if (reachable === false) {
      return { kind: "missing", text: "Server not reachable" };
    }
    return reachable === true
      ? { kind: "ok", text: "Server reachable" }
      : { kind: "neutral", text: "Local · no key needed" };
  }
  if (!status.configured) {
    return { kind: "missing", text: "No key" };
  }
  return status.keySource === "env"
    ? { kind: "ok", text: "Key in environment" }
    : { kind: "ok", text: "Key in keychain" };
}

/** `""` clears the override; otherwise an absolute http(s) URL, or `null` when invalid. */
export function normaliseBaseUrl(value: string): string | null {
  const trimmed = value.trim();
  if (trimmed.length === 0) {
    return "";
  }
  try {
    const url = new URL(trimmed);
    return url.protocol === "http:" || url.protocol === "https:" ? trimmed : null;
  } catch {
    return null;
  }
}

/** The base URL the settings document holds for `id` (`""` = the documented default). */
export function savedBaseUrl(settings: Settings, id: ProviderId): string {
  return (id === "opencode" ? settings.opencode.baseUrl : settings.providers[id].baseUrl) ?? "";
}

/** Returns `settings` with `id`'s base URL override set (or removed for `""`). */
export function withBaseUrl(settings: Settings, id: ProviderId, baseUrl: string): Settings {
  if (id === "opencode") {
    const { baseUrl: _previous, ...opencode } = settings.opencode;
    return { ...settings, opencode: baseUrl === "" ? opencode : { ...opencode, baseUrl } };
  }
  const { baseUrl: _previous, ...section } = settings.providers[id];
  return {
    ...settings,
    providers: { ...settings.providers, [id]: baseUrl === "" ? section : { ...section, baseUrl } },
  };
}

/** One-line description of a provider's synced model list. */
export function modelListSummary(settings: Settings, id: ProviderId): string {
  const catalog = id === "opencode" ? settings.opencode.catalog : settings.providers[id].catalog;
  if (catalog.syncedAt === null || catalog.models.length === 0) {
    return id === "opencode" ? "Bundled model list · never synced" : "No models synced yet";
  }
  const count = catalog.models.length;
  return `${count} model${count === 1 ? "" : "s"} · last sync ${formatSyncedAt(catalog.syncedAt)}`;
}

/** A card's live pieces, updated in place when the core answers. */
interface CardHandle {
  readonly id: ProviderId;
  readonly element: HTMLElement;
  update(status: ProviderStatus | null): void;
}

export function renderProvidersTab(panel: HTMLElement, session: SettingsSession): void {
  const header = h("header", { class: "panel__header" }, [
    h("h2", { class: "panel__title", text: "Providers" }),
    h("p", {
      class: "panel__subtitle",
      text: "Where models come from. Keys are stored in the system keychain and never shown again; an environment variable, when set, takes precedence.",
    }),
  ]);

  const notice = h("p", { class: "banner banner--warning", attrs: { role: "status" } });
  notice.hidden = true;

  const cards = PROVIDER_IDS.map((id) => providerCard(session, id));
  panel.replaceChildren(
    header,
    notice,
    h(
      "div",
      { class: "stack" },
      cards.map((card) => card.element),
    ),
  );

  void listProviders().then((result) => {
    if (!panel.isConnected) {
      return;
    }
    if (!result.available) {
      notice.textContent = `${result.detail} — switches and base URLs still save; keys, tests and syncs need the core.`;
      notice.hidden = false;
      for (const card of cards) {
        card.update(null);
      }
      return;
    }
    for (const card of cards) {
      card.update(result.value.find((status) => status.id === card.id) ?? null);
    }
  });
}

function providerCard(session: SettingsSession, id: ProviderId): CardHandle {
  const meta = PROVIDER_META[id];
  let status: ProviderStatus | null = null;
  let reachable: boolean | null = null;

  const pill = h("span", { class: "provider-state provider-state--unknown", text: "Checking…" });
  const result = h("p", {
    class: "hint",
    attrs: { id: `provider-${id}-result`, role: "status", "aria-live": "polite" },
  });
  const listSummary = h("p", { class: "hint", text: modelListSummary(session.settings, id) });

  const drawState = (): void => {
    const view = providerStateView(status, reachable);
    pill.className = `provider-state provider-state--${view.kind}`;
    pill.textContent = view.text;
  };

  const children: HTMLElement[] = [
    h("div", { class: "provider-card__head" }, [
      h("h3", { class: "card__title", text: meta.label }),
      pill,
    ]),
  ];

  // --- enabled switch (opencode-go is always available: it is the default) ---
  if (id !== "opencode") {
    const enabled = h("input", { attrs: { type: "checkbox", id: `provider-${id}-enabled` } });
    enabled.checked = session.settings.providers[id].enabled;
    enabled.addEventListener("change", () => {
      const next: Settings = {
        ...session.settings,
        providers: {
          ...session.settings.providers,
          [id]: { ...session.settings.providers[id], enabled: enabled.checked },
        },
      };
      void persist(
        session,
        next,
        `${meta.label} ${enabled.checked ? "enabled" : "disabled"}.`,
      ).then((saved) => {
        if (!saved) {
          enabled.checked = session.settings.providers[id].enabled;
        }
      });
    });
    children.push(
      h("div", { class: "field field--inline" }, [
        h("label", {
          class: "field__label",
          text: "Offer in the model pickers",
          attrs: { for: enabled.id },
        }),
        enabled,
      ]),
    );
  }

  // --- key (write-only) ---
  let deleteKey: HTMLButtonElement | null = null;
  let envNote: HTMLElement | null = null;
  if (meta.needsKey) {
    const keyInput = h("input", {
      class: "input",
      attrs: {
        type: "password",
        id: `provider-${id}-key`,
        autocomplete: "off",
        spellcheck: "false",
        placeholder: "Paste a key to store it",
      },
    });
    const saveKey = h("button", {
      class: "button button--primary",
      text: "Save key",
      attrs: { type: "button" },
    });
    const removeKey = h("button", {
      class: "button",
      text: "Delete key",
      attrs: { type: "button" },
    });
    deleteKey = removeKey;
    envNote = h("p", { class: "hint" });
    envNote.hidden = true;

    const submit = async (): Promise<void> => {
      const key = keyInput.value;
      // Cleared before the request resolves: the value lives only in this call.
      keyInput.value = "";
      if (key.trim().length === 0) {
        toast("Paste a key first.", "error");
        return;
      }
      saveKey.disabled = true;
      try {
        const answer = await setProviderKey(id, key);
        if (applyStatus(answer)) {
          toast(`${meta.label} key saved in the system keychain.`, "success");
        } else {
          toast(`Could not save the ${meta.label} key (${detailOf(answer)}).`, "error");
        }
      } finally {
        saveKey.disabled = false;
      }
    };
    saveKey.addEventListener("click", () => {
      void submit();
    });
    keyInput.addEventListener("keydown", (event: KeyboardEvent) => {
      if (event.key === "Enter") {
        event.preventDefault();
        void submit();
      }
    });
    removeKey.addEventListener("click", () => {
      removeKey.disabled = true;
      void deleteProviderKey(id).then((answer) => {
        if (applyStatus(answer)) {
          toast(`${meta.label} key removed from the keychain.`, "success");
        } else {
          toast(`Could not delete the ${meta.label} key (${detailOf(answer)}).`, "error");
        }
        drawKeyControls();
      });
    });

    children.push(
      h("div", { class: "field" }, [
        h("label", { class: "field__label", text: "API key", attrs: { for: keyInput.id } }),
        h("div", { class: "row row--picker" }, [keyInput, saveKey, removeKey]),
        envNote,
      ]),
    );
  }

  const drawKeyControls = (): void => {
    if (deleteKey === null || envNote === null) {
      return;
    }
    const fromEnv = status?.keySource === "env";
    deleteKey.disabled = status === null || status.keySource !== "keychain";
    envNote.hidden = !fromEnv;
    envNote.textContent = fromEnv
      ? `Read from ${meta.keyEnv ?? "the environment"}, which wins over the keychain. Unset it to use a stored key.`
      : "";
  };

  /** Applies a fresh status from a key call; `false` when the call failed. */
  const applyStatus = (answer: ApiResult<ProviderStatus>): boolean => {
    if (!answer.available) {
      return false;
    }
    status = answer.value;
    drawState();
    drawKeyControls();
    announceProvidersChanged();
    return true;
  };

  // --- base URL ---
  const baseUrl = h("input", {
    class: "input",
    attrs: {
      type: "url",
      id: `provider-${id}-base-url`,
      placeholder: meta.defaultBaseUrl,
      autocomplete: "off",
      spellcheck: "false",
    },
  });
  baseUrl.value = savedBaseUrl(session.settings, id);
  baseUrl.addEventListener("change", () => {
    const value = normaliseBaseUrl(baseUrl.value);
    if (value === null) {
      baseUrl.value = savedBaseUrl(session.settings, id);
      toast("The base URL must be an http:// or https:// address.", "error");
      return;
    }
    if (value === savedBaseUrl(session.settings, id)) {
      return;
    }
    const message =
      value === "" ? `${meta.label} uses its default endpoint.` : `${meta.label} base URL saved.`;
    void persist(session, withBaseUrl(session.settings, id, value), message).then((saved) => {
      baseUrl.value = savedBaseUrl(session.settings, id);
      if (saved) {
        reachable = null;
        drawState();
      }
    });
  });
  children.push(
    h("div", { class: "field" }, [
      h("label", { class: "field__label", text: "Base URL", attrs: { for: baseUrl.id } }),
      baseUrl,
      h("p", { class: "hint", text: "Leave empty for the default shown." }),
    ]),
  );

  // --- test + sync ---
  const testButton = h("button", {
    class: "button",
    text: "Test connection",
    attrs: { type: "button" },
  });
  testButton.addEventListener("click", () => {
    testButton.disabled = true;
    result.textContent = "Testing…";
    void testProvider(id)
      .then((answer) => {
        if (!answer.available) {
          result.textContent = answer.detail;
          return;
        }
        reachable = answer.value.ok;
        result.textContent = answer.value.detail;
        drawState();
      })
      .finally(() => {
        testButton.disabled = false;
      });
  });

  const syncButton = h("button", {
    class: "button",
    text: "Sync models",
    attrs: { type: "button" },
  });
  syncButton.addEventListener("click", () => {
    syncButton.disabled = true;
    result.textContent = "Syncing…";
    void syncModels(session, id)
      .then((message) => {
        result.textContent = message;
        listSummary.textContent = modelListSummary(session.settings, id);
      })
      .finally(() => {
        syncButton.disabled = false;
      });
  });

  children.push(h("div", { class: "row" }, [testButton, syncButton]), listSummary, result);

  const element = h(
    "section",
    { class: "card provider-card", attrs: { id: `provider-${id}` } },
    children,
  );
  drawKeyControls();

  return {
    id,
    element,
    update(next) {
      status = next;
      drawState();
      drawKeyControls();
    },
  };
}

function detailOf(answer: ApiResult<unknown>): string {
  return answer.available ? "unexpected answer" : answer.detail;
}

/** Persists `next`; toasts the outcome and resolves whether it was written. */
async function persist(
  session: SettingsSession,
  next: Settings,
  success: string,
): Promise<boolean> {
  try {
    await session.persist(next);
  } catch (error) {
    toast(`Could not save (${messageOf(error)}).`, "error");
    return false;
  }
  toast(success, "success");
  announceProvidersChanged();
  return true;
}

/**
 * Refreshes a provider's model list and stores it in one save. opencode-go keeps its own sync
 * (the bundled seed, endpoint metadata); every other provider goes through the core.
 * Resolves the line the card shows.
 */
async function syncModels(session: SettingsSession, id: ProviderId): Promise<string> {
  const label = PROVIDER_META[id].label;
  if (id === "opencode") {
    const outcome = await syncCatalog(session);
    if (outcome.status === "failed") {
      toast(outcome.message, "error");
      return outcome.message;
    }
    toast(`Synced ${outcome.modelCount} models from ${label}.`, "success");
    return `Synced ${outcome.modelCount} models.`;
  }
  const answer = await fetchProviderModels(id);
  if (!answer.available) {
    toast(`Could not sync ${label} (${answer.detail}).`, "error");
    return answer.detail;
  }
  const section = session.settings.providers[id];
  const next: Settings = {
    ...session.settings,
    providers: {
      ...session.settings.providers,
      [id]: {
        ...section,
        catalog: {
          ...section.catalog,
          models: answer.value.models,
          syncedAt: answer.value.fetchedAt,
        },
      },
    },
  };
  const count = answer.value.models.length;
  const saved = await persist(session, next, `Synced ${count} models from ${label}.`);
  return saved ? `Synced ${count} models.` : "The model list could not be saved.";
}
