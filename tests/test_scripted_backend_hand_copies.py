# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Ratchet: the hand-written fake models do not grow back.

Before `vaf.ScriptedBackend`, a test that wanted an agent turn without a model replaced a
private attribute, `agent.api_backend.chat_completion`, with a generator of its own, after
building the agent with a dummy key; side lanes that build their own manager were faked by
patching `APIBackendManager` on its module. Seventy and fifteen such lines were measured.
The facade-level ones are converted; what is left is pinned here as a ceiling, so a new
test uses the primitive instead of writing the eighty-sixth copy.

What the class-patch pattern does not count: a tripwire. A test that binds the manager
class to a local name and replaces a method with one that only raises refuses a lane (it
proves the lane is never reached) and fakes no model; tests/test_voice_scripted_backend.py
does that for `APIBackendManager.__init__`. Anything that answers instead of raising is a
fake and belongs to the ceiling.

Embedder-facing code (the vendorable contract suite, the examples) has none at all: it is
what a stranger copies, and it must show the supported way. That includes the voice turn's
reply layer: a `VoiceTurnEngine` takes its scripted model as `backend=`, so patching
`voice_reply`, `chime_in_reply`, `_call_model` or `is_exclusive` on the voice module is a
hand-written fake of the same kind.

The remaining sites are converted site by site in a later change, each checked for a
provider-specific branch it may exercise (a test of a `provider == "deepseek"` lane keeps its
real provider name); that change lowers both ceilings to what is left.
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

HAND_ASSIGNED_CEILING = 64
CLASS_PATCHED_CEILING = 15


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


def test_hand_assigned_models_do_not_grow():
    """MUTATION: add one `agent.api_backend.chat_completion = ...` line to any test - red."""
    sites = _sites(HAND_ASSIGNED, "tests")
    assert len(sites) <= HAND_ASSIGNED_CEILING, (
        f"{len(sites)} hand-written fake models (ceiling {HAND_ASSIGNED_CEILING}); build the "
        "agent with backend=vaf.ScriptedBackend([...]) instead")


def test_class_level_manager_patches_do_not_grow():
    sites = _sites(CLASS_PATCHED, "tests")
    assert len(sites) <= CLASS_PATCHED_CEILING, (
        f"{len(sites)} APIBackendManager patches (ceiling {CLASS_PATCHED_CEILING})")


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
