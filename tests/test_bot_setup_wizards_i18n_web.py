# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The Telegram and Discord setup windows speak the interface language throughout.

`tests/test_i18n_locale_style.py` counts hardcoded copy with two narrow scans (JSX text that
starts with a capital letter, a sentence inside `set...Error(`), and both windows are held at
zero there. Those scans skip shapes these two files used to carry: text that starts lower-case
or with a digit, text after an icon ternary, quoted words inside `<strong>`, a fallback in
`throw new Error('...')`, `setErrorMessage(...)`. The wider scan (`scan_copy` in
tests/_web_source.py, shared with the Cloud window's test) reads every one of them, and the
floor test below proves it still does, for each of its widenings: JSX text holding `;` or `=`,
a string prop of any name but a code attribute, a lower-case word a render branch draws, a
template tail (`${n} ago`), and a render indented by two spaces. Its remaining limits are named
in that module.

The step a hint names is computed from the `STEPS` list the stepper draws, the button a
sentence names is the button's own label, and the paste check that refuses the verification
text as a token reads the phrases in the interface language (web/lib/botTokenPaste.ts, run as
the web's real code in node, skipped without node).
"""
import json
import os
import random
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from _web_source import keys_not_drawn, render_region, scan_copy
from test_live_view_web import _TS, _run

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
TELEGRAM = WEB / "components" / "connections" / "TelegramSetupWizard.tsx"
DISCORD = WEB / "components" / "connections" / "DiscordSetupWizard.tsx"
PASTE = WEB / "lib" / "botTokenPaste.ts"
LOCALES = ("de", "en", "ja", "ko", "th", "tr", "zh")
NAMESPACES = ("settings.botSetup", "settings.telegramWizard", "settings.discordWizard")


def _src(path):
    return path.read_text(encoding="utf-8")


def _catalogue(locale):
    return json.loads((WEB / "messages" / f"{locale}.json").read_bytes())


def _dig(tree, dotted):
    for part in dotted.split("."):
        tree = tree[part]
    return tree


# ── the wider scan (tests/_web_source.py) ──────────────────────────────────────────

# The only literal text left in the two windows, each for a reason the copy cannot change:
# the two addresses the reader opens, and the Discord Developer Portal's own labels, which
# the reader has to find there by exactly these words.
_ALLOWED = {
    "t.me/BotFather", "discord.com/developers/applications",
    "Message Content Intent", "Server Members Intent",
    "Send Messages", "Read Message History", "View Channels",
}


_FLOOR = """'use client';
import React from 'react';
const PROVIDERS = [{ id: 'drive', desc: 'Sync your files' }];
const BODY_PLACEHOLDER = `# Title

Write the body here`;
export default function Probe() {
    const save = () => { setErrorMessage('Verification timed out. Please try again.'); };
    const load = async () => { throw new Error(err.detail || 'Failed to start verification'); };
    const res = fetch(api('api/x'), { headers: { 'Content-Type': 'application/json' } });
    const probe = fetch('/files?filter=(');
    return (
        <div className={cn("flex items-center gap-2", on ? "bg-gray-900 text-white" : "")}>
            <p className="text-gray-900">Send <code className="bg-gray-100">/newbot</code> and follow the prompts (name and username)</p>
            <li>1. Open Telegram and start a chat with your bot</li>
            <button onClick={add}>
                {busy ? <Loader2 className="w-4 h-4" /> : <UserPlus className="w-4 h-4" />}
                add to whitelist
            </button>
            <li>2. Click <strong>&quot;Start Verification&quot;</strong> below</li>
            <span>{ready ? 'Connect' : 'Next'}</span>
            <textarea placeholder={BODY_PLACEHOLDER} />
            <input placeholder={`e.g. 123`} />
            <button title="Copy code" />
            <p>{formatAgo(date)} ago</p>
            <p>Only whitelisted users; nobody else</p>
            <Item label="Open the portal now" className="flex gap-2" />
            <span>{busy ? 'saving' : 'saved'}</span>
            <span>{ok && 'done'}</span>
            <span>{`${n} ago`}</span>
            <div style={{ display: 'none' }}>{status === 'idle' ? <Dot /> : null}</div>
            <a href="https://x.example" rel="noopener noreferrer">{'• •'}</a>
            <svg viewBox="0 0 24 24"><path d="M4 12 L20 12" /></svg>
            <span>{"Connect now"}</span>
            <input placeholder="name" />
            <span>{busy ? null : 'ready'}</span>
            <span>{busy ? <Loader2 className="w-4 h-4" /> : 'waiting'}</span>
            <p>Press Back to return to the list</p>
            <p>Please let us know what happened</p>
            <p>Keep the const value as it is</p>
            <p><b>Note</b>: files are uploaded later</p>
            <p>(<a href="https://x.example">docs</a>) are available online</p>
            <p><b>Ready</b>? Click the button below</p>
            {rows.map(r => r.id === sel ? <A /> : <B />)}
            {rows.map(r => r.id !== sel ? <A /> : <B />)}
            {rows.map(r => r.open && <A />)}
            {rows.map(r => r.open || <A />)}
            <button onClick={go} aria-label={label} />
            {items.map((m) => { if (m.x) { skip(); } const Icon = m.icon; return (<Icon />); })}
            {items.map((m) => { if (m.x) { skip(); } return (<Icon />); })}
            <Row role={kind} {...{ mode: 'compact' }} />
            {rows.map(r => r.open ? <A /> : <B />)}
            <p>Please set const x = 3 here</p>
            <Row {...{ a: x ? 1 : 2, b: 'alpha' }} />
            <Row opts={ok ? { k: 'beta' } : null} />
            {items.map((m: { role?: 'gamma' }) => <A key={m.role} />)}
            {(() => { switch (k) { case a ?? b: 'delta'; case c?.d: 'epsilon'; } return null; })()}
            <span>{a ?? b ? 'kappa' : 'iota'}</span>
            <p>{items.length > 0 ? `Found ${items.length}` : 'No results'}</p>
            <p>{n > 0 ? t('found', { count: n }) : null}</p>
        </div>
    );
}
"""

# A component indented by two spaces, with code before its render that the `>`/`}` lookbehind
# meets (`export interface` after a closing brace).
_FLOOR_TWO_SPACES = """'use client';
function nameToId(name: string) {
  return name.toLowerCase();
}
export interface ProbeProps { name: string }
export default function Probe({ name }: ProbeProps) {
  return (
    <p>Name the new skill</p>
  );
}
"""

_FLOOR_FINDS = (
    "Sync your files", "# Title Write the body here", "Verification timed out. Please try again.",
    "Failed to start verification", "Send", "and follow the prompts (name and username)",
    "1. Open Telegram and start a chat with your bot", "add to whitelist", "2. Click",
    '"Start Verification"', "below", "Connect", "Next", "e.g. 123", "Copy code", "ago",
    "Only whitelisted users; nobody else", "Open the portal now", "saving", "saved", "done", "0 ago",
    "Connect now", "name", "ready", "waiting", "Press Back to return to the list",
    "Please let us know what happened", "Keep the const value as it is", ": files are uploaded later",
    ") are available online", "? Click the button below", "Please set const x = 3 here",
    "kappa", "iota", "Found 0", "No results",
)
# Code beside the copy above, which the scan must leave unread.
_FLOOR_CODE = ("flex items-center gap-2", "bg-gray-900 text-white", "Content-Type", "use client",
               "react", "bg-gray-100", "flex gap-2", "none", "idle", "https://x.example",
               "noopener noreferrer", "\u2022 \u2022", "M4 12 L20 12", "0 0 24 24", "compact",
               # what the second-branch walk must leave: a comma, an opening brace, an optional
               # property and a `??` or `?.` before a colon that belongs to no ternary
               "alpha", "beta", "gamma", "delta", "epsilon")
# JSX-text-shaped code, one per alternative of `_CODE_SHAPE`: no reading may hold it.
_FLOOR_CODE_TEXT = ("r.id === sel", "r.id !== sel", "r.open &&", "r.open ||", "aria-label=",
                    "const Icon = m.icon", "return (", "r.open ?", ": null", ": 'waiting'",
                    "0 ? `Found", "0 ? t('found'")


def test_the_wider_scan_sees_every_shape_the_narrow_scans_skip():
    """The scanner's floor: one example of each skipped shape, every one found, and none of
    the code around them (class lists, a header name, the directive, an import, a style
    value, a compared state, code attributes, a bullet run). MUTATIONS, each red: drop the `}`
    from the JSX lookbehind (the text after the icon ternary); drop `;` text again (the
    whitelist sentence); skip every attribute literal again (the `label`); read no branch word
    (`saving`, `done`); remove template holes instead of writing `0` (`0 ago`); read every
    lower-case word as a branch word (`none`, `idle`); drop `rel` or `d` from the code
    attributes; drop the `(c)` copy-prop pass (`name`); find the second branch only after a
    literal first branch (`ready`, `waiting`); count parentheses inside strings again (`Connect
    now`); match `return`, `let` or `const` anywhere, or a leading `:`, `?` or `)`, again (the
    prose rows); drop any one alternative of `_CODE_SHAPE` (its code row is read, the ternary's
    ` ? ` after a comparison's `>` among them); read the
    text after an arrow's `>` again (`r.open ?`); drop the anchor of the declaration alternative
    (the `const x = 3` sentence); in the second-branch walk, step over a comma, an opening
    brace, the `?` of `?:`, of `?.` or either `?` of `??` (`alpha` to `epsilon`)."""
    found = scan_copy(_FLOOR)
    missing = [text for text in _FLOOR_FINDS if text not in found]
    assert not missing, f"the scan no longer sees: {missing}\nfound: {found}"
    read = [code for code in _FLOOR_CODE if code in found]
    read += [code for code in _FLOOR_CODE_TEXT if any(code in text for text in found)]
    assert not read, f"the scan reads code as copy: {read}"


def test_the_wider_scan_finds_a_render_at_any_indent():
    """MUTATION: find the render by four spaces again - red (the whole file is read as JSX
    text, `export interface ProbeProps` among it)."""
    assert render_region(_FLOOR_TWO_SPACES).lstrip().startswith("return (")
    assert scan_copy(_FLOOR_TWO_SPACES) == ["Name the new skill"]


@pytest.mark.parametrize("path", [TELEGRAM, DISCORD], ids=["telegram", "discord"])
def test_no_english_copy_is_left_in_the_window(path):
    """MUTATIONS: restore the `'Failed to connect'` fallback in Telegram, or the lower-case
    `and follow the prompts` text - red."""
    left = [text for text in scan_copy(_src(path)) if text not in _ALLOWED]
    assert not left, f"{path.name} still writes copy outside the catalogue:\n" + "\n".join(left)


# ── step numbers and button names ──────────────────────────────────────────────────

def _step_ids(src):
    block = src[src.index("const STEPS = ["):src.index("] as const;")]
    return re.findall(r"\{ id: '(\w+)' \}", block)


def test_every_hint_names_the_step_the_stepper_draws():
    """Telegram's token step and Discord's invite step are read from `STEPS`, so the hints say
    3 where the circles say 3, and no catalogue value writes a step number of its own.
    MUTATION: hard-code `step: 2` in the Telegram paste refusal - red."""
    tg, dc = _src(TELEGRAM), _src(DISCORD)
    assert _step_ids(tg).index("token") + 1 == 3 and _step_ids(dc).index("invite") + 1 == 3
    assert "const TOKEN_STEP = STEPS.findIndex(s => s.id === 'token') + 1;" in tg
    assert "const INVITE_STEP = STEPS.findIndex(s => s.id === 'invite') + 1;" in dc
    assert "t('verifyIntro', { step: TOKEN_STEP })" in tg
    assert "t('instructionsPasted', { step: TOKEN_STEP, name: t('stepTokenTitle') })" in tg
    assert "t('cantFind', { step: INVITE_STEP })" in dc
    assert "t('notOnServer', { step: INVITE_STEP })" in dc
    for src in (tg, dc):
        assert not re.search(r"\bstep:\s*\d", src)
    en, de = _catalogue("en"), _catalogue("de")
    for namespace in NAMESPACES:
        for key, text in _dig(en, namespace).items():
            assert not re.search(r"(?i)\bstep \d", text), (namespace, key, text)
        for key, text in _dig(de, namespace).items():
            assert not re.search(r"(?i)\bschritt \d", text), (namespace, key, text)
    for key in ("verifyIntro", "instructionsPasted"):
        assert "{step}" in en["settings"]["telegramWizard"][key]
    for key in ("cantFind", "notOnServer"):
        assert "{step}" in en["settings"]["discordWizard"][key]


# Keys a handler reads (an error, a fallback, a value of another message) rather than the
# render; every other key of the three namespaces has to be rendered.
_HANDLER_ONLY = {
    "settings.botSetup": {"startFailed", "timedOut"},
    "settings.telegramWizard": {"instructionsPasted", "connectFailed", "addFailed", "accountId"},
    "settings.discordWizard": {"connectFailed"},
}
# The step titles are bound in `stepWords` and drawn by the header from there.
_HEADER_KEY = re.compile(r"^step[A-Z]\w*(?:Title|Subtitle)$")
_HEADER_RENDER = ("{stepWords[STEPS[currentStep].id][0]}", "{stepWords[STEPS[currentStep].id][1]}")
# A numbered instruction is one item of an ordered list.
_NUMBERED = re.compile(r"(?:create|invite|verify|private)Step\d+$")


def test_every_key_of_the_three_namespaces_is_shown():
    """The key guard checks the other direction (a key the code names exists); this one catches
    a catalogue key the window never draws. A key counts only inside the render with comments
    removed, so a key still named elsewhere (`verifyStep2` is also a paste phrase) or a line
    commented out does not pass, and a numbered step has to sit in an `<li>`. Known limit: the
    test reads the source, so a key inside a branch no state ever shows still counts.
    MUTATIONS: drop the `privateStep4` line from the Discord window, drop the `verifyStep2`
    line from the Telegram window, or comment it out - red."""
    sources = {"settings.telegramWizard": [_src(TELEGRAM)], "settings.discordWizard": [_src(DISCORD)]}
    sources["settings.botSetup"] = sources["settings.telegramWizard"] + sources["settings.discordWizard"]
    renders = {ns: [render_region(src) for src in srcs] for ns, srcs in sources.items()}
    for namespace in ("settings.telegramWizard", "settings.discordWizard"):
        assert all(part in renders[namespace][0] for part in _HEADER_RENDER), namespace
    en = _catalogue("en")
    unused, unrendered, unlisted = [], [], []
    for namespace in NAMESPACES:
        keys = list(_dig(en, namespace))
        not_named, not_drawn = keys_not_drawn(sources[namespace], keys, _HANDLER_ONLY[namespace], _HEADER_KEY)
        unused += [f"{namespace}.{key}" for key in not_named]
        unrendered += [f"{namespace}.{key}" for key in not_drawn]
        items = " ".join(re.findall(r"<li\b[^>]*>(.*?)</li>", "".join(renders[namespace]), re.S))
        unlisted += [f"{namespace}.{key}" for key in keys
                     if key not in not_named and key not in not_drawn and _NUMBERED.search(key)
                     and f"('{key}'" not in items]
    assert not unused, f"catalogue keys no window names: {unused}"
    assert not unrendered, f"catalogue keys no window draws: {unrendered}"
    assert not unlisted, f"numbered steps outside a list item: {unlisted}"


def test_the_server_names_the_token_step_the_window_draws():
    """The Telegram routes refuse a pasted instruction text in English with a step number of
    their own; it is the one the stepper draws. MUTATION: put `step 2` back - red."""
    routes = (ROOT / "vaf" / "api" / "telegram_routes.py").read_text(encoding="utf-8")
    named = re.findall(r"(?i)\bstep (\d+) \(Enter Token\)", routes)
    assert len(named) == 2, named
    token_step = _step_ids(_src(TELEGRAM)).index("token") + 1
    assert all(int(n) == token_step for n in named), (named, token_step)


def test_the_button_a_sentence_names_is_the_button():
    """Telegram's third instruction and Discord's first quote the verification button by its
    label, in every language, because the label is passed in. MUTATION: write the German
    button word into de `settings.telegramWizard.verifyStep3` - red."""
    assert "t('verifyStep3', { button: tBot('startVerification') })" in _src(TELEGRAM)
    assert "t.rich('verifyStep1', { button: tBot('startVerification')," in _src(DISCORD)
    for locale in LOCALES:
        cat = _catalogue(locale)
        label = cat["settings"]["botSetup"]["startVerification"]
        for text in (cat["settings"]["telegramWizard"]["verifyStep3"],
                     cat["settings"]["discordWizard"]["verifyStep1"]):
            assert "{button}" in text and label not in text, (locale, text)


def _opening_tags(src, needle):
    return [tag for tag in re.findall(r"<button\b[^>]*>", src) if needle in tag]


def test_the_icon_buttons_have_a_name_in_the_interface_language():
    """The X and every copy button are named by a catalogue word, not by their icon.
    MUTATION: drop `aria-label={tBot('copyCode')}` from Discord's copy button - red."""
    for path, copies in ((TELEGRAM, 2), (DISCORD, 1)):
        src = _src(path)
        close = _opening_tags(src, "onClick={onClose}")
        assert len(close) == 1 and "aria-label={tCommon('close')}" in close[0], path.name
        copy = _opening_tags(src, "onClick={handleCopyCode}")
        assert len(copy) == copies, path.name
        for tag in copy:
            assert "aria-label={tBot('copyCode')}" in tag and "title={tBot('copyCode')}" in tag, (path.name, tag)


# ── the paste check ──────────────────────────────────────────────────────────────────

# A synthetic token of the Bot API's shape: ten characters of id and colon, 35 after it.
_TOKEN = "123456789:AAH-synthetic_token_shape_012345678"


def _paste(text, phrases):
    return _run(PASTE, f"m.looksLikePastedInstructions({json.dumps(text)}, {json.dumps(phrases)})")


def _shown_line(locale, code):
    """`verifyStep2` as the reader sees it: the tags gone, the code in its place."""
    text = _catalogue(locale)["settings"]["telegramWizard"]["verifyStep2"]
    return re.sub(r"</?code>", "", text).replace("{digits}", code)


def _phrases(locale):
    """The phrases the window passes: `t.markup('verifyStep2', { digits: '' ... })` is the
    shown line with an empty code."""
    cat = _catalogue(locale)
    return [cat["settings"]["botSetup"]["waiting"], cat["settings"]["telegramWizard"]["waitingSendCode"],
            _shown_line(locale, "")]


def test_the_component_checks_the_phrases_the_reader_sees():
    src = _src(TELEGRAM)
    shown = src[src.index("const shownPhrases = ["):src.index("];", src.index("const shownPhrases = ["))]
    for phrase in ("tBot('waiting')", "t('waitingSendCode')",
                   "t.markup('verifyStep2', { digits: '', code: (chunks) => chunks })"):
        assert phrase in shown, phrase
    assert "looksLikePastedInstructions(botToken, shownPhrases)" in src
    assert "Waiting for verification" not in src


@pytest.mark.parametrize("locale", ["de", "ja", "en"])
def test_a_pasted_instruction_line_is_refused_in_the_interface_language(locale):
    """The verification step's line, copied with the code after it, is refused; so is the
    waiting line on its own. MUTATION: drop the given phrases from the loop - red for de and
    ja (the English line still meets the server's phrases)."""
    phrases = _phrases(locale)
    line = f"{phrases[1]} 123456"
    assert len(line) <= 60, line
    assert _paste(line, phrases) is True
    assert _paste(phrases[0], phrases) is True
    assert _paste(_TOKEN, phrases) is False


@pytest.mark.parametrize("locale", LOCALES)
def test_the_numbered_send_the_code_line_is_refused(locale):
    """The verify step's second instruction, copied with whatever code it showed and with or
    without its list number, is refused, and only because the window passes that line: the
    other two phrases and the server's English ones do not cover it in any language. The
    window passes the line with an empty code, which is the line's head only while the code
    closes the line, so every catalogue must end the message with it. MUTATIONS: drop the
    `t.markup('verifyStep2', ...)` phrase from the component - red (the static check); move
    the code to the middle of the ko sentence - red."""
    text = _catalogue(locale)["settings"]["telegramWizard"]["verifyStep2"]
    assert re.search(r"<code>\{digits\}</code>[\s\u2026:.!\uff1a\u3002\uff01]*$", text), text
    for pasted in (_shown_line(locale, "654321"), "2. " + _shown_line(locale, "654321")):
        assert _paste(pasted, _phrases(locale)) is True, pasted
        assert _paste(pasted, _phrases(locale)[:2]) is False, pasted


# The phrases the Telegram route refuses in a pasted token, read from its own check.
_SERVER_PHRASES = re.findall(r'"([^"]+)" in token', (ROOT / "vaf" / "api" / "telegram_routes.py").read_text(encoding="utf-8"))


def test_the_server_check_is_read():
    assert len(_SERVER_PHRASES) == 3, _SERVER_PHRASES


@pytest.mark.parametrize("phrase", _SERVER_PHRASES)
def test_the_server_phrases_hold_under_any_interface_language(phrase):
    """Every English phrase the server refuses is refused by the window too, whatever the
    reader's language. MUTATION: drop any one phrase from `SERVER_PHRASES` - red."""
    assert _paste(f"{phrase} 123456", _phrases("de")) is True


def test_a_phrase_without_a_letter_never_refuses_a_token():
    """MUTATION: drop the letter check - red (the empty phrase is inside every string)."""
    assert len(_TOKEN) == 45 and re.fullmatch(r"\d{9}:[A-Za-z0-9_-]{35}", _TOKEN)
    assert _paste(_TOKEN, ["\u2026", "", " : ", "\uff1a"]) is False
    assert _paste(_TOKEN, []) is False
    assert _paste("x" * 61, []) is True


# The fuzz oracle. The classifier must refuse every short string that holds a drawn phrase,
# with the punctuation that ends it on screen removed, in any case of its ASCII letters; it
# must never refuse a string of the Telegram token shape; and a phrase without a letter must
# never refuse anything. Draws come from the seven catalogues' two phrases.
_TRAILING = re.compile(r"[\s\u2026:.!\uff1a\u3002\uff01]+$")
_TOKEN_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-"
_JUNK_PHRASES = ["", "\u2026", " : ", "!", "\u3002", "\uff1a", "  "]


def _needle(phrase):
    return _TRAILING.sub("", phrase.strip())


def _draws(count, seed):
    rng = random.Random(seed)
    pool = [phrase for locale in LOCALES for phrase in _phrases(locale)]
    draws = []
    for i in range(count):
        phrases = rng.sample(pool, rng.randint(1, 4))
        token = "".join(rng.choice("0123456789") for _ in range(rng.randint(8, 10))) + ":" + "".join(
            rng.choice(_TOKEN_ALPHABET) for _ in range(35))
        kind = i % 3
        if kind == 0:
            draws.append({"text": token, "phrases": phrases, "want": False})
        elif kind == 1:
            needle = _needle(rng.choice(phrases))
            flipped = "".join(c.swapcase() if c.isascii() and rng.random() < 0.5 else c for c in needle)
            room = max(0, 60 - len(flipped))
            prefix_len = rng.randint(0, room)
            suffix_len = rng.randint(0, room - prefix_len)
            filler = _TOKEN_ALPHABET + " :"
            text = ("".join(rng.choice(filler) for _ in range(prefix_len)) + flipped
                    + "".join(rng.choice(filler) for _ in range(suffix_len)))
            draws.append({"text": text, "phrases": phrases, "want": True})
        else:
            junk = rng.sample(_JUNK_PHRASES, rng.randint(1, len(_JUNK_PHRASES)))
            draws.append({"text": token, "phrases": junk + (phrases if rng.random() < 0.5 else []), "want": False})
    return draws


def _classify(draws):
    if shutil.which("node") is None or not _TS.is_dir():
        pytest.skip("node or web/node_modules/typescript is not installed")
    script = (
        "const ts = require(process.argv[1]);"
        "const fs = require('fs');"
        "const src = fs.readFileSync(process.argv[2], 'utf8');"
        "const js = ts.transpileModule(src, {compilerOptions: {module: ts.ModuleKind.CommonJS,"
        " target: ts.ScriptTarget.ES2019}}).outputText;"
        "const mod = {exports: {}}; new Function('module', 'exports', 'require', js)(mod, mod.exports, require);"
        "const draws = JSON.parse(fs.readFileSync(0, 'utf8'));"
        "process.stdout.write(JSON.stringify(draws.map(d => mod.exports.looksLikePastedInstructions(d.text, d.phrases))));"
    )
    res = subprocess.run(["node", "-e", script, str(_TS), str(PASTE)], input=json.dumps(draws),
                         capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


def test_the_paste_check_holds_its_invariants_under_fuzz():
    """Seeded draws (300 in the suite; `VAF_FUZZ_DRAWS` for a larger run outside it).
    MUTATIONS: drop the letter check, or drop the trailing-punctuation trim - red."""
    count = int(os.environ.get("VAF_FUZZ_DRAWS", "300"))
    draws = _draws(count, seed=701)
    got = _classify(draws)
    wrong = [(d, g) for d, g in zip(draws, got) if g != d["want"]]
    assert not wrong, f"{len(wrong)} of {count} draws misjudged, first: {wrong[:3]}"
