# Vocabulary Book (backend canned phrases)

The Vocabulary Book is the backend counterpart to the Web UI i18n system. The Web UI uses next-intl, which
is **frontend-only** - backend and CLI text are explicitly out of its scope (see [I18N.md](I18N.md)). The
Vocabulary Book localizes the small set of **fixed phrases that the backend emits itself** - for example the
thinking-run "are you there?" nudge - so they can vary and follow the user's language **without an LLM call at
runtime**.

## Scope

- **In scope:** short, fixed phrases the backend sends to the user, where we want variation and the user's
  language but do not want to pay for an LLM call (e.g. the thinking-run nudge).
- **Out of scope:**
  - Full agent replies and proactive questions - the model already writes those in the user's language.
  - Web UI strings - handled by next-intl ([I18N.md](I18N.md), [TRANSLATION_SYSTEM.md](TRANSLATION_SYSTEM.md)).
  - Long-form or dynamic content.

## Architecture

- **Location:** `vaf/core/vocab/`.
- **Data format:** one JSON file per phrase **key** under `vaf/core/vocab/data/<key>.json`, mapping a 2-letter
  language code to a list of phrasings:

  ```json
  {
    "en": ["Hey {name}, you around?", "{name}, are you there?"],
    "de": ["Hey {name}, bist du da?", "{name}, alles klar bei dir?"]
  }
  ```

  A phrasing may contain `{placeholder}` tokens that are filled at pick time.
- **Seed:** `vaf/core/vocab/source/<key>.json` holds the hand-authored canonical phrasings (at least `en`,
  usually also `de`). The generator translates the `en` seed into other languages; seed languages are copied
  verbatim and never machine-translated.
- **Runtime never calls an LLM.** It only reads the generated `data/` JSON.

## File layout

```
vaf/core/vocab/
├── __init__.py          # API: pick(), phrasings(), resolve_user_language(), available_languages()
├── source/
│   └── <key>.json       # hand-authored seed (en) - the translation source
└── data/
    └── <key>.json       # generated: { "en": [...], "de": [...], "es": [...], ... }

scripts/
└── generate_vocab.py    # dev-time: translate the seed into many languages via the configured LLM
```

Current keys: `nudge` (thinking-run "are you there?"), the voice stack's
spoken lines (`voice_greeting`, `voice_greeting_anon`, `voice_tangled`,
`voice_delegate_ack`, and `voice_busy`, said when a speech queue turned a call turn away),
`speech_busy_text` (the written reply to a Telegram voice note the STT queue turned away), the speaker-confirmation texts (`speaker_confirm_*`),
the guided-enrollment script (`speaker_enroll_*`; its `questions` key is
consumed as a FULL ordered list via `phrasings()`, not `pick()`), and
`stopwords` - per-language function-word lists (not phrasings) consumed as
full lists, e.g. by the memory lexical-search query filter and by Cross Chat
Hint (`vaf/core/cross_chat.py`, which folds them once for umlaut-tolerant
comparison); new consumers should read them from here instead of hardcoding
word lists. Its German list is a **hand-authored seed** since the cross-chat
round: it started as a machine translation of the English one, and the words
that round needed were added to it directly, so `source/stopwords.json` now
carries `de` verbatim. A regeneration copies it rather than replacing it -
which is the point, because a fresh translation of the English seed would
silently drop those additions. `awareness_triggers`
follows the same word/phrase-list pattern: per-language cue phrases ("can you",
"remind me", "how do i", ...) that the voice reflex policy
(`vaf/core/voice_policy.py`, see [VOICE_REFLEX.md](../agents/VOICE_REFLEX.md))
substring-matches as its fast, no-LLM prefilter for "worth engaging".
`addressee_check` is the same list pattern: address-verification cues ("can you hear
me", "bist du da") that flag an ambiguous "was that meant for me?" from a non-owner
speaker; `addressee_clarify` is a normal phrasing list of the spoken responses
("meinst du mich?", "do you mean me?") the agent then asks.

## API

```python
from vaf.core import vocab

lang = vocab.resolve_user_language(user_scope_id, username)   # 'de', 'en', ...
text = vocab.pick("nudge", lang, scope=user_scope_id, name="Alice")
```

- **`pick(key, lang, scope=None, **fmt) -> str`** - returns one phrasing for `key` in `lang`, formatted with
  `**fmt`. Picks **rotate** per `(scope, key)` so consecutive calls differ. A missing `{placeholder}` returns
  the raw phrasing instead of raising. Returns `''` only if the key has no phrasings at all.
- **`resolve_user_language(user_scope_id=None, username=None) -> str`** - best-effort 2-letter language:
  `user_identity.preferred_language` (`vaf/auth/user_workspace.py`) → config `default_language` → `"en"`.
- **`available_languages(key) -> list[str]`** - languages a key currently has (diagnostics / the generator).

**Language fallback (in `pick`):** exact base language (`de-DE` → `de`) → `en` → first available. So a user
whose language is not yet in the book still gets a sensible English phrasing.

## Adding a new phrase key (how to expand later)

1. Create the seed `vaf/core/vocab/source/<key>.json` with at least an `en` list (5-6 short variants),
   optionally `de`. Use `{name}` (or other) placeholders as needed.
2. Generate the translations:
   ```bash
   python scripts/generate_vocab.py --key <key>
   ```
   This writes `vaf/core/vocab/data/<key>.json` for the built-in broad language set. A language that fails to
   translate is skipped (never written), so the data file is never corrupted; missing languages fall back to
   English at runtime.
3. Use it: `vocab.pick("<key>", vocab.resolve_user_language(scope, username), scope=scope, **fmt)`.

## Generating / expanding languages

`scripts/generate_vocab.py` translates the `en` seed into many languages via the configured LLM provider:

```bash
python scripts/generate_vocab.py                  # all default languages, keep ones already present
python scripts/generate_vocab.py --force          # re-generate every language (overwrite)
python scripts/generate_vocab.py --langs es,fr,ja  # only these
python scripts/generate_vocab.py --key nudge --provider deepseek
```

The default target set is a broad built-in list (the Web UI `languages.ts` is UI-only and currently minimal).
The script is **dev/build-time** tooling and requires a working LLM provider; the runtime does not depend on
it. Review generated phrasings before shipping - machine translations of casual idioms are not always perfect.

## Key reference (selected)

Not exhaustive - the full set of shipped keys is described in the prose above (the
`voice_*`, `speaker_confirm_*`, `speaker_enroll_*`, `stopwords` and reflex keys). The
table below spells out the nudge, voice-reflex and Front Office keys.

| Key | Used by | Placeholders |
|-----|---------|--------------|
| `nudge` | Thinking-run "are you there?" follow-up nudge (`_send_nudge`, `vaf/core/thinking_mode.py`) | `{name}` |
| `awareness_triggers` | Voice reflex policy fast prefilter, per-language cue phrases consumed as full lists via `phrasings()` (`vaf/core/voice_policy.py`); ~35 langs | none (word/phrase lists) |
| `addressee_check` | Voice reflex addressee-ambiguity detector, per-language address-check cues consumed as full lists (`voice_agent.wants_addressee_clarification`); ~35 langs | none (word/phrase lists) |
| `addressee_clarify` | Voice reflex "did you mean me?" spoken response (`voice_agent.addressee_clarify_line`); ~35 langs | none |
| `owner_claim` | Speaker-confirm spoofing detector: templates matched against a transcript to spot a non-owner claiming to BE the owner (`speaker_confirm.claims_to_be_owner`) | `{name}` (owner name) |
| `speaker_confirm_claim` | Speaker-confirm question when a non-owner claims to be the owner (`speaker_confirm.maybe_request_confirmation`, claim path) | `{score}` |
| `reask_pending` | Voice reflex in-call re-ask line: spoken when the agent re-asks its OWN question because the owner asked to repeat it (the pending-answer path in `voice_turn.VoiceTurnEngine.turn`, `voice_policy.answer_verdict`); ~35 langs | `{question}` |
| `confirm_yes` / `confirm_no` | Matched lexicons (not spoken): the affirmations and negations `speaker_confirm.parse_reply` accepts as an answer to "did you mean me?" / a confirmation card. LEADING match only, and NO is checked before YES because several languages embed an affirmation inside a negation; the built-in pattern stays as the fallback for elongations ("jaaa") and if the book cannot load | none (word/phrase lists) |
| `capability_denial` | Matched lexicon (not spoken): phrases in which a reply claims the agent CANNOT do something (`voice_agent.denies_capability`). Consumed by the belt that replaces such a denial with the delegate acknowledgement when a delegation survived every gate, so the spoken words follow the deed | none (phrase lists) |
| `engage_guest_cmd` | Voice reflex deterministic engage command: owner-to-agent imperatives ("answer her", "talk to the other person") matched as full lists to arm guest engagement without the LLM marker (`voice_agent.engage_command_match`); ~35 langs | none (phrase lists) |
| `speaker_recheck_confirm` | Voice reflex spoken line when a "did you mean me?" reply is affirmative but the voice did not verify: asks the owner to confirm on the screen/messenger card (`voice_agent.speaker_recheck_confirm_line`); ~35 langs | none |
| `contact_turn_failed` | The fixed sentence a contact gets on WhatsApp, Telegram or Discord instead of the error when the agent's turn for them failed (`_turn_error_text` in `vaf/core/headless_runner.py`, see [FRONT_OFFICE.md](../agents/FRONT_OFFICE.md#when-front-office-activates)), in the language on the contact's record, English otherwise. ONE phrasing per language on purpose: it is a fixed apology, and a rotating variant would only read as a different answer to the same failure. Polite address (German "Sie"), because the reader may be a stranger. The seven UI languages plus fr, es, ar | none |
| `automations_back` | The one notification after a start that brought automations from before the first account back (`owner_data._tell`). Per language three fixed texts: the title, the line above the ones that run again, the line above the ones that stay switched off; the switched-off ones are told first, each name on a line of its own. The seven UI languages | |
| `mail_left_behind` | The one notification after a start that left unsent mails and drafts behind, because the present mail store has no such account (`owner_data._tell`). Per language three fixed texts: the title, the text above the list of recipients and subjects, and the line that says how many more there are after ten. The seven UI languages | `{count}` |

## Related documentation

- [I18N.md](I18N.md) - Web UI internationalization (next-intl); the frontend counterpart.
- [TRANSLATION_SYSTEM.md](TRANSLATION_SYSTEM.md) - how UI strings are resolved per locale.
- [Thinking-Mode.md](../agents/Thinking-Mode.md) - the nudge and the follow-up flow that consume the `nudge` key.
