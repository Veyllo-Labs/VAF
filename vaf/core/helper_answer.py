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
    """The model's text, with `person`: the text for a person, or None where there is none of
    its own."""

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
    if isinstance(value, HelperAnswer) and value.person is not None:
        return value.person
    return str(value)


def helper_answer(*parts: Union[str, Tuple[str, str]]) -> HelperAnswer:
    """An answer put together from its parts: a string is for both readers (a `HelperAnswer`
    gives each its version), a pair is (for the model, for a person). A part left out for a
    person takes its own line breaks with it."""
    for_model, for_person = [], []
    for part in parts:
        model, person = part if isinstance(part, tuple) else (str(part), person_text(part))
        for_model.append(model)
        for_person.append(person)
    return HelperAnswer("".join(for_model), "".join(for_person))
