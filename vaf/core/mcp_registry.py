# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""
MCP server registry — discover the tools of configured MCP servers and expose each one as a native
VAF tool (a dynamically-built BaseTool named ``mcp_<server>_<tool>``).

Servers are declared in a hot-reloadable manifest ``mcp_servers.json`` (manifest style, mirroring
vaf/core/custom_tools_registry.py — not config.py, which is for core/sacred settings):

    {
      "servers": {
        "filesystem": {
          "command": "npx -y @modelcontextprotocol/server-filesystem /some/path",
          "transport": "stdio",          # stdio (default) | http (Streamable HTTP) | sse
          "enabled": true,
          "permission_level": "write",    # default "write" (plan-gated, automation-safe);
                                          # "dangerous" forces a confirmation prompt; "read" = no gate
          "url": "",                      # only for http/sse
          "auth": "",                     # "oauth": every account signs in on its own (http/sse)
          "oauth_client_id": ""           # a client registered at the service by hand (optional)
        }
      }
    }

Secrets are not kept here: a local server's `env` values, a remote server's access token, the
secret of a hand-registered client and every account's sign-in live in the encrypted key ring
(vaf/core/mcp_secrets.py; the sign-in flow is vaf/core/mcp_oauth.py). A value written into this
file by hand is moved there the next time the file is loaded; the file keeps the env NAMES.

A local server is started by the full path of its program and in a folder of VAF's own
(`local_start`, `server_folder`), so nothing in the folder VAF was started in decides what runs.

Discovery is eager + parallel with a per-batch deadline: a server that is slow / hung / misconfigured
is terminated and skipped — it never blocks VAF startup (same discipline as the bootstrap fix).
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

logger = logging.getLogger(__name__)


# ── Manifest location + I/O (mirrors custom_tools_registry) ──────────────────────────────────────

def get_mcp_manifest_path() -> Path:
    """Path to mcp_servers.json (created lazily next to the custom-tools data)."""
    from vaf.core.platform import Platform
    directory = Platform.data_dir()
    directory.mkdir(parents=True, exist_ok=True)
    return directory / "mcp_servers.json"


# Serialises every read-modify-write of the manifest and its secrets within this process: the
# moving of a secret out of the file on load, `upsert_server` and `remove_server`. Discovery and
# the connection test load on worker threads, so without it a load that moves a secret could
# write back an older snapshot over a Settings save made meanwhile. Reentrant, because a save
# loads the manifest itself. It does not decide where a token may go: another VAF process does
# not take it, which is why a token carries its own address (`stored_token`). A save holds it
# only for the file and the key ring: its checks (the DNS lookup of a remote address included)
# run before it is taken, and the closing of sessions (up to 10 s each) after it is released,
# so a load waits for local writes only.
_manifest_lock = threading.RLock()


@contextlib.contextmanager
def _saving(closes: List[Any]):
    """`_manifest_lock` for a save, then the session closes the save queued under it
    (`forget_server`'s `deferred`), after the lock is released. The closes run also when
    the save raised after queueing them: the sign-in records are gone by then, and their
    sessions must not stay usable. Each close is tried; one that fails neither stops the
    others nor replaces the save's own error."""
    try:
        with _manifest_lock:
            yield
    finally:
        for close in closes:
            try:
                close()
            except Exception:  # noqa: BLE001 - closing is best effort
                pass


def load_mcp_manifest(*, to_write: bool = False) -> Dict[str, Any]:
    """Read mcp_servers.json. Returns {} on a missing or malformed file (fail-open, never raises).
    A secret found in the file is moved into the key ring and the file is saved without it,
    under `_manifest_lock`. `to_write`: whoever changes and writes it gets the error of a file
    that is there but refused now, because {} would replace every server."""
    with _manifest_lock:
        return _load_mcp_manifest(to_write)


def _load_mcp_manifest(to_write: bool = False) -> Dict[str, Any]:
    from vaf.core.secure_store import read_past_a_writer
    path = get_mcp_manifest_path()
    if not path.exists():
        return {}
    try:
        data = json.loads(read_past_a_writer(path))
    except FileNotFoundError:
        return {}
    except Exception as exc:
        if to_write and isinstance(exc, OSError):
            raise
        logger.error("mcp_registry: failed to read %s: %s", path, exc)
        return {}
    if not isinstance(data, dict):
        return {}
    servers = data.get("servers")
    for cfg in servers.values() if isinstance(servers, dict) else ():
        if isinstance(cfg, dict) and isinstance(cfg.get("url"), str):
            cfg["url"] = cfg["url"].strip()     # as Settings does; the file can be hand-written
    try:
        from vaf.core.mcp_secrets import move_manifest_secrets
        if move_manifest_secrets(data):
            save_mcp_manifest(data)
    except Exception as exc:  # noqa: BLE001 - the servers still load; the move is tried again
        logger.error("mcp_registry: could not move secrets out of %s: %s", path, exc)
    return data


def save_mcp_manifest(data: Dict[str, Any]) -> bool:
    """Atomically write the manifest (temp file + rename), like the custom-tools manifest.
    Never raises; False when the file could not be written (a caller that removes something
    else together with the entry, the server's secrets, must not do so then)."""
    path = get_mcp_manifest_path()
    tmp = path.with_suffix(".json.tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, ensure_ascii=False)
        tmp.replace(path)
        return True
    except Exception as exc:
        logger.error("mcp_registry: failed to write %s: %s", path, exc)
        try:
            tmp.unlink(missing_ok=True)
        except Exception:
            pass
        return False


REMOTE_TRANSPORTS = ("http", "sse")


def server_headers(server_name: str, server_cfg: Dict[str, Any]) -> Dict[str, str]:
    """What a remote server is sent with every request: the manifest's own (non-secret)
    `headers` and the access token from the key ring as `Authorization: Bearer`, when the token
    was stored for the address `server_cfg` names (`stored_token`). A server that signs every
    account in gets no fixed token: each session carries its account's own.

    This is the one place a registered server's token is put on a request (the registered
    tools, the raw `mcp_call`, discovery, the connection test), and code of an embedder's own
    that has to reach a registered server sends these headers."""
    from vaf.core.mcp_oauth import uses_sign_in
    from vaf.core.mcp_remote import bearer_headers
    headers = {str(k): str(v) for k, v in (server_cfg.get("headers") or {}).items()
               if str(k).lower() != "authorization"} if isinstance(server_cfg.get("headers"), dict) else {}
    if server_name and not uses_sign_in(server_cfg):
        headers.update(bearer_headers(stored_token(server_name, str(server_cfg.get("url") or ""))))
    return headers


def stored_token(name: str, url: str) -> str:
    """The stored access token of server `name`, when it may go to `url`; "" otherwise.

    A token is stored with the address it was stored for (`mcp_secrets.set_server_token`), in
    the same ring value, and goes only to that origin (`same_origin`: scheme, host and port).
    The `url` is the one the request goes to, so a tool built before the server moved, a
    discovery that loaded the manifest before a save, or another VAF process that read an older
    entry never sends the new token to the old address: whatever the order of the reads, the
    token and its address come from one read.

    A token stored before the address was kept with it (`server_token_record` gives no
    audience) goes to the current entry's origin, as it always did, and only while that entry
    is a remote server without a sign-in per account. The entry is read BEFORE the token is read
    again: every save writes the ring before the manifest and always writes the stored format,
    so a bare token read after the entry means no save changed the token between the two reads,
    and the entry is the one it was stored with. Never raises.

    Named boundary: that holds while every process that saves runs this release or newer. An
    older VAF still running (a web app not yet restarted after an update) saves a bare token,
    and a reader here may then pair it with the entry before or after that save. Such a process
    sends any token to the wrong address itself; the gap closes when it restarts."""
    from vaf.core.mcp_secrets import server_token_record
    target = str(url or "")
    token, audience = server_token_record(name)
    if not token:
        return ""
    if audience is not None:
        return token if same_origin(audience, target) else ""
    servers = (load_mcp_manifest() or {}).get("servers")
    entry = servers.get(name) if isinstance(servers, dict) else None
    token, audience = server_token_record(name)
    if not token:
        return ""
    if audience is not None:
        return token if same_origin(audience, target) else ""
    from vaf.core.mcp_oauth import uses_sign_in
    if (isinstance(entry, dict) and str(entry.get("transport", "stdio")) in REMOTE_TRANSPORTS
            and not uses_sign_in(entry) and same_origin(str(entry.get("url") or ""), target)):
        return token
    return ""


def same_origin(url_a: str, url_b: str) -> bool:
    """See vaf.network.egress.same_origin (the audience of a stored access token)."""
    from vaf.network.egress import same_origin as _same_origin
    return _same_origin(url_a, url_b)


def _addressable(cfg: Dict[str, Any]) -> bool:
    """A server entry that can be reached: a command for stdio, a URL for a remote one."""
    transport = str(cfg.get("transport", "stdio"))
    return bool(cfg.get("url")) if transport in REMOTE_TRANSPORTS else bool(cfg.get("command"))


def _safe(name: str) -> str:
    """Sanitize a server/tool name into a valid tool-name segment ([A-Za-z0-9_])."""
    s = re.sub(r"[^A-Za-z0-9_]", "_", str(name).strip())
    s = re.sub(r"_+", "_", s).strip("_")
    return s or "x"


# ── Starting a local server ──────────────────────────────────────────────────────────────────────

def server_folder() -> str:
    """The folder every local server is started in: VAF's own, never the one VAF was started in.

    npx, bunx, `uv run` and `python -m` take programs, modules and settings from the folder they
    run in. Its `package.json` makes npm take a scoped package from the registry, or from
    here, instead of from a `node_modules` in a folder above."""
    from vaf.core.platform import Platform
    folder = Platform.data_dir() / "mcp"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    marker = folder / "package.json"
    if not marker.exists():
        from vaf.core.secure_store import atomic_write_bytes
        atomic_write_bytes(marker, b'{"private": true}\n')
    return str(folder)


_RELATIVE = ("{} is a relative path. VAF starts local MCP servers in a folder of its own, so "
             "write the full path.")
_MODULE = ("VAF starts local MCP servers in a folder of its own, so the module must be "
           "installed.")
# A server told its folder this way does not work in the one it starts in.
_FOLDER_OPTIONS = frozenset({"--directory", "--cwd", "--prefix", "--project", "-C"})
_SCRIPT_ENDINGS = (".py", ".js", ".mjs", ".cjs", ".ts", ".sh", ".jar")
# The arguments of these name places on another system, not here.
_ELSEWHERE = frozenset({"docker", "podman", "nerdctl", "kubectl", "ssh", "wsl"})
_RUNS_MODULES = re.compile(r"(?:python|pypy)[\d.]*w?|py|uv")
# The programs a sentence may name; any other word can be a secret in the wrong place.
_LAUNCHERS = re.compile(r"(?:python|pypy)[\d.]*w?|py|uvx?|pipx|node|npm|npx|pnpm|pnpx|yarn|bunx?|"
                        r"deno|tsx|ts-node|java|dotnet|go|ruby|php|perl|docker|podman|nerdctl|"
                        r"kubectl|ssh|wsl|sh|bash|zsh|cmd|powershell|pwsh")
# What cmd.exe acts on in the line it runs a .cmd with: in an argument, in one that is quoted
# because it holds a space, and in the script's own path. A quoted path may hold a parenthesis,
# as `C:\Program Files (x86)` does; its other signs stay out, since scripts hand their own
# folder on without quotes. An unquoted one also ends at `,`, `;` and `=`.
_CMD_SPECIAL, _CMD_QUOTED = '&|<>^()%!"\r\n', '%!"\r\n'
_CMD_PATH, _CMD_QUOTED_PATH = _CMD_SPECIAL + ",;=", '&|<>^%!"\r\n'


def start_env(env: Optional[Dict[str, Any]]) -> Dict[str, str]:
    """A server's `env` as its process gets it. Windows reads names without regard to case and
    `os.environ` has them in capitals there, so `Path` replaces PATH; of two spellings the last
    one counts. The program is looked up on this PATH too (`local_start`)."""
    windows = os.name == "nt"
    return {str(k).upper() if windows else str(k): str(v) for k, v in (env or {}).items()}


def _program_name(program: str) -> str:
    """`npx` for `npx`, `/usr/bin/npx` and `C:\\nodejs\\npx.cmd`, and `python3.12` for itself."""
    name = os.path.basename(program)
    return re.sub(r"\.(?:exe|com|cmd|bat|ps1)$", "", name.lower()) if os.name == "nt" else name


def _named(program: str) -> str:
    """How a sentence calls a program: `'npx'` for a known launcher, else `the program`."""
    known = _LAUNCHERS.fullmatch(_program_name(program))
    return f"'{os.path.basename(program)}'" if known else "the program"


def _start_folder_in(arg: str) -> str:
    """The `.` or `../..` of an argument that is one, or whose value is (`--root=..`): the
    folder the server starts in, or one above it. "" for any other argument."""
    path = arg.partition("=")[2] or arg
    parts = re.split(r"[/\\]" if os.name == "nt" else "/", path)
    return path if parts[0] and all(part in ("", ".", "..") for part in parts) else ""


def _start_hint(argv: Sequence[str]) -> str:
    """Why a server started with these arguments may have failed: one of them is right only in
    some folder. "" when none is."""
    dots = ("./", "../", ".\\", "..\\") if os.name == "nt" else ("./", "../")
    modules = False     # an interpreter was named, and neither its script nor another word since
    for at, arg in enumerate(argv):
        if arg == "-m" and modules:
            return _MODULE
        if _RUNS_MODULES.fullmatch(_program_name(arg)):
            modules = True
        elif not arg.startswith("-") and arg != "run":
            modules = False
        if at and (arg.startswith(dots) or (not arg.startswith("-") and "://" not in arg
                                            and not os.path.isabs(arg)
                                            and arg.lower().endswith(_SCRIPT_ENDINGS))):
            return _RELATIVE.format("a part of the command")
    return ""


def local_start(command: Union[str, Sequence[str]],
                env: Optional[Dict[str, str]] = None) -> Tuple[Optional[List[str]], str]:
    """How the local server `command` is started in `server_folder()`: ``(argv, reason)``.

    `argv` names the program by its full path, looked up on the PATH of the server's own `env`
    when that sets one, or is None when the server cannot be started; `reason` then says why. A
    command that starts can carry a reason too: what to tell when it fails, never a refusal,
    because a relative argument can be right: the server's own files lie in that folder.

    The answer of a tool carries a reason to the model, and any word of a command can be a
    secret in the wrong place. So a reason names a known launcher (`_named`) and dots, no other
    word. A first word with `=` is a variable written the way a shell takes it.

    On Windows a program can be a .cmd or .bat (npx is one). cmd.exe runs it and reads the line
    once more, so a character it acts on is refused rather than quoted: such a file passes its
    arguments on in ways of its own, and no quoting holds for all of them. `CreateProcess` puts
    quotes of its own around a line that starts with one, which cmd.exe takes off again, so the
    quotes around a script's path with a space arrive."""
    from vaf.core.platform import Platform
    from vaf.core.python_start import fixed_path
    argv = _argv(command) if isinstance(command, str) else [str(a) for a in command]
    if not argv:
        return None, "the server has no command"
    program, name = argv[0], _program_name(argv[0])
    full = fixed_path(program)
    if "=" in program and not full:
        return None, ("the command starts with a variable. Enter it under the server's "
                      "environment variables (`env`), not in the command.")
    if not full and os.path.dirname(program):
        return None, _RELATIVE.format("the program")
    # Where the arguments are read against a folder that is not the one it starts in.
    placed = name in _ELSEWHERE or any(a.partition("=")[0] in _FOLDER_OPTIONS for a in argv[1:])
    here = next(filter(None, map(_start_folder_in, argv[1:])), "")
    if here and not placed:     # it would start, and serve the wrong folder
        return None, _RELATIVE.format(f"'{here}'")
    path = start_env(env).get("PATH")
    found = None
    if os.name == "nt" and path is None and not full:
        # Where Windows looks before PATH: beside the running interpreter. `python` is there
        # also when it was never put on PATH.
        own = os.path.dirname(getattr(sys, "_base_executable", None) or sys.executable)
        found = Platform.which(program, path=own)
    found = found or Platform.which(program, path=path)
    if not found:
        return None, (f"{_named(name)} was not found. Check its full path." if full
                      else f"{_named(name)} was not found on PATH. Install it, or write its full path.")
    argv[0] = found
    if os.name == "nt" and found.lower().endswith((".cmd", ".bat")):
        for at, arg in enumerate(argv):
            quoted = " " in arg or "\t" in arg         # and so quoted by Popen
            special = ((_CMD_QUOTED if quoted else _CMD_SPECIAL) if at
                       else (_CMD_QUOTED_PATH if quoted else _CMD_PATH))
            hit = next((c for c in arg if c in special), None)
            if hit:
                shown = f"the character '{hit}'" if hit.isprintable() else "a line break"
                if at == 0:
                    return None, (f"{_named(found)} sits in a folder whose name holds {shown}, which "
                                  "the Windows command prompt acts on. Install it in a folder "
                                  "without that character, or start node.exe with the full path "
                                  "of its script.")
                return None, (f"{_named(found)} is run by the Windows command prompt, and the "
                              f"command holds {shown}, which has a meaning of its own there. Start "
                              "the program behind it instead, such as node.exe with the full path "
                              "of its script.")
    return argv, "" if placed else _start_hint(argv)


_NO_TOOLS = "the server did not answer, or it offers no tools."


def _slow(seconds: float) -> str:
    return f"The server did not answer within {max(1.0, float(seconds)):g} s."


def _sentence(reason: str) -> str:
    """A reason as the server list and the connection test show it, alone on its line."""
    return reason[:1].upper() + reason[1:]


# ── Registered servers: the only ones a model may reach ──────────────────────────────────────────

def _argv(command: str) -> List[str]:
    """A stdio command as written, split on whitespace (`local_start` puts the program's full
    path in), so two spellings that start the same process compare equal."""
    return str(command or "").split()


def registered_server(server: str) -> Optional[tuple]:
    """``(name, cfg)`` of the enabled, reachable server that `server` names, or None.

    `server` is a server's name in the manifest or, for a local server, its exact command (the
    same argv). This is the lookup behind the raw `mcp_call`, whose arguments the MODEL writes:
    a command that is not one an administrator registered is never started, for any account, and
    a server switched off in the manifest is not reached either."""
    wanted = str(server or "").strip()
    if not wanted:
        return None
    servers = (load_mcp_manifest() or {}).get("servers") or {}
    if not isinstance(servers, dict):
        return None
    usable = [(name, cfg) for name, cfg in servers.items()
              if isinstance(cfg, dict) and cfg.get("enabled", True) and _addressable(cfg)]
    for name, cfg in usable:
        if str(name) == wanted:
            return str(name), cfg
    argv = _argv(wanted)
    for name, cfg in usable:
        if str(cfg.get("transport", "stdio")) == "stdio" and _argv(cfg.get("command", "")) == argv:
            return str(name), cfg
    return None


def registered_server_names() -> List[str]:
    """The names `registered_server` answers, for a refusal that tells the model what exists.
    Names only: a command or a URL can carry a path or a host the caller has no business with."""
    servers = (load_mcp_manifest() or {}).get("servers") or {}
    if not isinstance(servers, dict):
        return []
    return sorted(str(name) for name, cfg in servers.items()
                  if isinstance(cfg, dict) and cfg.get("enabled", True) and _addressable(cfg))


def native_tool_prefix(server_name: str) -> str:
    """What every registered tool of one server starts with: ``mcp_<server>_``."""
    return f"mcp_{_safe(server_name)}_"


def native_tool_name(server_name: str, real_tool: str) -> str:
    """The name a server's tool is registered under: ``mcp_<server>_<tool>``."""
    return f"{native_tool_prefix(server_name)}{_safe(real_tool)}"


def tool_permission(server_cfg: Dict[str, Any], real_tool: str) -> str:
    """The permission level of one tool of a server: an optional per-tool override
    (``tool_permissions[<tool>]``) wins, otherwise the server's level, default "write"."""
    perms = server_cfg.get("tool_permissions") if isinstance(server_cfg.get("tool_permissions"), dict) else {}
    permission = str(perms.get(real_tool) or server_cfg.get("permission_level", "write")).strip().lower()
    return permission if permission in ("read", "write", "dangerous", "system") else "write"


UNREADABLE_ADDRESS = ("its address cannot be read. An administrator corrects it under Settings > "
                      "Advanced > MCP.")


def call_registered_tool(server_name: str, server_cfg: Dict[str, Any], real_tool: str,
                         arguments: Dict[str, Any], *, user_scope_id: Optional[str] = None) -> str:
    """Call one tool of a registered server, as the registered ``mcp_<server>_<tool>`` tools and
    the raw `mcp_call` both do: a local server through the shared client with its env from the
    key ring, a remote one at its registered URL with its headers and its registered egress, and
    a server that signs every account in as `user_scope_id`. Secrets are read here, at call
    time, never captured. An answer names the server, not its address, any part of which can be
    a key (`https://host/s/<key>/mcp`). Never raises."""
    from vaf.tools.mcp_client import get_mcp_client
    client = get_mcp_client()
    transport = str(server_cfg.get("transport", "stdio"))
    try:
        if transport == "stdio":
            from vaf.core.mcp_secrets import effective_env
            return client.call_stdio(str(server_cfg.get("command", "")), real_tool, arguments,
                                     effective_env(server_name, server_cfg) or None)
        if transport in REMOTE_TRANSPORTS:
            server_url = str(server_cfg.get("url", ""))
            from vaf.core.mcp_remote import address_origin
            if not address_origin(server_url):
                return f"Error: MCP server '{server_name}': {UNREADABLE_ADDRESS}"
            auth = None
            from vaf.core.mcp_oauth import uses_sign_in
            if uses_sign_in(server_cfg):
                from vaf.core.mcp_oauth import auth_for
                from vaf.core.mcp_remote import McpSignInRequired
                try:
                    auth = auth_for(server_name, server_cfg, user_scope_id)
                except McpSignInRequired as exc:
                    return f"Error: {exc}"
            from vaf.core.mcp_remote import registered_egress
            return client.call_remote(transport, server_url, real_tool, arguments,
                                      headers=server_headers(server_name, server_cfg), auth=auth,
                                      egress=registered_egress(server_url), server=server_name)
        return f"Error: Unsupported MCP transport '{transport}'"
    except Exception as exc:
        return f"Error calling MCP tool '{real_tool}': {exc}"


# ── Dynamic tool factory ─────────────────────────────────────────────────────────────────────────

def make_mcp_tool(server_name: str, server_cfg: Dict[str, Any], tool_meta: Dict[str, Any]):
    """Build a BaseTool subclass wrapping a single MCP tool. The LLM sees a normal native tool; run()
    delegates to the shared MCP client (warm process cache) with server + tool pre-bound."""
    from vaf.tools.base import BaseTool

    real_tool = str(tool_meta.get("name", "")).strip()
    tool_name = native_tool_name(server_name, real_tool)
    base_desc = str(tool_meta.get("description") or real_tool).strip()
    description = f"{base_desc} (via MCP server '{server_name}')"
    parameters = tool_meta.get("inputSchema")
    if not isinstance(parameters, dict):
        parameters = {"type": "object", "properties": {}}
    permission = tool_permission(server_cfg, real_tool)
    from vaf.core.mcp_oauth import uses_sign_in
    per_account = uses_sign_in(server_cfg)

    def _run(self, **kwargs) -> str:
        # The dispatcher's identity key is VAF's, never an argument for the server.
        user_scope_id = kwargs.pop("user_scope_id", None) if per_account else None
        return call_registered_tool(server_name, server_cfg, real_tool, kwargs,
                                    user_scope_id=user_scope_id)

    attrs = {
        "name": tool_name,
        "description": description,
        "parameters": parameters,
        "permission_level": permission,
        "side_effect_class": "irreversible",
        # A server tool that does more than read (it may post, write, reach a third party) needs
        # the user's confirmation on another agent's request (vaf/core/agent_origin.py); one the
        # administrator set to read stays open there.
        "agent_request": "allow" if permission == "read" else "refuse_person",
        # Every MCP server becomes its own bundle in the tool lists. The
        # category vocabulary is deliberately open, so a server the framework
        # has never heard of still groups correctly without a registry entry.
        "category": f"mcp_{_safe(server_name)}",
        "run": _run,
        "__doc__": description,
    }
    if per_account:
        # Each call runs in the CALLER's session at the server (vaf/core/mcp_oauth.py), so the
        # dispatcher has to say who the caller is.
        attrs["identity_kwargs"] = ("user_scope_id",)
    return type(f"MCPTool_{tool_name}", (BaseTool,), attrs)


# ── Eager + parallel discovery ─────────────────────────────────────────────────────────────────────

def discover_mcp_tools(timeout_seconds: float = 5.0):
    """Connect to every enabled server in the manifest in parallel, list its tools, and return
    ``(tools, status)`` where ``tools`` is {tool_name: BaseTool instance} and ``status`` is
    {server_name: {"connected": bool, "tool_count": int, "error": str|None}} for the UI. A server
    slower than the shared deadline is terminated and skipped — discovery never blocks longer than
    ~timeout_seconds and never raises."""
    manifest = load_mcp_manifest()
    servers = manifest.get("servers", {}) if isinstance(manifest, dict) else {}
    # A remote server has a URL and no command; it used to be skipped here, so no remote
    # server ever registered a tool.
    enabled = [
        (name, cfg) for name, cfg in servers.items()
        if isinstance(cfg, dict) and cfg.get("enabled", True) and _addressable(cfg)
    ]
    if not enabled:
        return {}, {}

    from vaf.tools.mcp_client import get_mcp_client
    client = get_mcp_client()

    discovered: Dict[str, List[Dict[str, Any]]] = {}
    reasons: Dict[str, str] = {}
    sign_in: Dict[str, bool] = {}

    def _discover(name: str, cfg: Dict[str, Any], listing: _Listing) -> None:
        why: List[str] = []
        try:
            discovered[name] = listing.run(lambda: _list_tools(name, cfg, client, why=why))
            if why:
                reasons[name] = why[0]
        except Exception as exc:
            discovered[name] = []
            reasons[name] = str(exc)
            if type(exc).__name__ == "McpSignInRequired":
                sign_in[name] = True

    threads = []
    for name, cfg in enabled:
        # Daemon threads so a hung server can never block process exit.
        listing = _Listing()
        th = threading.Thread(target=_discover, args=(name, cfg, listing), daemon=True)
        th.start()
        threads.append((name, cfg, th, listing))

    deadline = time.monotonic() + max(1.0, float(timeout_seconds))
    for _name, _cfg, th, _listing in threads:
        th.join(max(0.0, deadline - time.monotonic()))
    # Who missed the deadline is decided once, here: a server that finishes while the late
    # ones are being stopped is late all the same.
    late = {name for name, _cfg, th, _listing in threads if th.is_alive()}

    tools: Dict[str, Any] = {}
    status: Dict[str, Any] = {}
    for name, cfg, th, listing in threads:
        if name in late:
            # Timed out: cancel the listing (`_Listing`); its own thread retires the local
            # process it uses within `mcp_client._IO_POLL` seconds. Returns at once.
            listing.abandon()
            logger.warning("MCP server '%s' timed out during discovery — skipped", name)
            status[name] = {"connected": False, "tool_count": 0, "error": _slow(timeout_seconds)}
            continue
        count = 0
        skipped_task = 0
        for tm in discovered.get(name, []) or []:
            if not isinstance(tm, dict) or not tm.get("name"):
                continue
            # Skip tools that require MCP's optional task layer (tasks/* augmentation): VAF drives
            # tools via a synchronous tools/call, so a "required" tool can never run — don't offer it
            # to the LLM. "forbidden" / "optional" / absent all run fine over tools/call.
            _exec = tm.get("execution")
            if isinstance(_exec, dict) and str(_exec.get("taskSupport", "")).strip().lower() == "required":
                skipped_task += 1
                logger.info("mcp_registry: skipping task-only tool %s/%s (taskSupport=required)", name, tm.get("name"))
                continue
            try:
                inst = make_mcp_tool(name, cfg, tm)()
                tools[inst.name] = inst
                count += 1
            except Exception as exc:
                logger.warning("mcp_registry: failed to build tool %s/%s: %s", name, tm.get("name"), exc)
        if count > 0:
            status[name] = {"connected": True, "tool_count": count, "error": None}
        elif skipped_task > 0:
            # Reachable, but every tool needs the unsupported task layer — report it honestly.
            status[name] = {"connected": True, "tool_count": 0, "error": "all tools require the unsupported task layer"}
        else:
            status[name] = {"connected": False, "tool_count": 0,
                            "error": _sentence(reasons.get(name) or _NO_TOOLS)}
            if sign_in.get(name):
                status[name]["sign_in_required"] = True
    if tools:
        logger.info("mcp_registry: registered %d MCP tool(s) from %d server(s)", len(tools), len(enabled))
    return tools, status


class _Listing:
    """One tools/list on a worker thread whose caller may give up on it at a deadline.

    `run` arms the worker's cancel flag (`bounded_run.cancel_when`) and `abandon` raises it.
    The stdio client looks at that flag while the listing waits on its server, and then
    retires the process the listing uses, from the listing's own thread and under the
    server's lock, so it can only ever be the process this listing was using. A listing
    still queued for the lock starts and asks nothing once it gets it, and retires nothing,
    so a healthy call another caller runs on the server is never hit (measured before the
    flag: a connection test that timed out while queued behind another account's call
    stopped that call's process). A remote listing has no process to retire, whatever
    `command` its entry still carries."""

    def __init__(self) -> None:
        self.abandoned = threading.Event()

    def run(self, fn):
        from vaf.core.bounded_run import cancel_when
        with cancel_when(self.abandoned.is_set):
            return fn()

    def abandon(self) -> None:
        """Give up: cancel the listing. Returns at once."""
        self.abandoned.set()


def _list_tools(name: str, cfg: Dict[str, Any], client, *, token: Optional[str] = None,
                env: Optional[Dict[str, str]] = None, auth=None,
                discover: bool = True, why: Optional[List[str]] = None) -> List[Dict[str, Any]]:
    """tools/list for one server entry, with its secrets from the key ring (or the ones given,
    for a server the editor is testing before it is saved). A server that signs every account
    in is asked as `auth`, or else (`discover`) as one signed-in account
    (`mcp_oauth.discovery_auth`). `why`, when given, gets the reason a local server did not
    start; a remote one's is raised."""
    from vaf.core.mcp_oauth import discovery_auth, uses_sign_in
    from vaf.core.mcp_secrets import effective_env
    transport = str(cfg.get("transport", "stdio"))
    if transport in REMOTE_TRANSPORTS:
        headers = server_headers(name, cfg)
        if token:
            from vaf.core.mcp_remote import bearer_headers
            headers.update(bearer_headers(token))
        if auth is None and discover and uses_sign_in(cfg) and name:
            auth = discovery_auth(name, cfg)
        from vaf.core.mcp_remote import registered_egress
        url = str(cfg.get("url", ""))
        return client.list_server_tools("", transport, url, headers=headers, auth=auth,
                                        egress=registered_egress(url))
    return client.list_server_tools(str(cfg.get("command", "")), "stdio", "",
                                    (env if env is not None else effective_env(name, cfg)) or None,
                                    why=why)


def probe_mcp_server(server_cfg: Dict[str, Any], timeout_seconds: float = 5.0, *, name: str = "",
                     token: Optional[str] = None, user_scope_id: Optional[str] = None) -> Dict[str, Any]:
    """Test a single server config (for the UI "test connection" button): list its tools with a
    timeout, terminating a hung server. Returns {connected, tool_count, tools, error}; never raises.
    `name` is the server's name when it is already saved (its stored secrets are used); `token`
    and `server_cfg["env"]` values are the editor's, for a test before saving: an env value left
    empty falls back to the stored one.

    A remote server's stored token goes only to the origin it was stored for (`stored_token`):
    an editor pointed at another address, a typo or a new server under an old name, does not
    send it there, also when a save moves the server while the test runs. It then needs a token
    of its own.

    A server that signs every account in (`"auth": "oauth"`) is tested as the tester's own
    account (`user_scope_id`) when it has signed in to the saved server, never as anybody
    else's; otherwise without a sign-in, and a 401 then reads as what it is: the server wants
    each account to sign in (`sign_in_required`), which is the expected answer before the first
    sign-in, not a failure."""
    from vaf.core.mcp_secrets import merge_env, server_env
    from vaf.tools.mcp_client import get_mcp_client
    client = get_mcp_client()
    result: Dict[str, Any] = {}
    env = merge_env(server_env(name) if name else {}, server_cfg.get("env") if isinstance(server_cfg.get("env"), dict) else None)
    from vaf.core import mcp_oauth
    stored_name = name
    remote = str(server_cfg.get("transport", "stdio")) in REMOTE_TRANSPORTS
    saved: Dict[str, Any] = {}
    if name and remote:
        # The sign-in an account made belongs to the saved server: a test of another address
        # does not run in it. The bearer token needs no such check here; `stored_token` sends
        # it only to the origin it was stored for.
        entry = ((load_mcp_manifest() or {}).get("servers") or {}).get(name)
        if (isinstance(entry, dict) and str(entry.get("transport", "stdio")) in REMOTE_TRANSPORTS
                and same_origin(str(entry.get("url", "")), str(server_cfg.get("url", "")))):
            saved = entry
        else:
            stored_name = ""

    auth = None
    if stored_name and mcp_oauth.uses_sign_in(server_cfg) and mcp_oauth.signed_in(stored_name, user_scope_id):
        saved_cfg = saved if remote else (
            ((load_mcp_manifest() or {}).get("servers") or {}).get(stored_name) or {})
        if mcp_oauth.uses_sign_in(saved_cfg):
            from vaf.core.mcp_remote import McpSignInRequired
            try:
                auth = mcp_oauth.auth_for(stored_name, saved_cfg, user_scope_id)
            except McpSignInRequired:
                auth = None    # a sign-in made for another address: tested without one
    list_name = name if remote else stored_name

    listing = _Listing()
    why: List[str] = []

    def _run() -> None:
        try:
            result["tools"] = listing.run(
                lambda: _list_tools(list_name, server_cfg, client, token=token, env=env,
                                    auth=auth, discover=False, why=why))
        except Exception as exc:
            result["error"] = str(exc)
            result["unauthorized"] = type(exc).__name__ == "RemoteMcpUnauthorized"

    th = threading.Thread(target=_run, daemon=True)
    th.start()
    th.join(max(1.0, float(timeout_seconds)))
    if th.is_alive():
        listing.abandon()
        return {"connected": False, "tool_count": 0, "tools": [], "error": _slow(timeout_seconds)}
    tools = result.get("tools") or []
    names = [t.get("name") for t in tools if isinstance(t, dict) and t.get("name")]
    out = {
        "connected": len(names) > 0,
        "tool_count": len(names),
        "tools": names,
        "error": _sentence(result.get("error") or ("" if names else why[0] if why
                                                    else _NO_TOOLS)) or None,
    }
    if mcp_oauth.uses_sign_in(server_cfg) and auth is None and result.get("unauthorized"):
        out["sign_in_required"] = True
        out["error"] = ("the server is reachable and asks every account to sign in: save it, then "
                        "sign in under Settings > Connections > MCP services")
    return out


# ── Editing the manifest (the Settings form, and anything else that edits a server) ──────────────

_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]*$")
_PERMISSIONS = ("read", "write", "dangerous")


def upsert_server(name: str, *, command: str = "", transport: str = "stdio", url: str = "",
                  enabled: bool = True, permission_level: str = "write",
                  env: Optional[Dict[str, Any]] = None, token: Optional[str] = None,
                  clear_token: bool = False, auth: Optional[str] = None,
                  oauth_client_id: Optional[str] = None, oauth_client_secret: Optional[str] = None,
                  clear_oauth_client_secret: bool = False) -> None:
    """Add or change one server. Raises ValueError with a readable reason for a bad entry.

    Keys the form does not know (`tool_permissions`, `headers`) are kept: the form used to
    rewrite the whole entry and dropped them. Secrets go to the key ring
    (vaf/core/mcp_secrets.py): `env` values are merged (empty keeps the stored value, a name left
    out is removed), a non-empty `token` replaces the stored one, `clear_token` removes it; the
    manifest keeps only the env names.

    `auth="oauth"` makes a remote server sign every account in on its own (vaf/core/mcp_oauth.py)
    instead of sending one token for everybody, so a stored token is dropped. `oauth_client_id`
    and `oauth_client_secret` name a client the admin registered at the service by hand; without
    them each account registers its own client, where the service allows that. `auth`,
    `oauth_client_id` left as None keep what the entry has. The accounts' sign-ins belong to the
    server, the sign-in mode and the client they were made with: a server moved to another host,
    switched away from the sign-in or given another client drops them (and asks the service to
    invalidate them)."""
    from vaf.core import mcp_oauth, mcp_secrets

    name = str(name or "").strip()
    if not _NAME_RE.match(name):
        raise ValueError("Server name must start with a letter and use only letters, digits, _ or -.")
    transport = str(transport or "stdio").strip()
    if transport not in ("stdio", *REMOTE_TRANSPORTS):
        raise ValueError(f"Unknown transport '{transport}'.")
    command = str(command or "").strip()
    url = str(url or "").strip()
    if transport == "stdio" and not command:
        raise ValueError("A command is required for stdio transport.")
    if transport in REMOTE_TRANSPORTS and not url.lower().startswith(("http://", "https://")):
        raise ValueError("A remote server needs an http:// or https:// URL.")
    if transport in REMOTE_TRANSPORTS:
        # Said at once rather than at the first call: a server's own host may be on this
        # machine or the LAN, but never the cloud metadata service or another address that
        # is never fetched. A name that does not resolve yet is not refused here; the
        # connection judges it again.
        from vaf.core.mcp_remote import registered_egress
        from vaf.network.egress import EgressRefused, check_destination
        try:
            check_destination(url, registered_egress(url))
        except EgressRefused as exc:
            if exc.address:
                raise ValueError(str(exc)) from None
    permission = str(permission_level or "write").strip().lower()
    if permission not in _PERMISSIONS:
        permission = "write"

    # The manifest and the key ring change together under the lock, the ring first: a token
    # is written with its address in one value, so a reader that sees the old manifest and the
    # new token still sends that token only to its own address (`stored_token`). The checks
    # above, the DNS lookup included, and the session closes below, each up to 10 s, run
    # without the lock.
    closes: List[Any] = []
    with _saving(closes):
        manifest = load_mcp_manifest(to_write=True) or {}
        servers = manifest.get("servers") if isinstance(manifest.get("servers"), dict) else {}
        entry = dict(servers.get(name) or {}) if isinstance(servers.get(name), dict) else {}
        before = dict(entry)
        old_url = str(entry.get("url") or "")
        old_remote = str(entry.get("transport", "stdio")) in REMOTE_TRANSPORTS
        old_auth = "oauth" if mcp_oauth.uses_sign_in(entry) else ""
        new_auth = old_auth if auth is None else str(auth or "").strip().lower()
        if new_auth not in ("", "oauth"):
            raise ValueError(f"Unknown sign-in '{auth}'.")
        if new_auth == "oauth" and transport not in REMOTE_TRANSPORTS:
            raise ValueError("A sign-in per account needs a remote server (http or sse).")
        old_client_id = str(entry.get("oauth_client_id") or "").strip() if old_auth else ""
        new_client_id = ((old_client_id if oauth_client_id is None
                          else str(oauth_client_id or "").strip()) if new_auth else "")
        new_client_secret = str(oauth_client_secret or "").strip() if new_auth else ""
        if new_client_secret and not new_client_id:
            raise ValueError("A client secret needs the client ID it belongs to.")

        stored_env = mcp_secrets.server_env(name)
        new_env = mcp_secrets.merge_env(stored_env, env) if env is not None else stored_env
        mcp_secrets.set_server_env(name, new_env)
        # A stored token belongs to the server it was stored for: moved to another host without a
        # new token, the server keeps none rather than sending the old one to the new address. A
        # server that signs every account in has no token for everybody at all.
        moved = old_remote and bool(old_url) and not (transport in REMOTE_TRANSPORTS
                                                      and same_origin(old_url, url))
        if clear_token or new_auth or (moved and not str(token or "").strip()):
            mcp_secrets.clear_server_token(name)
        elif str(token or "").strip():
            mcp_secrets.set_server_token(name, str(token), audience=url)
        elif transport in REMOTE_TRANSPORTS and old_remote and same_origin(old_url, url):
            # A token stored before its address was kept with it is bound now, to the address it
            # is kept for: the saved server stays on the origin it had, so the token is its own.
            kept, audience = mcp_secrets.server_token_record(name)
            if kept.strip() and audience is None:
                mcp_secrets.set_server_token(name, kept, audience=url)
        # The same for the accounts' sign-ins and the hand-registered client's secret: they belong
        # to this host, this sign-in mode and this client.
        if old_auth and (moved or not new_auth or new_client_id != old_client_id):
            mcp_oauth.forget_server(name, before, deferred=closes)
        if new_client_secret:
            mcp_secrets.set_oauth_client_secret(name, new_client_secret)
        elif (clear_oauth_client_secret or not new_auth or moved or new_client_id != old_client_id) \
                and mcp_secrets.oauth_client_secret(name):
            mcp_secrets.clear_oauth_client_secret(name)
        for key, value in (("auth", new_auth), ("oauth_client_id", new_client_id)):
            if value:
                entry[key] = value
            else:
                entry.pop(key, None)
        entry.pop("oauth_client_secret", None)
        entry.update({
            "command": command,
            "transport": transport,
            "url": url,
            "enabled": bool(enabled),
            "permission_level": permission,
            "env": {key: "" for key in new_env},
        })
        entry.pop("token", None)
        servers[name] = entry
        manifest["servers"] = servers
        save_mcp_manifest(manifest)
    # A changed token or URL opens a fresh session; the old address's session is closed too,
    # or it stays open, token and all, for the rest of the process.
    stale = {u for u in (old_url if old_remote else "", url if transport in REMOTE_TRANSPORTS else "") if u}
    if stale:
        try:
            from vaf.core.mcp_remote import get_remote_pool
            for stale_url in stale:
                get_remote_pool().close(stale_url)
        except Exception:  # noqa: BLE001
            pass


def remove_server(name: str) -> bool:
    """Remove one server and everything the key ring holds for it. True when it existed and
    the manifest was written; a name the manifest does not have leaves the ring alone. The
    manifest and the key ring change under `_manifest_lock`; the session closes, each up to
    10 s, run after it is released."""
    from vaf.core import mcp_secrets
    from vaf.core.mcp_oauth import forget_server
    closes: List[Any] = []
    with _saving(closes):
        manifest = load_mcp_manifest(to_write=True) or {}
        servers = manifest.get("servers") if isinstance(manifest.get("servers"), dict) else {}
        cfg = servers.pop(str(name), None)
        if cfg is None:
            return False
        manifest["servers"] = servers
        # Secrets go only once the entry is gone: a write that fails leaves the server
        # configured, and it must keep its token and env then.
        if not save_mcp_manifest(manifest):
            return False
        # The service is asked to invalidate the sign-ins in the background.
        forget_server(str(name), cfg if isinstance(cfg, dict) else {}, deferred=closes)
        mcp_secrets.clear_server_secrets(str(name))
    if isinstance(cfg, dict) and cfg.get("url"):
        try:
            from vaf.core.mcp_remote import get_remote_pool
            get_remote_pool().close(str(cfg.get("url")))
        except Exception:  # noqa: BLE001
            pass
    return True


# What an account that is no administrator gets of a server.
_FOR_EVERY_ACCOUNT = ("name", "enabled", "connected", "tool_count", "sign_in_required", "auth",
                      "permission_level")


def servers_for_display(status: Optional[Dict[str, Any]] = None, *,
                        admin: bool = False) -> List[Dict[str, Any]]:
    """The server list the Settings page may see: every entry with its live status, the env
    names without values, whether a token this server would be sent with or a client secret is
    stored and how many accounts can use their sign-in at it, never a stored secret.

    That list is an administrator's (`admin`). A command, an address and a reason are what an
    administrator wrote or a server answered, and either can hold a token, so any other account
    gets the names and the state only (`_FOR_EVERY_ACCOUNT`)."""
    from vaf.core.mcp_oauth import usable_accounts, uses_sign_in
    from vaf.core.mcp_secrets import oauth_client_secret, redacted_env
    servers = (load_mcp_manifest() or {}).get("servers", {}) or {}
    status = dict(status or {})
    out = []
    for name, cfg in servers.items():
        if not isinstance(cfg, dict):
            continue
        st = status.get(name, {})
        per_account = uses_sign_in(cfg)
        # Counted as `auth_for` would use them: a sign-in made at another address is none.
        signed_in = len(usable_accounts(name, cfg)) if per_account else 0
        remote = str(cfg.get("transport", "stdio")) in REMOTE_TRANSPORTS
        out.append({
            "name": name,
            "command": cfg.get("command", ""),
            "transport": cfg.get("transport", "stdio"),
            "url": cfg.get("url", ""),
            "enabled": bool(cfg.get("enabled", True)),
            "permission_level": cfg.get("permission_level", "write"),
            "env": redacted_env(name, cfg),
            # A token stored for another address (the URL was moved by a hand edit) is never
            # sent to this one, so it is not shown as set: the editor then asks for a token.
            "token_set": bool(stored_token(name, str(cfg.get("url") or ""))) if remote and not per_account else False,
            "auth": "oauth" if per_account else "",
            "oauth_client_id": str(cfg.get("oauth_client_id") or "") if per_account else "",
            "oauth_client_secret_set": bool(oauth_client_secret(name)) if per_account else False,
            "accounts_signed_in": signed_in,
            "sign_in_required": bool(st.get("sign_in_required", False)),
            "connected": bool(st.get("connected", False)),
            "tool_count": int(st.get("tool_count", 0) or 0),
            "error": st.get("error"),
        })
    return out if admin else [{key: row[key] for key in _FOR_EVERY_ACCOUNT} for row in out]
