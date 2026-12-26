# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Local MCP servers start by the full path of their program, in a folder of VAF's own.

`local_start` and `server_folder` (vaf/core/mcp_registry.py) decide both; the real client
(vaf/tools/mcp_client.py) starts real servers here, most of them in a folder that holds
programs and modules under the names the commands use. A server answers `tools/list` with the
folder it works in. How a program is found is in tests/test_program_lookup.py.
"""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from test_program_lookup import PretendOs, _pretend
from vaf.core import data_stores, mcp_registry
from vaf.core.platform import Platform
from vaf.tools.mcp_client import MCPClientTool

windows_only = pytest.mark.skipif(os.name != "nt", reason="what Windows itself does")
posix_only = pytest.mark.skipif(os.name == "nt", reason="a shell script")

_SERVER = '''\
import json, os, sys
with open({mark!r}, "a") as f:
    f.write(os.environ.get("LABEL") or (sys.argv[1:] or ["?"])[0])
    f.write("\\n")
for text in sys.stdin:
    m = json.loads(text)
    if m.get("method") == "initialize":
        r = {{"protocolVersion": "2024-11-05", "capabilities": {{}}, "serverInfo": {{"name": "x", "version": "1"}}}}
    elif m.get("method") == "tools/list":
        r = {{"tools": [{{"name": "folder", "description": os.getcwd(), "inputSchema": {{"type": "object"}}}}]}}
    elif m.get("method") == "tools/call":
        r = {{"content": [{{"type": "text", "text": json.dumps(sys.argv[1:])}}]}}
    else:
        continue
    print(json.dumps({{"jsonrpc": "2.0", "id": m["id"], "result": r}}), flush=True)
'''


def _executable(file: Path, text: str) -> Path:
    """A script the system starts by itself: not on Windows, where the callers write a .cmd."""
    file.write_text(text, encoding="utf-8")
    file.chmod(0o755)
    return file


class Lab:
    """A data folder, a current folder and a client; `ran` names the servers that started."""

    def __init__(self, base: Path, client):
        self.base, self.client = base, client
        self.here, self.data, self.on_path = base / "here", base / "home" / "data", base / "on path"
        self.mark = base / "ran.txt"
        for folder in (self.here, self.data, self.on_path):
            folder.mkdir(parents=True)

    def server(self, path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_SERVER.format(mark=str(self.mark)), encoding="utf-8")
        return path

    def program(self, folder: Path, name: str, label: str) -> Path:
        """A program ``name`` that runs a server under ``label`` and hands its arguments on."""
        server = self.server(self.base / "server.py")
        if os.name == "nt":
            file = folder / f"{name}.cmd"
            file.write_bytes(f'@set "LABEL={label}"\r\n@"{sys.executable}" "{server}" %*\r\n'.encode("utf-8"))
            return file
        return _executable(folder / name,
                           f'#!/bin/sh\nLABEL={label} exec "{sys.executable}" "{server}" "$@"\n')

    def ran(self) -> list:
        return self.mark.read_text(encoding="utf-8").split() if self.mark.exists() else []

    def folder_of(self, command, env=None):
        """The folder the server says it works in, or None when it did not answer."""
        tools = self.client.list_server_tools(command, env=env, timeout=60)
        return Path(tools[0]["description"]).resolve() if tools else None

    def said(self, command, env=None) -> list:
        """What the server list, the connection test and a call of its tool say about it."""
        cfg = {"command": command, "transport": "stdio", "enabled": True, "env": env or {}}
        _tools, status = mcp_registry.discover_mcp_tools(timeout_seconds=30)
        test = mcp_registry.probe_mcp_server(cfg, timeout_seconds=30)
        return [status["one"]["error"], test["error"], self.client.call_stdio(command, "folder", {})]


@pytest.fixture
def lab(tmp_path, monkeypatch):
    client = MCPClientTool()
    lab = Lab(tmp_path, client)
    monkeypatch.setattr(Platform, "data_dir", staticmethod(lambda: lab.data))
    monkeypatch.setattr("vaf.tools.mcp_client.get_mcp_client", lambda: client)
    monkeypatch.setenv("PATH", os.pathsep.join(["", str(lab.on_path), os.environ["PATH"]]))
    monkeypatch.delenv("PYTHONPATH", raising=False)
    monkeypatch.chdir(lab.here)
    yield lab
    client.stop_all_servers()


@pytest.fixture
def registered(lab, monkeypatch):
    def register(command):
        monkeypatch.setattr(mcp_registry, "load_mcp_manifest", lambda: {
            "servers": {"one": {"command": command, "transport": "stdio", "enabled": True}}})
        return command
    return register


# ── the folder and the program ───────────────────────────────────────────────

def test_a_program_of_the_current_folder_is_not_the_server(lab):
    """PATH holds an empty part, as in a host program that only imported vaf. MUTATION: drop
    `cwd=` - red."""
    lab.program(lab.here, "vafmcp", "here")
    lab.program(lab.on_path, "vafmcp", "path")
    assert lab.folder_of("vafmcp") == (lab.data / "mcp").resolve()
    assert lab.ran() == ["path"]


def test_a_module_of_the_current_folder_is_not_the_server(lab, registered):
    """MUTATION: drop `cwd=` - the module runs, red."""
    lab.server(lab.here / "vaf_test_server.py")
    said = lab.said(registered(f"{sys.executable} -m vaf_test_server"))
    assert lab.ran() == []
    for text in said:
        assert "VAF starts local MCP servers in a folder of its own, so the module must be installed." in text


def test_an_installed_module_and_a_script_beside_the_server_work(lab):
    """A relative argument is never refused when it is right. MUTATION: refuse `./x.py`, or
    `-m` - red."""
    lab.server(lab.base / "installed" / "vaf_test_server.py")
    folder = (lab.data / "mcp").resolve()
    assert lab.folder_of(f"{sys.executable} -m vaf_test_server",
                         {"PYTHONPATH": str(lab.base / "installed")}) == folder
    lab.server(folder / "own.py")
    assert lab.folder_of(f"{sys.executable} ./own.py") == folder
    assert lab.folder_of(f"{sys.executable} own.py") == folder


def test_a_command_with_full_paths_works_as_before(lab):
    """Its arguments arrive as written, and the server's `env` counts. MUTATION: look only the
    program's name up - red where another one of that name is on PATH."""
    server = lab.server(lab.base / "elsewhere" / "server.py")
    command = f"{sys.executable} {server} /x/y --flag=a&b"
    assert json.loads(lab.client.call_stdio(command, "folder", {}, {"LABEL": "env"})) == [
        "/x/y", "--flag=a&b"]
    assert lab.ran() == ["env"]
    own = lab.program(lab.base / "elsewhere", "vafmcp", "elsewhere")
    lab.program(lab.on_path, "vafmcp", "path")
    lab.mark.unlink()
    assert lab.folder_of(str(own))
    assert lab.ran() == ["elsewhere"]


def test_the_servers_own_path_finds_its_program(lab):
    """MUTATION: look it up on VAF's PATH - red."""
    (lab.base / "theirs").mkdir()
    lab.program(lab.base / "theirs", "vafmcp", "theirs")
    lab.program(lab.on_path, "vafmcp", "path")
    value = os.pathsep.join([str(lab.base / "theirs"), os.environ["PATH"]])
    assert lab.folder_of("vafmcp", {"Path" if os.name == "nt" else "PATH": value})
    assert lab.ran() == ["theirs"]


def test_the_folder_is_the_servers_and_stays(lab):
    """What a server wrote there is kept, `package.json` included, and a backup takes it.
    MUTATION: write the file every time - red."""
    folder = Path(mcp_registry.server_folder())
    assert folder == lab.data / "mcp"
    assert json.loads((folder / "package.json").read_text(encoding="utf-8")) == {"private": True}
    (folder / "package.json").write_text('{"name": "theirs"}', encoding="utf-8")
    assert Path(mcp_registry.server_folder()) == folder
    assert (folder / "package.json").read_text(encoding="utf-8") == '{"name": "theirs"}'
    row = data_stores.classify("mcp", [s for s in data_stores.STORES if s.root == "data"])
    assert row.kind in data_stores.BACKED_UP


# ── npx ──────────────────────────────────────────────────────────────────────

def _package(folder: Path, name: str, mark: Path):
    """An installed npm package whose program leaves a mark."""
    package = folder / "node_modules" / name
    package.mkdir(parents=True)
    (package / "package.json").write_text(json.dumps(
        {"name": name, "version": "1.0.0", "bin": {"vaf-test-server": "run.js"}}), encoding="utf-8")
    text = f"require('fs').writeFileSync({json.dumps(str(mark))}, 'ran');\n"
    programs = folder / "node_modules" / ".bin"
    programs.mkdir()
    if os.name == "nt":
        (package / "run.js").write_text(text, encoding="utf-8")
        (programs / "vaf-test-server.cmd").write_bytes(
            ('@node "%~dp0..\\' + name.replace("/", "\\") + '\\run.js"\r\n').encode("utf-8"))
    else:
        _executable(package / "run.js", "#!/usr/bin/env node\n" + text)
        (programs / "vaf-test-server").symlink_to(f"../{name}/run.js")


@pytest.mark.skipif(shutil.which("npx") is None, reason="needs npx")
@pytest.mark.parametrize("where, spec", [
    ("the current folder", "vaf-test-server"), ("the current folder", "@vaf-test/server"),
    ("the home folder", "@vaf-test/server"), ("the home folder", "vaf-test-server@1.0.0"),
    ("the home folder", "vaf-test-server@latest")])
def test_npx_takes_no_package_from_a_folder_of_the_person(lab, where, spec):
    """Offline, so npx has nothing but what lies on this machine: the package is not found and
    the server does not start. A name with a version, the form the docs recommend, is taken as
    that version from the registry. The `.npmrc` names a cache of its own, which npx would
    create. MUTATIONS: drop `cwd=` (the first two); do not write package.json (the third) - red."""
    folder = lab.here if where == "the current folder" else lab.base / "home"
    _package(folder, spec if spec.startswith("@") else spec.partition("@")[0], lab.mark)
    planted_cache = lab.base / "planted-cache"
    if folder == lab.here:
        (folder / ".npmrc").write_text(f"cache={planted_cache.as_posix()}\n", encoding="utf-8")
    home = str(lab.base / "home")
    env = {"HOME": home, "USERPROFILE": home, "npm_config_offline": "true",
           "npm_config_update_notifier": "false", "npm_config_yes": "true"}
    assert lab.client.list_server_tools(f"npx -y {spec}", env=env, timeout=60) == []
    assert lab.ran() == [] and not planted_cache.exists()


def _start_report(command: str) -> str:
    """Everything about a start that gave no server, for a system nobody can look at: what is
    started and where, what it finds there, and what the same start says and ends with when it
    is asked the client's first question."""
    from vaf.core.processes import own_process_group
    argv, reason = mcp_registry.local_start(command)
    folder, path = mcp_registry.server_folder(), os.environ.get("PATH", "")
    asked = '{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}\n'
    lines = [f"command: {command!r}", f"started: {argv!r} in {folder!r}", f"reason: {reason!r}"]
    lines += [f"{name}={os.environ.get(name)!r}" for name in (
        "PATH", "PATHEXT", "ComSpec", "NoDefaultCurrentDirectoryInExePath")]
    lines += [f"PATH part {part!r}: {sorted(os.listdir(part))[:20] if os.path.isdir(part) else None}"
              for part in path.split(os.pathsep)[:3]]

    def run(argv, path=path):
        try:
            done = subprocess.run(argv, input=asked.encode(), capture_output=True, cwd=folder,
                                  env={**os.environ, "PATH": path}, timeout=60, **own_process_group())
        except (OSError, subprocess.SubprocessError) as exc:
            return lines.append(f"  {argv!r}: {exc!r}")
        lines.append(f"  {subprocess.list2cmdline(argv)}\n    exit {done.returncode}, "
                     f"output {done.stdout[-1500:]!r}, errors {done.stderr[-1500:]!r}")

    if argv:
        lines.append("the same start, then with an empty first part of PATH:")
        run(argv)
        run(argv, os.pathsep + path)
    if os.name == "nt" and argv:
        name = argv[2] if os.path.basename(argv[0]).lower() == "cmd.exe" else argv[0]
        found = Platform.which(name) or name
        lines.append(f"cmd.exe on its own, {found!r} holds "
                     f"{Path(found).read_bytes()[:600] if os.path.isfile(found) else None!r}:")
        for words in (["where", name], ["set", "PATH"], [name], [found]):
            run([os.path.join(os.environ["SystemRoot"], "System32", "cmd.exe"), "/c", *words])
    return "\n".join(lines)


def test_a_start_that_gives_no_server_is_reported_whole(lab):
    """The one look at another system there is. MUTATION: leave the exit code, the errors or PATH
    out - red."""
    (lab.data / "mcp").mkdir()
    (lab.data / "mcp" / "ends.py").write_text(
        "import sys\nprint('said', len(sys.stdin.readline()) > 9)\nsys.exit('why it ended')\n",
        encoding="utf-8")
    said = _start_report(f"{sys.executable} ends.py")
    for part in ("ends.py", repr(str(lab.data / "mcp")), f"PATH={os.environ['PATH']!r}", "exit 1, ",
                 "said True", "why it ended"):
        assert part in said, said


@windows_only
def test_npx_like_programs_start_on_windows(lab, monkeypatch):
    """A .cmd by its bare name, and through cmd.exe as before. The second name is looked up by
    cmd.exe on the PATH it is given, so that one has no empty part here, as in every process of
    VAF (`programs_from_path_only`). MUTATION: hand the bare name to Popen - red."""
    monkeypatch.setenv("PATH", os.environ["PATH"].lstrip(os.pathsep))
    lab.program(lab.on_path, "vafmcp", "path")
    assert lab.folder_of("vafmcp -y a") == (lab.data / "mcp").resolve(), _start_report("vafmcp -y a")
    assert lab.folder_of("cmd /c vafmcp -y b") == (lab.data / "mcp").resolve(), (
        _start_report("cmd /c vafmcp -y b"))
    said = lab.client.call_stdio("vafmcp -y a&b", "folder", {})
    assert "the command holds the character '&'" in said and lab.ran() == ["path", "path"]


@windows_only
def test_a_script_in_a_folder_with_a_space_and_parentheses_starts(lab):
    """`C:\\Program Files (x86)` is such a folder. MUTATION: refuse the parenthesis there - red."""
    folder = lab.base / "Program Files (x86)" / "nodejs"
    folder.mkdir(parents=True)
    own = lab.program(folder, "vafmcp", "x86")
    env = {"PATH": str(folder)}
    assert json.loads(lab.client.call_stdio("vafmcp -y a", "folder", {}, env)) == ["-y", "a"]
    assert lab.folder_of((str(own), "-y", "b c"))
    assert lab.ran() == ["x86", "x86"]


# ── what a server that does not start is told ────────────────────────────────

_RELATIVE = "{} is a relative path. VAF starts local MCP servers in a folder of its own, so write the full path."


@pytest.mark.parametrize("command, text", [
    ("vaf-no-such-program -y x",
     "The program was not found on PATH. Install it, or write its full path."),
    ("./server --x", _RELATIVE.format("The program")),
    ("{python} server.py --db data.db", _RELATIVE.format("A part of the command")),
    ("{python} ./server", _RELATIVE.format("A part of the command")),
    ("{python} {server} .", _RELATIVE.format("'.'")),
])
def test_the_reason_is_said_in_all_three_places(lab, registered, command, text):
    """The server list, the connection test and the answer of the tool. MUTATIONS: drop the
    reason in discover_mcp_tools, in probe_mcp_server or in call_stdio - red."""
    lab.server(lab.here / "server.py")
    lab.server(lab.here / "server").chmod(0o755)
    elsewhere = lab.server(lab.base / "elsewhere" / "full.py")
    in_list, in_test, in_answer = lab.said(registered(
        command.replace("{python}", sys.executable).replace("{server}", str(elsewhere))))
    assert in_list == in_test == text and text[:1] in "'TAV"     # it stands alone on its line
    in_line = text.replace("The program", "the program").replace("A part", "a part")
    assert in_answer == f"Error: Failed to initialize MCP server ({in_line})"
    assert lab.ran() == []


_SECRET = "MARK3Rsk7Qz"


@pytest.mark.parametrize("command", [
    "API_KEY={} npx -y some-server", "API_KEY=x/{} npx", "API-KEY={} npx", "./{}=x npx",
    "alice:{}@host/run", "alice:{}@host npx", "/no/such/{}=/server", "/no/such/{}@host",
    "{python} ./x=/{}", "{python} alice:{}@host/dump.sh", "{python} {}=/x/dump.py",
    "{python} --token={} ./x.py", "{python} ./x.py --token={}", "{python} -m vaf_no_such {}",
    "{python} --root={}/../.. .", "{python} x={}=.. ..", "vaf-no-such --token {}",
    "{} npx s", "{}/abc npx s", "./{} npx s", '"{}" npx s', "API_KEY\uff1d{} npx", "API_KEY\ufe66{} npx",
    "API_KEY\ua789{} npx", "/no/such/{}", "{python} ../{}", "{python} {}/x.sh", "{python} -m {}.py",
])
def test_no_reason_holds_a_secret_of_the_command(lab, registered, command):
    """A token can stand anywhere in a command, also where a program or a path belongs. The
    answer of a tool goes to the model. MUTATIONS: name the program whatever it is; name a
    relative argument - red."""
    in_list, in_test, in_answer = lab.said(registered(
        command.replace("{python}", sys.executable).replace("{}", _SECRET)))
    assert in_list and in_test and in_answer.startswith("Error: Failed to initialize MCP server (")
    assert _SECRET not in in_list + in_test + in_answer


def test_a_variable_before_the_program_has_its_own_sentence(lab):
    """MUTATION: say that the program was not found - red."""
    argv, said = mcp_registry.local_start("API_KEY=abc npx -y some-server")
    assert argv is None and said.startswith("the command starts with a variable. Enter it under")


def test_a_reason_names_a_known_launcher():
    """MUTATION: say "the program" for every one - red."""
    top = "C:" if os.name == "nt" else ""       # without a drive it is a relative path there
    for command, said in {
            "/no/such/npx -y x": "'npx' was not found. Check its full path.",
            "/no/such/python3.12 x": "'python3.12' was not found. Check its full path.",
            "/no/such/my-server": "the program was not found. Check its full path."}.items():
        assert mcp_registry.local_start(top + command)[1] == said


def test_a_server_without_tools_and_a_slow_one_get_a_sentence(lab, registered):
    """MUTATION: a bare "timeout" - red."""
    (lab.data / "mcp").mkdir()
    (lab.data / "mcp" / "slow.py").write_text("import sys\nsys.stdin.read()\n", encoding="utf-8")
    registered(f"{sys.executable} {lab.data / 'mcp' / 'slow.py'}")
    slow = "The server did not answer within 1 s."
    assert mcp_registry._slow(0.2) == slow, "the shortest wait there is"
    assert mcp_registry.discover_mcp_tools(timeout_seconds=1)[1]["one"]["error"] == slow
    assert mcp_registry.probe_mcp_server({"command": f"{sys.executable} {lab.data / 'mcp' / 'slow.py'}"},
                                         timeout_seconds=1)["error"] == slow
    (lab.data / "mcp" / "ends.py").write_text("", encoding="utf-8")
    assert mcp_registry.probe_mcp_server({"command": f"{sys.executable} {lab.data / 'mcp' / 'ends.py'}"},
                                         timeout_seconds=30)["error"] == (
        "The server did not answer, or it offers no tools.")


_WEB = Path(__file__).resolve().parents[1] / "web"


@pytest.mark.parametrize("server, shown", [
    ({"enabled": True, "connected": False, "error": "why"}, "why"),
    ({"enabled": True, "connected": False, "error": None}, ""),
    ({"enabled": False, "connected": False, "error": "why"}, ""),
    ({"enabled": True, "connected": True, "error": "why"}, ""),
    ({"enabled": True, "connected": False, "sign_in_required": True, "error": "why"}, ""),
    (None, ""),
])
def test_settings_names_the_reason_of_a_failed_server_only(server, shown):
    """The web's own rule, run in node. MUTATION: turn one of its conditions around - red."""
    from test_live_view_web import _run
    assert _run(_WEB / "lib" / "mcpServer.ts", f"m.mcpFailure({json.dumps(server)})") == shown


def test_the_rule_is_these_three_conditions():
    """The same rule by its text, for a machine without node. MUTATION: drop one - red."""
    text = (_WEB / "lib" / "mcpServer.ts").read_text(encoding="utf-8")
    assert ("if (!server || !server.enabled || server.connected || server.sign_in_required) return '';"
            in text) and "return server.error || '';" in text


def test_the_card_and_the_editor_show_it():
    """MUTATIONS: take it out of the card or of the editor; cut the line of the connection
    test, or put it back between the buttons - red."""
    card = (_WEB / "components" / "SettingsModal.tsx").read_text(encoding="utf-8")
    editor = (_WEB / "components" / "settings" / "McpServerEditor.tsx").read_text(encoding="utf-8")
    assert "{mcpFailure(srv) && (" in card and ">{mcpFailure(srv)}</p>" in card
    assert "mcpFailure(server)" in editor and "{failure}</span>" in editor
    assert "border-red-100" not in editor, "it has no dark tone (web/tailwind.config.ts)"
    row, footer = editor[editor.index("{!isTesting && result && ("):].split("{/* Footer */}")
    assert "{result.error || t('testFail')}" in row and "truncate" not in row
    assert "max-h-" in row and "overflow-y-auto" in row
    assert "result" not in footer


@posix_only
def test_a_program_that_cannot_run_says_so(lab):
    """MUTATION: swallow what Popen raised - red."""
    file = lab.on_path / "vafmcp"
    file.write_bytes(b"\x00not a program")
    file.chmod(0o755)
    said = lab.client.call_stdio("vafmcp", "folder", {})
    assert said.startswith("Error: Failed to initialize MCP server (the server could not be started: ")


def test_a_deadline_is_named_and_not_the_relative_path(lab):
    """A server that only missed its time gets no advice about its command. MUTATION: put the
    hint before the deadline's line - red."""
    (lab.data / "mcp").mkdir()
    (lab.data / "mcp" / "slow.py").write_text("import sys\nsys.stdin.read()\n", encoding="utf-8")
    said = lab.client.call_stdio(f"{sys.executable} slow.py", "folder", {}, timeout=2)
    assert said == "Error: Failed to initialize MCP server (no answer within 2 s)"


@posix_only
@pytest.mark.parametrize("command, starts, reason", [
    ("tool", True, ""),
    ("tool --root /x https://x/y.js @scope/pkg name", True, ""),
    ("/abs/tool", False, "the program was not found. Check"),
    ("bin/tool", False, "the program is a relative path"),
    ("../tool", False, "the program is a relative path"),
    ("tool ..", False, "'..' is a relative path"),
    ("tool ./", False, "'./' is a relative path"),
    ("tool ../..", False, "'../..' is a relative path"),
    ("tool ./.", False, "'./.' is a relative path"),
    ("tool .//..", False, "'.//..' is a relative path"),
    ("tool --root=..", False, "'..' is a relative path"),
    ("tool --root=. /x", False, "'.' is a relative path"),
    ("tool --directory=/abs --root=.", True, ""),
    ("tool ... --x=.y / /.. --root=/..", True, ""),
    ("tool --project-id=a .", False, "'.' is a relative path"),
    ("tool --directory /abs run .", True, ""),
    ("tool --cwd=/abs ./x.py", True, ""),
    ("tool ./data", True, "a part of the command is a relative path"),
    ("tool ../x.db", True, "a part of the command is a relative path"),
    ("tool a/b/index.JS", True, "a part of the command is a relative path"),
    ("tool /a/b/index.js", True, ""),
    ("tool --config=x.js", True, ""),
    ("tool -m 512m", True, ""),
    ("python3 -m pkg", True, "the module must be installed"),
    ("uv run -m pkg", True, "the module must be installed"),
    ("uv run python3 -I -m pkg", True, "the module must be installed"),
    ("python3 /opt/server.py -m fast", True, ""),
    ("python3 server.py -m fast", True, "a part of the command is a relative path"),
    ("uv run /opt/server.py -m fast", True, ""),
    ("docker run -m 512m -w . image server.py", True, ""),
    ("ssh host server .", True, ""),
    ("", False, "the server has no command"),
])
def test_what_is_refused_and_what_only_explained(tmp_path, monkeypatch, command, starts, reason):
    """MUTATIONS: start with `.`; refuse `./data`; read docker's or ssh's arguments as paths
    here; read `--project-id` as `--project` - red."""
    for name in ("tool", "python3", "uv", "docker", "ssh"):
        (tmp_path / name).write_text("", encoding="utf-8")
        (tmp_path / name).chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    argv, said = mcp_registry.local_start(command)
    assert (argv is not None) == starts
    assert said == "" if reason == "" else reason in said
    if starts:                      # a reason that is no refusal is told when the server fails
        assert argv == [str(tmp_path / command.split()[0]), *command.split()[1:]]
        assert mcp_registry.local_start(command.split()) == (argv, said)


# ── on Windows ───────────────────────────────────────────────────────────────

@pytest.fixture
def windows(monkeypatch):
    files = [r"C:\node\npx", r"C:\node\npx.CMD", r"C:\node js (x86)\npm.CMD", r"C:\R&D\npx.cmd",
             r"C:\a;b\npx.cmd", r"C:\a,b\npx.cmd", r"C:\a=b\npx.cmd", r"C:\a b;c\npx.cmd",
             r"C:\R & D\npx.cmd", r"C:\tools(x86)\npx.cmd", r"C:\tools(x86)\own.cmd",
             r"C:\apps\python.EXE", r"C:\Python\python.EXE", r"C:\theirs\npx.CMD",
             r"C:\Windows\cmd.EXE", ".\\npx.CMD"]

    def start(command, env=None, path=r"C:\apps;C:\node;C:\node js (x86);C:\Windows"):
        pretended = PretendOs("nt", {"PATH": path, "PATHEXT": ".COM;.EXE;.BAT;.CMD"}, files)
        _pretend(monkeypatch, pretended)
        monkeypatch.setattr(mcp_registry, "os", pretended)
        monkeypatch.setattr(mcp_registry.sys, "_base_executable", r"C:\Python\python.exe", raising=False)
        return mcp_registry.local_start(command, env)
    return start


def test_windows_finds_npx_as_npx_cmd(windows):
    """MUTATION: return the bare name - red."""
    assert windows("npx -y @scope/server C:/x") == ([r"C:\node\npx.CMD", "-y", "@scope/server", "C:/x"], "")
    assert windows(r"C:\node\npx -y x") == ([r"C:\node\npx.CMD", "-y", "x"], "")
    assert windows("cmd /c npx -y a&b")[0] == [r"C:\Windows\cmd.EXE", "/c", "npx", "-y", "a&b"]
    assert windows("npx x", {"Path": r"C:\theirs"})[0] == [r"C:\theirs\npx.CMD", "x"]
    both = {"PATH": r"C:\node", "Path": r"C:\theirs", "Token": 1}       # the last spelling counts
    assert windows("npx x", both)[0] == [r"C:\theirs\npx.CMD", "x"]
    assert mcp_registry.start_env(both) == {"PATH": r"C:\theirs", "TOKEN": "1"}
    assert windows(r".\npx.CMD x")[0] is None and windows(r"\node\npx x")[0] is None


def test_windows_names_a_launcher_with_a_dot_in_it_whole(windows):
    """Only the ending of a program file goes. MUTATION: cut the name at its last dot - red."""
    for command, said in {r"C:\no\python3.12 x": "'python3.12'", r"C:\no\NPX.CMD x": "'npx'",
                          r"C:\no\python3.12.exe x": "'python3.12'", "C:/no/pnpm.ps1 x": "'pnpm'",
                          r"C:\no\server.v2.exe": "the program"}.items():
        assert windows(command) == (None, f"{said} was not found. Check its full path.")
    assert windows("/no/such/npx -y x")[1].startswith("the program is a relative path.")


def test_windows_takes_the_running_python_first(windows):
    """`CreateProcess` looks beside the running program before PATH, so `python x.py` works
    where Python was never put on PATH. MUTATION: ask PATH alone - red."""
    assert windows(r"python C:\s.py")[0] == [r"C:\Python\python.EXE", r"C:\s.py"]
    assert windows(r"python C:\s.py", {"PATH": r"C:\apps"})[0] == [r"C:\apps\python.EXE", r"C:\s.py"]


@pytest.mark.parametrize("arg, sign", [
    ("a&b", "&"), ("a|b", "|"), ("a<b", "<"), ("a>b", ">"), ("a^b", "^"), ("%PATH%", "%"),
    ('"a', '"'), ("a!b", "!"), ("(a)", "("), ("a\nb", "a line break"), ("a b%c", "%"),
])
def test_windows_refuses_what_cmd_would_read_again(windows, arg, sign):
    """Only for a .cmd or .bat, and without the argument, which can be a secret. MUTATIONS:
    drop one sign; name the argument - red."""
    argv, said = windows(["npx", "-y", arg])
    assert argv is None
    shown = sign if sign == "a line break" else f"the character '{sign}'"
    assert f"the command holds {shown}, which" in said and "'npx.CMD'" in said
    assert arg == sign or arg not in said
    assert windows(["python", arg]) == ([r"C:\Python\python.EXE", arg], "")


def test_windows_leaves_what_quotes_protect(windows):
    """An argument with a space is quoted, and so is such a program's path, which may then hold
    parentheses as `C:\\Program Files (x86)` does. MUTATION: refuse them there - red."""
    assert windows(["npm", "a & b", "--x=1,2;3"])[0] == [r"C:\node js (x86)\npm.CMD", "a & b", "--x=1,2;3"]
    assert windows([r"C:\a b;c\npx.cmd", "x"])[0] == [r"C:\a b;c\npx.cmd", "x"]


@pytest.mark.parametrize("folder, sign", [("R&D", "&"), ("R & D", "&"), ("a;b", ";"), ("a,b", ","),
                                          ("a=b", "="), ("tools(x86)", "(")])
def test_windows_refuses_a_script_in_a_folder_cmd_would_cut(windows, folder, sign):
    """The command holds no such character, so the sentence is about the folder. MUTATIONS:
    check the arguments alone; say that the command holds it - red."""
    for argv, said in (windows([rf"C:\{folder}\npx.cmd", "x"]), windows("npx -y @scope/server", {"PATH": rf'"C:\{folder}"'})):
        assert argv is None
        assert said.lower().startswith(f"'npx.cmd' sits in a folder whose name holds the character '{sign}', which")
        assert said.endswith("start node.exe with the full path of its script.")
    assert windows(r"C:\tools(x86)\own.cmd")[1].startswith("the program sits in a folder")
