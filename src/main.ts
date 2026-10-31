import "./pages/chat/chat.css";

import { APP_NAME, ROOT_ID, startChat } from "./pages/chat/chat";
import { maybeGpuHandoff } from "./pages/chat/gpuHandoff";
import { loadSettings } from "./shared/settings";

const root = document.getElementById(ROOT_ID);

if (root === null) {
  console.error(`[allice] #${ROOT_ID} container missing - frontend bootstrap aborted`);
} else {
  document.title = APP_NAME;
  // Mounts the window and starts the sidecar handshake (port -> health -> event stream).
  startChat(root);
  // SP-10 1.2: only a launch carrying `--gpu-setup` has a pending source, and the helper never
  // rejects, so a normal launch is unchanged.
  void maybeGpuHandoff();
}

// The chat window is the only window guaranteed to exist, so it owns the settings bootstrap:
// first run creates `%APPDATA%\Allice\settings.json`, an unreadable document is preserved and
// replaced instead of being clobbered later. The settings window reuses the same document.
void loadSettings().catch((error: unknown) => {
  console.error("[allice] settings bootstrap failed", error);
});
