# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""
OAuth2 Authorization Code Flow with PKCE for email providers (Google, Microsoft).

State and code_verifier are stored temporarily (file under data_dir); tokens
are stored only in credential_store, never in config.

UX: Like other local apps (VS Code, Slack, etc.), the app can ship a default OAuth
client ID so users never open Google Cloud Console. Set env vars:
  VAF_EMAIL_OAUTH_GOOGLE_CLIENT_ID, VAF_EMAIL_OAUTH_MICROSOFT_CLIENT_ID
User override in Settings (config) takes precedence over env.
"""

import base64
import hashlib
import json
import logging
import os
import secrets
import time
from pathlib import Path
from typing import Any, Dict, Optional, Tuple
from urllib.parse import urlencode

import requests

from vaf.core.config import Config
from vaf.core.credential_store import get_email_credentials, set_email_oauth_tokens
from vaf.core.platform import Platform
from vaf.core.log_helper import append_domain_log_always

# Env vars for shipped default OAuth client IDs (so users don't need Google Cloud Console)
_ENV_OAUTH_KEYS: Dict[str, Dict[str, str]] = {
    "gmail": {
        "client_id": "VAF_EMAIL_OAUTH_GOOGLE_CLIENT_ID",
        "client_secret": "VAF_EMAIL_OAUTH_GOOGLE_CLIENT_SECRET",
    },
    "microsoft": {
        "client_id": "VAF_EMAIL_OAUTH_MICROSOFT_CLIENT_ID",
        "client_secret": "VAF_EMAIL_OAUTH_MICROSOFT_CLIENT_SECRET",
    },
}

# Shipped default: one OAuth app for the VAF project. Users get "Sign in with Google" with one click.
# Override via Settings → Email OAuth or env VAF_EMAIL_OAUTH_GOOGLE_CLIENT_ID if you use your own app.
_SHIPPED_GOOGLE_CLIENT_ID = "827949283932-0l83lmf1ip671vqta9d6m9k2fa4gii42.apps.googleusercontent.com"

# Buffer in seconds before expiry to consider token expired (refresh early)
TOKEN_EXPIRY_BUFFER = 60


def _mask_account(account_id) -> str:
    """Mask an account id (usually an email address) for logs: first 3 chars + '***'.
    Same single masking rule as email_transport._mask_account (kept local to avoid
    an import cycle; never log full account ids or scope UUIDs)."""
    return (str(account_id) if account_id else "")[:3] + "***"

logger = logging.getLogger("vaf.core.oauth_pkce")

STATE_TTL_SECONDS = 600  # 10 minutes
_STATE_FILE: Optional[Path] = None


def _state_path() -> Path:
    global _STATE_FILE
    if _STATE_FILE is None:
        _STATE_FILE = Platform.data_dir() / "email_oauth_state.json"
    return _STATE_FILE


def _load_states(*, to_write: bool = False) -> Dict[str, Dict[str, Any]]:
    """The open sign-ins. `to_write`: whoever changes and writes them gets the error of a file
    that is there but cannot be read now, because {} would end every other sign-in."""
    from vaf.core.secure_store import read_past_a_writer
    path = _state_path()
    if not path.exists():
        return {}
    try:
        data = json.loads(read_past_a_writer(path))
        states = data.get("states") or {}
        now = time.time()
        # Remove expired
        states = {k: v for k, v in states.items() if (v.get("created_at") or 0) + STATE_TTL_SECONDS > now}
        return states
    except FileNotFoundError:
        return {}
    except OSError:
        if to_write:
            raise
        return {}
    except Exception:
        return {}


def _save_states(states: Dict[str, Dict[str, Any]]) -> None:
    # The state file holds the PKCE code_verifier (a short-lived secret). Write it atomically
    # and restrict it to owner-only (0600) so another local user cannot read it during the
    # 10-minute window and complete the flow with an intercepted auth code.
    from vaf.core.secure_store import _atomic_write_bytes, harden_dir, harden_path
    path = _state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    harden_dir(path.parent)
    _atomic_write_bytes(path, json.dumps({"states": states}, indent=2).encode("utf-8"))
    harden_path(path)


def _safe_oauth_error(resp) -> str:
    """Extract a non-sensitive error string from a token-endpoint response. Never returns the
    raw body (which can contain tokens / refresh tokens), only the standard error fields."""
    try:
        body = resp.json()
        msg = body.get("error_description") or body.get("error")
        if msg:
            return str(msg)[:200]
    except Exception:
        pass
    return f"HTTP {resp.status_code}"


def _pkce_verifier_and_challenge() -> Tuple[str, str]:
    """Return (code_verifier, code_challenge) for S256."""
    import base64
    verifier = secrets.token_urlsafe(32)
    digest = hashlib.sha256(verifier.encode()).digest()
    challenge = base64.urlsafe_b64encode(digest).decode().rstrip("=")
    return verifier, challenge


# Provider endpoints and scopes
def _email_from_id_token(id_token: Optional[str]) -> str:
    """Read the address from an OIDC id_token's claims (email / preferred_username
    / upn) WITHOUT signature verification - the token was just returned by the
    provider's token endpoint over TLS, so it is trustworthy for identity. Used
    for the Microsoft IMAP lane, whose outlook.office.com-audience access token
    cannot call Graph /me. Returns '' when no email-shaped claim is present."""
    if not id_token or not isinstance(id_token, str):
        return ""
    try:
        parts = id_token.split(".")
        if len(parts) < 2:
            return ""
        payload = parts[1]
        payload += "=" * (-len(payload) % 4)  # restore base64url padding
        claims = json.loads(base64.urlsafe_b64decode(payload).decode("utf-8"))
        email = (claims.get("email") or claims.get("preferred_username")
                 or claims.get("upn") or "").strip().lower()
        return email if "@" in email else ""
    except Exception as e:
        logger.debug("id_token claim parse failed: %s", e)
        return ""


def _get_account_id_from_tokens(provider: str, access_token: str, token_data: Dict[str, Any]) -> str:
    """Resolve stable account_id (email) from provider userinfo / id_token claims.
    Falls back to a random id only when nothing usable is present."""
    if provider == "gmail":
        try:
            r = requests.get(
                "https://www.googleapis.com/oauth2/v2/userinfo",
                headers={"Authorization": f"Bearer {access_token}"},
                timeout=10,
            )
            if r.status_code == 200:
                info = r.json()
                email = (info.get("email") or "").strip().lower()
                if email:
                    return email
        except Exception as e:
            logger.debug("Google userinfo failed: %s", e)
    if provider in ("microsoft", "microsoft_imap"):
        # id_token claims first: the IMAP lane's outlook.office.com token cannot
        # call Graph /me (audience mismatch -> 401), so the id_token is the only
        # reliable source there. The Graph lane can still fall back to /me.
        email = _email_from_id_token(token_data.get("id_token"))
        if email:
            return email
        if provider == "microsoft":
            try:
                r = requests.get(
                    "https://graph.microsoft.com/v1.0/me",
                    params={"$select": "mail,userPrincipalName"},
                    headers={"Authorization": f"Bearer {access_token}"},
                    timeout=10,
                )
                if r.status_code == 200:
                    info = r.json()
                    email = (info.get("mail") or info.get("userPrincipalName") or "").strip().lower()
                    if email:
                        return email
            except Exception as e:
                logger.debug("Microsoft me failed: %s", e)
    return "unknown_" + secrets.token_hex(4)


PROVIDERS: Dict[str, Dict[str, Any]] = {
    "gmail": {
        "auth_url": "https://accounts.google.com/o/oauth2/v2/auth",
        "token_url": "https://oauth2.googleapis.com/token",
        "scopes": [
            "https://www.googleapis.com/auth/gmail.readonly",
            "https://www.googleapis.com/auth/gmail.send",
            "https://www.googleapis.com/auth/userinfo.email",
            "https://www.googleapis.com/auth/calendar",
        ],
        "client_id_key": "email_oauth_google_client_id",
        "client_secret_key": "email_oauth_google_client_secret",
        # E1 re-consent (EMAIL_CLIENT.md): IMAP/SMTP via XOAUTH2 needs the
        # restricted mail scope; the UNION keeps calendar working on the same
        # token record, so re-consent never breaks the calendar connection.
        "imap_scopes": [
            "https://mail.google.com/",
            "https://www.googleapis.com/auth/userinfo.email",
            "https://www.googleapis.com/auth/calendar",
        ],
    },
    "microsoft": {
        "auth_url": "https://login.microsoftonline.com/common/oauth2/v2.0/authorize",
        "token_url": "https://login.microsoftonline.com/common/oauth2/v2.0/token",
        "scopes": [
            "https://graph.microsoft.com/User.Read",
            "https://graph.microsoft.com/Mail.Read",
            "https://graph.microsoft.com/Mail.Send",
            "https://graph.microsoft.com/Calendars.ReadWrite",
            "offline_access",
            "openid",
        ],
        "client_id_key": "email_oauth_microsoft_client_id",
        "client_secret_key": "email_oauth_microsoft_client_secret",
    },
    # Microsoft IMAP/SMTP tokens live on the outlook.office.com resource and
    # CANNOT be combined with Graph scopes in one token - the mail lane gets
    # its own provider record ("microsoft_imap") while calendar keeps using
    # the existing Graph token under "microsoft" (EMAIL_CLIENT.md, E1).
    "microsoft_imap": {
        "auth_url": "https://login.microsoftonline.com/common/oauth2/v2.0/authorize",
        "token_url": "https://login.microsoftonline.com/common/oauth2/v2.0/token",
        "scopes": [
            "https://outlook.office.com/IMAP.AccessAsUser.All",
            "https://outlook.office.com/SMTP.Send",
            "offline_access",
            "openid",
            "email",
        ],
        "client_id_key": "email_oauth_microsoft_client_id",
        "client_secret_key": "email_oauth_microsoft_client_secret",
    },
    # No "apple" entry: Apple offers no OAuth mail API (iCloud Mail = IMAP with an
    # app-specific password, handled by the IMAP lane in the setup wizard).
}


def _get_oauth_client_credential(provider: str, key_kind: str) -> str:
    """Return client_id or client_secret: config first, then env, then shipped default for Gmail."""
    if provider not in PROVIDERS:
        return ""
    conf = PROVIDERS[provider]
    config_key = conf["client_id_key"] if key_kind == "client_id" else conf["client_secret_key"]
    value = (Config.get(config_key) or "").strip()
    if value:
        return value
    # The IMAP lane shares Microsoft's client registration, so its env-configured
    # client id/secret live under the 'microsoft' env keys (T19).
    env_provider = "microsoft" if provider == "microsoft_imap" else provider
    env_map = _ENV_OAUTH_KEYS.get(env_provider, {})
    env_key = env_map.get(key_kind)
    if env_key:
        value = (os.environ.get(env_key) or "").strip()
        if value:
            return value
    if provider == "gmail" and key_kind == "client_id":
        return _SHIPPED_GOOGLE_CLIENT_ID
    return ""


def is_oauth_provider_configured(provider: str) -> bool:
    """
    Return True if the provider has client_id set so one-click sign-in works.
    Used by GET /api/email/oauth-status to decide whether to show Gmail/Microsoft in the UI.
    Gmail: client_secret optional (Desktop app flow works without it).
    Microsoft: requires client_secret.
    """
    if provider == "microsoft_imap":
        provider = "microsoft"  # same client registration as the Graph lane
    if provider not in ("gmail", "microsoft"):
        return False
    client_id = _get_oauth_client_credential(provider, "client_id")
    if not client_id and provider == "gmail":
        client_id = _SHIPPED_GOOGLE_CLIENT_ID
    if not client_id:
        return False
    if provider == "gmail":
        return True  # Built-in or user client_id is enough; secret optional for Desktop app
    client_secret = _get_oauth_client_credential(provider, "client_secret")
    return bool(client_secret)


def get_state_provider(state: str) -> Optional[str]:
    """Return provider for a given state, or None if invalid/expired. Does not consume state."""
    states = _load_states()
    entry = states.get(state)
    if not entry:
        return None
    if (entry.get("created_at") or 0) + STATE_TTL_SECONDS < time.time():
        return None
    return entry.get("provider")


def get_state_user(state: str) -> Tuple[Optional[str], Optional[str]]:
    """Return (username, user_scope_id) from state for callback binding."""
    states = _load_states()
    entry = states.get(state)
    if not entry:
        return None, None
    if (entry.get("created_at") or 0) + STATE_TTL_SECONDS < time.time():
        return None, None
    username = (entry.get("username") or "").strip() or None
    scope = (str(entry.get("user_scope_id") or "").strip() or None)
    return username, scope


def get_authorization_url(
    provider: str, redirect_uri: str, username: Optional[str] = None, user_scope_id: Optional[str] = None,
    imap: bool = False, login_hint: Optional[str] = None,
) -> Tuple[str, str]:
    """
    Build OAuth authorization URL with PKCE and store state/code_verifier.
    Returns (authorization_url, state). Raises ValueError if provider or client_id missing.

    login_hint preselects WHICH mailbox the consent screen offers. Without it a
    user upgrading account B while signed in to the provider as A silently
    re-consents A - the identity comes back from the token, not from the request,
    so the wrong account is upgraded (or a second account row appears) with no
    feedback. Both Google and Microsoft honour the parameter.
    """
    if provider not in PROVIDERS:
        raise ValueError(f"Unknown provider: {provider}")
    conf = PROVIDERS[provider]
    client_id = _get_oauth_client_credential(provider, "client_id")
    if not client_id and provider == "gmail":
        client_id = _SHIPPED_GOOGLE_CLIENT_ID
    if not client_id:
        raise ValueError(f"OAuth client ID not configured for {provider}. Add it in Settings.")
    verifier, challenge = _pkce_verifier_and_challenge()
    state = secrets.token_urlsafe(24)
    params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": " ".join(conf.get("imap_scopes") or conf["scopes"]) if imap else " ".join(conf["scopes"]),
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "access_type": "offline",
        "prompt": "consent",
    }
    if provider == "microsoft":
        params.setdefault("response_mode", "query")
    if login_hint and str(login_hint).strip():
        params["login_hint"] = str(login_hint).strip()
    auth_url = conf["auth_url"] + "?" + urlencode(params)
    states = _load_states(to_write=True)
    states[state] = {
        "provider": provider,
        "code_verifier": verifier,
        "redirect_uri": redirect_uri,
        "username": username,
        "user_scope_id": user_scope_id,
        "created_at": time.time(),
    }
    _save_states(states)
    return auth_url, state


def exchange_code_for_tokens(
    provider: str,
    code: str,
    state: str,
    redirect_uri: str,
) -> Dict[str, Any]:
    """
    Exchange authorization code for access/refresh tokens; store in credential_store.
    Returns token response dict (with access_token, refresh_token, expires_in).
    Invalidates state after use. Raises ValueError on invalid state or exchange error.
    """
    states = _load_states(to_write=True)
    entry = states.pop(state, None)
    _save_states(states)
    if not entry or entry.get("provider") != provider:
        raise ValueError("Invalid or expired state. Please start the login again.")
    code_verifier = entry.get("code_verifier")
    if not code_verifier:
        raise ValueError("Missing code_verifier for state.")

    # Retrieve scoped user info from state so tokens land in the right bucket
    username = entry.get("username")
    user_scope_id = entry.get("user_scope_id")

    # Use the exact redirect_uri from the auth request (Google requires character-for-character match)
    exchange_redirect_uri = entry.get("redirect_uri") or redirect_uri
    if provider not in PROVIDERS:
        raise ValueError(f"Unknown provider: {provider}")
    conf = PROVIDERS[provider]
    client_id = _get_oauth_client_credential(provider, "client_id")
    if not client_id and provider == "gmail":
        client_id = _SHIPPED_GOOGLE_CLIENT_ID
    client_secret = _get_oauth_client_credential(provider, "client_secret")
    token_url = conf["token_url"]
    payload = {
        "client_id": client_id,
        "code": code,
        "redirect_uri": exchange_redirect_uri,
        "grant_type": "authorization_code",
        "code_verifier": code_verifier,
    }
    if client_secret:
        payload["client_secret"] = client_secret
    elif provider == "gmail":
        # Google's token endpoint sometimes requires client_secret to be present
        # (even for Desktop clients). Sending empty can avoid "client_secret is missing".
        payload["client_secret"] = ""
    headers = {"Accept": "application/json", "Content-Type": "application/x-www-form-urlencoded"}
    resp = requests.post(token_url, data=payload, headers=headers, timeout=30)
    if resp.status_code != 200:
        err_msg = _safe_oauth_error(resp)
        logger.warning("Token exchange failed: %s %s", resp.status_code, err_msg)
        raise ValueError(f"Token exchange failed: {err_msg}")
    data = resp.json()
    access = data.get("access_token")
    refresh = data.get("refresh_token")
    if not access:
        raise ValueError("No access_token in response")
    expires_in = data.get("expires_in")
    expires_at = time.time() + int(expires_in) if expires_in else None
    account_id = _get_account_id_from_tokens(provider, access, data)
    set_email_oauth_tokens(account_id, provider, access, refresh or "", expires_at, username=username, user_scope_id=user_scope_id)
    return {**data, "account_id": account_id, "username": username, "user_scope_id": user_scope_id}


def get_oauth_callback_redirect_uri(request_base_url: str) -> str:
    """Build redirect_uri for OAuth callback from request base URL."""
    base = request_base_url.rstrip("/")
    return f"{base}/api/email/oauth/callback"


def get_valid_access_token(account_id: str, provider: str, username: Optional[str] = None, user_scope_id: Optional[str] = None) -> Optional[str]:
    """
    Return a valid access token for the account, refreshing if expired.
    Returns None if credentials missing, invalid, or refresh fails.
    Optional username/user_scope_id for multi-user credential scope.
    """
    # Use the robust lookup from credential_store which handles all candidates
    # (primary scope, legacy scope, admin fallback, provider name variants)
    creds = get_email_credentials(account_id, provider, username, user_scope_id=user_scope_id)

    if not (creds and creds.get("type") == "oauth"):
        append_domain_log_always("backend", f"OAUTH_ERROR credentials_missing account={_mask_account(account_id)} provider={provider} scope_set={bool(user_scope_id)}")
        return None

    access = creds.get("access_token")
    refresh = creds.get("refresh_token")
    expires_at = creds.get("expires_at")
    now = time.time()
    if access and (expires_at is None or now + TOKEN_EXPIRY_BUFFER < expires_at):
        return access
    
    # Refresh required or token expired
    if not refresh or provider not in PROVIDERS:
        append_domain_log_always("backend", f"OAUTH_WARNING refresh_impossible account={_mask_account(account_id)} has_refresh={bool(refresh)}")
        return access  # Return possibly expired token; caller may get 401
    
    append_domain_log_always("backend", f"OAUTH_REFRESH_START account={_mask_account(account_id)} provider={provider}")
    conf = PROVIDERS[provider]
    client_id = _get_oauth_client_credential(provider, "client_id")
    client_secret = _get_oauth_client_credential(provider, "client_secret")
    token_url = conf["token_url"]
    payload = {
        "client_id": client_id,
        "refresh_token": refresh,
        "grant_type": "refresh_token",
    }
    if client_secret:
        payload["client_secret"] = client_secret
    elif provider == "gmail":
        payload["client_secret"] = ""
    headers = {"Accept": "application/json", "Content-Type": "application/x-www-form-urlencoded"}
    try:
        resp = requests.post(token_url, data=payload, headers=headers, timeout=30)
        if resp.status_code != 200:
            err_msg = _safe_oauth_error(resp)
            logger.warning("Token refresh failed for %s: %s %s", provider, resp.status_code, err_msg)
            append_domain_log_always("backend", f"OAUTH_REFRESH_ERROR account={_mask_account(account_id)} status={resp.status_code} error={err_msg}")
            return access
        data = resp.json()
        new_access = data.get("access_token")
        if not new_access:
            append_domain_log_always("backend", f"OAUTH_REFRESH_ERROR account={_mask_account(account_id)} reason=no_access_token_in_response")
            return access
        expires_in = data.get("expires_in")
        new_expires_at = time.time() + int(expires_in) if expires_in else None
        # Honor refresh-token rotation: providers like Microsoft (and Google with
        # rotation enabled) issue a new refresh_token on each refresh and invalidate
        # the old one. Fall back to the existing token when the response omits it.
        new_refresh = data.get("refresh_token") or refresh

        # Determine best scope for saving back the refreshed token
        save_scope = user_scope_id
        # If we found it in a fallback scope, we should probably keep it there?
        # For local admin setups, saving to 'None' (legacy) is safest to avoid fragmentation.
        if not user_scope_id or str(user_scope_id).strip() == str(Config.get("local_admin_scope_id")).strip():
            save_scope = None

        set_email_oauth_tokens(account_id, provider, new_access, new_refresh, new_expires_at, username, user_scope_id=save_scope)
        append_domain_log_always("backend", f"OAUTH_REFRESH_SUCCESS account={_mask_account(account_id)}")
        return new_access
    except Exception as e:
        logger.warning("Token refresh error for %s: %s", provider, e)
        append_domain_log_always("backend", f"OAUTH_REFRESH_EXCEPTION account={_mask_account(account_id)} error={e}")
        return access

