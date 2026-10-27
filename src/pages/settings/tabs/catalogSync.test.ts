import { describe, expect, it } from "vitest";

import { DEFAULT_CATALOG } from "../../../shared/catalog";
import { type CatalogCache, defaultSettings, type Settings } from "../../../shared/settings";
import type { SettingsSession } from "../session";
import {
  autoSyncIfDue,
  bareModelId,
  CatalogSyncError,
  endpointStyleFrom,
  type FetchInit,
  type FetchLike,
  fetchLiveCatalog,
  MODELS_ENDPOINT,
  mapModelsPayload,
  shouldAutoSync,
  syncCatalog,
  syncHeaders,
} from "./catalogSync";

interface Harness {
  readonly session: SettingsSession;
  readonly writes: Settings[];
  readonly current: () => Settings;
}

function sessionFor(settings: Settings, options: { writable?: boolean } = {}): Harness {
  let current = settings;
  const writes: Settings[] = [];
  const writable = options.writable ?? true;
  const session: SettingsSession = {
    get settings() {
      return current;
    },
    path: "C:\\Users\\Luis\\AppData\\Roaming\\Allice\\settings.json",
    origin: "existing",
    writable,
    quarantinedFile: null,
    problem: null,
    async persist(next) {
      if (!writable) {
        throw new Error("read-only");
      }
      writes.push(next);
      current = next;
    },
  };
  return { session, writes, current: () => current };
}

function respond(body: unknown, status = 200): FetchLike {
  return async () => ({
    ok: status >= 200 && status < 300,
    status,
    text: async () => JSON.stringify(body),
  });
}

const LIVE_PAYLOAD = {
  object: "list",
  data: [
    { id: "glm-5.3", object: "model", created: 1_792_859_612, owned_by: "opencode" },
    { id: "glm-5.3-flash", object: "model", created: 1_792_859_612, owned_by: "opencode" },
  ],
};

describe("bareModelId", () => {
  it("strips a vendor prefix but leaves bare ids alone", () => {
    expect(bareModelId("glm-5.3")).toBe("glm-5.3");
    expect(bareModelId("opencode-go/glm-5.3")).toBe("glm-5.3");
    expect(bareModelId("  opencode/kimi-k3.1-pro  ")).toBe("kimi-k3.1-pro");
    expect(bareModelId("mimo-v2.5-pro")).toBe("mimo-v2.5-pro");
  });
});

describe("endpointStyleFrom", () => {
  it("recognises the three routes Allice can call", () => {
    expect(endpointStyleFrom("anthropic-messages")).toBe("anthropic-messages");
    expect(endpointStyleFrom("https://opencode.ai/inference/go/anthropic/v1/messages")).toBe(
      "anthropic-messages",
    );
    expect(endpointStyleFrom("google")).toBe("google");
    expect(endpointStyleFrom("gemini-native")).toBe("google");
    expect(endpointStyleFrom("openai-completions")).toBe("openai-completions");
    expect(endpointStyleFrom("chat")).toBe("openai-completions");
  });

  it("returns null for anything it cannot place", () => {
    expect(endpointStyleFrom(undefined)).toBeNull();
    expect(endpointStyleFrom(42)).toBeNull();
    expect(endpointStyleFrom("carrier-pigeon")).toBeNull();
  });

  it("picks the first usable value from a list", () => {
    expect(endpointStyleFrom(["unknown", "google"])).toBe("google");
  });
});

describe("mapModelsPayload", () => {
  it("maps the live {object, data} shape onto ModelInfo entries", () => {
    const mapping = mapModelsPayload(LIVE_PAYLOAD);
    expect(mapping.models.map((model) => model.id)).toEqual(["glm-5.3", "glm-5.3-flash"]);
    expect(mapping.models.every((model) => model.endpointStyle === "openai-completions")).toBe(
      true,
    );
    expect(mapping.models.every((model) => model.modality === "text")).toBe(true);
    expect(mapping.warnings).toEqual([]);
  });

  it("keeps the curated route for ids the bundled catalog knows", () => {
    const mapping = mapModelsPayload({
      object: "list",
      data: [{ id: "claude-haiku-5-5" }, { id: "gemini-4-argon-contributor" }],
    });
    expect(mapping.models).toEqual([
      { id: "claude-haiku-5-5", modality: "vision", endpointStyle: "anthropic-messages" },
      { id: "gemini-4-argon-contributor", modality: "vision", endpointStyle: "google" },
    ]);
    expect(mapping.warnings).toEqual([]);
  });

  it("defaults unknown models without metadata to openai-completions and warns", () => {
    const mapping = mapModelsPayload({ data: [{ id: "brand-new-model" }] });
    expect(mapping.models).toEqual([
      { id: "brand-new-model", modality: "text", endpointStyle: "openai-completions" },
    ]);
    expect(mapping.warnings.join(" ")).toContain("endpoint-style metadata");
  });

  it("honours endpoint metadata when the endpoint publishes it", () => {
    const mapping = mapModelsPayload({
      data: [
        {
          id: "brand-new-model",
          endpoint: "https://opencode.ai/inference/go/anthropic/v1/messages",
        },
        { id: "another-model", endpoint_style: "gemini" },
        { id: "vision-model", capabilities: ["text", "image"], endpointStyle: "chat" },
      ],
    });
    expect(mapping.models).toEqual([
      { id: "brand-new-model", modality: "text", endpointStyle: "anthropic-messages" },
      { id: "another-model", modality: "text", endpointStyle: "google" },
      { id: "vision-model", modality: "vision", endpointStyle: "openai-completions" },
    ]);
  });

  it("accepts a bare array, strips prefixes and drops duplicates", () => {
    const mapping = mapModelsPayload([
      "glm-5.3",
      { id: "opencode-go/glm-5.3" },
      { name: "grok-4.7" },
      { object: "model" },
      42,
    ]);
    expect(mapping.models.map((model) => model.id)).toEqual(["glm-5.3", "grok-4.7"]);
    expect(mapping.warnings.join(" ")).toContain("skipped");
  });

  it("rejects payloads without models", () => {
    expect(() => mapModelsPayload({ object: "list", data: [] })).toThrow(CatalogSyncError);
    expect(() => mapModelsPayload({ status: "ok" })).toThrow(CatalogSyncError);
    expect(() => mapModelsPayload(null)).toThrow(CatalogSyncError);
  });
});

describe("syncHeaders — GR-002 conformance", () => {
  const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

  /** A stub that records the `init` of every request — `respond()` ignores it. */
  function capture(): { fetch: FetchLike; seen: FetchInit[] } {
    const seen: FetchInit[] = [];
    const fetch: FetchLike = async (_input, init) => {
      seen.push(init ?? {});
      return { ok: true, status: 200, text: async () => JSON.stringify(LIVE_PAYLOAD) };
    };
    return { fetch, seen };
  }

  it("(a) is exactly the three documented headers", () => {
    expect(syncHeaders("session-under-test")).toEqual({
      accept: "application/json",
      "User-Agent": "allice/1.0",
      "x-opencode-session": "session-under-test",
    });
  });

  it("(a) travels on the only request, with the documented connect timeout", async () => {
    const { fetch, seen } = capture();

    await fetchLiveCatalog(fetch);

    expect(seen).toHaveLength(1);
    const headers = seen[0]?.headers ?? {};
    expect(Object.keys(headers).sort()).toEqual(["User-Agent", "accept", "x-opencode-session"]);
    expect(headers.accept).toBe("application/json");
    expect(headers["User-Agent"]).toBe("allice/1.0");
    expect(seen[0]?.connectTimeout).toBe(15_000);
  });

  it("(b) sends our User-Agent, never the HTTP plugin's", async () => {
    const { fetch, seen } = capture();

    await fetchLiveCatalog(fetch);

    const agent = seen[0]?.headers?.["User-Agent"];
    expect(agent).toBe("allice/1.0");
    expect(agent).not.toMatch(/^tauri-plugin-http\//);
  });

  it("(b) keeps one session id across calls in a page lifetime", async () => {
    const { fetch, seen } = capture();

    await fetchLiveCatalog(fetch);
    await fetchLiveCatalog(fetch);

    const first = seen[0]?.headers?.["x-opencode-session"];
    expect(first).toMatch(UUID);
    expect(seen[1]?.headers?.["x-opencode-session"]).toBe(first);
  });
});

describe("syncCatalog", () => {
  it("replaces the cached catalog and records the sync time", async () => {
    const harness = sessionFor(defaultSettings());
    const now = new Date("2026-10-24T12:00:00.000Z");

    const outcome = await syncCatalog(harness.session, {
      fetch: respond(LIVE_PAYLOAD),
      now: () => now,
    });

    expect(outcome).toEqual({
      status: "synced",
      modelCount: 2,
      syncedAt: "2026-10-24T12:00:00.000Z",
    });
    expect(harness.writes).toHaveLength(1);
    expect(harness.current().opencode.catalog).toMatchObject({
      syncedAt: "2026-10-24T12:00:00.000Z",
      autoSync: false,
      autoSyncIntervalHours: 24,
    });
    expect(harness.current().opencode.catalog.models.map((model) => model.id)).toEqual([
      "glm-5.3",
      "glm-5.3-flash",
    ]);
    // The bundled fallback is never touched by a sync.
    expect(DEFAULT_CATALOG).toHaveLength(24);
  });

  it("preserves the model selections and unrelated sections", async () => {
    const settings = defaultSettings();
    settings.models.chat = "kimi-k3.1-pro";
    settings.voice.enabled = true;
    const harness = sessionFor(settings);

    await syncCatalog(harness.session, { fetch: respond(LIVE_PAYLOAD) });

    expect(harness.current().models.chat).toBe("kimi-k3.1-pro");
    expect(harness.current().voice.enabled).toBe(true);
  });

  it("keeps the previous catalog when the request fails", async () => {
    const settings = defaultSettings();
    settings.opencode.catalog = {
      models: [{ id: "glm-5.3", modality: "text", endpointStyle: "openai-completions" }],
      syncedAt: "2026-10-01T00:00:00.000Z",
      autoSync: false,
      autoSyncIntervalHours: 24,
    };
    const harness = sessionFor(settings);

    const outcome = await syncCatalog(harness.session, {
      fetch: async () => {
        throw new Error("getaddrinfo ENOTFOUND opencode.ai");
      },
    });

    expect(outcome.status).toBe("failed");
    if (outcome.status === "failed") {
      expect(outcome.message).toContain("Could not reach the model endpoint");
    }
    expect(harness.writes).toHaveLength(0);
    expect(harness.current().opencode.catalog.syncedAt).toBe("2026-10-01T00:00:00.000Z");
  });

  it("fails non-2xx responses and malformed bodies without writing", async () => {
    const harness = sessionFor(defaultSettings());

    const offline = await syncCatalog(harness.session, { fetch: respond({}, 503) });
    expect(offline.status).toBe("failed");

    const broken = await syncCatalog(harness.session, {
      fetch: async () => ({ ok: true, status: 200, text: async () => "<html>proxy</html>" }),
    });
    expect(broken.status).toBe("failed");

    expect(harness.writes).toHaveLength(0);
  });

  it("reports a failed save instead of publishing it", async () => {
    const harness = sessionFor(defaultSettings());
    const failing: SettingsSession = {
      ...harness.session,
      persist: async () => {
        throw new Error("disk full");
      },
    };

    const outcome = await syncCatalog(failing, { fetch: respond(LIVE_PAYLOAD) });

    expect(outcome.status).toBe("failed");
    if (outcome.status === "failed") {
      expect(outcome.message).toContain("disk full");
    }
    expect(harness.current().opencode.catalog.models).toEqual([]);
  });

  it("does not even fetch when the document is read-only", async () => {
    let calls = 0;
    const harness = sessionFor(defaultSettings(), { writable: false });

    const outcome = await syncCatalog(harness.session, {
      fetch: async () => {
        calls += 1;
        return { ok: true, status: 200, text: async () => JSON.stringify(LIVE_PAYLOAD) };
      },
    });

    expect(outcome.status).toBe("failed");
    expect(calls).toBe(0);
  });

  it("requests the documented endpoint", async () => {
    const seen: string[] = [];
    const harness = sessionFor(defaultSettings());
    await syncCatalog(harness.session, {
      fetch: async (input) => {
        seen.push(input);
        return { ok: true, status: 200, text: async () => JSON.stringify(LIVE_PAYLOAD) };
      },
    });
    expect(seen).toEqual([MODELS_ENDPOINT]);
  });
});

describe("shouldAutoSync", () => {
  const now = new Date("2026-10-24T12:00:00.000Z");

  function cache(overrides: Partial<CatalogCache>): CatalogCache {
    return {
      models: [{ id: "glm-5.3", modality: "text", endpointStyle: "openai-completions" }],
      syncedAt: "2026-10-24T11:00:00.000Z",
      autoSync: false,
      autoSyncIntervalHours: 24,
      ...overrides,
    };
  }

  it("never syncs when the toggle is off", () => {
    expect(shouldAutoSync(cache({ autoSync: false }), now)).toBe(false);
  });

  it("syncs when enabled and never synced", () => {
    expect(shouldAutoSync(cache({ autoSync: true, models: [], syncedAt: null }), now)).toBe(true);
    expect(shouldAutoSync(cache({ autoSync: true, syncedAt: null }), now)).toBe(true);
  });

  it("respects the interval", () => {
    expect(shouldAutoSync(cache({ autoSync: true }), now)).toBe(false);
    expect(
      shouldAutoSync(cache({ autoSync: true, syncedAt: "2026-10-23T11:00:00.000Z" }), now),
    ).toBe(true);
    expect(
      shouldAutoSync(
        cache({ autoSync: true, syncedAt: "2026-10-24T06:00:00.000Z", autoSyncIntervalHours: 6 }),
        now,
      ),
    ).toBe(true);
  });

  it("treats a broken timestamp as due", () => {
    expect(shouldAutoSync(cache({ autoSync: true, syncedAt: "yesterday" }), now)).toBe(true);
  });
});

describe("autoSyncIfDue", () => {
  it("does nothing when no sync is due", async () => {
    const harness = sessionFor(defaultSettings());
    const outcome = await autoSyncIfDue(harness.session, {
      fetch: respond(LIVE_PAYLOAD),
      now: () => new Date("2026-10-24T12:00:00.000Z"),
    });
    expect(outcome).toBeNull();
    expect(harness.writes).toHaveLength(0);
  });

  it("syncs when enabled and overdue", async () => {
    const settings = defaultSettings();
    settings.opencode.catalog.autoSync = true;
    const harness = sessionFor(settings);

    const outcome = await autoSyncIfDue(harness.session, {
      fetch: respond(LIVE_PAYLOAD),
      now: () => new Date("2026-10-24T12:00:00.000Z"),
    });

    expect(outcome?.status).toBe("synced");
    expect(harness.current().opencode.catalog.autoSync).toBe(true);
    expect(harness.current().opencode.catalog.models).toHaveLength(2);
  });
});
