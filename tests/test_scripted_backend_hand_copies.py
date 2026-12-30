# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Ratchet: the two known spellings of a hand-written fake model do not grow back.

Before `vaf.ScriptedBackend`, a test that wanted an agent turn without a model replaced a
private attribute, `agent.api_backend.chat_completion`, with a generator of its own, after
building the agent with a dummy key; side lanes that build their own manager were faked by
patching `APIBackendManager` on its module. Every site that a scripted model can serve is
converted. What is left is pinned here site for site, per file, each with the reason a
scripted model cannot stand in for it:

- K1, the protocol below the request record is the subject: a malformed or partial frame, a
  Stop at an exact chunk edge or between raw frames, a provider's literal error text, the
  engine's own `[Error]` status, or a request parameter the record does not carry
  (`max_tokens`). A scripted model refuses to produce these by design: its chunks are
  content and its record is the messages, the tools and whether the request streamed. A Stop
  between text deltas alone is no reason: a scripted round streams its text in several
  deltas so a Stop can land between them.
- K2, a provider lane is the subject: `tool_choice` and the forced re-run exist only where a
  provider's spec offers them, and a scripted model is no provider.
- The class-level patches: the subject is the layer below the scripted model (the real
  manager, the failover chain builder, the one-shot chunk collector) or a lane that builds
  its own manager from the configuration and has no seam (vision, the librarian, the voice
  lane's gating).

The maps are exact, not ceilings: a converted site must leave its map, a new site in a kept
file is refused, and a new file is refused. A new test builds on the primitive instead.
Named boundary: the maps see these two spellings only. A fake installed another way (a whole
stand-in object assigned as `agent.api_backend`, a manager subclass handed to a lane) is not
counted; matching those would also match the many legitimate `api_backend = None` lines.

What the class-patch pattern does not count: a tripwire. A test that binds the manager
class to a local name and replaces a method with one that only raises refuses a lane (it
proves the lane is never reached) and fakes no model; tests/test_voice_scripted_backend.py
does that for `APIBackendManager.__init__`. Anything that answers instead of raising is a
fake and must be converted or named in the kept map.

Embedder-facing code (the vendorable contract suite, the examples) has none at all: it is
what a stranger copies, and it must show the supported way. That includes the voice turn's
reply layer: a `VoiceTurnEngine` takes its scripted model as `backend=`, so patching
`voice_reply`, `chime_in_reply`, `_call_model` or `is_exclusive` on the voice module is a
hand-written fake of the same kind.
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
THIS = Path(__file__).resolve()

# An assignment to the private attribute, not a comparison.
HAND_ASSIGNED = re.compile(r"\.api_backend\.chat_completion\s*=(?!=)")
# A patch of the manager class where a lane looks it up.
CLASS_PATCHED = re.compile(
    r"setattr\([^\n]*APIBackendManager|APIBackendManager\s*=\s*"
    r"|vaf\.core\.api_backend\.APIBackendManager")

# A patch of the voice turn's reply layer or its exclusive-model belt.
VOICE_PATCHED = re.compile(
    r"setattr\([^\n]*[\"'](voice_reply|chime_in_reply|_call_model|is_exclusive)[\"']")

_K1_ERROR_TEXT = "K1: the provider's literal error text and a raise mid-stream are the subject"
_K2_TOOL_CHOICE = ("K2: the provider lane's request shape (tool_choice, the forced re-run) is "
                   "the subject")

# {file: (sites, reason)}. Exact: the measured count per file must equal its entry.
HAND_ASSIGNED_KEPT = {
    "tests/test_allowed_tool_set.py": (1, _K2_TOOL_CHOICE),
    "tests/test_api_error_reflex.py": (
        1, "K1: the providers' literal `[API Error from <provider>: ...]` texts the reflex "
           "classifies are the subject"),
    "tests/test_compaction_keeps_more.py": (
        1, "K1: the summary request's `max_tokens` is the subject; the request record does "
           "not carry it"),
    "tests/test_contact_turn_error_reply.py": (1, _K1_ERROR_TEXT),
    "tests/test_empty_retry_history.py": (
        1, "K1: the shared turn driver presses Stop at an exact chunk edge (`[first_chunk, "
           "STOP, ...]`), and the stopped text is asserted byte for byte"),
    "tests/test_failed_turn_context.py": (
        1, "K1: the 401 text with the key, the engine's own `[Error]` status and a raise "
           "mid-stream are the subject"),
    "tests/test_front_office_tool_set.py": (1, _K2_TOOL_CHOICE + " (the OpenAI lane)"),
    "tests/test_model_health_turn.py": (1, _K2_TOOL_CHOICE + " per `provider_name`"),
    "tests/test_stop_after_tool_call.py": (
        1, "K1: a Stop pressed between raw tool-call frames (before the finish frame, inside "
           "the arguments, before the name frame) is the subject"),
    "tests/test_tool_advice.py": (1, _K2_TOOL_CHOICE + " (deepseek against openai)"),
    "tests/test_tool_arguments_decode.py": (
        1, "K1: a malformed argument string is the subject; a scripted tool call takes only "
           "a JSON object"),
}

_BELOW = "the layer below a scripted model is the subject: "
_NO_SEAM = "a lane that builds its own manager from the configuration and has no seam: "

CLASS_PATCHED_KEPT = {
    "tests/test_chat_image_is_judged_when_read.py": (
        1, _NO_SEAM + "the pictures the vision model is sent"),
    "tests/test_completion_conversions.py": (
        2, _BELOW + "the one-shot chunk collector and the RAG stream (metadata frames, the "
                    "failure sentinel mid-stream)"),
    "tests/test_completion_primitive.py": (
        2, _BELOW + "the chunk collector under `complete()` and its deadline"),
    "tests/test_embed_config_override.py": (
        1, _BELOW + "the real manager's provider construction and request shape"),
    "tests/test_librarian_shared_dispatch.py": (2, _NO_SEAM + "the librarian's tool-call frames"),
    "tests/test_model_roles.py": (2, _BELOW + "the real failover chain builder"),
    "tests/test_provider_swap_single_implementation.py": (
        1, _BELOW + "the real `_build_api_backend` attaching the event emitter"),
    "tests/test_provider_switch.py": (1, _BELOW + "the settings menu's model listing"),
    "tests/test_tool_arguments_decode.py": (
        1, _NO_SEAM + "the librarian's tool-call frames, 3000 levels deep"),
    "tests/test_vision_tool.py": (2, _NO_SEAM + "vision's sentinel handling"),
    "tests/test_voice_agent.py": (
        1, _NO_SEAM + "the voice lane's configuration gating and its `<think>` walker over "
                      "exact chunk splits"),
}


def _sites(pattern, *roots):
    found = []
    for root in roots:
        for path in sorted((ROOT / root).rglob("*.py")):
            if path.resolve() == THIS:
                continue
            text = path.read_bytes().decode("utf-8", errors="replace")
            for number, line in enumerate(text.splitlines(), 1):
                if pattern.search(line):
                    found.append(f"{path.relative_to(ROOT).as_posix()}:{number}")
    return found


def _per_file(sites):
    counts = {}
    for site in sites:
        path = site.rsplit(":", 1)[0]
        counts[path] = counts.get(path, 0) + 1
    return counts


def _drift(measured, kept):
    """What differs between the measured per-file counts and the map, as readable lines."""
    lines = []
    for path in sorted(set(measured) | set(kept)):
        have = measured.get(path, 0)
        want = kept[path][0] if path in kept else 0
        if have == want:
            continue
        if path not in kept:
            lines.append(f"{path}: {have} new site(s); build the agent with "
                         "backend=vaf.ScriptedBackend([...]) instead")
        elif have < want:
            lines.append(f"{path}: {want - have} site(s) converted; lower its entry "
                         f"(to {have}, or drop it at 0)")
        else:
            lines.append(f"{path}: {have - want} site(s) more than its kept reason covers")
    return lines


def test_every_hand_assigned_model_left_is_named_with_its_reason():
    """MUTATION: add one `agent.api_backend.chat_completion = ...` line to any test file,
    kept or not - red; convert a kept site without lowering its entry - red."""
    drift = _drift(_per_file(_sites(HAND_ASSIGNED, "tests")), HAND_ASSIGNED_KEPT)
    assert not drift, "hand-written fake models differ from the kept map:\n" + "\n".join(drift)


def test_every_class_level_manager_patch_left_is_named_with_its_reason():
    """MUTATION: add one `setattr(..., "APIBackendManager", ...)` to any test file - red."""
    drift = _drift(_per_file(_sites(CLASS_PATCHED, "tests")), CLASS_PATCHED_KEPT)
    assert not drift, "APIBackendManager patches differ from the kept map:\n" + "\n".join(drift)


def test_every_kept_entry_has_a_reason():
    """An entry is a count and the reason a scripted model cannot serve it; a bare count is a
    ceiling again. MUTATION: empty one reason - red."""
    for kept in (HAND_ASSIGNED_KEPT, CLASS_PATCHED_KEPT):
        for path, (count, reason) in kept.items():
            assert isinstance(count, int) and count > 0, path
            kinds = [k for k in ("K1: ", "K2: ", _BELOW, _NO_SEAM) if reason.startswith(k)]
            assert kinds and len(reason) - len(kinds[0]) >= 10, (path, reason)


def test_the_drift_report_names_each_kind():
    """The equality's three failures each say what to do: a new file, a converted site and a
    new site in a kept file. MUTATION: let `_drift` skip files missing from the map - red."""
    kept = {"tests/a.py": (2, "K1: x"), "tests/b.py": (1, "K1: y")}
    assert _drift({"tests/a.py": 2, "tests/b.py": 1}, kept) == []
    lines = _drift({"tests/a.py": 1, "tests/b.py": 2, "tests/c.py": 1}, kept)
    assert len(lines) == 3
    assert "converted" in lines[0] and "more than" in lines[1] and "new site" in lines[2]


def test_embedder_facing_code_has_none():
    """MUTATION: add one hand-assigned model to tests/contract/, or put a
    `monkeypatch.setattr(va, "voice_reply", ...)` back into its voice turn test - red."""
    assert _sites(HAND_ASSIGNED, "tests/contract", "examples") == []
    assert _sites(CLASS_PATCHED, "tests/contract", "examples") == []
    assert _sites(VOICE_PATCHED, "tests/contract", "examples") == []


def test_the_voice_pattern_sees_the_hand_fakes():
    """The pattern matches the four internal voice fakes it was written on (they stay: their
    oracle is the engine's kwargs, a frozen baseline and the STT queue), so a green
    `test_embedder_facing_code_has_none` is not vacuous."""
    assert len(_sites(VOICE_PATCHED, "tests")) >= 4
