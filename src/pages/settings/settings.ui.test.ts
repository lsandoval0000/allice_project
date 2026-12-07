// @vitest-environment happy-dom
/**
 * DOM proof for the Settings window: real shell + Models tab rendering, with the Tauri IPC
 * boundary stubbed. The Rust side (store plugin, HTTP plugin) is covered by the unit tests in
 * `catalogSync.test.ts` and by the runtime evidence in the worklog.
 */

import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it } from "vitest";

import { DEFAULT_CATALOG } from "../../shared/catalog";
import {
  defaultSettings,
  normaliseSettings,
  parseSettingsDocument,
  type Settings,
  settingsDocument,
} from "../../shared/settings";
import { KEY_STATUS_ID } from "./keyStatus";
import { openSettingsSession } from "./session";
import { renderSettingsShell, TABS } from "./shell";
import { PLACEHOLDER_MESSAGE } from "./tabs/placeholder";

interface Invocation {
  readonly cmd: string;
  readonly args: Record<string, unknown>;
}

interface StubOptions {
  readonly settings: Settings;
  readonly failHttp?: boolean;
  /** Value the Rust `key_status` command reports; the real command reads the process env. */
  readonly keyPresent?: boolean;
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
  /** Overrides what `plugin:window|available_monitors` reports (the wire shape, not `Monitor`s). */
  readonly monitors?: unknown;
  /** Makes the monitor listing reject, as a shell without the window plugin would. */
  readonly monitorsReject?: boolean;
  /** Whether the memory sidecar reports itself available (default `true`). */
  readonly memoryAvailable?: boolean;
  /** The reason shown when memory is not available. */
  readonly memoryDetail?: string;
  /** Overrides the sidecar's `memory.enabled` (the document's value is what the tab draws). */
  readonly memoryEnabled?: boolean;
  readonly memoryFacts?: readonly (typeof SAMPLE_FACT)[];
  readonly memoryEpisodes?: readonly (typeof SAMPLE_EPISODE)[];
  /** Whether the skills sidecar reports itself available (default `true`). */
  readonly skillsAvailable?: boolean;
  /** The reason shown when the skills library is not available. */
  readonly skillsDetail?: string;
  /** Overrides the sidecar's `runner` flag (the tab must not pretend a Run button exists). */
  readonly skillsRunner?: boolean;
  /** Overrides the skills `GET /skills` reports. */
  readonly skills?: readonly SkillFixture[];
  /** Overrides what `GET /diagnostics` reports. */
  readonly diagnostics?: unknown;
  /** What the Rust `autostart_get`/`autostart_set` commands find in the registry. */
  readonly autostart?: AutostartFixture;
  /** Makes `autostart_set` reject, as a policy or a locked hive does. */
  readonly refuseAutostart?: boolean;
  /** Makes `autostart_get` reject (the registry could not be read). */
  readonly autostartUnreadable?: boolean;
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

/** One remembered fact, in the shape `GET /memory/facts` reports (unix seconds). */
const SAMPLE_FACT = {
  id: 7,
  text: "Se llama Luis y vive en Madrid.",
  createdAt: 1_790_000_000,
  updatedAt: 1_790_000_000,
  lastUsedAt: null,
  scope: "user",
  confidence: 1,
  sourceMsgIds: [1, 2],
};

/** One recorded session, in the shape `GET /memory/episodes` reports. */
const SAMPLE_EPISODE = {
  id: 1,
  startedAt: 1_790_000_000,
  endedAt: 1_790_000_900,
  summary: "Se presentó y pidió el estado del proyecto.",
  messages: 4,
};

/** The Memory tab's mutable sidecar state, so a mutation is visible to the next read. */
const memoryState: {
  available: boolean;
  enabled: boolean;
  facts: (typeof SAMPLE_FACT)[];
  episodes: (typeof SAMPLE_EPISODE)[];
  detail: string | null;
} = {
  available: true,
  enabled: true,
  facts: [SAMPLE_FACT],
  episodes: [SAMPLE_EPISODE],
  detail: null,
};

function memoryStatus(): unknown {
  return {
    available: memoryState.available,
    enabled: memoryState.enabled,
    detail: memoryState.detail,
    facts: memoryState.facts.length,
    episodes: memoryState.episodes.length,
    messages: 4,
    embedded: true,
    model: "BAAI/bge-small-en-v1.5",
    extractor: true,
    pendingExtractions: 0,
    droppedExtractions: 0,
    failedExtractions: 0,
  };
}

/** A minimal `/memory/*` router for the loopback stub. */
function memoryResponse(url: string, method: string, body: string): unknown | null {
  if (url.includes("/memory/status")) {
    return memoryStatus();
  }
  if (url.includes("/memory/search")) {
    const query = decodeURIComponent(new URL(url).searchParams.get("q") ?? "").toLowerCase();
    return {
      available: memoryState.available,
      detail: memoryState.detail,
      query,
      facts: memoryState.facts.filter((fact) => fact.text.toLowerCase().includes(query)),
      episodes: memoryState.episodes.filter((episode) =>
        (episode.summary ?? "").toLowerCase().includes(query),
      ),
    };
  }
  if (url.includes("/memory/facts")) {
    if (method === "POST") {
      const id = Number(url.split("/memory/facts/")[1]?.split("/")[0]);
      if (url.endsWith("/forget")) {
        memoryState.facts = memoryState.facts.filter((fact) => fact.id !== id);
        return { available: true, detail: null, id, forgotten: true };
      }
      const payload = JSON.parse(body || "{}") as { text?: string };
      memoryState.facts = memoryState.facts.map((fact) =>
        fact.id === id ? { ...fact, text: payload.text ?? fact.text } : fact,
      );
      return { available: true, detail: null, fact: memoryState.facts.find((f) => f.id === id) };
    }
    return {
      available: memoryState.available,
      detail: memoryState.detail,
      total: memoryState.facts.length,
      facts: memoryState.facts,
    };
  }
  if (url.includes("/memory/episodes")) {
    return {
      available: memoryState.available,
      detail: memoryState.detail,
      total: memoryState.episodes.length,
      episodes: memoryState.episodes,
    };
  }
  if (url.includes("/memory/reset")) {
    memoryState.facts = [];
    memoryState.episodes = [];
    return { available: true, detail: null, deleted: 4, facts: 0 };
  }
  if (url.includes("/memory/rebuild")) {
    return { available: true, detail: null, facts: memoryState.facts.length };
  }
  return null;
}

/** The Skills tab's mutable sidecar state, so a mutation is visible to the next read. */
interface SkillFixture {
  name: string;
  description: string;
  trust: "draft" | "reviewed" | "trusted" | "quarantined";
  capabilities: string[];
  lastRunAt: number | null;
  successCount: number;
  failCount: number;
  entry: string | null;
  path: string;
  /** GR-035 / node 8.2: the dry-run rule's verdict on the proposal that created the skill. */
  dryRunBlocked?: boolean;
  blockedReason?: string | null;
}

const SKILLS_ROOT = "C:\\Users\\Luis\\AppData\\Roaming\\Allice\\skills";

const SAMPLE_SKILL: SkillFixture = {
  name: "note-writer",
  description: "Writes one note into the notes folder.",
  trust: "draft",
  capabilities: ["fs.write", "uia.read"],
  lastRunAt: null,
  successCount: 0,
  failCount: 0,
  entry: `${SKILLS_ROOT}\\note-writer\\scripts\\main.py`,
  path: `${SKILLS_ROOT}\\note-writer`,
};

const SAMPLE_QUARANTINED: SkillFixture = {
  ...SAMPLE_SKILL,
  name: "burned",
  description: "A skill a violation dropped to quarantine.",
  trust: "quarantined",
  lastRunAt: 1_790_000_000,
  successCount: 2,
  failCount: 1,
  entry: null,
};

const skillsState: {
  available: boolean;
  detail: string | null;
  runner: boolean;
  skills: SkillFixture[];
} = {
  available: true,
  detail: null,
  runner: false,
  skills: [SAMPLE_SKILL, SAMPLE_QUARANTINED],
};

/** The edges the stub's ladder has, so a request it should refuse comes back as a real 409. */
const LEGAL_TRUST: Readonly<Record<string, readonly string[]>> = {
  draft: ["reviewed", "quarantined"],
  reviewed: ["trusted", "quarantined"],
  trusted: ["quarantined"],
  quarantined: ["quarantined"],
};

interface StubbedReply {
  readonly status: number;
  readonly body: unknown;
}

/** A minimal `/skills` router for the loopback stub. */
function skillsResponse(url: string, method: string, body: string): StubbedReply | null {
  if (url.endsWith("/skills/reveal")) {
    return { status: 200, body: { available: true, detail: null, path: SKILLS_ROOT } };
  }
  if (method === "GET" && url.endsWith("/skills")) {
    return {
      status: 200,
      body: {
        available: skillsState.available,
        detail: skillsState.detail,
        skills: skillsState.skills,
        runner: skillsState.runner,
      },
    };
  }
  const run = /\/skills\/([^/]+)\/run$/.exec(url);
  if (run !== null) {
    const name = decodeURIComponent(run[1] ?? "");
    const skill = skillsState.skills.find((entry) => entry.name === name);
    if (skill === undefined) {
      return { status: 404, body: { detail: `the skill '${name}' does not exist` } };
    }
    if (!skillsState.runner) {
      return {
        status: 200,
        body: {
          available: false,
          detail: "skills cannot be run because this process has no skill runner",
          taskId: null,
          runner: false,
        },
      };
    }
    return {
      status: 200,
      body: { available: true, detail: null, taskId: `skill-${name}-1a2b3c4d`, runner: true },
    };
  }
  const match = /\/skills\/([^/]+)\/(trust|rearm)$/.exec(url);
  if (match === null) {
    return null;
  }
  const name = decodeURIComponent(match[1] ?? "");
  const action = match[2];
  const skill = skillsState.skills.find((entry) => entry.name === name);
  if (skill === undefined) {
    return { status: 404, body: { detail: `the skill '${name}' does not exist` } };
  }
  if (action === "rearm") {
    // The dedicated edge: only a quarantined skill comes back, and it lands on ``draft``.
    if (skill.trust !== "quarantined") {
      return {
        status: 409,
        body: {
          detail: `the skill '${name}' may not go from '${skill.trust}' to 'draft'; from '${skill.trust}' only ${(LEGAL_TRUST[skill.trust] ?? []).join(", ")} is allowed`,
        },
      };
    }
    skill.trust = "draft";
    return { status: 200, body: { available: true, detail: null, skill } };
  }
  const requested = (JSON.parse(body || "{}") as { trust?: string }).trust ?? "draft";
  const allowed = LEGAL_TRUST[skill.trust] ?? [];
  if (!allowed.includes(requested)) {
    return {
      status: 409,
      body: {
        detail: `the skill '${name}' may not go from '${skill.trust}' to '${requested}'; from '${skill.trust}' only ${allowed.join(", ")} is allowed`,
      },
    };
  }
  skill.trust = requested as SkillFixture["trust"];
  return { status: 200, body: { available: true, detail: null, skill } };
}

/**
 * What the window plugin answers for `available_monitors`: the raw wire shape (`mapMonitor` in
 * `@tauri-apps/api/window` turns it into `Monitor`s), i.e. physical pixels and camelCase keys.
 */
const SAMPLE_MONITORS = [
  {
    name: "\\\\.\\DISPLAY1",
    scaleFactor: 1,
    position: { x: 0, y: 0 },
    size: { width: 1920, height: 1080 },
    workArea: { position: { x: 0, y: 0 }, size: { width: 1920, height: 1050 } },
  },
  {
    name: "\\\\.\\DISPLAY2",
    scaleFactor: 1,
    position: { x: 1920, y: 0 },
    size: { width: 1920, height: 1080 },
    workArea: { position: { x: 1920, y: 0 }, size: { width: 1920, height: 1050 } },
  },
];

/** The sign-in entry as the Rust command reports it. */
interface AutostartFixture {
  enabled: boolean;
  command: string | null;
  available: boolean;
  detail: string | null;
}

/** One record of the sidecar's error ring, as `GET /diagnostics` reports it. */
interface DiagnosticsErrorFixture {
  at: string;
  level: string;
  logger: string;
  message: string;
}

/**
 * The payload's error ring: 60 warnings, two errors and one critical, so the tab's 50-record
 * window and its level filter both have something to prove. The newest records are last, exactly
 * as the sidecar keeps them.
 */
function sampleDiagnosticsErrors(): DiagnosticsErrorFixture[] {
  const warnings: DiagnosticsErrorFixture[] = Array.from({ length: 60 }, (_, index) => ({
    at: "2026-10-30T10:00:00Z",
    level: "WARNING",
    logger: "allice_core.voice",
    message: `warning ${index + 1}`,
  }));
  return [
    ...warnings,
    {
      at: "2026-10-30T10:01:00Z",
      level: "ERROR",
      logger: "allice_core.memory",
      message: "error A",
    },
    {
      at: "2026-10-30T10:02:00Z",
      level: "ERROR",
      logger: "allice_core.control",
      message: "error B",
    },
    {
      at: "2026-10-30T10:03:00Z",
      level: "CRITICAL",
      logger: "allice_core.main",
      message: "critical C",
    },
  ];
}

/** What the sidecar answers for `GET /diagnostics`, in the shape the route builds. */
function sampleDiagnostics(): unknown {
  return {
    sidecar: { version: "0.1.0", pid: 4242, port: 41234 },
    voice: { state: "ready", detail: null, facts: { mode: "ready", sttDevice: "cuda" } },
    memory: { state: "ready", detail: null, facts: { facts: "3", episodes: "1" } },
    control: {
      state: "off",
      detail: "computer control is switched off",
      facts: { uia: "available" },
    },
    vision: {
      state: "off",
      detail: "the webcam is switched off in Settings",
      facts: { cameraActive: "false" },
    },
    models: {
      chat: "mimo-v2.6-flash",
      vision: "mimo-v2.6-flash",
      utility: "mimo-v2.6-flash",
    },
    gpu: {
      available: true,
      name: "NVIDIA GeForce RTX 3060",
      totalMb: 12288,
      usedMb: 654,
      detail: "nvidia-smi answered in 31 ms",
    },
    endpoint: {
      state: "unknown",
      detail: "the model endpoint has not been checked in this session",
      status: null,
      url: "https://opencode.ai/inference/go/v1/models",
      checkedAt: null,
      models: null,
    },
    errors: sampleDiagnosticsErrors(),
  };
}

/** The mutable registry the stub answers from, so a write is visible to the next read. */
const autostartState: AutostartFixture = {
  enabled: false,
  command: null,
  available: true,
  detail: null,
};

/** Every `POST /diagnostics/endpoint` the tab made, so "no polling" is assertable. */
const endpointCalls: string[] = [];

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
        case "key_status":
          return options.keyPresent === true;
        case "get_sidecar_port":
          return options.sidecarPort === undefined ? 41234 : options.sidecarPort;
        case "apply_voice_hotkey":
          if (options.refuseHotkey === true) {
            throw "Ctrl+Shift+Space is already registered by another application";
          }
          return options.appliedHotkey ?? "Ctrl+Shift+Space";
        case "autostart_get":
          if (options.autostartUnreadable === true) {
            throw new Error("the sign-in key could not be opened for reading: Access is denied.");
          }
          return { ...autostartState };
        case "autostart_set": {
          if (options.refuseAutostart === true) {
            throw new Error("Windows refused the sign-in entry: Access is denied.");
          }
          const enabled = args.enabled === true;
          autostartState.enabled = enabled;
          autostartState.command = enabled ? '"C:\\Program Files\\Allice\\Allice.exe"' : null;
          return { ...autostartState };
        }
        case "plugin:store|load":
          return 1;
        case "plugin:store|get":
          return [undefined, false];
        case "plugin:store|set":
        case "plugin:store|save":
          return null;
        case "plugin:window|available_monitors":
          if (options.monitorsReject === true) {
            throw new Error("window plugin unavailable");
          }
          return options.monitors ?? SAMPLE_MONITORS;
        case "plugin:event|emit_to":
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

/** Mutable responses for the loopback stub; ``mount`` replaces them per test. */
const fetchResponses: { devices: unknown; status: unknown; voices: unknown } = {
  devices: SAMPLE_DEVICES,
  status: SAMPLE_VOICE_STATUS,
  voices: SAMPLE_VOICES,
};

const realFetch = globalThis.fetch;

/** Every request the Skills client made, so a test can assert the body it posted. */
interface SkillCall {
  readonly url: string;
  readonly method: string;
  readonly body: string | null;
}

const skillsCalls: SkillCall[] = [];

/** What the sidecar answers for this mount's `GET /diagnostics`. */
let diagnosticsPayload: unknown = sampleDiagnostics();

function installFetchStub(options: StubOptions): void {
  fetchResponses.devices = options.audioDevices ?? SAMPLE_DEVICES;
  fetchResponses.status = options.voiceStatus ?? SAMPLE_VOICE_STATUS;
  fetchResponses.voices = options.voiceCatalog ?? SAMPLE_VOICES;
  memoryState.available = options.memoryAvailable ?? true;
  memoryState.detail = options.memoryDetail ?? null;
  memoryState.enabled = options.memoryEnabled ?? true;
  memoryState.facts = (options.memoryFacts ?? [SAMPLE_FACT]).map((fact) => ({ ...fact }));
  memoryState.episodes = (options.memoryEpisodes ?? [SAMPLE_EPISODE]).map((episode) => ({
    ...episode,
  }));
  skillsState.available = options.skillsAvailable ?? true;
  skillsState.detail = options.skillsDetail ?? null;
  skillsState.runner = options.skillsRunner ?? false;
  skillsState.skills = (options.skills ?? [SAMPLE_SKILL, SAMPLE_QUARANTINED]).map((skill) => ({
    ...skill,
    capabilities: [...skill.capabilities],
  }));
  skillsCalls.length = 0;
  diagnosticsPayload = options.diagnostics ?? sampleDiagnostics();
  endpointCalls.length = 0;
  const autostart = options.autostart ?? {
    enabled: false,
    command: null,
    available: true,
    detail: null,
  };
  autostartState.enabled = autostart.enabled;
  autostartState.command = autostart.command;
  autostartState.available = autostart.available;
  autostartState.detail = autostart.detail;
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
  session: Awaited<ReturnType<typeof openSettingsSession>>;
}> {
  const calls = installTauriStub(options);
  installFetchStub(options);
  const session = await openSettingsSession();
  const root = document.getElementById("settings-root");
  if (root === null) {
    throw new Error("test setup lost #settings-root");
  }
  renderSettingsShell(root, session);
  return { root, calls, session };
}

/**
 * One loopback stub for the whole file: the Voice tab loads devices fire-and-forget, so a
 * per-test stub could be restored while a response was still in flight and the real `fetch`
 * would then attempt a socket. Nothing in this file may touch the network.
 */
beforeAll(() => {
  globalThis.fetch = (async (input: string | URL | Request, init?: RequestInit) => {
    const url = typeof input === "string" ? input : String(input);
    if (url.endsWith("/voice/preview")) {
      const request = JSON.parse(String(init?.body ?? "{}")) as { voice?: string };
      return {
        ok: true,
        status: 200,
        json: async () => ({ voice: request.voice ?? "", language: "en-us", note: null }),
      };
    }
    if (url.includes("/memory/")) {
      const body = memoryResponse(url, init?.method ?? "GET", String(init?.body ?? ""));
      return {
        ok: body !== null,
        status: body !== null ? 200 : 404,
        json: async () => body,
      };
    }
    if (url.includes("/skills")) {
      const reply = skillsResponse(url, init?.method ?? "GET", String(init?.body ?? ""));
      skillsCalls.push({
        url,
        method: init?.method ?? "GET",
        body: init?.body === undefined ? null : String(init.body),
      });
      return {
        ok: reply !== null && reply.status < 400,
        status: reply?.status ?? 404,
        json: async () => reply?.body ?? null,
      };
    }
    if (url.includes("/diagnostics")) {
      if (url.endsWith("/diagnostics/endpoint")) {
        endpointCalls.push(url);
        return {
          ok: true,
          status: 200,
          json: async () => ({
            state: "ok",
            detail: "GET https://opencode.ai/inference/go/v1/models answered HTTP 200 in 142 ms",
            status: 200,
            url: "https://opencode.ai/inference/go/v1/models",
            checkedAt: "2026-10-30T10:05:00Z",
            models: 38,
          }),
        };
      }
      return { ok: true, status: 200, json: async () => diagnosticsPayload };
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
      "Voice",
      "Avatar",
      "Memory",
      "Skills",
      "Permissions",
      "Diagnostics",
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

  it("opens the real Skills panel instead of the placeholder", async () => {
    const { root } = await mount();
    const skillsTab = root.querySelectorAll<HTMLElement>('[role="tab"]')[4];
    skillsTab?.click();

    const panel = root.querySelector("#settings-panel");
    expect(panel?.getAttribute("aria-labelledby")).toBe("tab-skills");
    expect(skillsTab?.getAttribute("aria-selected")).toBe("true");
    expect(panel?.textContent).not.toContain(PLACEHOLDER_MESSAGE);
    expect(root.querySelector("#skills-status")).not.toBeNull();
    expect(root.querySelector("#skills-list")).not.toBeNull();
    expect(root.querySelector<HTMLButtonElement>("#skills-reveal")).not.toBeNull();
  });

  it("opens the real Permissions panel instead of the placeholder", async () => {
    const { root } = await mount();
    const permissionsTab = root.querySelectorAll<HTMLElement>('[role="tab"]')[5];
    permissionsTab?.click();

    const panel = root.querySelector("#settings-panel");
    expect(panel?.getAttribute("aria-labelledby")).toBe("tab-permissions");
    expect(permissionsTab?.getAttribute("aria-selected")).toBe("true");
    expect(panel?.textContent).not.toContain(PLACEHOLDER_MESSAGE);
    for (const id of [
      "permission-computer-control",
      "permission-screen-capture",
      "permission-webcam",
      "permission-grounding",
      "permission-web-search",
      "permission-destructive-always-confirm",
    ]) {
      expect(root.querySelector<HTMLInputElement>(`#${id}`)).not.toBeNull();
    }
  });

  it("opens the real Memory panel instead of the placeholder", async () => {
    const { root } = await mount();
    const memoryTab = root.querySelectorAll<HTMLElement>('[role="tab"]')[3];
    memoryTab?.click();

    const panel = root.querySelector("#settings-panel");
    expect(panel?.getAttribute("aria-labelledby")).toBe("tab-memory");
    expect(memoryTab?.getAttribute("aria-selected")).toBe("true");
    expect(panel?.textContent).not.toContain(PLACEHOLDER_MESSAGE);
    expect(panel?.textContent).toContain("Memory");
    expect(root.querySelector<HTMLInputElement>("#memory-enabled")).not.toBeNull();
    expect(root.querySelector<HTMLInputElement>("#memory-search")).not.toBeNull();
    expect(root.querySelector<HTMLButtonElement>("#memory-reset")).not.toBeNull();
  });
});

describe("memory tab", () => {
  async function openMemory(options: StubOptions = { settings: defaultSettings() }): Promise<{
    root: HTMLElement;
    session: Awaited<ReturnType<typeof openSettingsSession>>;
  }> {
    const { root, session } = await mount(options);
    root.querySelectorAll<HTMLElement>('[role="tab"]')[3]?.click();
    return { root, session };
  }

  it("ships with the switch on and says what is stored locally", async () => {
    const { root } = await openMemory();

    const toggle = root.querySelector<HTMLInputElement>("#memory-enabled");
    expect(toggle?.checked).toBe(true);
    const panel = root.querySelector("#settings-panel")?.textContent ?? "";
    expect(panel).toContain("Remember our conversations");
    expect(panel).toContain("one database on this PC");
    expect(panel).toContain("stops the storing, the learning and the recall");
  });

  it("lists the stored facts and sessions with their dates", async () => {
    const { root } = await openMemory();

    await waitFor(
      () =>
        root.querySelector("#memory-fact-list")?.textContent?.includes("Se llama Luis") === true,
      "the fact list",
    );
    const panel = root.querySelector("#settings-panel")?.textContent ?? "";
    expect(panel).toContain("Se llama Luis y vive en Madrid.");
    expect(panel).toContain("Se presentó y pidió el estado del proyecto.");
    expect(panel).toContain("Learned");
  });

  it("searches facts and sessions through the sidecar", async () => {
    const { root } = await openMemory();
    await waitFor(
      () =>
        root.querySelector("#memory-fact-list")?.textContent?.includes("Se llama Luis") === true,
      "the fact list",
    );

    const search = root.querySelector<HTMLInputElement>("#memory-search");
    if (search !== null) {
      search.value = "madrid";
    }
    root.querySelector<HTMLButtonElement>("#memory-search-run")?.click();

    await waitFor(
      () => root.querySelector("#memory-results-note")?.textContent?.includes("madrid") === true,
      "the search note",
    );
    expect(root.querySelector("#memory-fact-list")?.textContent).toContain("Se llama Luis");
    expect(root.querySelector("#memory-episode-list")?.textContent).not.toContain("Se presentó");
  });

  it("edits a fact in place", async () => {
    const { root } = await openMemory();
    await waitFor(
      () =>
        root.querySelector("#memory-fact-list")?.textContent?.includes("Se llama Luis") === true,
      "the fact list",
    );

    const edit = Array.from(
      root.querySelectorAll<HTMLButtonElement>("#memory-fact-list button"),
    ).find((button) => button.textContent === "Edit");
    edit?.click();

    const field = root.querySelector<HTMLInputElement>("#memory-edit-7");
    expect(field).not.toBeNull();
    if (field !== null) {
      field.value = "Se llama Luis y vive en Barcelona.";
    }
    const save = Array.from(
      root.querySelectorAll<HTMLButtonElement>("#memory-fact-list button"),
    ).find((button) => button.textContent === "Save");
    save?.click();

    await waitFor(
      () => root.querySelector("#memory-fact-list")?.textContent?.includes("Barcelona") === true,
      "the edited fact",
    );
  });

  it("forgets one fact and leaves the others alone", async () => {
    const { root } = await openMemory({
      settings: defaultSettings(),
      memoryFacts: [SAMPLE_FACT, { ...SAMPLE_FACT, id: 8, text: "Odia el café." }],
    });
    await waitFor(
      () => root.querySelector("#memory-fact-list")?.textContent?.includes("Odia el café") === true,
      "both facts",
    );

    const forget = root
      .querySelector('[data-fact-id="8"]')
      ?.querySelector<HTMLButtonElement>("button");
    forget?.click();

    await waitFor(
      () =>
        root.querySelector("#memory-fact-list")?.textContent?.includes("Odia el café") === false,
      "the forgotten fact to disappear",
    );
    expect(root.querySelector("#memory-fact-list")?.textContent).toContain("Se llama Luis");
  });

  it("keeps the reset disabled until FORGET is typed, then erases everything", async () => {
    const { root } = await openMemory();
    await waitFor(
      () =>
        root.querySelector("#memory-fact-list")?.textContent?.includes("Se llama Luis") === true,
      "the fact list",
    );

    const button = root.querySelector<HTMLButtonElement>("#memory-reset");
    const field = root.querySelector<HTMLInputElement>("#memory-reset-confirm");
    expect(button?.disabled).toBe(true);

    if (field !== null) {
      field.value = "forget";
      field.dispatchEvent(new Event("input"));
    }
    expect(button?.disabled).toBe(true);

    if (field !== null) {
      field.value = "FORGET";
      field.dispatchEvent(new Event("input"));
    }
    expect(button?.disabled).toBe(false);

    button?.click();
    await waitFor(
      () =>
        root.querySelector("#memory-fact-list")?.textContent?.includes("No facts to show.") ===
        true,
      "the emptied list",
    );
  });

  it("draws an unavailable engine as data instead of failing", async () => {
    const { root } = await openMemory({
      settings: defaultSettings(),
      memoryAvailable: false,
      memoryDetail: "the memory database could not be read",
      memoryFacts: [],
      memoryEpisodes: [],
    });

    await waitFor(
      () => root.querySelector("#memory-status")?.textContent?.includes("not available") === true,
      "the unavailable note",
    );
    const panel = root.querySelector("#settings-panel")?.textContent ?? "";
    expect(panel).toContain("the memory database could not be read");
    expect(panel).toContain("Nothing is sent anywhere.");
  });

  it("persists the switch through the settings document, never the sidecar", async () => {
    const { root, session } = await openMemory();

    const toggle = root.querySelector<HTMLInputElement>("#memory-enabled");
    if (toggle !== null) {
      toggle.checked = false;
      toggle.dispatchEvent(new Event("change"));
    }

    await waitFor(() => session.settings.memory.enabled === false, "the persisted switch");
    // The document is what the sidecar reads at boot; the Memory routes are not settings writers.
    expect(settingsDocument(session.settings).memory).toEqual({ enabled: false });
  });
});

describe("skills tab", () => {
  async function openSkills(
    options: StubOptions = { settings: defaultSettings() },
  ): Promise<{ root: HTMLElement; session: Awaited<ReturnType<typeof openSettingsSession>> }> {
    const { root, session } = await mount(options);
    root.querySelectorAll<HTMLElement>('[role="tab"]')[4]?.click();
    await waitFor(
      () =>
        (root.querySelector("#skills-status")?.textContent ?? "").startsWith("Checking") === false,
      "the skills library answer",
    );
    return { root, session };
  }

  function row(root: ParentNode, name: string): HTMLElement | null {
    return root.querySelector<HTMLElement>(`.skill[data-skill-name="${name}"]`);
  }

  function actionsIn(element: Element | null): string[] {
    return Array.from(element?.querySelectorAll("[data-action]") ?? []).map(
      (button) => button.getAttribute("data-action") ?? "",
    );
  }

  it("lists each skill with its trust, capabilities, folder and last run", async () => {
    const { root } = await openSkills();

    const draft = row(root, "note-writer");
    expect(draft?.textContent).toContain("Writes one note into the notes folder.");
    expect(draft?.textContent).toContain("Draft");
    expect(draft?.textContent).toContain("Capabilities: fs.write, uia.read");
    expect(draft?.textContent).toContain("Never run.");
    expect(draft?.textContent).toContain(`Folder: ${SKILLS_ROOT}\\note-writer`);
    expect(draft?.textContent).toContain("Script: ");

    const burned = row(root, "burned");
    expect(burned?.textContent).toContain("Last run");
    expect(burned?.textContent).toContain("2 succeeded, 1 failed");
  });

  it("draws a quarantined skill in red and offers only a re-arm", async () => {
    const { root } = await openSkills();

    const burned = row(root, "burned");
    const badge = burned?.querySelector(".skill__trust--quarantined");
    expect(badge?.textContent).toBe("Quarantined");
    expect(actionsIn(burned)).toEqual(["rearm"]);
    expect(burned?.querySelector("[data-action='promote']")).toBeNull();
    expect(burned?.textContent).toContain("refuses to run");
  });

  it("shows the dry-run reason a quarantined skill was given", async () => {
    // GR-035 / node 8.2 (d): the scan quarantines a trusted skill whose proposal failed its dry
    // run; the tab must draw the reason beside the badge, not a bare "Quarantined".
    const { root } = await openSkills({
      settings: defaultSettings(),
      skills: [
        {
          ...SAMPLE_SKILL,
          trust: "quarantined",
          dryRunBlocked: true,
          blockedReason:
            "the dry run failed: AttributeError: 'NoneType' object has no attribute 'call'",
        },
      ],
    });

    const blocked = row(root, "note-writer")?.querySelector<HTMLElement>(".skill__blocked");
    expect(blocked?.textContent).toContain("Blocked by its dry run");
    expect(blocked?.textContent).toContain("AttributeError");
  });

  it("offers a trusted skill quarantine only — there is no Demote button", async () => {
    const { root } = await openSkills({
      settings: defaultSettings(),
      skills: [{ ...SAMPLE_SKILL, trust: "trusted" }],
    });

    expect(actionsIn(row(root, "note-writer"))).toEqual(["quarantine"]);
    expect(root.querySelector("#settings-panel")?.textContent).not.toContain("Demote");
  });

  it("promotes a draft through the sidecar and redraws the new level", async () => {
    const { root } = await openSkills();

    row(root, "note-writer")?.querySelector<HTMLButtonElement>("[data-action='promote']")?.click();

    await waitFor(
      () => row(root, "note-writer")?.querySelector(".skill__trust--reviewed") !== null,
      "the promoted badge",
    );
    const posted = skillsCalls.filter((call) => call.method === "POST");
    expect(posted.at(-1)?.url).toContain("/skills/note-writer/trust");
    expect(posted.at(-1)?.body).toBe(JSON.stringify({ trust: "reviewed" }));
    expect(actionsIn(row(root, "note-writer"))).toEqual(["promote", "quarantine"]);
    expect(document.querySelector(".toast--success")?.textContent).toContain(
      "note-writer is now reviewed.",
    );
  });

  it("re-arms a quarantined skill with the dedicated action", async () => {
    const { root } = await openSkills();

    row(root, "burned")?.querySelector<HTMLButtonElement>("[data-action='rearm']")?.click();

    await waitFor(
      () => row(root, "burned")?.querySelector(".skill__trust--draft") !== null,
      "the re-armed badge",
    );
    const posted = skillsCalls.filter((call) => call.method === "POST");
    expect(posted.at(-1)?.url).toContain("/skills/burned/rearm");
    // The re-armed skill offers the ordinary ladder again.
    expect(actionsIn(row(root, "burned"))).toEqual(["promote", "quarantine"]);
  });

  it("opens the skills folder and shows the path it was given", async () => {
    const { root } = await openSkills();

    root.querySelector<HTMLButtonElement>("#skills-reveal")?.click();

    await waitFor(
      () =>
        document.querySelector(".toast--success")?.textContent?.includes("skills folder") === true,
      "the reveal confirmation",
    );
    expect(root.querySelector("#skills-root")?.textContent).toBe(SKILLS_ROOT);
    expect(skillsCalls.some((call) => call.url.endsWith("/skills/reveal"))).toBe(true);
  });

  it("draws an unavailable library as data and offers no trust controls", async () => {
    const { root } = await openSkills({
      settings: defaultSettings(),
      skillsAvailable: false,
      skillsDetail: "the memory database is not open in this process",
      skills: [],
    });

    const panel = root.querySelector("#settings-panel")?.textContent ?? "";
    expect(root.querySelector("#skills-status")?.textContent).toContain("unavailable");
    expect(panel).toContain("the memory database is not open in this process");
    expect(panel).toContain("Nothing to show until the skills library is back.");
    expect(root.querySelectorAll("[data-action]")).toHaveLength(0);
    // Refresh stays live: the library can come back without restarting the window.
    expect(root.querySelector<HTMLButtonElement>("#skills-refresh")?.disabled).toBe(false);
  });

  it("says running is not available in this session and disables Run Now with the reason", async () => {
    const { root } = await openSkills();

    expect(root.querySelector("#skills-runner")?.textContent).toContain(
      "not available in this session",
    );
    // The button is drawn so the person can see *why* it is off, and it cannot be clicked.
    const run = row(root, "note-writer")?.querySelector<HTMLButtonElement>(
      "[data-run='note-writer']",
    );
    expect(run?.textContent).toBe("Run Now");
    expect(run?.disabled).toBe(true);
    expect(run?.title).toContain("no skill runner");
    expect(row(root, "note-writer")?.textContent).toContain("Run Now is off:");
    expect(skillsCalls.some((call) => call.url.endsWith("/run"))).toBe(false);
  });

  it("starts a run from Run Now and names the task it started", async () => {
    const { root } = await openSkills({
      settings: defaultSettings(),
      skillsRunner: true,
      skills: [{ ...SAMPLE_SKILL, trust: "trusted" }],
    });

    const run = row(root, "note-writer")?.querySelector<HTMLButtonElement>(
      "[data-run='note-writer']",
    );
    expect(run?.disabled).toBe(false);
    run?.click();

    await waitFor(
      () => document.querySelector(".toast--success")?.textContent?.includes("task panel") === true,
      "the run notice",
    );
    const posted = skillsCalls.filter((call) => call.method === "POST");
    expect(posted.at(-1)?.url).toContain("/skills/note-writer/run");
  });

  it("draws a quarantined skill's Run Now disabled, because the ladder refuses that run", async () => {
    const { root } = await openSkills({
      settings: defaultSettings(),
      skillsRunner: true,
    });

    const run = row(root, "burned")?.querySelector<HTMLButtonElement>("[data-run='burned']");
    expect(run?.disabled).toBe(true);
    expect(run?.title).toContain("re-arm");
    expect(row(root, "burned")?.textContent).toContain("Run Now is off:");
  });
});

describe("permissions tab", () => {
  async function openPermissions(options: StubOptions = { settings: defaultSettings() }): Promise<{
    root: HTMLElement;
    session: Awaited<ReturnType<typeof openSettingsSession>>;
    calls: Invocation[];
  }> {
    const { root, session, calls } = await mount(options);
    root.querySelectorAll<HTMLElement>('[role="tab"]')[5]?.click();
    return { root, session, calls };
  }

  function permissionWrites(calls: Invocation[]): Invocation[] {
    return calls.filter(
      (call) => call.cmd === "plugin:store|set" && call.args.key === "permissions",
    );
  }

  it("draws the six switches with the document's values and honest copy", async () => {
    const settings = defaultSettings();
    settings.permissions.computerControl = true;
    settings.permissions.grounding = true;
    const { root } = await openPermissions({ settings });

    expect(root.querySelector<HTMLInputElement>("#permission-computer-control")?.checked).toBe(
      true,
    );
    expect(root.querySelector<HTMLInputElement>("#permission-screen-capture")?.checked).toBe(false);
    expect(root.querySelector<HTMLInputElement>("#permission-webcam")?.checked).toBe(false);
    expect(root.querySelector<HTMLInputElement>("#permission-grounding")?.checked).toBe(true);
    // Two of the six switches ship on: web search and destructive-always-confirm.
    expect(root.querySelector<HTMLInputElement>("#permission-web-search")?.checked).toBe(true);
    expect(
      root.querySelector<HTMLInputElement>("#permission-destructive-always-confirm")?.checked,
    ).toBe(true);

    const panel = root.querySelector("#settings-panel")?.textContent ?? "";
    for (const label of [
      "Computer control",
      "Screen capture",
      "Webcam",
      "Vision grounding",
      "Web search",
      "Always confirm destructive actions",
    ]) {
      expect(panel).toContain(label);
    }
    expect(panel).toContain("one vision-model request");
    expect(panel).toContain("Off by default");
    expect(panel).toContain("Irreversible actions");
    // The web-search row states its own key requirement and what happens without it.
    expect(panel).toContain("EXA_API_KEY");
    expect(panel).toContain("answers without web context");
    // The two honest limits: the webcam switch only covers the camera and never opens it on its
    // own, and the destructive switch does not cover irreversible actions.
    expect(panel).toContain("only for that request and released as soon as it is done");
    expect(panel).toContain("ignore this switch");
  });

  it("says computer control gates actions and that the camera has its own switch", async () => {
    const { root } = await openPermissions();
    const state = root.querySelector("#permissions-state");
    expect(state?.textContent).toContain("Computer control is off");
    expect(state?.textContent).toContain(
      "Nothing is clicked, typed, captured from the screen or run on this machine",
    );
    // GR-030: the camera is not behind this switch, so the old "the switches below stay inert"
    // sentence is a lie about a live row — this assertion is what keeps it from coming back.
    expect(state?.textContent).not.toContain("inert");
    expect(state?.textContent).toContain("The camera is the exception");
    expect(state?.textContent).toContain("every camera request is refused");
    // Web search is the second switch that is not behind computer control, and says so.
    expect(state?.textContent).toContain("Web search is also its own switch");

    const master = root.querySelector<HTMLInputElement>("#permission-computer-control");
    if (master !== null) {
      master.checked = true;
      master.dispatchEvent(new Event("change", { bubbles: true }));
    }

    await waitFor(
      () =>
        root
          .querySelector("#permissions-state")
          ?.textContent?.startsWith("Computer control is on") === true,
      "the state line",
    );
    expect(root.querySelector("#permissions-state")?.textContent).toContain(
      "irreversible ones always ask",
    );
  });

  it("says the camera still works with computer control off when its own switch is on", async () => {
    const settings = defaultSettings();
    settings.permissions.webcam = true;
    const { root } = await openPermissions({ settings });

    const state = root.querySelector("#permissions-state")?.textContent ?? "";
    expect(state).toContain("Computer control is off");
    expect(state).toContain("its own switch is on");
    expect(state).toContain("still works when you ask for one");
    expect(state).not.toContain("inert");
    expect(state).not.toContain("cannot click");
  });

  it("writes one whole document when a switch is toggled", async () => {
    const { root, session, calls } = await openPermissions();

    const grounding = root.querySelector<HTMLInputElement>("#permission-grounding");
    if (grounding !== null) {
      grounding.checked = true;
      grounding.dispatchEvent(new Event("change", { bubbles: true }));
    }

    await waitFor(() => permissionWrites(calls).length === 1, "the permissions write");

    // The whole document, not a patch: every section is written before the single save.
    expect(permissionWrites(calls)[0]?.args.value).toEqual({
      computerControl: false,
      screenCapture: false,
      webcam: false,
      destructiveAlwaysConfirm: true,
      grounding: true,
      webSearch: true,
    });
    expect(calls.filter((call) => call.cmd === "plugin:store|save")).toHaveLength(1);
    expect(session.settings.permissions.grounding).toBe(true);
    // The other sections are untouched by the switch.
    expect(settingsDocument(session.settings).models).toEqual(defaultSettings().models);
  });

  it("writes the web-search switch off from its row, and back on again", async () => {
    const { root, session, calls } = await openPermissions();

    const webSearch = root.querySelector<HTMLInputElement>("#permission-web-search");
    expect(webSearch?.checked).toBe(true);
    if (webSearch !== null) {
      webSearch.checked = false;
      webSearch.dispatchEvent(new Event("change", { bubbles: true }));
    }

    await waitFor(() => permissionWrites(calls).length === 1, "the permissions write");
    expect(permissionWrites(calls)[0]?.args.value).toMatchObject({ webSearch: false });
    expect(session.settings.permissions.webSearch).toBe(false);
    expect(document.querySelector(".toast--success")?.textContent).toContain(
      "Web search is now off",
    );

    // The reload path: what was written is fed back through the parse the next launch performs.
    const written = {
      ...settingsDocument(defaultSettings()),
      permissions: permissionWrites(calls)[0]?.args.value as Settings["permissions"],
    };
    const reloaded = parseSettingsDocument(JSON.stringify(written));
    expect(reloaded.kind).toBe("ok");
    if (reloaded.kind !== "ok") {
      return;
    }
    expect(reloaded.settings.permissions.webSearch).toBe(false);
  });

  it("rolls the switch back and reports the failure when the write is rejected", async () => {
    const { root, session } = await openPermissions();
    const internals = (window as unknown as { __TAURI_INTERNALS__: { invoke: unknown } })
      .__TAURI_INTERNALS__;
    internals.invoke = async (cmd: string) => {
      if (cmd === "plugin:store|set") {
        throw new Error("disk full");
      }
      return null;
    };

    const webcam = root.querySelector<HTMLInputElement>("#permission-webcam");
    if (webcam !== null) {
      webcam.checked = true;
      webcam.dispatchEvent(new Event("change", { bubbles: true }));
    }

    await waitFor(() => document.querySelector(".toast--error") !== null, "error toast");
    expect(document.querySelector(".toast--error")?.textContent).toContain("disk full");
    expect(document.querySelector(".toast--error")?.textContent).toContain("switch is unchanged");
    // The widget shows what is on disk, not what was clicked.
    expect(root.querySelector<HTMLInputElement>("#permission-webcam")?.checked).toBe(false);
    expect(session.settings.permissions.webcam).toBe(false);
  });

  it("re-reads grounding true when the written document is loaded again", async () => {
    // The manual check the branch gate asks for (quit, reopen), simulated at the document level:
    // what the store wrote is fed back through the same parse the next launch performs.
    const { root, calls } = await openPermissions();
    const grounding = root.querySelector<HTMLInputElement>("#permission-grounding");
    if (grounding !== null) {
      grounding.checked = true;
      grounding.dispatchEvent(new Event("change", { bubbles: true }));
    }
    await waitFor(() => permissionWrites(calls).length === 1, "the permissions write");

    const written = {
      ...settingsDocument(defaultSettings()),
      permissions: permissionWrites(calls)[0]?.args.value as Settings["permissions"],
    };
    const reloaded = parseSettingsDocument(JSON.stringify(written));
    expect(reloaded.kind).toBe("ok");
    if (reloaded.kind !== "ok") {
      return;
    }
    expect(reloaded.settings.permissions.grounding).toBe(true);

    // A fresh window over the reloaded document shows the switch on, with no extra write.
    const second = await mount({ settings: reloaded.settings });
    second.root.querySelectorAll<HTMLElement>('[role="tab"]')[5]?.click();
    expect(second.root.querySelector<HTMLInputElement>("#permission-grounding")?.checked).toBe(
      true,
    );
    expect(second.calls.some((call) => call.cmd === "plugin:store|save")).toBe(false);
  });
});

describe("subscription key status", () => {
  async function keyStatusNode(root: ParentNode): Promise<HTMLElement> {
    await waitFor(
      () => root.querySelector(`#${KEY_STATUS_ID}`)?.textContent !== "checking subscription key…",
      "key status",
    );
    const node = root.querySelector<HTMLElement>(`#${KEY_STATUS_ID}`);
    if (node === null) {
      throw new Error("key status element not rendered");
    }
    return node;
  }

  it("warns in amber when the key is not configured", async () => {
    const { root } = await mount({ settings: defaultSettings(), keyPresent: false });
    const node = await keyStatusNode(root);

    expect(node.className).toContain("key-status--missing");
    expect(node.className).not.toContain("key-status--present");
    // A key that is still to be configured is a warning, not a failure.
    expect(node.className).toContain("status--warning");
    expect(node.textContent).toContain("subscription key missing");
    expect(node.textContent).toContain("ALLICE_OPEN_CODE_SUBSCRIPTION_KEY");
  });

  it("confirms the key in green when it is present, without a value", async () => {
    const { root } = await mount({ settings: defaultSettings(), keyPresent: true });
    const node = await keyStatusNode(root);

    expect(node.className).toContain("key-status--present");
    expect(node.className).toContain("status--good");
    expect(node.textContent).toBe("subscription key detected");
  });

  it("asks the backend once per settings window", async () => {
    const { root, calls } = await mount({ settings: defaultSettings(), keyPresent: true });
    await keyStatusNode(root);

    expect(calls.filter((call) => call.cmd === "key_status")).toHaveLength(1);
  });
});

describe("models tab pickers", () => {
  it("lists the whole bundled catalog in all three pickers", async () => {
    const { root } = await mount();
    for (const role of ["chat", "vision", "utility"]) {
      const options = optionsOf(root, role).map((option) => option.value);
      expect(options).toEqual(DEFAULT_CATALOG.map((model) => model.id));
      expect(options).toHaveLength(24);
    }
    expect(root.textContent).toContain("Bundled default · 24 models");
  });

  it("shows the persisted selection in each picker", async () => {
    const settings = defaultSettings();
    settings.models = { chat: "kimi-k3.1-pro", vision: "grok-4.7", utility: "glm-5.3" };
    const { root } = await mount({ settings });

    expect(pickerValue(root, "chat")).toBe("kimi-k3.1-pro");
    expect(pickerValue(root, "vision")).toBe("grok-4.7");
    expect(pickerValue(root, "utility")).toBe("glm-5.3");
  });

  it("lists the synced catalog when one is cached", async () => {
    const settings = defaultSettings();
    settings.models = { chat: "glm-5.3", vision: "claude-haiku-5-5", utility: "glm-5.3" };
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

/**
 * The upgrade runs on the load path (node 2): `openSettingsSession()` is the settings window's
 * only document entry point, and the chat window calls `loadSettings()` at every app launch.
 */
describe("the one-shot model-default upgrade", () => {
  const LEGACY_TRIO = {
    chat: "glm-5.3-flash",
    vision: "gemini-4-argon-contributor",
    utility: "glm-5.3-flash",
  } as const;

  it("(c) rewrites a legacy trio in exactly one write at load", async () => {
    const settings = defaultSettings();
    settings.models = { ...LEGACY_TRIO };

    const { root, calls, session } = await mount({ settings });

    expect(calls.filter((call) => call.cmd === "plugin:store|save")).toHaveLength(1);
    const modelsWrites = calls.filter(
      (call) => call.cmd === "plugin:store|set" && call.args.key === "models",
    );
    expect(modelsWrites).toHaveLength(1);
    expect(modelsWrites[0]?.args.value).toEqual({
      chat: "mimo-v2.6-flash",
      vision: "mimo-v2.6-flash",
      utility: "mimo-v2.6-flash",
    });
    expect(session.settings.models).toEqual({
      chat: "mimo-v2.6-flash",
      vision: "mimo-v2.6-flash",
      utility: "mimo-v2.6-flash",
    });
    // The file existed and parsed, so the upgrade leaves `origin` alone.
    expect(session.origin).toBe("existing");
    expect(session.problem).toBeNull();
    for (const role of ["chat", "vision", "utility"]) {
      expect(pickerValue(root, role)).toBe("mimo-v2.6-flash");
    }
  });

  it("(d) writes nothing when a slot was customised, and returns the document unchanged", async () => {
    const settings = defaultSettings();
    settings.models = {
      chat: "kimi-k3.1-pro",
      vision: "gemini-4-argon-contributor",
      utility: "glm-5.3-flash",
    };

    const { root, calls, session } = await mount({ settings });

    expect(calls.some((call) => call.cmd === "plugin:store|save")).toBe(false);
    expect(calls.some((call) => call.cmd === "plugin:store|set")).toBe(false);
    // Every section survives the load identically, not only `models`.
    expect(session.settings).toEqual(normaliseSettings(settingsDocument(settings)));
    expect(pickerValue(root, "chat")).toBe("kimi-k3.1-pro");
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
      vision: "mimo-v2.6-flash",
      utility: "mimo-v2.6-flash",
    });
    // Every section is written before the single save: one atomic document, not a patch.
    expect(calls.filter((call) => call.cmd === "plugin:store|set")).toHaveLength(7);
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
    expect(select.value).toBe("mimo-v2.6-flash");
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
      expect(optionsOf(root, role)).toHaveLength(24);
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

  it("(c) clears the synced cache and returns the tab to the bundled default", async () => {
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
    const { root, calls } = await mount({ settings });

    const clear = root.querySelector<HTMLButtonElement>("#clear-catalog");
    expect(clear?.disabled).toBe(false);
    clear?.click();

    await waitFor(
      () => calls.some((call) => call.cmd === "plugin:store|set" && call.args.key === "opencode"),
      "the opencode write",
    );

    const opencodeWrite = calls.find(
      (call) => call.cmd === "plugin:store|set" && call.args.key === "opencode",
    );
    // The cache is dropped; the auto-sync preferences are not part of it.
    expect(opencodeWrite?.args.value).toEqual({
      catalog: { models: [], syncedAt: null, autoSync: true, autoSyncIntervalHours: 6 },
    });

    await waitFor(
      () => root.textContent?.includes("Bundled default · 24 models · never synced") === true,
      "the bundled-default status",
    );
    for (const role of ["chat", "vision", "utility"]) {
      const values = optionsOf(root, role).map((option) => option.value);
      expect(values).toEqual(DEFAULT_CATALOG.map((model) => model.id));
    }
    expect(root.querySelector<HTMLButtonElement>("#clear-catalog")?.disabled).toBe(true);
  });
});

describe("voice tab", () => {
  function openVoiceTab(root: ParentNode): void {
    root.querySelectorAll<HTMLElement>('[role="tab"]')[1]?.click();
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
    // A ready engine is green.
    expect(root.querySelector("#voice-engine-status")?.className).toContain("status--good");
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
    // An engine that has not answered yet is a warning to wait on, not a failure.
    expect(root.querySelector("#voice-engine-status")?.className).toContain("status--warning");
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

describe("avatar tab", () => {
  function openAvatarTab(root: ParentNode): void {
    root.querySelectorAll<HTMLElement>('[role="tab"]')[2]?.click();
  }

  /** The last `avatar` section written through the store. */
  function avatarWrite(calls: Invocation[]): Record<string, unknown> | undefined {
    const writes = calls.filter(
      (call) => call.cmd === "plugin:store|set" && call.args.key === "avatar",
    );
    return writes.at(-1)?.args.value as Record<string, unknown> | undefined;
  }

  /** The "re-read your config" signal addressed to the overlay, if one was sent. */
  function overlaySignal(calls: Invocation[]): Invocation | undefined {
    return calls.find((call) => call.cmd === "plugin:event|emit_to");
  }

  it("replaces the placeholder with exactly the four planned controls", async () => {
    const { root } = await mount();
    openAvatarTab(root);

    const panel = root.querySelector("#settings-panel");
    expect(panel?.textContent).not.toContain(PLACEHOLDER_MESSAGE);
    // (i) the four documented ids — a model picker, a monitor picker and two sliders, no fifth
    // control (`avatar.enabled` deliberately has none).
    expect(root.querySelector("#avatar-model")).not.toBeNull();
    expect(root.querySelector("#avatar-monitor")).not.toBeNull();
    expect(root.querySelector("#avatar-scale")).not.toBeNull();
    expect(root.querySelector("#avatar-opacity")).not.toBeNull();
    expect(panel?.querySelectorAll("input, select")).toHaveLength(4);

    const scale = root.querySelector("#avatar-scale") as HTMLInputElement;
    expect(scale.type).toBe("range");
    expect(scale.min).toBe("0.1");
    expect(scale.max).toBe("10");
    expect(scale.step).toBe("0.05");
    const opacity = root.querySelector("#avatar-opacity") as HTMLInputElement;
    expect(opacity.type).toBe("range");
    expect(opacity.min).toBe("0");
    expect(opacity.max).toBe("1");
    expect(opacity.step).toBe("0.01");

    // A live readout next to each slider, showing the persisted values.
    expect(root.querySelector("#avatar-scale-value")?.textContent).toBe("1.00×");
    expect(root.querySelector("#avatar-opacity-value")?.textContent).toBe("100 %");

    // The panel still names this tab, and its rail button is the selected one.
    expect(panel?.getAttribute("aria-labelledby")).toBe("tab-avatar");
    expect(
      root.querySelectorAll<HTMLElement>('[role="tab"]')[2]?.getAttribute("aria-selected"),
    ).toBe("true");
  });

  it("shows the persisted model, monitor, scale and opacity", async () => {
    const settings = defaultSettings();
    settings.avatar.modelFile = "/models/allice/allice.model3.json";
    settings.avatar.monitor = "\\\\.\\DISPLAY2";
    settings.avatar.scale = 0.8;
    settings.avatar.opacity = 0.6;
    const { root } = await mount({ settings });
    openAvatarTab(root);

    expect((root.querySelector("#avatar-model") as HTMLSelectElement).value).toBe(
      "/models/allice/allice.model3.json",
    );
    expect((root.querySelector("#avatar-scale") as HTMLInputElement).value).toBe("0.8");
    expect(root.querySelector("#avatar-scale-value")?.textContent).toBe("0.80×");
    expect((root.querySelector("#avatar-opacity") as HTMLInputElement).value).toBe("0.6");
    expect(root.querySelector("#avatar-opacity-value")?.textContent).toBe("60 %");

    await waitFor(
      () =>
        (root.querySelector("#avatar-monitor-note")?.textContent ?? "").includes(
          "anchored to \\\\.\\DISPLAY2",
        ),
      "the anchored note",
    );
    expect((root.querySelector("#avatar-monitor") as HTMLSelectElement).value).toBe(
      "\\\\.\\DISPLAY2",
    );
  });

  it("writes the opacity immediately and pushes the new config to the overlay", async () => {
    const { root, calls } = await mount();
    openAvatarTab(root);

    const opacity = root.querySelector("#avatar-opacity") as HTMLInputElement;
    opacity.value = "0.5";
    opacity.dispatchEvent(new Event("input", { bubbles: true }));
    expect(root.querySelector("#avatar-opacity-value")?.textContent).toBe("50 %");
    opacity.dispatchEvent(new Event("change", { bubbles: true }));

    // (iii) the document carries the new value, with the rest of the section intact.
    await waitFor(() => avatarWrite(calls)?.opacity === 0.5, "avatar write");
    expect(avatarWrite(calls)).toMatchObject({
      opacity: 0.5,
      scale: 1,
      monitor: null,
      modelFile: null,
      // Still in the document, still untouched: no control writes it.
      enabled: false,
    });

    // (iv) the overlay is told to re-read `avatar_config`, and only after the write landed.
    await waitFor(() => overlaySignal(calls) !== undefined, "overlay signal");
    expect(overlaySignal(calls)?.args).toEqual({
      target: { kind: "AnyLabel", label: "overlay" },
      event: "allice://avatar-config",
      payload: "config",
    });
    const signal = calls.indexOf(overlaySignal(calls) as Invocation);
    const save = calls.findIndex((call) => call.cmd === "plugin:store|save");
    expect(save).toBeGreaterThanOrEqual(0);
    expect(signal).toBeGreaterThan(save);
  });

  it("lists the attached monitors and persists the choice, including the primary", async () => {
    const { root, calls } = await mount();
    openAvatarTab(root);

    await waitFor(
      () => (root.querySelector("#avatar-monitor") as HTMLSelectElement).options.length === 3,
      "monitor options",
    );
    const select = root.querySelector("#avatar-monitor") as HTMLSelectElement;
    expect(Array.from(select.options).map((option) => option.textContent)).toEqual([
      "Primary monitor",
      "\\\\.\\DISPLAY1 — 1920 × 1080",
      "\\\\.\\DISPLAY2 — 1920 × 1080",
    ]);

    select.value = "\\\\.\\DISPLAY2";
    select.dispatchEvent(new Event("change", { bubbles: true }));
    await waitFor(() => avatarWrite(calls)?.monitor === "\\\\.\\DISPLAY2", "monitor write");
    await waitFor(() => overlaySignal(calls) !== undefined, "overlay signal");
    await waitFor(
      () => (root.querySelector("#avatar-monitor-note")?.textContent ?? "").includes("DISPLAY2"),
      "the anchored note",
    );

    // The primary choice is stored as `null`, never as "".
    select.value = "";
    select.dispatchEvent(new Event("change", { bubbles: true }));
    await waitFor(() => avatarWrite(calls)?.monitor === null, "primary write");
    expect(root.querySelector("#avatar-monitor-note")?.textContent).toContain("primary monitor");
  });

  it("(v) shows a saved monitor that is gone once, and says the primary is in use", async () => {
    const settings = defaultSettings();
    settings.avatar.monitor = "\\\\.\\DISPLAY9";
    const { root } = await mount({ settings });
    openAvatarTab(root);

    await waitFor(
      () =>
        (root.querySelector("#avatar-monitor-note")?.textContent ?? "").includes(
          "is not connected",
        ),
      "the fallback note",
    );
    const select = root.querySelector("#avatar-monitor") as HTMLSelectElement;
    expect(select.value).toBe("\\\\.\\DISPLAY9");
    const stale = Array.from(select.options).filter((option) => option.value === "\\\\.\\DISPLAY9");
    expect(stale).toHaveLength(1);
    expect(stale[0]?.textContent).toBe("\\\\.\\DISPLAY9 (not connected)");
    expect(root.querySelector("#avatar-monitor-note")?.textContent).toContain("primary monitor");
  });

  it("keeps working when the monitor list cannot be read", async () => {
    const { root } = await mount({ settings: defaultSettings(), monitorsReject: true });
    openAvatarTab(root);

    await waitFor(
      () =>
        (root.querySelector("#avatar-monitor-note")?.textContent ?? "").includes(
          "Could not read the monitor list",
        ),
      "the failure note",
    );
    const select = root.querySelector("#avatar-monitor") as HTMLSelectElement;
    expect(select.options).toHaveLength(1);
    expect(select.options[0]?.textContent).toBe("Primary monitor");
    expect(root.querySelector("#avatar-monitor-note")?.textContent).toContain(
      "window plugin unavailable",
    );
    // The rest of the tab is untouched by the failure.
    expect(root.querySelector("#avatar-scale")).not.toBeNull();
    expect(root.querySelector("#avatar-opacity")).not.toBeNull();
  });

  it("persists a model choice", async () => {
    const { root, calls } = await mount();
    openAvatarTab(root);

    const model = root.querySelector("#avatar-model") as HTMLSelectElement;
    expect(model.value).toBe("/models/allice/allice.model3.json");
    model.dispatchEvent(new Event("change", { bubbles: true }));

    await waitFor(
      () => avatarWrite(calls)?.modelFile === "/models/allice/allice.model3.json",
      "model write",
    );
    await waitFor(() => overlaySignal(calls) !== undefined, "overlay signal");
  });

  it("rolls the slider back, says why, and sends nothing when the write fails", async () => {
    const { root, calls } = await mount();
    openAvatarTab(root);
    const internals = (window as unknown as { __TAURI_INTERNALS__: { invoke: unknown } })
      .__TAURI_INTERNALS__;
    internals.invoke = async (cmd: string, args: Record<string, unknown> = {}) => {
      calls.push({ cmd, args });
      if (cmd === "plugin:store|set") {
        throw new Error("disk full");
      }
      return null;
    };

    const scale = root.querySelector("#avatar-scale") as HTMLInputElement;
    scale.value = "2";
    scale.dispatchEvent(new Event("input", { bubbles: true }));
    expect(root.querySelector("#avatar-scale-value")?.textContent).toBe("2.00×");
    scale.dispatchEvent(new Event("change", { bubbles: true }));

    await waitFor(() => document.querySelector(".toast--error") !== null, "error toast");
    expect(document.querySelector(".toast--error")?.textContent).toContain("disk full");
    expect(scale.value).toBe("1");
    expect(root.querySelector("#avatar-scale-value")?.textContent).toBe("1.00×");
    // Nothing reached the overlay: the document it would re-read never changed.
    expect(overlaySignal(calls)).toBeUndefined();
  });
});

describe("diagnostics tab", () => {
  async function openDiagnostics(options: StubOptions = { settings: defaultSettings() }): Promise<{
    root: HTMLElement;
    calls: Invocation[];
  }> {
    const { root, calls } = await mount(options);
    root.querySelectorAll<HTMLElement>('[role="tab"]')[6]?.click();
    await waitFor(
      () =>
        (root.querySelector("#diagnostics-sidecar")?.textContent ?? "").includes("allice-core") ===
        true,
      "the diagnostics answer",
    );
    return { root, calls };
  }

  function levels(root: ParentNode): string[] {
    return Array.from(
      root.querySelectorAll<HTMLElement>("#diagnostics-error-list [data-level]"),
    ).map((row) => row.dataset.level ?? "");
  }

  it("renders the sidecar, the four features, the model slots and the GPU", async () => {
    const { root } = await openDiagnostics();

    expect(root.querySelector("#diagnostics-sidecar")?.textContent).toBe(
      "allice-core 0.1.0 · pid 4242 · port 41234",
    );
    expect(root.querySelector("#diagnostics-models")?.textContent).toContain(
      "chat: mimo-v2.6-flash",
    );
    expect(root.querySelectorAll("[data-subsystem]")).toHaveLength(4);
    expect(root.querySelector("#diagnostics-voice")?.textContent).toContain("Ready");
    expect(root.querySelector("#diagnostics-control")?.textContent).toContain(
      "computer control is switched off",
    );
    expect(root.querySelector("#diagnostics-gpu")?.textContent).toBe(
      "NVIDIA GeForce RTX 3060 · 654 / 12288 MB used",
    );
    // The endpoint is reported as unchecked, and the page opened without asking.
    expect(root.querySelector("#diagnostics-endpoint")?.textContent).toContain("Not checked");
    expect(endpointCalls).toHaveLength(0);
  });

  it("shows the newest 50 records, newest first, with a level filter", async () => {
    const { root } = await openDiagnostics();

    expect(levels(root)).toHaveLength(50);
    expect(root.querySelector("#diagnostics-error-count")?.textContent).toBe("50 of 63 shown");
    // Newest first: the critical record is the last one the sidecar kept.
    expect(root.querySelector("#diagnostics-error-list")?.textContent).toContain("critical C");
    expect(root.querySelector("#diagnostics-error-list")?.textContent).not.toContain("warning 1 ");

    const filter = root.querySelector<HTMLSelectElement>("#diagnostics-error-filter");
    if (filter !== null) {
      filter.value = "ERROR";
      filter.dispatchEvent(new Event("change"));
    }

    expect(levels(root)).toEqual(["CRITICAL", "ERROR", "ERROR"]);
    expect(root.querySelector("#diagnostics-error-count")?.textContent).toBe("3 of 63 shown");
  });

  it("copies the whole JSON document to the clipboard", async () => {
    const written: string[] = [];
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: {
        writeText: async (text: string) => {
          written.push(text);
        },
      },
    });
    const { root } = await openDiagnostics();

    root.querySelector<HTMLButtonElement>("#diagnostics-copy")?.click();

    await waitFor(() => written.length === 1, "the clipboard write");
    const copied = JSON.parse(written[0] ?? "{}") as {
      sidecar?: { pid?: number };
      errors?: unknown[];
      gpu?: { name?: string };
    };
    expect(copied.sidecar?.pid).toBe(4242);
    expect(copied.gpu?.name).toBe("NVIDIA GeForce RTX 3060");
    expect(copied.errors).toHaveLength(63);
    await waitFor(
      () => document.querySelector(".toast--success") !== null,
      "the copied confirmation",
    );
    expect(document.querySelector(".toast--success")?.textContent).toContain(
      "Diagnostics copied to the clipboard.",
    );
  });

  it("asks the model endpoint only when Check endpoint is pressed", async () => {
    const { root } = await openDiagnostics();
    expect(endpointCalls).toHaveLength(0);

    root.querySelector<HTMLButtonElement>("#diagnostics-endpoint-check")?.click();

    await waitFor(() => endpointCalls.length === 1, "the one endpoint check");
    await waitFor(
      () =>
        (root.querySelector("#diagnostics-endpoint")?.textContent ?? "").includes("HTTP 200") ===
        true,
      "the endpoint answer",
    );
    expect(root.querySelector("#diagnostics-endpoint")?.textContent).toContain("38 models");
    // One click, one request: the button cannot be held down into a poll.
    expect(endpointCalls).toHaveLength(1);
  });

  it("reflects the registry on open and writes the switch through the shell", async () => {
    const { root, calls } = await openDiagnostics({
      settings: defaultSettings(),
      autostart: {
        enabled: true,
        command: '"C:\\Program Files\\Allice\\Allice.exe"',
        available: true,
        detail: null,
      },
    });

    const toggle = root.querySelector<HTMLInputElement>("#autostart-enabled");
    expect(toggle?.checked).toBe(true);
    expect(toggle?.disabled).toBe(false);
    expect(root.querySelector("#autostart-command")?.textContent).toContain(
      '"C:\\Program Files\\Allice\\Allice.exe"',
    );
    expect(calls.filter((call) => call.cmd === "autostart_get")).toHaveLength(1);

    if (toggle !== null) {
      toggle.checked = false;
      toggle.dispatchEvent(new Event("change"));
    }

    await waitFor(() => calls.some((call) => call.cmd === "autostart_set"), "the autostart write");
    const write = calls.find((call) => call.cmd === "autostart_set");
    expect(write?.args).toEqual({ enabled: false });
    await waitFor(
      () =>
        root
          .querySelector("#autostart-state")
          ?.textContent?.includes("does not start with Windows") === true,
      "the removed state",
    );
    expect(toggle?.checked).toBe(false);
  });

  it("is disabled with the reason a development build gives", async () => {
    const reason =
      "This is a development build, so its executable is not the one the installer puts in place.";
    const { root, calls } = await openDiagnostics({
      settings: defaultSettings(),
      autostart: { enabled: false, command: null, available: false, detail: reason },
    });

    const toggle = root.querySelector<HTMLInputElement>("#autostart-enabled");
    expect(toggle?.disabled).toBe(true);
    expect(toggle?.getAttribute("title")).toContain(reason);
    expect(root.querySelector("#autostart-state")?.textContent).toBe(reason);
    // A disabled switch never writes.
    expect(calls.some((call) => call.cmd === "autostart_set")).toBe(false);
  });

  it("reports a refused write and leaves the switch where the registry says it is", async () => {
    const { root } = await openDiagnostics({
      settings: defaultSettings(),
      refuseAutostart: true,
      autostart: { enabled: false, command: null, available: true, detail: null },
    });

    const toggle = root.querySelector<HTMLInputElement>("#autostart-enabled");
    if (toggle !== null) {
      toggle.checked = true;
      toggle.dispatchEvent(new Event("change"));
    }

    await waitFor(() => document.querySelector(".toast--error") !== null, "the refusal toast");
    expect(document.querySelector(".toast--error")?.textContent).toContain("Access is denied.");
    // The registry still says off, so the checkbox does too.
    await waitFor(() => toggle?.checked === false, "the reverted switch");
    expect(toggle?.disabled).toBe(false);
  });

  it("draws an unreadable registry as a reason instead of an editable switch", async () => {
    const { root } = await openDiagnostics({
      settings: defaultSettings(),
      autostartUnreadable: true,
    });

    const toggle = root.querySelector<HTMLInputElement>("#autostart-enabled");
    expect(toggle?.disabled).toBe(true);
    expect(root.querySelector("#autostart-state")?.textContent).toContain(
      "could not be read (the sign-in key could not be opened",
    );
  });
});
