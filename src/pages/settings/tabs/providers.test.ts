import { describe, expect, it } from "vitest";

import { defaultSettings } from "../../../shared/settings";
import type { ProviderStatus } from "../providersApi";
import {
  modelListSummary,
  normaliseBaseUrl,
  providerStateView,
  savedBaseUrl,
  withBaseUrl,
} from "./providers";

function status(overrides: Partial<ProviderStatus> = {}): ProviderStatus {
  return {
    id: "openai",
    label: "OpenAI",
    kind: "cloud",
    enabled: true,
    needsKey: true,
    configured: false,
    keySource: null,
    baseUrl: "https://api.openai.com/v1",
    ...overrides,
  };
}

describe("providerStateView", () => {
  it("says where a key comes from, never what it is", () => {
    expect(providerStateView(status({ configured: true, keySource: "env" }))).toEqual({
      kind: "ok",
      text: "Key in environment",
    });
    expect(providerStateView(status({ configured: true, keySource: "keychain" })).text).toBe(
      "Key in keychain",
    );
    expect(providerStateView(status())).toEqual({ kind: "missing", text: "No key" });
  });

  it("describes a local server by reachability, not by key", () => {
    const local = status({ id: "ollama", kind: "local", needsKey: false, configured: true });
    expect(providerStateView(local).kind).toBe("neutral");
    expect(providerStateView(local, false)).toEqual({
      kind: "missing",
      text: "Server not reachable",
    });
    expect(providerStateView(local, true).kind).toBe("ok");
  });

  it("does not guess when the core cannot answer", () => {
    expect(providerStateView(null).kind).toBe("unknown");
  });
});

describe("base URL", () => {
  it("accepts http(s), clears on empty, rejects anything else", () => {
    expect(normaliseBaseUrl("  http://192.168.1.20:11434 ")).toBe("http://192.168.1.20:11434");
    expect(normaliseBaseUrl("")).toBe("");
    expect(normaliseBaseUrl("file:///etc/passwd")).toBeNull();
    expect(normaliseBaseUrl("localhost:1234")).toBeNull();
  });

  it("writes the override to opencode's section or the provider's, and removes it on empty", () => {
    const settings = defaultSettings();
    const withOllama = withBaseUrl(settings, "ollama", "http://10.0.0.2:11434");
    expect(withOllama.providers.ollama.baseUrl).toBe("http://10.0.0.2:11434");
    expect(savedBaseUrl(withOllama, "ollama")).toBe("http://10.0.0.2:11434");
    expect("baseUrl" in withBaseUrl(withOllama, "ollama", "").providers.ollama).toBe(false);

    const withOpencode = withBaseUrl(settings, "opencode", "https://proxy.example/v1");
    expect(withOpencode.opencode.baseUrl).toBe("https://proxy.example/v1");
    expect(savedBaseUrl(withBaseUrl(withOpencode, "opencode", ""), "opencode")).toBe("");
    // The input is never mutated.
    expect(settings.providers.ollama.baseUrl).toBeUndefined();
  });
});

describe("modelListSummary", () => {
  it("labels never-synced lists per provider", () => {
    expect(modelListSummary(defaultSettings(), "opencode")).toContain("Bundled");
    expect(modelListSummary(defaultSettings(), "gemini")).toBe("No models synced yet");
  });

  it("counts a synced list", () => {
    const settings = defaultSettings();
    settings.providers.gemini.catalog = {
      ...settings.providers.gemini.catalog,
      models: [{ id: "gemini-3-pro", modality: "vision", endpointStyle: "google" }],
      syncedAt: "2026-10-27T10:00:00.000Z",
    };
    expect(modelListSummary(settings, "gemini")).toBe("1 model · last sync 2026-10-27 10:00 UTC");
  });
});
