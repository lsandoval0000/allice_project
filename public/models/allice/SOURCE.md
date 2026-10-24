# `public/models/allice/` — provenance and terms

The bundled Live2D Cubism 3 model pack that the avatar overlay renders. Read this
file before touching anything under `public/models/`.

## What was changed when vendoring

Copied — never moved — from the owner's pack (`D:\Users\Luis\Downloads\allice models\allice_model\`,
vendored 2026-10-26), with the pack's own names normalized so the paths survive URL handling in Vite
dev and Tauri's custom protocol:

| Source (owner's pack)                      | Here                            |
| ------------------------------------------ | ------------------------------- |
| `allice_model.model3.json`                 | `allice.model3.json`            |
| `allice_model.moc3`                        | `allice.moc3`                   |
| `allice_model.4096/texture_00.png`         | `textures/texture_00.png`       |
| `allice_model.4096/texture_01.png`         | `textures/texture_01.png`       |
| `allice_model.physics3.json`               | `allice.physics3.json`          |
| `allice_model.cdi3.json`                   | `allice.cdi3.json`              |
| `exp/1…8.exp3.json`                        | `exp/1…8.exp3.json` (unchanged) |

Everything except the manifest is **byte-identical** to the source; only `allice.model3.json` was
edited, in exactly six places: the five path fields (`Moc`, `Textures[0]`, `Textures[1]`, `Physics`,
`DisplayInfo`) were rewritten to the names above, idle behaviour is
code-driven (breath, sine tracks, blink), not authored motion, so the only motion source stays the
code (`src/pages/overlay/idle.ts` + the engine's blink/breath). `"Version": 3`, the whole `Groups`
block — including the **populated** `LipSync` group (`Ids: ["ParamMouthOpenY"]`, unlike the previous
pack's empty one) and `EyeBlink` — `HitAreas` and every `Expressions[].Name`/`File` are untouched;
the eight expression names stay in Chinese (捂脸 / 比耶 / 照相 / 脸红 / 黑脸 / 哭 / 流汗 / 星星)
because they are the author's labels, not UI copy. Unlike the previous pack, the expression `File`
values already point into `exp/` correctly, so there is no latent 404 in the manifest.

## Terms

- Use is **non-commercial only**.
- **Redistribution is allowed for non-commercial use**.

The Cubism **core** under `public/live2d/` has its own separate obligations
(`public/live2d/README.md`); nothing here changes those.

## Notes on what is deliberately absent

Recorded in the sub-plan, `allice-avatar-overlay.md` (node 2.1, re-run):

- **`motions/` is not vendored and the manifest's `Motions` block is stripped.** The code-driven
  idle/blink/sway (node 7.1) is the only motion source; the engine's motion manager therefore has
  nothing to play, by decision of the pack's owner.
- **No `Pose`, no `UserData`, no `Layout`** — the manifest defines none; its top-level keys are
  exactly `Version`, `FileReferences`, `Groups`, `HitAreas`.
- **No `LICENSE-model.txt`**. This is stated explicitly rather than faked with a placeholder file.

## Verification

SHA-256 of the vendored files (`Get-FileHash -Algorithm SHA256`):

| File                      | SHA-256                                                            | Size        |
| ------------------------- | ------------------------------------------------------------------ | ----------- |
| `allice.moc3`             | `5341BB78CB7243C30422F96F49D4E8F211786E29C120FDEBEE4F2DDC1E3DFCC0` | 3,736,768 B |
| `textures/texture_00.png` | `EACD633196615428919ACB36BD17018A7AFC3086F4B19F4072140F9734C26EFF` | 5,675,815 B |
| `textures/texture_01.png` | `490954B159BB2D527A6ACE5A33129BEC4114E25307B06C39B8211963EF98232B` | 4,616,158 B |
| `allice.physics3.json`    | `1990B626A7EC33E47C6DF4CA202ADC1A6738C9455FD163A9F0801BC2BBA9E9E9` | 113,067 B   |
| `allice.cdi3.json`        | `7AD7DE43C958026AA9F8581F2F4CBF82AAC058E1C4D2AFCECB4555C1C5C88C16` | 26,556 B    |
| `allice.model3.json`      | `1CED94EB0A3C564A7E2014F80996781BAE39670BAF0A19649D3C9FCF7898C092` | 988 B       |

All thirteen payloads were hash-compared against the source pack and match exactly (the manifest row
above is the edited result — its pristine source bytes live only in the source pack). Re-check a
copy with:

```powershell
Get-FileHash public/models/allice/allice.moc3 -Algorithm SHA256
```

One caveat when re-verifying on Windows: this machine has `core.autocrlf=true` and the JSON payloads
are LF, so a **fresh checkout** may present the text files with CRLF while the blob git stored is the
vendored byte sequence. The three binaries (`.moc3`, both PNGs) are unaffected — git treats them as
binary. If a JSON hash ever looks off, compare the blob instead of the working copy:
`git cat-file blob :public/models/allice/allice.physics3.json` piped through `Get-FileHash`.

**Do not reformat these files.** The manifest keeps tab indentation, and the JSON
payloads are byte-faithful copies — `biome.json` excludes `public/models/allice/*.json` and
`public/models/allice/exp/` for exactly that reason.
