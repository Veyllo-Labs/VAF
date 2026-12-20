# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""
REST API for app config (for onboarding and other clients that cannot use WebSocket).

Endpoints:
- GET   /api/config - Get full config (auth required when local_network_enabled)
- PATCH /api/config - Merge and save config (auth required when local_network_enabled)
- POST  /api/config/model-roles - Which provider and model does each job use (admin)
"""

import logging
from typing import Any, Dict, Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Request, status

from vaf.api.user_routes import caller_is_admin, require_admin
from vaf.core.config import (
    Config,
    get_local_admin_scope_id,
    get_local_admin_username,
    pair_subagent_provider,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["config"])


def get_current_user_or_local_admin(request: Request) -> Dict[str, Any]:
    """Return current user from request.state (set by auth middleware) or treat as local admin.
    Includes user_scope_id for UUID-based data isolation."""
    user = getattr(request.state, "user", None)
    if user and isinstance(user, dict):
        scope = user.get("user_scope_id")
        return {
            "username": user.get("username", "admin"),
            "role": (user.get("role") or "user").lower(),
            "user_scope_id": str(scope) if scope else get_local_admin_scope_id(),
        }
    return {
        "username": get_local_admin_username(),
        "role": "admin",
        "user_scope_id": get_local_admin_scope_id(),
    }


def get_current_scope_id(request: Request) -> str:
    """Return current user's user_scope_id (for data scoping). Use get_current_user_or_local_admin when you need username/role too."""
    return get_current_user_or_local_admin(request).get("user_scope_id", get_local_admin_scope_id())


def get_current_username(request: Request) -> str:
    return get_current_user_or_local_admin(request).get("username", "admin")


@router.get("/config")
async def get_config(request: Request) -> Dict[str, Any]:
    """Return app config. Non-admins receive a scoped view (only their own connections)."""
    user = get_current_user_or_local_admin(request)
    full = Config.load()
    return Config.config_for_user(
        full,
        user.get("user_scope_id"),
        user.get("role", "user"),
        username=user.get("username"),
    )


@router.get("/config/context-effort")
async def get_context_effort(
    request: Request,
    provider: str = "",
    model: str = "",
) -> Dict[str, Any]:
    """The context-budget ladder for the CONFIGURED model, for the settings control.

    Read-only and computed, which is why it is its own endpoint rather than
    extra fields on GET /config: the ladder depends on the model's real window,
    not on a stored value. Writing goes through PATCH /config, where
    `context_compress_tokens` is admin-only like every other spend knob.

    `provider`/`model` override the saved config so a settings screen can ask
    what the ladder WOULD be for a provider the user has selected but not saved
    yet - the alternative was a second copy of the ladder in the browser.
    """
    get_current_user_or_local_admin(request)
    from vaf.core.context import resolve_context_effort

    cfg = Config.load()
    if provider:
        cfg = {**cfg, "provider": provider}
        if model:
            cfg[f"api_model_{provider}"] = model
    return resolve_context_effort(cfg)


@router.get("/config/model-fit")
async def get_model_fit(
    request: Request,
    provider: str = "",
    model: str = "",
    _admin: Dict[str, Any] = Depends(require_admin),
) -> Dict[str, Any]:
    """Whether `model` is one of `provider`'s models, for a settings screen that
    marks a stored value the runtime will ignore.

    Computed by `provider_registry.model_fits_provider`, the predicate the API
    backend applies to every call, so the hint and the runtime cannot disagree
    and the browser keeps no copy of the rule. Read-only; it writes nothing.

    Admin-only: the answer depends on the installation's `api_model_<provider>`
    values, so it would let any account test a guess against them, and the
    settings it serves are an admin's to change.
    """
    from vaf.core.provider_registry import model_fits_provider

    fits = model_fits_provider(provider, model, config=Config.load()) if model else True
    return {"provider": provider, "model": model, "fits": fits}


@router.post("/config/model-roles")
def post_model_roles(
    body: Optional[Dict[str, Any]] = Body(None),
    _admin: Dict[str, Any] = Depends(require_admin),
) -> Dict[str, Any]:
    """Which provider and model does each job use, for the settings overview.

    Computed by `model_roles.resolve_roles`, the resolver every lane asks, so the
    overview and the backend cannot disagree and the browser keeps no copy of the
    rules. Read-only; it writes nothing.

    `{"draft": {...}}` previews choices the user has made but not saved, on top of the
    saved config, like `context-effort` does for the provider; only the keys in
    `ROLE_CONFIG_KEYS` (returned as `keys`) are taken, so a draft carries no key, URL or
    secret into the resolver. POST because the draft is a set of keys, not a query.

    Admin-only: the rows name the installation's providers and models, which are an
    admin's to change, and the AI tab that reads them is admin-only.

    A plain `def`: resolving can wait on the local server's vision probe and the
    Tesseract check, which must not block the event loop.
    """
    from vaf.core.model_roles import ROLE_CONFIG_KEYS, resolve_roles

    draft = (body or {}).get("draft") if isinstance(body, dict) else None
    draft = {k: v for k, v in draft.items() if k in ROLE_CONFIG_KEYS} if isinstance(draft, dict) else {}
    rows = resolve_roles({**Config.load(), **draft}) if draft else resolve_roles()
    return {"roles": [a.as_dict() for a in rows], "keys": sorted(ROLE_CONFIG_KEYS)}


@router.get("/usage")
async def get_usage(
    request: Request,
    days: int = 30,
    _admin: Dict[str, Any] = Depends(require_admin),
) -> Dict[str, Any]:
    """Token and estimated-cost totals per user, newest-heaviest first.

    Admin-only, and that is not a formality: it lists every tenant's line by
    name, which is exactly what one tenant must not see about another. A
    non-admin asking about themselves has /usage/me below.
    """
    from vaf.core.cost import usage_totals

    return {**usage_totals(days=days), "costs_visible": True}


@router.get("/usage/me")
async def get_usage_me(request: Request, days: int = 30) -> Dict[str, Any]:
    """The caller's OWN line from the same ledger - no other user's numbers."""
    from vaf.core.cost import usage_totals

    user = get_current_user_or_local_admin(request)
    scope = str(user.get("user_scope_id") or "").strip()
    full = usage_totals(days=days)
    from vaf.core.cost import _scope_key

    mine = _scope_key(scope or None)
    rows = [r for r in full.get("users", []) if r.get("scope") == mine]

    # MONEY IS ADMIN-ONLY, and it is stripped HERE rather than hidden in the UI:
    # what a non-admin's browser never receives cannot be read out of a network
    # tab. Their own tokens and calls stay - that is their consumption - but the
    # cost of the instance's API keys is the operator's business, and so is any
    # comparison against the other accounts, which is why no share is sent
    # either (a percentage of a total is a statement about everyone else).
    # An ALLOWLIST, not a denylist. A list of what to REMOVE has to be extended
    # every time the ledger learns a new field, and it is only ever noticed when
    # somebody looks: `currencies` is a per-currency amount that has been going
    # out with this response since it was added, and `cache_saved` is a second
    # one. Naming what a caller may SEE means the next field this row grows is
    # withheld by default and has to be added deliberately.
    _OWN_FIELDS = (
        "scope", "username", "last_active",
        # Their own consumption, which is the point of the view.
        "input_tokens", "output_tokens", "tokens", "tokens_recorded",
        "calls", "no_usage_calls", "estimated_tokens",
        # Cache TOKENS are consumption too. `cache_saved` is money and is not here.
        "cache_read_tokens", "cache_write_tokens",
        "cache_measured_calls", "cache_measured_input_tokens",
    )

    def _own(row: dict) -> dict:
        return {k: v for k, v in row.items() if k in _OWN_FIELDS}

    rows = [_own(r) for r in rows]
    totals = dict(rows[0]) if rows else {"input_tokens": 0, "output_tokens": 0,
                                         "tokens": 0, "calls": 0}
    # `daily` is present but EMPTY rather than omitted: the page reads its
    # length, and a missing field would crash the tab instead of hiding a chart.
    return {"days": full.get("days"), "users": rows, "totals": totals,
            "daily": [], "costs_visible": False}


@router.get("/archive/chats")
async def list_archived_chats(request: Request) -> Dict[str, Any]:
    """This account's archived chats. Never another account's.

    The scope comes from the authenticated caller, never from a parameter: an
    archive that can be asked for by id is one request away from being read by
    the wrong person. The store re-checks the owner recorded inside each file
    as well, so this is the second of two locks rather than the only one.
    """
    from vaf.core.session import SessionManager

    user = get_current_user_or_local_admin(request)
    scope = user.get("user_scope_id")
    return {"chats": SessionManager().list_archived(user_scope_id=scope)}


@router.delete("/archive/chats/{chat_id}")
async def delete_archived_chat(chat_id: str, request: Request) -> Dict[str, Any]:
    """Remove one archived chat for good, for the caller's own archive only.

    The last copy: after this the chat is gone from the archive view and from
    the memory lane that reads it. The scope comes from the authenticated
    caller and the store re-checks the owner recorded inside the file, so a
    guessed id cannot delete somebody else's - and the answer is the same 404
    for absent and for foreign, which is what stops an id from being probed.
    """
    from vaf.core.session import SessionManager

    user = get_current_user_or_local_admin(request)
    scope = user.get("user_scope_id")
    mgr = SessionManager()
    if chat_id not in {c["id"] for c in mgr.list_archived(user_scope_id=scope)}:
        raise HTTPException(status_code=404, detail="Not found")
    if not mgr.delete_archived(chat_id, user_scope_id=scope):
        raise HTTPException(status_code=404, detail="Not found")
    return {"deleted": chat_id}


@router.get("/archive/search")
async def search_archive(request: Request, q: str = "") -> Dict[str, Any]:
    """Search every archived chat this account owns, not just an opened one."""
    from vaf.core.session import SessionManager

    user = get_current_user_or_local_admin(request)
    scope = user.get("user_scope_id")
    return {"hits": SessionManager().search_archived(q, user_scope_id=scope)}


@router.get("/archive/chats/{chat_id}")
async def read_archived_chat(chat_id: str, request: Request) -> Dict[str, Any]:
    """One archived chat's messages, for the viewer."""
    from vaf.core.session import SessionManager

    user = get_current_user_or_local_admin(request)
    scope = user.get("user_scope_id")
    mgr = SessionManager()
    if chat_id not in {c["id"] for c in mgr.list_archived(user_scope_id=scope)}:
        # Not "not found": the listing is already scoped, so anything missing
        # from it is either absent or somebody else's, and the answer must not
        # let the caller tell those two apart.
        raise HTTPException(status_code=404, detail="Not found")
    from vaf.core.session import InvalidSessionId, existing_session_files
    try:
        found = existing_session_files(mgr.archive_dir(scope), chat_id, first=True)
    except InvalidSessionId:
        raise HTTPException(status_code=404, detail="Not found") from None
    if not found:
        raise HTTPException(status_code=404, detail="Not found")
    data = mgr._read_session_file(found[0])
    return {
        "id": data.get("id") or chat_id,
        "name": data.get("name") or chat_id,
        "updated_at": data.get("updated_at") or "",
        "messages": [
            {"role": m.get("role"), "content": str(m.get("content") or ""),
             "timestamp": m.get("timestamp") or ""}
            for m in (data.get("messages") or [])
            if m.get("role") in ("user", "assistant")
        ],
    }


@router.get("/usage/fx")
async def get_fx_rate(request: Request, base: str = "EUR", quote: str = "USD") -> Dict[str, Any]:
    """The ECB daily reference rate, for converting the usage figures on screen.

    Server-side because the ECB's own endpoint sends no CORS headers, and
    because one instance should ask once a day rather than once per page view.
    Returns `{"rate": null}` when no rate is available: the page then offers no
    conversion at all instead of showing an unfounded number.
    """
    from vaf.core.cost import fx_rate

    get_current_user_or_local_admin(request)
    return {"rate": fx_rate(base=base, quote=quote)}


@router.get("/usage/prices")
async def get_usage_prices(request: Request) -> Dict[str, Any]:
    """Public list prices per provider, for the "what would this cost elsewhere" panel."""
    from vaf.core.cost import PRICES_AS_OF, price_catalog

    get_current_user_or_local_admin(request)
    # The date travels with the prices: a list price shown without one is a
    # claim about today that was only checked on some other day.
    return {"providers": price_catalog(), "as_of": PRICES_AS_OF}


@router.get("/usage/export")
async def export_usage(
    request: Request,
    days: int = 30,
    _admin: Dict[str, Any] = Depends(require_admin),
):
    """The usage report as XML, for a transparency record outside the product.

    Carries HOW each number was arrived at, not only the number: the tokens are
    the provider's own report for calls it billed, the money is an estimate from
    a price table, and calls to a model missing from that table are priced at
    the expensive end. A record that omits its own method invites being read as
    an invoice.
    """
    from xml.etree.ElementTree import Element, SubElement, tostring

    from fastapi.responses import Response

    from vaf.core.cost import usage_totals

    data = usage_totals(days=days)
    daily = data.get("daily") or []
    period_from = daily[0]["day"] if daily else ""
    period_to = daily[-1]["day"] if daily else ""
    root = Element("vaf-usage", {
        "days": str(data.get("days", days)),
        "from": period_from,
        "to": period_to,
    })

    # The note comes FIRST and in plain prose, because a reader who opens this
    # file in a spreadsheet sees the numbers before any explanation - and the
    # money in it is an estimate, not a bill. Written neutrally: it states how
    # each figure was produced and leaves the reader to judge it.
    SubElement(root, "note").text = (
        "This report covers "
        + (f"{period_from} to {period_to}" if period_from else "the selected period")
        + ". Token counts are the figures each provider reported for calls it "
        "billed; they are not counted by this software and do not depend on any "
        "tokenizer. Monetary amounts are ESTIMATES: they are calculated from "
        "published list prices per million tokens. Prompt tokens a provider "
        "reported as served from its cache are priced at that provider's "
        "published cached-input rate, and at the full input rate where it "
        "publishes none; batch and off-peak discounts and long-context "
        "surcharges are not applied, so the amounts can "
        "differ from an invoice. A model that is not in the price list is priced "
        "at the most expensive entry, which makes the amount an upper bound. "
        "Amounts are reported in the currency each provider publishes and are "
        "not converted between currencies. Local models are counted in tokens "
        "and carry no monetary amount."
    )

    method = SubElement(root, "method")
    SubElement(method, "tokens").text = (
        "Reported by the provider for each billed call (usage.input_tokens / "
        "usage.output_tokens), recorded at the moment of the call.")
    SubElement(method, "cost").text = (
        "Estimated from public list prices per million tokens, in the currency "
        "the provider publishes. Never converted between currencies.")
    SubElement(method, "scope").text = (
        "One ledger per account; lanes name the part of the software that made "
        "the call, and provider/model names where it ran.")

    def _amounts(parent, node_name: str, source: dict) -> None:
        """Write one <amount currency=.. value=../> per currency, never a sum."""
        for cur, val in sorted((source.get("currencies") or {}).items()):
            SubElement(parent, node_name, {"currency": cur, "value": f"{float(val):.4f}"})

    totals = data.get("totals") or {}
    t_el = SubElement(root, "totals", {
        "input-tokens": str(totals.get("input_tokens", 0)),
        "output-tokens": str(totals.get("output_tokens", 0)),
        "tokens": str(totals.get("tokens", 0)),
        "api-calls": str(totals.get("calls", 0)),
        "cost-is-upper-bound": "true" if totals.get("estimated_usd_incomplete") else "false",
    })
    _amounts(t_el, "estimated-amount", totals)

    users = SubElement(root, "users")
    for row in data.get("users") or []:
        u_el = SubElement(users, "user", {
            "name": str(row.get("username", "")),
            "input-tokens": str(row.get("input_tokens", 0)),
            "output-tokens": str(row.get("output_tokens", 0)),
            "tokens": str(row.get("tokens", 0)),
            "api-calls": str(row.get("calls", 0)),
            "token-share-percent": str(row.get("token_share", 0.0)),
            "tokens-recorded": "true" if row.get("tokens_recorded") else "false",
        })
        _amounts(u_el, "estimated-amount", row)

    providers = SubElement(root, "providers")
    for key, prov in sorted((totals.get("providers") or {}).items()):
        name, _, model = str(key).partition("/")
        p_el = SubElement(providers, "provider", {
            "name": name, "model": model,
            "tokens": str(prov.get("tokens", 0)),
            "api-calls": str(prov.get("calls", 0)),
        })
        _amounts(p_el, "estimated-amount", prov)

    days_el = SubElement(root, "daily")
    for day in daily:
        d_el = SubElement(days_el, "day", {
            "date": str(day.get("day", "")),
            "tokens": str(day.get("tokens", 0)),
            "api-calls": str(day.get("calls", 0)),
        })
        _amounts(d_el, "estimated-amount", day)
        for lane, lv in sorted((day.get("lanes") or {}).items()):
            l_el = SubElement(d_el, "lane", {
                "name": str(lane),
                "tokens": str(lv.get("tokens", 0)),
                "api-calls": str(lv.get("calls", 0)),
            })
            _amounts(l_el, "estimated-amount", lv)
        for key, pv in sorted((day.get("providers") or {}).items()):
            name, _, model = str(key).partition("/")
            p_el = SubElement(d_el, "provider", {
                "name": name, "model": model,
                "tokens": str(pv.get("tokens", 0)),
                "api-calls": str(pv.get("calls", 0)),
            })
            _amounts(p_el, "estimated-amount", pv)

    xml = tostring(root, encoding="utf-8", xml_declaration=True)
    return Response(
        content=xml,
        media_type="application/xml",
        headers={"Content-Disposition": f'attachment; filename="vaf-usage-{days}d.xml"'},
    )


@router.get("/provider-models")
async def get_provider_models() -> Dict[str, Any]:
    """Static per-provider model metadata (default + fallback list), the single source
    (Config.PROVIDER_MODELS) the web UI reads to populate provider/model dropdowns. Static
    and non-sensitive, so the route asks for no account itself, but it sits behind the
    network door (NetworkModeLayers): with Local Network off only this machine reaches it;
    with it on, a tokenless request passes only from this machine, and a network client (the
    HTTPS door included) must be admitted and hold a valid token. The live /v1/models list
    still takes precedence in the UI."""
    return Config.PROVIDER_MODELS


def _note_discord_admin_change(before: Dict[str, Any], after: Dict[str, Any], user: Dict[str, Any]) -> None:
    """The Discord admin is the one sender that channel answers, and the wizard sets it
    through this generic route (the verification step only reads the code back), so the
    pairing event for that channel is recorded here, from the diff of the saved config."""
    def admin_of(cfg: Any) -> str:
        dc = cfg.get("discord_config") if isinstance(cfg, dict) else None
        return str(dc.get("admin_user_id") or "").strip() if isinstance(dc, dict) else ""
    old, new = admin_of(before), admin_of(after)
    if old == new:
        return
    from vaf.core.security_events import log_security_event
    who = str(user.get("username") or "")
    # A replaced admin is two access changes: the old id lost the channel, the new one
    # gained it. `path` carries each id, so the two never collapse into one throttled line.
    if old:
        log_security_event("channel_unpaired", channel="discord", username=who, path=old, detail=f"admin {old}")
    if new:
        log_security_event("channel_paired", channel="discord", username=who, path=new, detail=f"admin {new}")


@router.patch("/config")
async def patch_config(
    body: Dict[str, Any],
    request: Request,
    _user: Dict[str, Any] = Depends(get_current_user_or_local_admin),
) -> Dict[str, Any]:
    """Merge provided keys into config and save. Non-admins: global keys ignored; connection toggles (Telegram/WhatsApp/Discord) stored per-user only."""
    # Named boundary: this path strips keys other writers own (below) and refuses a body
    # nested too deep or holding text UTF-8 cannot encode, but checks no key's VALUE
    # otherwise. A value only some writers check is caught at its reader instead, for
    # example `deepseek_reasoning_effort`: `vaf models config` refuses a bad one, here it is
    # stored, the backend ignores it with a warning and Settings shows it as ignored.
    try:
        # A body nested deeper than any config value, or with a lone surrogate in it, would
        # break every account's config read; FastAPI already refused a body that is not an
        # object.
        Config.require_save_body(body)
    except (TypeError, ValueError) as e:
        raise HTTPException(status_code=422,
                            detail=f"Settings not saved: {e}.") from e
    current = Config.load()

    # In server_mode: LAN settings are locked — they cannot be disabled via the API.
    if current.get("server_mode", False):
        _SERVER_LOCKED = {"local_network_enabled", "local_network_tls_enabled", "server_mode"}
        body = {k: v for k, v in body.items() if k not in _SERVER_LOCKED}
    # Keys only their own lane writes (the profile, the engine, the certificate pair, the
    # per-account connection lists): `Config.ROUTE_OWNED_KEYS`, for every caller. Inside the
    # messenger blocks, the pairings and the relay switch go back to their stored value
    # (`Config.ROUTE_OWNED_SUBKEYS`): the page sends its old copy of the whole block.
    body = Config.without_route_owned_keys(body, stored=current)

    # The shared rule (`is_admin_identity` over the request as authenticated), the one the
    # WebSocket save uses too; this path used to know only the role.
    is_admin = caller_is_admin(request)
    body = Config.split_connection_toggles(current, body, _user.get("user_scope_id"), is_admin=is_admin)
    # A changed sub-agent provider brings its gate along; without it the choice is inert.
    body = pair_subagent_provider(current, body)
    # API keys leave the payload here and go into the encrypted store. Without this the
    # read side would migrate a key on first read while this path kept writing raw into a
    # file nobody asks any more - the user changes their key, the UI says saved, and the
    # agent keeps using the old one. `absorb_config_keys` also fires the Veyllo-STT seed,
    # which used to hang off the key appearing in the config dict.
    from vaf.core.api_keys import absorb_config_keys
    merged = Config.merge_preserving_nonempty_sensitive(
        current, absorb_config_keys(body, is_admin=is_admin))
    Config.save(merged)
    _note_discord_admin_change(current, merged, _user)
    # Through the same funnel as GET, never raw: `merged` carries everything the file
    # holds - estate API keys, the KEK, other users' connection configs - and this
    # response goes to whoever sent the PATCH, admin or not. Returning it unfiltered was
    # a second copy of the leak the GET route had, one save away from every reader.
    return Config.config_for_user(merged, _user.get("user_scope_id"), "admin" if is_admin else "user",
                                  username=_user.get("username"))


@router.get("/config/api-keys")
async def list_api_keys(_: Dict[str, Any] = Depends(require_admin)) -> Dict[str, Any]:
    """Which providers have a key. Booleans only - a value is never returned.

    Settings has no other way to know since keys left `config.json`: `GET /api/config`
    answers `api_key_<provider>` with the empty default, so a working key reads there as
    "not configured". Handing the secret back to the browser to fix that would be the wrong
    repair; a per-provider boolean is the whole requirement, for showing the state and for
    offering the delete this sits next to.

    An unreadable store is a 503, not an empty list: "nothing configured" and "I cannot tell
    you" must not render as the same screen.
    """
    from vaf.core.api_keys import configured_providers, lossy_hint, stored_key_hints
    from vaf.core.secure_store import SecureStoreUnreadable

    # UI-managed config secrets (the OAuth client secrets) ride the same response: state
    # and a lossy hint, never a value. Restricted to `UI_MANAGED_SECRET_KEYS` on purpose -
    # `is_secret_config_key` also matches the KEK, the JWT signing secret and DB URLs, and
    # a hint of THOSE would be a leak with no user need behind it.
    cfg = Config.load()
    secrets = {
        key: lossy_hint(str(cfg.get(key)).strip())
        for key in sorted(Config.UI_MANAGED_SECRET_KEYS)
        if isinstance(cfg.get(key), str) and str(cfg.get(key)).strip()
    }
    try:
        # `hints` are lossy display strings (start + bullets + tail), for the question a
        # boolean cannot answer: WHICH key is stored here. They are placeholders in the
        # UI, never form values - a value would be echoed by the next save and stored as
        # the key, the loop that already poisoned one entry.
        return {"providers": configured_providers(), "hints": stored_key_hints(), "secrets": secrets}
    except SecureStoreUnreadable as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"The stored API keys could not be read ({exc}).",
        ) from exc


@router.delete("/config/channels/{channel}/credentials")
async def disconnect_channel(
    channel: str,
    _: Dict[str, Any] = Depends(require_admin),
) -> Dict[str, Any]:
    """Disconnect a messaging channel: stop its bridge, remove its login token from the key
    ring and from config.json, and clear its config block.

    The one way a channel's token goes away. A save cannot do it: an empty token field
    means "not re-sent" (the browser never receives the token, so every save echoes an
    empty one), and a saved `null` block is kept by the merge on purpose. That second rule
    is why "disconnect" on Discord used to change nothing on disk - the panel saved `null`
    and the whole block, token included, survived.

    The bridge stops first, so nothing is still sending with the token being removed.
    """
    import importlib

    from vaf.core.channel_secrets import clear_channel_secrets, has_channel_secret
    from vaf.core.channels import CHANNEL_SECRETS

    name = (channel or "").strip().lower()
    if name == "veyllo_app":
        # Its credential is the relay instance's secret: dropping it here would orphan the
        # instance on the relay, so it goes only with the instance itself.
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="The Veyllo App relay is dissolved with `vaf relay dissolve` or "
                   "POST /api/app-link/relay/dissolve, which removes its secret too.",
        )
    if name not in CHANNEL_SECRETS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"'{name}' has no login stored by VAF (channels with one: {', '.join(sorted(CHANNEL_SECRETS))}).",
        )
    try:
        importlib.import_module(f"vaf.api.{name}_bridge").stop_bridge()
    except Exception as e:  # noqa: BLE001 - a bridge that will not stop must not keep its token
        logger.warning("Could not stop the %s bridge before disconnecting: %s", name, e)
    removed = clear_channel_secrets(name)
    # Explicit removal of the block: a save of None is kept by the merge, a direct set is not.
    Config.set(f"{name}_config", None)
    if has_channel_secret(name) or Config.get(f"{name}_config"):
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"{name} still holds a login after the disconnect; treat it as still connected.",
        )
    return {"status": "disconnected", "channel": name, "removed": removed}


@router.delete("/config/secrets/{key_name}")
async def delete_config_secret(
    key_name: str,
    _: Dict[str, Any] = Depends(require_admin),
) -> Dict[str, Any]:
    """Remove one UI-managed config secret (an OAuth client secret). Explicit, like every
    secret removal here: a blank field means "not re-sent" on the save path and never
    deletes - the guard that keeps an unrelated save from wiping a secret is the same one
    that makes deletion impossible without its own call.

    The allowlist is the boundary, and it is deliberately much smaller than "everything
    classified secret": provider API keys have their own revocation endpoint with
    multi-source ordering this key shape does not need, and infrastructure secrets (the
    KEK, the JWT signing secret, DB URLs) must not be deletable from a settings page at
    all - that button would be an outage.
    """
    key = (key_name or "").strip()
    if key not in Config.UI_MANAGED_SECRET_KEYS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Not a UI-managed secret. Provider API keys use "
                   "DELETE /api/config/api-keys/{provider}.",
        )
    cfg = Config.load()
    if cfg.get(key):
        cfg[key] = ""
        Config.save(cfg)
    if Config.load().get(key):
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"'{key}' still holds a value after the delete; treat it as still set.",
        )
    return {"status": "deleted", "key": key}


@router.post("/config/api-keys/{provider}/check")
async def check_api_key(
    provider: str,
    _: Dict[str, Any] = Depends(require_admin),
) -> Dict[str, Any]:
    """Ask the provider whether the STORED key is usable. The key never leaves the server.

    Saving a wrong key used to be indistinguishable from saving a right one until the next
    chat turn failed, which is a bad place to learn it: the answer arrives as a chat error,
    detached from the screen that caused it.

    THE DISTINCTION THAT DECIDES THE ANSWER, and collapsing it would be the defect: a key
    the provider REJECTS (401/403) is a fact about the key, while a timeout, a DNS failure
    or a 5xx is a fact about the network or about the provider's day. Both are "the check
    did not succeed" and only the first says anything about what the user typed. They are
    reported as different outcomes, so nothing downstream can treat an outage as proof that
    a key is wrong.

    Deliberately NOT destructive. A failed check leaves the key exactly where it is: the
    user is told, and decides. Removing or rolling back on a failure would hand a provider's
    bad afternoon the power to undo a correct key, and a check is not a revocation.
    """
    import httpx

    from vaf.core.api_keys import ApiKeyUnavailable, resolve_api_key
    from vaf.core.provider_registry import models_discovery

    name = (provider or "").strip().lower()
    try:
        key = resolve_api_key(name)
    except ApiKeyUnavailable as exc:
        return {"result": "unreadable", "detail": str(exc)}
    if not key:
        return {"result": "missing"}

    disc = models_discovery(name)
    if disc is None:
        # No live listing for this provider - saying "ok" would be a claim nothing measured.
        return {"result": "unsupported"}

    url, auth = disc
    headers: Dict[str, str] = {}
    params: Dict[str, str] = {}
    if auth == "bearer":
        headers["Authorization"] = f"Bearer {key}"
    elif auth == "x-api-key":
        headers["X-Api-Key"] = key
        headers["anthropic-version"] = "2023-06-01"
    else:
        params["key"] = key

    try:
        async with httpx.AsyncClient(timeout=12.0) as client:
            resp = await client.get(url, headers=headers, params=params)
    except Exception as exc:                                # noqa: BLE001 - see docstring
        return {"result": "unreachable", "detail": type(exc).__name__}

    if resp.status_code in (401, 403):
        return {"result": "rejected", "status": resp.status_code}
    if resp.status_code >= 400:
        # Google is the one provider that refuses a bad key WITHOUT a 401: measured
        # 2026-08-01, an invalid key gets HTTP 400 with `"status": "INVALID_ARGUMENT"` and
        # the machine-readable `"reason": "API_KEY_INVALID"` in the error body. Found live -
        # the owner's mistyped Google key rendered as "could not reach the provider", which
        # is this endpoint committing the exact confusion it exists to prevent, from the
        # other side. So a 400-class answer is a verdict on the key precisely when the body
        # says so; a bare 400 can just as well be a malformed request and stays an outage.
        try:
            body = resp.text[:4000]
        except Exception:                                   # noqa: BLE001 - body is optional evidence
            body = ""
        if "API_KEY_INVALID" in body:
            return {"result": "rejected", "status": resp.status_code}
        return {"result": "unreachable", "status": resp.status_code}
    return {"result": "ok", "status": resp.status_code}


@router.delete("/config/api-keys/{provider}")
async def delete_api_key_route(
    provider: str,
    _: Dict[str, Any] = Depends(require_admin),
) -> Dict[str, Any]:
    """Revoke one provider key. Its own call, deliberately, not an empty field on save.

    People delete a key because it leaked, so this is a revocation and it reports like one:
    either the key is gone from every source that can answer for it, or this fails with the
    instruction to rotate it upstream. A blank field on the ordinary save path still means
    "not re-sent" and still changes nothing - that guard is what keeps a partially filled
    form from wiping a key, and it stays.
    """
    from vaf.core.api_keys import ApiKeyRevocationFailed, delete_api_key

    try:
        delete_api_key(provider)
    except ApiKeyRevocationFailed as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc)
        ) from exc
    return {"status": "revoked", "provider": (provider or "").strip().lower()}
