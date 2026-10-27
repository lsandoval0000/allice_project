import { describe, expect, it } from "vitest";

import { DEFAULT_PROVIDER, EXTRA_PROVIDER_IDS, PROVIDER_IDS, PROVIDER_META } from "./providers";
import { defaultSettings, normaliseSettings, settingsDocument } from "./settings";

describe("provider registry", () => {
  it("mirrors the Python registry order and keeps opencode-go as the default", () => {
    // Same tuple as PROVIDER_IDS in core/allice_core/llm/providers.py.
    expect([...PROVIDER_IDS]).toEqual([
      "opencode",
      "openrouter",
      "openai",
      "anthropic",
      "gemini",
      "ollama",
      "lmstudio",
    ]);
    expect(DEFAULT_PROVIDER).toBe("opencode");
    expect(EXTRA_PROVIDER_IDS).not.toContain("opencode");
  });

  it("marks only the local providers as keyless", () => {
    const keyless = PROVIDER_IDS.filter((id) => !PROVIDER_META[id].needsKey);
    expect(keyless).toEqual(["ollama", "lmstudio"]);
    expect(keyless.every((id) => PROVIDER_META[id].kind === "local")).toBe(true);
  });
});

describe("provider settings", () => {
  it("reads a document written before providers existed as all opencode-go", () => {
    const settings = normaliseSettings({ models: { chat: "glm-5.3" } });

    expect(settings.models.providers).toEqual({
      chat: "opencode",
      vision: "opencode",
      utility: "opencode",
    });
    expect(settings.providers.openrouter).toEqual({
      enabled: false,
      catalog: { models: [], syncedAt: null, autoSync: false, autoSyncIntervalHours: 24 },
    });
  });

  it("repairs unknown providers and mistyped sections instead of failing", () => {
    const settings = normaliseSettings({
      models: { chat: "qwen3:4b", providers: { chat: "ollama", vision: "mistral", utility: 3 } },
      providers: { ollama: { enabled: "yes", baseUrl: "  http://10.0.0.2:11434 " }, openai: 7 },
    });

    expect(settings.models.chat).toBe("qwen3:4b");
    expect(settings.models.providers).toEqual({
      chat: "ollama",
      vision: "opencode",
      utility: "opencode",
    });
    expect(settings.providers.ollama.enabled).toBe(false);
    expect(settings.providers.ollama.baseUrl).toBe("http://10.0.0.2:11434");
    expect(settings.providers.openai.enabled).toBe(false);
  });

  it("round-trips through the persisted document", () => {
    const settings = defaultSettings();
    settings.models.providers.chat = "openrouter";
    settings.models.chat = "anthropic/claude-haiku-5-5";
    settings.providers.openrouter = {
      enabled: true,
      baseUrl: "https://openrouter.example.test/api/v1",
      catalog: {
        models: [
          {
            id: "anthropic/claude-haiku-5-5",
            modality: "vision",
            endpointStyle: "openai-completions",
          },
        ],
        syncedAt: "2026-10-27T18:00:00.000Z",
        autoSync: false,
        autoSyncIntervalHours: 24,
      },
    };

    const document = JSON.parse(JSON.stringify(settingsDocument(settings)));

    expect(normaliseSettings(document)).toEqual(settings);
    expect(document.providers.openai).not.toHaveProperty("baseUrl");
  });
});
