/**
 * Diagnostics tab: what this build is actually doing, in one document you can paste.
 *
 * Two halves, separated by who owns the state:
 *
 * 1. **The sidecar** answers `GET /diagnostics` — identity (version, pid, port), the four
 *    collaborators' states, the three model slots, the `nvidia-smi` probe and the bounded error
 *    ring — and `POST /diagnostics/endpoint` asks opencode-go **exactly once**. Nothing here polls:
 *    the read happens when the tab opens and when Reload is pressed, and the network check is only
 *    ever a click. That is deliberate — a settings window must not turn being opened into a request
 *    to a hosted model.
 * 2. **The shell** answers `autostart_get` / `autostart_set`, because the sign-in entry is a
 *    Windows registry value the Python sidecar has no business writing. The card reads the registry
 *    on open, writes through the command, and the command itself re-reads to confirm; a refusal
 *    leaves the switch where the registry says it is, never where the click said.
 *
 * "Copy diagnostics" puts the whole JSON on the clipboard — the payload *is* the artefact a support
 * conversation needs, so what is copied is the document the tab drew rather than a summary of it.
 * Where the webview has no clipboard API the tab degrades to a selected textarea and says so; it
 * never pretends to have copied something.
 *
 * Every sidecar answer is drawn as data (`state` + `detail`), including "not reachable": the tab
 * must be the place that still explains itself when the process it describes is the broken thing.
 */

import { h, messageOf, paintStatus, toast } from "../dom";
import type { SettingsSession } from "../session";

/** Rust command that reports the sidecar port (`null` while it is starting). */
export const SIDECAR_PORT_COMMAND = "get_sidecar_port";

/** The two Rust commands behind the Startup card. */
export const AUTOSTART_GET_COMMAND = "autostart_get";
export const AUTOSTART_SET_COMMAND = "autostart_set";

/** The two sidecar routes this tab reads. */
export const DIAGNOSTICS_PATH = "/diagnostics";
export const DIAGNOSTICS_ENDPOINT_PATH = "/diagnostics/endpoint";

/** How many of the ring's records the list shows. The payload carries up to 200. */
export const ERROR_LIMIT = 50;

/** The switch's label; exported so the DOM proof asserts the words a person reads. */
export const AUTOSTART_LABEL = "Start Allice when I sign in";

/** One subsystem block, in the shape `GET /diagnostics` reports. */
export interface DiagnosticsSubsystem {
  readonly state: string;
  readonly detail: string | null;
  readonly facts: Readonly<Record<string, string>>;
}

/** `gpu`: `nvidia-smi`'s answer, or why it could not be asked. */
export interface DiagnosticsGpu {
  readonly available: boolean;
  readonly name: string | null;
  readonly totalMb: number | null;
  readonly usedMb: number | null;
  readonly detail: string | null;
}

/** `endpoint`: the last model-endpoint check (`unknown` until one was made). */
export interface DiagnosticsEndpoint {
  readonly state: string;
  readonly detail: string | null;
  readonly status: number | null;
  readonly url: string;
  readonly checkedAt: string | null;
  readonly models: number | null;
}

/** One captured log record. */
export interface DiagnosticsError {
  readonly at: string;
  readonly level: string;
  readonly logger: string;
  readonly message: string;
}

/** The whole `GET /diagnostics` document. */
export interface DiagnosticsPayload {
  readonly sidecar: {
    readonly version: string;
    readonly pid: number;
    readonly port: number | null;
  };
  readonly voice: DiagnosticsSubsystem;
  readonly memory: DiagnosticsSubsystem;
  readonly control: DiagnosticsSubsystem;
  readonly vision: DiagnosticsSubsystem;
  readonly models: { readonly chat: string; readonly vision: string; readonly utility: string };
  readonly gpu: DiagnosticsGpu;
  readonly endpoint: DiagnosticsEndpoint;
  readonly errors: readonly DiagnosticsError[];
}

/** What `autostart_get`/`autostart_set` report. */
export interface AutostartState {
  readonly enabled: boolean;
  readonly command: string | null;
  readonly available: boolean;
  readonly detail: string | null;
}

/** The subset of `Response` the client needs, so tests can supply a stub. */
export interface DiagnosticsFetchResponse {
  readonly ok: boolean;
  readonly status: number;
  json(): Promise<unknown>;
}

/** The subset of `RequestInit` the client needs. */
export interface DiagnosticsFetchInit {
  readonly method?: string;
  readonly headers?: Readonly<Record<string, string>>;
  readonly cache?: RequestCache;
}

export type DiagnosticsFetchLike = (
  input: string,
  init?: DiagnosticsFetchInit,
) => Promise<DiagnosticsFetchResponse>;

/** The Tauri `invoke` seam. */
export type InvokeLike = <T>(command: string, args?: Record<string, unknown>) => Promise<T>;

/** Every collaborator is injectable, so the unit proof never opens a socket or a window. */
export interface DiagnosticsDeps {
  /** Resolves the sidecar port, or `null` while it is not up. */
  readonly discoverPort?: () => Promise<number | null>;
  readonly fetch?: DiagnosticsFetchLike;
  readonly invoke?: InvokeLike;
  /** Writes text to the clipboard; `false` when this webview has no clipboard API. */
  readonly writeClipboard?: (text: string) => Promise<boolean>;
}

/** One read: a payload, or the reason there is none. */
export type DiagnosticsRead =
  | { readonly ok: true; readonly payload: DiagnosticsPayload }
  | { readonly ok: false; readonly detail: string };

/** One endpoint check: the answer, or the reason the check itself failed. */
export type EndpointRead =
  | { readonly ok: true; readonly endpoint: DiagnosticsEndpoint }
  | { readonly ok: false; readonly detail: string };

/** One command answer: the state, or the reason it could not be had. */
export type AutostartRead =
  | { readonly ok: true; readonly state: AutostartState }
  | { readonly ok: false; readonly detail: string };

/** What the sidecar says when it cannot be reached at all. */
const OFFLINE_DETAIL = "the sidecar is not running yet";

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function textOf(value: unknown, fallback: string): string {
  return typeof value === "string" ? value : fallback;
}

function optionalText(value: unknown): string | null {
  return typeof value === "string" ? value : null;
}

function optionalNumber(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function factsOf(value: unknown): Record<string, string> {
  if (!isRecord(value)) {
    return {};
  }
  const facts: Record<string, string> = {};
  for (const [key, entry] of Object.entries(value)) {
    if (typeof entry === "string") {
      facts[key] = entry;
    } else if (typeof entry === "number" || typeof entry === "boolean") {
      facts[key] = String(entry);
    }
  }
  return facts;
}

/** Validates one subsystem block; an unreadable one becomes a stated reason, never a blank card. */
export function parseSubsystem(value: unknown, label: string): DiagnosticsSubsystem {
  if (!isRecord(value)) {
    return { state: "unknown", detail: `the ${label} block was not an object`, facts: {} };
  }
  return {
    state: textOf(value.state, "unknown"),
    detail: optionalText(value.detail),
    facts: factsOf(value.facts),
  };
}

/** Validates the `endpoint` block (the POST's body is the same shape). */
export function parseEndpoint(value: unknown): DiagnosticsEndpoint {
  const record = isRecord(value) ? value : {};
  return {
    state: textOf(record.state, "unknown"),
    detail: optionalText(record.detail),
    status: optionalNumber(record.status),
    url: textOf(record.url, ""),
    checkedAt: optionalText(record.checkedAt),
    models: optionalNumber(record.models),
  };
}

/** Validates `GET /diagnostics`; `null` when the answer is not that document. */
export function parseDiagnostics(value: unknown): DiagnosticsPayload | null {
  if (!isRecord(value) || !isRecord(value.sidecar)) {
    return null;
  }
  const models = isRecord(value.models) ? value.models : {};
  const gpu = isRecord(value.gpu) ? value.gpu : {};
  const errors = Array.isArray(value.errors)
    ? value.errors.filter(isRecord).map((entry) => ({
        at: textOf(entry.at, ""),
        level: textOf(entry.level, "ERROR"),
        logger: textOf(entry.logger, ""),
        message: textOf(entry.message, ""),
      }))
    : [];
  return {
    sidecar: {
      version: textOf(value.sidecar.version, "unknown"),
      pid: optionalNumber(value.sidecar.pid) ?? 0,
      port: optionalNumber(value.sidecar.port),
    },
    voice: parseSubsystem(value.voice, "voice"),
    memory: parseSubsystem(value.memory, "memory"),
    control: parseSubsystem(value.control, "control"),
    vision: parseSubsystem(value.vision, "vision"),
    models: {
      chat: textOf(models.chat, ""),
      vision: textOf(models.vision, ""),
      utility: textOf(models.utility, ""),
    },
    gpu: {
      available: gpu.available === true,
      name: optionalText(gpu.name),
      totalMb: optionalNumber(gpu.totalMb),
      usedMb: optionalNumber(gpu.usedMb),
      detail: optionalText(gpu.detail),
    },
    endpoint: parseEndpoint(value.endpoint),
    errors,
  };
}

/** Validates an `autostart_*` answer. */
export function parseAutostart(value: unknown): AutostartState {
  const record = isRecord(value) ? value : {};
  return {
    enabled: record.enabled === true,
    command: optionalText(record.command),
    available: record.available === true,
    detail: optionalText(record.detail),
  };
}

async function defaultDiscoverPort(): Promise<number | null> {
  try {
    const { invoke } = await import("@tauri-apps/api/core");
    const port = await invoke<number | null>(SIDECAR_PORT_COMMAND);
    return typeof port === "number" && Number.isInteger(port) && port > 0 ? port : null;
  } catch {
    return null;
  }
}

async function defaultFetch(
  input: string,
  init?: DiagnosticsFetchInit,
): Promise<DiagnosticsFetchResponse> {
  return await globalThis.fetch(input, init);
}

async function defaultInvoke<T>(command: string, args?: Record<string, unknown>): Promise<T> {
  const { invoke } = await import("@tauri-apps/api/core");
  return await invoke<T>(command, args);
}

/**
 * The real clipboard writer.
 *
 * The async Clipboard API is the only path this app has: no clipboard plugin is installed and none
 * is added for one button. `false` (rather than a throw) is the answer when the webview has no
 * `navigator.clipboard`, which is what the tab turns into "select this and press Ctrl+C".
 */
async function defaultWriteClipboard(text: string): Promise<boolean> {
  const clipboard = navigator.clipboard;
  if (clipboard === undefined || typeof clipboard.writeText !== "function") {
    return false;
  }
  await clipboard.writeText(text);
  return true;
}

function url(path: string, port: number): string {
  return `http://127.0.0.1:${port}${path}`;
}

/** Reads `GET /diagnostics`; never rejects. */
export async function loadDiagnostics(deps: DiagnosticsDeps = {}): Promise<DiagnosticsRead> {
  const discover = deps.discoverPort ?? defaultDiscoverPort;
  const fetchImpl = deps.fetch ?? defaultFetch;
  const port = await discover();
  if (port === null) {
    return { ok: false, detail: OFFLINE_DETAIL };
  }
  try {
    const response = await fetchImpl(url(DIAGNOSTICS_PATH, port), {
      headers: { accept: "application/json" },
      cache: "no-store",
    });
    if (!response.ok) {
      return { ok: false, detail: `${DIAGNOSTICS_PATH} answered HTTP ${response.status}` };
    }
    const payload = parseDiagnostics(await response.json());
    if (payload === null) {
      return { ok: false, detail: "the diagnostics answer was not the expected document" };
    }
    return { ok: true, payload };
  } catch (error) {
    return { ok: false, detail: `the sidecar did not answer (${messageOf(error)})` };
  }
}

/** Makes the one `POST /diagnostics/endpoint`; never rejects. */
export async function checkEndpoint(deps: DiagnosticsDeps = {}): Promise<EndpointRead> {
  const discover = deps.discoverPort ?? defaultDiscoverPort;
  const fetchImpl = deps.fetch ?? defaultFetch;
  const port = await discover();
  if (port === null) {
    return { ok: false, detail: OFFLINE_DETAIL };
  }
  try {
    const response = await fetchImpl(url(DIAGNOSTICS_ENDPOINT_PATH, port), {
      method: "POST",
      headers: { accept: "application/json" },
      cache: "no-store",
    });
    if (!response.ok) {
      return { ok: false, detail: `${DIAGNOSTICS_ENDPOINT_PATH} answered HTTP ${response.status}` };
    }
    return { ok: true, endpoint: parseEndpoint(await response.json()) };
  } catch (error) {
    return { ok: false, detail: `the check failed (${messageOf(error)})` };
  }
}

function autostartRead(value: unknown): AutostartRead {
  return { ok: true, state: parseAutostart(value) };
}

/** Reads the registry; never rejects. An `Err` from Rust is the reason, not a state. */
export async function readAutostart(deps: DiagnosticsDeps = {}): Promise<AutostartRead> {
  const invoke = deps.invoke ?? defaultInvoke;
  try {
    return autostartRead(await invoke<unknown>(AUTOSTART_GET_COMMAND));
  } catch (error) {
    return { ok: false, detail: messageOf(error) };
  }
}

/** Writes (or removes) the entry; the command re-reads, so the answer is the registry's. */
export async function writeAutostart(
  enabled: boolean,
  deps: DiagnosticsDeps = {},
): Promise<AutostartRead> {
  const invoke = deps.invoke ?? defaultInvoke;
  try {
    return autostartRead(await invoke<unknown>(AUTOSTART_SET_COMMAND, { enabled }));
  } catch (error) {
    return { ok: false, detail: messageOf(error) };
  }
}

/** Copies `text`; `false` when this webview cannot copy (the caller offers the textarea instead). */
export async function copyDiagnostics(text: string, deps: DiagnosticsDeps = {}): Promise<boolean> {
  const write = deps.writeClipboard ?? defaultWriteClipboard;
  try {
    return await write(text);
  } catch {
    return false;
  }
}

/** The text "Copy diagnostics" puts on the clipboard: the whole document, indented for reading. */
export function payloadJson(payload: DiagnosticsPayload): string {
  return JSON.stringify(payload, null, 2);
}

/** Severity ranks, so a filter can mean "this level and above" rather than an exact match. */
const LEVEL_RANK: Readonly<Record<string, number>> = {
  DEBUG: 10,
  INFO: 20,
  WARNING: 30,
  ERROR: 40,
  CRITICAL: 50,
};

/** The level filter's options: everything, or errors and above. */
export const LEVEL_FILTERS: readonly { readonly value: string; readonly label: string }[] = [
  { value: "", label: "Warnings and errors" },
  { value: "WARNING", label: "Warnings and up" },
  { value: "ERROR", label: "Errors and up" },
];

/**
 * The newest {@link ERROR_LIMIT} records at or above `minimum`, newest first.
 *
 * The ring is already ordered oldest-first and already bounded at 200; this is the tab's own bound
 * (50) applied after the filter, so a payload with 200 records cannot grow the panel.
 */
export function filteredErrors(
  errors: readonly DiagnosticsError[],
  minimum: string,
): DiagnosticsError[] {
  const floor = minimum === "" ? 0 : (LEVEL_RANK[minimum] ?? 0);
  return errors
    .filter((entry) => (LEVEL_RANK[entry.level.toUpperCase()] ?? 0) >= floor)
    .slice(-ERROR_LIMIT)
    .reverse();
}

/** One subsystem as a single line: the state, then the reason when there is one. */
export function subsystemLine(report: DiagnosticsSubsystem): string {
  const state = report.state === "" ? "unknown" : report.state;
  const named = state.charAt(0).toUpperCase() + state.slice(1);
  return report.detail === null ? named : `${named} — ${report.detail}`;
}

/** The GPU line: the measured numbers, or the reason there are none. */
export function gpuLine(gpu: DiagnosticsGpu): string {
  if (!gpu.available || gpu.name === null) {
    return gpu.detail ?? "nvidia-smi was not asked";
  }
  const memory = gpu.totalMb === null ? "" : ` · ${gpu.usedMb ?? 0} / ${gpu.totalMb} MB used`;
  return `${gpu.name}${memory}`;
}

/** The endpoint line: what was asked, what answered, and when. */
export function endpointLine(endpoint: DiagnosticsEndpoint): string {
  const parts: string[] = [];
  if (endpoint.state === "unknown") {
    parts.push("Not checked");
  } else if (endpoint.status !== null) {
    parts.push(`HTTP ${endpoint.status}`);
  } else {
    parts.push(`No answer (${endpoint.state})`);
  }
  if (endpoint.models !== null) {
    parts.push(`${endpoint.models} models`);
  }
  if (endpoint.checkedAt !== null) {
    parts.push(`at ${endpoint.checkedAt}`);
  }
  const head = parts.join(" · ");
  return endpoint.detail === null ? head : `${head}. ${endpoint.detail}`;
}

/** The Startup card's sentence: on, off, or why the switch cannot be used here. */
export function autostartLine(state: AutostartState | null, unavailable: string | null): string {
  if (unavailable !== null) {
    return unavailable;
  }
  if (state === null) {
    return "Checking the Windows sign-in entry…";
  }
  if (!state.available) {
    return state.detail ?? "the sign-in entry cannot be changed in this build";
  }
  if (!state.enabled) {
    return "Allice does not start with Windows. Turn this on to start her when you sign in.";
  }
  return state.command === null
    ? "Allice starts when you sign in."
    : `Allice starts when you sign in (${state.command}).`;
}

/** The badge/level class for one record, so the level is visible without reading the word. */
export function levelClass(level: string): string {
  return `diagnostics-error--${level.toLowerCase()}`;
}

export function renderDiagnosticsTab(panel: HTMLElement, _session: SettingsSession): void {
  const deps: DiagnosticsDeps = {};
  let payload: DiagnosticsPayload | null = null;
  let autostart: AutostartState | null = null;
  let autostartProblem: string | null = null;

  // ----------------------------------------------------------------- header

  const header = h("header", { class: "panel__header" }, [
    h("h2", { class: "panel__title", text: "Diagnostics" }),
    h("p", {
      class: "panel__subtitle",
      text: "What this build is doing right now: the sidecar, the four features, the GPU, the model endpoint and the warnings kept in memory. Nothing on this page leaves your PC except the one endpoint check, and that only when you press it.",
    }),
  ]);

  const copyButton = h("button", {
    class: "button",
    text: "Copy diagnostics",
    attrs: { type: "button", id: "diagnostics-copy" },
  });
  const reloadButton = h("button", {
    class: "button",
    text: "Reload",
    attrs: { type: "button", id: "diagnostics-reload" },
  });
  const toolbar = h("div", { class: "row" }, [copyButton, reloadButton]);
  /** Where the manual-copy fallback lands when this webview has no clipboard API. */
  const copyFallback = h("div", { class: "stack", attrs: { id: "diagnostics-copy-fallback" } });

  // ------------------------------------------------------------- this process

  const sidecarLine = h("p", {
    class: "hint",
    text: "Reading…",
    attrs: { id: "diagnostics-sidecar" },
  });
  const modelsLine = h("p", { class: "hint", text: "", attrs: { id: "diagnostics-models" } });
  paintStatus(sidecarLine);
  paintStatus(modelsLine);

  const processCard = h("section", { class: "card" }, [
    h("h3", { class: "card__title", text: "This process" }),
    sidecarLine,
    modelsLine,
  ]);

  // ------------------------------------------------------------- subsystems

  const subsystemNames = ["voice", "memory", "control", "vision"] as const;
  const subsystemNodes = new Map<
    string,
    { readonly line: HTMLElement; readonly facts: HTMLElement }
  >();
  const subsystemRows = subsystemNames.map((name) => {
    const line = h("p", { class: "hint", text: "—", attrs: { id: `diagnostics-${name}` } });
    const facts = h("p", { class: "hint", text: "" });
    subsystemNodes.set(name, { line, facts });
    const row = h("div", { class: "field" }, [
      h("span", { class: "field__label", text: name.charAt(0).toUpperCase() + name.slice(1) }),
      line,
      facts,
    ]);
    row.dataset.subsystem = name;
    return row;
  });

  const subsystemsCard = h("section", { class: "card", attrs: { id: "diagnostics-subsystems" } }, [
    h("h3", { class: "card__title", text: "Features" }),
    ...subsystemRows,
  ]);

  // ------------------------------------------------------------- GPU

  const gpuText = h("p", { class: "hint", text: "—", attrs: { id: "diagnostics-gpu" } });
  paintStatus(gpuText);
  const gpuCard = h("section", { class: "card" }, [
    h("h3", { class: "card__title", text: "GPU" }),
    gpuText,
    h("p", {
      class: "hint",
      text: "Read by running nvidia-smi with a two-second limit each time this page is loaded. A machine without it is reported as “no NVIDIA tool”, never as a failure.",
    }),
  ]);

  // ------------------------------------------------------------- endpoint

  const endpointText = h("p", {
    class: "hint",
    text: "Not checked",
    attrs: { id: "diagnostics-endpoint" },
  });
  paintStatus(endpointText);
  const endpointButton = h("button", {
    class: "button",
    text: "Check endpoint",
    attrs: { type: "button", id: "diagnostics-endpoint-check" },
  });
  const endpointCard = h("section", { class: "card" }, [
    h("h3", { class: "card__title", text: "Model endpoint" }),
    endpointText,
    h("div", { class: "row" }, [endpointButton]),
    h("p", {
      class: "hint",
      text: "One GET of the opencode-go model list per press. It sends no key and it never runs by itself.",
    }),
  ]);

  // ------------------------------------------------------------- errors

  const errorCount = h("span", {
    class: "hint",
    text: "",
    attrs: { id: "diagnostics-error-count" },
  });
  const filter = h("select", { class: "input", attrs: { id: "diagnostics-error-filter" } });
  for (const option of LEVEL_FILTERS) {
    const node = h("option", { text: option.label });
    node.value = option.value;
    filter.append(node);
  }
  filter.value = "";
  const errorList = h("div", {
    class: "stack",
    attrs: { id: "diagnostics-error-list" },
  });
  const errorsCard = h("section", { class: "card" }, [
    h("h3", { class: "card__title", text: "Warnings and errors (this session)" }),
    h("p", {
      class: "hint",
      text: "The newest 50 of the 200 records the sidecar keeps in memory. There is no log file: closing Allice forgets them.",
    }),
    h("div", { class: "row" }, [filter, errorCount]),
    errorList,
  ]);

  // ------------------------------------------------------------- startup

  const autostartToggle = h("input", {
    attrs: { type: "checkbox", id: "autostart-enabled" },
  });
  const autostartState = h("p", {
    class: "hint",
    text: "Checking the Windows sign-in entry…",
    attrs: { id: "autostart-state", role: "status" },
  });
  paintStatus(autostartState);
  const autostartCommand = h("p", {
    class: "hint",
    text: "",
    attrs: { id: "autostart-command" },
  });
  const startupCard = h("section", { class: "card" }, [
    h("h3", { class: "card__title", text: "Startup" }),
    h("div", { class: "field field--inline" }, [
      h("label", {
        class: "field__label",
        text: AUTOSTART_LABEL,
        attrs: { for: "autostart-enabled" },
      }),
      autostartToggle,
    ]),
    autostartState,
    autostartCommand,
    h("p", {
      class: "hint",
      text: "One value in your own Windows account (HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run); no service, no administrator rights. Turning it off removes the value.",
    }),
  ]);

  // ------------------------------------------------------------- drawing

  function drawAutostart(): void {
    autostartToggle.checked = autostart?.enabled === true;
    autostartToggle.disabled =
      autostartProblem !== null || autostart === null || !autostart.available;
    autostartState.textContent = autostartLine(autostart, autostartProblem);
    paintStatus(autostartState);
    autostartCommand.textContent =
      autostart === null || autostart.command === null ? "" : `Command: ${autostart.command}`;
    // A reason is the tooltip too, so hovering the disabled box explains it rather than nothing.
    const reason = autostartProblem ?? (autostart?.available === false ? autostart.detail : null);
    if (reason === null) {
      autostartToggle.removeAttribute("title");
    } else {
      autostartToggle.setAttribute("title", reason);
    }
  }

  function drawErrors(): void {
    const entries = filteredErrors(payload?.errors ?? [], filter.value);
    errorCount.textContent =
      payload === null ? "" : `${entries.length} of ${payload.errors.length} shown`;
    if (entries.length === 0) {
      const message =
        payload === null
          ? "Nothing to show until the sidecar answers."
          : "No warnings or errors in this session.";
      errorList.replaceChildren(h("p", { class: "hint", text: message }));
      return;
    }
    errorList.replaceChildren(
      ...entries.map((entry) => {
        const row = h("div", { class: "field" }, [
          h("span", {
            class: `hint ${levelClass(entry.level)}`,
            text: `${entry.level} · ${entry.at}`,
          }),
          h("code", { text: entry.message }),
          h("span", { class: "hint", text: entry.logger }),
        ]);
        row.dataset.level = entry.level;
        return row;
      }),
    );
  }

  function drawPayload(): void {
    if (payload === null) {
      paintStatus(sidecarLine, "The sidecar did not answer.");
      paintStatus(modelsLine, "");
      paintStatus(gpuText, "Unknown until the sidecar answers.");
      paintStatus(endpointText, "Unknown until the sidecar answers.");
      for (const { line, facts } of subsystemNodes.values()) {
        paintStatus(line, "—");
        facts.textContent = "";
      }
      drawErrors();
      return;
    }
    const { sidecar, models, gpu, endpoint } = payload;
    paintStatus(
      sidecarLine,
      `allice-core ${sidecar.version} · pid ${sidecar.pid} · port ${
        sidecar.port === null ? "unknown" : sidecar.port
      }`,
    );
    paintStatus(
      modelsLine,
      `Models — chat: ${models.chat}, vision: ${models.vision}, utility: ${models.utility}`,
    );
    for (const name of subsystemNames) {
      const node = subsystemNodes.get(name);
      if (node === undefined) {
        continue;
      }
      const report = payload[name];
      paintStatus(node.line, subsystemLine(report));
      node.facts.textContent = Object.entries(report.facts)
        .map(([key, value]) => `${key}: ${value}`)
        .join(" · ");
    }
    paintStatus(gpuText, gpuLine(gpu));
    paintStatus(endpointText, endpointLine(endpoint));
    drawErrors();
  }

  async function refresh(): Promise<void> {
    reloadButton.disabled = true;
    paintStatus(sidecarLine, "Reading…");
    const result = await loadDiagnostics(deps);
    if (!result.ok) {
      payload = null;
      drawPayload();
      // After `drawPayload`, which resets the line: the reason is more useful than "did not answer".
      paintStatus(sidecarLine, `The diagnostics could not be read: ${result.detail}`);
      reloadButton.disabled = false;
      return;
    }
    payload = result.payload;
    drawPayload();
    reloadButton.disabled = false;
  }

  async function refreshAutostart(): Promise<void> {
    autostartToggle.disabled = true;
    const result = await readAutostart(deps);
    if (!result.ok) {
      autostart = null;
      autostartProblem = `The Windows sign-in entry could not be read (${result.detail}).`;
    } else {
      autostart = result.state;
      autostartProblem = null;
    }
    drawAutostart();
  }

  filter.addEventListener("change", () => {
    drawErrors();
  });

  reloadButton.addEventListener("click", () => {
    void refresh();
  });

  copyButton.addEventListener("click", () => {
    if (payload === null) {
      toast("There is nothing to copy until the sidecar answers.", "error");
      return;
    }
    const text = payloadJson(payload);
    void copyDiagnostics(text, deps).then((copied) => {
      if (copied) {
        toast("Diagnostics copied to the clipboard.", "success");
        return;
      }
      // No clipboard API in this webview: hand the text over instead of claiming a copy.
      const fallback = h("textarea", {
        class: "input",
        text,
        attrs: { readonly: "", rows: "8", id: "diagnostics-copy-text" },
      });
      copyFallback.replaceChildren(
        h("p", {
          class: "hint",
          text: "This window cannot reach the clipboard. The JSON below is selected — press Ctrl+C to copy it.",
        }),
        fallback,
      );
      fallback.select();
      toast("Select the JSON and press Ctrl+C.", "info");
    });
  });

  endpointButton.addEventListener("click", () => {
    endpointButton.disabled = true;
    paintStatus(endpointText, "Asking the model endpoint…");
    void checkEndpoint(deps).then((result) => {
      endpointButton.disabled = false;
      if (!result.ok) {
        paintStatus(endpointText, `The check failed: ${result.detail}`);
        return;
      }
      if (payload !== null) {
        // The next GET reports the same answer; keeping the two in step is what makes the copied
        // document match what is on screen.
        payload = { ...payload, endpoint: result.endpoint };
      }
      paintStatus(endpointText, endpointLine(result.endpoint));
    });
  });

  autostartToggle.addEventListener("change", () => {
    const wanted = autostartToggle.checked;
    autostartToggle.disabled = true;
    void writeAutostart(wanted, deps).then((result) => {
      if (!result.ok) {
        toast(
          `Windows refused the sign-in entry (${result.detail}). The switch shows what the registry says.`,
          "error",
        );
        // Ask the registry again: the checkbox must show the truth after a refusal, not the click.
        void refreshAutostart();
        return;
      }
      autostart = result.state;
      autostartProblem = null;
      drawAutostart();
      toast(
        result.state.enabled
          ? "Allice will start when you sign in."
          : "Allice will no longer start when you sign in.",
        "success",
      );
    });
  });

  panel.replaceChildren(
    header,
    toolbar,
    copyFallback,
    processCard,
    subsystemsCard,
    gpuCard,
    endpointCard,
    errorsCard,
    startupCard,
  );
  drawAutostart();
  drawErrors();
  void refresh();
  void refreshAutostart();
}
