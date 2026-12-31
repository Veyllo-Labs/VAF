# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The WhatsApp setup, Re-link and Disconnect read what the server answers, in the person's
language, and offer what helps for that answer.

THE DEFECT, measured on the code before this change: the setup window called the reset and the
start and read neither answer; every error offered "Reset and get a new QR code", also after a
link that had worked, where a reset removes the fresh login; Re-link opened the setup and
Disconnect cleared the card after a refused reset; every refusal was shown in English.

THE RULE: `codedText` (web/lib/apiRefusal.ts) words an answer by its `code`, and
`setupProblem` (web/lib/whatsappSetup.ts) says which buttons it gets. Both run in node here
(skipped without node or web/node_modules/typescript) with the real catalogues; the components
are pinned by source slices.
"""
import json
import re

import pytest

from vaf.api import whatsapp_answers as answers

from test_whatsapp_switch_web import DASHBOARD, PANEL, WEB, _between, _run_js, _run_ts, _src

WIZARD = WEB / "components" / "connections" / "WhatsAppSetupWizard.tsx"


def _words(language):
    return json.loads((WEB / "messages" / f"{language}.json").read_text(encoding="utf-8"))["settings"]["whatsappAnswers"]


def _shown(language, body, fallback="FALLBACK", call="codedText(t, body, fallback)"):
    """What `call` answers over the real catalogue. The translator behaves as next-intl's does:
    `raw` of a missing key answers the key itself. A sentence of a missing key throws here."""
    return _run_js("apiRefusal.ts", (
        f"const words = {json.dumps(_words(language))}; const body = {json.dumps(body)};"
        f"const fallback = {json.dumps(fallback)};"
        "const own = k => Object.prototype.hasOwnProperty.call(words, k);"
        "const t = (k, v = {}) => { if (!own(k)) throw new Error('no key ' + k);"
        "  return words[k].replace(/\\{(\\w+)\\}/g, (_, n) => { if (!(n in v)) throw new Error('no value ' + n); return String(v[n]); }); };"
        "t.has = k => k.split('.').reduce((o, p) => o && o[p], words) !== undefined; t.raw = k => own(k) || k in {} ? words[k] : 'settings.whatsappAnswers.' + k;"
        f"return lib.{call};"))


# -- the words --------------------------------------------------------------------------------------

def test_a_code_is_shown_in_the_persons_language():
    """MUTATION: show the server's sentence whatever the code says - red."""
    body = {"detail": answers.ANSWERS["flow_busy"], "code": "flow_busy", "params": {}}
    assert _shown("de", body) == _words("de")["flow_busy"] != body["detail"]
    got = _shown("de", {"status": "error", "error": "x", "code": "node_too_old", "params": {"needed": 20, "version": "v18"}})
    assert "20" in got and "v18" in got and "{" not in got


@pytest.mark.parametrize("body, shown", [
    ({"detail": "Server text", "code": "of_a_newer_server"}, "Server text"),
    ({"detail": "Server text"}, "Server text"),
    ({"error": "Poll text", "code": None}, "Poll text"),
    ({"message": "Waiting text"}, "Waiting text"),
    ({"detail": "Server text", "code": "connectionsPanel.disconnect"}, "Server text"),
    ({"detail": "Server text", "code": "constructor"}, "Server text"),
    ({"detail": "Server text", "code": ["flow_busy"]}, "Server text"),
    # A value the sentence needs is missing, or is none.
    ({"detail": "Server text", "code": "unknown_account", "params": {}}, "Server text"),
    ({"detail": "Server text", "code": "unknown_account", "params": {"name": ["a"]}}, "Server text"),
    ({"detail": "Server text", "code": "unknown_account"}, "Server text"),
    # A 422 of FastAPI, an empty text, no JSON at all.
    ({"detail": [{"msg": "Input should be a valid boolean"}]}, "FALLBACK"),
    ({"detail": "  "}, "FALLBACK"),
    (None, "FALLBACK"),
    ("Internal Server Error", "FALLBACK"),
])
def test_an_answer_without_a_known_code_shows_the_servers_sentence_or_the_fallback(body, shown):
    """Never a key, never an exception. MUTATION: drop the `t.has` check; drop the check for a
    missing value - red."""
    assert _shown("de", body) == shown


@pytest.mark.parametrize("language", ["en", "de", "th", "tr"])
def test_every_account_left_out_gets_a_line_in_the_persons_language(language):
    """MUTATION: one sentence for all accounts; the English `detail` as the reason - red."""
    refused = {"alice": answers.answer("login_copy_failed", reason="disk full"), "bob": answers.answer("previous_not_ended")}
    words = _words(language)
    lines = [words["accounts_not_started"].replace("{name}", "alice")
             .replace("{reason}", words["login_copy_failed"].replace("{reason}", "disk full")),
             words["accounts_not_started"].replace("{name}", "bob").replace("{reason}", words["previous_not_ended"])]
    known = answers.accounts_not_started(refused)
    assert _shown(language, {"detail": known, **answers.coded(known)}) == "\n".join(lines)
    accounts = answers.account_lines(refused)
    assert _shown(language, accounts, call="accountLines(t, body, fallback)") == lines
    for odd in (None, {}, "x", [None, 7, {"code": "stop_failed"}]):
        assert _shown(language, odd, call="accountLines(t, body, fallback)") == []


# -- the buttons ------------------------------------------------------------------------------------

def _problem(code, stage="flow", known=True):
    return _run_ts("whatsappSetup.ts", [["setupProblem", [code, stage, known]]])[0]


def test_the_setup_offers_what_helps_for_each_answer():
    """After `link_process_survived` the phone IS linked: a reset would remove that login.
    MUTATION: give it the reset; give every answer the reset - red."""
    rows = {code: _problem(code) for code in answers.ANSWERS}
    linked = rows["link_process_survived"]
    assert linked == {"linked": True, "retry": None, "reset": False, "loggedOutHint": False, "log": False}
    assert [c for c, p in rows.items() if p["linked"]] == ["link_process_survived"]
    assert {c for c, p in rows.items() if not p["retry"] and not p["reset"]} == {
        "link_process_survived", "account_ended", "login_name_unusable", "sign_in_again"}
    # The login is gone already: a new QR code is the only way on.
    assert {c for c, p in rows.items() if p["reset"] and not p["retry"]} == {"logged_out", "login_rejected"}
    # The login may still be good (a dropped connection, a crash): "Try again" and the reset.
    assert {c for c, p in rows.items() if p["reset"] and p["retry"] == "start"} == {
        "connection_closed", "bridge_error", "link_process_ended", "internal_error", "failed"}
    assert rows["node_too_old"]["retry"] == rows["packages_failed"]["retry"] == rows["login_in_use"]["retry"] == "start"
    assert [c for c, p in rows.items() if p["loggedOutHint"]] == ["logged_out"]
    assert {c for c, p in rows.items() if not p["log"]} == {
        "link_process_survived", "account_ended", "login_in_use", "flow_busy", "sign_in_again"}


def test_a_refused_sign_in_offers_no_reset():
    """What refuses in front of the routes gives no code: the sign-in's 401, and the 403 of the
    origin check or of the admitted networks, for which signing in again is no cure. MUTATION: hand
    the answer on without a code (the reset is offered), or read a 403 as the sign-in's - red."""
    cases = [(401, {"detail": "Authentication required"}), (403, None), (403, {"detail": "Request from another web origin refused"}),
             (400, {"code": "sign_in_again"}),
             (403, {"code": "no_access"}), (500, {"detail": "x"}), (409, {"code": "flow_busy"})]
    codes = _run_ts("whatsappSetup.ts", [["refusalCode", [status, body]] for status, body in cases])
    assert codes == ["sign_in_again", "not_admitted", "not_admitted", "sign_in_again", "no_access", None, "flow_busy"]
    for stage in ("reset", "start", "flow"):
        got = _problem("sign_in_again", stage)
        assert (got["retry"], got["reset"], got["log"]) == (None, False, False), stage
        assert _problem("not_admitted", stage, known=False) == got, stage


def test_a_refused_reset_is_tried_again_from_the_reset():
    """MUTATION: "Try again" after a refused reset starts on the login that is still there - red."""
    for code in ("flow_busy", "stop_failed", "previous_not_ended", "login_not_removed"):
        assert (_problem(code, "reset")["retry"], _problem(code, "reset")["reset"]) == ("reset", False), code
        assert _problem(code, "start")["retry"] == "start", code
    assert _problem("login_name_unusable", "reset")["retry"] is None
    for code in ("of_a_newer_server", None, 7):
        got = _problem(code, "flow", known=False)
        assert (got["retry"], got["reset"], got["linked"]) == ("start", True, False), code
    # The network failed: known, though the server gave no code.
    assert _problem(None, "start", known=True)["reset"] is False


def test_a_switch_that_is_off_is_no_error_after_the_first_link():
    """MUTATION: show `not_startable` - red."""
    codes = [*answers.ANSWERS, None, "of_a_newer_server"]
    quiet = _run_ts("whatsappSetup.ts", [["startRefusalIsExpected", [c]] for c in codes])
    assert {c for c, expected in zip(codes, quiet) if expected} == {"not_startable", "nobody_to_run"}


# -- the components ---------------------------------------------------------------------------------

def test_the_setup_reads_the_reset_before_it_starts():
    """MUTATION: ignore the reset's answer; poll before the start answered; drop the check for an
    older run; call `/start` without reading it - red."""
    src = _src(WIZARD)
    flow = _between(src, "const startQrFlow", "useEffect(")
    assert "const run = runs.current.begin();" in flow
    order = [flow.index(x) for x in ("setPolling(false);", "if (resetFirst && !(await went('reset'))) return;",
                                     "if (!(await went('start'))) return;", "setPolling(true);")]
    assert order == sorted(order)
    call = _between(flow, "const went = async", "if (resetFirst")
    assert "if (res.ok) return true;" in call and call.count("isLatest(run)") == 2
    assert "showProblem(codedText(ta, { ...body, code }, " in call and "code, stage, knowsCode(ta, code))" in call and "refusalCode(res.status, body)" in call
    poll = _between(src, "if (!isOpen || step !== 'qr' || !polling) return;", "}, [")
    assert "setInterval(pollQr" in poll
    read = _between(src, "const pollQr = ", "const startQrFlow")
    assert read.index("if (!runs.current.isLatest(run)) return;") < read.index("data.status === 'connected'")
    assert "return () => { cancelled = true; gate.begin(); };" in src, "a closed window drops late answers"
    started = _between(src, "const startLinked = ", "const pollQr")
    assert "else if (!startRefusalIsExpected(body?.code)) text = codedText(" in started
    assert "accountLines(ta, body?.refused_accounts," in started


def test_a_late_answer_changes_nothing_on_the_setups_screen():
    """Each of these guards keeps an answer of an earlier run off the screen. MUTATION: drop any
    one of them - red."""
    src = _src(WIZARD)
    problem = _between(src, "const showProblem = ", "}, []);")
    assert "runs.current.begin();" in problem.split("setError(text)", 1)[0], "an error ends the polls under way"
    started = _between(src, "const startLinked = ", "}, [t, ta]);")
    assert "if (runs.current.isLatest(run)) setStartError(text);" in started and started.count("setStartError(") == 1
    read = _between(src, "const pollQr = ", "const startQrFlow")
    assert "if (runs.current.isLatest(run)) setError(t('backendUnreachable'));" in read.split("} catch {", 1)[1]
    connected = _between(read, "if (data.status === 'connected') {", "return;")
    assert "const linked = runs.current.begin();" in connected and "startLinked(linked);" in connected
    fresh = _between(src, "const startQrFlow", "const went = async")
    for reset in ("setError('');", "setStartError('');", "setProblem(null);", "setQrPng(null);", "setLinkedPhone(null);"):
        assert reset in fresh, reset


def test_a_refused_poll_is_shown_by_its_code():
    """MUTATION: keep polling on a refusal the page has words for, or on a 403 without a code - red."""
    read = _between(_src(WIZARD), "if (!res.ok) {", "if (data.status === 'connected')")
    known = _between(read, "if (knowsCode(ta, code) || res.status === 403) {", "}\n                setError(")
    assert "const code = refusalCode(res.status, data);" in read
    assert "showProblem(codedText(ta, { ...data, code }, " in known and known.rstrip().endswith("return;")


def test_an_error_inside_the_poll_answer_ends_the_polling_with_its_code():
    """A sign-in without an account arrives this way, and leaves only "Close". MUTATION: hand the
    answer on without its `code`; keep polling after it - red."""
    failed = _between(_src(WIZARD), "if (data.status === 'error' && data.error) {", "\n            }\n")
    assert "showProblem(codedText(ta, data, " in failed and "data.code, 'flow', knowsCode(ta, data.code));" in failed
    assert failed.rstrip().endswith("return;")
    for stage in ("reset", "start", "flow"):
        got = _problem("sign_in_again", stage)
        assert (got["retry"], got["reset"]) == (None, False), stage


def test_the_setups_error_screen_follows_the_table():
    """MUTATION: a reset button outside `problem.reset`; close without reading the link again
    after a link that worked - red."""
    src = _src(WIZARD)
    screen = src[src.index("{step === 'error' && problem && ("):]
    assert src.count("t('resetNewQr')") == 1
    # Next to "Try again" the button says that it removes the login.
    assert "{problem.retry ? t('removeLoginNewQr') : t('resetNewQr')}" in screen
    assert re.search(r"\{problem\.reset && \(\s*<button[^>]*onClick=\{\(\) => startQrFlow\(true\)\}", screen)
    assert re.search(r"\{problem\.retry && \(\s*<button[^>]*onClick=\{\(\) => startQrFlow\(problem\.retry === 'reset'\)\}", screen)
    assert "{problem.loggedOutHint && " in screen and "{problem.log && (" in screen
    assert "onClick={close}" in screen and "tc('close')" in screen
    assert "const close = step === 'error' && problem?.linked ? onComplete : onClose;" in src
    assert 'role="alert"' in src and "aria-label={tc('close')}" in src
    assert "whatsapp_qr_<date>.log" in src and "whatsapp_qr.log" not in src


def test_the_linked_step_names_the_number():
    """`{phone}` is a value, not a tag: a function given for it draws nothing ("WhatsApp linked.
    is now your agent's number."). MUTATION: `t.rich(..., { phone: () => ... })` - red."""
    assert "t('linkedWithNumber', { phone: linkedPhone })" in _src(WIZARD)
    for path in (WEB / "messages").glob("*.json"):
        text = json.loads(path.read_text(encoding="utf-8"))["settings"]["whatsappWizard"]["linkedWithNumber"]
        assert "{phone}" in text and "<phone>" not in text, path.name


def test_relink_opens_the_setup_only_after_the_reset():
    """MUTATION: open the setup before the answer is read - red."""
    handler = _between(_src(DASHBOARD), "const handleRelink", "const handleOwnerAdd")
    gate = handler.index("if (refused !== null) {")
    assert "if (!res.ok) refused = codedText(ta, " in handler[:gate]
    stays = _between(handler, "if (refused !== null) {", "}")
    assert "setRestartError(refused);" in stays and "fetchDashboard();" in stays and stays.rstrip().endswith("return;")
    assert "onClose()" not in handler[:gate] and "onOpenSetupWizard" not in handler[:gate]
    assert gate < handler.index("onClose();") < handler.index("onOpenSetupWizard?.();")
    # The buttons come back whatever the answer was; a window closed meanwhile opens no setup.
    assert "setRelinking(false);" in handler.split("} finally {", 1)[1].split("}", 1)[0]
    late = handler.index("if (!openings.current.isLatest(opening)) { fetchDashboard(); return; }")
    assert handler.index("const opening = openings.current.peek();") < handler.index("await fetch(")
    assert gate < late < handler.index("onClose();")
    src = _src(DASHBOARD)
    closing = _between(src, "const openings = useRef(latestGate());", "}, [isOpen]);")
    assert "return () => { gate.begin(); };" in closing
    buttons = re.findall(r"<button[^>]*onClick=\{handleRelink\}[^>]*>", src)
    assert len(buttons) == 2 and all("disabled={restarting || relinking}" in b for b in buttons)


def test_disconnect_clears_the_card_only_after_the_reset():
    """MUTATION: clear the config before the answer is read - red."""
    handler = _between(_src(PANEL), "const handleDisconnect", "if (appId === 'email')")
    handler = handler[handler.index("if (appId === 'whatsapp')"):]
    gate = handler.index("if (refused !== null) {")
    assert "if (!res.ok) refused = codedText(tWhatsApp, " in handler[:gate]
    stays = _between(handler, "if (refused !== null) {", "\n            }\n")
    # The switch takes the stored value: this token outran a toggle whose answer was then dropped.
    # Nothing is shown before the second look at the token: a newer toggle may have come meanwhile.
    late = "if (!whatsappToggles.current.isLatest(token)) return;"
    order = [stays.index(late), stays.index("const { whatsappEnabled } = await checkConnectionStatus();"), stays.rindex(late),
             stays.index("setWhatsappSwitchError(refused);"),
             stays.index("if (whatsappEnabled !== null) showWhatsappSwitch(whatsappEnabled);")]
    assert order == sorted(set(order)) and stays.count(late) == 2 and stays.rstrip().endswith("return;")
    cleared = "onConfigChange('whatsapp_config', null);"
    assert handler.count(cleared) == 1 and gate < handler.index(cleared)


def test_an_answer_that_came_late_undoes_no_newer_setting():
    """Measured in the real settings window: a refused disconnect wrote back the block it started
    with, so "Inbound" switched on meanwhile was off again and a save stored that. MUTATION: write
    the handler's own copy of the block back - red."""
    src = _src(PANEL)
    assert "useEffect(() => { whatsappConfig.current = config.whatsapp_config; }, [config]);" in src
    show = _between(src, "const showWhatsappSwitch", "\n    };\n")
    assert "const now = whatsappConfig.current || {};" in show
    assert "if (now.enabled !== enabled) onConfigChange('whatsapp_config', { ...now, enabled });" in show
    handlers = _between(src, "const handleToggleConnection", "if (appId === 'email')")
    writes = re.findall(r"onConfigChange\('whatsapp_config', [^;]*;", handlers)
    # The click itself, before anything is waited for, and the block's end after a reset.
    assert writes == ["onConfigChange('whatsapp_config', { ...currentConfig, enabled });", "onConfigChange('whatsapp_config', null);"]
    assert handlers.count("showWhatsappSwitch(") == 3


def test_a_refused_stop_stays_readable_while_whatsapp_runs():
    """Measured in the real settings window: every status read that found WhatsApp running removed the
    line, also the one that said why it could not be stopped or disconnected. MUTATION: drop
    `whatsappAskedToRun` from the read, or set it to true in one of the two handlers - red. A new
    link settles the line of a failed disconnect as well. MUTATION: put it under
    `whatsappAskedToRun` too - red."""
    src = _src(PANEL)
    read = _between(src, "const checkConnectionStatus", "setWhatsappSwitchError(null);")
    assert ("if (res.ok && whatsappToggles.current.isLatest(toggleSeen) && ((whatsappAskedToRun.current && status?.running === true)\n"
            "                || (status?.linked === true && whatsappWasLinked.current === false))) {") in read
    toggle = _between(src, "const handleToggleConnection", "const handleDisconnect")
    assert toggle.index("whatsappAskedToRun.current = enabled;") < toggle.index("fetch(api('api/whatsapp/switch')")
    disconnect = _between(src, "const handleDisconnect", "if (appId === 'email')")
    assert disconnect.index("whatsappAskedToRun.current = false;") < disconnect.index("fetch(api('api/whatsapp/qr/reset')")
    assert src.count("whatsappAskedToRun.current =") == 2


def test_no_sentence_claims_that_the_login_is_gone():
    """wa-bridge.js gives `logged_out` and `login_rejected` also when it could not remove the files; the
    reset behind the button removes them or says that it cannot. MUTATION: "it was removed" back - red."""
    script = (WEB.parent / "vaf" / "whatsapp_node" / "wa-bridge.js").read_text(encoding="utf-8")
    for code in ("logged_out", "login_rejected"):
        before = script[:script.index(f'code: "{code}"')]
        assert "} catch (_) {}" in before[before.rindex("fs.unlinkSync"):], code
    claims = {"en": "removed|cleared", "de": "gelöscht|entfernt", "tr": "silindi", "zh": "清除", "ja": "消去", "ko": "지워", "th": "ถูกล้าง"}
    for lang, words in claims.items():
        for code in ("logged_out", "login_rejected"):
            assert not re.search(words, _words(lang)[code]), (lang, code)


def test_no_whatsapp_answer_is_shown_past_its_words():
    """A server's text reaches the page through `codedText` alone; a caught exception's text not
    at all. The refusal of `/api/contacts` (not a WhatsApp route) and an older server's restart
    text are the two readings left. MUTATION: restore one `err?.detail || ...` - red."""
    sources = {path.name: _src(path) for path in (WIZARD, DASHBOARD)}
    panel = _src(PANEL)
    sources[PANEL.name] = "".join(b[b.index("if (appId === 'whatsapp')"):] for b in (
        _between(panel, "const handleToggleConnection", "const handleDisconnect"),
        _between(panel, "const handleDisconnect", "if (appId === 'email')")))
    left = []
    for name, src in sources.items():
        for line in src.splitlines():
            if re.search(r"\.(detail|message)\b|\.error\b(?!\()|String\(e\)|refusalText", line):
                left.append((name, line.strip()))
    allowed = [line for _, line in left if "data.status === 'error' && data.error" in line
               or "String(json.message)" in line]
    others = [row for row in left if row[1] not in allowed]
    assert len(allowed) == 2, left
    src = sources[DASHBOARD.name]
    for name, line in others:
        before = src[max(0, src.index(line) - 900):src.index(line)]
        assert name == DASHBOARD.name and "api/contacts" in before and "api/whatsapp" not in before[before.rindex("api/contacts"):], (name, line)


def test_the_fallbacks_and_buttons_exist_everywhere():
    keys = {"whatsappWizard": ("tryAgain", "resetNewQr", "removeLoginNewQr", "registerFailed", "backendUnreachable"),
            "whatsappDashboard": ("relinkFailed", "relinking", "registerFailed", "removeFailed"),
            "connectionsPanel": ("whatsappDisconnectFailed",)}
    catalogues = sorted((WEB / "messages").glob("*.json"))
    assert len(catalogues) == 7
    for path in catalogues:
        settings = json.loads(path.read_text(encoding="utf-8"))["settings"]
        for section, names in keys.items():
            for name in names:
                assert settings[section][name].strip(), (path.name, section, name)
    for path in catalogues:
        settings = json.loads(path.read_text(encoding="utf-8"))["settings"]
        assert settings["whatsappWizard"]["removeLoginNewQr"] != settings["whatsappWizard"]["resetNewQr"], path.name
    # "Send it again" is the one wrong advice for a message that may have arrived.
    assert "bevor" in _words("de")["send_unconfirmed"] and "Handy" not in json.dumps(_words("de"), ensure_ascii=False)
