import { defineConfig } from "vitest/config";

export default defineConfig({
  test: {
    environment: "node",
    // `src/` holds the app suites; `scripts/` pins the build/release tooling (the version sync
    // stamps five manifests and both CI guards parse literals). Both must run in this one command,
    // otherwise the scripts suite only runs when someone remembers an extra config.
    include: ["src/**/*.test.ts", "scripts/**/*.test.mjs"],
  },
});
