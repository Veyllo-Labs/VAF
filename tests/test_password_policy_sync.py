# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The password minimum has copies outside Python; they follow it.

The number lived in five places (the rule, the terminal's own length check, the wizard three
times, the Account tab) and in two catalogue sentences of seven languages with a literal 8.
Now the pages read one constant (web/lib/passwordPolicy.ts), the sentences take `{n}`, and
this test fails when the constant and `MIN_PASSWORD_LEN` differ.
"""
import json
import re
from pathlib import Path

import pytest

from vaf.auth.user_admin import MIN_PASSWORD_LEN

ROOT = Path(__file__).resolve().parents[1]
POLICY = ROOT / "web" / "lib" / "passwordPolicy.ts"
PAGES = (ROOT / "web" / "app" / "login" / "page.tsx",
         ROOT / "web" / "components" / "settings" / "AccountSection.tsx",
         ROOT / "web" / "components" / "SettingsModal.tsx")


def test_the_page_constant_is_the_rule():
    """MUTATION: set the TS constant to 8 - red."""
    found = re.findall(r"export const MIN_PASSWORD_LEN = (\d+);", POLICY.read_text(encoding="utf-8"))
    assert found == [str(MIN_PASSWORD_LEN)]


@pytest.mark.parametrize("page", PAGES, ids=lambda p: p.name)
def test_the_pages_read_the_constant(page):
    """MUTATION: hardcode 12 in AccountSection - red."""
    src = page.read_text(encoding="utf-8")
    assert "import { MIN_PASSWORD_LEN } from '@/lib/passwordPolicy';" in src
    assert not re.search(r"const MIN_PASSWORD_LEN\s*=", src)
    # The password fields' own checks: `password.length < N`, `next.length < N` and the
    # password input's minLength. The username (2) and the code (6) are other rules.
    literal = re.compile(r"(?:password|next)\.length\s*<\s*\d+|minLength=\{(?!2\})\d+\}")
    assert not literal.search(src), "a literal password minimum is back"


@pytest.mark.parametrize("locale", sorted(p.stem for p in (ROOT / "web" / "messages").glob("*.json")))
def test_the_sentences_take_the_number(locale):
    catalogue = json.loads((ROOT / "web" / "messages" / f"{locale}.json").read_bytes())
    for key in ("passwordSubtitle", "errPwShort"):
        value = catalogue["onboarding"][key]
        assert "{n}" in value and not re.search(r"\d", value), (key, value)
    assert "{n}" in catalogue["account"]["tooShort"]
    assert catalogue["onboarding"]["errCommonPassword"] and catalogue["account"]["errCommonPassword"]


def test_the_admin_door_words_the_rule():
    """The user editor's new account says a refused password in the admin's language, its reset a
    refused reset, and the form names the rule under its password field. MUTATION: show the server's
    sentence for the create refusal again - red."""
    src = (ROOT / "web" / "components" / "SettingsModal.tsx").read_text(encoding="utf-8")
    refusal = src[src.index("const passwordRefusal"):].split("};", 1)[0]
    assert "'password_too_short') return t('account.tooShort', { n: MIN_PASSWORD_LEN })" in refusal
    assert "'password_common') return t('account.errCommonPassword')" in refusal
    assert "alert(passwordRefusal(err) || storeRefusal(err) || codedText(tNames, err," in src
    # A reset makes its own password, so only what stands against the account can refuse it.
    reset = (ROOT / "web" / "components" / "settings" / "ResetAccountDialog.tsx").read_text(encoding="utf-8")
    assert "setError(codedText(tNames, body, failed))" in reset
    assert "{tModals('addUser.passwordRule', { n: MIN_PASSWORD_LEN })}" in src
    for locale in sorted(p.stem for p in (ROOT / "web" / "messages").glob("*.json")):
        rule = json.loads((ROOT / "web" / "messages" / f"{locale}.json").read_bytes())["modals"]["addUser"]["passwordRule"]
        assert "{n}" in rule and not re.search(r"\d", rule), (locale, rule)


def test_the_page_says_which_stored_file_cannot_be_read():
    """Creating and deleting an account can wait for a file that cannot be read; the page names
    it, the way back and what is lost, in every language. MUTATION: drop one `storeRefusal` from
    an alert, or one language's sentence - red."""
    src = (ROOT / "web" / "components" / "SettingsModal.tsx").read_text(encoding="utf-8")
    refusal = src[src.index("const storeRefusal"):].split("return '';", 1)[0]
    assert "'passwords_unreadable') return tModals('addUser.errPasswordsUnreadable', values)" in refusal
    assert "'ended_accounts_unreadable') return tModals('addUser.errRecordUnreadable', values)" in refusal
    assert "|| storeRefusal(err) || codedText(tNames, err, tNames('createFailed')))" in src
    # Deleting says it in its own dialog (tests/test_account_end_web.py).
    leftovers = (ROOT / "web" / "components" / "settings" / "AccountLeftovers.tsx").read_text(encoding="utf-8")
    assert "'passwords_unreadable') return tModals('addUser.errPasswordsUnreadable', { file })" in leftovers
    assert "'ended_accounts_unreadable') return tModals('addUser.errRecordUnreadable', { file })" in leftovers
    server = (ROOT / "vaf" / "auth" / "user_admin.py").read_text(encoding="utf-8")
    assert '"passwords_unreadable"' in server and '"ended_accounts_unreadable"' in server
    assert "tModals('addUser.errKeyringSilent', { entry:" in leftovers and '"keyring_silent"' in server
    said = {}
    for locale in sorted(p.stem for p in (ROOT / "web" / "messages").glob("*.json")):
        texts = json.loads((ROOT / "web" / "messages" / f"{locale}.json").read_bytes())["modals"]["addUser"]
        for key in ("errPasswordsUnreadable", "errRecordUnreadable"):
            assert "{file}" in texts[key], (locale, key)
            said.setdefault(key, set()).add(texts[key])
        assert "{entry}" in texts["errKeyringSilent"] and "config.json" in texts["errKeyringSilent"], locale
        said.setdefault("errKeyringSilent", set()).add(texts["errKeyringSilent"])
    assert all(len(texts) == 7 for texts in said.values()), "a language repeats another's text"


def test_the_wizard_names_both_halves_of_the_rule():
    """The setup wizard's password step says the length and that a common password is refused,
    before the person reaches the step where bootstrap would refuse it. MUTATION: drop the
    second half in en - red."""
    en = json.loads((ROOT / "web" / "messages" / "en.json").read_bytes())["onboarding"]["passwordSubtitle"]
    de = json.loads((ROOT / "web" / "messages" / "de.json").read_bytes())["onboarding"]["passwordSubtitle"]
    assert "not a common one" in en and "keines der häufigsten" in de
