import { describe, expect, it } from "vitest";

import { DEFAULT_CATALOG } from "../../../shared/catalog";
import { defaultSettings, type Settings } from "../../../shared/settings";
import {
  catalogFor,
  catalogSummary,
  defaultModelFor,
  describeModel,
  formatSyncedAt,
  GROUP_THRESHOLD,
  groupOptions,
  pickerOptions,
  providerOptions,
} from "./models";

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

describe("provider-aware pickers", () => {
  const synced = [
    { id: "llama3.2:3b", modality: "text", endpointStyle: "openai-completions" },
    { id: "llava:7b", modality: "vision", endpointStyle: "openai-completions" },
  ] as const;

  function withOllama(enabled: boolean): Settings {
    const settings = defaultSettings();
    settings.providers.ollama = {
      enabled,
      catalog: {
        ...settings.providers.ollama.catalog,
        models: [...synced],
        syncedAt: "2026-10-27T10:00:00Z",
      },
    };
    return settings;
  }

  it("reads opencode's active catalog and every other provider's synced list", () => {
    const settings = withOllama(true);
    expect(catalogFor(settings, "opencode")).toBe(DEFAULT_CATALOG);
    expect(catalogFor(settings, "ollama").map((model) => model.id)).toEqual([
      "llama3.2:3b",
      "llava:7b",
    ]);
    expect(catalogFor(settings, "openai")).toEqual([]);
  });

  it("offers opencode plus the enabled providers", () => {
    expect(providerOptions(withOllama(true), "opencode").map((option) => option.value)).toEqual([
      "opencode",
      "ollama",
    ]);
    expect(providerOptions(defaultSettings(), "opencode").map((option) => option.value)).toEqual([
      "opencode",
    ]);
  });

  it("keeps a disabled provider visible while a slot still uses it", () => {
    const options = providerOptions(withOllama(false), "ollama");
    expect(options.map((option) => option.value)).toEqual(["opencode", "ollama"]);
    expect(options[1]?.label).toBe("Ollama (disabled)");
  });

  it("chooses a sensible model when the provider changes", () => {
    expect(defaultModelFor(synced, "chat", "glm-5.3")).toBe("llama3.2:3b");
    expect(defaultModelFor(synced, "vision", "glm-5.3")).toBe("llava:7b");
    expect(defaultModelFor(synced, "chat", "llava:7b")).toBe("llava:7b");
    expect(defaultModelFor([], "chat", "glm-5.3")).toBe("glm-5.3");
  });

  it("lets any provider but opencode take an id as typed", () => {
    expect(describeModel([], "gpt-9", "openai")).toContain("sent to the provider as typed");
    expect(describeModel([], "gpt-9")).toContain("Not in the active catalog");
  });

  it("groups long lists by vendor prefix and leaves short ones flat", () => {
    const short = pickerOptions(DEFAULT_CATALOG, "");
    expect(groupOptions(short)).toEqual([{ label: "", options: short }]);

    const ids = Array.from({ length: GROUP_THRESHOLD + 1 }, (_, index) =>
      index % 2 === 0 ? `anthropic/model-${index}` : `openai/model-${index}`,
    );
    const long = pickerOptions(
      ids.map((id) => ({
        id,
        modality: "text" as const,
        endpointStyle: "openai-completions" as const,
      })),
      "bare-id",
    );
    const groups = groupOptions(long);
    expect(groups.map((group) => group.label)).toEqual(["anthropic", "openai", "other"]);
    expect(groups.reduce((total, group) => total + group.options.length, 0)).toBe(long.length);
  });

  it("leaves a long list of bare ids flat", () => {
    const bare = pickerOptions(
      Array.from({ length: GROUP_THRESHOLD + 5 }, (_, index) => ({
        id: `gemini-model-${index}`,
        modality: "text" as const,
        endpointStyle: "google" as const,
      })),
      "",
    );
    expect(groupOptions(bare)).toEqual([{ label: "", options: bare }]);
  });
});
