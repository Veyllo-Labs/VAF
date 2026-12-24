# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Whether a real frame keeps the value types its declaration names (vaf/harness/ws_protocol.py,
`PAYLOAD_FIELD_TYPES` and `PAYLOAD_SHAPE_TYPES`, the grammar at `VALUE_TYPE_NAMES`) and whether its
nested objects carry the fields every object of their shape has (`SHAPE_REQUIRED`). The other
frames of a chat page are read by their own tables the same way (`CHAT_FRAME_FIELD_TYPES`,
`CHAT_SHAPE_TYPES`, `CHAT_SHAPE_REQUIRED`), and `undeclared_keys` names what a frame of either
kind holds beyond its declaration.

The byte tests of the declared frames call `assert_conforms` on the frames they already
capture, so every value a producer really sends is read against its value type: `admits`
decides one value, `conformance_problems` walks a frame through its shape references and names
each required key an object lacks. A frame's own field may always be missing. A bool
is no number here, as in the grammar (`int`, `float`), because a bool is an int in Python and a
number never is one in JSON. Keys a frame does not declare are left to `payload_violations`
(tests/_page_frames.py); this module reads only the declared ones.

A field passed on as its source holds it (the declaration names them beside its tables) is read
like every other, except where a draw feeds that source values of other types on purpose: such a
caller names the `(owner, field)` pairs it leaves out (`stored`).
"""
from typing import Any, Iterable, List, Optional

_BASIC = {
    "str": lambda v: isinstance(v, str),
    "int": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "float": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
    "bool": lambda v: isinstance(v, bool),
    # A tuple is sent as a JSON array.
    "list": lambda v: isinstance(v, (list, tuple)),
    "dict": lambda v: isinstance(v, dict),
    "json": lambda v: True,
    "null": lambda v: v is None,
}


def admits(token: str, value: Any) -> bool:
    """Whether `value` is one of the alternatives of the value type `token` (no shape
    reference: `conformance_problems` follows those). An unknown alternative admits nothing."""
    for part in token.split("|"):
        if part.startswith("'") and part.endswith("'") and len(part) > 2:
            if value == part[1:-1]:
                return True
        elif part in _BASIC and _BASIC[part](value):
            return True
    return False


def frame_types() -> dict:
    """Every declared server frame, type -> field -> value type, of both tables."""
    from vaf.harness.ws_protocol import CHAT_FRAME_FIELD_TYPES, PAYLOAD_FIELD_TYPES

    return {**PAYLOAD_FIELD_TYPES, **CHAT_FRAME_FIELD_TYPES}


def shape_types() -> dict:
    from vaf.harness.ws_protocol import CHAT_SHAPE_TYPES, PAYLOAD_SHAPE_TYPES

    return {**PAYLOAD_SHAPE_TYPES, **CHAT_SHAPE_TYPES}


def _reference(token: str) -> Optional[str]:
    name = token[:-2] if token.endswith("[]") else token
    return name if name in shape_types() else None


def undeclared_keys(frame: dict) -> List[str]:
    """Every key of a server frame, or of an object of a shape in it, that no table declares, as
    `path.key`; a frame of a type no table holds answers its type."""
    from vaf.harness.ws_protocol import ROUTING_KEYS

    kind, frames, shapes = frame.get("type"), frame_types(), shape_types()
    if kind not in frames:
        return [f"{kind}: not declared"]
    out: List[str] = []

    def _go(path: str, obj: Any, types) -> None:
        if not isinstance(obj, dict):
            return
        for key, value in obj.items():
            if key not in types:
                out.append(f"{path}.{key}")
                continue
            shape = _reference(types[key])
            for item in (value if isinstance(value, list) else [value]) if shape else ():
                _go(f"{path}.{key}", item, shapes[shape])

    _go(kind, {k: v for k, v in frame.items() if k != "type" and k not in ROUTING_KEYS},
        frames[kind])
    return out


def _walk(path: str, obj: Any, owner: str, types, out: List[str], frame: bool,
          stored: frozenset) -> None:
    from vaf.harness.ws_protocol import CHAT_SHAPE_REQUIRED, ROUTING_KEYS, SHAPE_REQUIRED

    required, shapes = {**SHAPE_REQUIRED, **CHAT_SHAPE_REQUIRED}, shape_types()
    if not isinstance(obj, dict):
        out.append(f"{path}: {type(obj).__name__}, no object")
        return
    if not frame:
        out += [f"{path}: no {field}, which every {owner} has"
                for field in sorted(required[owner] - set(obj))]
    for field, value in obj.items():
        if frame and (field == "type" or field in ROUTING_KEYS):
            continue
        token = types.get(field)
        if token is None or (owner, field) in stored:
            continue
        shape = _reference(token)
        if shape is None:
            if not admits(token, value):
                out.append(f"{path}.{field}: {value!r} ({type(value).__name__}) is no {token}")
        elif token.endswith("[]"):
            if not isinstance(value, list):
                out.append(f"{path}.{field}: {type(value).__name__}, no list of {shape}")
                continue
            for index, item in enumerate(value):
                _walk(f"{path}.{field}[{index}]", item, shape, shapes[shape], out,
                      False, stored)
        elif value is not None:
            _walk(f"{path}.{field}", value, shape, shapes[shape], out, False,
                  stored)


def conformance_problems(frame: Any, kind: Optional[str] = None,
                         stored: Iterable = ()) -> List[str]:
    """Every declared value of `frame` its value type does not admit, and every key an object of
    a shape lacks although every object of the shape has it, as `path: what`. `kind`
    defaults to the frame's own `type`; a frame of a type without declared fields has none. A
    port event's `data` carries no type: name its `kind`. `stored`: the `(owner, field)` pairs
    left out (module docstring); each must be a declared field."""
    frames, shapes = frame_types(), shape_types()
    stored = frozenset(stored)
    for owner, field in stored:
        assert field in {**frames, **shapes}.get(owner, {}), (
            f"{owner}.{field} is left out of the value check but declares no such field")

    if kind is None:
        kind = frame.get("type") if isinstance(frame, dict) else None
    types = frames.get(kind) if isinstance(kind, str) else None
    if types is None:
        return []
    out: List[str] = []
    _walk(kind, frame, kind, types, out, True, stored)
    return out


def assert_conforms(frame: Any, kind: Optional[str] = None, stored: Iterable = ()) -> None:
    """`conformance_problems`, as an assertion that names every value off its type and every
    missing key."""
    problems = conformance_problems(frame, kind, stored)
    assert not problems, (
        f"values off their declared type, or missing (vaf/harness/ws_protocol.py, "
        f"PAYLOAD_FIELD_TYPES and SHAPE_REQUIRED): {problems}; fix the producer, or the value type "
        "where the field is declared (a trailing ? for a shape's field a builder may leave out), "
        "and run scripts/wire_contract.py --write")
