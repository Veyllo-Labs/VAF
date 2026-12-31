# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A helper's answer in two versions: the string itself is what the model reads, whole, and a
second text for a person travels beside it.

A helper's result also says things only the model can use: the call that continues a project,
a status tag the lanes match on, what not to do again. The helper knows which parts those are,
so it says so when it writes the answer (`helper_answer`), and whatever shows the result to a
person asks `person_text`. Nothing is marked inside a text and nothing is searched for in
one, so text from a web page or a file that a helper repeats cannot hide a line from a reader.

What keeps the second version: the object handed on, a copy of it, and the queue record of a
helper in its own process (`SubAgentTask.result_for_person`). What loses it: every string
operation (`str()`, a slice, `strip()`, an f-string), a print and a JSON value answer the
model's text alone. A place that shows such a text shows everything, never too little, so
`person_text` comes first and the cut or the frame after it.

Named boundary: not on the facade. Without a version for a person the whole answer is shown,
which is right for an embedder's own helper, and `HelperAnswer` is a `str` to everything else.
"""
from typing import Any, Optional, Tuple, Union


class HelperAnswer(str):
    """The model's text, with `person`: the text for a person, None where there is none of its
    own, "" for a part that `helper_answer` made for the model alone."""

    person: Optional[str]

    def __new__(cls, text: str = "", person: Optional[str] = None) -> "HelperAnswer":
        answer = super().__new__(cls, text)
        answer.person = person if isinstance(person, str) and person.strip() else None
        return answer


def person_text(value: Any) -> str:
    """What a person is shown of a helper's result: its own version for a person, otherwise
    the whole text ("" for None). A command's answer from another process, an older record and
    an unknown helper have no version of their own."""
    if value is None:
        return ""
    if isinstance(value, HelperAnswer) and (value.person or "").strip():
        return value.person
    return str(value)


def helper_answer(*parts: Union[str, Tuple[str, str]]) -> HelperAnswer:
    """An answer put together from its parts: a string is for both readers (a `HelperAnswer`
    gives each its version), a pair is (for the model, for a person). A part left out for a
    person takes its own line breaks with it. An answer made only for the model stays that as a
    part of a larger one; shown on its own it is shown whole."""
    for_model, for_person = [], []
    for part in parts:
        if isinstance(part, tuple):
            model, person = part
        else:
            own = getattr(part, "person", None)     # "" stays: this part is the model's alone
            model, person = str(part), person_text(part) if own is None else own
        for_model.append(model)
        for_person.append(person)
    answer = HelperAnswer("".join(for_model))
    answer.person = "".join(for_person)
    return answer
