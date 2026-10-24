import { describe, expect, it } from "vitest";

import { DEFAULT_CATALOG } from "../../../shared/catalog";
import { defaultSettings, type Settings } from "../../../shared/settings";
import { catalogSummary, describeModel, formatSyncedAt, pickerOptions } from "./models";

describe("pickerOptions", () => {
  it("offers the whole active catalog in catalog order", () => {
    const options = pickerOptions(DEFAULT_CATALOG, "glm-5.3-flash");
    expect(options.map((option) => option.value)).toEqual(DEFAULT_CATALOG.map((model) => model.id));
    expect(options).toHaveLength(23);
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
    expect(pickerOptions(DEFAULT_CATALOG, "")).toHaveLength(23);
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
    expect(catalogSummary(defaultSettings())).toBe("Bundled default · 23 models · never synced");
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

  it("warns about a model outside the active catalog", () => {
    expect(describeModel(DEFAULT_CATALOG, "retired-model")).toContain("Not in the active catalog");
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
