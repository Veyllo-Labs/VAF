# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""`vaf users`: the accounts that can sign in to this VAF, from the terminal.

`list` shows them with their role, whether their second factor is set up, and whether their
record still verifies (vaf/auth/account_seal.py). It sits behind the terminal door like
`vaf secrets`.

`reset-password NAME` is the way back in when an admin's password is gone, which no web
page can be: the admin is the one who resets the others. It needs a PERSON at the terminal
(stdin a tty), never a script or the agent's shell, and a proof: the admin password, or
the recovery key from VAF-BackThisUp.md (`--recovery-key`), which is what an owner who
forgot the password still has. The terminal door alone is not used here on purpose: it
opens for a caller without a terminal, and it asks for exactly the password that is gone.
The reset sets a new password, makes the second factor be set up again at the next login,
and re-seals the record as it stands now; a record that was changed outside VAF is shown
and asked about first. Whoever is not this machine's owner replaces that password at the next
sign-in, because somebody else typed it here; `--keep` leaves it in force. When the account has a
Veyllo App paired it asks whether to disconnect it, or `--disconnect-apps` and `--keep-apps` say so. Every reset is the
security events `password_changed` and `second_factor_changed`.

`sessions NAME` lists the account's live sessions (browsers, this computer, tokens for
programs) and `sign-out NAME` ends every one of them, both behind the terminal door; the
running VAF is asked to close the account's open chats, as after a reset.

`token NAME --label TEXT` makes a token for programs: a script or a program on another
machine sends it as `Authorization: Bearer <token>` and acts as the account. It needs what a
reset needs (a person at the terminal, the admin password or the recovery key), because the
terminal door alone opens for a caller without a terminal. The token is printed once; it is
listed with the sessions and revoked there, in Settings, Account, or by `sign-out`. Every
token is the security event `program_token_created`, which names the proof.

`delete NAME` deletes an account and asks what becomes of its data: kept (the default), or deleted
for good (`--delete-data`), which has the name typed again. `kept` lists the deleted accounts whose
data is still there and `delete-kept CODE` deletes that of one of them. A person at the terminal
and the admin password, as above. A running VAF does the work through its own route, because only
it can stop the account's turns and sockets; without one this command calls the same function
itself (vaf/auth/user_admin.py). Any other failure changes nothing, except that an answer that
never came leaves open what happened, and the text says that.

`tools NAME` shows which tools and workflows an account may use, and changes it with an option:
what Settings, Users, "Edit user" does. Showing opens like the list, changing needs a person at the
terminal and the admin password. A running VAF stores it through its own route, because only it can
stop work that lost its right; a VAF that runs and refuses or does not answer is never gone round.

Output is ASCII only: a Windows console in cp1252 cannot print more.
"""
import asyncio
import getpass
from typing import Optional

import typer

from vaf.cli.ui import UI

app = typer.Typer(help="The accounts that can sign in to this VAF.")

_MAX_ATTEMPTS = 3


@app.callback()
def _group():
    """The accounts that can sign in to this VAF."""


def _accounts() -> list:
    from sqlalchemy import select

    from vaf.auth import account_seal, sign_in_state
    from vaf.auth.database import get_auth_db
    from vaf.auth.models import LocalUser

    async def _load():
        async with get_auth_db() as db:
            users = (await db.execute(select(LocalUser).order_by(LocalUser.username))).scalars().all()
            return [{"username": u.username, "role": u.role, "active": bool(u.is_active),
                     "twofa": sign_in_state.factor_is_set_up(u),
                     "codes": sign_in_state.codes_left(u), "due": sign_in_state.must_change(u),
                     "sealed": account_seal.is_sealed(u)} for u in users]

    return asyncio.run(_load())


@app.command("list")
def list_users():
    """The accounts, their role and whether their record still verifies."""
    from vaf.cli.gate import require_admin_password
    if not require_admin_password():
        raise typer.Exit(1)
    try:
        rows = _accounts()
    except Exception as e:
        UI.error(f"The accounts could not be read: {e}")
        raise typer.Exit(1)
    if not rows:
        UI.info("No accounts yet. `vaf setup` creates the admin.")
        return
    for r in rows:
        state = "" if r["active"] else "  (deactivated)"
        codes = f"{r['codes']} backup code" + ("" if r["codes"] == 1 else "s") + " left"
        twofa = f"2FA on, {codes}" if r["twofa"] else "2FA not set up"
        twofa += ", must choose a new password" if r["due"] else ""
        record = "" if r["sealed"] else "  RECORD CHANGED OUTSIDE VAF"
        print(f"{r['username']}: {r['role']}, {twofa}{state}{record}")


def _no_account(username: str, *, any_more: bool = False) -> None:
    """The one not-found message. `any_more`: the account was there when the command started
    and is gone now, so the person learns that nothing was changed. The hint starts a line of
    its own: wrapped at 80 columns it otherwise split `vaf users list` across two lines,
    wherever a longer name pushed it."""
    if any_more:
        UI.error(f"No account named {username!r} any more, so nothing was changed.\n"
                 "`vaf users list` shows the accounts.")
    else:
        UI.error(f"No account named {username!r}.\n`vaf users list` shows the accounts.")


def _proof(recovery_key: bool, action: str = "password reset",
           nothing_done: str = "No password was set.") -> str:
    """What proved the caller, or '' when nothing did. A person at the terminal only.
    `action` names what is being proved for, in the refusals and the security log;
    `nothing_done` closes the refusal after the last wrong password."""
    from vaf.auth.owner_password import stored_hash
    from vaf.cli.gate import is_interactive, refuse_agent_command
    if refuse_agent_command():
        # Before the terminal check: the agent can give its command a terminal of its own.
        return ""
    if not is_interactive():
        UI.error(f"A {action} needs a person at the terminal: it does not run from a "
                 "script or the agent's shell.")
        return ""
    if recovery_key:
        from vaf.core.recovery_kit import recovery_wrap_path, unwrap_with_secret
        if not recovery_wrap_path().exists():
            UI.error(f"No recovery file at {recovery_wrap_path()}; restore it from your backup first.")
            return ""
        try:
            secret = getpass.getpass("Recovery key (from VAF-BackThisUp.md): ").strip()
        except (EOFError, KeyboardInterrupt):
            # Like the admin password prompt: no proof, exit 1, and the next line starts on a
            # line of its own (getpass echoes no newline).
            print()
            return ""
        if secret and unwrap_with_secret(secret) is not None:
            return "recovery key"
        UI.error("That key does not open the recovery file.")
        _log_failed_proof("recovery key", action)
        return ""
    stored, unreadable = stored_hash()
    if unreadable:
        UI.error("The key store cannot be read, so the password cannot be checked.")
        return ""
    if not stored:
        UI.error("No admin password is recorded on this machine to check against. "
                 "Use --recovery-key.")
        return ""
    from vaf.auth.crypto import verify_password
    for remaining in range(_MAX_ATTEMPTS, 0, -1):
        try:
            entered = getpass.getpass("VAF admin password (or Ctrl+C, then --recovery-key): ")
        except (EOFError, KeyboardInterrupt):
            print()
            return ""
        if entered and verify_password(stored, entered):
            return "admin password"
        UI.error(f"Wrong password. {remaining - 1} attempt(s) left.")
    _log_failed_proof("admin password", action)
    UI.info(f"{nothing_done} Run the command again.")
    return ""


def _log_failed_proof(what: str, action: str = "password reset") -> None:
    try:
        from vaf.core.security_events import log_security_event
        log_security_event("cli_password_gate_failed",
                           detail=f"{action[:1].upper()}{action[1:]} refused at the terminal: wrong {what}")
    except Exception:
        pass


def _new_password() -> Optional[str]:
    """Asked twice; judged by the one rule every door uses (length, and not a common one).
    The password; "" after the last failed attempt; None when the person cancelled (Ctrl+C
    or end of input), which is a choice like a declined confirm, not a failure."""
    from vaf.auth.user_admin import MIN_PASSWORD_LEN, UserAdminError, validate_password
    for _ in range(_MAX_ATTEMPTS):
        try:
            first = getpass.getpass(f"New password (at least {MIN_PASSWORD_LEN} characters): ")
            try:
                validate_password(first)
            except UserAdminError as e:
                UI.error(e.message)
                continue
            again = getpass.getpass("Again: ")
        except (EOFError, KeyboardInterrupt):
            # getpass echoes no newline, so the next line would start on the prompt's.
            print()
            return None
        if again != first:
            UI.error("The two did not match.")
            continue
        return first
    return ""


def _confirmed(question: str) -> bool:
    """typer.confirm, with Ctrl+C or end of input read as "no" instead of `Aborted.` and
    exit 1. `typer.Abort`, not click's: recent typer carries its own copy of click."""
    try:
        return typer.confirm(question, default=False)
    except (typer.Abort, EOFError, KeyboardInterrupt):
        print()
        return False


@app.command("reset-password")
def reset_password(
    username: str = typer.Argument(..., help="The account to reset"),
    recovery_key: bool = typer.Option(False, "--recovery-key",
                                      help="Prove it with the recovery key from VAF-BackThisUp.md "
                                           "instead of the admin password"),
    keep: bool = typer.Option(False, "--keep",
                              help="The password you type stays. Without it, everybody but this "
                                   "machine's owner chooses a new one at the next sign-in"),
    apps: Optional[bool] = typer.Option(None, "--disconnect-apps/--keep-apps",
                                        help="Whether the account's paired Veyllo Apps are "
                                             "disconnected. Without either the command asks when "
                                             "one is paired, and keeps them when nobody can answer"),
):
    """A new password for an account; its second factor is set up again at the next login."""
    proof = _proof(recovery_key)
    if not proof:
        raise typer.Exit(1)

    from vaf.auth.database import get_auth_db
    from vaf.auth.user_admin import (UserAdminError, find_user, reset_password_from_terminal,
                                     terminal_reset_view)

    async def _check():
        async with get_auth_db() as db:
            user = await find_user(db, username)
            if user is None:
                return None
            return terminal_reset_view(user), str(user.user_scope_id or "")

    try:
        found = asyncio.run(_check())
    except UserAdminError as e:
        UI.error(e.message)
        raise typer.Exit(1)
    except Exception as e:
        UI.error(f"The accounts could not be read: {e}")
        raise typer.Exit(1)
    if found is None:
        _no_account(username)
        raise typer.Exit(1)
    seen, scope = found
    if not seen["sealed"]:
        UI.warning(f"This account's record was changed outside VAF. {_what_it_is_now(seen)} "
                   "Resetting it accepts the record as it stands.")
        if not _confirmed("Reset it anyway?"):
            UI.info("Cancelled.")
            raise typer.Exit(0)

    password = _new_password()
    if password is None:
        UI.info("Cancelled.")
        raise typer.Exit(0)
    if not password:
        UI.info("No password was set. Run the command again.")
        raise typer.Exit(1)
    disconnect = _apps_shall_go(scope, username, apps)

    async def _reset():
        async with get_auth_db() as db:
            user = await find_user(db, username)
            if user is None:
                return None
            # `seen` is the record as shown (and, changed outside VAF, as confirmed): the
            # reset refuses one that changed while the password was typed.
            return str(user.id), await reset_password_from_terminal(
                db, user, password, seen=seen, keep=keep)

    # Two loops with every prompt between them, on purpose. The database engine follows the
    # running loop (vaf/memory/database.py), so a second asyncio.run is safe. A prompt INSIDE a
    # running loop does not hear the first Ctrl+C on Python 3.11+: asyncio.run's SIGINT handler
    # only cancels the main task, which a blocking getpass cannot notice until its next await.
    try:
        done = asyncio.run(_reset())
    except UserAdminError as e:
        if e.code == "account_gone":
            _no_account(username, any_more=True)
        else:
            UI.error(e.message)
        raise typer.Exit(1)
    except Exception as e:
        # The type only. A database error's text carries the statement and, on an engine that
        # shows them, its parameters: here the new password's hash and the seal.
        UI.error(f"The password could not be reset ({type(e).__name__}). Run the command again.")
        raise typer.Exit(1)
    if not done:
        _no_account(username, any_more=True)
        raise typer.Exit(1)
    user_id, after = done
    try:
        from vaf.core.security_events import log_security_event
        for kind in ("password_changed", "second_factor_changed"):
            log_security_event(kind, username=username,
                               detail=f"reset in a terminal on this machine ({proof})")
    except Exception:
        pass
    why_not = _close_open_connections(user_id)
    chooses = (f" {_ascii(username)} chooses a password of their own at the next sign-in."
               if after["must_change"] else "")
    if why_not is None:
        UI.success(f"New password set for {username}. Every device signed in to it is signed out, "
                   f"and the second factor is set up again at the next login.{chooses}")
    else:
        UI.success(f"New password set for {username}. Its sessions ended, and the second factor is "
                   f"set up again at the next login.{chooses}")
        UI.warning(f"VAF did not confirm that the account's open connections were closed ({why_not}). "
                   "A device with a chat still open keeps it until VAF restarts: restart VAF now.")
    if after["copied"] is False:
        UI.warning("The terminal could not store the new password for itself, so vaf in a terminal "
                   "still asks for the old one. Sign in once in the web interface, or run this "
                   "command again.")
    if disconnect:
        gone = _disconnect_apps(user_id, scope)
        if gone is None:
            UI.warning(f"The Veyllo Apps of {_ascii(username)} are still connected. `vaf devices list` "
                       "shows them, `vaf devices remove` takes one away.")
        else:
            UI.success("No Veyllo App is paired, so there is nothing to disconnect." if not gone else
                       f"{_apps_count(gone)} disconnected. To use VAF there again, pair anew.")


def _apps_count(n: int) -> str:
    return f"{n} Veyllo App" + ("" if n == 1 else "s")


def _apps_shall_go(scope: str, username: str, wanted: Optional[bool]) -> bool:
    """Whether the account's paired Veyllo Apps are disconnected with the reset. VAF cannot know
    whether somebody wants another password or a phone was stolen, so the person says it: by an
    option, or asked here. "No" is what stands without an answer."""
    from vaf.cli.gate import is_interactive
    from vaf.core.app_link import devices
    counts = devices.count_by_account()
    count = None if counts is None else counts.get(scope, 0)
    name = _ascii(username)
    if wanted is not None:
        return wanted           # also without an app: a pairing that is open ends with it
    if count == 0:
        return False
    have = (f"{name} has {_apps_count(count)} paired." if count else
            f"Whether {name} has a Veyllo App paired cannot be read right now.")
    if not is_interactive():
        UI.info(f"{have} Nothing is disconnected; --disconnect-apps does it.")
        return False
    UI.info(f"{have} Disconnect when a device is lost or stolen, or a stranger had access. A "
            "disconnected Veyllo App has to be paired again.")
    return _confirmed("Disconnect?")


def _disconnect_apps(user_id: str, scope: str) -> Optional[int]:
    """Disconnect the account's Veyllo Apps and say how many, None when that failed. The running VAF
    does it, because it holds their connections and an open pairing; without one, or when it does not
    say how many (an older one does not know the field), this process removes them from the list, which
    a running VAF reads again within seconds."""
    from vaf.cli.cmd.devices import ask_running_vaf
    try:
        answer = ask_running_vaf("POST", f"/api/users/{user_id}/sign-out", json={"disconnect_apps": True})
        gone = answer[1].get("apps_disconnected") if answer and answer[0] == 200 else None
        if isinstance(gone, int):
            return gone
    except Exception:
        pass
    try:
        from vaf.core.app_link import pairing
        return pairing.disconnect_account(scope, by="", reason="password reset in a terminal")
    except Exception:
        return None


def _what_it_is_now(seen: dict) -> str:
    """Which account a person is about to accept as it stands. The scope makes it the owner's,
    whatever the role says, so that comes first."""
    if seen["owner"]:
        return ("As it stands now, it is the account of this machine's owner: whoever signs in with "
                "it sees the owner's chats and files and may change every setting.")
    if seen["admin"]:
        return f"As it stands now, it is an administrator (role {seen['role']!r})."
    return f"As it stands now, its role is {seen['role']!r}."


def _close_open_connections(user_id: str):
    """Ask the running VAF to close the account's open connections: this command ended the
    sessions in the database, but only the service holds the sockets, and a socket is checked
    only at its handshake. Through the same loopback lane the other commands use
    (`internal_api_base`), as the machine owner. None when done, or when no VAF runs (nothing
    is open then); otherwise why not."""
    import requests

    from vaf.core.parent_relay import internal_api_base
    try:
        # Never through a proxy from the environment: this call does not leave the machine,
        # and with HTTP_PROXY set and no loopback exception it went to the proxy and failed
        # like a VAF that is not running.
        with requests.Session() as session:
            session.trust_env = False
            r = session.post(f"{internal_api_base()}/api/users/{user_id}/sign-out", timeout=10)
    except requests.RequestException as e:
        # Only a refused connection means nothing listens. A timeout, a TLS or proxy failure
        # are also ConnectionErrors in requests, and they mean a VAF may run and hold the
        # sockets: those get the restart warning.
        return None if _refused(e) else f"no answer: {type(e).__name__}"
    if r.status_code == 200:
        return None
    return f"it answered {r.status_code}"


def _refused(exc: BaseException) -> bool:
    """Whether a requests error is a refused connection: a ConnectionRefusedError somewhere
    in its chain (requests wraps urllib3's MaxRetryError, which wraps NewConnectionError)."""
    from vaf.core.connection_failure import error_chain
    return any(isinstance(e, ConnectionRefusedError) for e in error_chain(exc))


# ── sessions, signing out, tokens for programs ───────────────────────────────────────

_KIND_WORDS = {"browser": "browser", "this_machine": "this computer", "program": "program"}


def _ascii(text) -> str:
    """For a console that may be cp1252: anything outside ASCII becomes '?'."""
    return str(text or "").encode("ascii", "replace").decode("ascii")


def _day(iso) -> str:
    return str(iso or "")[:16].replace("T", " ") or "-"


@app.command("sessions")
def list_sessions(username: str = typer.Argument(..., help="The account whose sessions to show")):
    """The account's live sessions: browsers, this computer and tokens for programs."""
    from vaf.cli.gate import require_admin_password
    if not require_admin_password():
        raise typer.Exit(1)
    from vaf.auth import sessions
    from vaf.auth.database import get_auth_db
    from vaf.auth.user_admin import UserAdminError, find_user

    async def _load():
        found = None
        async with get_auth_db() as db:
            user = await find_user(db, username)
            if user is not None:
                found = await sessions.list_account_sessions(db, user.id)
        return found

    try:
        rows = asyncio.run(_load())
    except UserAdminError as e:
        UI.error(e.message)
        raise typer.Exit(1)
    except Exception as e:
        UI.error(f"The sessions could not be read: {e}")
        raise typer.Exit(1)
    if rows is None:
        _no_account(username)
        raise typer.Exit(1)
    if not rows:
        print(f"{_ascii(username)} has no live session.")
        return
    for s in rows:
        print(_ascii("\n".join(_session_lines(s))))


def _session_lines(s: dict) -> list:
    """One session as a heading and its facts on indented lines, the id last: on one line the
    row ran past 120 columns and wrapped mid-date in an 80-column terminal."""
    what = s["name"] if s["kind"] == "program" else s["device"]
    until = (f"ends {_day(s['idle_until'])} unless used, at the latest {_day(s['expires_at'])}"
             if s["idle_until"] else f"valid until {_day(s['expires_at'])}")
    return [f"{_KIND_WORDS.get(s['kind'], s['kind'])}: {what}",
            f"    {s['ip'] or 'no address'}, last used {_day(s['last_used_at'])}",
            f"    {until}",
            f"    id {s['id']}"]


@app.command("sign-out")
def sign_out(username: str = typer.Argument(..., help="The account to sign out everywhere")):
    """End every session of an account: its devices, this computer and its tokens for programs."""
    from vaf.cli.gate import require_admin_password
    if not require_admin_password():
        raise typer.Exit(1)
    from vaf.auth.database import get_auth_db
    from vaf.auth.sessions import end_account_sessions
    from vaf.auth.user_admin import UserAdminError, find_user

    async def _end():
        async with get_auth_db() as db:
            user = await find_user(db, username)
            if user is None:
                return None
            return str(user.id), await end_account_sessions(db, user.id)

    try:
        done = asyncio.run(_end())
    except UserAdminError as e:
        UI.error(e.message)
        raise typer.Exit(1)
    except Exception as e:
        UI.error(f"The sessions could not be ended: {e}")
        raise typer.Exit(1)
    if done is None:
        _no_account(username)
        raise typer.Exit(1)
    user_id, ended = done
    why_not = _close_open_connections(user_id)
    UI.success(f"{ended} session(s) of {_ascii(username)} ended.")
    if why_not is None:
        print("Its open chats are disconnected; every device signs in again.")
    else:
        UI.warning(f"VAF did not confirm that the account's open connections were closed ({why_not}). "
                   "A device with a chat still open keeps it until VAF restarts: restart VAF now.")


def _token_use_lines() -> list:
    """How a program sends the token: a call that works as printed, or none that would leak it.

    TLS off means Local Network is off (network mode always serves HTTPS), so no other machine
    reaches VAF, and a token never crosses the network over plain HTTP: only the call on this
    machine is shown. With TLS on the call goes to a host the served certificate names
    (`room_host_choice`, the choice a room invitation makes for a peer on another machine):
    curl checks the certificate against it, and an address a certificate of your own does not
    name fails there. Under VAF's own certificate curl is given VAF's authority; the shortcut
    -k would send the token to whoever answers at that address."""
    header = '-H "Authorization: Bearer <token>"'
    source, port, address = "automatic", None, None
    try:
        from vaf.network.ssl_utils import served_certificate
        source = served_certificate().source
    except Exception:
        pass
    try:
        from vaf.network.binding import access_addresses, resolve_lan_access_ports
        port, _ = resolve_lan_access_ports(wait_for_proxy=False)
        found = access_addresses()
        address = str(found[0].ip) if found else None
    except Exception:
        pass
    if source == "none":
        return ["Other machines reach VAF only with Local Network on (`vaf server on`), which "
                "serves HTTPS; a token is never sent over plain HTTP across the network.",
                f"On this machine: curl {header} http://127.0.0.1:{port or 8001}/api/auth/me"]
    lines, host, why = [], None, None
    if address:
        try:
            from vaf.network.ssl_utils import room_host_choice
            host, why = room_host_choice(address)
        except Exception as e:
            why = f"the served certificate could not be read ({e})"
    if host:
        target = f"[{host}]" if ":" in host else host
    elif address:
        target = "<a name the certificate covers>"
        lines.append(f"Not to {address}: {str(why or '').rstrip('.')}.")
    else:
        target = "<VAF's address>"
    url = f"https://{target}" + ("" if port in (None, 443) else f":{port}") + "/api/auth/me"
    if source != "automatic":
        return lines + [f"Use it as: curl {header} {url}"]
    try:
        from vaf.network.ssl_utils import ca_certificate_path
        here = ca_certificate_path()
    except Exception:
        here = None
    return lines + [
        f"Use it as: curl --cacert vaf-authority.pem {header} {url}",
        "vaf-authority.pem is VAF's certificate authority: Settings, Local Network, "
        "Certificate, Download" + (f" (on this machine: {here})" if here else "") + ".",
        "Compare its fingerprint with the one `vaf server ca` prints. Not -k instead: "
        "it sends the token to whoever answers."]


@app.command("token")
def make_token(
    username: str = typer.Argument(..., help="The account the token acts as"),
    label: str = typer.Option(..., "--label", help="A name to recognise the token by (1-60 characters)"),
    days: int = typer.Option(30, "--days", help="How long it lives: 7, 30, 90 or 365"),
    recovery_key: bool = typer.Option(False, "--recovery-key",
                                      help="Prove it with the recovery key from VAF-BackThisUp.md "
                                           "instead of the admin password"),
):
    """A token for programs: a script sends it as Authorization: Bearer and acts as the account."""
    from vaf.auth import sessions
    try:
        name = sessions.program_token_name(label)
        days = sessions.program_token_days(days)
    except sessions.ProgramTokenRefused as e:
        UI.error(e.message)
        raise typer.Exit(1)
    proof = _proof(recovery_key, "token for programs", "No token was made.")
    if not proof:
        raise typer.Exit(1)
    from vaf.auth.database import get_auth_db
    from vaf.auth.user_admin import UserAdminError, find_user

    async def _mint():
        async with get_auth_db() as db:
            user = await find_user(db, username)
            if user is None or not user.is_active:
                return None
            return await sessions.mint_program_token(
                db, user, name=name, days=days, ip="127.0.0.1",
                where=f"a terminal on this machine ({proof})")

    try:
        minted = asyncio.run(_mint())
    except sessions.ProgramTokenRefused as e:
        UI.error(e.message)
        raise typer.Exit(1)
    except UserAdminError as e:
        UI.error(e.message)
        raise typer.Exit(1)
    except Exception as e:
        UI.error(f"The token could not be made: {e}")
        raise typer.Exit(1)
    if minted is None:
        UI.error(f"No active account named {username!r}. `vaf users list` shows them.")
        raise typer.Exit(1)
    token, _session = minted
    print(f"Token for programs '{_ascii(name)}', valid {days} days. It is shown only now:")
    print()
    print(token)
    print()
    for line in _token_use_lines():
        print(_ascii(line))
    print(f"The token acts as {_ascii(username)}. Revoke it in Settings, Account, or with "
          f"`vaf users sign-out {_ascii(username)}`.")


# ── deleting an account, and the data of deleted ones ────────────────────────────────

class _Refused(Exception):
    """The running VAF said no, or nobody knows what it did. The text is for the person."""


def _call_service(method: str, path: str, unknown, *, timeout: float, **sent):
    """One call to the running VAF over the lane of `_close_open_connections`: its status and its
    answer, or None when no VAF runs (a refused connection and nothing else, so a VAF that is slow
    is never taken for one that is not there). A refusal it gives a reason for is `_Refused`;
    `unknown(why)` is the error for no answer at all."""
    import requests

    from vaf.core.parent_relay import internal_api_base
    try:
        with requests.Session() as session:
            session.trust_env = False
            r = session.request(method, f"{internal_api_base()}{path}", timeout=(10, timeout), **sent)
    except requests.RequestException as e:
        if _refused(e):
            return None
        if isinstance(e, requests.ConnectTimeout):
            raise _Refused("VAF is running but does not answer. Nothing was changed; restart VAF "
                           "and run the command again.") from e
        raise unknown(f"VAF gave no answer ({type(e).__name__})") from e
    try:
        body = r.json()
    except ValueError:
        body = None
    body = body if isinstance(body, dict) else {}
    if r.status_code != 200 and isinstance(body.get("detail"), str) and body["detail"]:
        raise _Refused(body["detail"])
    return r.status_code, body


def _ask_service(method: str, path: str, **params) -> Optional[dict]:
    """The running VAF's answer to a deletion, None when no VAF runs. The removal of a large project
    folder takes its time, so the wait for the answer is long; the wait for the connection is not."""
    answer = _call_service(method, path, _unknown, timeout=1800, params=params)
    if answer is None:
        return None
    status, body = answer
    if status == 200 and body.get("data") in ("kept", "deleted", "partly_deleted") \
            and isinstance(body.get("left"), list):
        return body
    raise _unknown(f"VAF's answer says nothing (status {status})")


def _unknown(why: str) -> _Refused:
    """No answer, or one that is not VAF's (a proxy's page): the deletion may still be going on."""
    return _Refused(f"{why}, so it is not known whether something was deleted. `vaf users list` "
                    "and `vaf users kept` show it.")


def _typed_the_name(name: str) -> bool:
    try:
        typed = typer.prompt(f"This cannot be undone. Type the user name {_ascii(name)} to go on",
                             default="", show_default=False)
    except (typer.Abort, EOFError, KeyboardInterrupt):
        print()
        return False
    # A name this console cannot print is asked for the way it was shown.
    return typed.strip() in (name, _ascii(name))


_GOES_FOR_GOOD = ("Everything the account stored is deleted: chats, files with its project folder, "
                  "mail, calendar, contacts and memories. A room somebody else is in stays with "
                  "what it wrote there, also when that is only a guest from another computer. "
                  "Backups and log entries stay as well.")
_GOES_BY_NAME = ("This account was deleted by an earlier version of VAF. What is stored under its name "
                 "is deleted; nothing else of it is known. Backups and log entries stay.")


def _wants_the_data_gone() -> Optional[bool]:
    """The choice, with "keep" as the default. None when the person cancelled."""
    print("What happens to its data?")
    print("  1  Keep it. No new account can reach it; `vaf users kept` lists it.")
    print("  2  Delete it for good.")
    try:
        while True:
            answer = typer.prompt("Your choice", default="1").strip()
            if answer in ("1", "2"):
                return answer == "2"
            print("Type 1 or 2.")
    except (typer.Abort, EOFError, KeyboardInterrupt):
        print()
        return None


def _say_what_happened(name: str, report: dict, later: bool = False) -> None:
    data, left = report.get("data"), report.get("left") or []
    who = "" if later else f"The account {_ascii(name)} is deleted. "
    if data == "deleted":
        UI.success(f"{who}The data of {_ascii(name)} is deleted for good.")
    elif data == "partly_deleted":
        UI.warning(f"{who}A part of the data of {_ascii(name)} could not be deleted yet.")
    else:
        UI.success(f"{who}Its data is kept; `vaf users kept` lists it.")
    for row in left:
        print(_ascii(f"  still there: {row.get('what')} ({row.get('why')})"))
    if data == "partly_deleted":
        print("VAF tries again when it starts, and `vaf users delete-kept` does too.")
    elif any(not row.get("shared") for row in left):
        print("VAF tries again when it starts.")


@app.command("delete")
def delete_user(
    username: str = typer.Argument(..., help="The account to delete"),
    delete_data: bool = typer.Option(False, "--delete-data",
                                     help="Delete everything the account stored as well, for good"),
    recovery_key: bool = typer.Option(False, "--recovery-key",
                                      help="Prove it with the recovery key from VAF-BackThisUp.md "
                                           "instead of the admin password"),
):
    """Delete an account; its data is kept unless you choose otherwise."""
    if not _proof(recovery_key, "deletion of an account", "Nothing was deleted."):
        raise typer.Exit(1)
    from vaf.auth import user_admin
    from vaf.auth.database import get_auth_db

    async def _find():
        async with get_auth_db() as db:
            user = await user_admin.find_user(db, username)
            return None if user is None else (str(user.id), str(user.username))

    try:
        found = asyncio.run(_find())
    except user_admin.UserAdminError as e:
        UI.error(e.message)
        raise typer.Exit(1)
    except Exception as e:
        UI.error(f"The accounts could not be read: {e}")
        raise typer.Exit(1)
    if found is None:
        _no_account(username)
        raise typer.Exit(1)
    user_id, name = found
    print(f"{_ascii(name)} can no longer sign in afterwards. Its logins, stored passwords, linked "
          "devices and registered numbers are removed either way.")
    if not delete_data:
        choice = _wants_the_data_gone()
        if choice is None:
            UI.info("Cancelled. Nothing was deleted.")
            raise typer.Exit(0)
        delete_data = choice
    if delete_data:
        print(_GOES_FOR_GOOD)
    if not (_typed_the_name(name) if delete_data
            else _confirmed(f"Delete the account {_ascii(name)} and keep its data?")):
        UI.info("Cancelled. Nothing was deleted.")
        raise typer.Exit(0)

    async def _here():
        import vaf.api.whatsapp_bridge  # noqa: F401  registers its step at the end of an account
        from vaf.core.config import get_local_admin_scope_id
        async with get_auth_db() as db:
            user = await user_admin.find_user(db, username)
            if user is None or str(user.id) != user_id:
                return None
            # The terminal acts as the machine owner, like the call to the running VAF.
            return await user_admin.delete_account(
                db, user, caller=(None, str(get_local_admin_scope_id())),
                delete_data=delete_data, by="a terminal on this machine")

    try:
        report = _ask_service("DELETE", f"/api/users/{user_id}", **(
            {"data": "delete", "name": name} if delete_data else {"data": "keep"}))
        if report is None:
            report = asyncio.run(_here())
    except (_Refused, user_admin.UserAdminError) as e:
        UI.error(_ascii(e))
        raise typer.Exit(1)
    except Exception as e:
        UI.error(f"The deletion failed ({type(e).__name__}). `vaf users list` shows whether the "
                 "account still exists.")
        raise typer.Exit(1)
    if report is None:
        _no_account(username, any_more=True)
        raise typer.Exit(1)
    _say_what_happened(name, report)


# ── which tools and workflows an account may use ─────────────────────────────────────

def _known_tools() -> set:
    """Every tool name a limit can hold: VAF's own with the coding agent's, the uploaded ones and
    those of installed packages. The tools of an MCP server are only known once it runs, so for
    them `_refuse_unknown_names` asks for the name of the server."""
    from vaf.core.custom_tools_registry import get_all_custom_tool_names
    from vaf.tools.coder import CODER_ONLY_TOOL_NAMES
    return {*CODER_ONLY_TOOL_NAMES, *get_all_custom_tool_names(),
            *(str(getattr(cls, "name", "") or "") for cls in _tool_classes())} - {""}


def _tool_classes() -> list:
    from importlib.metadata import entry_points

    from vaf.core.tool_contract import scan_tool_classes
    found = [cls for _module, cls in scan_tool_classes() if cls]
    for entry in entry_points(group="vaf.tools"):
        try:
            found.append(entry.load())
        except Exception:
            continue
    return found


def _only_by_name() -> list:
    """The tools an account has only when its list names them (`BaseTool.account_opt_in`), also
    without a limit."""
    return sorted({str(cls.name) for cls in _tool_classes()
                   if getattr(cls, "account_opt_in", False) and getattr(cls, "name", "")})


def _known_workflows() -> set:
    from vaf.workflows.templates import get_template_names
    return set(get_template_names())


def _names(text: str, option: str) -> list:
    names = list(dict.fromkeys(part.strip() for part in text.split(",") if part.strip()))
    if not names:
        raise _Refused(f"{option} names nothing. Write the names with commas between them, like "
                       f"{option} read_file,web_search.")
    return names


def _changed(stored, *, allow: list, remove: list, only: Optional[list], limit: Optional[bool]):
    """The new list of one kind, or None when it stays. `limit`: False removes the limit, True
    allows nothing. Never `[]` for "nothing": an empty list means no limit."""
    from vaf.auth.permissions import NOTHING_ALLOWED
    if limit is not None:
        return [NOTHING_ALLOWED] if limit else []
    if only is not None:
        return only
    if not allow and not remove:
        return None
    if stored is None:
        by_name = _only_by_name()
        missing = [name for name in allow if name in by_name]
        raise _Refused(
            (f"Nothing was changed, and this account does NOT have {', '.join(missing)}. "
             if missing else "Nothing was changed. ")
            + f"The account has no list: it may use all tools except those allowed only by name "
            f"({', '.join(by_name)}). --allow and --remove change a list. Give it one with --only and "
            "every tool it should keep" + (f", {', '.join(missing)} among them." if missing else "."))
    return sorted((stored | set(allow)) - set(remove)) or [NOTHING_ALLOWED]


def _say_lists(name: str, permissions, *, in_effect: bool = True) -> None:
    from textwrap import fill

    from vaf.auth import permissions as rules
    print(f"{_ascii(name)} may use:" if in_effect else "Stored lists (not in effect):")
    for what, entries in (("tools", rules._tools_from_permissions(permissions)),
                          ("workflows", rules._workflows_from_permissions(permissions))):
        text = (f"{len(entries)}: {', '.join(sorted(entries))}" if entries else
                "nothing" if entries is not None else
                "no limit" if what == "workflows" else
                f"no limit (all tools except those allowed only by name: {', '.join(_only_by_name())})")
        print(fill(_ascii(f"  {what}: {text}"), 78, subsequent_indent="    ",
                   break_long_words=False, break_on_hyphens=False))


def _tools_unknown(why: str) -> _Refused:
    return _Refused(f"{why}, so it is not known whether the change was stored. "
                    "`vaf users tools NAME` shows it.")


@app.command("tools")
def account_tools(
    username: str = typer.Argument(..., help="The account"),
    allow: Optional[str] = typer.Option(None, "--allow", help="Allow these tools as well: A,B"),
    remove: Optional[str] = typer.Option(None, "--remove", help="Take these tools away: A,B"),
    only: Optional[str] = typer.Option(None, "--only", help="Allow exactly these tools: A,B"),
    none: bool = typer.Option(False, "--none", help="Allow no tool"),
    no_limit: bool = typer.Option(False, "--no-limit", help="Remove the limit: all tools except those "
                                                          "allowed only by name, like ssh"),
    workflows_only: Optional[str] = typer.Option(None, "--workflows-only",
                                                 help="Allow exactly these workflows: A,B"),
    workflows_none: bool = typer.Option(False, "--workflows-none", help="Allow no workflow"),
    workflows_no_limit: bool = typer.Option(False, "--workflows-no-limit",
                                            help="Allow every workflow"),
    recovery_key: bool = typer.Option(False, "--recovery-key",
                                      help="Prove it with the recovery key from VAF-BackThisUp.md "
                                           "instead of the admin password"),
):
    """Show which tools and workflows an account may use, or change it."""
    # What was asked for is checked before anybody types a password for it.
    try:
        tools = {"allow": _names(allow, "--allow") if allow is not None else [],
                 "remove": _names(remove, "--remove") if remove is not None else [],
                 "only": _names(only, "--only") if only is not None else None,
                 "limit": False if no_limit else True if none else None}
        flows = {"allow": [], "remove": [],
                 "only": _names(workflows_only, "--workflows-only") if workflows_only is not None
                 else None,
                 "limit": False if workflows_no_limit else True if workflows_none else None}
        if sum((allow is not None or remove is not None, only is not None, none, no_limit)) > 1:
            raise _Refused("Choose one: --allow and --remove, --only, --none or --no-limit.")
        if sum((workflows_only is not None, workflows_none, workflows_no_limit)) > 1:
            raise _Refused("Choose one: --workflows-only, --workflows-none or --workflows-no-limit.")
        both = set(tools["allow"]) & set(tools["remove"])
        if both:
            raise _Refused(f"{', '.join(sorted(both))} is in --allow and in --remove.")
        _refuse_unknown_names(tools["allow"] + (tools["only"] or []), flows["only"] or [])
    except _Refused as e:
        UI.error(_ascii(e))
        raise typer.Exit(1)
    changes = any(v is not None for v in (allow, remove, only, workflows_only)) or any(
        (none, no_limit, workflows_none, workflows_no_limit))
    if changes:
        proved = bool(_proof(recovery_key, "change of what an account may use", "Nothing was changed."))
    else:
        from vaf.cli.gate import require_admin_password
        proved = require_admin_password()
    if not proved:
        raise typer.Exit(1)

    from vaf.auth import account_seal, permissions as rules, user_admin
    from vaf.auth.database import get_auth_db
    from vaf.core.config import is_admin_identity

    async def _load():
        async with get_auth_db() as db:
            user = await user_admin.find_user(db, username)
            return None if user is None else (
                str(user.username), user.id, dict(user.permissions or {}),
                is_admin_identity(user.role, str(user.user_scope_id)), account_seal.is_sealed(user))

    def _new_lists(permissions) -> dict:
        stored = {"tools": rules._tools_from_permissions(permissions),
                  "workflows": rules._workflows_from_permissions(permissions)}
        new = {"tools": _changed(stored["tools"], **tools),
               "workflows": _changed(stored["workflows"], **flows)}
        return {key: value for key, value in new.items() if value is not None}

    async def _here(user_id):
        async with get_auth_db() as db:
            return await user_admin.set_allowed_lists(db, user_id, _new_lists)

    reading = True

    try:
        found = asyncio.run(_load())
        if found is None:
            _no_account(username)
            raise typer.Exit(1)
        name, user_id, stored, admin, sealed = found
        if admin:
            if changes:
                raise _Refused(user_admin.ADMIN_IS_NEVER_LIMITED)
            print(_ascii(f"{name} is an administrator and may use every tool and workflow."))
            return
        if not sealed:
            if changes:
                raise _Refused(account_seal.REFUSAL_EDIT)
            UI.warning("This account's record was changed outside VAF, so it may use nothing until "
                       "it is reset.")
        if not changes:
            _say_lists(name, stored, in_effect=sealed)
            return
        if tools["remove"]:
            _refuse_unknown_names([n for n in tools["remove"] if n not in (stored.get("tools") or [])])
        new = _new_lists(stored)
        # A list made from the stored one is only right while that one is stored.
        made_from = {"expected_tools": stored.get("tools") or []} if allow or remove else {}
        reading = False
        answer = _call_service("PUT", f"/api/users/{user_id}", _tools_unknown, timeout=60,
                               json={**new, **made_from})
        if answer is None:
            after = asyncio.run(_here(user_id))
        elif answer[0] == 200 and isinstance(answer[1].get("message"), str):
            after = {**stored, **new}
        else:
            raise _tools_unknown(f"VAF's answer says nothing (status {answer[0]})")
    except (_Refused, user_admin.UserAdminError) as e:
        UI.error(_ascii(e))
        raise typer.Exit(1)
    except typer.Exit:
        raise
    except Exception as e:
        # The type only: a database error's text can carry the statement and its parameters.
        UI.error(f"The accounts cannot be read ({type(e).__name__}). Nothing was changed. Start VAF, "
                 "or see with `vaf health` whether its services run, and try again." if reading else
                 f"The account could not be changed ({type(e).__name__}). "
                 "`vaf users tools NAME` shows what is stored.")
        raise typer.Exit(1)
    UI.success(f"Stored. It holds for {_ascii(name)} from now on.")
    _say_lists(name, after)


def _refuse_unknown_names(tools: list, workflows: list = ()) -> None:
    from difflib import get_close_matches

    from vaf.core.mcp_registry import native_tool_prefix, registered_server_names
    servers = tuple(native_tool_prefix(name) for name in registered_server_names())
    for what, names, all_known in (("tool", tools, _known_tools), ("workflow", workflows, _known_workflows)):
        known = all_known() if names else set()
        for name in names:
            if name in known or (what == "tool" and name.startswith(servers)):
                continue
            near = get_close_matches(name, sorted(known), n=1)
            hint = f" Did you mean {near[0]}?" if near else ""
            raise _Refused(f"There is no {what} named {name!r}.{hint} Nothing was changed.")


# How much of an entry's id the list shows: a place in the list would be another entry's as soon
# as one more account is deleted. More of it while two ids begin alike.
_CODE = 8


def _code_length(ids: list) -> int:
    return next((n for n in range(_CODE, 65) if len({i[:n] for i in ids}) == len(ids)), 64)


def _kept_entries() -> list:
    """The deleted accounts, newest first, or the exit with the reason."""
    from vaf.auth import user_admin
    try:
        return asyncio.run(user_admin.ended_accounts_view())
    except user_admin.UserAdminError as e:
        UI.error(e.message)
        raise typer.Exit(1)


@app.command("kept")
def list_kept():
    """The deleted accounts whose data is still there."""
    from vaf.cli.gate import require_admin_password
    if not require_admin_password():
        raise typer.Exit(1)
    rows = _kept_entries()
    if not rows:
        UI.info("No data of deleted accounts.")
        return
    length = _code_length([row["id"] for row in rows])
    for row in rows:
        state = {"kept": "data kept", "ending": "deletion of the account not finished",
                 "deleting": "deletion of the data not finished"}.get(row["state"], row["state"])
        print(f"{row['id'][:length]}  {_ascii(row['name']) or '-'}, deleted {_day(row['at'])}, {state}")
        for left in row["left"]:
            print(_ascii(f"          still there: {left.get('what')} ({left.get('why')})"))
    print("`vaf users delete-kept CODE` deletes the data of one of them for good; the code is the "
          "first word of its line.")


@app.command("delete-kept")
def delete_kept(
    code: str = typer.Argument(..., help="The code `vaf users kept` shows, like 3f9a12c4"),
    recovery_key: bool = typer.Option(False, "--recovery-key",
                                      help="Prove it with the recovery key from VAF-BackThisUp.md "
                                           "instead of the admin password"),
):
    """Delete the data of a deleted account for good."""
    if not _proof(recovery_key, "deletion of kept data", "Nothing was deleted."):
        raise typer.Exit(1)
    rows = _kept_entries()
    wanted = code.strip().lower()
    found = [r for r in rows if len(wanted) >= _CODE and r["id"].startswith(wanted)]
    if len(found) != 1:
        UI.error(f"There is no entry {_ascii(code)}. `vaf users kept` shows the codes.")
        raise typer.Exit(1)
    row = found[0]
    if not row["can_be_deleted"]:
        from vaf.auth.user_admin import OWNERS_DATA
        UI.error(OWNERS_DATA)
        raise typer.Exit(1)
    print(f"The data of {_ascii(row['name'])}, deleted {_day(row['at'])}.")
    print(_GOES_BY_NAME if row["name_only"] else _GOES_FOR_GOOD)
    if not _typed_the_name(row["name"]):
        UI.info("Cancelled. Nothing was deleted.")
        raise typer.Exit(0)
    from vaf.auth import user_admin

    async def _here():
        import vaf.api.whatsapp_bridge  # noqa: F401  registers its step at the end of an account
        return await user_admin.delete_kept_data(row["id"], name=row["name"],
                                                 by="a terminal on this machine")

    try:
        report = _ask_service("DELETE", f"/api/users/ended/{row['id']}", name=row["name"])
        if report is None:
            report = asyncio.run(_here())
    except (_Refused, user_admin.UserAdminError) as e:
        UI.error(_ascii(e))
        raise typer.Exit(1)
    except Exception as e:
        UI.error(f"The deletion failed ({type(e).__name__}). `vaf users kept` shows what is left.")
        raise typer.Exit(1)
    _say_what_happened(row["name"], report, later=True)
