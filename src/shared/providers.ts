/**
 * The model providers a slot can route through (GR-007).
 *
 * Mirrors `core/allice_core/llm/providers.py` — that registry is authoritative for key variables
 * and routing; this one carries what the Settings window draws. opencode-go is the default for
 * every slot, so a document written before providers existed keeps its behaviour.
 */

export const PROVIDER_IDS = [
  "opencode",
  "openrouter",
  "openai",
  "anthropic",
  "gemini",
  "ollama",
  "lmstudio",
] as const;

export type ProviderId = (typeof PROVIDER_IDS)[number];

/** Every provider except opencode-go, which keeps its own `opencode` settings section. */
export type ExtraProviderId = Exclude<ProviderId, "opencode">;

export const EXTRA_PROVIDER_IDS: readonly ExtraProviderId[] = PROVIDER_IDS.filter(
  (id): id is ExtraProviderId => id !== "opencode",
);

export const DEFAULT_PROVIDER: ProviderId = "opencode";

export interface ProviderMeta {
  readonly label: string;
  readonly kind: "cloud" | "local";
  readonly needsKey: boolean;
  /** The environment variable that overrides the keychain; `null` for keyless providers. */
  readonly keyEnv: string | null;
  readonly defaultBaseUrl: string;
}

export const PROVIDER_META: Readonly<Record<ProviderId, ProviderMeta>> = Object.freeze({
  opencode: {
    label: "opencode-go",
    kind: "cloud",
    needsKey: true,
    keyEnv: "ALLICE_OPEN_CODE_SUBSCRIPTION_KEY",
    defaultBaseUrl: "https://opencode.ai/inference/go/openai/v1",
  },
  openrouter: {
    label: "OpenRouter",
    kind: "cloud",
    needsKey: true,
    keyEnv: "ALLICE_OPENROUTER_API_KEY",
    defaultBaseUrl: "https://openrouter.ai/api/v1",
  },
  openai: {
    label: "OpenAI",
    kind: "cloud",
    needsKey: true,
    keyEnv: "ALLICE_OPENAI_API_KEY",
    defaultBaseUrl: "https://api.openai.com/v1",
  },
  anthropic: {
    label: "Anthropic",
    kind: "cloud",
    needsKey: true,
    keyEnv: "ALLICE_ANTHROPIC_API_KEY",
    defaultBaseUrl: "https://api.anthropic.com",
  },
  gemini: {
    label: "Google Gemini",
    kind: "cloud",
    needsKey: true,
    keyEnv: "ALLICE_GEMINI_API_KEY",
    defaultBaseUrl: "https://generativelanguage.googleapis.com",
  },
  ollama: {
    label: "Ollama",
    kind: "local",
    needsKey: false,
    keyEnv: null,
    defaultBaseUrl: "http://127.0.0.1:11434",
  },
  lmstudio: {
    label: "LM Studio",
    kind: "local",
    needsKey: false,
    keyEnv: null,
    defaultBaseUrl: "http://127.0.0.1:1234/v1",
  },
});

export function isProviderId(value: unknown): value is ProviderId {
  return typeof value === "string" && (PROVIDER_IDS as readonly string[]).includes(value);
}
