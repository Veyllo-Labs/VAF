# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The page's half of the deleted chats: its reading of the setting is the server's, and what its
dialogs say leads to the place that exists."""
import json
from pathlib import Path

import pytest

from test_live_view_web import _run
from vaf.core import deleted_chats

ROOT = Path(__file__).resolve().parents[1]
MESSAGES = sorted((ROOT / "web" / "messages").glob("*.json"))
VALUES = [30, 0, 1, 365, 366, 99999, "7", " 7 ", 30.0, -1, 0.5, True, False, None, "", "soon", "-3", "1.0", [], {}]


def test_the_page_reads_the_setting_like_the_server():
    """What it shows and when it asks. MUTATION: let it read a negative value as 0, or ask for a
    longer time as well."""
    pairs = "[[30,7],[7,30],[30,30],[30,0],[0,30],['x',365],[30,'x'],[undefined,7]]"
    said = _run(ROOT / "web" / "lib" / "deletedChats.ts",
                f"{{read: {json.dumps(VALUES)}.map(v => m.readKeepDays(v)),"
                f" shorter: {pairs}.map(([a, b]) => m.isShorter(a, b))}}")
    server = [deleted_chats._days_in_settings({deleted_chats.SETTING: value}) for value in VALUES]
    assert said["read"] == server
    assert said["shorter"] == [True, False, False, True, False, True, False, True]


@pytest.mark.parametrize("path", MESSAGES, ids=lambda p: p.stem)
def test_the_dialog_names_the_way_to_the_archive(path):
    """In the words of the tab and the button, in every language. MUTATION: rename the tab alone."""
    texts = json.loads(path.read_text(encoding="utf-8"))
    settings, said = texts["settings"], texts["deletedChats"]
    way = " > ".join((settings["title"], settings["tabs"]["persona"], settings["persona"]["archive"]))
    for key in ("bodyArchive", "bodyDays"):
        assert way in said[key], key
    assert f"{way} > {said['view']}" in said["bodyDays"], "up to the view where the chat is"
    assert said["view"] in said["archiveBodyDays"]
    assert "{title}" in said["bodyGone"] and "{until}" in said["row"]


def test_only_a_whole_number_in_range_becomes_the_setting():
    """Half a number is not one: what was typed on the way to 400, or an empty field. MUTATION: take
    the longest valid beginning."""
    typed = ["40", "400", "365", "366", "0", "007", "", "-1", "1.5", "1e2", " 7", "1000"]
    said = _run(ROOT / "web" / "lib" / "deletedChats.ts", f"{json.dumps(typed)}.map(t => m.typedKeepDays(t))")
    assert said == [40, None, 365, None, 0, 7, None, None, None, None, None, None]
    box = (ROOT / "web" / "components" / "settings" / "DeletedChats.tsx").read_text(encoding="utf-8")
    assert "onChange(KEEP_DAYS_KEY, typedKeepDays(e.target.value) ?? saved)" in box


def test_a_question_under_way_ends_with_the_settings():
    """Closed while the number of chats is asked for, the settings save nothing. MUTATION: drop the
    comparison after the answer, or tell the hook nothing of the window."""
    box = (ROOT / "web" / "components" / "settings" / "DeletedChats.tsx").read_text(encoding="utf-8")
    modal = (ROOT / "web" / "components" / "SettingsModal.tsx").read_text(encoding="utf-8")
    ask = box[box.index("const ask = async"):]
    assert ask.index("if (opening.current !== asked) return;") < ask.index("if (count === 0) { go(); return; }")
    assert "useShorterTimeQuestion(archiveBase, isOpen)" in modal


def test_the_page_speaks_only_to_an_open_connection():
    """A socket that is connecting throws, and a chat that is back would be reported as failed.
    MUTATION: send without the question."""
    page = (ROOT / "web" / "app" / "page.tsx").read_text(encoding="utf-8")
    at = page.index("onChatsChanged={")
    assert "readyState === WebSocket.OPEN" in page[at:at + 300]
    at = page.index("if (!chatToDelete) return;")
    assert "readyState === WebSocket.OPEN" in page[at:at + 300] and "'get_config'" in page[at:at + 300]
    assert "if ((data.code as WsErrorCode | undefined) === 'busy') sayChatBusyRef.current();" in page
    assert "sayChatBusyRef.current = () => alert(tDeletedChats('busy'));" in page


def test_the_setting_is_found_and_the_archive_dialog_is_one():
    """Cancelled, it gives the focus back to its button, and only a removed chat's button is gone.
    MUTATIONS: take the title off the search; take the role or the focus off the dialog; always hand
    the focus to the line above the archive."""
    modal = (ROOT / "web" / "components" / "SettingsModal.tsx").read_text(encoding="utf-8")
    [line] = [x for x in modal.splitlines() if "addSecs('advanced'" in x]
    assert "tDeletedChats('settingTitle')" in line
    dialog = (ROOT / "web" / "components" / "settings" / "ArchivedChatDelete.tsx").read_text(encoding="utf-8")
    assert ("useDialogFocus(dialog, chat !== null, { initialFocus: cancel, "
            "returnFocus: removed.current ? returnFocus : null })") in dialog
    assert dialog.index("removed.current = note.ok;") < dialog.index("onDone(note);")
    assert 'ref={dialog} role="dialog" aria-modal="true" aria-labelledby="archive-delete-title"' in dialog
    assert 'id="archive-delete-title"' in dialog and "returnFocus={archiveNoteRef}" in modal


def test_what_an_action_came_to_is_announced_and_keeps_the_focus():
    """The line is there before its text, and takes the focus the vanished row had: the settings
    dialog around it has caught it by then, not the page. MUTATION: mount it with its text; ask for
    the page's body alone."""
    box = (ROOT / "web" / "components" / "settings" / "DeletedChats.tsx").read_text(encoding="utf-8")
    line = box[box.index("function ResultNote("):box.index("/** The two views")]
    assert 'role="status" tabIndex={-1}' in line and "if (!note)" not in line
    assert "document.activeElement?.contains(own.current)) own.current?.focus()" in line
    assert box.count("<ResultNote note={note}") == 2


def test_the_page_says_what_became_of_a_chat_and_not_what_it_expected():
    """A chat that is not there any more may be back in the list, and the days known to the page can
    be out of date. MUTATIONS: take a 404 for a removal; go by the page's own days."""
    box = (ROOT / "web" / "components" / "settings" / "DeletedChats.tsx").read_text(encoding="utf-8")
    remove = box[box.index("const removeForGood"):box.index("const day =")]
    assert "res.status === 404 && what !== 'all') said = { ok: false, text: t('notThere'" in remove
    dialog = (ROOT / "web" / "components" / "settings" / "ArchivedChatDelete.tsx").read_text(encoding="utf-8")
    assert "(await res.json()).recoverable_until ? t('putAway', { name: chat.name }) : t('gone')" in dialog


def test_every_deletion_of_the_page_says_what_was_chosen():
    """The chosen `for_good` reaches the message and the route, and the setting is saved only through
    the question. MUTATION: drop one of the three."""
    page = (ROOT / "web" / "app" / "page.tsx").read_text(encoding="utf-8")
    modal = (ROOT / "web" / "components" / "SettingsModal.tsx").read_text(encoding="utf-8")
    assert "...(target.forGood ? { for_good: true } : {})" in page
    assert "performChatDelete({ ...chatToDelete, ...deleteChoice, confirmed: true })" in page
    dialog = (ROOT / "web" / "components" / "settings" / "ArchivedChatDelete.tsx").read_text(encoding="utf-8")
    assert "choice.forGood ? '?for_good=true' : ''" in dialog and "encodeURIComponent(chat.id)}${forGood}" in dialog
    assert "onClick={handleSave}" not in modal and modal.count("localConfig[KEEP_DAYS_KEY], handleSave)") == 1
