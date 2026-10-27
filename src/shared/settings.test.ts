import { describe, expect, it } from "vitest";

import {
  defaultSettings,
  MODEL_DEFAULTS,
  normaliseSettings,
  parseSettingsDocument,
  SETTINGS_SECTIONS,
  settingsDocument,
  VOICE_HOTKEY_DEFAULT,
  VOICE_HOTKEY_MAX_LENGTH,
} from "./settings";

describe("settings defaults", () => {
  it("uses the approved per-modality models", () => {
    const settings = defaultSettings();
    expect(settings.models.chat).toBe("glm-5.3-flash");
    expect(settings.models.vision).toBe("gemini-4-argon-contributor");
    expect(settings.models.utility).toBe("glm-5.3-flash");
    expect(MODEL_DEFAULTS).toMatchObject({
      chat: "glm-5.3-flash",
      vision: "gemini-4-argon-contributor",
    });
  });

  it("starts with no synced catalog and auto-sync off", () => {
    const { catalog } = defaultSettings().opencode;
    expect(catalog.models).toEqual([]);
    expect(catalog.syncedAt).toBeNull();
    expect(catalog.autoSync).toBe(false);
    expect(catalog.autoSyncIntervalHours).toBeGreaterThan(0);
  });

  it("is conservative for permissions and destructive actions", () => {
    const settings = defaultSettings();
    expect(settings.permissions.computerControl).toBe(false);
    expect(settings.permissions.screenCapture).toBe(false);
    expect(settings.permissions.webcam).toBe(false);
    expect(settings.permissions.destructiveAlwaysConfirm).toBe(true);
    expect(settings.skills.allowTrustedSilent).toBe(false);
  });

  it("returns a fresh document each call (no shared mutable state)", () => {
    const first = defaultSettings();
    first.models.chat = "mutated";
    expect(defaultSettings().models.chat).toBe(MODEL_DEFAULTS.chat);
  });

  it("starts with voice off and the documented trigger defaults", () => {
    const { voice } = defaultSettings();
    expect(voice.enabled).toBe(false);
    expect(voice.pushToTalk).toBe(false);
    expect(voice.stt).toBe("auto");
    expect(voice.tts).toBe("auto");
    expect(voice.inputDevice).toBeNull();
    expect(voice.outputDevice).toBeNull();
    expect(voice.hotkey).toBe(VOICE_HOTKEY_DEFAULT);
  });

  it("persists exactly the plan-mandated top-level sections", () => {
    expect([...SETTINGS_SECTIONS]).toEqual([
      "models",
      "voice",
      "avatar",
      "memory",
      "skills",
      "permissions",
      "opencode",
      // GR-007: every provider other than opencode-go.
      "providers",
    ]);
    expect(Object.keys(settingsDocument(defaultSettings()))).toEqual([...SETTINGS_SECTIONS]);
  });
});

describe("settings persistence round-trip", () => {
  it("reloads a default document identically", () => {
    const written = JSON.stringify(settingsDocument(defaultSettings()));
    const reloaded = parseSettingsDocument(written);
    expect(reloaded.kind).toBe("ok");
    if (reloaded.kind === "ok") {
      expect(reloaded.settings).toEqual(defaultSettings());
    }
  });

  it("keeps the key paths later sub-plans depend on", () => {
    const written = JSON.parse(JSON.stringify(settingsDocument(defaultSettings()))) as {
      models: { chat: string; vision: string; utility: string };
      opencode: { baseUrl?: string; catalog: { models: unknown[] } };
    };
    expect(written.models.chat).toBe(MODEL_DEFAULTS.chat);
    expect(written.models.vision).toBe(MODEL_DEFAULTS.vision);
    expect(written.models.utility).toBe(MODEL_DEFAULTS.utility);
    expect(written.opencode.catalog.models).toEqual([]);
    expect("baseUrl" in written.opencode).toBe(false);
  });

  it("round-trips a synced catalog with its metadata", () => {
    const settings = defaultSettings();
    settings.opencode.baseUrl = "https://example.invalid/v1";
    settings.opencode.catalog = {
      models: [{ id: "glm-5.3", modality: "vision", endpointStyle: "anthropic-messages" }],
      syncedAt: "2026-10-24T10:11:12.000Z",
      autoSync: true,
      autoSyncIntervalHours: 6,
    };

    const reloaded = parseSettingsDocument(JSON.stringify(settingsDocument(settings)));
    expect(reloaded.kind).toBe("ok");
    if (reloaded.kind === "ok") {
      expect(reloaded.settings).toEqual(settings);
    }
  });

  it("refuses to treat non-object documents as settings", () => {
    for (const text of ["[]", "null", "42", '"settings"', "{oops", ""]) {
      expect(parseSettingsDocument(text).kind).toBe("corrupt");
    }
  });
});

describe("defensive loading", () => {
  it("fills every missing field with its default", () => {
    for (const raw of [{}, null, undefined, [], "text", 7]) {
      expect(normaliseSettings(raw)).toEqual(defaultSettings());
    }
  });

  it("keeps valid values and repairs mistyped ones", () => {
    const settings = normaliseSettings({
      models: { chat: "kimi-k3.1-pro", vision: 42, utility: null },
      voice: {
        enabled: "yes",
        hotkey: "   ",
        outputDevice: "Windows WASAPI::Speakers",
      },
      avatar: { scale: -3, roamIntervalSec: 1 },
      memory: { enabled: true },
      permissions: { destructiveAlwaysConfirm: false, webcam: "on" },
      opencode: {
        baseUrl: "  https://proxy.invalid/v1  ",
        catalog: { models: "nope", syncedAt: "never", autoSync: "on", autoSyncIntervalHours: 0 },
      },
    });

    expect(settings.models.chat).toBe("kimi-k3.1-pro");
    expect(settings.models.vision).toBe(MODEL_DEFAULTS.vision);
    expect(settings.models.utility).toBe(MODEL_DEFAULTS.utility);
    expect(settings.voice.enabled).toBe(false);
    expect(settings.voice.hotkey).toBe(VOICE_HOTKEY_DEFAULT);
    expect(settings.voice.outputDevice).toBe("Windows WASAPI::Speakers");
    expect(settings.voice.inputDevice).toBeNull();
    expect(settings.avatar.scale).toBe(0.1);
    expect(settings.avatar.roamIntervalSec).toBe(5);
    expect(settings.memory.enabled).toBe(true);
    // A hand-edited file may not weaken the confirm-first guarantee by accident — but an
    // explicit boolean is honoured.
    expect(settings.permissions.destructiveAlwaysConfirm).toBe(false);
    expect(settings.permissions.webcam).toBe(false);
    expect(settings.opencode.baseUrl).toBe("https://proxy.invalid/v1");
    expect(settings.opencode.catalog.models).toEqual([]);
    expect(settings.opencode.catalog.syncedAt).toBeNull();
    expect(settings.opencode.catalog.autoSync).toBe(false);
    expect(settings.opencode.catalog.autoSyncIntervalHours).toBe(1);
  });

  it("keeps destructiveAlwaysConfirm on when the file is unreadable", () => {
    expect(normaliseSettings({ permissions: { destructiveAlwaysConfirm: "nope" } })).toMatchObject({
      permissions: { destructiveAlwaysConfirm: true },
    });
  });

  it("normalises the push-to-talk binding like the backend does", () => {
    // Default, blank, mistyped and over-long values all land on a usable binding.
    expect(normaliseSettings({ voice: { hotkey: "Alt+F9" } }).voice.hotkey).toBe("Alt+F9");
    expect(normaliseSettings({ voice: { hotkey: "  Ctrl+K  " } }).voice.hotkey).toBe("Ctrl+K");
    expect(normaliseSettings({ voice: { hotkey: "" } }).voice.hotkey).toBe(VOICE_HOTKEY_DEFAULT);
    expect(normaliseSettings({ voice: { hotkey: 42 } }).voice.hotkey).toBe(VOICE_HOTKEY_DEFAULT);
    expect(
      normaliseSettings({ voice: { hotkey: "Ctrl+".padEnd(VOICE_HOTKEY_MAX_LENGTH + 7, "A") } })
        .voice.hotkey,
    ).toHaveLength(VOICE_HOTKEY_MAX_LENGTH);
  });

  it("drops unusable synced models and de-duplicates the rest", () => {
    const settings = normaliseSettings({
      opencode: {
        catalog: {
          models: [
            { id: "glm-5.3", modality: "text", endpointStyle: "openai-completions" },
            { id: "glm-5.3", modality: "vision", endpointStyle: "google" },
            { id: "", modality: "text", endpointStyle: "google" },
            { modality: "vision" },
            { id: "mystery", modality: "audio", endpointStyle: "carrier-pigeon" },
            "not-an-object",
          ],
          syncedAt: "2026-10-24T10:00:00.000Z",
        },
      },
    });

    expect(settings.opencode.catalog.models).toEqual([
      { id: "glm-5.3", modality: "text", endpointStyle: "openai-completions" },
      { id: "mystery", modality: "text", endpointStyle: "openai-completions" },
    ]);
  });

  it("ignores unknown keys instead of failing", () => {
    const settings = normaliseSettings({
      schemaVersion: 3,
      somethingElse: { nested: true },
      models: { chat: "glm-5.3", unknown: 1 },
    });
    expect(settings.models).toEqual({
      chat: "glm-5.3",
      vision: MODEL_DEFAULTS.vision,
      utility: MODEL_DEFAULTS.utility,
      providers: { chat: "opencode", vision: "opencode", utility: "opencode" },
    });
    expect(settings).not.toHaveProperty("schemaVersion");
    expect(settings).not.toHaveProperty("somethingElse");
  });
});
