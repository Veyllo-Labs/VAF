# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""
Central tool-input validation & repair.

Weak local models (VAF's default is a local Qwen-4B) frequently produce tool
arguments that are valid JSON but the wrong *shape* for the tool's declared
JSON Schema: a bare string where an array is expected, a stringified JSON array,
null for an optional field, or a single-key placeholder object. Today those
either run silently as ``{}`` or surface as an opaque ``Tool Error:``.

This module validates model-supplied args against the tool's ``parameters``
schema and repairs the common shape mistakes BEFORE dispatch. It never touches
valid input, and never rewrites free-text / code fields.

Pure and side-effect free: callers handle telemetry and error presentation.
"""
from __future__ import annotations

import json
from typing import Any

# Fields that carry free-form prose or source code: never coerce these, even if
# a weak model mis-shapes neighbouring args. Wrapping/parsing here would corrupt
# the payload (e.g. write_file.content, python_exec.code / python_sandbox.code).
PROTECTED_FIELDS = frozenset({"content", "code"})

# How every missing-required error line starts. A caller that must tell "a field is absent"
# apart from a shape problem (a workflow planner checking steps whose values are still
# {placeholders}) matches this prefix, so the two cannot drift apart.
MISSING_REQUIRED = "missing required"
# The sentence that closes a missing-field line for a single call. A caller whose refusal
# carries its own closing instruction (the workflow planner) cuts the line here.
RETRY_SAME_CALL = "Retry the SAME call"

# The rules whose message names arguments and never quotes a value, so it is kept as it is also
# when one of the arguments beside them is a credential: the model needs the name to repair.
_NAMES_ONLY = frozenset({"additionalProperties", "unevaluatedProperties", "dependentRequired"})


def _type_set(prop: dict) -> set:
    t = prop.get("type")
    if isinstance(t, str):
        return {t}
    if isinstance(t, list):
        return set(t)
    return set()


def _looks_like_json_array(s: str) -> bool:
    s = s.strip()
    return s.startswith("[") and s.endswith("]")


def _masked_arguments(args: dict, secret: Any, tools: Any) -> Any:
    """The arguments as the event and the dialog show them, or None when they nest too deep to
    be walked (the repair parses text). Raising would drop the schema errors, and the call would
    run."""
    from vaf.core.arg_preview import mask_secret_args
    try:
        return mask_secret_args(args, secret, tools=tools)
    except Exception:
        return None


def _holds_a_secret(err, masked: Any) -> bool:
    """Whether the value ``err`` is about is a credential or holds one: read in the ``masked``
    arguments at the path of the error, so everything around the value counts."""
    from vaf.core.arg_preview import REDACTED
    if masked is None:
        return True
    try:
        for part in err.absolute_path:
            if masked == REDACTED:              # hidden with everything in it
                return True
            masked = masked[part]
        return masked != err.instance and REDACTED in repr(masked)
    except Exception:
        return True


def _localize(err, masked: Any) -> str:
    """Turn a jsonschema ValidationError into a short, model-readable line. The line is stored
    and shown like any tool answer, so it never repeats a credential."""
    if err.validator == "required":
        # err.message reads e.g. "'body' is a required property" - too thin for a
        # weak model, which then re-sends the SAME incomplete call. Name each missing
        # field AND what it is (its description) and tell the model to retry with it.
        inst = err.instance if isinstance(err.instance, dict) else {}
        props = err.schema.get("properties", {}) if isinstance(err.schema, dict) else {}
        missing = [f for f in (err.validator_value or []) if f not in inst]
        hints = []
        for f in missing:
            desc = ((props.get(f) or {}).get("description") or "").strip().rstrip(".")
            hints.append(f"'{f}'" + (f" = {desc}" if desc else ""))
        if hints:
            noun = "fields" if len(hints) > 1 else "field"
            it = "them" if len(hints) > 1 else "it"
            return f"{MISSING_REQUIRED} {noun}: {'; '.join(hints)}. {RETRY_SAME_CALL} and include {it}."
        return f"{MISSING_REQUIRED} field: {err.message}"
    path = ".".join(str(p) for p in err.absolute_path)
    # The expects/got wording ONLY fits actual type failures. Rendering every
    # field error this way turned e.g. an enum violation on a valid string into
    # the nonsense "expects string, got str" (live: update_working_memory
    # tasks.0.status) - the model cannot repair from that. Non-type failures get
    # jsonschema's own message ("'x' is not one of ['pending', 'done']").
    if err.validator == "type" and path:
        expected = err.schema.get("type") if isinstance(err.schema, dict) else None
        if expected:
            return f"field '{path}' expects {expected}, got {type(err.instance).__name__}"
    message = err.message
    if err.validator not in _NAMES_ONLY and _holds_a_secret(err, masked):
        # jsonschema words its message around the value, in a form of its own per rule.
        rule = err.validator_value
        limit = f" {rule!r}" if isinstance(rule, (str, int, float)) else ""
        message = f"the value ([redacted]) does not satisfy {err.validator}{limit}"
    return f"field '{path}': {message}" if path else message


def repair_tool_input(schema: Any, args: Any, aliases: Any = None, *, secret: Any = (),
                      tools: Any = None):
    """Validate ``args`` against ``schema``; repair common weak-model shape errors.

    ``aliases`` (optional) maps a canonical property name to a list of synonym
    keys the model might use instead (a tool's ``input_aliases``); R0 remaps a
    present synonym to the canonical name before validation. Kept out of the
    schema so it never reaches a model-facing tool definition.
    ``secret`` (optional) names the arguments whose value no error line may repeat (a
    tool's `arg_preview.secret_names`); a credential-like name counts without it.
    ``tools`` (optional, name -> tool) adds the secrets of a tool that a value names.

    Returns ``(repaired_args, applied, errors)``:

    - ``repaired_args`` — a (possibly new) dict; the same content when nothing changed
    - ``applied`` — ``list[str]`` of repairs performed (for telemetry)
    - ``errors`` — ``list[str]`` of remaining, unrepairable schema problems (localized)

    Valid input is returned unchanged with empty ``applied`` / ``errors``.
    The repair order per field is invariant: R2 (json-array-parse) before
    R4 (bare-string-wrap), so ``'["a","b"]'`` becomes ``["a","b"]`` and never
    ``['["a","b"]']``.
    """
    if not isinstance(args, dict) or not isinstance(schema, dict):
        return args, [], []
    props = schema.get("properties")
    if not isinstance(props, dict) or not props:
        return args, [], []

    try:
        from jsonschema import Draft202012Validator
    except Exception:
        # jsonschema unavailable -> behave as a no-op (never block dispatch).
        return args, [], []

    # R0 - key aliases: weak models routinely use a synonym for a property
    # name (write_file: file_path->path, message->content). The tool's
    # input_aliases map (passed in, NOT read from the schema, so no unknown
    # keyword ever reaches a model-facing tool definition) is applied BEFORE
    # the initial validation, so a pure-alias input re-validates clean and
    # dispatches. Conservative: only fills a canonical key that is ABSENT (and
    # is a real schema property), only from an alias that IS present, and never
    # overwrites a value the model already supplied under the real name; two
    # aliases present at once is ambiguous and left alone.
    alias_args = dict(args)
    alias_applied: list[str] = []
    if isinstance(aliases, dict):
        for key, syns in aliases.items():
            if key in alias_args or key not in props or not isinstance(syns, (list, tuple)):
                continue
            present = [a for a in syns if a in alias_args]
            if len(present) == 1:
                src = present[0]
                alias_args[key] = alias_args.pop(src)
                alias_applied.append(f"{key}: alias<-{src}")
    if alias_applied:
        args = alias_args

    errs = list(Draft202012Validator(schema).iter_errors(args))
    if not errs:
        return args, alias_applied, []  # valid after alias remap (or already valid)

    # Only repair fields that THEMSELVES fail validation. A field that is already
    # valid must never be touched just because a *different* field errored — that
    # would silently corrupt good input (e.g. unwrapping an untyped field, or
    # stripping a legitimately-null optional). Field-level errors carry the
    # property name in absolute_path; a missing-required error has an empty path
    # and nothing to repair (the value is absent).
    error_fields = {e.absolute_path[0] for e in errs if e.absolute_path}

    required = set(schema.get("required") or [])
    repaired = dict(args)
    applied: list[str] = list(alias_applied)

    for key, prop in props.items():
        if key not in error_fields:
            continue
        if key in PROTECTED_FIELDS or key not in repaired or not isinstance(prop, dict):
            continue
        types = _type_set(prop)
        val = repaired[key]

        # R2 — stringified JSON array: '["a","b"]' -> ["a","b"] (must precede R4)
        if "array" in types and isinstance(val, str) and _looks_like_json_array(val):
            try:
                parsed = json.loads(val)
            except Exception:
                parsed = None
            if isinstance(parsed, list):
                repaired[key] = val = parsed
                applied.append(f"{key}: json-array-parse")

        # R1 — null on an optional field: drop the key so the tool default applies
        if val is None and key not in required:
            del repaired[key]
            applied.append(f"{key}: null-strip")
            continue

        # R3 — single-key placeholder object for a non-object field: unwrap it
        if isinstance(val, dict) and len(val) == 1 and "object" not in types:
            repaired[key] = val = next(iter(val.values()))
            applied.append(f"{key}: unwrap-placeholder")

        # R4 — bare non-empty string where an array is expected: wrap it
        if "array" in types and isinstance(val, str) and val.strip():
            repaired[key] = val = [val]
            applied.append(f"{key}: bare-string-wrap")

        # R5 - bare string ITEMS where each item is an object with exactly ONE required
        # string property: wrap each into that property. Measured live:
        # update_working_memory(tasks=["Server starten", "list testen"]) was refused as
        # "field 'tasks.0' expects object, got str" and cost the turn a retry. Only for that
        # unambiguous shape; an item schema that also allows strings, or asks for more than
        # one field, is left for the model to fix. Under draft 2020-12 `items` governs only
        # the positions after `prefixItems`, so those leading positions stay as they are.
        items = prop.get("items")
        if "array" in types and isinstance(val, list) and isinstance(items, dict):
            prefix = prop.get("prefixItems")
            start = len(prefix) if isinstance(prefix, list) else 0
            item_types = _type_set(items)
            req = items.get("required") or []
            iprops = items.get("properties") or {}
            if ("object" in item_types and "string" not in item_types and len(req) == 1
                    and "string" in _type_set(iprops.get(req[0]) or {})
                    and any(isinstance(v, str) and v.strip() for v in val[start:])):
                repaired[key] = val = val[:start] + [
                    {req[0]: v} if isinstance(v, str) and v.strip() else v for v in val[start:]]
                applied.append(f"{key}: bare-string-item-wrap")

    remaining = list(Draft202012Validator(schema).iter_errors(repaired))
    masked = _masked_arguments(repaired, secret, tools) if remaining else None
    errors = [_localize(e, masked) for e in remaining]
    return repaired, applied, errors
