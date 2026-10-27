// @vitest-environment happy-dom
/**
 * DOM proof for the Settings window: real shell + Models tab rendering, with the Tauri IPC
 * boundary stubbed. The Rust side (store plugin, HTTP plugin) is covered by the unit tests in
 * `catalogSync.test.ts` and by the runtime evidence in the worklog.
 */

import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it } from "vitest";

import { DEFAULT_CATALOG } from "../../shared/catalog";
import { defaultSettings, type Settings, settingsDocument } from "../../shared/settings";
import { KEY_STATUS_ID } from "./keyStatus";
import { openSettingsSession } from "./session";
import { renderSettingsShell, TABS } from "./shell";

interface Invocation {
  readonly cmd: string;
  readonly args: Record<string, unknown>;
}

interface StubOptions {
  readonly settings: Settings;
  readonly failHttp?: boolean;
  /** Where the opencode-go key comes from in `GET /providers` (`null` = not configured). */
  readonly keySource?: "env" | "keychain" | null;
  /** Port the Rust `get_sidecar_port` command reports for the Voice tab. */
  readonly sidecarPort?: number | null;
  readonly audioDevices?: unknown;
  readonly voiceStatus?: unknown;
  /** Overrides the GET /voice/voices payload. */
  readonly voiceCatalog?: unknown;
  /** Value the Rust `apply_voice_hotkey` command reports as the effective binding. */
  readonly appliedHotkey?: string;
  /** Makes `apply_voice_hotkey` reject, as a taken binding does. */
  readonly refuseHotkey?: boolean;
}

const SETTINGS_PATH = "C:\\Users\\Luis\\AppData\\Roaming\\Allice\\settings.json";

/** What the sidecar would answer for the fixture device table. */
const SAMPLE_DEVICES = {
  inputs: [
    {
      id: "Windows WASAPI::Microphone (USB)",
      name: "Microphone (USB)",
      hostApi: "Windows WASAPI",
      maxInputChannels: 1,
      maxOutputChannels: 0,
      defaultSampleRate: 48_000,
      isDefault: true,
    },
  ],
  outputs: [
    {
      id: "Windows WASAPI::Speakers (USB)",
      name: "Speakers (USB)",
      hostApi: "Windows WASAPI",
      maxInputChannels: 0,
      maxOutputChannels: 2,
      defaultSampleRate: 48_000,
      isDefault: true,
    },
  ],
  defaultInput: "Windows WASAPI::Microphone (USB)",
  defaultOutput: "Windows WASAPI::Speakers (USB)",
  available: true,
  detail: null,
};

/** The open-mic trigger state, so the trigger note is rendered in the DOM proof too. */
const SAMPLE_VOICE_STATUS = {
  enabled: true,
  mode: "ready",
  state: "idle",
  detail: null,
  pushToTalk: false,
  hotkey: "Ctrl+Shift+Space",
  triggerMode: "open-mic",
  vadReady: true,
  captureRunning: true,
  captureDevice: null,
  capturedFrames: 3,
  droppedFrames: 0,
  assetsComplete: true,
  ttsReady: true,
  ttsModel: "82m",
  ttsVoices: 54,
  ttsVoice: "af_heart",
  ttsDetail: null,
  ttsPlaying: false,
};

/** The voice catalogue the sidecar reports (GET /voice/voices). */
const SAMPLE_VOICES = {
  available: true,
  groups: [
    { language: "en-us", label: "English (American)", voices: ["af_bella", "af_heart"] },
    { language: "es", label: "Spanish", voices: ["ef_dora", "em_alex"] },
  ],
  default: "af_heart",
  english: "af_heart",
  spanish: "ef_dora",
  detail: null,
};

function installTauriStub(options: StubOptions): Invocation[] {
  const calls: Invocation[] = [];
  const internals = {
    invoke: async (cmd: string, args: Record<string, unknown> = {}) => {
      calls.push({ cmd, args });
      switch (cmd) {
        case "settings_snapshot":
          return {
            path: SETTINGS_PATH,
            exists: true,
            contents: JSON.stringify(settingsDocument(options.settings)),
          };
        case "settings_quarantine":
          return null;
        case "get_sidecar_port":
          return options.sidecarPort === undefined ? 41234 : options.sidecarPort;
        case "apply_voice_hotkey":
          if (options.refuseHotkey === true) {
            throw "Ctrl+Shift+Space is already registered by another application";
          }
          return options.appliedHotkey ?? "Ctrl+Shift+Space";
        case "plugin:store|load":
          return 1;
        case "plugin:store|get":
          return [undefined, false];
        case "plugin:store|set":
        case "plugin:store|save":
          return null;
        case "plugin:http|fetch":
          if (options.failHttp === true) {
            throw new Error("getaddrinfo ENOTFOUND opencode.ai");
          }
          throw new Error("unexpected HTTP call in this test");
        default:
          throw new Error(`unexpected command: ${cmd}`);
      }
    },
  };
  (window as unknown as Record<string, unknown>).__TAURI_INTERNALS__ = internals;
  return calls;
}

const PROVIDER_LABELS: Record<string, string> = {
  opencode: "opencode-go",
  openrouter: "OpenRouter",
  openai: "OpenAI",
  anthropic: "Anthropic",
  gemini: "Google Gemini",
  ollama: "Ollama",
  lmstudio: "LM Studio",
};

/** `GET /providers` as the core answers it; only opencode-go's key state varies per test. */
function providersPayload(keySource: "env" | "keychain" | null): unknown {
  return {
    providers: Object.entries(PROVIDER_LABELS).map(([id, label]) => {
      const local = id === "ollama" || id === "lmstudio";
      const source = id === "opencode" ? keySource : null;
      return {
        id,
        label,
        kind: local ? "local" : "cloud",
        enabled: id === "opencode",
        needsKey: !local,
        configured: local || source !== null,
        keySource: source,
        baseUrl: "https://example.invalid",
      };
    }),
  };
}

/** Mutable responses for the loopback stub; ``mount`` replaces them per test. */
const fetchResponses: {
  devices: unknown;
  status: unknown;
  voices: unknown;
  providers: unknown;
  models: unknown;
} = {
  devices: SAMPLE_DEVICES,
  status: SAMPLE_VOICE_STATUS,
  voices: SAMPLE_VOICES,
  providers: providersPayload(null),
  models: { models: [], fetchedAt: "2026-10-27T10:00:00.000Z" },
};

/** Every loopback request, so tests can assert what reached the core (and what did not). */
const loopbackCalls: { url: string; method: string; body: string }[] = [];

const realFetch = globalThis.fetch;

function installFetchStub(options: StubOptions): void {
  fetchResponses.devices = options.audioDevices ?? SAMPLE_DEVICES;
  fetchResponses.status = options.voiceStatus ?? SAMPLE_VOICE_STATUS;
  fetchResponses.voices = options.voiceCatalog ?? SAMPLE_VOICES;
  fetchResponses.providers = providersPayload(options.keySource ?? null);
  fetchResponses.models = { models: [], fetchedAt: "2026-10-27T10:00:00.000Z" };
  loopbackCalls.length = 0;
}

function optionsOf(root: ParentNode, role: string): HTMLOptionElement[] {
  return Array.from(root.querySelectorAll<HTMLOptionElement>(`#model-${role} option`));
}

function pickerValue(root: ParentNode, role: string): string {
  return (root.querySelector(`#model-${role}`) as HTMLSelectElement).value;
}

async function waitFor(predicate: () => boolean, label: string): Promise<void> {
  const deadline = Date.now() + 2000;
  while (!predicate()) {
    if (Date.now() > deadline) {
      throw new Error(`timed out waiting for ${label}`);
    }
    await new Promise((resolve) => setTimeout(resolve, 5));
  }
}

async function mount(options: StubOptions = { settings: defaultSettings() }): Promise<{
  root: HTMLElement;
  calls: Invocation[];
}> {
  const calls = installTauriStub(options);
  installFetchStub(options);
  const session = await openSettingsSession();
  const root = document.getElementById("settings-root");
  if (root === null) {
    throw new Error("test setup lost #settings-root");
  }
  renderSettingsShell(root, session);
  return { root, calls };
}

/**
 * One loopback stub for the whole file: the Voice tab loads devices fire-and-forget, so a
 * per-test stub could be restored while a response was still in flight and the real `fetch`
 * would then attempt a socket. Nothing in this file may touch the network.
 */
beforeAll(() => {
  globalThis.fetch = (async (input: string | URL | Request, init?: RequestInit) => {
    const url = typeof input === "string" ? input : String(input);
    const method = init?.method ?? "GET";
    loopbackCalls.push({ url, method, body: String(init?.body ?? "") });
    const keyRoute = /\/providers\/([a-z]+)\/key$/.exec(url);
    if (keyRoute !== null) {
      const id = keyRoute[1] ?? "";
      const stored = method === "PUT";
      return {
        ok: true,
        status: 200,
        json: async () => ({
          id,
          label: PROVIDER_LABELS[id],
          kind: "cloud",
          enabled: true,
          needsKey: true,
          configured: stored,
          keySource: stored ? "keychain" : null,
          baseUrl: "https://example.invalid",
        }),
      };
    }
    if (/\/providers\/[a-z]+\/models$/.test(url)) {
      return { ok: true, status: 200, json: async () => fetchResponses.models };
    }
    if (/\/providers\/[a-z]+\/test$/.test(url)) {
      return {
        ok: true,
        status: 200,
        json: async () => ({ ok: true, detail: "answered with 2 models." }),
      };
    }
    if (url.endsWith("/providers")) {
      return { ok: true, status: 200, json: async () => fetchResponses.providers };
    }
    if (url.endsWith("/voice/preview")) {
      const request = JSON.parse(String(init?.body ?? "{}")) as { voice?: string };
      return {
        ok: true,
        status: 200,
        json: async () => ({ voice: request.voice ?? "", language: "en-us", note: null }),
      };
    }
    const body = url.endsWith("/audio/devices")
      ? fetchResponses.devices
      : url.endsWith("/voice/status")
        ? fetchResponses.status
        : url.endsWith("/voice/voices")
          ? fetchResponses.voices
          : null;
    return {
      ok: body !== null,
      status: body !== null ? 200 : 404,
      json: async () => body,
    };
  }) as unknown as typeof fetch;
});

afterAll(() => {
  globalThis.fetch = realFetch;
});

beforeEach(() => {
  document.body.innerHTML = '<div id="settings-root"></div>';
  delete (window as unknown as Record<string, unknown>).__TAURI_INTERNALS__;
});

afterEach(() => {
  document.getElementById("toast-host")?.remove();
});

describe("settings shell", () => {
  it("renders the tab rail with the seven planned sections", async () => {
    const { root } = await mount();
    const tabs = Array.from(root.querySelectorAll<HTMLElement>('[role="tab"]'));
    expect(tabs.map((tab) => tab.textContent)).toEqual([
      "Models",
      "Providers",
      "Voice",
      "Avatar",
      "Memory",
      "Skills",
      "Permissions",
    ]);
    expect(tabs[0]?.getAttribute("aria-selected")).toBe("true");
    expect(tabs[1]?.getAttribute("aria-selected")).toBe("false");
    expect(TABS).toHaveLength(7);
  });

  it("opens on the Models tab and names the settings file", async () => {
    const { root } = await mount();
    expect(root.querySelector("#settings-panel")?.getAttribute("aria-labelledby")).toBe(
      "tab-models",
    );
    expect(root.querySelector(".footer__path")?.textContent).toBe(SETTINGS_PATH);
  });

  it("renders the milestone placeholder on the remaining unimplemented tabs", async () => {
    const { root } = await mount();
    const avatarTab = root.querySelector<HTMLElement>("#tab-avatar");
    avatarTab?.click();
    expect(root.querySelector("#settings-panel")?.textContent).toContain(
      "Configured in a later milestone.",
    );
    expect(root.querySelector("#settings-panel")?.getAttribute("aria-labelledby")).toBe(
      "tab-avatar",
    );
    expect(avatarTab?.getAttribute("aria-selected")).toBe("true");
  });
});

describe("chat provider key status", () => {
  async function keyStatusNode(root: ParentNode): Promise<HTMLElement> {
    await waitFor(
      () => root.querySelector(`#${KEY_STATUS_ID}`)?.textContent !== "checking provider key…",
      "key status",
    );
    const node = root.querySelector<HTMLElement>(`#${KEY_STATUS_ID}`);
    if (node === null) {
      throw new Error("key status element not rendered");
    }
    return node;
  }

  it("warns in amber when the chat provider has no key", async () => {
    const { root } = await mount({ settings: defaultSettings(), keySource: null });
    const node = await keyStatusNode(root);

    expect(node.className).toContain("key-status--missing");
    expect(node.textContent).toContain("opencode-go key missing");
    expect(node.textContent).toContain("ALLICE_OPEN_CODE_SUBSCRIPTION_KEY");
  });

  it("confirms the key in green when it is present, without a value", async () => {
    const { root } = await mount({ settings: defaultSettings(), keySource: "keychain" });
    const node = await keyStatusNode(root);

    expect(node.className).toContain("key-status--present");
    expect(node.textContent).toBe("opencode-go key detected");
  });

  it("follows the chat slot's provider", async () => {
    const settings = defaultSettings();
    settings.models.providers.chat = "ollama";
    const { root } = await mount({ settings });
    const node = await keyStatusNode(root);

    expect(node.textContent).toBe("Ollama runs locally — no key needed");
  });

  it("says the core is down instead of guessing", async () => {
    const { root } = await mount({ settings: defaultSettings(), sidecarPort: null });
    const node = await keyStatusNode(root);

    expect(node.className).toContain("key-status--unknown");
    expect(node.textContent).toContain("not running");
  });
});

describe("models tab pickers", () => {
  it("lists the whole bundled catalog in all three pickers", async () => {
    const { root } = await mount();
    for (const role of ["chat", "vision", "utility"]) {
      const options = optionsOf(root, role).map((option) => option.value);
      expect(options).toEqual(DEFAULT_CATALOG.map((model) => model.id));
      expect(options).toHaveLength(23);
    }
    expect(root.textContent).toContain("Bundled default · 23 models");
  });

  it("shows the persisted selection in each picker", async () => {
    const settings = defaultSettings();
    settings.models = {
      chat: "kimi-k3.1-pro",
      vision: "grok-4.7",
      utility: "glm-5.3",
      providers: settings.models.providers,
    };
    const { root } = await mount({ settings });

    expect(pickerValue(root, "chat")).toBe("kimi-k3.1-pro");
    expect(pickerValue(root, "vision")).toBe("grok-4.7");
    expect(pickerValue(root, "utility")).toBe("glm-5.3");
  });

  it("lists the synced catalog when one is cached", async () => {
    const settings = defaultSettings();
    settings.models = {
      chat: "glm-5.3",
      vision: "claude-haiku-5-5",
      utility: "glm-5.3",
      providers: settings.models.providers,
    };
    settings.opencode.catalog = {
      models: [
        { id: "glm-5.3", modality: "text", endpointStyle: "openai-completions" },
        { id: "claude-haiku-5-5", modality: "vision", endpointStyle: "anthropic-messages" },
      ],
      syncedAt: "2026-10-24T12:00:00.000Z",
      autoSync: false,
      autoSyncIntervalHours: 24,
    };
    const { root } = await mount({ settings });

    for (const role of ["chat", "vision", "utility"]) {
      expect(optionsOf(root, role).map((option) => option.value)).toEqual([
        "glm-5.3",
        "claude-haiku-5-5",
      ]);
    }
    expect(root.textContent).toContain("Synced catalog · 2 models");
  });
});

describe("model selection persistence", () => {
  it("writes the new selection through the store plugin", async () => {
    const settings = defaultSettings();
    settings.models.chat = "glm-5.3-flash";
    const { root, calls } = await mount({ settings });

    const select = root.querySelector("#model-chat") as HTMLSelectElement;
    select.value = "grok-4.7";
    select.dispatchEvent(new Event("change", { bubbles: true }));

    await waitFor(() => calls.some((call) => call.cmd === "plugin:store|save"), "store save");

    const modelsWrite = calls.find(
      (call) => call.cmd === "plugin:store|set" && call.args.key === "models",
    );
    expect(modelsWrite?.args.value).toEqual({
      chat: "grok-4.7",
      vision: "gemini-4-argon-contributor",
      utility: "glm-5.3-flash",
      providers: { chat: "opencode", vision: "opencode", utility: "opencode" },
    });
    // Every section is written before the single save: one atomic document, not a patch.
    expect(calls.filter((call) => call.cmd === "plugin:store|set")).toHaveLength(8);
  });

  it("switches a slot's provider and model in one write", async () => {
    const settings = defaultSettings();
    settings.providers.ollama = {
      enabled: true,
      catalog: {
        ...settings.providers.ollama.catalog,
        models: [{ id: "llama3.2:3b", modality: "text", endpointStyle: "openai-completions" }],
        syncedAt: "2026-10-27T10:00:00.000Z",
      },
    };
    const { root, calls } = await mount({ settings });

    const provider = root.querySelector("#provider-chat") as HTMLSelectElement;
    expect(Array.from(provider.options).map((option) => option.value)).toEqual([
      "opencode",
      "ollama",
    ]);
    provider.value = "ollama";
    provider.dispatchEvent(new Event("change", { bubbles: true }));

    await waitFor(() => calls.some((call) => call.cmd === "plugin:store|save"), "store save");
    const modelsWrite = calls.find(
      (call) => call.cmd === "plugin:store|set" && call.args.key === "models",
    );
    expect(modelsWrite?.args.value).toMatchObject({
      chat: "llama3.2:3b",
      providers: { chat: "ollama", vision: "opencode", utility: "opencode" },
    });
    await waitFor(() => pickerValue(root, "chat") === "llama3.2:3b", "re-rendered picker");
    expect(optionsOf(root, "chat").map((option) => option.value)).toEqual(["llama3.2:3b"]);
  });

  it("accepts a model id typed by hand", async () => {
    const { root, calls } = await mount();
    const other = Array.from(root.querySelectorAll<HTMLButtonElement>("button")).find(
      (button) => button.getAttribute("aria-controls") === "model-utility-custom",
    );
    other?.click();
    const input = root.querySelector("#model-utility-custom") as HTMLInputElement;
    input.value = "  brand-new-model  ";
    input.dispatchEvent(new Event("change", { bubbles: true }));

    await waitFor(() => calls.some((call) => call.cmd === "plugin:store|save"), "store save");
    const modelsWrite = calls.find(
      (call) => call.cmd === "plugin:store|set" && call.args.key === "models",
    );
    expect((modelsWrite?.args.value as { utility: string } | undefined)?.utility).toBe(
      "brand-new-model",
    );
  });

  it("reports a save failure and rolls the picker back", async () => {
    const { root } = await mount();
    const internals = (window as unknown as { __TAURI_INTERNALS__: { invoke: unknown } })
      .__TAURI_INTERNALS__;
    internals.invoke = async (cmd: string) => {
      if (cmd === "plugin:store|set") {
        throw new Error("disk full");
      }
      return null;
    };

    const select = root.querySelector("#model-vision") as HTMLSelectElement;
    select.value = "grok-4.7";
    select.dispatchEvent(new Event("change", { bubbles: true }));

    await waitFor(() => document.querySelector(".toast--error") !== null, "error toast");
    expect(document.querySelector(".toast--error")?.textContent).toContain("disk full");
    expect(select.value).toBe("gemini-4-argon-contributor");
  });
});

describe("catalog sync button", () => {
  function syncButton(root: ParentNode): HTMLButtonElement {
    const button = Array.from(root.querySelectorAll("button")).find(
      (candidate) => candidate.textContent === "Sync model catalog",
    );
    if (button === undefined) {
      throw new Error("sync button not rendered");
    }
    return button;
  }

  it("keeps the pickers and reports the error when the endpoint is unreachable", async () => {
    const { root, calls } = await mount({ settings: defaultSettings(), failHttp: true });

    syncButton(root).click();

    await waitFor(() => document.querySelector(".toast--error") !== null, "error toast");
    expect(document.querySelector(".toast--error")?.textContent).toContain(
      "Could not reach the model endpoint",
    );
    // Nothing was written and the bundled default is still on screen.
    expect(calls.some((call) => call.cmd === "plugin:store|save")).toBe(false);
    for (const role of ["chat", "vision", "utility"]) {
      expect(optionsOf(root, role)).toHaveLength(23);
    }
  });

  it("renders the auto-sync controls from the document", async () => {
    const settings = defaultSettings();
    settings.opencode.catalog.autoSync = true;
    settings.opencode.catalog.autoSyncIntervalHours = 6;
    const { root } = await mount({ settings });

    expect((root.querySelector("#auto-sync") as HTMLInputElement).checked).toBe(true);
    expect((root.querySelector("#auto-sync-interval") as HTMLInputElement).value).toBe("6");
  });
});

describe("providers tab", () => {
  const SECRET = "sk-or-v1-secret-value";

  function openProvidersTab(root: ParentNode): void {
    root.querySelector<HTMLElement>("#tab-providers")?.click();
  }

  it("renders a card per provider with its state from the core", async () => {
    const { root } = await mount({ settings: defaultSettings(), keySource: "env" });
    openProvidersTab(root);

    const cards = Array.from(root.querySelectorAll<HTMLElement>(".provider-card"));
    expect(cards.map((card) => card.id)).toEqual([
      "provider-opencode",
      "provider-openrouter",
      "provider-openai",
      "provider-anthropic",
      "provider-gemini",
      "provider-ollama",
      "provider-lmstudio",
    ]);
    await waitFor(
      () =>
        root.querySelector("#provider-opencode .provider-state")?.textContent ===
        "Key in environment",
      "opencode state",
    );
    expect(root.querySelector("#provider-openrouter .provider-state")?.textContent).toBe("No key");
    expect(root.querySelector("#provider-ollama .provider-state")?.textContent).toBe(
      "Local · no key needed",
    );
    // Local providers take no key at all.
    expect(root.querySelector("#provider-ollama-key")).toBeNull();
    expect(root.querySelector("#provider-openai-key")?.getAttribute("type")).toBe("password");
  });

  it("sends a key to the core only, clears the field and never writes it to settings", async () => {
    const { root, calls } = await mount();
    openProvidersTab(root);

    const input = root.querySelector("#provider-openrouter-key") as HTMLInputElement;
    input.value = SECRET;
    const save = Array.from(
      root.querySelectorAll<HTMLButtonElement>("#provider-openrouter button"),
    ).find((button) => button.textContent === "Save key");
    save?.click();

    expect(input.value).toBe("");
    await waitFor(
      () =>
        root.querySelector("#provider-openrouter .provider-state")?.textContent ===
        "Key in keychain",
      "keychain state",
    );
    const put = loopbackCalls.find((call) => call.method === "PUT");
    expect(put?.url).toBe("http://127.0.0.1:41234/providers/openrouter/key");
    expect(JSON.parse(put?.body ?? "{}")).toEqual({ key: SECRET });
    expect(loopbackCalls.filter((call) => call.body.includes(SECRET))).toHaveLength(1);
    expect(JSON.stringify(calls)).not.toContain(SECRET);
    expect(document.body.innerHTML).not.toContain(SECRET);
  });

  it("enables a provider and offers it in the model pickers", async () => {
    const { root, calls } = await mount();
    openProvidersTab(root);

    const enabled = root.querySelector("#provider-gemini-enabled") as HTMLInputElement;
    enabled.checked = true;
    enabled.dispatchEvent(new Event("change", { bubbles: true }));
    await waitFor(() => calls.some((call) => call.cmd === "plugin:store|save"), "store save");

    const write = calls.find(
      (call) => call.cmd === "plugin:store|set" && call.args.key === "providers",
    );
    expect(
      (write?.args.value as Record<string, { enabled: boolean }> | undefined)?.gemini?.enabled,
    ).toBe(true);

    root.querySelector<HTMLElement>("#tab-models")?.click();
    const provider = root.querySelector("#provider-chat") as HTMLSelectElement;
    expect(Array.from(provider.options).map((option) => option.value)).toEqual([
      "opencode",
      "gemini",
    ]);
  });

  it("stores a synced model list in the provider's section", async () => {
    const { root, calls } = await mount();
    openProvidersTab(root);
    fetchResponses.models = {
      models: [
        { id: "llava:7b", modality: "vision" },
        { id: "llama3.2:3b", modality: "text" },
      ],
      fetchedAt: "2026-10-27T10:00:00.000Z",
    };

    const sync = Array.from(
      root.querySelectorAll<HTMLButtonElement>("#provider-ollama button"),
    ).find((button) => button.textContent === "Sync models");
    sync?.click();
    await waitFor(() => calls.some((call) => call.cmd === "plugin:store|save"), "store save");

    const write = calls.find(
      (call) => call.cmd === "plugin:store|set" && call.args.key === "providers",
    );
    const ollama = (
      write?.args.value as
        | Record<string, { catalog: { models: unknown[]; syncedAt: string } }>
        | undefined
    )?.ollama;
    expect(ollama?.catalog.models).toEqual([
      { id: "llava:7b", modality: "vision", endpointStyle: "openai-completions" },
      { id: "llama3.2:3b", modality: "text", endpointStyle: "openai-completions" },
    ]);
    expect(ollama?.catalog.syncedAt).toBe("2026-10-27T10:00:00.000Z");
    await waitFor(
      () => root.querySelector("#provider-ollama-result")?.textContent === "Synced 2 models.",
      "sync result",
    );
  });

  it("rejects a base URL that is not http(s) and keeps the saved one", async () => {
    const { root, calls } = await mount();
    openProvidersTab(root);

    const url = root.querySelector("#provider-lmstudio-base-url") as HTMLInputElement;
    url.value = "ftp://nas.local";
    url.dispatchEvent(new Event("change", { bubbles: true }));

    expect(url.value).toBe("");
    expect(document.querySelector(".toast--error")?.textContent).toContain("http://");
    expect(calls.some((call) => call.cmd === "plugin:store|save")).toBe(false);
  });

  it("stays usable when the core is not running", async () => {
    const { root } = await mount({ settings: defaultSettings(), sidecarPort: null });
    openProvidersTab(root);

    await waitFor(
      () => root.querySelector(".panel .banner--warning")?.hasAttribute("hidden") === false,
      "notice",
    );
    expect(root.querySelector(".panel .banner--warning")?.textContent).toContain("not running");
    expect(root.querySelector("#provider-openai .provider-state")?.textContent).toBe(
      "Status unavailable",
    );
    expect(root.querySelector("#provider-gemini-enabled")).not.toBeNull();
  });
});

describe("voice tab", () => {
  function openVoiceTab(root: ParentNode): void {
    root.querySelector<HTMLElement>("#tab-voice")?.click();
  }

  function voiceWrite(calls: Invocation[]): Record<string, unknown> | undefined {
    const writes = calls.filter(
      (call) => call.cmd === "plugin:store|set" && call.args.key === "voice",
    );
    return writes.at(-1)?.args.value as Record<string, unknown> | undefined;
  }

  it("replaces the placeholder with the planned controls", async () => {
    const { root } = await mount();
    openVoiceTab(root);

    expect(root.querySelector("#settings-panel")?.textContent).not.toContain(
      "Configured in a later milestone.",
    );
    expect(root.querySelector("#voice-enabled")).not.toBeNull();
    expect(root.querySelector("#voice-push-to-talk")).not.toBeNull();
    expect(root.querySelector("#voice-hotkey")).not.toBeNull();
    expect(root.querySelector("#voice-hotkey-reset")).not.toBeNull();
    expect(root.querySelector("#voice-input-device")).not.toBeNull();
    expect(root.querySelector("#voice-output-device")).not.toBeNull();
    expect(root.querySelector("#voice-refresh-devices")).not.toBeNull();
    // Voice selection (node 4.1): one picker per language plus a Preview button each.
    expect(root.querySelector("#voice-tts-default")).not.toBeNull();
    expect(root.querySelector("#voice-tts-en")).not.toBeNull();
    expect(root.querySelector("#voice-tts-es")).not.toBeNull();
    expect(root.querySelector("#voice-preview")).not.toBeNull();
    expect(root.querySelector("#voice-preview-en")).not.toBeNull();
    expect(root.querySelector("#voice-preview-es")).not.toBeNull();
    expect(root.querySelector("#voice-tts-note")).not.toBeNull();
    // The old sensitivity slider is gone: the trigger is a binding plus a mode switch now.
    expect(root.querySelector("#voice-sensitivity")).toBeNull();
  });

  it("shows the persisted voice settings", async () => {
    const settings = defaultSettings();
    settings.voice.enabled = true;
    settings.voice.pushToTalk = true;
    settings.voice.hotkey = "Alt+F9";
    settings.voice.inputDevice = "Windows WASAPI::Microphone (USB)";
    const { root } = await mount({ settings });
    openVoiceTab(root);

    expect((root.querySelector("#voice-enabled") as HTMLInputElement).checked).toBe(true);
    expect((root.querySelector("#voice-push-to-talk") as HTMLInputElement).checked).toBe(true);
    expect((root.querySelector("#voice-hotkey") as HTMLInputElement).value).toBe("Alt+F9");
    expect((root.querySelector("#voice-input-device") as HTMLSelectElement).value).toBe(
      "Windows WASAPI::Microphone (USB)",
    );
  });

  it("fills the voice pickers from the sidecar catalogue, grouped by language", async () => {
    const { root } = await mount();
    openVoiceTab(root);

    await waitFor(
      () => root.querySelectorAll("#voice-tts-default optgroup").length === 2,
      "voice catalogue",
    );
    const select = root.querySelector("#voice-tts-default") as HTMLSelectElement;
    expect(
      Array.from(select.querySelectorAll("optgroup")).map((g) => g.getAttribute("label")),
    ).toEqual(["English (American)", "Spanish"]);
    expect(select.value).toBe("af_heart");
    expect(
      Array.from(select.querySelectorAll("option")).map((option) => option.textContent),
    ).toEqual(["Bella", "Heart", "Dora", "Alex"]);
    // The per-language rows offer "Same as the default" as their first option.
    const spanish = root.querySelector("#voice-tts-es") as HTMLSelectElement;
    expect(spanish.options[0]?.value).toBe("");
    expect(spanish.value).toBe("");
    expect(root.querySelector("#voice-tts-note")?.textContent).toContain("4 voices");
  });

  it("persists a voice choice immediately", async () => {
    const { root, calls } = await mount();
    openVoiceTab(root);
    await waitFor(
      () =>
        root.querySelectorAll("#voice-tts-es option").length === 5 &&
        root.querySelector("#voice-tts-es")?.querySelectorAll("optgroup").length === 2,
      "voice catalogue",
    );

    const spanish = root.querySelector("#voice-tts-es") as HTMLSelectElement;
    spanish.value = "em_alex";
    spanish.dispatchEvent(new Event("change", { bubbles: true }));

    await waitFor(() => voiceWrite(calls)?.ttsVoiceEs === "em_alex", "voice write");
    expect(voiceWrite(calls)).toMatchObject({ ttsVoice: "af_heart", ttsVoiceEs: "em_alex" });
  });

  it("previews the selected voice through the sidecar", async () => {
    const { root } = await mount();
    openVoiceTab(root);
    await waitFor(
      () =>
        root.querySelectorAll("#voice-tts-default option").length === 4 &&
        root.querySelector("#voice-tts-default")?.querySelectorAll("optgroup").length === 2,
      "voice catalogue",
    );

    const defaultVoice = root.querySelector("#voice-tts-default") as HTMLSelectElement;
    defaultVoice.value = "af_bella";
    defaultVoice.dispatchEvent(new Event("change", { bubbles: true }));
    (root.querySelector("#voice-preview") as HTMLButtonElement).click();

    await waitFor(
      () =>
        root.querySelector("#voice-tts-note")?.textContent?.includes("Previewing af_bella") ===
        true,
      "the preview answer",
    );
  });

  it("keeps a saved voice visible when the model does not ship it", async () => {
    const settings = defaultSettings();
    settings.voice.ttsVoice = "af_gone";
    const { root } = await mount({ settings });
    openVoiceTab(root);

    await waitFor(
      () => root.querySelectorAll("#voice-tts-default optgroup").length === 3,
      "the saved-voice group",
    );
    const select = root.querySelector("#voice-tts-default") as HTMLSelectElement;
    expect(select.value).toBe("af_gone");
    expect(
      Array.from(select.querySelectorAll("option")).some((option) =>
        option.textContent?.includes("not installed"),
      ),
    ).toBe(true);
  });

  it("explains when the catalogue is unavailable", async () => {
    const { root } = await mount({
      settings: defaultSettings(),
      voiceCatalog: {
        available: false,
        groups: [],
        default: "",
        english: "",
        spanish: "",
        detail: "speech synthesis is not loaded",
      },
    });
    openVoiceTab(root);

    await waitFor(
      () => root.querySelector("#voice-tts-note")?.textContent === "speech synthesis is not loaded",
      "the catalogue explanation",
    );
  });

  it("persists the enable toggle immediately", async () => {
    const { root, calls } = await mount();
    openVoiceTab(root);

    const enabled = root.querySelector("#voice-enabled") as HTMLInputElement;
    enabled.checked = true;
    enabled.dispatchEvent(new Event("change", { bubbles: true }));

    await waitFor(() => voiceWrite(calls)?.enabled === true, "voice write");
    expect(calls.filter((call) => call.cmd === "plugin:store|save")).toHaveLength(1);
    expect(voiceWrite(calls)).toMatchObject({
      enabled: true,
      stt: "auto",
      tts: "auto",
      hotkey: "Ctrl+Shift+Space",
      pushToTalk: false,
      outputDevice: null,
    });
  });

  it("records a key combination, saves it and hands it to the shell", async () => {
    const { root, calls } = await mount();
    openVoiceTab(root);

    const hotkey = root.querySelector("#voice-hotkey") as HTMLInputElement;
    hotkey.dispatchEvent(
      new KeyboardEvent("keydown", {
        code: "KeyJ",
        key: "j",
        altKey: true,
        bubbles: true,
      }),
    );

    await waitFor(() => voiceWrite(calls)?.hotkey === "Alt+J", "hotkey write");
    await waitFor(
      () => calls.some((call) => call.cmd === "apply_voice_hotkey"),
      "hotkey registration",
    );
    expect(calls.find((call) => call.cmd === "apply_voice_hotkey")?.args).toEqual({
      hotkey: "Alt+J",
    });
    expect(hotkey.value).toBe("Alt+J");
    expect(root.querySelector("#voice-hotkey-hint")?.textContent).toContain("starts a turn");
  });

  it("keeps the previous binding and says why when the shell refuses one", async () => {
    const { root, calls } = await mount();
    openVoiceTab(root);

    const internals = (window as unknown as { __TAURI_INTERNALS__: { invoke: unknown } })
      .__TAURI_INTERNALS__;
    internals.invoke = async (cmd: string, args: Record<string, unknown> = {}) => {
      calls.push({ cmd, args });
      if (cmd === "apply_voice_hotkey") {
        throw "Ctrl+Shift+Space is already registered by another application";
      }
      if (cmd === "plugin:store|get") {
        return [undefined, false];
      }
      return null;
    };

    const hotkey = root.querySelector("#voice-hotkey") as HTMLInputElement;
    hotkey.dispatchEvent(
      new KeyboardEvent("keydown", {
        code: "Space",
        key: " ",
        ctrlKey: true,
        shiftKey: true,
        bubbles: true,
      }),
    );

    await waitFor(() => document.querySelector(".toast--error") !== null, "hotkey error toast");
    await waitFor(() => voiceWrite(calls)?.hotkey === "Ctrl+Shift+Space", "hotkey rollback write");
    expect(document.querySelector(".toast--error")?.textContent).toContain("already registered");
    expect(hotkey.value).toBe("Ctrl+Shift+Space");
    expect(root.querySelector("#voice-hotkey-hint")?.textContent).toContain("still active");
  });

  it("says which trigger is live", async () => {
    const { root } = await mount();
    openVoiceTab(root);

    await waitFor(
      () => (root.querySelector("#voice-trigger")?.textContent ?? "").length > 0,
      "trigger note",
    );
    expect(root.querySelector("#voice-trigger")?.textContent).toContain("Open microphone");
    expect(root.querySelector("#voice-trigger")?.textContent).toContain("Ctrl+Shift+Space");
    expect(root.querySelector("#voice-engine-status")?.textContent).toContain("Voice is ready");
  });

  it("lists the sidecar devices and persists a selection by stable id", async () => {
    const { root, calls } = await mount();
    openVoiceTab(root);

    await waitFor(
      () => (root.querySelector("#voice-input-device") as HTMLSelectElement).options.length === 2,
      "device options",
    );
    const input = root.querySelector("#voice-input-device") as HTMLSelectElement;
    const labels = Array.from(input.options).map((option) => option.textContent);
    expect(labels).toEqual(["System default", "Microphone (USB) · default"]);

    input.value = "Windows WASAPI::Microphone (USB)";
    input.dispatchEvent(new Event("change", { bubbles: true }));

    await waitFor(
      () => voiceWrite(calls)?.inputDevice === "Windows WASAPI::Microphone (USB)",
      "device write",
    );
  });

  it("keeps working when the sidecar is not up yet", async () => {
    const { root } = await mount({ settings: defaultSettings(), sidecarPort: null });
    openVoiceTab(root);

    await waitFor(
      () => (root.querySelector("#voice-device-note")?.textContent ?? "").includes("not running"),
      "device note",
    );
    // The pickers still work: "System default" is always available.
    const input = root.querySelector("#voice-input-device") as HTMLSelectElement;
    expect(input.options).toHaveLength(1);
    expect(input.options[0]?.textContent).toBe("System default");
    expect(root.querySelector("#voice-engine-status")?.textContent).toContain("unavailable");
  });

  it("rolls the toggle back when the write fails", async () => {
    const { root } = await mount();
    openVoiceTab(root);
    const internals = (window as unknown as { __TAURI_INTERNALS__: { invoke: unknown } })
      .__TAURI_INTERNALS__;
    internals.invoke = async (cmd: string) => {
      if (cmd === "plugin:store|set") {
        throw new Error("disk full");
      }
      return null;
    };

    const enabled = root.querySelector("#voice-enabled") as HTMLInputElement;
    enabled.checked = true;
    enabled.dispatchEvent(new Event("change", { bubbles: true }));

    await waitFor(() => document.querySelector(".toast--error") !== null, "error toast");
    expect(document.querySelector(".toast--error")?.textContent).toContain("disk full");
    expect(enabled.checked).toBe(false);
  });
});
