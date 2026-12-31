# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Every uvicorn the product starts passes the shared WebSocket frame ceiling.

One uvicorn had 200 MB while the tray (main port AND the internal 8005 channel
the HTTPS proxy relays into) and the proxy's front listener built their own
uvicorn.Config without it - so on the desktop and LAN paths uploads died at
uvicorn's 16 MB default, mid-transfer, with nothing but the reconnect banner.
The value lives ONCE (log_helper.WS_MAX_SIZE_BYTES); this pin walks every
uvicorn.Config call and fails on any site that neither passes the constant nor
carries a named exemption comment (pattern: test_terminal_spawn_lifetime).

Every site takes it from one function, vaf.network.door.listener_options, together with the
redacting log_config and the WebSocket implementation the door names, so a sixth listener cannot
forget one of the three.
"""
import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _uvicorn_config_sites():
    """(file, line, window) for every uvicorn.Config( call in the product tree."""
    sites = []
    for path in (ROOT / "vaf").rglob("*.py"):
        if path.name == "log_helper.py":
            # The definer: its docstrings MENTION uvicorn.Config, they never call it.
            continue
        text = path.read_bytes().decode("utf-8", errors="replace")
        if "uvicorn.Config(" not in text:
            continue
        for m in re.finditer(r"uvicorn\.Config\(", text):
            line = text.count("\n", 0, m.start()) + 1
            window = text[m.start(): m.start() + 800]
            sites.append((path.relative_to(ROOT).as_posix(), line, window))
    return sites


def test_the_constant_is_defined_once_and_is_200mb():
    from vaf.core.log_helper import WS_MAX_SIZE_BYTES

    assert WS_MAX_SIZE_BYTES == 200 * 1024 * 1024
    # ONE definition: a second literal would be the next silent divergence.
    definers = []
    for path in (ROOT / "vaf").rglob("*.py"):
        text = path.read_bytes().decode("utf-8", errors="replace")
        if re.search(r"^WS_MAX_SIZE_BYTES\s*=", text, re.M):
            definers.append(path.name)
    assert definers == ["log_helper.py"], f"WS_MAX_SIZE_BYTES defined in {definers}"


def _config_call(file, line):
    """The census site's uvicorn.Config call, read with ast."""
    text = (ROOT / file).read_bytes().decode("utf-8")
    for node in ast.walk(ast.parse(text)):
        func = getattr(node, "func", None)
        if (isinstance(node, ast.Call) and isinstance(func, ast.Attribute)
                and func.attr == "Config" and isinstance(func.value, ast.Name)
                and func.value.id == "uvicorn" and node.lineno == line):
            return node
    raise AssertionError(f"{file}:{line}: the census found a uvicorn.Config ast does not see")


def _called(node) -> str:
    """The name a call calls, "" for anything else."""
    if not isinstance(node, ast.Call):
        return ""
    return getattr(node.func, "id", None) or getattr(node.func, "attr", None) or ""


def _spreads_the_shared_options(call) -> bool:
    """`**listener_options(...)`, or the proxy's `**(listener_options() | door_options())`: the
    calls themselves, so nothing between them can put another value in."""
    for kw in call.keywords:
        value = kw.value
        if kw.arg is None and (_called(value) == "listener_options" or (
                isinstance(value, ast.BinOp) and isinstance(value.op, ast.BitOr)
                and (_called(value.left), _called(value.right)) == ("listener_options", "door_options"))):
            return True
    return False


def test_every_uvicorn_config_takes_the_shared_options():
    """And writes none of them by hand beside it. Each of the three was forgotten somewhere once:
    a listener without the frame limit dropped an upload above about 12 MB in the middle, with only
    the reconnect banner; one without the redacting log_config re-ran dictConfig with uvicorn's
    defaults and strips the token filter from every other server in the process (measured: full
    /ws?token=<jwt> lines, the desktop's live admin token among them, in tray_debug.log); one that
    leaves the WebSocket implementation to uvicorn took a protocol that never made a sender wait
    from 0.50.0 to 0.52.0, and a socket to a client that read nothing grew the process until the
    out-of-memory killer ended it. MUTATION: build the tray's 8005 Config without
    `**listener_options(...)`, pass `ws="auto"` beside it, or write
    `**(listener_options("warning") | {"ws": "auto"})` - red."""
    sites = _uvicorn_config_sites()
    assert len(sites) >= 5, f"uvicorn.Config census shrank unexpectedly: {[s[:2] for s in sites]}"
    offenders = []
    for file, line, _window in sites:
        call = _config_call(file, line)
        by_hand = {kw.arg for kw in call.keywords} & {"ws", "ws_max_size", "log_config"}
        if by_hand or not _spreads_the_shared_options(call):
            offenders.append(f"{file}:{line}")
    assert not offenders, (
        f"uvicorn.Config without **listener_options() (vaf.network.door), or with one of its values "
        f"written by hand: {offenders}")


def test_the_shared_options_hold_all_three():
    """MUTATION: drop one from `listener_options` - red."""
    from vaf.core.log_helper import WS_MAX_SIZE_BYTES
    from vaf.network import door
    options = door.listener_options("warning")
    assert (options["ws_max_size"], options["ws"]) == (WS_MAX_SIZE_BYTES, door.WS_PROTOCOL)
    assert options["log_level"] == "warning" and options["use_colors"] is False
    assert "redact_secrets" in options["log_config"]["filters"]
    assert all("redact_secrets" in handler["filters"]
               for handler in options["log_config"]["handlers"].values())


def test_attachment_gates_share_the_number():
    """Client (before base64) and server (after decode) gate at the same 100 MB;
    a drifted pair silently re-opens the dropped-socket window between them."""
    server = (ROOT / "vaf" / "harness" / "web_server.py").read_bytes().decode("utf-8")
    assert "_MAX_ATTACH_BYTES = MAX_ATTACHMENT_BYTES" in server
    from vaf.core.session import MAX_ATTACHMENT_BYTES
    assert MAX_ATTACHMENT_BYTES == 100 * 1024 * 1024
    m = re.search(r"if len\(decoded_data\) > _MAX_ATTACH_BYTES:", server)
    assert m, "the server-side attachment gate is gone"
    page = (ROOT / "web" / "app" / "page.tsx").read_bytes().decode("utf-8")
    assert "MAX_ATTACH_BYTES = 100 * 1024 * 1024" in page, \
        "the client-side attachment gate drifted or vanished"
    assert "fileTooLargeToAttach" in page, "the size refusal lost its message"
