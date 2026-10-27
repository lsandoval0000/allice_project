/**
 * Unit tests for the header key pill copy.
 *
 * No DOM here: the wording is a pure function of the chat provider and its `GET /providers`
 * entry, and the loader must degrade to `null` when the core cannot be asked.
 */

import { describe, expect, it } from "vitest";

import { KEY_STATUS_ID, keyStatusView, readProviderStatus } from "./keyStatus";
import type { ProviderStatus } from "./providersApi";

function status(overrides: Partial<ProviderStatus> = {}): ProviderStatus {
  return {
    id: "opencode",
    label: "opencode-go",
    kind: "cloud",
    enabled: true,
    needsKey: true,
    configured: false,
    keySource: null,
    baseUrl: "https://opencode.ai/inference/go/openai/v1",
    ...overrides,
  };
}

describe("key status copy", () => {
  it("confirms a detected key and says where it is read, never a value", () => {
    const view = keyStatusView("opencode", status({ configured: true, keySource: "env" }));
    expect(view.kind).toBe("present");
    expect(view.text).toBe("opencode-go key detected");
    expect(view.detail).toContain("ALLICE_OPEN_CODE_SUBSCRIPTION_KEY");
    expect(
      keyStatusView("opencode", status({ configured: true, keySource: "keychain" })).detail,
    ).toContain("keychain");
  });

  it("names the provider, the tab and the variable when the key is missing", () => {
    const view = keyStatusView(
      "openrouter",
      status({ id: "openrouter", label: "OpenRouter", configured: false }),
    );
    expect(view.kind).toBe("missing");
    expect(view.text).toContain("OpenRouter key missing");
    expect(view.text).toContain("Providers");
    expect(view.text).toContain("ALLICE_OPENROUTER_API_KEY");
  });

  it("does not ask a local provider for a key", () => {
    const view = keyStatusView(
      "ollama",
      status({
        id: "ollama",
        kind: "local",
        needsKey: false,
        configured: true,
        baseUrl: "http://127.0.0.1:11434",
      }),
    );
    expect(view.kind).toBe("present");
    expect(view.text).toContain("no key needed");
  });

  it("reports an unknown state instead of guessing", () => {
    const view = keyStatusView("anthropic", null);
    expect(view.kind).toBe("unknown");
    expect(view.text).toContain("Anthropic");
    expect(view.text).toContain("unavailable");
  });

  it("keeps the element id the runtime evidence reads", () => {
    expect(KEY_STATUS_ID).toBe("key-status");
  });
});

describe("readProviderStatus", () => {
  it("degrades to null when the core is not running", async () => {
    await expect(
      readProviderStatus("opencode", { discoverPort: async () => null }),
    ).resolves.toBeNull();
  });

  it("picks the requested provider out of the list", async () => {
    const found = await readProviderStatus("gemini", {
      discoverPort: async () => 4000,
      fetch: async () => ({
        ok: true,
        status: 200,
        json: async () => ({
          providers: [
            status(),
            status({
              id: "gemini",
              label: "Google Gemini",
              configured: true,
              keySource: "keychain",
            }),
          ],
        }),
      }),
    });
    expect(found?.id).toBe("gemini");
    expect(found?.keySource).toBe("keychain");
  });
});
