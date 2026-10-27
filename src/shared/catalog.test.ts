import { describe, expect, it } from "vitest";

import {
  activeCatalog,
  bundledModelById,
  DEFAULT_CATALOG,
  hasSyncedCatalog,
  MODELS_ENDPOINT,
} from "./catalog";
import { defaultSettings, MODEL_DEFAULTS, type Settings } from "./settings";

const APPROVED_IDS = [
  "gpt-6-luna",
  "claude-haiku-5-5",
  "gemini-4-argon-contributor",
  "kimi-k3.1-pro",
  "glm-5.3",
  "glm-5.3-flash",
  "qwen3.8-max",
  "qwen3.8-flash",
  "minimax-m3.1-flash",
  "deepseek-v4-pro",
  "deepseek-v4.1-flash",
  "grok-4.7",
  "mimo-v2.6-pro",
  "mimo-v2.6-flash",
  "mimo-v2.5",
  "mimo-v2.5-pro",
  "step-5-preview",
  "kimi-k2.7-code",
  "longcat-2.0",
  "muse-spark-1.3-contributor",
  "hy4-preview",
  "beam-free",
  "qwen3.7-plus",
  "minimax-m3",
];

function withSynced(models: Partial<Settings["opencode"]["catalog"]>): Settings {
  const settings = defaultSettings();
  settings.opencode.catalog = { ...settings.opencode.catalog, ...models };
  return settings;
}

describe("bundled default catalog", () => {
  it("holds exactly the 24 approved models", () => {
    expect(DEFAULT_CATALOG).toHaveLength(24);
    expect(DEFAULT_CATALOG.map((model) => model.id)).toEqual(APPROVED_IDS);
    // The seeded default sits right after its own family, at the same index in both mirrors.
    expect(DEFAULT_CATALOG[13]).toEqual({
      id: "mimo-v2.6-flash",
      modality: "text",
      endpointStyle: "openai-completions",
    });
  });

  it("has no duplicate ids", () => {
    const ids = DEFAULT_CATALOG.map((model) => model.id);
    expect(new Set(ids).size).toBe(ids.length);
  });

  it("keeps every id bare (no vendor prefix, no path)", () => {
    for (const model of DEFAULT_CATALOG) {
      expect(model.id).not.toContain("opencode-go/");
      expect(model.id).not.toContain("/");
      expect(model.id).not.toContain(" ");
      expect(model.id).toBe(model.id.trim());
    }
  });

  it("carries endpoint-style and modality metadata on every entry", () => {
    for (const model of DEFAULT_CATALOG) {
      expect(["openai-completions", "anthropic-messages", "google"]).toContain(model.endpointStyle);
      expect(["text", "vision"]).toContain(model.modality);
    }
    // The route hints the plan requires: Anthropic- and Google-style models are not all
    // OpenAI-compatible.
    expect(bundledModelById("claude-haiku-5-5")?.endpointStyle).toBe("anthropic-messages");
    expect(bundledModelById("gemini-4-argon-contributor")?.endpointStyle).toBe("google");
    expect(bundledModelById("glm-5.3")?.endpointStyle).toBe("openai-completions");
  });

  it("is the offline fallback and cannot be mutated", () => {
    expect(Object.isFrozen(DEFAULT_CATALOG)).toBe(true);
    expect(MODELS_ENDPOINT).toBe("https://opencode.ai/inference/go/v1/models");
  });

  it("contains every model the settings defaults point at", () => {
    // All three slots name `mimo-v2.6-flash` since 2026-10-27. Seeding the id is what makes the
    // default resolvable with an empty synced cache — the resolver's second step is the seed.
    for (const id of Object.values(MODEL_DEFAULTS)) {
      expect(bundledModelById(id)).toBeDefined();
    }
    expect(new Set(Object.values(MODEL_DEFAULTS))).toEqual(new Set(["mimo-v2.6-flash"]));
  });

  it("still tags the curated vision models as vision", () => {
    // `modality` is advisory and gates no routing: the resolver switches on `endpointStyle` only,
    // and `pickerOptions` lists the whole catalog for every slot. So the vision slot naming a
    // `text`-tagged model is not a regression — tagging mimo `vision` would instead assert an
    // image capability nothing in the repo verifies.
    const visionIds = ["gpt-6-luna", "claude-haiku-5-5", "gemini-4-argon-contributor", "grok-4.7"];
    for (const id of visionIds) {
      expect(bundledModelById(id)?.modality).toBe("vision");
    }
  });
});

describe("activeCatalog", () => {
  it("returns the bundled default when nothing is synced", () => {
    const settings = defaultSettings();
    expect(activeCatalog(settings)).toBe(DEFAULT_CATALOG);
    expect(hasSyncedCatalog(settings)).toBe(false);
  });

  it("returns the synced list when the cache is non-empty", () => {
    const synced = [{ id: "synced-only", modality: "text", endpointStyle: "google" }] as const;
    const settings = withSynced({ models: synced.map((model) => ({ ...model })) });
    expect(activeCatalog(settings).map((model) => model.id)).toEqual(["synced-only"]);
    expect(hasSyncedCatalog(settings)).toBe(true);
  });

  it("ignores an empty synced list and keeps the fallback", () => {
    const settings = withSynced({ models: [], syncedAt: "2026-10-24T10:00:00.000Z" });
    expect(activeCatalog(settings)).toBe(DEFAULT_CATALOG);
  });

  it("never lets a synced list shadow the bundled constant", () => {
    const settings = withSynced({
      models: [{ id: "one", modality: "text", endpointStyle: "openai-completions" }],
    });
    activeCatalog(settings);
    expect(DEFAULT_CATALOG).toHaveLength(24);
    expect(bundledModelById("one")).toBeUndefined();
  });
});
