# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Style invariants a translated catalogue cannot be checked for by eye.

`test_i18n_catalog_parity.py` guards the SHAPE of the message catalogues: same
keys, same ICU arguments. It says nothing about what is inside a value, and the
two failure modes that matter most in a translation are both invisible to it.

The first is an identifier that got translated. A CLI command, a config key or a
file path inside a UI string is something the reader has to type back verbatim;
translating `debug_logs_enabled` or `vaf update --recover` turns working help
text into an instruction that cannot be followed. Nothing catches that in review
either, because the sentence around it still reads correctly.

The second is CJK typography, and it is not one rule set but one per language,
because on the rules that matter most the three disagree with each other. zh-CN
wants an ASCII space at every Chinese/Latin boundary; ja-JP forbids exactly that
space; ko-KR is a spaced script where the answer depends on what follows, a
particle closing up and a noun taking a space. zh and ja want full-width
punctuation, ko wants half-width. What all three share is the dash ban, the
single U+2026 ellipsis, and a single CLDR plural category, so an ICU `one {...}`
branch is dead code in every one of them.

Korean also carries a defect class the other two cannot have. Its postpositions
are selected by the final sound of the word in front of them, so a particle after
an ICU placeholder cannot be resolved at authoring time: it has to ship as the
doubled form, consonant part first, and the reversed order or a bare guess is
simply wrong for half the runtime values. After a Latin word or a counter the
same particle must be RESOLVED instead, from the Korean reading. None of this is
visible to a reviewer reading for meaning, and none of it is visible to a
reviewer who does not read Korean at all.

The locales listed here are the ones authored against those rules. `de.json` and
`en.json` predate them and are deliberately not included whole: they still carry
dashes outside the namespaces a sweep has reached, so adding them would assert a
state that does not exist. The dash ban holds for them namespace by namespace
instead, for every namespace already swept (`_DASH_SWEPT_NAMESPACES`).
"""
import json
import re
from pathlib import Path

import pytest

_MESSAGES = Path(__file__).resolve().parents[1] / "web" / "messages"
_REFERENCE = "en"

# Locales authored under the rules below. A new locale joins this list in the
# same change that adds its catalogue.
_STYLED_LOCALES = ["tr", "zh", "ja", "ko", "th"]

# de is the authoring master and en its translation; both predate the rules
# above and are exempt from them, but not from the checks that hold for any
# catalogue at all.
_ALL_LOCALES = ["de", "en"] + _STYLED_LOCALES

_CJK = r"[一-鿿]"
# Japanese runs include kana, which Chinese never does.
_JA = r"[぀-ヿ㐀-鿿]"
# Hangul syllables. Korean shares none of its letterforms with the other two.
_KO = r"[가-힣]"
# The full Thai block, consonants through the currency sign, so that the
# combining vowels and tone marks are inside the class and never split a match.
_TH = r"[ก-๛]"


def _load(locale):
    return json.loads((_MESSAGES / f"{locale}.json").read_bytes())


def _flatten(node, prefix=""):
    flat = {}
    for key, value in node.items():
        path = f"{prefix}.{key}" if prefix else key
        if isinstance(value, dict):
            flat.update(_flatten(value, path))
        elif isinstance(value, list):
            for i, item in enumerate(value):
                flat[f"{path}[{i}]"] = item
        else:
            flat[path] = value
    return flat


# --------------------------------------------------------------------------
# Identifiers the reader has to type back, so they may never be translated.
# --------------------------------------------------------------------------

# A path or a path-like fragment: ~/.vaf/config.json, /api/email/oauth/callback,
# logs/usage_*.log. Two segments minimum, so a bare word never qualifies.
_PATH = re.compile(r"~?/[A-Za-z0-9_.*-]+(?:/[A-Za-z0-9_.*-]+)+")
# snake_case with at least one underscore: debug_logs_enabled, gate_bypassed.
_SNAKE = re.compile(r"\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b")
# Literals with no shape a regex can generalise.
_LITERALS = (
    "vaf run",
    "vaf a2a export",
    "vaf update --recover",
    "vaf secure rotate-db",
    "vaf server provision",
    "vaf setup code",
    "sudo -v",
    "trust.json",
    "SKILL.md",
    "SHA-256",
    "GENESIS",
    "mcp_<server>_<tool>",
    "vaf_live_",
    "ghp_",
    "imap.example.com",
    "smtp.example.com",
    "deepseek-chat",
    "github.com/settings/tokens",
    # Labels of the Telegram and Discord interfaces the setup windows send the reader to: they
    # appear there in English, so the reader can only find them by these exact words.
    "/newbot",
    "BotFather",
    "OAuth2",
    "URL Generator",
    "Privileged Gateway Intents",
    "New Application",
    "Reset Token",
    "Install Link",
    "Authorization Flow",
    "Public Bot",
    # The folder VAF creates in the cloud (`SYNC_FOLDER_NAME` in vaf/cloud/base.py): the reader
    # looks for it by this name.
    "VAF Sync",
)


def _identifiers(text):
    if not isinstance(text, str):
        return set()
    # A sentence-final period sits inside the path character class, so strip the
    # punctuation a path never really ends in before comparing.
    paths = {match.rstrip(".,;:!?)") for match in _PATH.findall(text)}
    found = paths | set(_SNAKE.findall(text))
    found |= {lit for lit in _LITERALS if lit in text}
    return {ident for ident in found if ident}


@pytest.mark.parametrize("locale", _STYLED_LOCALES)
def test_identifiers_survive_translation(locale):
    reference = _flatten(_load(_REFERENCE))
    other = _flatten(_load(locale))
    lost = []
    for path, text in reference.items():
        translated = other.get(path)
        if not isinstance(translated, str):
            continue
        for ident in sorted(_identifiers(text)):
            if ident not in translated:
                lost.append(f"{path}: {ident!r} missing from {locale}.json")
    assert not lost, "translated identifier(s) the user has to type back:\n" + "\n".join(lost[:10])


# --------------------------------------------------------------------------
# The dash, banned in every form these catalogues could reach for. The wave
# dash pair is here because U+301C and U+FF5E look identical, are the Japanese
# habit for a numeric range, and silently break search and diffs against each
# other; a range is written with から instead.
# --------------------------------------------------------------------------

_DASHES = {"\u2014": "em dash", "\u2015": "horizontal bar", "\u2013": "en dash",
           "\u301c": "wave dash", "\uff5e": "fullwidth tilde", "\u223c": "tilde operator"}


# de and en are swept one namespace at a time. A namespace joins this list in
# the same change that sweeps it, the ratchet of `_DASH_FREE_FILES` in
# tests/test_public_repo_hygiene.py, so a swept namespace cannot regress while
# the rest of the catalogue still waits. A dotted name is a namespace nested
# inside another one, for a sweep that reached part of a top-level namespace.
_DASH_SWEPT_NAMESPACES = [
    (locale, namespace)
    for namespace in ("onboarding", "settings.botSetup", "settings.telegramWizard", "settings.discordWizard",
                      "settings.cloudWizard", "settings.cloudDashboard", "modals.skills", "modals.workflows",
                      "modals.tools", "modals.visibilityPicker")
    for locale in ("de", "en")
]


def _dash_hits(flat):
    hits = []
    for path, text in flat.items():
        if not isinstance(text, str):
            continue
        for char, name in _DASHES.items():
            if char in text:
                hits.append(f"{path}: {name} (U+{ord(char):04X})")
    return hits


@pytest.mark.parametrize("locale", _STYLED_LOCALES)
def test_no_dash_in_any_form(locale):
    hits = _dash_hits(_flatten(_load(locale)))
    assert not hits, f"{locale}.json uses a banned dash:\n" + "\n".join(hits[:10])


@pytest.mark.parametrize("locale,namespace", _DASH_SWEPT_NAMESPACES)
def test_a_swept_namespace_stays_dash_free(locale, namespace):
    node = _load(locale)
    for part in namespace.split("."):
        node = node[part]
    hits = _dash_hits(_flatten(node, namespace))
    assert not hits, f"{locale}.json {namespace} uses a banned dash:\n" + "\n".join(hits[:10])


# --------------------------------------------------------------------------
# Characters that render as nothing. They survive a copy, a review and a diff
# without being seen, and they change what a search matches. The temptation is
# specific to Thai, which has no space between words and where a zero-width
# space looks like a way to hand the browser a line-break opportunity: the
# shipped Thai UI strings of the browser this product embeds contain none, and
# rely on its own dictionary line-breaker instead. Every catalogue is checked,
# because none of these is a style choice.
# --------------------------------------------------------------------------

_INVISIBLES = {
    "\u200b": "zero-width space",
    "\u200c": "zero-width non-joiner",
    "\u200d": "zero-width joiner",
    "\u2060": "word joiner",
    "\u00ad": "soft hyphen",
    "\ufeff": "byte order mark",
}


@pytest.mark.parametrize("locale", _ALL_LOCALES)
def test_no_invisible_characters(locale):
    hits = []
    for path, text in _flatten(_load(locale)).items():
        if not isinstance(text, str):
            continue
        for char, name in _INVISIBLES.items():
            if char in text:
                hits.append(f"{path}: {name} (U+{ord(char):04X})")
    assert not hits, f"{locale}.json carries an invisible character:\n" + "\n".join(hits[:10])


# --------------------------------------------------------------------------
# Chinese typography.
# --------------------------------------------------------------------------

_HALFWIDTH_NEXT_TO_CJK = re.compile(rf"(?:{_CJK}[,;:!?]|[,;!?]\s*{_CJK})")
_BAD_ELLIPSIS = re.compile(r"\.\.\.|。。。|……")
# A Chinese run touching Latin/digits with no separating space.
_MISSING_SPACE = re.compile(rf"(?:{_CJK}[A-Za-z0-9]|[A-Za-z0-9]{_CJK})")
# A space that should not be there: full-width punctuation carries its own sidebearing.
_SPACE_AT_FULLWIDTH = re.compile(
    r"[ ]+[，。、；：？！）】》”]|[（【《“][ ]+|[，。、；：？！][ ]+(?![A-Za-z0-9$~/])"
)
# CLDR gives zh only "other"; an "one {" branch can never be selected.
_ICU_ONE_BRANCH = re.compile(r"plural[^}]*\bone\s*\{")

# Japanese: the space at a Latin boundary is the defect, not its absence, and a
# placeholder counts as a boundary because ICU fills it with a word.
_JA_STRAY_SPACE = re.compile(rf"(?:{_JA}[ ]+[A-Za-z0-9{{]|[A-Za-z0-9}}][ ]+{_JA})")
_HALFWIDTH_KATAKANA = re.compile(r"[｡-ﾟ]")
# Loanwords whose English ends in -er/-or/-ar keep the 長音符. Dropping it is the
# pre-2008 style and the loudest sign that a Japanese catalogue was not proofed.
_DROPPED_LONG_VOWEL = re.compile(
    r"(ユーザ|サーバ|コンピュータ|フォルダ|ブラウザ|プロバイダ|エディタ|フィルタ|パラメータ"
    r"|コンテナ|スピーカ|コネクタ)(?!ー)"
)
_WESTERN_QUOTES = re.compile(r"[“”]")
_KANJI_THAT_STAY_KANA = re.compile(r"全て|下さい|ヶ月")
_JA_HALFWIDTH_SENTENCE_PUNCT = re.compile(rf"{_JA}[,\.](?![0-9A-Za-z])")

# Korean postpositions are chosen by the final sound of the word in front of them,
# which is unknowable when that word is an ICU placeholder. The doubled form is the
# shipped answer, consonant part first; the reversed order and the slash form are
# both wrong, and a bare particle after a placeholder cannot be right for every value.
_KO_DOUBLED = r"(?:을\(를\)|이\(가\)|은\(는\)|과\(와\)|\(으\)로)"
_KO_REVERSED_PARTICLE = re.compile(r"를\(을\)|가\(이\)|는\(은\)|와\(과\)|\(이\)가|\(으로\)로|로\(으로\)")
_KO_BARE_PARTICLE = re.compile(r"\}(?!" + _KO_DOUBLED + r")(?:을|를|이|가|은|는|과|와|으로|로)(?![가-힣(])")
_KO_COPULA_AFTER_PLACEHOLDER = re.compile(r"\}(?:이에요|예요|이었|였|이라|라는)")
_KO_SPACED_PARTICLE = re.compile(r"\}\s+(?:을|를|이|가|은|는|과|와|으로|로)(?![가-힣])")
# A word whose reading ends in a vowel or in ㄹ takes 로, never 으로.
_KO_WRONG_EURO = re.compile(r"(?:파일|줄|일|Gmail|Google|URL|AGPL|이메일)으로")
# 수 is a dependent noun and is spaced on both sides.
_KO_MISSING_SPACE = re.compile(r"[할볼쓸읽갈올]수\s*(?:있|없)")
# Korean UI punctuation is half-width; the full-width set belongs to zh and ja.
_KO_FULLWIDTH = re.compile(r"[。、？！，．：（）「」『』]")
_KO_SPACE_BEFORE_ELLIPSIS = re.compile(r"[가-힣]\s+…")
_KO_HONORIFIC = re.compile(r"하십시오|시기 바랍니다|죄송합니다")

# --------------------------------------------------------------------------
# Thai typography. Thai is written without spaces between words, so the space
# is punctuation here rather than a word boundary: it separates clauses, and it
# is the required gap around anything written in another script. That inverts
# the Japanese rule in the same file, where a typed space at the same boundary
# is the defect.
# --------------------------------------------------------------------------

# A space is required on both sides of Latin text, digits and any placeholder
# carrying data of either kind. A placeholder that holds a Thai word closes up
# instead, so the catalogue must not contain one; every placeholder reached
# from Thai text here is filled from a backend value or a number.
_TH_MISSING_SPACE = re.compile(rf"(?:{_TH}[A-Za-z0-9{{]|[A-Za-z0-9}}]{_TH})")
# ครับ and ค่ะ mark the speaker's gender and คะ is their question form, so a
# product that uses them has to guess who is typing. Anchored on the right,
# because คะ also opens คะแนน (score) and นะ closes สถานะ (status).
_TH_PARTICLE = re.compile(r"(?:ครับ|ค่ะ|คะ)(?=$|[\s)\"”])")
# ท่าน is deferential address, out of register for a personal tool; the lookbehind
# keeps เท่านั้น and เท่า out of the match, which is the only word in this file
# that contains the sequence. ผม and ดิฉัน are the gendered first person and the
# product speaks as ฉัน; เขา and เธอ are the gendered third person the style guide
# replaces with a role noun; มัน is a colloquial inanimate pronoun that Thai
# product chrome does not use and that only appears when the English "it" was
# carried over. The last five need no lookaround: a tone mark separates เขา from
# the very common เข้า, so the bare substring never collides here.
_TH_HONORIFIC = re.compile(r"(?<!เ)ท่าน|ผม|ดิฉัน|เขา|เธอ|มัน")
# โปรด is what shipped Thai software says; กรุณา is the signage register.
_TH_KARUNA = re.compile(r"กรุณา")
# Thai running text carries no terminal period and no question or exclamation
# mark; a question is marked by ไหม or หรือเปล่า instead.
_TH_SENTENCE_PUNCT = re.compile(r"[?!]|\.\s*$")
_TH_THAI_DIGITS = re.compile(r"[๐-๙]")
# SARA AM is one character. Typed as NIKHAHIT plus SARA AA it looks identical,
# sorts differently and never matches a search for the composed form.
_TH_DECOMPOSED_AM = re.compile(r"\u0e4d\u0e32")
# The ellipsis closes up on the word before it, as everywhere else in this file.
# Only the trailing case is checked: a medial U+2026 stands inside a quoted code
# fragment, where the spacing belongs to that fragment.
_TH_SPACE_BEFORE_ELLIPSIS = re.compile(r"\s…$")
# Thai quotes with the curly pair. Straight quotes around a Latin token are a
# code fragment and stay, so the rule only fires when Thai sits inside them.
_TH_STRAIGHT_QUOTES = re.compile(rf'"[^"]*{_TH}[^"]*"')
# MAIYAMOK repeats the word in front of it and cannot be separated from it.
_TH_SPACED_MAIYAMOK = re.compile(r"\sๆ")
# The colon closes up on its label and opens a space after it.
_TH_SPACED_COLON = re.compile(r"\s:")
_TH_SPACE_INSIDE_PARENS = re.compile(r"\(\s|\s\)")


# German writes ä ö ü ß as themselves. The digraph forms (ae oe ue, ss for ß)
# are a keyboard workaround that leaked into the catalogue over time, and they
# sat next to strings that already spelt "schließen" and "Vertrauenswürdige",
# so the UI showed both spellings at once (live: "Waehle" in the hotbar card,
# "loeschen" on the delete buttons). Only stems that German never spells with
# the digraph are listed: "neue", "Quelle", "aktuell", "Steuert" and "genauen"
# carry a real e and stay out of it.
#
# A stem matches anywhere inside a word, because the word boundary in front of
# it is precisely what a prefix or a compound head takes away. Anchoring the
# stems caught "prueft" but not "geprueft", "Schaetzung" but not
# "Kostenschaetzung", "schliessen" but not "abschliessen", and "raeume" but
# none of its inflections: five of the 79 spellings the sweep had just
# corrected could have come back unnoticed. Each stem is one German never
# writes any other way, so the only shape that can misfire is a foreign word
# carrying the same letters ("blueberry" holds "ueber"), and the catalogue has
# none.
_DE_DIGRAPH = re.compile(
    r"\w*(?:fuer|fuehr|fueg|ueber|loesch|koenn|rueck|waehl|waehr|schliess|heiss|laess"
    r"|moeglich|naechst|aender|oeffn|oeffentlich|pruef|haeng|gefaehr|groess|schaetz"
    r"|zaehl|raeum|spaet|aelt|kuerz|gueltig|guenst|traeg|faell|tatsaech|staend|staerk"
    r"|saetz|gespraech|europaeisch|bestaetig|aktivitaet|verdaecht|wuerd|gedaechtnis"
    r"|hoer|menue|schluessel|taeglich|woechentlich|stuendlich|jaehrlich|aussen|aeusser)\w*",
    re.IGNORECASE,
)

# The catalogue is clean, so the guard above passes whether or not it works.
# These two tables are what proves it still does: the left column is the shape
# an anchored pattern let through, the right one the genuine spelling that must
# never be reported. A stem added without checking the second table turns the
# guard into a source of false reports, which is how a guard stops being read.
_DE_DIGRAPH_CAUGHT = (
    "geprueft", "ueberprueft", "geschaetzte", "kostenschaetzung", "abschliessen",
    "einschliesslich", "unmoeglich", "erloeschen", "vergroessern", "angehaengt",
    "hinzufuegen", "aufraeumen", "raeumen", "gewuerdigt", "aussen", "draussen",
    "umstaende", "zufaellig", "auftraege", "verlaesslich",
)
_DE_DIGRAPH_SPARED = (
    "neue", "neuen", "Quelle", "aktuell", "Steuert", "Steuerung", "genauen", "Feuer",
    "Abenteuer", "Museum", "Statue", "Individuum", "Aussage", "Ausschnitt", "Passwort",
    "Adresse", "Klasse", "Prozess", "Standard", "Strategie", "Kalender",
)

# Turkish attaches a case suffix to an abbreviation after an apostrophe, chosen by how the
# abbreviation is read. VAF is read as a word ending in a consonant, so it takes the bare
# vowel: VAF'a (to), VAF'ı (the object), VAF'ın (of). The buffer y belongs after a vowel only,
# and VAF'ye / VAF'yi had crept into eight strings beside 49 correct ones. The typographic
# apostrophe and a stray space are the same defect.
_TR_VAF_BUFFER_Y = re.compile(r"\bVAF\s?['\u2019]y")
_TR_VAF_CAUGHT = ("VAF'ye", "VAF'yi", "VAF\u2019ye", "VAF 'yi", "Telegram'ı VAF'ye bağla")
_TR_VAF_SPARED = ("VAF'a", "VAF'ı", "VAF'ın", "VAF\u2019a", "VAF yine", "VAF'ta")

_LOCALE_RULES = {
    "de": (
        ("umlaut or sharp s written as a digraph (ae, oe, ue, ss)", _DE_DIGRAPH),
    ),
    "tr": (
        ("buffer y after VAF, which ends in a consonant (VAF'a, VAF'ı)", _TR_VAF_BUFFER_Y),
    ),
    "zh": (
        ("informal address", re.compile("您")),
        ("half-width punctuation beside a Chinese character", _HALFWIDTH_NEXT_TO_CJK),
        ("ellipsis that is not a single U+2026", _BAD_ELLIPSIS),
        ("missing space at a Chinese/Latin boundary", _MISSING_SPACE),
        ("space touching full-width punctuation", _SPACE_AT_FULLWIDTH),
        ("ICU plural 'one' branch (zh has only 'other')", _ICU_ONE_BRANCH),
    ),
    "ja": (
        ("second person written out", re.compile("あなた")),
        ("space at a Japanese/Latin boundary", _JA_STRAY_SPACE),
        ("half-width katakana", _HALFWIDTH_KATAKANA),
        ("long vowel mark dropped from a loanword that keeps it", _DROPPED_LONG_VOWEL),
        ("Western quotation marks instead of the corner brackets", _WESTERN_QUOTES),
        ("kanji where the kana form is the convention", _KANJI_THAT_STAY_KANA),
        ("ellipsis that is not a single U+2026", _BAD_ELLIPSIS),
        ("half-width comma or period as sentence punctuation", _JA_HALFWIDTH_SENTENCE_PUNCT),
        ("ICU plural 'one' branch (ja has only 'other')", _ICU_ONE_BRANCH),
    ),
    "ko": (
        ("second person written out", re.compile("당신|귀하|고객님")),
        ("reversed or slashed doubled particle", _KO_REVERSED_PARTICLE),
        ("unresolvable particle straight after a placeholder", _KO_BARE_PARTICLE),
        ("copula straight after a placeholder", _KO_COPULA_AFTER_PLACEHOLDER),
        ("space between a placeholder and its particle", _KO_SPACED_PARTICLE),
        ("으로 after a reading that ends in a vowel or in ㄹ", _KO_WRONG_EURO),
        ("missing space before the dependent noun 수", _KO_MISSING_SPACE),
        ("full-width punctuation", _KO_FULLWIDTH),
        ("space before the ellipsis", _KO_SPACE_BEFORE_ELLIPSIS),
        ("honorific register above 해요체", _KO_HONORIFIC),
        ("ellipsis that is not a single U+2026", _BAD_ELLIPSIS),
        ("ICU plural 'one' branch (ko has only 'other')", _ICU_ONE_BRANCH),
    ),
    "th": (
        ("deferential, gendered or inanimate pronoun", _TH_HONORIFIC),
        ("gendered sentence particle", _TH_PARTICLE),
        ("กรุณา where shipped Thai software says โปรด", _TH_KARUNA),
        ("terminal period, question mark or exclamation mark", _TH_SENTENCE_PUNCT),
        ("missing space at a Thai/Latin, Thai/digit or Thai/placeholder boundary", _TH_MISSING_SPACE),
        ("Thai digits where the UI uses Arabic ones", _TH_THAI_DIGITS),
        ("SARA AM typed as two characters", _TH_DECOMPOSED_AM),
        ("space before the ellipsis", _TH_SPACE_BEFORE_ELLIPSIS),
        ("straight quotation marks around Thai text", _TH_STRAIGHT_QUOTES),
        ("space before MAIYAMOK", _TH_SPACED_MAIYAMOK),
        ("space before a colon", _TH_SPACED_COLON),
        ("space inside parentheses", _TH_SPACE_INSIDE_PARENS),
        ("ellipsis that is not a single U+2026", _BAD_ELLIPSIS),
        ("ICU plural 'one' branch (th has only 'other')", _ICU_ONE_BRANCH),
    ),
}

# German and Turkish have no script of their own to gate on: every string is Latin, so every
# string is checked.
_SCRIPTS = {"de": r"[A-Za-z]", "tr": r"[A-Za-z]", "zh": _CJK, "ja": _JA, "ko": _KO, "th": _TH}

_RULE_CASES = [(loc, label, pattern) for loc, rules in _LOCALE_RULES.items() for label, pattern in rules]

# Traditional-only forms that a converted or hand-typed string leaks. Every
# character here has a distinct simplified counterpart, so its mere presence is
# the defect; characters that are valid in both scripts must never be added.
_TRADITIONAL = "帳網資訊預設檔體們來對開關這樣說話點擊選擇華國學實記憶發佈調個"


@pytest.mark.parametrize(
    "locale,label,pattern", _RULE_CASES, ids=[f"{loc}: {label}" for loc, label, _ in _RULE_CASES]
)
def test_locale_typography(locale, label, pattern):
    script = _SCRIPTS[locale]
    offenders = []
    for path, text in _flatten(_load(locale)).items():
        if not isinstance(text, str) or not re.search(script, text):
            continue
        match = pattern.search(text)
        if match:
            offenders.append(f"{path}: {ascii(match.group(0))} in {ascii(text[:60])}")
    assert not offenders, f"{locale}.json, {label}:\n" + "\n".join(offenders[:10])


@pytest.mark.parametrize("text", _TR_VAF_CAUGHT)
def test_the_turkish_suffix_guard_sees_every_spelling_of_the_buffer_y(text):
    """MUTATION: back to the ASCII apostrophe only - red for the U+2019 and spaced rows."""
    assert _TR_VAF_BUFFER_Y.search(text), f"{text!r} would pass the Turkish suffix guard"


@pytest.mark.parametrize("text", _TR_VAF_SPARED)
def test_the_turkish_suffix_guard_leaves_correct_suffixes_alone(text):
    assert not _TR_VAF_BUFFER_Y.search(text), f"{text!r} is correct Turkish"


@pytest.mark.parametrize("word", _DE_DIGRAPH_CAUGHT)
def test_the_german_digraph_guard_sees_prefixes_and_compounds(word):
    assert _DE_DIGRAPH.search(word), f"{word!r} would pass the digraph guard"


@pytest.mark.parametrize("word", _DE_DIGRAPH_SPARED)
def test_the_german_digraph_guard_leaves_genuine_spellings_alone(word):
    hit = _DE_DIGRAPH.search(word)
    assert not hit, f"{word!r} is spelt correctly, but the guard reports {hit.group(0)!r}"


# --------------------------------------------------------------------------
# Punctuation the component supplies, which no catalogue rule can reach.
# --------------------------------------------------------------------------

_WEB = Path(__file__).resolve().parents[1] / "web"
# A translation call whose result is immediately followed by a hardcoded ASCII
# colon: `${tMain('roomInfoLastSeen')}: ${value}` or `{tLocalNet('port')}: {v}`.
_TRANSLATION_CALL = re.compile(r"\bt[A-Za-z]*\(\s*['\"]")
_HARDCODED_SEPARATOR = re.compile(r"\)\}\s*:\s")
# A hard space in front of a translated word: `{count} {t('unit')}`. Chinese wants
# that gap and Japanese forbids it, so it belongs to common.unitSeparator, not to JSX.
_HARDCODED_GAP = re.compile(r"\}\s+\$?\{\s*t[A-Za-z]*\(")


def test_a_label_separator_is_never_hardcoded_beside_a_translated_string():
    """A colon glued to a translated label is a colon the locale cannot change.

    zh-CN needs the full-width `：` where German and English need `: `, and a
    component that writes the ASCII one itself renders `最近出现: 2026/8/27` in
    every Chinese string it touches. The catalogue guards above cannot see it,
    because the defect is in the JSX, not in the value. Six sites did this
    before `common.labelSeparator` existed; the separator now comes from the
    catalogue like any other string.
    """
    offenders = []
    for path in sorted(_WEB.glob("**/*.tsx")):
        if "node_modules" in path.parts:
            continue
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if _TRANSLATION_CALL.search(line) and _HARDCODED_SEPARATOR.search(line):
                offenders.append(f"{path.relative_to(_WEB.parent).as_posix()}:{number}: labelSeparator")
    assert not offenders, (
        "hardcoded separator after a translated string; use t('common.labelSeparator'):\n"
        + "\n".join(offenders[:10])
    )


# The same shape one step earlier: a hard space in FRONT of a translated word, as in
# `{count} {t('unit')}`. Chinese wants that gap and Japanese forbids it, so it belongs
# to common.unitSeparator. A ratchet rather than a clean sheet: the three sites the
# Japanese review found are fixed, these eighteen are older and are not touched here.
_GAP_DEBT = {
    "web/components/NotificationsModal.tsx": 6,
    "web/app/page.tsx": 5,
    "web/components/connections/GitHubSetupWizard.tsx": 3,
    "web/components/connections/MailAccounts.tsx": 3,
    "web/components/settings/McpServerEditor.tsx": 1,
}


def test_a_hardcoded_gap_before_a_translated_word_never_spreads():
    counts = {}
    for path in sorted(_WEB.glob("**/*.tsx")):
        if "node_modules" in path.parts:
            continue
        hits = len(_HARDCODED_GAP.findall(path.read_text(encoding="utf-8")))
        if hits:
            counts[path.relative_to(_WEB.parent).as_posix()] = hits
    new_files = sorted(set(counts) - set(_GAP_DEBT))
    assert not new_files, (
        "a hard space in front of a translated word; use common.unitSeparator so the gap\n"
        "follows the language:\n" + "\n".join(new_files)
    )
    grew = [f"{f}: {n} (was {_GAP_DEBT[f]})" for f, n in counts.items() if n > _GAP_DEBT[f]]
    assert not grew, "known hardcoded-gap debt grew:\n" + "\n".join(grew)
    shrunk = [f"{f}: {_GAP_DEBT[f]} -> {counts.get(f, 0)}" for f in _GAP_DEBT if counts.get(f, 0) < _GAP_DEBT[f]]
    assert not shrunk, "debt was paid down; lower the numbers in _GAP_DEBT:\n" + "\n".join(shrunk)


# A BCP-47 tag written into a formatting call, so every locale gets one language's
# dates and digit grouping. German thousands separators reach an English screen as
# well, but Japanese is where it turns into a wrong number: 1.234 reads as a decimal.
_HARDCODED_LOCALE = re.compile(r"toLocale(?:String|DateString|TimeString)\(\s*['\"][a-z]{2}(?:-[A-Za-z]{2,4})?['\"]")
# The en dash used as an empty-value placeholder. The dash ban covers the message
# catalogues; a component can smuggle one back in as a literal.
_EN_DASH_LITERAL = re.compile(r"['\"]\u2013['\"]")


# ICU treats the ASCII apostrophe as its escape character, so `'{name}'` makes the
# placeholder literal text and the value never substitutes. It renders as the raw
# token, which no placeholder-parity check can see, because the token is still
# there. Every catalogue is checked, not only the translated ones: this shipped in
# the German master and English and Turkish inherited it.
_ICU_ESCAPING_APOSTROPHE = re.compile(r"'\{|\}'")


@pytest.mark.parametrize("locale", sorted(p.stem for p in _MESSAGES.glob("*.json")))
def test_an_apostrophe_never_quotes_a_placeholder(locale):
    offenders = [
        path
        for path, text in _flatten(_load(locale)).items()
        if isinstance(text, str) and _ICU_ESCAPING_APOSTROPHE.search(text)
    ]
    assert not offenders, (
        f"{locale}.json: an ASCII apostrophe beside a placeholder makes ICU treat it as\n"
        "literal text, so the value never substitutes. Use typographic quotes:\n"
        + "\n".join(offenders[:10])
    )


# ICU reads two things in a message as syntax: an unescaped brace opens an
# argument, and a <name> opens a rich-text tag that has to close again. A string
# that shows a JSON snippet or a naming pattern therefore looks like broken ICU,
# and the whole message fails to parse. Both render correctly today, because
# next-intl only parses a message when a values argument is passed to it and
# neither of these is called with one. That makes them a trap rather than a
# defect: the trap is that the parity check compares placeholder NAMES between
# catalogues, so it stays green while every catalogue breaks together the moment
# one of these strings gains a placeholder. Escape the braces as '{' and '}',
# or close the tag, before adding one.
_ICU_ARGUMENT = re.compile(r"\{\s*[A-Za-z0-9_]+\s*[,}]")
_ICU_TAG = re.compile(r"<(/?)([a-zA-Z][a-zA-Z0-9_-]*)\s*>")


def _unparsed_braces(text):
    """Count ICU arguments, and braces that are not part of one."""
    i, arguments, literals = 0, 0, 0
    while i < len(text):
        char = text[i]
        if char == "{":
            if _ICU_ARGUMENT.match(text, i):
                arguments += 1
                depth = 0
                while i < len(text):
                    if text[i] == "{":
                        depth += 1
                    elif text[i] == "}":
                        depth -= 1
                        if depth == 0:
                            break
                    i += 1
                if depth:
                    literals += 1
            else:
                literals += 1
        elif char == "}":
            literals += 1
        i += 1
    return arguments, literals


def _has_unclosed_tag(text):
    open_tags = []
    for match in _ICU_TAG.finditer(text):
        closing, name = match.group(1), match.group(2)
        if not closing:
            open_tags.append(name)
        elif not open_tags or open_tags.pop() != name:
            return True
    return bool(open_tags)


@pytest.mark.parametrize("locale", _ALL_LOCALES)
def test_icu_syntax_never_shares_a_message_with_a_placeholder(locale):
    offenders = []
    for path, text in _flatten(_load(locale)).items():
        if not isinstance(text, str):
            continue
        arguments, literals = _unparsed_braces(text)
        if not arguments:
            continue
        if literals:
            offenders.append(f"{path}: unescaped brace, {ascii(text[:60])}")
        elif _has_unclosed_tag(text):
            offenders.append(f"{path}: unclosed tag, {ascii(text[:60])}")
    assert not offenders, (
        f"{locale}.json: a literal brace or an unclosed tag beside a placeholder makes\n"
        "the whole message unparseable for ICU:\n" + "\n".join(offenders[:10])
    )


def test_no_en_dash_literal_in_a_component():
    """The catalogues are dash-free; a component can smuggle one back as a literal."""
    offenders = []
    for path in sorted(_WEB.glob("**/*.tsx")):
        if "node_modules" in path.parts:
            continue
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if _EN_DASH_LITERAL.search(line):
                offenders.append(f"{path.relative_to(_WEB.parent).as_posix()}:{number}")
    assert not offenders, "en dash as a literal UI value; use a plain hyphen:\n" + "\n".join(offenders[:10])


# A ratchet, not a clean sheet. These two files hardcode en-US and en-GB in date and
# number formatting, which has always given every non-English locale the wrong format;
# the Japanese round is where it became a wrong VALUE, because 1.234 reads as a decimal
# rather than as 1234. Those 22 sites are older than this change and are not fixed here.
# The count may only go down, and a file not listed may not have any at all.
_HARDCODED_LOCALE_DEBT = {
    "web/app/page.tsx": 13,
    "web/components/SubAgentWindow.tsx": 9,
}


def test_a_hardcoded_locale_never_spreads():
    counts = {}
    for path in sorted(_WEB.glob("**/*.tsx")):
        if "node_modules" in path.parts:
            continue
        hits = len(_HARDCODED_LOCALE.findall(path.read_text(encoding="utf-8")))
        if hits:
            counts[path.relative_to(_WEB.parent).as_posix()] = hits
    new_files = sorted(set(counts) - set(_HARDCODED_LOCALE_DEBT))
    assert not new_files, (
        "a formatting call hardcodes a locale tag; pass the active locale instead:\n"
        + "\n".join(new_files)
    )
    grew = [f"{f}: {n} (was {_HARDCODED_LOCALE_DEBT[f]})" for f, n in counts.items() if n > _HARDCODED_LOCALE_DEBT[f]]
    assert not grew, "known hardcoded-locale debt grew:\n" + "\n".join(grew)
    shrunk = [f"{f}: {_HARDCODED_LOCALE_DEBT[f]} -> {counts.get(f, 0)}" for f in _HARDCODED_LOCALE_DEBT if counts.get(f, 0) < _HARDCODED_LOCALE_DEBT[f]]
    assert not shrunk, "debt was paid down; lower the numbers in _HARDCODED_LOCALE_DEBT:\n" + "\n".join(shrunk)


# Simplified-only forms. Japanese kept the traditional shapes of all of these, so
# one appearing in ja.json means a Chinese string leaked across.

# --------------------------------------------------------------------------
# Copy that never reaches a catalogue. A string written straight into JSX is
# the same defect in every locale at once: it stays in whatever language its
# author typed, and no translation round can find it, because the parity guard
# only compares catalogues against each other and this text is in neither.
#
# The sign-in and first-run path is held at zero, because it is the first thing
# every user sees and the one place where the language was just chosen: an
# error message falling back to English one screen after the language step is
# the most visible form this defect takes. The rest of the interface carries
# the debt this scan measured, and those numbers may only go down.
# --------------------------------------------------------------------------

_JSX_PROP_COPY = re.compile(r'\b(?:placeholder|title|aria-label|alt)\s*=\s*"([^"]{3,})"')
_JSX_TEXT_COPY = re.compile(r">\s*([A-Z][A-Za-z][^<>{}\n]{2,})\s*<")
# A token, a path, a class list or an all-caps constant is not user-facing copy.
_NOT_COPY = re.compile(r"^(?:[\w./#?=&:%+-]+|[A-Z0-9_]+)$")
# A product name stays literal by definition; no locale can translate it.
_LITERAL_BY_DESIGN = {"Veyllo Agentic Framework"}

# Held at zero: every string on these surfaces comes from a catalogue.
_TRANSLATED_SURFACES = ("web/app/login/page.tsx", "web/components/SoulWizard.tsx")

_HARDCODED_COPY_DEBT = {
    "web/app/memory/page.tsx": 17,
    "web/app/not-found.tsx": 3,
    "web/app/page.tsx": 43,
    "web/app/settings/page.tsx": 1,
    "web/components/ActiveToolsPanel.tsx": 1,
    "web/components/BrowserLiveTile.tsx": 1,
    "web/components/CodeViewer.tsx": 3,
    "web/components/DocumentEditor.tsx": 19,
    "web/components/DocumentViewer.tsx": 12,
    "web/components/HtmlViewer.tsx": 3,
    "web/components/ImageViewer.tsx": 5,
    "web/components/NativeDocxEditor.tsx": 20,
    "web/components/NotificationsModal.tsx": 8,
    "web/components/PdfWithHighlights.tsx": 2,
    "web/components/SettingsModal.tsx": 29,
    "web/components/SubAgentWindow.tsx": 45,
    "web/components/TrainingDashboard.tsx": 6,
    "web/components/connections/CalendarSetupWizard.tsx": 4,
    "web/components/connections/CloudDashboard.tsx": 0,
    "web/components/connections/CloudSetupWizard.tsx": 0,
    "web/components/connections/ConnectionsPanel.tsx": 3,
    "web/components/connections/ContactsDashboard.tsx": 0,
    "web/components/connections/DiscordDashboard.tsx": 0,
    "web/components/connections/DiscordSetupWizard.tsx": 0,
    "web/components/connections/GitHubDashboard.tsx": 3,
    "web/components/connections/MessagesChart.tsx": 1,
    "web/components/connections/TelegramDashboard.tsx": 0,
    "web/components/connections/TelegramSetupWizard.tsx": 0,
    "web/components/connections/WhatsAppDashboard.tsx": 0,
    "web/components/connections/WhatsAppSetupWizard.tsx": 0,
    "web/components/memory/MemoryDetailPanel.tsx": 14,
    "web/components/memory/MemoryGraph.tsx": 8,
    "web/components/memory/RagQueryPanel.tsx": 9,
    "web/components/settings/CustomToolEditor.tsx": 0,
    "web/components/settings/McpServerEditor.tsx": 1,
    "web/components/settings/SkillsEditor.tsx": 0,
    "web/components/settings/TTSSettings.tsx": 10,
    "web/components/settings/UserVisibilityPicker.tsx": 0,
    "web/components/settings/WorkflowCreator.tsx": 0,
    "web/components/workflows/VAFWorkflowRuntime.tsx": 4,
}


def _hardcoded_copy(path):
    source = path.read_text(encoding="utf-8", errors="ignore")
    found = 0
    for pattern in (_JSX_PROP_COPY, _JSX_TEXT_COPY):
        for match in pattern.finditer(source):
            text = match.group(1).strip()
            if text in _LITERAL_BY_DESIGN or _NOT_COPY.match(text):
                continue
            if not re.search(r"[a-z]{2}", text):
                continue
            found += 1
    return found


@pytest.mark.parametrize("surface", _TRANSLATED_SURFACES)
def test_the_sign_in_and_first_run_path_has_no_hardcoded_copy(surface):
    path = _WEB.parent / surface
    assert path.is_file(), f"{surface} moved; point this guard at its new home"
    left = _hardcoded_copy(path) + _hardcoded_error_text(path)
    assert not left, (
        f"{surface} carries {left} string(s) that are not in a catalogue. This surface\n"
        "renders before and just after the language step, so an untranslated string\n"
        "here is the first thing a reader in another language notices. Add the key to\n"
        "auth.* or onboarding.* in every catalogue instead."
    )


def test_hardcoded_copy_never_spreads():
    counts = {}
    for path in sorted(_WEB.glob("**/*.tsx")):
        if "node_modules" in path.parts:
            continue
        found = _hardcoded_copy(path)
        if found:
            counts[path.relative_to(_WEB.parent).as_posix()] = found
    new_files = sorted(set(counts) - set(_HARDCODED_COPY_DEBT))
    assert not new_files, (
        "user-facing text written straight into JSX; put it in a catalogue and read it\n"
        "with useTranslations instead:\n" + "\n".join(new_files)
    )
    grew = [f"{f}: {n} (was {_HARDCODED_COPY_DEBT[f]})"
            for f, n in counts.items() if n > _HARDCODED_COPY_DEBT[f]]
    assert not grew, "known hardcoded-copy debt grew:\n" + "\n".join(grew)
    shrunk = [f"{f}: {_HARDCODED_COPY_DEBT[f]} -> {counts.get(f, 0)}"
              for f in _HARDCODED_COPY_DEBT if counts.get(f, 0) < _HARDCODED_COPY_DEBT[f]]
    assert not shrunk, ("debt was paid down; lower the numbers in _HARDCODED_COPY_DEBT:\n"
                        + "\n".join(shrunk))


# An error message assembled in a handler is the same defect one layer down: it
# never appears in JSX, so the scan above cannot see it, and it fires exactly
# when the reader is least able to guess what happened. The sign-in path had
# four of these left after its JSX was cleaned, because the login flow and the
# setup flow each carry their own handler and only one of each pair was caught.

_ERROR_SETTER = re.compile(r"\bset[A-Za-z]*Error\(([^;]{0,400}?)\)\s*;", re.S)
_TRANSLATOR_CALL = re.compile(r"\bt[A-Za-z0-9_]*\(\s*(['\"`])[^'\"`]*\1[^)]*\)")
_TEMPLATE_HOLE = re.compile(r"\$\{[^{}]*\}")
_SENTENCE_LITERAL = re.compile(r"(['\"`])([^'\"`\n]*[a-z]{2}[^'\"`\n]*\s[^'\"`\n]*)\1")

_HARDCODED_ERROR_DEBT = {
    "web/app/page.tsx": 0,
    "web/components/DocumentEditor.tsx": 3,
    "web/components/DocumentViewer.tsx": 2,
    "web/components/NativeDocxEditor.tsx": 4,
    "web/components/NotificationsModal.tsx": 2,
    "web/components/connections/CalendarSetupWizard.tsx": 2,
    "web/components/connections/CloudDashboard.tsx": 0,
    "web/components/connections/CloudSetupWizard.tsx": 0,
    "web/components/connections/GitHubDashboard.tsx": 1,
    "web/components/connections/TelegramSetupWizard.tsx": 0,
    "web/components/connections/WhatsAppDashboard.tsx": 0,
    "web/components/connections/WhatsAppSetupWizard.tsx": 0,
    "web/components/settings/SkillsEditor.tsx": 0,
    "web/components/settings/UpdateRepairModal.tsx": 1,
    "web/components/settings/WorkflowCreator.tsx": 0,
}


def _hardcoded_error_text(path):
    source = path.read_text(encoding="utf-8", errors="ignore")
    found = 0
    for match in _ERROR_SETTER.finditer(source):
        argument = _TRANSLATOR_CALL.sub("T", match.group(1))
        # A template's own holes are code, not copy; strip them before looking.
        for _ in range(6):
            stripped = _TEMPLATE_HOLE.sub("V", argument)
            if stripped == argument:
                break
            argument = stripped
        if _SENTENCE_LITERAL.search(argument):
            found += 1
    return found


def test_hardcoded_error_text_never_spreads():
    counts = {}
    for path in sorted(_WEB.glob("**/*.ts*")):
        if "node_modules" in path.parts:
            continue
        found = _hardcoded_error_text(path)
        if found:
            counts[path.relative_to(_WEB.parent).as_posix()] = found
    new_files = sorted(set(counts) - set(_HARDCODED_ERROR_DEBT))
    assert not new_files, (
        "an error message written as a literal; it reaches the reader in one language\n"
        "only, at the moment they most need to understand it:\n" + "\n".join(new_files)
    )
    grew = [f"{f}: {n} (was {_HARDCODED_ERROR_DEBT[f]})"
            for f, n in counts.items() if n > _HARDCODED_ERROR_DEBT[f]]
    assert not grew, "known hardcoded-error debt grew:\n" + "\n".join(grew)
    shrunk = [f"{f}: {_HARDCODED_ERROR_DEBT[f]} -> {counts.get(f, 0)}"
              for f in _HARDCODED_ERROR_DEBT if counts.get(f, 0) < _HARDCODED_ERROR_DEBT[f]]
    assert not shrunk, ("debt was paid down; lower the numbers in _HARDCODED_ERROR_DEBT:\n"
                        + "\n".join(shrunk))

_SIMPLIFIED_ONLY = "记忆说门车东马见认识设备时间网络页级别务现产权护习开关闭题项类样传输错误连线组织统计划"


def test_no_traditional_forms_in_chinese():
    offenders = []
    for path, text in _flatten(_load("zh")).items():
        if not isinstance(text, str):
            continue
        leaked = sorted(set(text) & set(_TRADITIONAL))
        if leaked:
            offenders.append(f"{path}: {ascii(''.join(leaked))} in {ascii(text[:60])}")
    assert not offenders, "zh.json carries Traditional forms:\n" + "\n".join(offenders[:10])


def test_no_simplified_forms_in_japanese():
    offenders = []
    for path, text in _flatten(_load("ja")).items():
        if not isinstance(text, str):
            continue
        leaked = sorted(set(text) & set(_SIMPLIFIED_ONLY))
        if leaked:
            offenders.append(f"{path}: {ascii(''.join(leaked))} in {ascii(text[:60])}")
    assert not offenders, "ja.json carries Simplified-Chinese forms:\n" + "\n".join(offenders[:10])


# --------------------------------------------------------------------------
# The Inbound label. One feature is named in the Discord session list, the
# WhatsApp card footer and the inbox mode line, and every one of those strings
# opens with the label and a colon (one closes with it instead). A locale that
# spells the label one way in the inbox chip and another way in a card shows
# two features where there is one: the generic word for "incoming" is a
# different noun in every language that has one, so it cannot stand in for the
# feature name. The chip is the bare one-word form and is the reference.
# --------------------------------------------------------------------------
_INBOUND_LABEL = "inbox.modeChip.contact"
_INBOUND_OPENS_WITH_LABEL = (
    "settings.discordDashboard.subContact",
    "settings.discordDashboard.footContact",
    "settings.whatsappDashboard.footFrontOffice",
    "inbox.mode.contact",
)
_INBOUND_CLOSES_WITH_LABEL = ("settings.whatsappDashboard.subContact",)


@pytest.mark.parametrize("locale", _ALL_LOCALES)
def test_the_inbound_label_is_spelt_one_way_per_locale(locale):
    """Every mode string names the Inbound feature the way the inbox chip does.

    MUTATION: replace the opening word of settings.discordDashboard.subContact
    in any locale with that language's generic word for incoming, and the
    locale's case goes red.
    """
    flat = _flatten(_load(locale))
    label = flat[_INBOUND_LABEL]
    drift = []
    for path in _INBOUND_OPENS_WITH_LABEL:
        if not re.match(rf"{re.escape(label)}[:：]", flat[path]):
            drift.append(f"{path}: {flat[path]!r} does not open with {label!r}")
    for path in _INBOUND_CLOSES_WITH_LABEL:
        if not flat[path].endswith(label):
            drift.append(f"{path}: {flat[path]!r} does not close with {label!r}")
    assert not drift, f"{locale}.json names Inbound two ways:\n" + "\n".join(drift)
