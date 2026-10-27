/**
 * Models tab: a provider and a model for each of the three slots, plus the opencode-go catalog
 * sync controls (GR-007).
 *
 * Every control writes immediately — there is no Save button — and a failed write rolls the
 * widget back to the persisted value, so what the UI shows is always what is on disk. A slot's
 * provider and model are written together, in one save, so the document never pairs a provider
 * with another provider's model.
 */

import { activeCatalog, hasSyncedCatalog, type ModelInfo } from "../../../shared/catalog";
import {
  EXTRA_PROVIDER_IDS,
  isProviderId,
  PROVIDER_META,
  type ProviderId,
} from "../../../shared/providers";
import type { Settings } from "../../../shared/settings";
import { h, messageOf, toast } from "../dom";
import { announceProvidersChanged } from "../keyStatus";
import type { SettingsSession } from "../session";
import { autoSyncIfDue, syncCatalog } from "./catalogSync";

/** The three slots the settings schema (and every later sub-plan) depends on. */
export const MODEL_ROLES = ["chat", "vision", "utility"] as const;

export type ModelRole = (typeof MODEL_ROLES)[number];

export const MODEL_ROLE_LABELS: Record<ModelRole, string> = {
  chat: "Chat model",
  vision: "Vision model",
  utility: "Utility model",
};

export interface PickerOption {
  readonly value: string;
  readonly label: string;
}

/**
 * Options for one picker: the whole active catalog, with the current selection kept visible
 * even when a sync dropped it, so a stale choice is never silently replaced.
 */
export function pickerOptions(catalog: readonly ModelInfo[], selected: string): PickerOption[] {
  const options: PickerOption[] = catalog.map((model) => ({
    value: model.id,
    label: model.modality === "vision" ? `${model.id} · vision` : model.id,
  }));
  if (selected.length > 0 && !options.some((option) => option.value === selected)) {
    options.push({ value: selected, label: `${selected} (not in the active catalog)` });
  }
  return options;
}

/** Deterministic, locale-independent timestamp for the sync status line. */
export function formatSyncedAt(iso: string | null): string {
  if (iso === null) {
    return "never";
  }
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) {
    return "unknown";
  }
  return `${date.toISOString().slice(0, 16).replace("T", " ")} UTC`;
}

/** One-line description of where the picker list comes from. */
export function catalogSummary(settings: Settings): string {
  const catalog = activeCatalog(settings);
  const cache = settings.opencode.catalog;
  if (!hasSyncedCatalog(settings)) {
    return `Bundled default · ${catalog.length} models · never synced`;
  }
  return `Synced catalog · ${catalog.length} models · last sync ${formatSyncedAt(cache.syncedAt)}`;
}

/**
 * `endpoint-style · modality` for the selected id, or an explicit note when it is unknown.
 *
 * opencode-go needs the id in its catalog to route it; every other provider takes an id as typed.
 */
export function describeModel(
  catalog: readonly ModelInfo[],
  id: string,
  provider: ProviderId = "opencode",
): string {
  const model = catalog.find((entry) => entry.id === id);
  if (model !== undefined) {
    return `${model.endpointStyle} · ${model.modality}`;
  }
  return provider === "opencode"
    ? "Not in the active catalog — requests will fail until it is synced back."
    : `Not in the synced ${PROVIDER_META[provider].label} list — sent to the provider as typed.`;
}

/** The model list a slot shows for `provider`: opencode's active catalog, or the synced list. */
export function catalogFor(settings: Settings, provider: ProviderId): readonly ModelInfo[] {
  return provider === "opencode"
    ? activeCatalog(settings)
    : settings.providers[provider].catalog.models;
}

/**
 * Providers a slot can pick: opencode-go, every enabled provider, and the current one even when
 * it was switched off since — a saved choice is never silently hidden.
 */
export function providerOptions(settings: Settings, current: ProviderId): PickerOption[] {
  const ids: ProviderId[] = [
    "opencode",
    ...EXTRA_PROVIDER_IDS.filter((id) => settings.providers[id].enabled || id === current),
  ];
  return ids.map((id) => ({
    value: id,
    label:
      id !== "opencode" && !settings.providers[id].enabled
        ? `${PROVIDER_META[id].label} (disabled)`
        : PROVIDER_META[id].label,
  }));
}

/**
 * The model a slot falls to when its provider changes: the previous id if the new list has it,
 * a vision model for the vision slot, otherwise the first entry. An empty list keeps `previous`
 * (flagged in the picker) until the provider is synced or an id is typed.
 */
export function defaultModelFor(
  catalog: readonly ModelInfo[],
  role: ModelRole,
  previous: string,
): string {
  if (catalog.some((model) => model.id === previous)) {
    return previous;
  }
  const preferred =
    role === "vision" ? catalog.find((model) => model.modality === "vision") : undefined;
  return preferred?.id ?? catalog[0]?.id ?? previous;
}

export interface OptionGroup {
  /** `""` for the ungrouped case. */
  readonly label: string;
  readonly options: readonly PickerOption[];
}

/** Lists longer than this are split into `<optgroup>`s by their `vendor/` prefix. */
export const GROUP_THRESHOLD = 40;

/**
 * Groups a long list (OpenRouter publishes hundreds of `vendor/model` ids) by prefix so the
 * picker stays scannable. Short lists, and ids without a prefix, are left as one flat group.
 */
export function groupOptions(options: readonly PickerOption[]): OptionGroup[] {
  // Gemini, OpenAI and local servers publish bare ids: grouping them would only add one
  // meaningless "other" heading.
  if (
    options.length <= GROUP_THRESHOLD ||
    !options.some((option) => option.value.indexOf("/") > 0)
  ) {
    return [{ label: "", options }];
  }
  const groups = new Map<string, PickerOption[]>();
  for (const option of options) {
    const slash = option.value.indexOf("/");
    const label = slash > 0 ? option.value.slice(0, slash) : "other";
    const group = groups.get(label) ?? [];
    group.push(option);
    groups.set(label, group);
  }
  return Array.from(groups, ([label, grouped]) => ({ label, options: grouped }));
}

export interface ModelsTabOptions {
  /** Run the due-auto-sync check once, when the tab is first shown. */
  readonly autoSync?: boolean;
}

export function renderModelsTab(
  panel: HTMLElement,
  session: SettingsSession,
  options: ModelsTabOptions = {},
): void {
  const settings = session.settings;
  const rerender = (): void => {
    if (panel.isConnected) {
      renderModelsTab(panel, session);
    }
  };

  const header = h("header", { class: "panel__header" }, [
    h("h2", { class: "panel__title", text: "Models" }),
    h("p", {
      class: "panel__subtitle",
      text: "Which provider and model answer for each modality. Enable more providers in the Providers tab. Changes are saved immediately.",
    }),
  ]);

  const pickers = h(
    "div",
    { class: "stack" },
    MODEL_ROLES.map((role) => modelField(session, role, rerender)),
  );

  const syncStatus = h("p", { class: "hint", text: catalogSummary(settings) });

  const syncButton = h("button", {
    class: "button button--primary",
    text: "Sync model catalog",
    attrs: { type: "button" },
  });
  syncButton.addEventListener("click", () => {
    void runManualSync(panel, session, syncButton, syncStatus);
  });

  const autoSync = h("input", {
    attrs: { type: "checkbox", id: "auto-sync" },
  });
  autoSync.checked = settings.opencode.catalog.autoSync;
  autoSync.addEventListener("change", () => {
    void persistCatalogChange(
      session,
      { autoSync: autoSync.checked },
      () => {
        autoSync.checked = session.settings.opencode.catalog.autoSync;
      },
      "auto-sync",
    );
  });

  const interval = h("input", {
    class: "input input--number",
    attrs: {
      type: "number",
      id: "auto-sync-interval",
      min: "1",
      max: "720",
      step: "1",
      inputmode: "numeric",
    },
  });
  interval.value = String(settings.opencode.catalog.autoSyncIntervalHours);
  interval.addEventListener("change", () => {
    const hours = Number.parseInt(interval.value, 10);
    if (!Number.isFinite(hours) || hours < 1 || hours > 720) {
      interval.value = String(session.settings.opencode.catalog.autoSyncIntervalHours);
      toast("The sync interval must be between 1 and 720 hours.", "error");
      return;
    }
    void persistCatalogChange(
      session,
      { autoSyncIntervalHours: hours },
      () => {
        interval.value = String(session.settings.opencode.catalog.autoSyncIntervalHours);
      },
      "sync interval",
    );
  });

  const catalogSection = h("section", { class: "card" }, [
    h("h3", { class: "card__title", text: "opencode-go catalog" }),
    h("p", {
      class: "hint",
      text: "The bundled 23-model list is the offline fallback. A sync caches the live opencode-go catalog and takes precedence until it is cleared. Other providers sync from the Providers tab.",
    }),
    syncStatus,
    h("div", { class: "row" }, [syncButton]),
    h("div", { class: "field field--inline" }, [
      h("label", {
        class: "field__label",
        text: "Sync automatically",
        attrs: { for: "auto-sync" },
      }),
      autoSync,
    ]),
    h("div", { class: "field field--inline" }, [
      h("label", {
        class: "field__label",
        text: "Sync every (hours)",
        attrs: { for: "auto-sync-interval" },
      }),
      interval,
    ]),
  ]);

  panel.replaceChildren(header, pickers, catalogSection);

  if (options.autoSync === true) {
    void runAutoSync(panel, session);
  }
}

function fillModelSelect(
  select: HTMLSelectElement,
  catalog: readonly ModelInfo[],
  selected: string,
): void {
  for (const group of groupOptions(pickerOptions(catalog, selected))) {
    const items = group.options.map((option) =>
      h("option", { text: option.label, attrs: { value: option.value } }),
    );
    if (group.label === "") {
      select.append(...items);
    } else {
      select.append(h("optgroup", { attrs: { label: group.label } }, items));
    }
  }
  select.value = selected;
}

function modelField(session: SettingsSession, role: ModelRole, rerender: () => void): HTMLElement {
  const settings = session.settings;
  const provider = settings.models.providers[role];
  const selected = settings.models[role];
  const catalog = catalogFor(settings, provider);

  const providerSelect = h("select", {
    class: "select",
    attrs: { id: `provider-${role}`, "aria-label": `${MODEL_ROLE_LABELS[role]} provider` },
  });
  for (const option of providerOptions(settings, provider)) {
    providerSelect.append(h("option", { text: option.label, attrs: { value: option.value } }));
  }
  providerSelect.value = provider;

  const select = h("select", { class: "select", attrs: { id: `model-${role}` } });
  fillModelSelect(select, catalog, selected);

  const meta = h("p", { class: "hint", text: describeModel(catalog, selected, provider) });
  if (provider !== "opencode" && catalog.length === 0) {
    meta.textContent = `No ${PROVIDER_META[provider].label} models synced yet — sync them in the Providers tab, or enter an id.`;
  }

  providerSelect.addEventListener("change", () => {
    const next = providerSelect.value;
    if (!isProviderId(next)) {
      providerSelect.value = provider;
      return;
    }
    const model = defaultModelFor(catalogFor(session.settings, next), role, selected);
    void chooseSlot(session, role, next, model).then((saved) => {
      if (saved) {
        rerender();
      } else {
        providerSelect.value = provider;
      }
    });
  });

  select.addEventListener("change", () => {
    const previous = session.settings.models[role];
    void chooseSlot(session, role, provider, select.value).then((saved) => {
      if (saved) {
        meta.textContent = describeModel(
          catalogFor(session.settings, provider),
          select.value,
          provider,
        );
      } else {
        select.value = previous;
      }
    });
  });

  // "Other id…": a model the list does not have (a new release, a local tag not yet synced).
  const custom = h("input", {
    class: "input",
    attrs: {
      type: "text",
      id: `model-${role}-custom`,
      placeholder: "model id, e.g. provider/model-name",
      autocomplete: "off",
      spellcheck: "false",
      "aria-label": `${MODEL_ROLE_LABELS[role]} id`,
    },
  });
  const customRow = h("div", { class: "row" }, [custom]);
  customRow.hidden = true;
  const otherButton = h("button", {
    class: "button",
    text: "Other id…",
    attrs: { type: "button", "aria-controls": custom.id, "aria-expanded": "false" },
  });
  otherButton.addEventListener("click", () => {
    customRow.hidden = !customRow.hidden;
    otherButton.setAttribute("aria-expanded", customRow.hidden ? "false" : "true");
    if (!customRow.hidden) {
      custom.value = session.settings.models[role];
      custom.focus();
    }
  });
  custom.addEventListener("change", () => {
    const id = custom.value.trim();
    if (id.length === 0 || id === session.settings.models[role]) {
      return;
    }
    void chooseSlot(session, role, provider, id).then((saved) => {
      if (saved) {
        rerender();
      }
    });
  });

  return h("div", { class: "field" }, [
    h("label", {
      class: "field__label",
      text: MODEL_ROLE_LABELS[role],
      attrs: { for: select.id },
    }),
    h("div", { class: "row row--picker" }, [providerSelect, select, otherButton]),
    customRow,
    meta,
  ]);
}

/** Writes a slot's provider and model in one save; resolves `false` (and says why) on failure. */
async function chooseSlot(
  session: SettingsSession,
  role: ModelRole,
  provider: ProviderId,
  model: string,
): Promise<boolean> {
  const current = session.settings.models;
  const next: Settings = {
    ...session.settings,
    models: { ...current, [role]: model, providers: { ...current.providers, [role]: provider } },
  };
  try {
    await session.persist(next);
  } catch (error) {
    toast(
      `Could not save the ${MODEL_ROLE_LABELS[role].toLowerCase()} (${messageOf(error)}).`,
      "error",
    );
    return false;
  }
  const label = provider === "opencode" ? model : `${PROVIDER_META[provider].label} · ${model}`;
  toast(`${MODEL_ROLE_LABELS[role]} set to ${label}.`, "success");
  if (role === "chat" && provider !== current.providers.chat) {
    announceProvidersChanged();
  }
  return true;
}

/** Writes a catalog option (auto-sync flag or interval) and reverts the widget on failure. */
async function persistCatalogChange(
  session: SettingsSession,
  patch: { autoSync?: boolean; autoSyncIntervalHours?: number },
  revert: () => void,
  label: string,
): Promise<void> {
  const opencode = session.settings.opencode;
  const next: Settings = {
    ...session.settings,
    opencode: { ...opencode, catalog: { ...opencode.catalog, ...patch } },
  };
  try {
    await session.persist(next);
    toast(`Saved ${label}.`, "success");
  } catch (error) {
    revert();
    toast(`Could not save the ${label} (${messageOf(error)}).`, "error");
  }
}

async function runManualSync(
  panel: HTMLElement,
  session: SettingsSession,
  button: HTMLButtonElement,
  status: HTMLElement,
): Promise<void> {
  button.disabled = true;
  button.textContent = "Syncing…";
  status.textContent = "Contacting the model endpoint…";
  try {
    const outcome = await syncCatalog(session);
    if (outcome.status === "synced") {
      toast(`Synced ${outcome.modelCount} models from opencode-go.`, "success");
      if (panel.isConnected) {
        renderModelsTab(panel, session);
      }
      return;
    }
    status.textContent = catalogSummary(session.settings);
    toast(outcome.message, "error");
  } finally {
    button.disabled = false;
    button.textContent = "Sync model catalog";
  }
}

/** Honours `autoSync` + `autoSyncIntervalHours` when the settings page opens. */
async function runAutoSync(panel: HTMLElement, session: SettingsSession): Promise<void> {
  const outcome = await autoSyncIfDue(session);
  if (outcome === null) {
    return;
  }
  if (outcome.status === "synced") {
    toast(`Catalog refreshed automatically (${outcome.modelCount} models).`, "info");
    if (panel.isConnected) {
      renderModelsTab(panel, session);
    }
    return;
  }
  toast(`Automatic catalog sync failed: ${outcome.message}`, "error");
}
