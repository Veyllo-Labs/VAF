# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""download_file: a file from the web, saved as-is into the person's own files.

A jar, an archive, a texture pack or a PDF could only be downloaded with a shell command
(measured in a long build session: every download was a curl through host_bash, an account
permission outside the file jail). This tool writes under the WRITE jail instead
(`file_access = "write"`): a relative path means the chat's workspace, and nothing lands
outside the caller's own tree.

A tool of its own rather than a parameter of webfetch, deliberately: reading a page writes
nothing, and a write parameter would have put the whole page reader under the write jail and
into the lanes that must not create files (a thinking run proposes, it does not download).

At most MAX_DOWNLOAD_BYTES, checked against the declared length before anything is written and
again while streaming. The file is put in place when it is complete (`path_jail.replacing_below`),
in the folder that was judged; every failure leaves the folder as it was.
"""
import os
from pathlib import Path
from urllib.parse import urlparse

from vaf.tools.base import BaseTool

MAX_DOWNLOAD_BYTES = 500 * 1024 * 1024


class DownloadFileTool(BaseTool):
    name = "download_file"
    category = "web"
    permission_level = "write"
    side_effect_class = "reversible"
    identity_kwargs = ("user_role", "user_scope_id", "username")
    file_access = "write"
    description = (
        "Download a file from a URL (an archive, an image, a PDF, a jar) and save it as-is. "
        "`save_to` is where it goes: a path relative to this chat's workspace, or an absolute "
        "path in your files; a folder (ending in '/') keeps the file's own name, and leaving it "
        "out saves into the workspace under that name. To READ a page, use webfetch instead."
    )
    parameters = {
        "type": "object",
        "properties": {
            "url": {"type": "string", "description": "The file's URL."},
            "save_to": {"type": "string", "description": "Where to save it (default: this chat's workspace)."},
            "timeout": {"type": "integer", "description": "Seconds without data before giving up (default 60)."},
        },
        "required": ["url"],
    }
    input_aliases = {"save_to": ["path", "destination", "target"]}

    def budget_seconds(self, args):
        # A large file takes minutes; `timeout` bounds the silence between chunks, not the
        # whole transfer.
        return 900

    def run(self, **kwargs) -> str:
        import requests
        from vaf.core.subagent_ipc import get_current_session_id
        from vaf.network.egress import EgressRefused, egress_session
        from vaf.tools._browser_headers import browser_headers
        from vaf.core.path_jail import (PathEscape, describe_error, folder_error, is_remote_path,
                                        replacing_below)
        from vaf.tools.filesystem import is_safe_path, place_allowed

        url = str(kwargs.get("url") or "").strip()
        if not url:
            return "Error: no URL given."
        if not urlparse(url).scheme:
            url = "https://" + url
        try:
            timeout = max(5, min(int(kwargs.get("timeout") or 60), 600))
        except (TypeError, ValueError):
            timeout = 60

        save_to = str(kwargs.get("save_to") or "").strip()
        # Refused before the folder probe below, which on Windows would already contact a share.
        if is_remote_path(save_to):
            from vaf.tools.filesystem import REMOTE_PATH_REFUSAL
            return REMOTE_PATH_REFUSAL
        session_id = get_current_session_id()
        target = Path(os.path.expanduser(save_to)) if save_to else Path("")
        if not save_to or not target.is_absolute():
            ws = None
            if session_id:
                from vaf.core.session import chat_output_dir
                try:
                    ws = chat_output_dir(session_id)
                except PathEscape as e:
                    return f"Error: {e} Or pass an absolute save_to."
                except Exception:
                    ws = None
            if not ws:
                return ("Error: without an absolute save_to the file goes to this chat's "
                        "workspace, and this chat has none. Pass an absolute path.")
            target = Path(ws) / save_to if save_to else Path(ws)
        name = Path(urlparse(url).path).name or "download"
        if not save_to or save_to.endswith(("/", "\\")) or target.is_dir():
            target = target / name
        safe, resolved = is_safe_path(str(target))
        if not safe:
            return resolved
        target = Path(resolved)
        try:
            folder, name, refusal = place_allowed(resolved)
        except OSError as e:
            refusal = describe_error(e)
        if refusal:
            return f"Error: nothing was saved to {target}: {refusal}"
        written = 0
        kind = ""
        try:
            # Through the destination guard: only http(s), and never this machine or the
            # cloud metadata service, on the first request or after any redirect.
            with egress_session(username=kwargs.get("username") or "") as http, \
                    http.get(url, headers=browser_headers(), timeout=timeout, stream=True,
                             allow_redirects=True) as res:
                if res.status_code != 200:
                    return f"Error: the site answered {res.status_code}; nothing was saved."
                try:
                    declared = int(res.headers.get("Content-Length") or 0)
                except (TypeError, ValueError):
                    declared = 0    # malformed: the streaming cap below still holds
                if declared > MAX_DOWNLOAD_BYTES:
                    return (f"Error: the file is {declared} bytes, more than the "
                            f"{MAX_DOWNLOAD_BYTES} a download may be; nothing was saved.")
                kind = res.headers.get("Content-Type", "")
                with replacing_below(folder, name, create=True) as fh:
                    for chunk in res.iter_content(chunk_size=256 * 1024):
                        if not chunk:
                            continue
                        written += len(chunk)
                        if written > MAX_DOWNLOAD_BYTES:
                            raise ValueError(f"more than {MAX_DOWNLOAD_BYTES} bytes")
                        fh.write(chunk)
        except EgressRefused as e:
            return f"Error: {e} Nothing was saved."
        except requests.exceptions.SSLError as e:
            return (f"Error: the site's TLS certificate could not be verified, so nothing was "
                    f"saved ({e}).")
        except Exception as e:
            # A requests error is an OSError too, and its text is about the site.
            ours = (isinstance(e, (OSError, PathEscape))
                    and not isinstance(e, requests.exceptions.RequestException))
            return (f"Error downloading {url}: {folder_error(e, target) if ours else e}; "
                    "nothing was saved.")
        if session_id:
            try:
                from vaf.core.agent_events import announce_file
                announce_file(session_id, str(target), title=target.name)
            except Exception:
                pass
        return f"Saved {written} bytes to {target}" + (f" ({kind})" if kind else "") + "."
