/**
 * Models tab: the three per-modality pickers plus the catalog sync controls.
 *
 * Every control writes immediately — there is no Save button — and a failed write rolls the
 * widget back to the persisted value, so what the UI shows is always what is on disk.
 */

import { activeCatalog, hasSyncedCatalog, type ModelInfo } from "../../../shared/catalog";
import type { Settings } from "../../../shared/settings";
import { h, messageOf, toast } from "../dom";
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

/** `endpoint-style · modality` for the selected id, or an explicit warning when unknown. */
export function describeModel(catalog: readonly ModelInfo[], id: string): string {
  const model = catalog.find((entry) => entry.id === id);
  return model === undefined
    ? "Not in the active catalog — requests will fail until it is synced back."
    : `${model.endpointStyle} · ${model.modality}`;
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
  const catalog = activeCatalog(settings);

  const header = h("header", { class: "panel__header" }, [
    h("h2", { class: "panel__title", text: "Models" }),
    h("p", {
      class: "panel__subtitle",
      text: "Which opencode-go model answers for each modality. Changes are saved immediately.",
    }),
  ]);

  const pickers = h(
    "div",
    { class: "stack" },
    MODEL_ROLES.map((role) => modelField(session, role, catalog)),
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
    h("h3", { class: "card__title", text: "Catalog" }),
    h("p", {
      class: "hint",
      text: "The bundled 23-model list is the offline fallback. A sync caches the live opencode-go catalog and takes precedence until it is cleared.",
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

function modelField(
  session: SettingsSession,
  role: ModelRole,
  catalog: readonly ModelInfo[],
): HTMLElement {
  const selected = session.settings.models[role];
  const select = h("select", { class: "select", attrs: { id: `model-${role}` } });
  for (const option of pickerOptions(catalog, selected)) {
    select.append(h("option", { text: option.label, attrs: { value: option.value } }));
  }
  select.value = selected;

  const meta = h("p", { class: "hint", text: describeModel(catalog, selected) });

  select.addEventListener("change", () => {
    void chooseModel(session, role, select, meta);
  });

  return h("div", { class: "field" }, [
    h("label", {
      class: "field__label",
      text: MODEL_ROLE_LABELS[role],
      attrs: { for: select.id },
    }),
    select,
    meta,
  ]);
}

async function chooseModel(
  session: SettingsSession,
  role: ModelRole,
  select: HTMLSelectElement,
  meta: HTMLElement,
): Promise<void> {
  const previous = session.settings.models[role];
  const next: Settings = {
    ...session.settings,
    models: { ...session.settings.models, [role]: select.value },
  };
  try {
    await session.persist(next);
    meta.textContent = describeModel(activeCatalog(session.settings), select.value);
    toast(`${MODEL_ROLE_LABELS[role]} set to ${select.value}.`, "success");
  } catch (error) {
    select.value = previous;
    toast(
      `Could not save the ${MODEL_ROLE_LABELS[role].toLowerCase()} (${messageOf(error)}).`,
      "error",
    );
  }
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
