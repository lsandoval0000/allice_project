/**
 * `memoryApi` — the failure shapes, with no socket and no Tauri runtime.
 *
 * This is the seam node 6(g) pins: a missing port, an HTTP error and a malformed payload all come
 * back as data, never as a rejected promise, so the Memory tab can draw "memory is off" instead
 * of breaking the settings window.
 */

import { describe, expect, it } from "vitest";

import {
  editFact,
  forgetFact,
  loadEpisodes,
  loadFacts,
  loadMemoryStatus,
  type MemoryApiDeps,
  type MemoryFetchLike,
  type MemoryFetchResponse,
  parseMemorySearch,
  rebuildMemoryIndex,
  resetMemory,
  searchMemory,
  unavailableStatus,
} from "./memoryApi";

function response(body: unknown, status = 200): MemoryFetchResponse {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => body,
  };
}

interface Call {
  readonly url: string;
  readonly method: string;
  readonly body: string | undefined;
}

function depsWith(
  reply: MemoryFetchResponse,
  calls: Call[] = [],
  port: number | null = 41234,
): MemoryApiDeps {
  const fetch: MemoryFetchLike = async (url, init) => {
    calls.push({ url, method: init?.method ?? "GET", body: init?.body });
    return reply;
  };
  return { discoverPort: async () => port, fetch };
}

/** A transport that fails, the way a refused socket does. */
function depsThatThrow(error: Error): MemoryApiDeps {
  const fetch: MemoryFetchLike = async () => {
    throw error;
  };
  return { discoverPort: async () => 41234, fetch };
}

const STATUS = {
  available: true,
  enabled: true,
  detail: null,
  facts: 3,
  episodes: 2,
  messages: 9,
  embedded: true,
  model: "BAAI/bge-small-en-v1.5",
  extractor: true,
  pendingExtractions: 1,
  droppedExtractions: 0,
  failedExtractions: 0,
};

describe("memoryApi — reads", () => {
  it("parses the status the sidecar reports", async () => {
    const calls: Call[] = [];
    const status = await loadMemoryStatus(depsWith(response(STATUS), calls));

    expect(status).toMatchObject({ available: true, facts: 3, episodes: 2, embedded: true });
    expect(calls[0]?.url).toBe("http://127.0.0.1:41234/memory/status");
    expect(calls[0]?.method).toBe("GET");
  });

  it("reports a missing port as unavailable instead of throwing", async () => {
    const status = await loadMemoryStatus(depsWith(response(STATUS), [], null));

    expect(status.available).toBe(false);
    expect(status.detail).toContain("not running");
    expect(status.facts).toBe(0);
  });

  it("reports an HTTP error as unavailable data, using the server's own detail", async () => {
    const facts = await loadFacts(depsWith(response({ detail: "boom" }, 500)));

    expect(facts.available).toBe(false);
    expect(facts.facts).toEqual([]);
    expect(facts.detail).toBe("boom");
  });

  it("survives a fetch that rejects", async () => {
    const episodes = await loadEpisodes(depsThatThrow(new Error("ECONNREFUSED")));

    expect(episodes.available).toBe(false);
    expect(episodes.detail).toContain("ECONNREFUSED");
  });

  it("drops malformed entries instead of failing the whole response", async () => {
    const facts = await loadFacts(
      depsWith(
        response({
          available: true,
          detail: null,
          facts: [
            { id: 1, text: "Vive en Madrid." },
            { id: "nope", text: "sin id" },
            "not-an-object",
          ],
        }),
      ),
    );

    expect(facts.available).toBe(true);
    expect(facts.facts.map((fact) => fact.text)).toEqual(["Vive en Madrid."]);
  });

  it("answers a payload that is not an object with an unavailable parse", () => {
    const parsed = parseMemorySearch("nope");

    expect(parsed.available).toBe(false);
    expect(parsed.facts).toEqual([]);
    expect(parsed.episodes).toEqual([]);
  });

  it("encodes the search query into the URL", async () => {
    const calls: Call[] = [];
    const result = await searchMemory(
      "¿cómo me llamo?",
      depsWith(response({ available: true, facts: [], episodes: [] }), calls),
    );

    expect(result.available).toBe(true);
    expect(calls[0]?.url).toContain("/memory/search?q=%C2%BFc%C3%B3mo%20me%20llamo%3F");
  });
});

describe("memoryApi — mutations", () => {
  it("posts the edit with the new text", async () => {
    const calls: Call[] = [];
    const result = await editFact(
      7,
      "Vive en Barcelona.",
      depsWith(
        response({ available: true, detail: null, fact: { id: 7, text: "Vive en Barcelona." } }),
        calls,
      ),
    );

    expect(result).toEqual({ ok: true, available: true, detail: null });
    expect(calls[0]?.url).toBe("http://127.0.0.1:41234/memory/facts/7");
    expect(calls[0]?.method).toBe("POST");
    expect(JSON.parse(calls[0]?.body ?? "{}")).toEqual({ text: "Vive en Barcelona." });
  });

  it("uses POST for forget — never DELETE, which the CORS list refuses", async () => {
    const calls: Call[] = [];
    await forgetFact(7, depsWith(response({ available: true, id: 7, forgotten: true }), calls));

    expect(calls[0]?.url).toBe("http://127.0.0.1:41234/memory/facts/7/forget");
    expect(calls[0]?.method).toBe("POST");
  });

  it("posts the typed confirmation for a reset", async () => {
    const calls: Call[] = [];
    await resetMemory(
      "FORGET",
      depsWith(response({ available: true, deleted: 4, facts: 0 }), calls),
    );

    expect(calls[0]?.url).toBe("http://127.0.0.1:41234/memory/reset");
    expect(JSON.parse(calls[0]?.body ?? "{}")).toEqual({ confirm: "FORGET" });
  });

  it("reports a refused action with the server's own detail", async () => {
    const result = await resetMemory(
      "not-the-word",
      depsWith(response({ detail: 'send {"confirm": "FORGET"} to erase all memory' }, 409)),
    );

    expect(result.ok).toBe(false);
    expect(result.available).toBe(true);
    expect(result.detail).toContain("FORGET");
  });

  it("reports memory being off as unavailable data", async () => {
    const result = await rebuildMemoryIndex(
      depsWith(
        response({ available: false, detail: "memory is disabled in this process", facts: 0 }),
      ),
    );

    expect(result).toEqual({
      ok: false,
      available: false,
      detail: "memory is disabled in this process",
    });
  });

  it("never throws, whatever the transport does", async () => {
    const outcome = await editFact(7, "x", depsThatThrow(new Error("socket closed")));

    expect(outcome.ok).toBe(false);
    expect(outcome.available).toBe(false);
    expect(outcome.detail).toContain("socket closed");
  });
});

describe("memoryApi — the empty status", () => {
  it("carries the reason and no counts", () => {
    expect(unavailableStatus("memory is disabled")).toMatchObject({
      available: false,
      enabled: false,
      facts: 0,
      episodes: 0,
      messages: 0,
      detail: "memory is disabled",
    });
  });
});
