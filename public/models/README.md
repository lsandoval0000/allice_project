# `public/models/` — bundled Live2D model packs

Static model bytes served by Vite from `/models/…` (`public/` → `dist/`, and Tauri serves `dist`), so
the overlay can load the avatar with no asset protocol, no `convertFileSrc` and no file picker. The
model library is a closed list: one pack, `allice/`.

## Layout

```text
public/models/
├── README.md              # this file
└── allice/                #
    ├── SOURCE.md          # 
    ├── allice.model3.json # manifest
    ├── allice.moc3        # 3,736,768 B
    ├── textures/
    │   ├── texture_00.png # 5,675,815 B (4096²)
    │   └── texture_01.png # 4,616,158 B (4096²)
    ├── allice.physics3.json
    ├── allice.cdi3.json   # standard parameter ids
    └── exp/1…8.exp3.json  # the 8 art toggles (custom params, not moods)
```

The overlay loads exactly one URL, `MODEL_URL` in `src/pages/overlay/model.ts`:

```text
/models/allice/allice.model3.json
```

## Rules that keep this directory honest

- **Terms:** the pack is **non-commercial only**; **redistribution is allowed for non-commercial use**.
  The full assertion live in `allice/SOURCE.md`. Read it before touching this directory. The Cubism core under
  `public/live2d/` carries its own separate obligations, unaffected by this.
- **File names stay lower-case and space-free.** The owner's pack ships `allice_model.*` files and an
  `allice_model.4096/` texture folder; those names were normalized once at vendoring (`allice.*`,
  `textures/`) and the manifest rewritten, so nothing here depends on URL percent-encoding through
  Vite dev or Tauri's custom protocol. Do not reintroduce a spaced or underscored name, and do not
  rename a file without editing the manifest and `SOURCE.md` alike.
- **Bytes are evidence.** Every payload is byte-identical to the source pack and its SHA-256 values
  are recorded in `SOURCE.md`; the JSON payloads are faithful copies with the author's tab
  indentation. `biome.json` excludes the pack's JSON payloads (`public/models/allice/*.json` and
  `exp/`) precisely so no formatter rewrites them — a "tidied" manifest invalidates the recorded
  hashes and the provenance claim.
- **Nothing is fetched at build or run time.** These are vendored files, not downloads; there is no
  upstream URL to add and no CDN to depend on.
- **Never add a second pack or a user-supplied model path** in v1. It is not a feature gap to close
  later without a licence review: a general "load any Live2D model" tool is Live2D's _Expandable
  Applications_ category, the one case an individual is not exempt from on the SDK side
  (`public/live2d/README.md`), and a second pack would need its own terms record beside it.

The runtime side of the avatar (engine, core, parameters, lip sync, roaming) is documented in
`public/live2d/README.md` and in the sub-plan `.aiw/plans/allice-avatar-overlay.md`.
