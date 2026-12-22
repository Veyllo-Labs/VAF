# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The Cloud setup window speaks the interface language throughout.

Every word comes from `settings.cloudWizard`, `common` (Back, Next, Close, Save, the sign-in
page) or `settings.general` (the six credential labels, the same words the Settings form shows
for the same config keys). The wider scan of tests/_web_source.py reads the window and finds
only product names and address formats; every key of the namespace is drawn or read by a
handler; the time of the last sync is `agoPhrase` in the interface locale; a refused call shows
the server's `detail` sentence or the translated fallback, never a browser exception; and the
copy says what the code does (uploads on sync, no download direction).

The node parts (the real `agoPhrase`, the ICU probe, the server render of the intro) are
skipped without node or web/node_modules/typescript.
"""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from _web_source import keys_not_drawn, scan_copy, strip_js_comments

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
CLOUD = WEB / "components" / "connections" / "CloudSetupWizard.tsx"
RETRY_AFTER = WEB / "lib" / "retryAfter.ts"
_TS = WEB / "node_modules" / "typescript"
LOCALES = ("de", "en", "ja", "ko", "th", "tr", "zh")


def _src():
    return CLOUD.read_text(encoding="utf-8")


def _catalogue(locale):
    return json.loads((WEB / "messages" / f"{locale}.json").read_bytes())


def _keys(locale="en"):
    return _catalogue(locale)["settings"]["cloudWizard"]


def _needs_node():
    if shutil.which("node") is None or not _TS.is_dir():
        pytest.skip("node or web/node_modules/typescript is not installed")


# ── no English left ─────────────────────────────────────────────────────────────────

# The only literal text left in the window: product and vendor names, which are the same in
# every language, and the addresses and address formats the reader types or opens.
_ALLOWED = {
    "Google Drive", "Microsoft OneDrive", "Dropbox", "Nextcloud", "Apple iCloud", "Apple iCloud Drive",
    "Google", "Microsoft",
    "https://portal.azure.com/#blade/Microsoft_AAD_RegisteredApps/ApplicationsListBlade",
    "https://cloud.example.com",
}


def test_no_english_copy_is_left_in_the_window():
    """MUTATIONS: restore the `'Sync failed'` fallback, or put back `title="Sync now"` - red."""
    left = [text for text in scan_copy(_src()) if text not in _ALLOWED]
    assert not left, "the Cloud window still writes copy outside the catalogue:\n" + "\n".join(left)


# ── every key shown ─────────────────────────────────────────────────────────────────

# Keys a handler reads (the error banner's sentences) rather than the render.
_HANDLER_ONLY = {"startFailed", "noSignInUrl", "fieldsRequired", "connectFailed", "icloudFailed",
                 "removeFailed", "syncFailed", "syncPartial"}
_HEADER_KEY = re.compile(r"^step[A-Z]\w*(?:Title|Subtitle)$")
_HEADER_RENDER = ("{stepWords[STEPS[currentStep].id][0]}", "{stepWords[STEPS[currentStep].id][1]}")


def test_every_key_of_the_namespace_is_shown():
    """MUTATIONS: drop the `icloudFolder` line, or comment it out - red."""
    src = _src()
    assert all(part in src for part in _HEADER_RENDER)
    unused, undrawn = keys_not_drawn(src, list(_keys()), _HANDLER_ONLY, _HEADER_KEY)
    assert not unused, f"catalogue keys the window never names: {unused}"
    assert not undrawn, f"catalogue keys the window never draws: {undrawn}"
    for key in _HANDLER_ONLY:
        assert f"t('{key}')" in strip_js_comments(src), key


def test_the_namespace_has_its_44_new_keys_in_every_language():
    en = _keys("en")
    assert len(en) == 6 + 44, len(en)
    for locale in LOCALES:
        keys = _keys(locale)
        assert list(keys) == list(en), locale
        for key, text in en.items():
            assert sorted(re.findall(r"\{(\w+)\}", keys[key])) == sorted(re.findall(r"\{(\w+)\}", text)), (locale, key)
            assert sorted(re.findall(r"</?\w+>", keys[key])) == sorted(re.findall(r"</?\w+>", text)), (locale, key)


def test_the_folder_name_survives_in_every_language():
    """`VAF Sync` is the real folder name (`SYNC_FOLDER_NAME`), so every language writes it as
    is; the identifier guard holds it for the styled locales, this for de and en too.
    MUTATION: write "VAF-Sync" in de - red."""
    base = (ROOT / "vaf" / "cloud" / "base.py").read_text(encoding="utf-8")
    assert 'SYNC_FOLDER_NAME = "VAF Sync"' in base
    for locale in LOCALES:
        keys = _keys(locale)
        for key in ("introBody", "uploadDesc", "icloudBody", "icloudFolder"):
            assert "VAF Sync" in keys[key], (locale, key)


# ── what the copy claims ────────────────────────────────────────────────────────────

_FALSE_CLAIM = re.compile(r"(?i)vice versa|bi-?directional|download.*automatic|automatic.*download")


def test_the_copy_claims_no_download_direction():
    """Downloads into the sync folder are refused today and the background sync is off by
    default, so the window promises uploads on sync and nothing that comes back.
    MUTATION: restore "and vice versa" in en - red."""
    for key, text in _keys("en").items():
        assert not _FALSE_CLAIM.search(text), (key, text)
    assert "Bi-directional" not in _src() and "vice versa" not in _src()
    assert not re.search(r"(?i)\bsync", _keys("en")["stepIntroSubtitle"])
    assert "abgleich" not in _keys("de")["stepIntroSubtitle"].lower()


def test_the_copy_says_when_files_are_uploaded():
    """Files in the VAF Sync folder go up when the sync button is chosen, and the line names that
    button by its own label. It names no schedule: the background worker (`cloud_sync_enabled`,
    off by default) syncs `cloud_sync/<provider>`, while the window's sync and the agent's
    `cloud_storage` tool use `cloud_sync/<account_id>`, so a scheduled run never sees the folder
    the window describes. The day the worker reads the account's folder this test turns red, and
    the line may name the schedule again. MUTATIONS: pass the button word as a literal, or write
    the schedule back into en - red."""
    assert "t('uploadDesc', { button: t('syncNow') })" in _src()
    for locale in LOCALES:
        assert "{button}" in _keys(locale)["uploadDesc"], locale
    assert not re.search(r"(?i)schedul|administrator|background|automatic", _keys("en")["uploadDesc"])
    worker = (ROOT / "vaf" / "cloud" / "sync_worker.py").read_text(encoding="utf-8")
    routes = (ROOT / "vaf" / "api" / "cloud_routes.py").read_text(encoding="utf-8")
    tool = (ROOT / "vaf" / "tools" / "cloud_storage.py").read_text(encoding="utf-8")
    todo = ("the background worker now syncs the account's folder: the upload line "
            "(settings.cloudWizard.uploadDesc) in all seven catalogues may name the schedule again; "
            "update this test, CHANGELOG.md, docs/platform/I18N.md and the VAF Sync limitation in "
            "docs/integrations/CONNECTIONS.md")
    assert 'base = Platform.data_dir() / "users" / username / "cloud_sync" / provider' in worker, todo
    assert "local_dir = _get_user_sync_dir(username, provider_name)" in worker, todo
    for src in (routes, tool):
        assert 'base = Platform.data_dir() / "users" / username / "cloud_sync" / account_id' in src, (
            "the window's sync or the agent's cloud tool moved its folder; check the upload line "
            "and the VAF Sync limitation in docs/integrations/CONNECTIONS.md against the worker")


def test_the_icloud_text_names_the_one_folder_vaf_uses():
    """The iCloud provider is rooted at `ICLOUD_BASE / SYNC_FOLDER_NAME`, so the window does not
    claim the whole iCloud Drive. MUTATION: write "your local iCloud Drive folder" back - red."""
    icloud = (ROOT / "vaf" / "cloud" / "icloud.py").read_text(encoding="utf-8")
    assert "self._sync_root = ICLOUD_BASE / SYNC_FOLDER_NAME" in icloud
    assert "only a “VAF Sync” folder" in _keys("en")["icloudBody"]
    assert "nur einen Ordner „VAF Sync“" in _keys("de")["icloudBody"]


def test_the_admin_text_names_the_vendor_not_a_client_id():
    """Dropbox calls its credentials App Key and App Secret, so the sentence names the vendor's
    app credentials and the vendor comes from the provider's own row. MUTATION: write "Client ID"
    into en `notConfiguredAdmin` - red."""
    src = _src()
    assert "t('notConfiguredAdmin', { provider: providerOpt.name, vendor: oauthApp.vendor })" in src
    assert "dropbox: { vendor: 'Dropbox'," in src
    for locale in ("en", "de"):
        assert not re.search(r"(?i)client[ -]id", _keys(locale)["notConfiguredAdmin"]), locale
    assert "{vendor}" in _keys("en")["notConfiguredAdmin"]


# ── refusals ────────────────────────────────────────────────────────────────────────

def test_no_browser_exception_reaches_the_banner():
    """A non-JSON refusal (a proxy's HTML page) used to throw the browser's English
    `SyntaxError` into the banner, and a network failure its "Failed to fetch". Every body is
    read with `.catch(() => null)`, every refusal goes through `refusalText` (the server's
    `detail` sentence, else the translated fallback), and no exception message is shown.
    MUTATIONS: put back `throw new Error(err.detail || 'Failed to connect')`, or drop one
    `.catch(() => null)` - red."""
    src = strip_js_comments(_src())
    reads = re.findall(r"\.json\(\)(\.catch\(\(\) => null\))?", src)
    assert len(reads) == 8 and all(reads), reads
    assert src.count("refusalText(res.ok, await res.json().catch(() => null), t(") == 3
    assert not re.search(r"\be\??\.message\b|err\.detail|\.detail \|\|", src)
    assert "setError(t('startFailed'))" in src


def test_a_failed_sync_is_shown_and_the_line_follows_what_the_server_saved():
    """The sync route answers 200 with `ok: false` in two shapes (vaf/api/cloud_routes.py). With
    its own `error` the run threw before `last_synced_at` was saved (files it handled before the
    failure may already be uploaded): the window shows that sentence (else the translated
    fallback) as a refusal and does not reload, so the line keeps the last good time. Without `error` some files failed after the run's time was saved: the
    window says so (`syncPartial`) and reloads the accounts, so the line shows that time.
    MUTATIONS: treat `res.ok` alone as success again, or skip the reload of a partial sync - red."""
    routes = (ROOT / "vaf" / "api" / "cloud_routes.py").read_text(encoding="utf-8")
    threw = routes.index('"error": describe_error(exc),')
    saved = routes.index('acc["last_synced_at"] = time.time()')
    partial = routes.index('"ok": result.errors == 0,')
    assert threw < saved < partial, "the route no longer saves the time between the two shapes"
    assert '"error"' not in routes[saved:partial + 400]
    src = strip_js_comments(_src())
    handler = src[src.index("const handleTriggerSync"):src.index("const handleSaveAdminOAuth")]
    assert "const failed = res.ok && body?.ok === false;" in handler
    assert ("if (failed && !body?.error) {\n                setError(t('syncPartial'));\n"
            "                await fetchAccounts();\n                return;\n            }") in handler
    assert ("refusalText(res.ok && !failed, failed ? { detail: body?.error } : body, t('syncFailed'))"
            in handler)
    assert "if (refusal) setError(refusal);\n            else await fetchAccounts();" in handler


def test_a_new_sync_or_disconnect_clears_the_old_banner():
    """A banner from an earlier failure stayed beside the next run's "Last sync: now". Both
    account actions clear it as they start. MUTATION: drop either `setError('')` - red."""
    src = strip_js_comments(_src())
    for start, end in (("const handleTriggerSync", "const handleSaveAdminOAuth"),
                       ("const handleRemoveAccount", "const handleTriggerSync")):
        handler = src[src.index(start):src.index(end)]
        head = handler[:handler.index("try {")]
        assert "setError('');" in head, start


# ── names ───────────────────────────────────────────────────────────────────────────

def _opening_tags(src, needle):
    """Every `<button ...>` opening tag holding `needle`; the `>` of an arrow (`=>`) is no end."""
    return [tag for tag in re.findall(r"<button\b(?:[^>]|(?<==)>)*>", src) if needle in tag]


def test_the_icon_buttons_have_a_name_in_the_interface_language():
    """MUTATION: drop `aria-label={t('disconnect')}` - red."""
    src = _src()
    close = _opening_tags(src, "onClick={onClose}")
    assert len(close) == 1 and "aria-label={tCommon('close')}" in close[0]
    for handler, key in (("handleTriggerSync", "syncNow"), ("handleRemoveAccount", "disconnect")):
        tags = _opening_tags(src, f"onClick={{() => {handler}(a.account_id)}}")
        assert len(tags) == 1, handler
        assert f"aria-label={{t('{key}')}}" in tags[0] and f"title={{t('{key}')}}" in tags[0], tags[0]


# ── the time of the last sync ───────────────────────────────────────────────────────

def test_the_last_sync_line_reads_the_shared_phrase():
    src = _src()
    assert "t('lastSync', { when: agoPhrase(a.last_synced_at, Date.now(), locale) })" in src
    assert ": t('neverSynced')" in src
    # 4.83:1 on white, 4.72:1 on the dark card (#8a8a8a on #202020); gray-400 was 2.54 and 3.06.
    line = src[src.index("t('lastSync'") - 200:src.index("t('lastSync'")]
    assert '<p className="text-xs text-gray-500">' in line
    assert "formatAgo" not in src and "m ago" not in src and "h ago" not in src


_AGO_SCRIPT = (
    "const ts = require(process.argv[1]);"
    "const fs = require('fs');"
    "const js = ts.transpileModule(fs.readFileSync(process.argv[2], 'utf8'), {compilerOptions:"
    " {module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2019}}).outputText;"
    "const m = {exports: {}}; new Function('module', 'exports', js)(m, m.exports);"
    "const now = 1800000000000;"
    "const cases = JSON.parse(process.argv[3]);"
    "process.stdout.write(JSON.stringify(cases.map(([s, l]) => [m.exports.agoPhrase(now / 1000 - s, now, l),"
    " new Date((now / 1000 - s) * 1000).toLocaleDateString(l)])));"
)


def _ago(cases):
    """The web's REAL agoPhrase, transpiled with the app's TypeScript and run in node, so the
    locale data is ICU's, the one a browser has."""
    _needs_node()
    out = subprocess.run(["node", "-e", _AGO_SCRIPT, str(_TS), str(RETRY_AFTER), json.dumps(cases)],
                         capture_output=True, text=True, check=True, encoding="utf-8", timeout=60).stdout
    return [phrase for phrase, _ in json.loads(out)], [date for _, date in json.loads(out)]


def test_the_last_sync_reads_in_the_interface_language():
    """Now below a minute, then minutes, then hours, then the date in the interface locale;
    Japanese sets the number against its counter. MUTATIONS: `elapsed <= 60` - red at 60; drop
    the close-up from agoPhrase - red for ja; `elapsed <= 3600` - red at 3600; the hours rounded
    up - red at 7199."""
    cases = [[0, "en"], [59, "de"], [60, "en"], [300, "ja"], [300, "ko"], [10800, "de"],
             [86400, "en"], [-30, "en"], [3599, "zh"], [7200, "tr"],
             [3600, "en"], [7199, "en"], [86399, "en"], [7199, "ja"]]
    phrases, dates = _ago(cases)
    assert phrases[:6] == ["now", "jetzt", "1 minute ago", "5分前", "5분 전", "vor 3 Stunden"]
    assert phrases[6] == dates[6]
    assert phrases[7] == "now"
    assert phrases[8] == "59分钟前" and phrases[9] == "2 saat önce"
    assert phrases[10:] == ["1 hour ago", "1 hour ago", "23 hours ago", "1時間前"]


# ── ICU: every value formats with what the window passes ────────────────────────────

_ARGS = {
    "signInHeading": {"provider": "Dropbox"}, "notConfiguredAdmin": {"provider": "Dropbox", "vendor": "Dropbox"},
    "credentialsLink": {"vendor": "Dropbox"}, "askAdmin": {"provider": "Dropbox"},
    "lastSync": {"when": "5 minutes ago"}, "uploadDesc": {"button": "Sync now"},
}
_RICH = {"nextcloudIntro", "icloudBody"}

_ICU_SCRIPT = r"""
const path = require('path'), fs = require('fs');
const W = process.argv[1];
const req = require('module').createRequire(path.join(W, 'package.json'));
const intl = req('use-intl');
const [locales, args, rich] = JSON.parse(fs.readFileSync(0, 'utf8'));
const out = {};
for (const locale of locales) {
  const messages = JSON.parse(fs.readFileSync(path.join(W, 'messages', locale + '.json'), 'utf8'));
  const errors = [];
  const t = intl.createTranslator({locale, messages, namespace: 'settings.cloudWizard',
    onError: (e) => errors.push(String(e.message || e))});
  const shown = {};
  for (const key of Object.keys(messages.settings.cloudWizard)) {
    shown[key] = rich.includes(key)
      ? t.markup(key, {strong: (chunks) => '[' + chunks + ']'})
      : t(key, args[key] || {});
  }
  out[locale] = {shown, errors};
}
process.stdout.write(JSON.stringify(out));
"""


def test_every_value_formats_in_every_language():
    """use-intl's own createTranslator (the one next-intl's hooks wrap) formats every value of
    the namespace with the values the window passes: no error, no raw placeholder, the
    `<strong>` part where the window wraps one. MUTATION: write `'{provider}'` (an ICU quote)
    into ja `signInHeading` - red."""
    _needs_node()
    res = subprocess.run(["node", "-e", _ICU_SCRIPT, str(WEB)],
                         input=json.dumps([list(LOCALES), _ARGS, sorted(_RICH)]),
                         capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert res.returncode == 0, res.stderr
    out = json.loads(res.stdout)
    for locale in LOCALES:
        assert not out[locale]["errors"], (locale, out[locale]["errors"])
        for key, text in out[locale]["shown"].items():
            assert "{" not in text and "<" not in text and "settings.cloudWizard" not in text, (locale, key, text)
        for key, values in _ARGS.items():
            for value in values.values():
                assert value in out[locale]["shown"][key], (locale, key)
        for key in _RICH:
            assert re.search(r"\[[^\]]+\]", out[locale]["shown"][key]), (locale, key)


# ── the intro as the reader sees it ─────────────────────────────────────────────────

_RENDER_SCRIPT = r"""
const path = require('path'), fs = require('fs');
const W = process.argv[1];
const req = require('module').createRequire(path.join(W, 'package.json'));
const ts = req('typescript'), React = req('react'), intl = req('use-intl');
const { renderToStaticMarkup } = req('react-dom/server');
const locale = process.argv[2];
const messages = JSON.parse(fs.readFileSync(path.join(W, 'messages', locale + '.json'), 'utf8'));
function load(rel, stubs) {
  const src = fs.readFileSync(path.join(W, rel), 'utf8');
  const js = ts.transpileModule(src, {compilerOptions: {module: ts.ModuleKind.CommonJS,
    jsx: ts.JsxEmit.React, target: ts.ScriptTarget.ES2019, esModuleInterop: true}}).outputText;
  const m = {exports: {}};
  new Function('require', 'module', 'exports', js)((id) => (id in stubs ? stubs[id] : req(id)), m, m.exports);
  return m.exports;
}
const stubs = {
  'next-intl': {
    useTranslations: (ns) => intl.createTranslator({locale, messages, namespace: ns}),
    useLocale: () => locale,
  },
  'lucide-react': new Proxy({}, {get: (_, name) => (name === '__esModule' ? undefined : () => null)}),
  '@/lib/utils': {cn: (...a) => a.filter(Boolean).join(' ')},
  '@/hooks/useDialogFocus': {useDialogFocus: () => {}},
  '@/lib/oauth_defaults': {displayOAuthValue: (v) => v || '', BUILTIN_GOOGLE_CLIENT_ID: ''},
  '@/lib/authTab': {reserveAuthTab: () => ({open() {}, cancel() {}})},
  '@/components/connections/SetupWizardShell': {SetupStepper: () => null},
  '@/lib/apiRefusal': {refusalText: () => null},
};
stubs['@/lib/retryAfter'] = load('lib/retryAfter.ts', {});
const mod = load('components/connections/CloudSetupWizard.tsx', stubs);
process.stdout.write(renderToStaticMarkup(React.createElement(mod.default, {isOpen: true, onClose() {}})));
"""


@pytest.mark.parametrize("locale", LOCALES)
def test_the_intro_renders_in_the_interface_language(locale):
    """The window's first state, rendered by React from the real component with the real
    catalogue: every visible word is the locale's, and outside English none of the English
    values is left. MUTATION: write `Secure` back as JSX text - red outside en."""
    _needs_node()
    res = subprocess.run(["node", "-e", _RENDER_SCRIPT, str(WEB), locale],
                         capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert res.returncode == 0, res.stderr
    html = res.stdout
    text = " ".join(re.sub(r"<[^>]+>", " ", html).split())
    keys, common = _keys(locale), _catalogue(locale)["common"]
    for key in ("stepIntroTitle", "stepIntroSubtitle", "introHeading", "introBody", "secureTitle",
                "secureDesc", "uploadTitle", "uploadDesc"):
        shown = keys[key].replace("{button}", keys["syncNow"])
        assert shown.replace("&", "&amp;") in html or shown in text, (locale, key)
    assert common["back"] in text and common["next"] in text
    assert f'aria-label="{common["close"]}"' in html
    if locale != "en":
        words = set(re.findall(r"[A-Za-z]{4,}", text)) - {"Sync", "Cloud"}
        english = {w for w in re.findall(r"[A-Za-z]{4,}", " ".join(_keys("en").values()))}
        english |= {"Back", "Next", "Close", "Secure", "Finish"}
        assert not (words & english), (locale, sorted(words & english))
