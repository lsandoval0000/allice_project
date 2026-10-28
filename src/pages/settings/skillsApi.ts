/**
 * Sidecar client for the Skills tab: the library listing, one trust change at a time, the re-arm
 * that is the only exit from quarantine, and the reveal button.
 *
 * Transport is the browser `fetch` against the loopback sidecar, exactly like the Memory and Voice
 * tabs: the origin allow-list in `allice_core/app.py` admits the app's own documents, so no Tauri
 * HTTP-plugin capability is needed for `127.0.0.1`. Every mutation is a `POST` — the CORS method
 * list admits only `GET`/`POST`/`OPTIONS`, so a `DELETE` or `PATCH` would be refused by the WebView
 * before it left the app.
 *
 * Nothing here throws. The library can be missing (no memory database, so nowhere to keep trust)
 * or unreadable (a locked table), and the tab still has to draw that state: a failure is reported
 * as data — `{ ok: false, available: false, detail: "…" }` — never as a rejected promise. Port
 * discovery and `fetch` are injectable so the unit tests never touch a socket.
 */

/** Rust command that reports the sidecar port (`null` while it is starting). */
export const SIDECAR_PORT_COMMAND = "get_sidecar_port";

/** Prefix every skills route shares. */
export const SKILLS_PREFIX = "/skills";

/** The four levels of the ladder, in the order the sidecar lists them. */
export const SKILL_TRUST_LEVELS = ["draft", "reviewed", "trusted", "quarantined"] as const;

export type SkillTrust = (typeof SKILL_TRUST_LEVELS)[number];

/** One skill, as `GET /skills` reports it. */
export interface Skill {
  readonly name: string;
  readonly description: string;
  /** The level **in force** (the database row), never the front matter's declaration. */
  readonly trust: SkillTrust;
  /** The closed-nine capabilities the skill declares, sorted. */
  readonly capabilities: readonly string[];
  /** Unix seconds of the newest run, or `null` when it has never run (the runner is later work). */
  readonly lastRunAt: number | null;
  readonly successCount: number;
  readonly failCount: number;
  /** The script a run would execute; `null` for an instructions-only skill. */
  readonly entry: string | null;
  /** The skill's own folder. */
  readonly path: string;
}

/** `GET /skills`: the library, rescanned on every request. */
export interface SkillsListing {
  readonly available: boolean;
  readonly detail: string | null;
  readonly skills: readonly Skill[];
  /** Whether a skill can be run from the window. `false` until the sandboxed runner ships. */
  readonly runner: boolean;
}

/** The outcome of a trust change or a re-arm, with the skill as it now is. */
export interface SkillActionResult {
  readonly ok: boolean;
  readonly available: boolean;
  readonly detail: string | null;
  readonly skill: Skill | null;
}

/** The outcome of opening the library folder. */
export interface SkillRevealResult {
  readonly ok: boolean;
  readonly available: boolean;
  readonly detail: string | null;
  /** The folder that was opened, or `null` when it could not be. */
  readonly path: string | null;
}

/**
 * The outcome of pressing Run Now.
 *
 * `taskId` is the id the run's `task.*` events carry, and it is non-null exactly when `ok` is true:
 * "a run started" and "nothing started, here is why" are the two answers, and the detail is the
 * sidecar's own sentence in the second case (a skill already running is the normal one, not an
 * error). `runner` repeats the listing's flag so a caller holding only this reply can tell a
 * sidecar without a runner from a request it refused.
 */
export interface SkillRunStart {
  readonly ok: boolean;
  readonly available: boolean;
  readonly detail: string | null;
  readonly taskId: string | null;
  readonly runner: boolean;
}

/** The subset of `Response` the client needs, so tests can supply a stub. */
export interface SkillsFetchResponse {
  readonly ok: boolean;
  readonly status: number;
  json(): Promise<unknown>;
}

/** The subset of `RequestInit` the client needs. */
export interface SkillsFetchInit {
  readonly method?: string;
  readonly headers?: Readonly<Record<string, string>>;
  readonly cache?: RequestCache;
  readonly body?: string;
}

export type SkillsFetchLike = (
  input: string,
  init?: SkillsFetchInit,
) => Promise<SkillsFetchResponse>;

export interface SkillsApiDeps {
  /** Resolves the sidecar port, or `null` while it is not up. */
  readonly discoverPort?: () => Promise<number | null>;
  readonly fetch?: SkillsFetchLike;
}

/** What the client says when the sidecar cannot be reached at all. */
const OFFLINE_DETAIL = "the skills library is not running yet";

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function optionalText(value: unknown): string | null {
  return typeof value === "string" ? value : null;
}

function numberOr(value: unknown, fallback: number): number {
  return typeof value === "number" && Number.isFinite(value) ? value : fallback;
}

/**
 * One level, with the conservative fallback the Python side uses.
 *
 * A level this client does not know (a newer sidecar, a hand-edited row) reads as `draft`: the
 * recoverable end of the ladder. Guessing `trusted` from an unknown string is the one mistake this
 * module must not make.
 */
export function parseTrust(value: unknown): SkillTrust {
  return typeof value === "string" && (SKILL_TRUST_LEVELS as readonly string[]).includes(value)
    ? (value as SkillTrust)
    : "draft";
}

/** One skill; `null` when the payload could not be drawn. */
export function parseSkill(value: unknown): Skill | null {
  if (!isRecord(value)) {
    return null;
  }
  const name = value.name;
  if (typeof name !== "string" || name.length === 0) {
    return null;
  }
  const capabilities = Array.isArray(value.capabilities)
    ? value.capabilities.filter((entry): entry is string => typeof entry === "string")
    : [];
  return {
    name,
    description: optionalText(value.description) ?? "",
    trust: parseTrust(value.trust),
    capabilities,
    lastRunAt: typeof value.lastRunAt === "number" ? value.lastRunAt : null,
    successCount: numberOr(value.successCount, 0),
    failCount: numberOr(value.failCount, 0),
    entry: optionalText(value.entry),
    path: optionalText(value.path) ?? "",
  };
}

/** An empty listing, used whenever the sidecar cannot answer. */
export function unavailableListing(detail: string): SkillsListing {
  return { available: false, detail, skills: [], runner: false };
}

/** Validates `GET /skills`; never throws. */
export function parseSkillsListing(value: unknown): SkillsListing {
  if (!isRecord(value)) {
    return unavailableListing("the skills response was not an object");
  }
  const skills: Skill[] = [];
  if (Array.isArray(value.skills)) {
    for (const entry of value.skills) {
      const skill = parseSkill(entry);
      if (skill !== null) {
        skills.push(skill);
      }
    }
  }
  return {
    available: value.available === true,
    detail: optionalText(value.detail),
    skills,
    runner: value.runner === true,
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

async function defaultFetch(input: string, init?: SkillsFetchInit): Promise<SkillsFetchResponse> {
  return await globalThis.fetch(input, init);
}

function url(path: string, port: number): string {
  return `http://127.0.0.1:${port}${path}`;
}

type Reply =
  | { readonly ok: true; readonly value: unknown }
  | { readonly ok: false; readonly detail: string; readonly available: boolean };

/** Read FastAPI's `{detail: …}` body, so a refused transition says why. */
async function failureDetail(response: SkillsFetchResponse, path: string): Promise<string> {
  try {
    const payload: unknown = await response.json();
    if (isRecord(payload) && typeof payload.detail === "string" && payload.detail.length > 0) {
      return payload.detail;
    }
  } catch {
    // A body that is not JSON tells us nothing; fall through to the status line.
  }
  return `${path} answered HTTP ${response.status}`;
}

async function request(path: string, init: SkillsFetchInit, deps: SkillsApiDeps): Promise<Reply> {
  const discover = deps.discoverPort ?? defaultDiscoverPort;
  const fetchImpl = deps.fetch ?? defaultFetch;
  const port = await discover();
  if (port === null) {
    return { ok: false, detail: OFFLINE_DETAIL, available: false };
  }
  try {
    const response = await fetchImpl(url(path, port), init);
    if (!response.ok) {
      return { ok: false, detail: await failureDetail(response, path), available: true };
    }
    return { ok: true, value: await response.json() };
  } catch (error) {
    const detail = error instanceof Error ? error.message : String(error);
    return { ok: false, detail: `the skills library did not answer (${detail})`, available: false };
  }
}

async function getJson(path: string, deps: SkillsApiDeps): Promise<Reply> {
  return await request(path, { headers: { accept: "application/json" }, cache: "no-store" }, deps);
}

async function postJson(path: string, body: unknown, deps: SkillsApiDeps): Promise<Reply> {
  return await request(
    path,
    {
      method: "POST",
      headers: { accept: "application/json", "content-type": "application/json" },
      cache: "no-store",
      body: JSON.stringify(body),
    },
    deps,
  );
}

/** Loads the library; never rejects. */
export async function loadSkills(deps: SkillsApiDeps = {}): Promise<SkillsListing> {
  const reply = await getJson(SKILLS_PREFIX, deps);
  if (!reply.ok) {
    return unavailableListing(reply.detail);
  }
  return parseSkillsListing(reply.value);
}

/** One action's outcome, from a `{available, skill}` payload. */
function actionOutcome(reply: Reply): SkillActionResult {
  if (!reply.ok) {
    return { ok: false, available: reply.available, detail: reply.detail, skill: null };
  }
  const payload = isRecord(reply.value) ? reply.value : {};
  const skill = parseSkill(payload.skill);
  if (payload.available !== true || skill === null) {
    return {
      ok: false,
      available: payload.available === true,
      detail: optionalText(payload.detail) ?? "the skills library refused the request",
      skill: null,
    };
  }
  return { ok: true, available: true, detail: null, skill };
}

/**
 * Asks the ladder for one level; never rejects.
 *
 * The client does not decide what is legal — it offers only the buttons the ladder has edges for
 * and lets the sidecar answer. A refusal arrives as `ok: false` with the sidecar's own sentence
 * naming the pair, which is what the toast shows.
 */
export async function setSkillTrust(
  name: string,
  trust: SkillTrust,
  deps: SkillsApiDeps = {},
): Promise<SkillActionResult> {
  return actionOutcome(
    await postJson(`${SKILLS_PREFIX}/${encodeURIComponent(name)}/trust`, { trust }, deps),
  );
}

/**
 * Re-arms a quarantined skill; never rejects.
 *
 * A separate call, not `setSkillTrust(name, "draft")`: the sidecar refuses that on purpose, because
 * leaving quarantine is an explicit action rather than a rung of the ordinary ladder.
 */
export async function rearmSkill(
  name: string,
  deps: SkillsApiDeps = {},
): Promise<SkillActionResult> {
  return actionOutcome(
    await postJson(`${SKILLS_PREFIX}/${encodeURIComponent(name)}/rearm`, {}, deps),
  );
}

/** Opens the library folder in the file manager; never rejects. */
export async function revealSkillsRoot(deps: SkillsApiDeps = {}): Promise<SkillRevealResult> {
  const reply = await postJson(`${SKILLS_PREFIX}/reveal`, {}, deps);
  if (!reply.ok) {
    return { ok: false, available: reply.available, detail: reply.detail, path: null };
  }
  const payload = isRecord(reply.value) ? reply.value : {};
  const path = optionalText(payload.path);
  if (payload.available !== true || path === null) {
    return {
      ok: false,
      available: payload.available === true,
      detail: optionalText(payload.detail) ?? "the skills folder could not be opened",
      path: null,
    };
  }
  return { ok: true, available: true, detail: null, path };
}

/**
 * Starts one run of a skill (the Run Now button); never rejects.
 *
 * The sidecar answers as soon as the run is accepted, not when it finishes: its first step can be
 * the run-level confirmation, which waits for the person. Progress arrives on the existing
 * `task.*` events under the returned `taskId`, so this call's job ends at "it started".
 */
export async function runSkill(name: string, deps: SkillsApiDeps = {}): Promise<SkillRunStart> {
  const reply = await postJson(`${SKILLS_PREFIX}/${encodeURIComponent(name)}/run`, {}, deps);
  if (!reply.ok) {
    return {
      ok: false,
      available: reply.available,
      detail: reply.detail,
      taskId: null,
      runner: false,
    };
  }
  const payload = isRecord(reply.value) ? reply.value : {};
  const taskId = optionalText(payload.taskId);
  const runner = payload.runner === true;
  if (payload.available !== true || taskId === null) {
    return {
      ok: false,
      available: payload.available === true,
      detail: optionalText(payload.detail) ?? "the skill did not start",
      taskId: null,
      runner,
    };
  }
  return { ok: true, available: true, detail: null, taskId, runner };
}
