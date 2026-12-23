# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The Cloud dashboard speaks the interface language throughout, and its copy says what it does.

Every word of `web/components/connections/CloudDashboard.tsx` comes from
`settings.cloudDashboard`, the Cloud setup window's own words for the same things
(`settings.cloudWizard`: the window title, "no account", add, sync now, disconnect, the last
sync line, the upload sentence, the sync and disconnect refusals) or `common` (Close, Search,
No results). The wider scan of tests/_web_source.py finds only the provider names, a key name
and the unit tails; every key of the namespace is drawn or read by a handler; the last sync is
`agoPhrase`, file sizes and dates take the interface locale; a refused call shows the server's
`detail` sentence or the translated fallback, never a browser exception; a sync answer is read
through `syncRefusal`, shared with the setup window and held here to that window's former inline
reading; and the copy is true: browse shows the cloud itself, Sync now uploads the VAF Sync
folder, the count line waits for the count, an account the search refused is said and never
counted as "no results", and the empty state waits for the account list.

The node parts (the ICU probe, the server render, the handler probe, the `syncRefusal` oracle)
are skipped without node or web/node_modules/typescript.
"""
import functools
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from _web_source import (ICU_FORMAT_SCRIPT, NODE_RENDER_PRELUDE, NODE_STATE_STUB, english_words, english_words_in,
                         keys_not_drawn, reader_text, scan_copy, strip_js_comments, values_left_in_english)

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
DASHBOARD = WEB / "components" / "connections" / "CloudDashboard.tsx"
WIZARD = WEB / "components" / "connections" / "CloudSetupWizard.tsx"
_TS = WEB / "node_modules" / "typescript"
LOCALES = ("de", "en", "ja", "ko", "th", "tr", "zh")
NAMESPACE = "settings.cloudDashboard"
# The setup window's and the common words the dashboard draws, by the same keys.
_REUSED = {
    "settings.cloudWizard": ("stepIntroTitle", "noAccounts", "addAccount", "addAnother", "syncNow", "disconnect",
                             "lastSync", "neverSynced", "uploadDesc", "syncFailed", "syncPartial", "removeFailed"),
    "common": ("close", "search", "noResults"),
}


def _src(path=DASHBOARD):
    return path.read_text(encoding="utf-8")


def _catalogue(locale):
    return json.loads((WEB / "messages" / f"{locale}.json").read_bytes())


def _dig(tree, dotted):
    for part in dotted.split("."):
        tree = tree[part]
    return tree


def _keys(locale="en"):
    return _dig(_catalogue(locale), NAMESPACE)


def _reused(locale):
    """{"namespace.key": value} of every reused key in `locale`."""
    cat = _catalogue(locale)
    return {f"{ns}.{key}": _dig(cat, ns)[key] for ns, keys in _REUSED.items() for key in keys}


def _needs_node():
    if shutil.which("node") is None or not _TS.is_dir():
        pytest.skip("node or web/node_modules/typescript is not installed")


def _node(script, *args, stdin=None):
    """Runs with TZ=UTC, so a file date is the same day on every machine."""
    _needs_node()
    res = subprocess.run(["node", "-e", script, str(WEB), *args], input=stdin, env=dict(os.environ, TZ="UTC"),
                         capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


# ── no English left ─────────────────────────────────────────────────────────────────

# The only literal text left in the file, each for a reason the copy cannot change.
_ALLOWED = {
    # Product names (`PROVIDER_META`), the same in every language.
    "Google Drive", "OneDrive", "Dropbox", "Nextcloud",
    # The key name `onKeyDown` compares against (`e.key === 'Enter'`), never shown.
    "Enter",
    # The unit tails of `formatSize`, read with their number as a template hole: `B`, `KB` and
    # `MB` are written the same in every language.
    "0 KB", "0 MB",
}


def test_no_english_copy_is_left_in_the_dashboard():
    """MUTATIONS: restore `placeholder="Search all clouds..."`, `err.detail || 'Browse failed'` or
    `title="My Drive"` - red."""
    left = [text for text in scan_copy(_src()) if text not in _ALLOWED]
    assert not left, "the Cloud dashboard still writes copy outside the catalogue:\n" + "\n".join(left)


# ── every key shown, the same keys everywhere ───────────────────────────────────────

# Keys a handler reads (the banner's sentences, the browser's confirm) rather than the render.
_HANDLER_ONLY = {"browseFailed", "searchFailed", "disconnectConfirm"}


def test_every_key_of_the_namespace_is_shown():
    """MUTATION: drop the `folderEmpty` line - red."""
    src = _src()
    unused, undrawn = keys_not_drawn(src, list(_keys()), _HANDLER_ONLY)
    assert not unused, f"catalogue keys the dashboard never names: {unused}"
    assert not undrawn, f"catalogue keys the dashboard never draws: {undrawn}"
    for key in _HANDLER_ONLY:
        assert f"t('{key}'" in strip_js_comments(src), key


_PLURAL_KEYS = ("syncedFiles", "searchFound", "searchPartial")
# CLDR's plural categories: one form in ja, ko, th and zh, `one` and `other` in the rest.
_ONE_FORM = {"ja", "ko", "th", "zh"}


def test_the_namespace_has_its_20_keys_in_every_language():
    """MUTATION: delete th `searchPartial` - red."""
    en = _keys("en")
    assert len(en) == 20, len(en)
    for locale in LOCALES:
        keys = _keys(locale)
        assert list(keys) == list(en), locale
        for key, text in en.items():
            assert sorted(re.findall(r"\{(\w+)\}", keys[key])) == sorted(re.findall(r"\{(\w+)\}", text)), (locale, key)
        for key in _PLURAL_KEYS:
            value = keys[key]
            assert value.startswith("{count, plural, ") and " other {" in value, (locale, key, value)
            assert (" one {" in value) is (locale not in _ONE_FORM), (locale, key, value)


# ── ICU: every value formats with what the dashboard passes ─────────────────────────

def _args(count):
    return {"syncedFiles": {"count": count}, "searchFound": {"count": count}, "searchPartial": {"count": count},
            "noMatch": {"query": "report"}, "rootTitle": {"provider": "Google Drive"},
            "disconnectConfirm": {"name": "alice@mail.test"}}


@functools.lru_cache(maxsize=None)
def _formatted_all(count):
    return _node(ICU_FORMAT_SCRIPT, stdin=json.dumps([list(LOCALES), NAMESPACE, _args(count), [], []]))


def _formatted(count, locales=LOCALES):
    """{locale: {"shown", "errors"}}: every value of the namespace formatted with `count`."""
    return {locale: _formatted_all(count)[locale] for locale in locales}


def test_every_value_formats_in_every_language():
    """use-intl's own createTranslator formats every value with the values the dashboard passes:
    no error, no raw placeholder, each value passed in; a plural reads differently for one and
    for two where the language has two forms. MUTATION: write `{count} Ergebnisse` without
    `plural` into de `searchFound` - red."""
    one, two = _formatted(1), _formatted(2)
    for locale in LOCALES:
        for out in (one[locale], two[locale]):
            assert not out["errors"], (locale, out["errors"])
            for key, text in out["shown"].items():
                assert "{" not in text and NAMESPACE not in text, (locale, key, text)
            for key, values in _args(1).items():
                for name, value in values.items():
                    if name != "count":
                        assert str(value) in out["shown"][key], (locale, key, value)
        for key in _PLURAL_KEYS:
            assert "1" in one[locale]["shown"][key] and "2" in two[locale]["shown"][key], (locale, key)
            if locale in ("de", "en"):
                shape = [re.sub(r"\d", "#", out[locale]["shown"][key]) for out in (one, two)]
                assert shape[0] != shape[1], (locale, key, shape)


# ── what the copy claims ────────────────────────────────────────────────────────────

# Words that would make a claim the code does not keep: the dashboard browses the cloud itself
# (`browse_cloud` keeps no local copy), Sync now uploads the VAF Sync folder and downloads
# nothing, a refused search is no search "across all" accounts, the root is not Google's "My
# Drive" for every provider, and on a phone the account list sits above the files, not beside.
_FALSE_CLAIM = re.compile(r"(?i)synced files|across all|my drive|sidebar|\bleft\b|automatic|background|download")


def test_the_copy_claims_nothing_the_code_does_not_do():
    """MUTATION: write "across all clouds" back into en `searchFound` - red."""
    for key, text in _keys("en").items():
        assert not _FALSE_CLAIM.search(text), (key, text)
    routes = (ROOT / "vaf" / "api" / "cloud_routes.py").read_text(encoding="utf-8")
    assert "cloud-only, no local sync" in routes, "browse may keep a local copy now; check the dashboard's copy"
    src = strip_js_comments(_src())
    assert "My Drive" not in src
    # The main sync button is the setup window's "Sync now", its tooltip the upload sentence.
    assert "title={tWizard('uploadDesc', { button: tWizard('syncNow') })}" in src
    assert "<RefreshCw className=\"w-4 h-4\" />}{tWizard('syncNow')}\n" in src


def test_the_header_title_leaves_room_for_the_search_and_the_close_button_on_a_phone():
    """At 390 px the title block kept its full width, so the search button was drawn over the
    close button once an account existed. Below `md` the block takes at most half of the header
    (its title and subtitle truncate); the desktop classes are unchanged. MUTATION: drop
    `max-md:max-w-[50%]` - red."""
    src = _src()
    assert '<div className="flex items-center gap-3 min-w-0 max-md:max-w-[50%]">' in src
    assert "max-md:text-lg truncate\">{tWizard('stepIntroTitle')}</h3>" in src
    assert "max-md:text-xs truncate\">{t('subtitle')}</p>" in src


def test_the_label_hint_fits_the_label_field():
    """The label field sits beside the sync and disconnect buttons, about 95 px wide at 12 px
    type, so its placeholder is one word; a sentence was cut mid-word in four languages.
    MUTATION: write "Label, for example Private or Work" back into en - red."""
    for locale in LOCALES:
        hint = _keys(locale)["labelPlaceholder"]
        assert len(hint) <= 12 and " " not in hint, (locale, hint)


def test_the_folder_name_survives_in_every_language():
    """MUTATION: write "VAF-Sync" in ja `disconnectConfirm` - red."""
    for locale in LOCALES:
        assert "VAF Sync" in _keys(locale)["disconnectConfirm"], locale


# ── a sync answer, read once for both windows ──────────────────────────────────────

# The setup window's reading of a sync answer as it was written inline before `syncRefusal`
# existed, kept here as the oracle: every case the helper answers must be the one this gave.
_SYNC_ORACLE_SCRIPT = NODE_RENDER_PRELUDE + r"""
const m = load('lib/apiRefusal.ts', {});
function former(ok, body, failedText, partialText) {
  const failed = ok && body?.ok === false;
  if (failed && !body?.error) return {text: partialText, reload: true};
  const refusal = m.refusalText(ok && !failed, failed ? { detail: body?.error } : body, failedText);
  return refusal ? {text: refusal, reload: false} : {text: null, reload: true};
}
const bodies = [null, undefined, {}, {ok: true}, {ok: false}, {ok: false, error: ''}, {ok: false, error: 'x'},
  {ok: false, error: 5}, {ok: false, error: 'x', detail: 'y'}, {ok: false, detail: 'y'}, {detail: 'y'},
  {detail: []}, {detail: '  '}, 'html', 0, []];
const out = [];
for (const ok of [true, false]) {
  for (const body of bodies) {
    out.push({ok, body: body === undefined ? '<undefined>' : body,
              got: m.syncRefusal(ok, body, 'FAILED', 'PARTIAL'), want: former(ok, body, 'FAILED', 'PARTIAL')});
  }
}
process.stdout.write(JSON.stringify(out));
"""


def test_sync_refusal_answers_every_case_as_the_setup_window_did():
    """`syncRefusal` against the setup window's former inline reading, over every shape of
    answer the route and a proxy can give, with and without HTTP success. MUTATIONS: treat
    `error: 'x'` as partial, or reload on a refusal - red."""
    cases = _node(_SYNC_ORACLE_SCRIPT)
    assert len(cases) == 32
    wrong = [case for case in cases if case["got"] != case["want"]]
    assert not wrong, wrong
    by = {(case["ok"], json.dumps(case["body"])): case["got"] for case in cases}
    assert by[(True, '{"ok": false}')] == {"text": "PARTIAL", "reload": True}
    assert by[(True, '{"ok": false, "error": "x"}')] == {"text": "x", "reload": False}
    assert by[(True, '{"ok": true}')] == {"text": None, "reload": True}
    assert by[(False, '{"detail": "y"}')] == {"text": "y", "reload": False}
    assert by[(False, '"html"')] == {"text": "FAILED", "reload": False}


def test_both_windows_read_a_sync_answer_through_the_one_helper():
    for path in (DASHBOARD, WIZARD):
        src = strip_js_comments(_src(path))
        assert "syncRefusal(res.ok, await res.json().catch(() => null), " in src, path.name
        assert "body?.ok" not in src and "?.error" not in src, path.name


# ── refusals ────────────────────────────────────────────────────────────────────────

def test_no_browser_exception_and_no_raw_detail_reaches_the_banner():
    """Every body is read with `.catch(() => null)`, so a proxy's HTML page cannot throw the
    browser's English `SyntaxError` into the banner; no handler shows an exception message or
    reads `detail` by hand. MUTATION: drop one `.catch(() => null)` - red."""
    src = strip_js_comments(_src())
    reads = re.findall(r"\.json\(\)(\.catch\(\(\) => null\))?", src)
    assert len(reads) == 6 and all(reads), reads
    assert not re.search(r"\be\??\.message\b|err\.detail|\.detail \|\|", src)


# ── the dashboard as the reader sees it ─────────────────────────────────────────────

_STUBS = r"""
const stubs = {
  'react': reactStub,
  'next-intl': translatorStubs(locale, messages),
  'lucide-react': new Proxy({}, {get: (_, name) => (name === '__esModule' ? undefined : () => null)}),
  '@/lib/utils': {cn: (...a) => a.filter(Boolean).join(' ')},
  '@/lib/apiRefusal': load('lib/apiRefusal.ts', {}),
  '@/lib/retryAfter': load('lib/retryAfter.ts', {}),
};
const mod = load('components/connections/CloudDashboard.tsx', stubs);
const props = {isOpen: true, onClose() {}, onOpenAddWizard() {}};
const now = Date.now() / 1000;
const accounts = [
  {account_id: 'a1', provider: 'google_drive', display_name: 'alice@mail.test', label: 'Alpha',
   last_synced_at: now - 300, total_files: 3},
  {account_id: 'a2', provider: 'dropbox', display_name: 'Bob', last_synced_at: null},
];
const folder = {file_id: 'f1', name: 'Reports', path: '/Reports', size: 0, modified_time: 0, is_folder: true};
const file = {file_id: 'f2', name: 'plan.pdf', path: '/plan.pdf', size: 1536, modified_time: 1766000000, is_folder: false};
const hits = [file, folder].map((it) => Object.assign({account_id: 'a1', account_display_name: 'alice@mail.test'}, it));
const run0 = {query: '', refused: 0, of: 0};
"""

# The dashboard's own state, by its numbered `useState` call: #0 accounts, #1 loading, #2 the
# banner, #3 the selected account, #4 the folder's items, #9 the query, #10 the results, #11 a
# search running, #13 the last search that ran.
_RENDER_SCRIPT = NODE_RENDER_PRELUDE + NODE_STATE_STUB + r"""
const locale = process.argv[2];
const messages = JSON.parse(fs.readFileSync(path.join(W, 'messages', locale + '.json'), 'utf8'));
""" + _STUBS + r"""
const C = mod.default;
const list = {0: [[], accounts]};
const query = Object.assign({9: ['', 'report']}, list);
const out = {
  loading: draw(C, props, {1: [false, true]}),
  empty: draw(C, props),
  pick: draw(C, props, list),
  browse: draw(C, props, Object.assign({3: [null, 'a1'], 4: [[], [folder, file]]}, list)),
  emptyFolder: draw(C, props, Object.assign({3: [null, 'a1']}, list)),
  banner: draw(C, props, Object.assign({2: ['', 'BANNER'], 3: [null, 'a1']}, list)),
  typing: draw(C, props, query),
  typingInFolder: draw(C, props, Object.assign({3: [null, 'a1'], 4: [[], [folder, file]]}, query)),
  searching: draw(C, props, Object.assign({11: [false, true], 13: [run0, {query: 'report', refused: 1, of: 2}]}, query)),
  firstSearch: draw(C, props, Object.assign({11: [false, true]}, query)),
  results: draw(C, props, Object.assign({10: [[], hits], 13: [run0, {query: 'report', refused: 1, of: 2}]}, query)),
  // The field already holds a new query; the pane answers for the one that was searched.
  noMatch: draw(C, props, Object.assign({13: [run0, {query: 'report', refused: 0, of: 2}]}, list, {9: ['', 'repor']})),
  allRefused: draw(C, props, Object.assign({13: [run0, {query: 'report', refused: 2, of: 2}]}, query)),
  fileDate: new Date(1766000000 * 1000).toLocaleDateString(locale),
};
// The stub's own guards: a chosen state the render never reaches, or one whose start value is
// not the component's, fails the draw instead of drawing another state.
const refuses = (states) => { try { draw(C, props, states); return false; } catch (e) { return true; } };
out.stubRefuses = [refuses({99: [null, 1]}), refuses({0: [['x'], accounts]})];
failOnIntlErrors();
process.stdout.write(JSON.stringify(out));
"""


def _render(locale):
    return _node(_RENDER_SCRIPT, locale)


# The opening tag of the strip over the search results.
_SEARCH_STRIP = '<div class="shrink-0 px-4 py-3 border-b border-gray-200 bg-gray-50/80">'


def _text(markup):
    return reader_text(markup)


def _flat(text):
    """Compared without whitespace: Thai and Chinese values sit beside markup gaps."""
    return re.sub(r"\s+", "", text)


# Whole values a language writes exactly as English does. None today.
_SAME_VALUE: set[str] = set()
# Words a language writes the same as English: the folder's name and German's "Cloud".
_SAME_WORD = {"Sync", "Cloud"}


def _english_words():
    """The English words of four letters or more the dashboard can show."""
    return english_words(list(_keys("en").values()) + list(_reused("en").values()))


@pytest.mark.parametrize("locale", LOCALES)
def test_the_dashboard_renders_in_the_interface_language(locale):
    """Rendered by React from the real component with the real catalogue in each of its states:
    loading, no account, two accounts (one synced five minutes ago with its count loaded, one
    never synced), a folder with a folder and a file, an empty folder, an error banner, a query
    typed, a search running, results with one account refused, no match, every account
    refused. Every key the render draws is there as the locale writes it, the icon buttons carry
    the locale's names, the root button shows the provider, the count line waits for the count,
    no "no results" is shown for a search nothing answered, and outside English no English word
    of the dashboard's values is left. MUTATIONS: write "Open" back as JSX text (red outside en),
    or draw the count line without its count (red)."""
    out = _render(locale)
    cat, keys = _catalogue(locale), _keys(locale)
    wizard, common = cat["settings"]["cloudWizard"], cat["common"]
    shown = _formatted(1, [locale])[locale]["shown"]
    found_two = _formatted(2, [locale])[locale]["shown"]
    states = {name: markup for name, markup in out.items() if name not in ("fileDate", "stubRefuses")}
    assert out["stubRefuses"] == [True, True], "the numbered useState stub draws a state it was not given"
    every = _flat(" ".join(_text(markup) for markup in states.values()))
    for key, value in shown.items():
        if key not in _HANDLER_ONLY and key not in ("syncedFiles", "searchFound"):
            assert _flat(value) in every, (locale, key, value)
    for key in ("syncedFiles", "searchFound"):
        assert _flat(_formatted(3 if key == "syncedFiles" else 2, [locale])[locale]["shown"][key]) in every, (locale, key)
    upload = wizard["uploadDesc"].replace("{button}", wizard["syncNow"])
    for key in ("stepIntroTitle", "noAccounts", "addAccount", "addAnother", "syncNow", "disconnect", "neverSynced"):
        assert _flat(wizard[key]) in every, (locale, key)
    assert _flat(upload) in _flat(_text(out["pick"])) and _flat(upload) in _flat(_text(out["browse"]))
    assert _flat(wizard["lastSync"].split("{when}")[0]) in _flat(_text(out["pick"])), locale

    # Loading: the spinner, not "no account"; then the empty state.
    assert _flat(wizard["noAccounts"]) not in _flat(_text(out["loading"]))
    assert _flat(keys["emptyBody"]) not in _flat(_text(out["loading"]))
    assert _flat(wizard["noAccounts"]) in _flat(_text(out["empty"]))
    # The names of the icon buttons and the root button.
    assert f'aria-label="{common["close"]}"' in out["empty"]
    assert f'aria-label="{common["search"]}"' in out["pick"]
    assert f'aria-label="{wizard["syncNow"]}"' in out["pick"]
    root = shown["rootTitle"]
    assert f'aria-label="{root}"' in out["browse"] and f'title="{root}"' in out["browse"]
    assert ">Google Drive</span>" in out["browse"]
    # The count line is drawn for the account whose count is loaded, and only for it: the
    # plural's fixed words are there once (the never-synced account would add a second line).
    pick = _text(out["pick"])
    three = _formatted(3, [locale])[locale]["shown"]["syncedFiles"]
    assert pick.count(three) == 1, (locale, three)
    frame = max(three.split("3"), key=len).strip()
    assert pick.count(frame) == 1, (locale, frame)
    # Search: nothing answered means no "no results" and no "no match".
    for state in ("typing", "allRefused"):
        assert _flat(common["noResults"]) not in _flat(_text(out[state])), (locale, state)
        assert _flat(shown["noMatch"]) not in _flat(_text(out[state])), (locale, state)
    assert _flat(found_two["searchPartial"]) in _flat(_text(out["allRefused"]))
    assert _flat(shown["searchPartial"]) in _flat(_text(out["results"]))
    # While a search runs, the last run's refusals are not shown under "Searching".
    assert _flat(shown["searchPartial"]) not in _flat(_text(out["searching"])), locale
    assert _flat(common["noResults"]) in _flat(_text(out["noMatch"]))
    assert _flat(shown["noMatch"]) in _flat(_text(out["noMatch"]))
    assert _flat(keys["noMatch"].replace("{query}", "repor")) not in _flat(_text(out["noMatch"])), locale
    # A typed query opens no search: the account choice or the folder stays, and no empty
    # strip is drawn in any state.
    assert _flat(keys["pickHeading"]) in _flat(_text(out["typing"]))
    assert "plan.pdf" in out["typingInFolder"] and _flat(keys["folder"]) in _flat(_text(out["typingInFolder"]))
    for state in ("typing", "typingInFolder"):
        assert _SEARCH_STRIP not in out[state], (locale, state)
    for name, markup in states.items():
        assert not re.search(r"<p[^>]*></p>", markup), (locale, name)
        assert not re.search(_SEARCH_STRIP + r"</div>", markup), (locale, name)
    # The first search of the window, before any run answered, already draws its pane.
    assert _flat(shown["searching"]) in _flat(_text(out["firstSearch"])), locale
    assert _flat(keys["pickHeading"]) not in _flat(_text(out["firstSearch"])), locale
    # The name of an account can always be read whole, and its label field is named.
    assert 'title="alice@mail.test"' in out["pick"]
    assert out["pick"].count(f'aria-label="{keys["labelPlaceholder"]}"') == 2, locale
    assert "BANNER" in out["banner"]
    # Dates and sizes in the interface locale.
    assert out["fileDate"] in _text(out["browse"]) and out["fileDate"] in _text(out["results"])
    if locale == "de":
        assert "vor 5 Minuten" in pick
        assert "1,5 KB" in _text(out["browse"]) and "17.12.2025" in _text(out["browse"])
    if locale == "en":
        assert "5 minutes ago" in pick and "1.5 KB" in _text(out["browse"])
    if locale != "en":
        text = " ".join(_text(markup) for markup in states.values())
        left = english_words_in(text, _english_words(), _SAME_WORD)
        assert not left, (locale, left)


@pytest.mark.parametrize("locale", [loc for loc in LOCALES if loc != "en"])
def test_no_value_the_dashboard_shows_is_left_in_english(locale):
    """Every value of the namespace and of the keys it reuses, also those only a handler shows,
    holds no English word of them; a value equal to its English one is refused too, apart from
    `_SAME_VALUE`. MUTATION: write "Folder" into de `folder` - red."""
    values = dict(_keys(locale), **_reused(locale))
    english = dict(_keys("en"), **_reused("en"))
    left = values_left_in_english(values, english, _english_words(), _SAME_VALUE, _SAME_WORD)
    assert not left, (locale, left)


def test_every_same_value_is_still_written_as_english_somewhere():
    """An entry of `_SAME_VALUE` no language uses any more would let a later English value pass
    unseen; drop it when this turns red."""
    english = dict(_keys("en"), **_reused("en"))
    used = {value for locale in LOCALES if locale != "en"
            for key, value in dict(_keys(locale), **_reused(locale)).items() if value == english[key]}
    assert _SAME_VALUE <= used, sorted(_SAME_VALUE - used)


# ── what the handlers do ────────────────────────────────────────────────────────────

# Renders the dashboard in a chosen state, keeps its effects and the click handlers of the
# buttons by name, then runs one of them against a stubbed `fetch` (and `confirm`) and reports
# every state it set, in order, by its `useState` number, and every request it made.
_ACT_SCRIPT = NODE_RENDER_PRELUDE + NODE_STATE_STUB + r"""
const locale = 'de';
const messages = JSON.parse(fs.readFileSync(path.join(W, 'messages', locale + '.json'), 'utf8'));
""" + _STUBS + r"""
const [scenario, answers, confirmAnswer, unnamed] = JSON.parse(fs.readFileSync(0, 'utf8'));
if (unnamed) accounts.forEach((a) => { delete a.display_name; });
const effects = [], sets = [], requests = [], confirms = [], handlers = {};
reactStub.useEffect = (fn) => { effects.push(fn); };
const baseUseState = reactStub.useState;
reactStub.useState = function (init) {
  const at = call;
  const [value] = baseUseState(init);
  // A functional update is applied to the value this render drew, so its result is reported.
  return [value, (next) => sets.push([at, typeof next === 'function' ? next(value) : next])];
};
reactStub.createElement = function (type, p, ...children) {
  const name = p && (p['aria-label'] || (typeof children[0] === 'string' ? children[0] : null));
  if (name && p.onClick && !(name in handlers)) handlers[name] = p.onClick;  // the first account's
  return React.createElement(type, p, ...children);
};
let release = null;
globalThis.confirm = (text) => { confirms.push(text); return confirmAnswer; };
globalThis.fetch = (url, opts) => {
  const method = (opts && opts.method) || 'GET';
  requests.push(method + ' ' + url);
  const where = url.split('?')[0];
  const key = Object.keys(answers).find((k) => k === method + ' ' + where || k === where);
  if (!key) throw new Error('no answer for ' + method + ' ' + url);
  let answer = answers[key];
  if (answer && answer.seq) answer = answer.seq.shift();  // one answer per call, in order
  if (answer && answer.hold) {
    // Held until release(): the answer of a request still in flight.
    const later = answer.hold;
    return new Promise((resolve) => { held.push(() => resolve(respond(later))); });
  }
  if (answer === 'network') return Promise.reject(new TypeError('Failed to fetch'));
  if (answer === 'pending') {
    return new Promise((resolve) => { release = () => resolve({ok: true, json: async () => ({accounts: []})}); });
  }
  return Promise.resolve(respond(answer));
};
function respond(answer) {
  return {ok: answer[0] < 400, status: answer[0], json: async () => {
    if (answer[1] === '<html>') throw new SyntaxError('Unexpected token <');
    return answer[1];
  }};
}
const held = [];
const releaseHeld = () => { held.splice(0).forEach((go) => go()); };
const tick = () => new Promise((resolve) => setTimeout(resolve, 0));
const s = {0: [[], accounts]};
(async () => {
  const run = {
    async openFirst() { draw(mod.default, props); effects[0](); const before = sets.slice(); release(); await tick(); await tick(); return {before}; },
    async openAgain() { draw(mod.default, props, s); effects[0](); await tick(); await tick(); return {}; },
    async browse() { draw(mod.default, props, Object.assign({3: [null, 'a1']}, s)); effects[1](); await tick(); await tick(); return {}; },
    async search() { draw(mod.default, props, Object.assign({9: ['', 'report']}, s)); await handlers[messages.common.search](); return {}; },
    async clearWhileSearching() {
      draw(mod.default, props, Object.assign({9: ['', 'report']}, s));
      const running = handlers[messages.common.search]();
      await tick();
      const clearedAt = sets.length;
      handlers[messages.settings.cloudDashboard.clearSearch]();
      releaseHeld();
      await running;
      return {clearedAt};
    },
    async newerSearch() {
      draw(mod.default, props, Object.assign({9: ['', 'report']}, s));
      const older = handlers[messages.common.search]();
      await tick();
      await handlers[messages.common.search]();
      const newerDoneAt = sets.length;
      releaseHeld();
      await older;
      return {newerDoneAt};
    },
    async sync() { draw(mod.default, props, s); handlers[messages.settings.cloudWizard.syncNow]({stopPropagation() {}}); await tick(); await tick(); return {}; },
    async remove() { draw(mod.default, props, Object.assign({3: [null, 'a1']}, s)); handlers[messages.settings.cloudWizard.disconnect]({stopPropagation() {}}); await tick(); await tick(); return {}; },
  };
  const extra = await run[scenario]();
  process.stdout.write(JSON.stringify(Object.assign({sets, requests, confirms}, extra)));
})().catch((e) => { process.stderr.write(String(e && e.stack || e)); process.exit(1); });
"""

_ACCOUNTS = "GET /api/cloud/accounts"
_A1 = "/api/cloud/accounts/a1"
_A2 = "/api/cloud/accounts/a2"


def _act(scenario, answers, confirm=True, unnamed=False):
    """`unnamed`: the accounts carry no display name, only their id."""
    return _node(_ACT_SCRIPT, stdin=json.dumps([scenario, answers, confirm, unnamed]))


def _de(key, namespace=NAMESPACE):
    return _dig(_catalogue("de"), namespace)[key]


def _banners(out):
    return [value for at, value in out["sets"] if at == 2]


def test_the_accounts_list_waits_for_its_first_answer():
    """On the first open the spinner is set before the request and cleared after it, so "no
    account" never flashes; a refresh of a list already shown keeps it in place. MUTATION: drop
    `setLoading(true)` - red."""
    first = _act("openFirst", {_ACCOUNTS: "pending"})
    assert [1, True] in first["before"] and [1, False] not in first["before"]
    assert first["sets"][-1] == [1, False]
    again = _act("openAgain", {_ACCOUNTS: [200, {"accounts": []}]})
    assert [1, True] not in again["sets"] and again["sets"][-1] == [1, False]
    assert [0, []] in again["sets"]


def test_an_answer_with_no_account_list_keeps_the_list_shown():
    """A proxy's page, an answer without `accounts` or a dropped connection is no proof that
    every account is gone, so the list shown stays instead of the empty state. MUTATION: clear
    the list on an unreadable answer again - red."""
    for answer in ([200, "<html>"], [200, {}], [502, "<html>"], "network"):
        out = _act("openAgain", {_ACCOUNTS: answer})
        assert not [value for at, value in out["sets"] if at == 0], (answer, out["sets"])


def test_a_refused_browse_shows_the_server_sentence_or_the_fallback():
    """MUTATION: show a validation list or an HTML page's error instead of the fallback - red."""
    for answer, banner in (([401, {"detail": "Credentials not found."}], "Credentials not found."),
                           ([422, {"detail": [{"msg": "bad"}]}], _de("browseFailed")),
                           ([502, "<html>"], _de("browseFailed")),
                           ([200, "<html>"], _de("browseFailed")),
                           ([200, {}], _de("browseFailed")),
                           ("network", _de("browseFailed"))):
        out = _act("browse", {f"{_A1}/browse": answer, f"{_A1}/status": [200, {"total_files": 1}]})
        assert _banners(out) == ["", banner], (answer, out["sets"])
        assert [4, []] in out["sets"]
    empty = _act("browse", {f"{_A1}/browse": [200, {"items": []}], f"{_A1}/status": [200, {"total_files": 1}]})
    assert _banners(empty) == [""] and [4, []] in empty["sets"] and [6, "root"] in empty["sets"]


def test_a_search_says_which_accounts_it_could_not_search():
    """An account that refuses the search (every Nextcloud account today: the route asks for
    OAuth credentials) is counted and said, never shown as "no results"; when none answered the
    banner says the search could not run. MUTATIONS: skip a refused account silently again, or
    drop the all-refused banner - red."""
    ok = [200, {"items": [{"file_id": "f", "name": "report.pdf", "is_folder": False}]}]
    refused = [401, {"detail": "Credentials not found. Remove and reconnect the account."}]
    some = _act("search", {f"{_A1}/search": ok, f"{_A2}/search": refused})
    assert [13, {"query": "report", "refused": 1, "of": 2}] in some["sets"]
    assert _banners(some) == [""]
    assert any(at == 10 and len(value) == 1 for at, value in some["sets"])
    none = _act("search", {f"{_A1}/search": refused, f"{_A2}/search": [502, "<html>"]})
    assert [13, {"query": "report", "refused": 2, "of": 2}] in none["sets"]
    assert _banners(none) == ["", _de("searchFailed")]
    # Each account answers on its own: a dropped request or a body with no item list counts
    # that account alone.
    for failed in ("network", [200, "<html>"], [200, {"detail": "x"}]):
        one = _act("search", {f"{_A1}/search": failed, f"{_A2}/search": ok})
        assert [13, {"query": "report", "refused": 1, "of": 2}] in one["sets"], (failed, one["sets"])
        assert _banners(one) == [""] and any(at == 10 and len(value) == 1 for at, value in one["sets"])
    lost = _act("search", {f"{_A1}/search": "network", f"{_A2}/search": [200, "<html>"]})
    assert [13, {"query": "report", "refused": 2, "of": 2}] in lost["sets"]
    assert _banners(lost) == ["", _de("searchFailed")]
    empty = _act("search", {f"{_A1}/search": [200, {"items": []}], f"{_A2}/search": [200, {"items": []}]})
    assert [13, {"query": "report", "refused": 0, "of": 2}] in empty["sets"] and _banners(empty) == [""]


def test_a_search_left_behind_writes_nothing():
    """Clear during a search ends it at once (no spinner, no pane), and its answers, arriving
    later, restore nothing; of two searches only the newer one writes. MUTATIONS: let Clear keep
    the running search, or let a stale search write its answers - red."""
    held = {"hold": [200, {"items": [{"file_id": "f", "name": "report.pdf", "is_folder": False}]}]}
    out = _act("clearWhileSearching", {f"{_A1}/search": held, f"{_A2}/search": held})
    after = out["sets"][out["clearedAt"]:]
    assert [11, False] in after and [13, {"query": "", "refused": 0, "of": 0}] in after, after
    assert not [value for at, value in after if at == 10 and value], after
    assert not [value for at, value in after if at == 13 and value["query"]], after
    assert _banners(out) == [""]
    one = [200, {"items": [{"file_id": "old", "name": "old.pdf", "is_folder": False}]}]
    two = [200, {"items": [{"file_id": "a", "name": "a.pdf", "is_folder": False},
                           {"file_id": "b", "name": "b.pdf", "is_folder": False}]}]
    answers = {f"{_A1}/search": {"seq": [{"hold": one}, two]}, f"{_A2}/search": {"seq": [{"hold": one}, two]}}
    out = _act("newerSearch", answers)
    newer = out["sets"][:out["newerDoneAt"]]
    assert any(at == 10 and len(value) == 4 for at, value in newer), newer
    assert out["sets"][out["newerDoneAt"]:] == [], out["sets"][out["newerDoneAt"]:]


def test_a_sync_answer_is_shown_and_the_list_follows_what_the_server_saved():
    """A sync that threw shows its sentence and keeps the list (no time was saved); a partial
    sync says so and reloads the list (its time was saved); a refusal that is no sentence gets
    the setup window's fallback; a full sync reloads silently."""
    wizard = "settings.cloudWizard"
    sync = f"POST {_A1}/sync"
    cases = (
        ([200, {"ok": False, "error": "boom"}], ["", "boom"], False),
        ([200, {"ok": False, "errors": 2}], ["", _de("syncPartial", wizard)], True),
        ([502, "<html>"], ["", _de("syncFailed", wizard)], False),
        ("network", ["", _de("syncFailed", wizard)], False),
        ([200, {"ok": True}], [""], True),
    )
    for answer, banners, reloaded in cases:
        out = _act("sync", {sync: answer, _ACCOUNTS: [200, {"accounts": []}]})
        assert _banners(out) == banners, (answer, out["sets"])
        assert (_ACCOUNTS in out["requests"]) is reloaded, (answer, out["requests"])


def test_a_refused_disconnect_is_shown_and_keeps_the_account():
    """The confirm names the account; a refused DELETE shows its sentence and neither reloads
    nor deselects; a cancelled confirm sends nothing. MUTATION: ignore the DELETE's answer
    again - red."""
    delete = f"DELETE {_A1}"
    refused = _act("remove", {delete: [404, {"detail": "Account not found"}], _ACCOUNTS: [200, {"accounts": []}]})
    assert refused["confirms"] == [_de("disconnectConfirm").replace("{name}", "alice@mail.test")]
    assert _banners(refused) == ["", "Account not found"]
    assert _ACCOUNTS not in refused["requests"] and [3, None] not in refused["sets"]
    lost = _act("remove", {delete: "network", _ACCOUNTS: [200, {"accounts": []}]})
    assert _banners(lost) == ["", _de("removeFailed", "settings.cloudWizard")]
    done = _act("remove", {delete: [200, {"ok": True}], _ACCOUNTS: [200, {"accounts": []}]})
    assert _banners(done) == [""] and _ACCOUNTS in done["requests"] and [3, None] in done["sets"]
    # A refresh that fails keeps the list shown, so the account leaves it before the refresh.
    stale = _act("remove", {delete: [200, {"ok": True}], _ACCOUNTS: "network"})
    lists = [value for at, value in stale["sets"] if at == 0]
    assert [[a["account_id"] for a in value] for value in lists] == [["a2"]], stale["sets"]
    assert [3, None] in stale["sets"] and _banners(stale) == [""]
    cancelled = _act("remove", {delete: [200, {"ok": True}]}, confirm=False)
    assert cancelled["requests"] == [] and cancelled["sets"] == []
    unnamed = _act("remove", {delete: [200, {"ok": True}]}, confirm=False, unnamed=True)
    assert unnamed["confirms"] == [_de("disconnectConfirm").replace("{name}", "a1")]
