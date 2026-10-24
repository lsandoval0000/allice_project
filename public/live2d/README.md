# `public/live2d/` — the vendored Cubism runtime

The avatar overlay renders a Cubism 3 model through `@jannchie/pixi-live2d-display`, which is MIT
but only the wrapper: the actual `.moc3` runtime core is Live2D's **proprietary** binary. It is not
distributed on npm (the `live2dcubismcore` npm package is an unrelated 2022 third-party upload with
invalid licence metadata — do **not** install it), so the file is taken once from the official SDK
and vendored here, byte for byte.

## Files

| File                      | Origin                                               | Size      |
| ------------------------- | ---------------------------------------------------- | --------- |
| `live2dcubismcore.min.js` | `CubismSdkForWeb-5-r.5/Core/live2dcubismcore.min.js` | 228,042 B |
| `LICENSE-live2d-core.txt` | `CubismSdkForWeb-5-r.5/Core/LICENSE.md` (verbatim)   | 520 B     |

`LICENSE-live2d-core.txt` is the licence text that travels with the core; it points at the two
agreements the download is governed by (Proprietary + Open Software). It is a `.txt` on purpose: it
is a verbatim third-party copy, so no formatter may rewrite its bytes.

## Provenance

- **Download URL:** <https://cubism.live2d.com/sdk-web/bin/CubismSdkForWeb-5-r.5.zip>
  (linked from <https://www.live2d.com/en/sdk/download/web/> — "Download the latest version")
- **SDK version:** `5-r.5`, build stamp `20260401T182224+0900` (from the SDK's `cubism-info.yml`),
  core commit `d96fa37f45ab8448936200c16a090ca9c2dc2945`
- **SDK zip SHA-256:** `67064A7FB1812CF502F5C4A03BFE12CC638C75A621BB4ACF06BB28763DF06BA0`
  (20,708,681 B)
- **Extracted:** 2026-10-26
- **`live2dcubismcore.min.js` SHA-256:**
  `8741F739779B5D5210872BD3D7D99F0F1E56E6C87409E7D26D6BB4B80AA1EF47`

Re-verify a placed copy with:

```powershell
Get-FileHash public/live2d/live2dcubismcore.min.js -Algorithm SHA256
```

After a fresh SDK download, extract **only** `Core/live2dcubismcore.min.js` (and
`Core/LICENSE.md`) — the rest of the SDK is the framework and samples, none of which this app uses.

## Licence

**`live2dcubismcore.min.js` is proprietary software of Live2D Inc.** It is redistributable only
under the terms of the _Live2D Proprietary Software License Agreement_
(<https://www.live2d.com/eula/live2d-proprietary-software-license-agreement_en.html>), which the
SDK's own `Core/RedistributableFiles.txt` allows for this file. Downloading or launching the SDK
constitutes consent to that agreement and to the _Live2D Open Software License Agreement_.

Development use is free; a _SDK Release License (Publication License Agreement)_ is required only
on release, and individuals / small-scale enterprises are exempt — **except** for "Expandable
Applications", which need prior review. Allice is a personal, non-distributed application, so it
must stay that way: do **not** turn the model path into a "load any Live2D model" feature, and do not
publish a release bundle that contains the model pack (see `public/models/README.md`).

## Rules that keep this file honest

- **Never fetch it at build or run time.** No `@latest` URL from `cubism.live2d.com` in
  `overlay.html`: Live2D's own SDK README warns the "Latest" endpoint can break feature
  compatibility, and a 24/7 overlay must not depend on a remote CDN.
- **Never upgrade it silently.** A new SDK means a new download, a new README hash and a re-run of
  the overlay's smoke gate (node 3.3) plus the fps check (node 10.2).
- The file is loaded by a classic `<script>` in `overlay.html`, before the module entry, because
  `Live2DCubismCore` has to exist as a global when the engine bundle initialises.
