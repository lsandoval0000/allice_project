/**
 * Unit tests for the Providers sidecar client: parsing, never throwing, and never echoing a key.
 */

import { describe, expect, it } from "vitest";

import {
  CORE_NOT_RUNNING,
  deleteProviderKey,
  endpointStyleOf,
  fetchProviderModels,
  listProviders,
  type ProvidersFetchInit,
  type ProvidersFetchResponse,
  parseProviderList,
  parseProviderModels,
  setProviderKey,
  testProvider,
} from "./providersApi";

const SECRET = "sk-test-0123456789abcdef";

interface Recorded {
  readonly url: string;
  readonly init: ProvidersFetchInit | undefined;
}

function stub(
  response: Partial<ProvidersFetchResponse> & { body?: unknown },
  calls: Recorded[] = [],
) {
  return {
    discoverPort: async () => 5123,
    fetch: async (url: string, init?: ProvidersFetchInit): Promise<ProvidersFetchResponse> => {
      calls.push({ url, init });
      return {
        ok: response.ok ?? true,
        status: response.status ?? 200,
        json: response.json ?? (async () => response.body),
      };
    },
  };
}

const OPENROUTER = {
  id: "openrouter",
  label: "OpenRouter",
  kind: "cloud",
  enabled: true,
  needsKey: true,
  configured: true,
  keySource: "keychain",
  baseUrl: "https://openrouter.ai/api/v1",
};

describe("parseProviderList", () => {
  it("keeps known providers and drops malformed entries", () => {
    const list = parseProviderList({
      providers: [
        OPENROUTER,
        { id: "unknown" },
        "nope",
        { ...OPENROUTER, id: "ollama", needsKey: false, kind: "local" },
      ],
    });
    expect(list.map((entry) => entry.id)).toEqual(["openrouter", "ollama"]);
    expect(list[1]?.needsKey).toBe(false);
    expect(list[1]?.kind).toBe("local");
  });

  it("answers an empty list for a malformed payload", () => {
    expect(parseProviderList(null)).toEqual([]);
    expect(parseProviderList({ providers: "x" })).toEqual([]);
  });
});

describe("parseProviderModels", () => {
  it("shapes entries as catalog models with the provider's route", () => {
    const parsed = parseProviderModels("anthropic", {
      models: [
        { id: "claude-sonnet-5-5", modality: "vision" },
        { id: "claude-sonnet-5-5", modality: "text" },
        { id: " ", modality: "text" },
        { id: "claude-haiku-5-5" },
      ],
      fetchedAt: "2026-10-27T10:00:00+00:00",
    });
    expect(parsed?.models).toEqual([
      { id: "claude-sonnet-5-5", modality: "vision", endpointStyle: "anthropic-messages" },
      { id: "claude-haiku-5-5", modality: "text", endpointStyle: "anthropic-messages" },
    ]);
    expect(parsed?.fetchedAt).toBe("2026-10-27T10:00:00+00:00");
  });

  it("rejects a payload without a model array", () => {
    expect(parseProviderModels("openai", { models: null })).toBeNull();
  });

  it("maps each provider to the route the core uses", () => {
    expect(endpointStyleOf("gemini")).toBe("google");
    expect(endpointStyleOf("ollama")).toBe("openai-completions");
  });
});

describe("transport", () => {
  it("reports the core as not running without calling fetch", async () => {
    const calls: Recorded[] = [];
    const deps = { ...stub({ body: {} }, calls), discoverPort: async () => null };
    await expect(listProviders(deps)).resolves.toEqual({
      available: false,
      detail: CORE_NOT_RUNNING,
    });
    expect(calls).toHaveLength(0);
  });

  it("sends the key once, in a PUT body, to the loopback core", async () => {
    const calls: Recorded[] = [];
    const result = await setProviderKey("openrouter", SECRET, stub({ body: OPENROUTER }, calls));
    expect(result.available).toBe(true);
    expect(calls).toHaveLength(1);
    expect(calls[0]?.url).toBe("http://127.0.0.1:5123/providers/openrouter/key");
    expect(calls[0]?.url).not.toContain(SECRET);
    expect(calls[0]?.init?.method).toBe("PUT");
    expect(JSON.parse(calls[0]?.init?.body ?? "{}")).toEqual({ key: SECRET });
  });

  it("surfaces the core's error detail, never the key", async () => {
    const result = await setProviderKey(
      "openrouter",
      SECRET,
      stub({ ok: false, status: 503, body: { detail: "The system keychain is not available." } }),
    );
    expect(result).toEqual({ available: false, detail: "The system keychain is not available." });
  });

  it("falls back to the status code when the error has no detail", async () => {
    const result = await deleteProviderKey(
      "openai",
      stub({
        ok: false,
        status: 500,
        json: async () => {
          throw new Error("not json");
        },
      }),
    );
    expect(result).toEqual({ available: false, detail: "the core answered HTTP 500" });
  });

  it("turns a network failure into data", async () => {
    const result = await testProvider("ollama", {
      discoverPort: async () => 5123,
      fetch: async () => {
        throw new TypeError("Failed to fetch");
      },
    });
    expect(result.available).toBe(false);
    expect(result.available ? "" : result.detail).toContain("Failed to fetch");
  });

  it("passes a failed connection test through as a result, not an error", async () => {
    const result = await testProvider(
      "ollama",
      stub({ body: { ok: false, detail: "Ollama is not running at http://127.0.0.1:11434" } }),
    );
    expect(result).toEqual({
      available: true,
      value: { ok: false, detail: "Ollama is not running at http://127.0.0.1:11434" },
    });
  });

  it("fetches a model list", async () => {
    const result = await fetchProviderModels(
      "lmstudio",
      stub({
        body: { models: [{ id: "qwen3-4b", modality: "text" }], fetchedAt: "2026-10-27T10:00:00Z" },
      }),
    );
    expect(result.available && result.value.models.map((model) => model.id)).toEqual(["qwen3-4b"]);
  });
});
