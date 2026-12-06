# Spoken-text sanitization (URLs and emojis)

The avatar's text-to-speech must not read URL references aloud, and emojis must be
interpreted (or silently dropped) instead of being read. Chat display is unchanged: it keeps
showing full references and emojis.

## Specs

- S1: The text-to-speech part must not read references aloud. Original request: "make sure
  that when a response is given back to the user, the text to speach part do not read loud the
  references, you can see it on chat but do not need to hear the avatar read the whole url
  reference".
- S2: The text-to-speech must not read emojis; interpret them when a transformation exists,
  otherwise ignore them. Original request: "also make sure that the text to speach do no read
  emojis, if possible, instead or reading, interpret it and act according to that, for example, a
  smiling face emoji -> hahaha and soo on, if not possible to transform it, just ignore it".
- S3: Chat display is untouched — `reply.delta` text and the chat window keep URLs and emojis
  exactly as today; only the spoken string is rewritten.

## Design decisions (frozen, parent)

- Seam: `_sanitise()` in `core/allice_core/voice/tts.py` (~507-517), invoked per released
  segment by `SentenceChunker.feed/flush` (~387, 396) — the one place where spoken text already
  diverges from the displayed reply (markdown emphasis is already speech-only there).
- URL handling: strip `http://`, `https://` and `www.` URLs; for a markdown link
  `[label](url)` keep the label, drop the URL; if a segment becomes empty after stripping, it
  is not spoken.
- Emoji handling: a small frozen mapping table per the user's example —
  laughter/smile family (e.g. 😀😄😁😆😂🤣🙂😊) → "hahaha"; crying (😢😭) → "aww";
  surprised/wow (😮😲😳) → "wow". Every other emoji or graphic codepoint (including
  variation selectors, skin-tone modifiers, ZWJ sequences) is dropped, so nothing
  unrecognizable is ever spelled out.
- No engine change: Kokoro/espeak keep receiving plain sanitized sentences.

## Tasks

| ID  | Specs | Route | Commit |
| --- | --- | --- | --- |
| T1  | S1, S2, S3 | Spoken-text sanitization in `core/allice_core/voice/tts.py` + tests + README note | `0f6e515` |

## Log

- L1 (2026-12-06): "go with the follow ups, also make sure that when a response is given back
  to the user, the text to speach part do not read loud the references, you can see it on chat
  but do not need to hear the avatar read the whole url reference, also make sure that the text
  to speach do no read emojis, if possible, instead or reading, interpret it and act according
  to that, for example, a smiling face emoji -> hahaha and soo on, if not possible to
  transform it, just ignore it" — the follow-up half went to `odd/tasks/web-search.md` L10;
  this document covers the spoken-text half.
- L2 (2026-12-06): Explorer map (`gentle-ai-explore`, read-only): spoken text originates from
  `reply.delta`, consumed by `VoiceSpeechPipeline._apply`
  (`core/allice_core/voice/speech.py:456-480`); display and speech already diverge only inside
  `SentenceChunker._sanitise()` (`core/allice_core/voice/tts.py:507-517`); no URL or emoji
  handling exists anywhere today; the natural seam is `_sanitise()`, which never touches
  `reply.delta`. Test homes: `core/tests/voice/test_tts.py` (pure chunker) and
  `core/tests/voice/test_speak.py` (integration, `RecordingPlayer.sentences`).
- L3 (2026-12-06): T1 done and committed as `0f6e515` (+382/-29). Discovery during
  implementation: the `_sanitise` seam alone was insufficient — the chunker treated `https:`
  as a clause mark and URL dots as sentence ends, so a cited link was spoken as fragments;
  fixed with same-length URL masking used only for the boundary scan inside `tts.py`. Emoji
  table as shipped: 19 entries (11 laughter/smile → "hahaha", 3 crying → "aww", 5 surprised
  → "wow"); all other graphic codepoints dropped (flags, skin tones, ZWJ, variation
  selectors); keycap digits kept (a digit is a word). One existing pin updated deliberately:
  the flag emoji 🇫🇷 is no longer spoken in the first-chunk test. Full core suite 1637 passed;
  focused 96 passed (spot-checked by parent; 2 GPU-marker deselections unchanged).
