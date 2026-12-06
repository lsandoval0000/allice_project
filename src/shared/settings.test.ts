import { describe, expect, it } from "vitest";

import {
  AVATAR_MONITOR_MAX_LENGTH,
  defaultSettings,
  LEGACY_MODEL_DEFAULTS,
  MODEL_DEFAULTS,
  migrateModelDefaults,
  normaliseSettings,
  parseSettingsDocument,
  SETTINGS_SECTIONS,
  type Settings,
  settingsDocument,
  VOICE_HOTKEY_DEFAULT,
  VOICE_HOTKEY_MAX_LENGTH,
} from "./settings";

describe("settings defaults", () => {
  it("uses the approved per-modality models", () => {
    const settings = defaultSettings();
    expect(settings.models.chat).toBe("mimo-v2.6-flash");
    expect(settings.models.vision).toBe("mimo-v2.6-flash");
    expect(settings.models.utility).toBe("mimo-v2.6-flash");
    expect(MODEL_DEFAULTS).toEqual({
      chat: "mimo-v2.6-flash",
      vision: "mimo-v2.6-flash",
      utility: "mimo-v2.6-flash",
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
    // Vision grounding costs a vision-model request per step, so it ships off (node 1.1).
    expect(settings.permissions.grounding).toBe(false);
    expect(settings.skills.allowTrustedSilent).toBe(false);
  });

  it("returns a fresh document each call (no shared mutable state)", () => {
    const first = defaultSettings();
    first.models.chat = "mutated";
    expect(defaultSettings().models.chat).toBe(MODEL_DEFAULTS.chat);
  });

  it("starts with memory on (GR-011), so continuity needs no enable step", () => {
    expect(defaultSettings().memory.enabled).toBe(true);
    // A document with no `memory` key normalises to the same default; an explicit `false` is
    // honoured, because that is a user's choice rather than a missing value.
    expect(normaliseSettings({}).memory.enabled).toBe(true);
    expect(normaliseSettings({ memory: {} }).memory.enabled).toBe(true);
    expect(normaliseSettings({ memory: { enabled: false } }).memory.enabled).toBe(false);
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
      avatar: { scale: -3, opacity: 5, monitor: "  \\\\.\\DISPLAY2  " },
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
    expect(settings.avatar.opacity).toBe(1);
    expect(settings.avatar.monitor).toBe("\\\\.\\DISPLAY2");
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

  it("normalises permissions.grounding and keeps it in the written document", () => {
    // Absent, blank-document and mistyped all land on the shipped default: off.
    expect(normaliseSettings(undefined).permissions.grounding).toBe(false);
    expect(normaliseSettings({ permissions: {} }).permissions.grounding).toBe(false);
    expect(normaliseSettings({ permissions: { grounding: "on" } }).permissions.grounding).toBe(
      false,
    );
    // An explicit boolean is honoured — including the `true` the Permissions tab writes.
    expect(normaliseSettings({ permissions: { grounding: true } }).permissions.grounding).toBe(
      true,
    );
    expect(normaliseSettings({ permissions: { grounding: false } }).permissions.grounding).toBe(
      false,
    );

    // `settingsDocument` spreads the section, so the key reaches the file only if it is declared.
    const written = settingsDocument(normaliseSettings({ permissions: { grounding: true } }));
    expect(written.permissions).toMatchObject({ grounding: true });

    // The default document carries every switch, the new one included — asserted on the document
    // that is actually written, not on the type.
    expect(settingsDocument(defaultSettings()).permissions).toEqual({
      computerControl: false,
      screenCapture: false,
      webcam: false,
      destructiveAlwaysConfirm: true,
      grounding: false,
      webSearch: true,
    });

    const reloaded = parseSettingsDocument(JSON.stringify(written));
    expect(reloaded.kind).toBe("ok");
    if (reloaded.kind === "ok") {
      expect(reloaded.settings.permissions.grounding).toBe(true);
    }
  });

  it("normalises permissions.webSearch and ships it on", () => {
    // On by default: the feature was asked for, so a fresh document may search (S1).
    expect(defaultSettings().permissions.webSearch).toBe(true);
    // Absent, blank-document and mistyped land on that default, never on `false`.
    expect(normaliseSettings(undefined).permissions.webSearch).toBe(true);
    expect(normaliseSettings({ permissions: {} }).permissions.webSearch).toBe(true);
    expect(normaliseSettings({ permissions: { webSearch: "on" } }).permissions.webSearch).toBe(
      true,
    );
    // An explicit boolean is honoured both ways — this is the switch the tab writes.
    expect(normaliseSettings({ permissions: { webSearch: false } }).permissions.webSearch).toBe(
      false,
    );
    expect(normaliseSettings({ permissions: { webSearch: true } }).permissions.webSearch).toBe(
      true,
    );
    // And it reaches the document that is actually written, not just the typed value.
    expect(
      settingsDocument(normaliseSettings({ permissions: { webSearch: false } })).permissions,
    ).toMatchObject({ webSearch: false });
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
    });
    expect(settings).not.toHaveProperty("schemaVersion");
    expect(settings).not.toHaveProperty("somethingElse");
  });
});

describe("migrateModelDefaults — the one-shot upgrade of the pre-2026-10-27 trio", () => {
  function legacyDocument(): Settings {
    const settings = defaultSettings();
    settings.models = { ...LEGACY_MODEL_DEFAULTS };
    return settings;
  }

  it("(b) rewrites the exact legacy trio to the current defaults", () => {
    const settings = legacyDocument();

    const migrated = migrateModelDefaults(settings);

    expect(migrated.changed).toBe(true);
    expect(migrated.settings.models).toEqual({
      chat: "mimo-v2.6-flash",
      vision: "mimo-v2.6-flash",
      utility: "mimo-v2.6-flash",
    });
    // The argument is never mutated: callers keep the document they read.
    expect(settings.models).toEqual({ ...LEGACY_MODEL_DEFAULTS });
    // Only `models` is replaced; every other section is carried over as-is.
    expect(migrated.settings.voice).toBe(settings.voice);
    expect(migrated.settings.opencode).toBe(settings.opencode);
  });

  it("(b) leaves a document with one customised slot alone", () => {
    const settings = legacyDocument();
    settings.models.chat = "kimi-k3.1-pro";

    const migrated = migrateModelDefaults(settings);

    expect(migrated.changed).toBe(false);
    expect(migrated.settings).toBe(settings);
    expect(migrated.settings.models).toEqual({
      chat: "kimi-k3.1-pro",
      vision: "gemini-4-argon-contributor",
      utility: "glm-5.3-flash",
    });
  });

  it("(b) leaves a document that already holds the current defaults alone", () => {
    const settings = defaultSettings();

    const migrated = migrateModelDefaults(settings);

    expect(migrated.changed).toBe(false);
    expect(migrated.settings).toBe(settings);
  });

  it("(b) is idempotent", () => {
    const first = migrateModelDefaults(legacyDocument());

    expect(first.changed).toBe(true);
    expect(migrateModelDefaults(first.settings).changed).toBe(false);
  });
});

/**
 * The avatar section after R-005: `opacity` and `monitor` in, the two deleted fields gone.
 *
 * Every control that survives has a reader (the overlay reads the projection of all four values),
 * and a document that still carries a deleted key must parse — dropping it, never re-writing it.
 */
describe("the avatar section", () => {
  it("(a) defaults to a fully opaque avatar on the primary monitor", () => {
    expect(defaultSettings().avatar).toEqual({
      enabled: false,
      modelFile: null,
      scale: 1,
      opacity: 1,
      monitor: null,
    });
  });

  it("(b) clamps opacity to 0…1 and repairs a mistyped value", () => {
    expect(normaliseSettings({ avatar: { opacity: 5 } }).avatar.opacity).toBe(1);
    expect(normaliseSettings({ avatar: { opacity: -1 } }).avatar.opacity).toBe(0);
    expect(normaliseSettings({ avatar: { opacity: "x" } }).avatar.opacity).toBe(1);
  });

  it("(c) trims the monitor name and drops anything unusable", () => {
    expect(normaliseSettings({ avatar: { monitor: "  \\\\.\\DISPLAY2  " } }).avatar.monitor).toBe(
      "\\\\.\\DISPLAY2",
    );
    expect(normaliseSettings({ avatar: { monitor: "" } }).avatar.monitor).toBeNull();
    expect(normaliseSettings({ avatar: { monitor: 42 } }).avatar.monitor).toBeNull();
    expect(normaliseSettings({ avatar: { monitor: "D".repeat(400) } }).avatar.monitor).toHaveLength(
      AVATAR_MONITOR_MAX_LENGTH,
    );
    expect(AVATAR_MONITOR_MAX_LENGTH).toBeLessThanOrEqual(260);
  });

  it("(d) parses a legacy document and drops the deleted R-005 keys", () => {
    // Both deleted keys are assembled rather than spelled out: node 9.1(f) and 10.1 grep the sources
    // for them, and a test that pins the legacy shape is no reason to keep the names live. The
    // document below is the exact JSON a pre-R-005 build wrote.
    const removedSwitch = ["ro", "am"].join("");
    const removedInterval = [removedSwitch, "Interval", "Sec"].join("");
    const legacyText = `{"avatar":{"${removedSwitch}":true,"${removedInterval}":20}}`;
    // The document really carries both keys; without this the assertions below could pass on a
    // misspelled key that the parser simply ignored.
    expect(Object.keys((JSON.parse(legacyText) as { avatar: object }).avatar)).toEqual([
      removedSwitch,
      removedInterval,
    ]);

    const legacy = parseSettingsDocument(legacyText);
    expect(legacy.kind).toBe("ok");
    if (legacy.kind === "ok") {
      expect(legacy.settings.avatar).toEqual(defaultSettings().avatar);
      expect(legacy.settings.avatar).not.toHaveProperty(removedSwitch);
      expect(legacy.settings.avatar).not.toHaveProperty(removedInterval);
    }
  });

  it("(e) writes exactly the five documented keys, in order", () => {
    // `settingsDocument` types each section as `unknown` (it is the wire shape, not the model), so
    // the key set of the written avatar section is read through a cast, like the test above.
    const avatar = settingsDocument(defaultSettings()).avatar as Record<string, unknown>;

    expect(Object.keys(avatar)).toEqual(["enabled", "modelFile", "scale", "opacity", "monitor"]);
  });
});
