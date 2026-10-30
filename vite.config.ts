import { resolve } from "node:path";
import { defineConfig } from "vite";

// Tauri sets TAURI_DEV_HOST when the dev server must be reachable from a device.
const devHost = process.env.TAURI_DEV_HOST;

// https://v2.tauri.app/start/frontend/vite/
export default defineConfig({
  clearScreen: false,
  server: {
    port: 1420,
    strictPort: true,
    host: devHost || false,
    hmr: devHost ? { protocol: "ws", host: devHost, port: 1421 } : undefined,
    watch: {
      // Rust and Python are built by their own toolchains; watching them only
      // triggers spurious page reloads while `tauri dev` recompiles.
      ignored: ["**/src-tauri/**", "**/core/**"],
    },
  },
  build: {
    // WebView2 ships a Chromium recent enough for the ES2022 baseline.
    target: "chrome110",
    sourcemap: true,
    // One document per window: `chat` keeps `index.html`, `settings` loads `settings.html`,
    // `overlay` loads `overlay.html`, `confirm` loads `confirm.html` and `wizard` loads
    // `wizard.html`. All five must be emitted for the production build, and each entry file
    // lives at the repo root so `dist/<name>.html` keeps its name.
    rolldownOptions: {
      input: {
        main: resolve(import.meta.dirname, "index.html"),
        settings: resolve(import.meta.dirname, "settings.html"),
        overlay: resolve(import.meta.dirname, "overlay.html"),
        confirm: resolve(import.meta.dirname, "confirm.html"),
        wizard: resolve(import.meta.dirname, "wizard.html"),
      },
    },
  },
});
