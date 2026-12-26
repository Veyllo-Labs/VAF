# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Contract: running an agent without a model, `vaf.ScriptedBackend` (docs/EMBEDDING.md,
"Running without a model: `vaf.ScriptedBackend`").

The facade name and that `import vaf` does not load it; `Agent(backend=...)` as the last
keyword-only parameter, TypeError at construction for anything but a ScriptedBackend; the
constructor, `tool_call`, `failure` and the three record types; one offline turn that runs a
tool and answers; a script that runs out failing the turn visibly; `complete()` answered by
`aside`; one backend serving one agent.
"""
import dataclasses
import inspect
import os
import subprocess
import sys
import textwrap

import pytest

import vaf

SB = vaf.ScriptedBackend
EMPTY = inspect.Parameter.empty
KO = inspect.Parameter.KEYWORD_ONLY
POK = inspect.Parameter.POSITIONAL_OR_KEYWORD


def test_the_name_is_on_the_facade_and_lazy(tmp_path):
    """In a fresh interpreter: `import vaf` loads neither the backend manager nor the
    scripted backend; the facade name is the engine's class."""
    script = textwrap.dedent(
        """
        import sys

        import vaf

        assert "ScriptedBackend" in vaf.__all__
        for name in ("vaf.core.api_backend", "vaf.core.scripted_backend"):
            assert name not in sys.modules, "import vaf loaded " + name
        backend = vaf.ScriptedBackend
        # Past the facade on purpose: the facade name must BE the engine's class.
        import vaf.core.scripted_backend as engine_module
        assert backend is engine_module.ScriptedBackend
        print("LAZY_OK")
        """
    )
    result = subprocess.run([sys.executable, "-c", script], cwd=tmp_path,
                            env=os.environ.copy(), capture_output=True, text=True,
                            timeout=120)
    assert result.returncode == 0, result.stderr[-2000:]
    assert "LAZY_OK" in result.stdout


def test_backend_is_the_last_keyword_only_parameter():
    for init in (vaf.Agent.__init__, vaf.CoreAgent.__init__):
        params = list(inspect.signature(init).parameters.values())
        assert params[-1].name == "backend", init.__qualname__
        assert params[-1].kind is KO and params[-1].default is None, init.__qualname__


@pytest.mark.parametrize("bad", [object(), "scripted", ["a reply"]])
def test_a_wrong_backend_fails_at_construction(bad):
    """At construction, before any engine exists, and not at the first run()."""
    with pytest.raises(TypeError):
        vaf.Agent(backend=bad)


def test_the_documented_signatures():
    def shape(fn):
        return [(p.name, p.kind, p.default) for p in inspect.signature(fn).parameters.values()
                if p.name != "self"]

    assert shape(SB.__init__) == [("replies", POK, ()), ("aside", KO, ""), ("pace", KO, 0.0)]
    assert shape(SB.tool_call) == [("name", POK, EMPTY), ("arguments", POK, None),
                                   ("text", KO, "")]
    assert shape(SB.failure) == [("message", POK, EMPTY)]
    assert [f.name for f in dataclasses.fields(SB.Request)] == ["messages", "tools", "streamed"]
    assert [f.name for f in dataclasses.fields(SB.ToolCall)] == ["name", "arguments", "text"]
    assert [f.name for f in dataclasses.fields(SB.Failure)] == ["message"]
    assert isinstance(SB().requests, tuple)


def test_what_is_not_a_script():
    with pytest.raises(TypeError):
        SB("one string")
    with pytest.raises(TypeError):
        SB.tool_call("a_tool", {"not json": object()})
    with pytest.raises(TypeError):
        SB([3])


class _Echo(vaf.BaseTool):
    name = "zz_contract_scripted_echo"
    description = "Echo a word."
    permission_level = "read"
    parameters = {"type": "object", "properties": {"word": {"type": "string"}}}

    def run(self, word: str = "", **kwargs) -> str:
        return f"echo: {word}"


@pytest.fixture
def workdir(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("VAF_NONINTERACTIVE", "1")
    return tmp_path


def test_an_offline_turn_runs_a_tool_and_answers(workdir):
    backend = SB([SB.tool_call(_Echo.name, {"word": "hi"}), "The tool said hi."])
    agent = vaf.Agent(backend=backend)
    agent.add_tool(_Echo())
    heard = []
    agent.add_event_listener(lambda e: heard.append(e.type))
    assert agent.run("say hi") == "The tool said hi."
    assert not agent.last_turn.failed and len(agent.last_turn.rounds) == 2
    tool_results = [m for m in agent.core.history if m.get("role") == "tool"]
    assert [m["content"] for m in tool_results] == ["echo: hi"]
    assert {"tool_start", "tool_end", "llm_start", "llm_end"} <= set(heard)
    assert [r.streamed for r in backend.requests].count(True) == 2


def test_a_script_that_runs_out_fails_the_turn(workdir):
    agent = vaf.Agent(backend=SB([]))
    answer = agent.run("hello")
    assert agent.last_turn.failed and vaf.is_error_reply(answer)


def test_complete_is_answered_by_aside(workdir):
    backend = SB(["the turn"], aside="the aside")
    agent = vaf.Agent(backend=backend)
    assert agent.complete("x") == "the aside"
    assert vaf.Agent(backend=SB(["y"])).complete("x") is None
    assert agent.run("hello") == "the turn", "complete() took a step of the script"


def test_one_backend_serves_one_agent(workdir):
    backend = SB(lambda request: "At your service.")
    first = vaf.Agent(backend=backend)
    assert first.run("one") == "At your service."
    with pytest.raises(ValueError):
        vaf.Agent(backend=backend).run("two")
