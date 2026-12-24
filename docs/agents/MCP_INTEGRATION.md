# MCP Integration - external tools as native VAF tools

VAF speaks the [Model Context Protocol](https://modelcontextprotocol.io). MCP servers are treated as
**tools layered on VAF's native tool system**, not as a replacement for it: the in-process native
tools stay the core, and MCP servers plug in as tools. There are two ways to reach an MCP server.

MCP is one of VAF's tool-discovery paths; for the full list and how tools fit the framework, see [TOOL_ROUTER_ARCHITECTURE.md](TOOL_ROUTER_ARCHITECTURE.md) and [ARCHITECTURE.md](../ARCHITECTURE.md).

## Two paths

| | `mcp_call` (raw) | Registered native tools |
|---|---|---|
| How | one generic tool; pass `server` (a registered server's name) + `tool_name` + `arguments` each call, or a `server_url` without a login | configure a server once in `mcp_servers.json`; its tools appear as `mcp_<server>_<tool>` |
| Use for | a lane that sees only one tool name (the coding agent), a remote server without a login, a fallback | day-to-day use - the agent calls `mcp_filesystem_read(path=…)` directly |
| Discovery | none | the server's `tools/list` is queried at startup; the LLM sees typed tools |

Both coexist (like `write_file` vs `python_sandbox`): `mcp_call` is the low-level raw path, the
registered tools are the high-level convenience path.

### `mcp_call` starts only a registered server

The arguments of `mcp_call` are the model's. It used to take the command that starts a local
server (`server_command`) and run it on the host, as the user VAF runs as: the tool has no
`admin_only`, a write-level tool asks nobody, and the coding agent's lane asks nobody at all, so
measured through the real dispatcher, a regular account's headless turn created a file with
`server_command="touch <file>"`. Now:

- A local server is named by `server`, the name it has in `mcp_servers.json`; its exact command
  (the same argv) is accepted too, and `server_command` is read as an old name of the field.
  Anything else is refused, for every account, the admin's included, because the admin did not
  write that command either. The refusal names the registered servers.
- A server switched off in the manifest (`"enabled": false`) is not reached, and with
  `mcp_native_tools_enabled` off no registered server is reached through `mcp_call` either.
- The account allowlist is asked for the tool the call reaches, `mcp_<server>_<tool>`, not only
  for `mcp_call` (`tool_dispatch.caller_allows_tool`; the tool declares
  `identity_kwargs = ("user_scope_id", "user_role")` for it). A list that grants `mcp_call` and
  not a server's delete tool, as the Standard preset does, does not run the delete here. In the
  coding agent's child the list that crossed as `VAF_ALLOWED_TOOLS` decides. The refusal for an
  unregistered command names only the servers the account has a tool of.
- The call runs the way the server's own `mcp_<server>_<tool>` tools do
  (`mcp_registry.call_registered_tool`): the shared warm process, the server's `env` from the
  key ring, a remote server's registered URL, headers and destination rule. An error names the
  server and never more of its address than the host, which a refused destination is named by; the
  URL of a `server_url` call is named without its query, user name
  or password (`mcp_remote.display_url`).
- Two kinds of call stay with the server's own tools, because those carry a rule this lane
  cannot: a tool whose level is `dangerous` (it asks on every call) and a server that signs every
  account in (its tools run as the caller).
- In a coding run (`VAF_AGENT_TYPE` is `coding_agent`: the coder's child process, or a
  workflow's in-process coding step) only `read`-level tools are reached and no `server_url`:
  the coder's tools are for looking things up.
- Outside a coding run, a `server_url` (with `transport` `http` or `sse`) is still reached as
  before, under the instance destination policy and with no stored token.

Named boundary: `mcp_call` stays a `write` tool, neither `admin_only` nor granted only by name.
With the rules above it reaches nothing the account does not already have as the registered
tools, and the processes it can start are the ones discovery starts. A coder run inline in the
application's process (`sub_agents_in_separate_terminals` off, or a terminal that could not be
opened) carries no `VAF_AGENT_TYPE`, so the read-level rule does not hold there; the account's
rules do. Code of your own that has chosen a command itself calls
`get_mcp_client().call_stdio(command, tool, arguments, env)`.

## Registering servers - `mcp_servers.json`

A hot-reloadable manifest in the VAF data directory (next to the custom-tools data - **not**
`config.py`, which is reserved for core settings). One file, manifest style:

```json
{
  "servers": {
    "filesystem": {
      "command": "npx -y @modelcontextprotocol/server-filesystem /home/me/projects",
      "transport": "stdio",
      "enabled": true,
      "permission_level": "write"
    },
    "tracker": {
      "transport": "http",
      "url": "https://mcp.example.com/mcp",
      "permission_level": "read"
    }
  }
}
```

| Field | Meaning |
|---|---|
| `command` | command that starts the server (stdio transport), split at white space; paths in it are full paths (below) |
| `transport` | `stdio` (default): a local process VAF starts. `http`: a remote server over **Streamable HTTP**, the transport the specification defines today. `sse`: a remote server over the older HTTP+SSE transport. |
| `url` | the remote server's endpoint (`http` / `sse`), e.g. `https://mcp.example.com/mcp` |
| `enabled` | set `false` to keep the entry but not load it |
| `permission_level` | `read` · `write` (default) · `dangerous` - see below |
| `env` | environment variables for a local server process (e.g. `{ "GITHUB_TOKEN": "…" }`), merged onto the VAF process environment. The file keeps only the names; the values live in the key ring (below). |
| `token` | a remote server's access token, sent as `Authorization: Bearer <token>`. Accepted here once and moved into the key ring; a `headers` object with an `Authorization: Bearer` entry (the shape other MCP clients write) is taken the same way, other headers stay and are sent as they are. |
| `auth` | `"oauth"`: every account signs in to this remote server on its own (below) instead of one token for everybody. Absent or empty: no sign-in, or the `token`. |
| `oauth_client_id` | optional, with `auth: "oauth"`: a client registered at the service by hand, for a service that does not let VAF register one itself. Its secret (`oauth_client_secret`) is accepted here once and moved into the key ring. |
| `tool_permissions` | optional per-tool permission overrides (below) |

At startup VAF connects to every enabled server **in parallel** with a per-server timeout
(`mcp_discovery_timeout_seconds`, default 5), lists its tools, and registers each as
`mcp_<server>_<tool>`. A server that is slow, hung, or misconfigured is terminated and **skipped** -
it never blocks startup. The server list in Settings shows why a server did not connect (a
refused token reads "The server refused the access (401)").

### Where a local server starts

VAF finds the program of `command` in the absolute folders of `PATH` (the server's own, when its
`env` sets one) and starts it by its full path, in a folder of VAF's own: `mcp` in the VAF data
directory (`mcp_registry.server_folder`), the same however VAF itself was started. So npx,
`uv run` and `python -m` start from that folder with their packages, settings and modules, and a
server that writes a file without a full path writes it there. The folder is part of a backup. The
agent's file tools neither read nor write it, as all of VAF's state: a server that is to share
files with the agent gets a folder of yours in its command.

Write the command so that it means the same everywhere:

- **Full paths:** `python /home/me/servers/server.py`. That includes the files a container program
  is given, as in `docker run -v /home/me/data:/data` or `--env-file /home/me/server.env`.
- **The version of a package:** `npx -y some-server@1.2.3 --db-path /home/me/data.db`. npx then takes
  exactly that package from the registry. (The `package.json` in the folder does the same for a
  scoped name, `@scope/server`.)
- **The project for `uv run`:** `uv --directory /home/me/project run server.py`. Without it, uv takes
  the nearest project in the folders above.
- **Secrets under `env`**, never in the command, also not as `NAME=value` in front of it.

A server that does not start says why, in the server list, in the connection test and in the
answer of its tools (`mcp_registry.local_start`). Any word of a command can be a secret in the
wrong place, so the sentence names a program only when it is a known launcher such as `npx`,
`python` or `docker`:

| Case | Started | What it says |
|---|---|---|
| the program is not on `PATH` | no | `'npx' was not found on PATH. Install it, or write its full path.` |
| the command starts with a variable (`NAME=value npx ...`) | no | ``The command starts with a variable. Enter it under the server's environment variables (`env`), not in the command.`` |
| the program is a relative path, or an argument (or the value after its `=`) is only `.`, `..` or `../..` | no: it would serve the wrong folder | `The program is a relative path. VAF starts local MCP servers in a folder of its own, so write the full path.` |
| an argument is a relative path (`./data`, `server.py`) | yes, it can be right | when the server then fails to start: the same sentence, about `a part of the command` |
| `python -m <module>` | yes | when it then fails to start: `VAF starts local MCP servers in a folder of its own, so the module must be installed.` |

The arguments of `docker`, `podman`, `nerdctl`, `kubectl`, `ssh` and `wsl` are not judged, since
they name places on another system, and neither are those of a command that names its folder with
`--directory`, `--cwd`, `--prefix`, `--project` or `-C`. A relative path the command does not
show as one (`--db-path data.db`) is not recognised: the server works with a new file in the
folder above.

**On Windows** `npx` is a script, `npx.cmd`, and VAF starts it as such. The Windows command prompt
runs a `.cmd` or `.bat` and reads its line once more, so an argument that holds one of
`& | < > ^ ( ) % ! "` is refused there with a sentence that names the character. (An argument with a
space, which only code of your own can pass, is quoted, and then only `%`, `!` and `"` count.) Start
the program behind the script instead: `node.exe` with the full path of its script. The folder of
the script may not hold these characters either, nor `, ; =`; parentheses are fine in a path with a
space, such as `C:\Program Files (x86)`, and not in one without. A command that names `cmd /c`
itself is started as written. `python` is taken from beside the Python VAF runs on, then from
`PATH`.

### Remote servers

A remote server is reached through the official `mcp` SDK (`vaf/core/mcp_remote.py`): JSON-RPC
over Streamable HTTP or SSE, with the `initialize` handshake and the session the server hands out
(`Mcp-Session-Id`). One session per server stays open for the life of the process and serves every
call; a session idle for a minute is pinged before it is used and reopened if it does not answer.
A `tools/call` is never retried: a tool may have acted before its answer was lost, and doing it
twice is worse than an error. A changed URL or token opens a fresh session.

Before this, the HTTP path posted a bare `{"name", "arguments"}` to `<url>/tools/call` - no
JSON-RPC, no handshake, no session, no login - so no server that implements the specification
answered it, the SSE path was not built at all, and discovery skipped every server that had a URL
and no command: no remote server ever registered a tool.

### Sign-in per account

A hosted server that holds each person's own data (a workspace, a mailbox, a tracker) does not take
one token for the whole installation: every person signs in with their own account. A server with
`"auth": "oauth"` works that way (`vaf/core/mcp_oauth.py`), through OAuth as the MCP authorization
specification defines it, implemented by the official SDK (`OAuthClientProvider`): VAF reads the
server's protected-resource and authorization-server metadata, registers itself as a client where
the service allows that (dynamic client registration; otherwise the admin enters a client registered
by hand), signs in with PKCE and refreshes the tokens.

- **Signing in** is every account's own step, admin or not: Settings, Connections, "MCP services"
  lists the servers that sign accounts in, with this account's state and a Sign in / Sign out
  button. Sign in opens the service's page in a new tab (the system browser in the desktop app),
  taken during the click so the start's own wait cannot get it blocked (`web/lib/authTab.ts`), with
  the page offered as a link while the sign-in waits; the
  service sends that tab back to `/api/mcp/oauth/callback`, which must be reached by the person who
  started the sign-in (the same actor binding as the mail sign-in), finishes the exchange and lands
  on the Connections tab. A sign-in not finished within 10 minutes is dropped.
- **Every call runs as the caller.** The tools of such a server declare
  `identity_kwargs = ("user_scope_id",)`, and each call runs in the caller's own session at the
  server. An account that has not signed in gets "not signed in" before any request is made, and
  never another account's session. A sign-in the service no longer accepts (the refresh refused)
  fails the call with "sign in again" at once: nothing waits for a browser nobody opened.
- **The tool list** is read with one signed-in account (the local admin's when it has one), since
  the tools are the server's and the same for every account. Until the first account signs in the
  server shows "sign-in needed" in the MCP list and registers no tools; the first sign-in loads them.
- **Tokens** live in the key ring, one record per account and server
  (`mcp_server.<name>.oauth.<account>`: the tokens, their expiry, the client the account
  registered and the address it signed in at). A record is used only for a server entry of the
  origin it was signed in at: a tool loaded before the server moved still names the old
  address, and an account that signs in at the new one gets "not signed in" from that tool,
  before any request, until the tools are reloaded. A record made before the address was kept
  in it is used at the origin the entry names, which is the one it was made at (a move to
  another host drops every record). A token that ran out while VAF was not running is refreshed
  on the next call. The SDK does not restore the expiry of stored tokens by itself, and without it
  the provider would send the old token, meet a 401 and start a new interactive sign-in instead of
  the refresh.
- **Signing out** deletes the record and closes the account's session first, then asks the service
  to invalidate the tokens (RFC 7009) where its metadata offers a revocation endpoint.
- **The sign-ins belong to the server as it was set up.** A server moved to another host, switched
  away from the sign-in or given another client drops every account's sign-in (and the service is
  asked to invalidate them); removing the server does the same. A server with the sign-in takes no
  fixed token: one stored before is removed.
- **The redirect address** a hand-registered client needs is shown in the editor; it is this
  installation's `/api/mcp/oauth/callback` on the same base as the email and cloud sign-ins, and
  `mcp_oauth_callback_base_url` overrides the base behind a reverse proxy.

Named boundaries, also in the module docstring: the raw `mcp_call` has no sign-in (it carries no
caller identity, so it refuses such a server and points at its own tools); scopes are the ones the server asks for in its metadata; the sign-ins of a
deleted account stay in the ring until the server is removed, as no store in VAF has a per-account
deletion hook; the terminal has no sign-in (there is no `vaf mcp` command at all), while the
framework functions take the redirect address from their caller, so one could offer a loopback
address.

For an embedder: `mcp_oauth.start_sign_in(name, user_scope_id=, redirect_uri=)` returns the
authorization address, `finish_sign_in(state, code, error)` completes it from your callback
(`pending_owner(state)` says who started it), `sign_out` and `sign_in_status` do the rest; after a
first sign-in, `Agent.reload_mcp_tools()` loads the server's tools.

### Secrets

A local server's `env` values and a remote server's token live in the encrypted key ring
(`vaf/core/mcp_secrets.py`, entries `mcp_server.<name>.env` and `mcp_server.<name>.token`), never in
`mcp_servers.json` and never in the browser. The token entry holds the token together with the
address it was stored for, as one value. A value written into the file by hand moves into the
ring the next time the file is loaded (after the ring read it back; a move that fails leaves the
file as it was and is tried again). Removing a server removes its secrets. `vaf secure status` names
a server whose secret is still in the file. Every env value counts as a secret, not only the ones
whose names look like one.

A stored token goes only to the server it was stored for (same scheme, host and port), from
every lane: the registered tools, discovery, the raw `mcp_call` and the editor's test button all
put it on a request through `mcp_registry.server_headers`, which asks `stored_token(name, url)`
with the URL the request goes to. That covers a tool loaded before the server moved, a discovery
that read the file before a save, and another VAF process such as a CLI chat, which keeps its
tools for as long as it runs and takes no lock of this one: the token and its address are one
key-ring value, so they are always read together. An entry moved to another host without a new
token keeps none; the test button sends the stored token only to the origin it was stored for,
so a typo or a new server under an old name never receives it. A hand edit of `mcp_servers.json`
that moves the URL to another host needs the token entered again (or written into the file with
it); until then the editor shows no stored token. Removing a server removes its secrets only once
the file no longer lists it.

A token stored by an older release, without its address, still goes to the origin the entry
names, as before, until the next save of that server binds it to the saved address. A stored
value that opens with `{` is always read as the new format: one that cannot be read as such is
treated as damaged and sent nowhere, never as a bare token (a real token is opaque text, never a
JSON object).

Named boundaries:
- The guarantee across processes holds while every process that saves runs this release or
  newer. An older VAF still running, such as a web app not yet restarted after an update, saves
  a bare token, which another process may pair with the entry from before or after that save.
  That older process sends tokens to the wrong address on its own anyway; the gap closes when it
  restarts.
- An older release that reads a token stored this way sends the stored text as it is and gets a
  401; entering the token again there repairs it.

A server with a sign-in per account adds two kinds of entry: `mcp_server.<name>.oauth.<account>`
(one account's tokens and registered client, see "Sign-in per account") and
`mcp_server.<name>.oauth_client_secret` (the secret of a client registered by hand).

### One caller at a time on a local server

A local server process is shared by every caller in VAF (the raw `mcp_call`, discovery, the
registered tools), so one request at a time runs per process and every request carries its own
JSON-RPC id. Before, every call used the same id and nothing serialised them: two chats calling
the same tool at once could each read the other's answer. The stdio loop itself stays
hand-written (it works; moving it onto the SDK is a change of its own, with the Windows process
flags and the warm-process cache to carry).

What the loop reads from a server's output:

- The output is read as bytes, split only at a line feed, and decoded as UTF-8. A raw `\r`
  inside an answer is JSON whitespace and stays in its line, and a line ending in `\r\n` is
  read like one ending in `\n`. Before, the pipe was read in text mode, which also ends a line
  at a raw `\r` (an answer holding one was split into two lines that are not JSON, both
  skipped) and decodes with the locale's code page (on a Windows host with cp1252, an answer
  holding "Ő" read as no answer). Bytes that are not UTF-8 are replaced, so a log line of
  them is skipped like other log text and never ends a request. The server's stderr goes to
  the null device: nothing read it, and once 64 KB of log output had piled up in the pipe
  over the process's life, the server blocked on its next log write and never answered again.
- A line that is not JSON (log text) is skipped, as it always was. A line that is JSON but
  not an object (a stray `print(1)`, `null`, a status string such as `"server ready"`) is
  skipped too: a JSON-RPC message is an object. Before, such a value failed the call it was
  read in with a Python exception; a server that wrote one before every answer failed every
  call, and one written at startup failed the handshake and left the process cached without
  it.
- A line that is JSON the decoder cannot read (nested deeper than it allows, or holding an
  integer past Python's active digit limit, 4300 by default) ends the request with a parse
  error, code -32700, instead of being skipped, because it may be the answer itself. Such a
  line carries no id anybody can read, so whatever follows it on the stream (this request's
  real answer, say) belongs to nobody: the process is stopped and dropped from the cache, and
  the next call starts a fresh one on a clean stream. A process that answers normally is
  kept and reused.
- `isError: true` in a result makes the call's text start with `MCP Error:`, the same prefix
  the remote lane gives such a result and the shared result classifier reads as a failure,
  whatever the content looks like (with "the tool reported an error" when it carries no
  text, or only whitespace; both lanes build that line with `mcp_remote.error_line`).
  `isError` is read as the remote lane's SDK reads it: `true`, `1` and words such as
  `"yes"` or `"True"` are true; `false`, `0` and `"no"`/`"off"`/`"false"` are false; any
  other value, which the SDK refuses, reads as an error too. Other answers in an unexpected
  shape (an `error` that is a string, a `result` that is not an object, a text item whose
  `text` is not a string) come back as text.
- A call that waited for the server's lock, or for its server to start, after its caller gave
  up on it (the tool budget ran out, or the user pressed Stop) does not send its `tools/call`,
  so the tool does not run after its caller was told it did not finish. A server started for
  it whose handshake had not begun is stopped before any I/O; one already in its handshake is
  stopped when the handshake's wait sees that the caller gave up (below). A call that got past
  the last check before its caller gave up still sends its request. A listing (discovery, the
  connection test) is checked the same way, before its server starts and again before
  `tools/list`: a caller that gave up before either check keeps the listing from being
  sent, and one that gave up after the last check still sees it sent, and then ends like
  any request whose caller gave up.
- JSON-RPC batches are not read; VAF never sends one.

Every request has a deadline. `call_stdio(..., timeout=N)` and the stdio branch of
`list_server_tools(..., timeout=N)` give up on the server after N seconds; without a
`timeout` (or with one that is not a positive finite number) N is `tool_timeout_seconds`,
the dispatcher's budget for every MCP tool, so under the dispatcher the read and the caller
give up together. The deadline is taken once the call holds the server's lock (the wait for
the lock is the caller's own) and covers the start of a fresh process, the handshake,
`notifications/initialized`, the write of the request and every read. The caller giving up
ends it too: the wait looks at the cancel flag of `bounded_run` every 0.25 s, which
`run_bounded` raises at its own timeout or on Stop, and discovery and the connection test
raise for a listing they gave up on (`cancel_when`). At the deadline the process is stopped
and dropped, the lock is free, and the next call starts a fresh process; the call answers
`MCP Error: no answer within N s (code: -32001)`, or `Error: Failed to initialize MCP server
(no answer within N s)` when the deadline passed during the handshake (that text is built
locally once the deadline has passed, never taken from the server's answer, which may carry
the same code with words of its own), and the shared result classifier
reads both as a failure. A request whose deadline has already passed when it would be
written (a slow handshake used it up) is not written, so the tool does not run after its
time is up. A caller that gave up gets "No response from MCP server", which nobody reads any
more. The same retirement follows a request whose caller gave up, since the stream may still
receive the answer it no longer waits for, and the end of the server's output or a write
that failed: that pipe cannot be used again (measured before: a server that closed its
output and lived on failed every later call the same way, on the same process, until VAF
restarted). Measured before: an answer line that was not JSON
at all, a JSON scalar followed by silence, an answer holding a raw `\r`, a server whose
stderr had filled up, and a 200 KB request to a server that had stopped reading its input
each held the call, and every later call to that server, until VAF restarted.

The pipes are written and read on helper threads (one per write or line read, each ending
with its I/O, named `vaf-mcp-pipe`), and the request waits for them with its deadline. That
works the same on a Windows anonymous pipe, which `select` does not take and which has no
non-blocking mode; the client uses neither, and a test keeps it that way. Named boundaries:

- a descendant of the server that keeps the output pipe open after the stop (below) leaves
  one helper thread blocked on it until it lets go; the call and the lock are not held;
- the end of a server's output is seen only once no other process holds the pipe. A
  wrapper that runs the server as its child and waits (the `python.exe` of a Windows virtual
  environment, a shell script that does not `exec`) keeps it open, so a server behind one
  that closes its output and lives on is retired at the deadline with the -32001 answer
  instead, and the next call starts a fresh process (measured on the Windows CI runner, whose
  venv interpreter is such a launcher);
- a line is read up to 64 MiB and held in memory whole; a longer one ends the request with
  a -32700 error ("a line longer than 64 MiB") and retires the process, since the rest of
  it is still on the stream. Measured before the limit: a server that wrote one line
  without end grew the application by about 0.9 GB/s until the deadline. 64 MiB still
  holds a 48 MB file returned as base64 in one result. Only one decoded line is alive at a
  time, so the worst case is one line: text and ordinary JSON decode to about five to six
  times their size, and a line of empty JSON containers to about 26 times (measured: a
  line just under 64 MiB of `{},` grew the application by 1671 MiB, twenty of them in one
  request by 1673 MiB, against 3279 MiB while two decoded lines were held at once);
- two bounded steps can run past the deadline: replacing a cached process that has exited
  first stops what it left in its group (up to the 2 s grace and a SIGKILL), and the last
  line read is decoded whole (about 2 s for 64 MiB of deeply nested JSON, measured at
  0.033 s per MB);
- a server that ends its lines with a bare `\r` (no line feed) is not read: the stdio
  transport delimits messages by a newline;
- a call stopped at its deadline after it wrote may already have acted on the server; it is
  not retried;
- the remote lane keeps its own deadlines (a hard 120 s per call), which do not follow
  `tool_timeout_seconds`.

Stopping a server: it is the thread that owns the request that retires the process, under the
server's lock, so only the process that call was using is ever stopped. A listing still queued
for the lock when its caller gave up starts and asks nothing once it gets the lock, and stops
nothing (measured before the listings were cancelled this way: a connection test that timed
out while it was queued behind another account's call stopped that call). Retirement returns
at once; the stop runs on a background thread: SIGTERM to the process group, SIGKILL 2 s
later, then the reaping (measured before this: a 1 s connection test took 6 s against a
server that ignores SIGTERM). A process is retired once, however many failure paths reach it:
a second stop could signal a group whose leader the first one had already reaped. Every local
server leads its own process group (POSIX `start_new_session`, a new process group on
Windows), so on POSIX a launcher's child that inherited the output pipe and stayed in the
group is stopped with it; a descendant that left the group (`setsid`, a double fork into a
session of its own) keeps running. On Windows the process and its child tree are stopped
(psutil, else `taskkill /T`); a grandchild that detached from that tree keeps running. A
server whose cached process has exited has its group stopped, and waited for (bounded by the
2 s grace and a SIGKILL), before a fresh one replaces it: a child its launcher left behind is
stopped then too, and the two never overlap on what the old one still holds (a port, a lock
file). For the length of that stop the old process stays on the list the exit stops, so an
exit in that window still stops its group.

Named boundary: a launcher that exits once it has started its server, and leaves the server
running in its group on the pipe it inherited, counts as exited on the next call. Every call
after the first therefore stops that server, starts it again and does the handshake
(measured with a test launcher: four calls, four starts). The stop of the old group comes
first and is not bound by the call's deadline (up to the 2 s grace and a SIGKILL, as above),
so it can run past it; the start and the handshake get only what is left of the deadline.
A short deadline can therefore run out before the request is written; the call then answers
`Error: Failed to initialize MCP server (no answer within N s)`. What the server holds in
memory does not survive from one call to the next; what it saved to a file or a database
does. A launcher that waits for its server stays alive and is reused (measured: a shell
script that runs the server without `exec`, four calls, one start; the `python.exe` of a
Windows virtual environment is such a launcher, see above). The reason is that liveness is judged by the process VAF started. The
replacement signals the old group at once, inside the same call that found its leader
exited, while keeping such a server cached for later calls could leave its group id naming
another group after a wait of unbounded length.

Being in their own group, the servers are out of reach of a terminal's Ctrl+C and hangup, so
VAF stops them when it exits: at a normal exit (`atexit`), on the agent's signal shutdown,
which leaves through `os._exit` (`Agent.shutdown` calls `mcp_client.stop_shared_servers`),
and on the tray's quit, which stops its children's process trees. That includes servers whose
stop was still in flight, which a daemon thread cannot finish once the interpreter exits, and
the group of a cached server whose own process has already exited, so a child its launcher
left behind goes too. From the moment the stop begins no server is started; one whose start
was already under way is waited for (up to 1 s) and stopped with the rest, without its
handshake, and a start that outlasts the wait kills its own server and its group when it
ends, at once and without a grace: that server was never used, and the start's thread does
not outlive the interpreter. Named boundary: that last stop needs the start to end, so a
server whose start is still running when VAF leaves (a normal exit once its exit handlers
are done, or the signal shutdown's `os._exit`), or whose start the signal handler
interrupted on that same thread (the handler then waits out the 1 s for a start it cannot
finish), outlives VAF unless it exits on the end of its stdin. A server that ignores the end
of its stdin outlives a VAF that is killed (SIGKILL, an unhandled SIGTERM or SIGHUP) or
crashes, since nothing of VAF runs then; one that follows the stdio transport exits on that
end of input.

`tests/test_mcp_stdio_odd_lines.py` and `tests/test_mcp_stdio_deadline.py` guard this
against stub server processes, with the client's `select`-style calls made to fail as on a
Windows pipe, and with a seeded fuzz of the reader against a reference model.

Naming is `mcp_<server>_<tool>` (e.g. `mcp_filesystem_read_file`): unambiguous, no dotted names in
LLM tool schemas, and the `mcp_` prefix marks it as external at a glance.

## Managing servers in the UI

A server's command, address, variable names and error text are shown to administrators only; any
other account sees its name and state (`mcp_registry.servers_for_display`), and of the address of
a server it can sign in to the scheme, host and port (`mcp_remote.address_origin`), or nothing when
the host holds a character no host name has. Blanks around an address in `mcp_servers.json` are
ignored. A failed call names the server and never more of its
address than the host.

Admins can manage servers without editing JSON by hand: **Settings → Advanced → MCP** lists the
configured servers (with a connection status dot and tool count per server) and lets you add, edit, or
remove a server through a form (name, transport, command or URL, an access token for a remote server,
enabled, `permission_level`), or paste a standard `{ "mcpServers": { … } }` config block (the format
used by Claude Desktop / Cursor: `command` + `args` + `env` for a local server, `url` + `type` +
`headers` for a remote one, whose bearer token fills the token field) into the panel to auto-fill the
form. The token field starts empty and says when a token is stored for the server's address;
leaving it empty keeps it.
For a remote server the form also sets the sign-in: none or one token for everybody, or every
account signing in on its own, with an optional hand-registered client (ID and a write-only
secret) and the redirect address such a client needs. The editor's test of such a server runs as
the tester's own account when it has signed in, never as another's, and reads a 401 from a server
nobody signed in to yet as "reachable, every account has to sign in". The server card says how many
accounts signed in at the server's current address.
Env values come back empty for the same reason, and an empty value keeps the stored one. Saving
keeps the keys the form does not show (`tool_permissions`). The
Advanced-tab row shows "N connected / M configured" at a glance. Saving writes `mcp_servers.json` and
hot-reloads the tools immediately (no restart); the underlying manifest is the same file described
above, so manual edits and the UI are interchangeable. Editing the manifest directly still takes
effect on the next reload. See [WEB_UI.md](../web-ui/WEB_UI.md) for the Settings layout and
[WEBUI_WEBSOCKET_FLOW.md](../web-ui/WEBUI_WEBSOCKET_FLOW.md) for the underlying messages.

## Permissions

MCP tools use VAF's normal tool contract (see [TOOL_ROUTER_ARCHITECTURE.md](TOOL_ROUTER_ARCHITECTURE.md)),
so the same gates apply. The default is **`write`**, which routes the tool through the plan gate (the
agent must write a plan before acting - see [CONTEXT_MANAGEMENT.md](../memory/CONTEXT_MANAGEMENT.md)) while staying
usable unattended. Override per server:

- **`write`** (default) - plan-gated, no per-call prompt, works in automations/headless.
- **`dangerous`** - adds a confirmation prompt on every call; in non-interactive contexts
  (automations, headless, CI) a `dangerous` tool returns `[ERROR] requires confirmation`. Reserve it
  for untrusted servers you only run interactively.
- **`read`** - read-only, no gate, no prompt (e.g. a safe search/lookup server).

The level is **per server** by default. For finer control, add a `tool_permissions` map to a server
entry to override individual tools (the rest fall back to the server level) - manifest only, no UI:

```json
"filesystem": {
  "command": "npx -y @modelcontextprotocol/server-filesystem /path",
  "permission_level": "read",
  "tool_permissions": { "write_file": "dangerous", "move_file": "write" }
}
```

## Settings

- `mcp_native_tools_enabled` (default `true`) - kill-switch for the whole registration step and
  for the registered servers through `mcp_call`; only a `server_url` without a login is still
  reached by `mcp_call` when it is off.
- `mcp_discovery_timeout_seconds` (default `5`) - the parallel-discovery deadline.
- `mcp_oauth_callback_base_url` (default empty) - the base of the sign-in's redirect address behind
  a reverse proxy; empty derives it like the email and cloud sign-ins.

All three are admin-only (the `mcp_` prefix in `Config.GLOBAL_CONFIG_KEY_PREFIXES`): they are one
setting for the whole instance, and the last one decides where every account's authorization code
is sent.

## How it fits

Once registered, MCP tools live in the agent's tool registry like any native tool: they are offered to
the LLM in the same mixed tool list and appear in `list_tools`. Native tools stay fully in-process
(<1ms); MCP tools reuse a shared, warm server process per server (cached), so repeated calls do not
re-spawn.

## Scope: the `tools/` layer, not the `tasks/` layer

VAF drives MCP tools through a synchronous `tools/call`. MCP also defines an **optional task
augmentation** (`tasks/*` - for long-running operations that stream progress through multiple states);
VAF does **not** implement it. A tool that advertises `execution.taskSupport: "required"` in
`tools/list` can never run over a plain `tools/call`, so it is **skipped at discovery** rather than
offered to the LLM as an always-failing tool (tools that mark it `forbidden`, `optional`, or leave it
unset run normally). This affects only servers that hard-require the task layer - none of the common
real-world servers do; it shows up mainly in the reference "everything" test server's research demo.

## VAF also ships one MCP server: the room bridge

Everything above is VAF as an MCP CLIENT. The one MCP server VAF ships travels the
other way: the downloadable A2A guest client (`examples/12_a2a_wire_peer.py`, served
by every room host at `/api/a2a/client.py`) has an `mcp` subcommand that serves the
room verbs to a foreign MCP host over stdio - a hand-rolled loop speaking exactly the
subset the client half of this document uses (`initialize` with protocol revision
`2024-11-05`, `tools/list`, `tools/call`, `ping`), standard library only. A
Claude Desktop, Claude Code or Cursor on a machine without VAF configures
`{"command": "python3", "args": ["a2a_client.py", "mcp"]}` and gets the room as
`a2a_*` tools. Details and the tool list live in
[A2A_PROTOCOL.md](A2A_PROTOCOL.md) under "Joining without VAF". The suite proves
interop by consuming the bridge through VAF's own `mcp_call` client.
