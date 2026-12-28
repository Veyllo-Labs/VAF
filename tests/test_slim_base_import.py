# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Guards for the slim `pip install vaf` promise (base dependencies only).

The library facade (`from vaf import Agent`) and the `vaf` console script must
work with ONLY the base dependencies from pyproject.toml installed; everything
heavy is an opt-in extra. CI installs the full dependency set, so these tests
hide the extras-only packages behind an import blocker in a subprocess: any
eager import of an extras package then fails exactly like it would on a real
slim install. Without this fence, one careless top-level `import numpy` (or
fastapi, sqlalchemy, ...) on the eager path would break every slim install
while the fully-provisioned CI stays green.

Blocker caveat: the blocker RAISES ModuleNotFoundError from find_spec (raising
is the only way to shadow an installed package), while on a real slim install
`importlib.util.find_spec` returns None. Code paths probed here must not call
find_spec on extras at import time; vaf.main's dependency bootstrap does, so
the CLI test disables it via VAF_SKIP_DEP_CHECK (the bootstrap is
source-checkout-gated anyway and irrelevant to eager-import regressions).
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

# Top-level import names that only exist via extras (pyproject.toml
# [project.optional-dependencies]). Deliberately NOT listed because they are
# transitive deps of the base install (a real slim install has them): pydantic
# (via openai), websockets (via google-genai), PIL/pillow (via qrcode[pil] -
# also a desktop-extra member, but base-reachable).
FORBIDDEN_MODULES = (
    # server
    "fastapi", "uvicorn",
    # memory
    "sqlalchemy", "asyncpg", "pgvector", "redis", "numpy",
    "onnxruntime", "tokenizers",
    # browser
    "playwright", "browser_use",
    # desktop (pywebview's import name is "webview")
    "PySide6", "qtpy", "pystray", "webview",
    # messaging channels
    "discord", "telegram",
    # speech
    "speech_recognition", "pyaudio", "sherpa_onnx", "transformers",
    # pdf / office documents
    "PyPDF2", "pdfplumber", "pytesseract", "pdf2image",
    "docx", "openpyxl", "pptx",
)

# What only a desktop session imports, by the pip name that installs it. A server install
# leaves all of it out (requirements-headless.txt, no PyGObject), so the service path must
# import none of it. pystray brings python-xlib on Linux, PyGObject brings pycairo.
DESKTOP_MODULES = {
    "pystray": ("pystray", "Xlib"),
    "pyobjc-framework-cocoa": ("AppKit", "Foundation", "objc"),
    "pywebview": ("webview",),
    "pyside6": ("PySide6", "shiboken6"),
    "qtpy": ("qtpy",),
    "speechrecognition": ("speech_recognition",),
    # built into the venv by install.sh on a Linux desktop only, for the tray icon
    "pygobject": ("gi", "cairo"),
}
DESKTOP_FORBIDDEN = tuple(m for mods in DESKTOP_MODULES.values() for m in mods)

_BLOCKER_TEMPLATE = """\
import sys

_FORBIDDEN = frozenset({forbidden!r})


class _ExtrasBlocker:
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split(".")[0] in _FORBIDDEN:
            raise ModuleNotFoundError(
                "No module named %r (blocked: extras-only on a slim install)" % fullname,
                name=fullname,
            )
        return None


sys.meta_path.insert(0, _ExtrasBlocker())

# Fail loud if a forbidden module was preloaded at interpreter startup (e.g. by
# a site-packages .pth hook): sys.modules is consulted BEFORE meta_path, so a
# preloaded module would silently un-fence the guard. (No brace literals here:
# this template goes through str.format for the _FORBIDDEN set.)
_preloaded = sorted(set(m.split(".")[0] for m in sys.modules if m.split(".")[0] in _FORBIDDEN))
if _preloaded:
    sys.stderr.write("BLOCKER_INEFFECTIVE: preloaded extras modules: %s\\n" % ", ".join(_preloaded))
    sys.exit(97)
"""


def _run_with_blocker(code: str, extra_env: dict | None = None,
                      forbidden=FORBIDDEN_MODULES) -> subprocess.CompletedProcess:
    """Run `code` in a subprocess with a blocker for `forbidden` installed first."""
    script = _BLOCKER_TEMPLATE.format(forbidden=tuple(forbidden)) + "\n" + code
    env = dict(os.environ)
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        timeout=300,
        cwd=str(ROOT),
        env=env,
    )


def test_library_facade_imports_on_base_only():
    """`from vaf import Agent` must stay importable without any extras.

    This eagerly loads the full vaf.core.agent chain, so it fences the entire
    module-level import graph of the engine against extras creep.
    """
    result = _run_with_blocker(
        "import vaf\n"
        "from vaf import Agent\n"
        "from vaf import set_account_allowlist_resolver\n"
        "print('FACADE_OK', vaf.__version__)\n"
    )
    assert result.returncode == 0, (
        "The slim library facade broke: an extras-only package is imported "
        "eagerly on the `from vaf import Agent` path.\n"
        f"stdout: {result.stdout}\nstderr: {result.stderr}"
    )
    assert "FACADE_OK" in result.stdout


def test_a_confirmation_is_answered_without_the_server_extra():
    """The store of open questions is the framework's: without fastapi/uvicorn a question
    opened on one thread is answered from another through the facade, and loading the store
    loads neither web module. The terminal app's confirmations used to be cancelled at once
    here, because the store lived in the web module. MUTATION: import vaf.harness.web_interface
    (or any other module of vaf.harness) at the top of confirmation_store.py - red."""
    result = _run_with_blocker(
        "import sys, threading, time\n"
        "import vaf.core.confirmation_store\n"
        "assert not [m for m in sys.modules if m.split('.')[:2] == ['vaf', 'harness']]\n"
        "import vaf\n"
        "box = {}\n"
        "t = threading.Thread(target=lambda: box.update(answer=vaf.wait_for_confirmation(\n"
        "    'host_bash', 'runs on the host', session_id='slim-chat', timeout=10)))\n"
        "t.start()\n"
        "end = time.monotonic() + 5\n"
        "while vaf.pending_confirmation('slim-chat') is None and time.monotonic() < end:\n"
        "    time.sleep(0.02)\n"
        "gid = vaf.pending_confirmation('slim-chat')['gate_id']\n"
        "assert vaf.answer_confirmation('slim-chat', 'allow_once', gate_id=gid)\n"
        "t.join(5)\n"
        "assert not [m for m in sys.modules if m.split('.')[:2] == ['vaf', 'harness']]\n"
        "print('CONFIRM_OK', box.get('answer'))\n"
    )
    assert result.returncode == 0, f"stdout: {result.stdout}\nstderr: {result.stderr}"
    assert "CONFIRM_OK allow_once" in result.stdout


# What an embedded turn must not load: the server extra, VAF's product package (its web layer
# and desktop shell) and its other product shells. Prefix-matched, so the package covers every
# module in it.
_TURN_MUST_NOT_LOAD = ("fastapi", "uvicorn", "starlette", "vaf.harness", "vaf.api", "vaf.tray",
                       "vaf.main", "vaf.cli")


def test_an_agent_turn_runs_on_base_only(tmp_path):
    """Two whole `Agent.run` turns, with a scripted model and no network, run on the base
    install and without VAF's product: every extras-only package, starlette, `vaf.harness`,
    `vaf.api`, `vaf.cli` and VAF's other product shells are blocked, and none of them was even
    tried (a recorder notes every import attempt, so an optional import that swallowed the
    refusal is caught too). The second turn is what an interface is built on: a tool of the
    embedder's, the question before it answered by the embedder's responder, and the events.
    The static scan of tests/test_engine_upward_calls_ratchet.py reads the imports; this runs
    them, so a name put together at run time is seen as well. MUTATION: `import
    vaf.harness.web_interface` at the top of vaf/core/agent_events.py, a lazy `import
    vaf.api.whatsapp_bridge` in `Agent.run`, or `importlib.import_module("vaf" + ".harness")` in
    a try block of the confirmation gate - red."""
    result = _run_with_blocker(
        "import os, sys\n"
        f"_WATCHED = {_TURN_MUST_NOT_LOAD!r}\n"
        "tried = set()\n"
        "\n"
        "class _Recorder:\n"
        "    def find_spec(self, fullname, path=None, target=None):\n"
        "        if any(fullname == w or fullname.startswith(w + '.') for w in _WATCHED):\n"
        "            tried.add(fullname)\n"
        "            raise ModuleNotFoundError(fullname + ' (blocked: the product)', name=fullname)\n"
        "        return None\n"
        "\n"
        "sys.meta_path.insert(0, _Recorder())\n"
        "import vaf\n"
        f"os.chdir({str(tmp_path)!r})\n"
        "agent = vaf.Agent(backend=vaf.ScriptedBackend(['scripted reply']))\n"
        "answer = agent.run('hi')\n"
        "assert 'scripted reply' in answer, answer\n"
        "\n"
        "class SendNote(vaf.BaseTool):\n"
        "    name, description, permission_level = 'send_note', 'Send a note.', 'dangerous'\n"
        "    parameters = {'type': 'object', 'properties': {'text': {'type': 'string'}}}\n"
        "    def run(self, text='', **kwargs):\n"
        "        return 'sent: ' + text\n"
        "\n"
        "call = vaf.ScriptedBackend.tool_call\n"
        "agent = vaf.Agent(backend=vaf.ScriptedBackend([\n"
        "    call('update_working_memory', {'plan': ['Send the note']}),\n"
        "    call('send_note', {'text': 'tea'}), 'done with it']))\n"
        "agent.add_tool(SendNote())\n"
        "asked, heard = [], []\n"
        "agent.set_confirmation_responder(\n"
        "    lambda tool, reason: asked.append(tool) or 'allow_once')\n"
        "agent.add_event_listener(lambda event: heard.append((event.type, event.data)))\n"
        "answer = agent.run('send it')\n"
        "assert 'done with it' in answer and asked == ['send_note'], (answer, asked)\n"
        "ends = [data for kind, data in heard if kind == 'tool_update' and data.get('subType') == 'end']\n"
        "assert [(e['name'], e['data']) for e in ends][-1:] == [('send_note', 'sent: tea')], heard\n"
        "kinds = {kind for kind, _data in heard}\n"
        "assert {'gate_required', 'gate_decision', 'tool_update', 'llm_end'} <= kinds, kinds\n"
        "loaded = sorted(m for m in sys.modules\n"
        "                if any(m == w or m.startswith(w + '.') for w in _WATCHED))\n"
        "print('LOADED=' + ','.join(loaded))\n"
        "print('TRIED=' + ','.join(sorted(tried)))\n"
        "print('TURN_OK')\n",
        forbidden=FORBIDDEN_MODULES + ("starlette",),
    )
    assert result.returncode == 0 and "TURN_OK" in result.stdout, (
        f"An embedded turn failed on the base install.\nstdout: {result.stdout[-3000:]}\n"
        f"stderr: {result.stderr[-3000:]}")
    report = {line.split("=", 1)[0]: line.split("=", 1)[1]
              for line in result.stdout.splitlines() if line.startswith(("LOADED=", "TRIED="))}
    assert report == {"LOADED": "", "TRIED": ""}, f"an embedded turn reached the web layer: {report}"


@pytest.mark.parametrize("uses_server, another_vaf, heard", [
    (True, False, ["Server|Stopping the model server: no other VAF uses it."]),
    (True, True, []),
    (False, True, []),
])
def test_the_end_of_an_embedding_program_prints_nothing(uses_server, another_vaf, heard):
    """docs/EMBEDDING.md: an agent you build prints nothing on your stdout. The end of the
    program included, which read the process table and printed the command lines it found, with
    their paths. The stop of the model server is an event a listener hears. The server and the
    process table are stand-ins. MUTATIONS in vaf/core/agent.py: print the process found in
    `_check_other_vaf_processes`, or print the stop in `_stop_unused_servers` - red."""
    result = _run_with_blocker(
        "import sys, types\n"
        "import psutil, vaf\n"
        "from vaf.core import agent as engine\n"
        "other = types.SimpleNamespace(info={'pid': 4242, 'ppid': 1, 'name': 'python3', 'cmdline':\n"
        "    ['/home/user/VAF/venv/bin/python', '-m', 'vaf.main', 'tray']})\n"
        f"psutil.process_iter = lambda *a, **k: iter([other] if {another_vaf} else [])\n"
        "class Manager:\n"
        "    def stop_server(self):\n"
        "        sys.stderr.write('STOPPED\\n')\n"
        "engine.ServerManager = Manager\n"
        "def hear(event):\n"
        "    if event.type == 'new_log' and event.data['entry']['source'] == 'Server':\n"
        "        e = event.data['entry']\n"
        "        sys.stderr.write('HEARD ' + e['source'] + '|' + e['message'] + '\\n')\n"
        "vaf.add_event_listener(hear)\n"
        "agent = vaf.Agent(backend=vaf.ScriptedBackend(['scripted reply']))\n"
        "print(agent.run('hi'))\n"
        "ours = engine._EXIT_AGENTS\n"
        "assert len(ours) == 1\n"
        f"ours[0].use_server = {uses_server}\n"
    )
    assert result.returncode == 0, f"stdout: {result.stdout}\nstderr: {result.stderr[-3000:]}"
    assert result.stdout == "scripted reply\n"
    lines = result.stderr.splitlines()
    assert [line[6:] for line in lines if line.startswith("HEARD ")] == heard
    assert lines.count("STOPPED") == len(heard)


def test_the_product_package_imports_nothing_heavy():
    """`vaf.harness` holds VAF's web server next to modules an embedder's process may touch
    (the live chat record) and one the terminal command reads before it knows whether the server
    extra is there (the test server for interface builders), so importing the package and these
    must not pull in the server extra. MUTATION: `import fastapi` in vaf/harness/__init__.py - red."""
    result = _run_with_blocker(
        "import sys\n"
        "import vaf.harness, vaf.harness.live_view, vaf.harness.ui_try\n"
        "loaded = sorted(m for m in sys.modules\n"
        "                if m.split('.')[0] in ('fastapi', 'starlette', 'uvicorn'))\n"
        "print('LOADED=' + ','.join(loaded))\n",
        forbidden=FORBIDDEN_MODULES + ("starlette",),
    )
    assert result.returncode == 0, f"stdout: {result.stdout}\nstderr: {result.stderr[-3000:]}"
    assert "LOADED=\n" in result.stdout, result.stdout


def test_cli_version_works_on_base_only():
    """`vaf --version` must exit 0 without any extras installed.

    Fences the CLI import chain (vaf.main and every command module it wires):
    a heavy dependency may only be imported lazily inside a command body, never
    at module level.
    """
    result = _run_with_blocker(
        "import sys\n"
        "sys.argv = ['vaf', '--version']\n"
        "import vaf.main\n"
        "try:\n"
        "    vaf.main.main()\n"
        "except SystemExit as e:\n"
        "    sys.exit(e.code or 0)\n",
        extra_env={"VAF_SKIP_DEP_CHECK": "1"},
    )
    assert result.returncode == 0, (
        "`vaf --version` broke on a slim install: a command module imports an "
        "extras-only package at module level.\n"
        f"stdout: {result.stdout}\nstderr: {result.stderr}"
    )


@pytest.mark.skipif(sys.version_info < (3, 11), reason="tomllib requires Python 3.11+")
def test_all_extra_references_every_other_extra():
    """The self-referential `all` extra must reference every other extra.

    pyproject.toml cannot compute a union like the old setup.py did, so `all`
    is written as vaf[extra1,extra2,...]; this guard keeps it complete when a
    new extra is added.
    """
    import tomllib

    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    extras = data["project"]["optional-dependencies"]
    others = sorted(name for name in extras if name != "all")
    all_spec = extras["all"]
    assert len(all_spec) == 1 and all_spec[0].startswith("vaf[") and all_spec[0].endswith("]"), (
        f"`all` must be the single self-referential requirement vaf[...]: {all_spec}"
    )
    referenced = sorted(all_spec[0][len("vaf["):-1].split(","))
    assert referenced == others, (
        f"`all` must reference every other extra exactly once.\n"
        f"referenced: {referenced}\nexpected:   {others}"
    )


# Runs in a child whose importer refuses every installed package that `pip install "vaf[server]"`
# would not have brought, worked out from the installed packages' own metadata, so a
# distribution's requirements count too and no list here can go stale.
_SERVER_EXTRA_ONLY = """\
import builtins, importlib.util, re, sys, tomllib
from importlib import metadata
from packaging.requirements import Requirement
from pathlib import Path

def _norm(name):
    return re.sub(r"[-_.]+", "-", name).lower()

project = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))["project"]
todo = [Requirement(line) for line in
        project["dependencies"] + project["optional-dependencies"]["server"]]
names, seen = set(), set()
while todo:
    wanted = todo.pop()
    key = (_norm(wanted.name), tuple(sorted(wanted.extras)))
    marker = wanted.marker
    if key in seen or (marker is not None and not marker.evaluate({"extra": ""})):
        continue
    seen.add(key)
    names.add(key[0])
    try:
        lines = metadata.requires(wanted.name) or []
    except metadata.PackageNotFoundError:
        continue
    for line in lines:
        inner = Requirement(line)
        if inner.marker is None or any(inner.marker.evaluate({"extra": extra})
                                       for extra in ("", *wanted.extras)):
            inner.marker = None
            todo.append(inner)
blocked = {top for top, owners in metadata.packages_distributions().items()
           if not any(_norm(owner) in names for owner in owners)}
blocked -= {"vaf", "pip", "setuptools", "pkg_resources", "_distutils_hack"}
# Two that another extra brings are blocked wherever they are installed.
for other in ("redis", "onnxruntime"):
    assert other in blocked or importlib.util.find_spec(other) is None, "nothing is blocked"

class _Blocker:
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split(".")[0] in blocked:
            raise ModuleNotFoundError("No module named %r (not in the server extra)" % fullname,
                                      name=fullname)
        return None

sys.meta_path.insert(0, _Blocker())

# A package VAF's own code imports has to be named by VAF. One that is only there because another
# package asks for it goes the day that package stops asking, and nothing here would notice.
named = {_norm(Requirement(line).name) for line in
         project["dependencies"] + project["optional-dependencies"]["server"]}
_WITH_ANOTHER = {"vaf", "pip", "setuptools", "pkg_resources",
                 "starlette"}  # what fastapi is built on: its own classes are starlette's
unnamed = {top for top, owners in metadata.packages_distributions().items()
           if top not in _WITH_ANOTHER
           and not any(_norm(owner) in named for owner in owners)}
_plain_import = builtins.__import__

def _import(name, globals=None, locals=None, fromlist=(), level=0):
    top = name.split(".")[0]
    if level == 0 and top in unnamed and str((globals or {}).get("__name__")).split(".")[0] == "vaf":
        raise ModuleNotFoundError("No module named %r (VAF imports it and does not name it)" % name, name=name)
    return _plain_import(name, globals, locals, fromlist, level)

builtins.__import__ = _import
"""


@pytest.mark.skipif(sys.version_info < (3, 11), reason="tomllib requires Python 3.11+")
def test_the_server_extra_mounts_every_route_group(tmp_path):
    """`pip install "vaf[server]"` promises VAF's web interface, so with only what that extra
    brings every route group mounts, the sign-in's among them, and the driver the account store
    is reached with can be loaded. A server that starts without them shows a sign-in page nobody
    can get past. MUTATION: take sqlalchemy, asyncpg, pgvector or numpy out of the `server`
    extra - red, numpy also while the installed pgvector still brings it along."""
    code = (
        "import os\n"
        f"os.chdir({str(tmp_path)!r})\n"
        "from vaf.harness import web_server\n"
        "missing = []\n"
        "for row in web_server.ROUTER_TABLE:\n"
        "    try:\n"
        "        importlib.import_module(row.module)\n"
        "    except ImportError as exc:\n"
        "        missing.append(row.label + ': ' + str(exc))\n"
        "assert not missing, missing\n"
        "paths = {route.path for route in importlib.import_module('vaf.api.auth_routes').router.routes}\n"
        "assert {'/api/auth/login', '/api/auth/me', '/api/auth/needs-setup'} <= paths, paths\n"
        "from sqlalchemy.ext.asyncio import create_async_engine\n"
        "from vaf.memory.database import normalize_async_dsn\n"
        "create_async_engine(normalize_async_dsn('postgresql://a:b@127.0.0.1/c'))\n"
        "print('ROUTES_OK')\n")
    env = dict(os.environ, HOME=str(tmp_path), USERPROFILE=str(tmp_path),
               PYTHONPATH=str(ROOT), VAF_SKIP_DEP_CHECK="1", PYTHONIOENCODING="utf-8",
               PYTHON_KEYRING_BACKEND="keyring.backends.fail.Keyring")
    result = subprocess.run([sys.executable, "-c", _SERVER_EXTRA_ONLY + code], cwd=str(ROOT),
                            env=env, capture_output=True, text=True, encoding="utf-8",
                            errors="replace", timeout=300)
    assert result.returncode == 0 and "ROUTES_OK" in result.stdout, (
        "The `server` extra does not carry what the web interface's routes import.\n"
        f"stdout: {result.stdout[-2000:]}\nstderr: {result.stderr[-3000:]}")


def test_wheel_invariants_for_bootstrap_gate():
    """Invariants the pip-install bootstrap gate in vaf/main.py relies on.

    The gate detects a source checkout by requirements.txt sitting one level
    above the package. That stays sound only while (a) requirements.txt never
    lives INSIDE the vaf package (a wheel would then ship it into
    site-packages) and (b) package discovery stays pinned to vaf* (nothing
    else leaks into the wheel).
    """
    assert not (ROOT / "vaf" / "requirements.txt").exists(), (
        "vaf/requirements.txt would ship in the wheel and falsely open the "
        "source-checkout gate in vaf.main.bootstrap()"
    )
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert 'include = ["vaf*"]' in pyproject, (
        "package discovery must stay pinned to vaf* (see "
        "[tool.setuptools.packages.find] in pyproject.toml)"
    )


def test_bootstrap_gate_skips_pip_install_layout(monkeypatch):
    """bootstrap() must return before probing anything on a pip-install layout.

    The gate detects a source checkout via requirements.txt one level above the
    package; a pip-installed VAF (site-packages) must never prompt for or
    auto-run pip. Simulated by pretending requirements.txt is absent.
    """
    import importlib.util

    import vaf.main as vaf_main

    monkeypatch.delenv("VAF_SKIP_DEP_CHECK", raising=False)

    probes = []
    monkeypatch.setattr(
        importlib.util, "find_spec", lambda *a, **k: probes.append(a) or None
    )
    real_exists = os.path.exists

    def fake_exists(path):
        if os.path.basename(str(path)) == "requirements.txt":
            return False
        return real_exists(path)

    monkeypatch.setattr(os.path, "exists", fake_exists)

    vaf_main.bootstrap()
    assert probes == [], (
        "bootstrap() must not probe dependencies when requirements.txt is absent "
        "next to the package (pip-install layout)"
    )


def test_the_blocked_desktop_set_is_what_a_server_leaves_out():
    """The desktop blocker hides exactly requirements.txt's own packages plus PyGObject,
    so the next desktop package added there is hidden here too. MUTATION: move qtpy into
    requirements-headless.txt - red."""
    from test_dependency_manifests_in_sync import _requirement_lines

    own = {name for src, name, _ in _requirement_lines() if src == "requirements.txt"}
    assert set(DESKTOP_MODULES) == own | {"pygobject"}


def test_the_headless_service_path_imports_without_the_desktop_packages():
    """What the server's unit runs (`vaf.main tray` under VAF_NATIVE_WRAPPER=1) and the
    lanes behind the web UI import with every desktop package hidden. MUTATION: a
    module-level `import webview` in vaf/harness/web_server.py, or `import
    speech_recognition` at the top of vaf/core/speech.py - red."""
    result = _run_with_blocker(
        "import vaf.main\n"
        "import vaf.tray\n"
        "assert vaf.tray.pystray is None, 'the headless tray must not load pystray'\n"
        "import vaf.harness.web_server\n"
        "import vaf.core.headless_runner\n"
        "import vaf.core.speech as speech\n"
        "assert speech._lazy_load_sr() is None, 'the terminal microphone must report absent'\n"
        "import vaf.core.voice_vad\n"
        "import vaf.core.speaker_id\n"
        "import vaf.core.speech_client\n"
        "import vaf.core.voice_agent\n"
        "print('HEADLESS_OK')\n",
        extra_env={"VAF_NATIVE_WRAPPER": "1", "VAF_SKIP_DEP_CHECK": "1"},
        forbidden=DESKTOP_FORBIDDEN,
    )
    assert result.returncode == 0 and "HEADLESS_OK" in result.stdout, (
        "The server's service path imports a desktop-only package.\n"
        f"stdout: {result.stdout}\nstderr: {result.stderr}"
    )


def test_a_server_without_the_desktop_packages_gets_no_dependency_prompt():
    """bootstrap() probes only packages a server installs, so with the desktop packages
    absent `vaf --version` says nothing about dependencies (in an SSH terminal it would
    otherwise ask, and a no ends the command). The dependency check really runs here: no
    VAF_SKIP_DEP_CHECK. MUTATION: put `"pystray": "pystray"` back into DEPENDENCIES - red."""
    env = {k: v for k, v in os.environ.items() if k != "VAF_SKIP_DEP_CHECK"}
    script = _BLOCKER_TEMPLATE.format(forbidden=DESKTOP_FORBIDDEN) + (
        "\nimport sys\n"
        "sys.argv = ['vaf', '--version']\n"
        "import vaf.main\n"
        "try:\n"
        "    vaf.main.main()\n"
        "except SystemExit as e:\n"
        "    sys.exit(e.code or 0)\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=300,
        cwd=str(ROOT), env=env,
    )
    assert result.returncode == 0, f"stdout: {result.stdout}\nstderr: {result.stderr}"
    assert "Dependency Check" not in result.stdout, result.stdout
