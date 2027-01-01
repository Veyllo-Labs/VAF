# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""One check for a second-factor code, for every door that asks for one.

WHY ONE. Three doors asked for a TOTP code, each with its own handling of a wrong one:
`/verify-2fa` (counted nowhere: it answered 400, which the address window does not count),
the password change in Settings (counted per address by hand), and an admin's step-up for
lifting a quarantine (counted nowhere). And none remembered a code: `pyotp.verify` accepts
the current step and the ones beside it, so a code read over a shoulder or relayed by a
phishing page worked again for up to 90 seconds (measured: the same code accepted twice).

WHAT IT DOES. `check_second_factor(user, code)` answers None (accepted) or the reason:
- `throttled`: the account's second-factor window is closed (vaf/auth/rate_limit.py);
- `not_set_up`: the account has no second factor;
- `unreadable`: the stored secret cannot be decrypted on this machine (the caller repairs);
- `wrong_code`: not a code of the steps -1, 0, +1. It counts in the window and is the
  security event `twofa_failed`.
- `spent`: the code of a step that is not later than the last step accepted for this account,
  typically the one just used to sign in, typed again for a password change or an admin's
  confirmation within the same 30 seconds. Refused, but not counted: it is a right code, and
  counting it closed a window on its owner. Still the security event `twofa_failed`.
- `backup_code_spent`: a backup code that was used before. Refused and not counted, as above.

BACKUP CODES (vaf/auth/sign_in_state.py) take the place of the app's code where the caller passes
`backup=True`: the sign-in, the change of the own password, the move to a new app. Every other door
(a token for programs, pairing an app, the relay, an administrator's confirmation, new backup codes)
takes the app's code only, because a code from a sheet of paper must not buy lasting access. A wrong
one counts in the same window as six wrong digits, and a closed window refuses a right one. The
caller read the account under its lock and commits, which is what makes a code work once; after the
commit it calls `backup_code_accepted`.

The wrong code that closes the window is said to the account and the local admin at once
(vaf/auth/sign_in_alerts.py): the password was right, so someone else may have it.

NAMED BOUNDARY: the last accepted step lives in this process; after a restart a code seen
before it can be used once more within its 90 seconds.
"""
from __future__ import annotations

import hmac
import threading
import time
from typing import Optional

THROTTLED = "throttled"
NOT_SET_UP = "not_set_up"
UNREADABLE = "unreadable"
WRONG_CODE = "wrong_code"
SPENT = "spent"
BACKUP_SPENT = "backup_code_spent"

_lock = threading.Lock()
_last_step: dict[str, int] = {}


def _matching_step(secret: str, code: str) -> Optional[int]:
    """The step (-1, 0 or +1 around now) whose code this is, or None. Every candidate is
    compared, in constant time, so the answer's timing does not say which one matched."""
    import pyotp
    totp = pyotp.TOTP(secret)
    current = int(time.time()) // totp.interval
    matched = None
    for step in (current - 1, current, current + 1):
        if hmac.compare_digest(totp.generate_otp(step).encode(), code.encode()):
            matched = step
    return matched


def check_second_factor(user, code: str, *, ip: str = "", where: str = "",
                        backup: bool = False) -> Optional[str]:
    """None when `code` is a fresh, valid code of `user`'s second factor, else the reason.

    `where` names the door in the security log; `ip` is the real client. `backup`: one of the
    account's backup codes does as well, and is marked as used in the row."""
    from vaf.auth import rate_limit, sign_in_state
    from vaf.auth.crypto import decrypt_totp_secret

    key = rate_limit.second_factor_key(user)
    username = str(getattr(user, "username", "") or "")
    if rate_limit.second_factor_closed(key):
        if rate_limit.second_factor_refusal_is_new(key):
            rate_limit.announce_throttled(ip, username, "second factor", where)
        return THROTTLED
    if not getattr(user, "totp_secret", None) or not getattr(user, "totp_nonce", None):
        return NOT_SET_UP
    try:
        secret = decrypt_totp_secret(user.totp_secret, user.totp_nonce)
    except Exception:
        return UNREADABLE

    cleaned = str(code or "").strip().replace(" ", "")
    account = str(getattr(user, "id", "") or "")
    spent, step, from_paper = False, None, sign_in_state.backup_code(code) if backup else ""
    if from_paper:
        reason = sign_in_state.use_code(user, from_paper)
        if reason is None:
            return None
        spent = reason == sign_in_state.SPENT
    elif cleaned.isdigit():
        step = _matching_step(secret, cleaned)
    if step is not None:
        with _lock:
            if step > _last_step.get(account, -1):
                _last_step[account] = step
                return None
            spent = True
    closed_by = None if spent else rate_limit.record_second_factor_failure(key, where)
    if closed_by is not None:
        # This wrong code closed the window: five wrong codes, at the doors in `closed_by`.
        # The account and the admin hear it once per closure.
        try:
            from vaf.auth import sign_in_alerts
            sign_in_alerts.second_factor_guessing(user, max(1, -(-int(held_for(user)) // 60)),
                                                  doors=closed_by)
        except Exception:
            pass
    what = ("backup " if from_paper else "") + "code already used" if spent else "wrong code"
    try:
        from vaf.core.security_events import log_security_event
        log_security_event("twofa_failed", ip=ip, username=username,
                           detail=f"{where}: {what}" if where else what)
    except Exception:
        pass
    if spent:
        return BACKUP_SPENT if from_paper else SPENT
    return WRONG_CODE


def backup_code_accepted(user, code: str, *, ip: str = "", where: str = "",
                         left: Optional[int] = None) -> None:
    """After the commit that accepted `code`: when it was a backup code, the security log and the
    account hear of it. Nothing for a code from the app. `left`: how many are still good, for a
    caller whose change ended them. Never raises."""
    from vaf.auth import sign_in_alerts, sign_in_state
    if not sign_in_state.backup_code(code):
        return
    left = sign_in_state.codes_left(user) if left is None else left
    try:
        from vaf.core.security_events import log_security_event
        log_security_event("backup_code_used", ip=ip, username=str(getattr(user, "username", "") or ""),
                           detail=f"{where or 'sign-in'}: {left} left")
    except Exception:
        pass
    sign_in_alerts.backup_code_used(user, left)


def held_for(user) -> float:
    """Seconds the account's second factor stays held (for a Retry-After)."""
    from vaf.auth import rate_limit
    return rate_limit.second_factor_closed(rate_limit.second_factor_key(user))


def signed_in(user) -> None:
    """A completed sign-in of the account clears its second-factor window."""
    from vaf.auth import rate_limit
    rate_limit.clear_second_factor(rate_limit.second_factor_key(user))


def forget_spent_codes() -> None:
    """Testing hook."""
    with _lock:
        _last_step.clear()
