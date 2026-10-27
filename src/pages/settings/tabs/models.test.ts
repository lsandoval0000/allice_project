// @vitest-environment happy-dom
import { describe, expect, it } from "vitest";

import { DEFAULT_CATALOG } from "../../../shared/catalog";
import { defaultSettings, type Settings } from "../../../shared/settings";
import type { SettingsSession } from "../session";
import {
  catalogSummary,
  describeModel,
  formatSyncedAt,
  pickerOptions,
  renderModelsTab,
} from "./models";

describe("pickerOptions", () => {
  it("offers the whole active catalog in catalog order", () => {
    const options = pickerOptions(DEFAULT_CATALOG, "glm-5.3-flash");
    expect(options.map((option) => option.value)).toEqual(DEFAULT_CATALOG.map((model) => model.id));
    expect(options).toHaveLength(24);
    expect(options.every((option) => option.label.length > 0)).toBe(true);
  });

  it("marks vision-capable models", () => {
    const options = pickerOptions(DEFAULT_CATALOG, "glm-5.3-flash");
    expect(options.find((option) => option.value === "gemini-4-argon-contributor")?.label).toBe(
      "gemini-4-argon-contributor · vision",
    );
    expect(options.find((option) => option.value === "glm-5.3-flash")?.label).toBe("glm-5.3-flash");
  });

  it("keeps a selection that the catalog no longer contains", () => {
    const options = pickerOptions(DEFAULT_CATALOG, "retired-model");
    const stale = options.find((option) => option.value === "retired-model");
    expect(stale?.label).toContain("not in the active catalog");
    expect(options.filter((option) => option.value === "retired-model")).toHaveLength(1);
  });

  it("does not duplicate a selection that is present", () => {
    const options = pickerOptions(DEFAULT_CATALOG, "grok-4.7");
    expect(options.filter((option) => option.value === "grok-4.7")).toHaveLength(1);
  });

  it("tolerates an empty selection", () => {
    expect(pickerOptions(DEFAULT_CATALOG, "")).toHaveLength(24);
  });
});

describe("catalogSummary", () => {
  function withSync(settings: Settings): Settings {
    settings.opencode.catalog = {
      models: [
        { id: "glm-5.3", modality: "text", endpointStyle: "openai-completions" },
        { id: "grok-4.7", modality: "vision", endpointStyle: "openai-completions" },
      ],
      syncedAt: "2026-10-24T12:00:00.000Z",
      autoSync: false,
      autoSyncIntervalHours: 24,
    };
    return settings;
  }

  it("describes the bundled fallback", () => {
    expect(catalogSummary(defaultSettings())).toBe("Bundled default · 24 models · never synced");
  });

  it("describes a synced catalog with its size and time", () => {
    const summary = catalogSummary(withSync(defaultSettings()));
    expect(summary).toBe("Synced catalog · 2 models · last sync 2026-10-24 12:00 UTC");
  });
});

describe("describeModel", () => {
  it("reports the route and modality of a known model", () => {
    expect(describeModel(DEFAULT_CATALOG, "claude-haiku-5-5")).toBe("anthropic-messages · vision");
    expect(describeModel(DEFAULT_CATALOG, "glm-5.3")).toBe("openai-completions · text");
  });

  it("(e) says a seed-known model still resolves when the synced catalog lacks it", () => {
    // A stale cache shadows the seed in the picker (catalog.ts owns that precedence), but the
    // resolver still finds the id in the bundled list — the caption must not claim a failure.
    const synced = [
      { id: "glm-5.3", modality: "text", endpointStyle: "openai-completions" },
    ] as const;

    expect(describeModel(synced, "mimo-v2.6-flash")).toBe(
      "openai-completions · text · in the bundled seed, not in the synced catalog (requests still resolve; sync to list it here)",
    );
  });

  it("warns about a model outside the active catalog and the bundled seed", () => {
    expect(describeModel(DEFAULT_CATALOG, "retired-model")).toBe(
      "Not in the active catalog or the bundled seed — requests will fail until it is synced back.",
    );
  });
});

describe("the clear synced catalog control", () => {
  function sessionFor(settings: Settings): { session: SettingsSession; writes: Settings[] } {
    let current = settings;
    const writes: Settings[] = [];
    const session: SettingsSession = {
      get settings() {
        return current;
      },
      path: "C:\\Users\\Luis\\AppData\\Roaming\\Allice\\settings.json",
      origin: "existing",
      writable: true,
      quarantinedFile: null,
      problem: null,
      async persist(next) {
        writes.push(next);
        current = next;
      },
    };
    return { session, writes };
  }

  function syncedSettings(): Settings {
    const settings = defaultSettings();
    settings.opencode.catalog = {
      models: [
        { id: "glm-5.3", modality: "text", endpointStyle: "openai-completions" },
        { id: "mimo-v2.6-flash", modality: "text", endpointStyle: "openai-completions" },
      ],
      syncedAt: "2026-10-24T12:00:00.000Z",
      autoSync: true,
      autoSyncIntervalHours: 6,
    };
    return settings;
  }

  function mount(settings: Settings): {
    panel: HTMLElement;
    session: SettingsSession;
    writes: Settings[];
  } {
    const { session, writes } = sessionFor(settings);
    const panel = document.createElement("div");
    document.body.append(panel);
    renderModelsTab(panel, session);
    return { panel, session, writes };
  }

  async function until(predicate: () => boolean, label: string): Promise<void> {
    const deadline = Date.now() + 2000;
    while (!predicate()) {
      if (Date.now() > deadline) {
        throw new Error(`timed out waiting for ${label}`);
      }
      await new Promise((resolve) => setTimeout(resolve, 1));
    }
  }

  it("(c) writes an empty cache, keeps the auto-sync preferences, and re-renders", async () => {
    const { panel, writes } = mount(syncedSettings());
    const button = panel.querySelector<HTMLButtonElement>("#clear-catalog");
    expect(button?.disabled).toBe(false);

    button?.click();
    await until(() => writes.length === 1, "the clear write");

    expect(writes[0]?.opencode.catalog).toEqual({
      models: [],
      syncedAt: null,
      autoSync: true,
      autoSyncIntervalHours: 6,
    });
    // The model selections are not part of the clear.
    expect(writes[0]?.models).toEqual(defaultSettings().models);

    await until(
      () => panel.textContent?.includes("Bundled default · 24 models · never synced") === true,
      "the bundled-default status",
    );
    expect(panel.querySelector<HTMLButtonElement>("#clear-catalog")?.disabled).toBe(true);
    for (const role of ["chat", "vision", "utility"]) {
      const values = Array.from(
        panel.querySelectorAll<HTMLOptionElement>(`#model-${role} option`),
      ).map((option) => option.value);
      expect(values.filter((value) => value === "mimo-v2.6-flash")).toHaveLength(1);
    }
  });

  it("(c) is disabled while the bundled seed is the active catalog", () => {
    const { panel } = mount(defaultSettings());
    const button = panel.querySelector<HTMLButtonElement>("#clear-catalog");
    expect(button).not.toBeNull();
    expect(button?.disabled).toBe(true);
  });
});

describe("formatSyncedAt", () => {
  it("formats deterministically in UTC", () => {
    expect(formatSyncedAt("2026-10-24T12:34:56.000Z")).toBe("2026-10-24 12:34 UTC");
  });

  it("labels the missing and broken cases", () => {
    expect(formatSyncedAt(null)).toBe("never");
    expect(formatSyncedAt("not a date")).toBe("unknown");
  });
});
