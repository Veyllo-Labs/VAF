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

import asyncio
import logging
from typing import Any, Dict, Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, status

from vaf.api.user_routes import require_admin
from vaf.auth.caller import caller_is_admin, request_account
from vaf.core.config import Config

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["config"])


@router.get("/config")
async def get_config(request: Request) -> Dict[str, Any]:
    """Return app config. Non-admins receive a scoped view (only their own connections)."""
    user = request_account(request)
    full = Config.load()
    return Config.config_for_user(
        full,
        user["user_scope_id"],
        user["role"],
        username=user["username"],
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
    request_account(request)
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

    user = request_account(request)
    scope = user["user_scope_id"]
    full = usage_totals(days=days)
    from vaf.core.cost import _scope_key

    mine = _scope_key(scope)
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

    user = request_account(request)
    scope = user["user_scope_id"]
    return {"chats": SessionManager().list_archived(user_scope_id=scope)}


@router.delete("/archive/chats/{chat_id}")
async def delete_archived_chat(chat_id: str, request: Request,
                               for_good: bool = False) -> Dict[str, Any]:
    """Delete one archived chat, for the caller's own archive only.

    After this the chat is gone from the archive view and from the memory lane
    that reads it. `recoverable_until` says how long it can be brought back from
    the deleted chats, null when it cannot: with `for_good`, or on an installation
    that keeps none. The scope comes from the authenticated
    caller and the store re-checks the owner recorded inside the file, so a
    guessed id cannot delete somebody else's - and the answer is the same 404
    for absent and for foreign, which is what stops an id from being probed.
    """
    from vaf.core.session import SessionManager

    user = request_account(request)
    scope = user["user_scope_id"]
    mgr = SessionManager()
    if chat_id not in {c["id"] for c in mgr.list_archived(user_scope_id=scope)}:
        raise HTTPException(status_code=404, detail="Not found")
    # In a thread: it opens the message and the mail store, to discard the chat's waiting drafts.
    if not await _now_or_409(mgr.delete_archived, chat_id, user_scope_id=scope, for_good=for_good):
        raise HTTPException(status_code=404, detail="Not found")
    from vaf.core.deleted_chats import recoverable_until
    return {"deleted": chat_id, "recoverable_until": recoverable_until(chat_id)}


async def _now_or_409(step, *args, **named):
    """A step on the chat store in a thread. 409 with the reason when it cannot be done now: nothing
    was changed, and the same request can work in a moment."""
    from vaf.core.deleted_chats import DeletedChatError
    from vaf.core.session import ChatNotRemoved
    try:
        return await asyncio.to_thread(step, *args, **named)
    except (ChatNotRemoved, DeletedChatError) as e:
        raise HTTPException(status_code=409, detail=str(e)) from None


async def _brought_back(restore, name: str, scope) -> Dict[str, Any]:
    try:
        session_id = await _now_or_409(restore, name, scope)
    except OSError as e:
        from vaf import describe_error
        raise HTTPException(status_code=500, detail=f"The chat could not be brought back: {describe_error(e)}") from None
    if session_id is None:
        raise HTTPException(status_code=404, detail="Not found")
    return {"restored": session_id}


@router.post("/archive/chats/{chat_id}/restore")
async def restore_archived_chat(chat_id: str, request: Request) -> Dict[str, Any]:
    """Bring one of the caller's archived chats back into the list; `restored` is its id there,
    a new one when another chat has the old id by now. 404 for absent and for foreign alike."""
    from vaf.core.session import SessionManager
    return await _brought_back(SessionManager().restore_archived, chat_id,
                               request_account(request)["user_scope_id"])


@router.get("/archive/deleted")
async def list_deleted_chats(request: Request) -> Dict[str, Any]:
    """The caller's own deleted chats that can still be brought back, newest first, and for how
    many days this installation keeps them (0: not at all). An administrator gets their own here
    like everybody: there is no view of other accounts' deleted chats."""
    from vaf.core.deleted_chats import shown_days
    from vaf.core.session import SessionManager
    scope = request_account(request)["user_scope_id"]
    rows = await asyncio.to_thread(SessionManager().list_deleted, scope)
    return {"keep_days": shown_days(), "chats": [
        {k: row[k] for k in ("entry", "name", "deleted_at", "until", "message_count", "readable")}
        for row in rows]}


@router.get("/archive/deleted/preview")
async def preview_deleted_chats(
    days: int = Query(..., ge=0, le=365),
    _admin: Dict[str, Any] = Depends(require_admin),
) -> Dict[str, int]:
    """How many deleted chats of the whole installation would be removed for good if they were kept
    for `days`. One number and no names, for the question before an administrator saves it. Chats
    nobody can read count with 0 alone, because nothing else removes them."""
    from vaf.core.deleted_chats import count_over
    from vaf.core.session import SessionManager
    return {"count": await asyncio.to_thread(count_over, SessionManager(), days)}


@router.get("/archive/unreadable")
async def count_unreadable_chats(_admin: Dict[str, Any] = Depends(require_admin)) -> Dict[str, int]:
    """How many deleted chats of the installation cannot be read and are on nobody's list, because
    they do not say whose they are. A number and nothing else, for administrators."""
    from vaf.core.deleted_chats import unreadable
    from vaf.core.session import SessionManager
    return {"count": len(await asyncio.to_thread(unreadable, SessionManager()))}


@router.delete("/archive/unreadable")
async def remove_unreadable_chats(_admin: Dict[str, Any] = Depends(require_admin)) -> Dict[str, int]:
    """Remove them for good. Their attachments stay, because nobody knows which are theirs."""
    from vaf.core.deleted_chats import delete_unreadable
    from vaf.core.session import SessionManager
    return {"removed": await _now_or_409(delete_unreadable, SessionManager())}


@router.post("/archive/deleted/{entry}/restore")
async def restore_deleted_chat(entry: str, request: Request) -> Dict[str, Any]:
    """Bring one of the caller's deleted chats back into the list; the answer is that of
    `restore_archived_chat`. 409 with the reason when it is there and cannot come back now."""
    from vaf.core.session import SessionManager
    return await _brought_back(SessionManager().restore_deleted, entry,
                               request_account(request)["user_scope_id"])


@router.delete("/archive/deleted/{entry}")
async def remove_deleted_chat(entry: str, request: Request) -> Dict[str, int]:
    """Remove one of the caller's deleted chats for good, with its attachments."""
    from vaf.core.session import SessionManager
    gone = await _now_or_409(SessionManager().delete_deleted, entry,
                             request_account(request)["user_scope_id"])
    if not gone:
        raise HTTPException(status_code=404, detail="Not found")
    return {"removed": gone}


@router.delete("/archive/deleted")
async def remove_deleted_chats(request: Request) -> Dict[str, int]:
    """Remove every one of the caller's own deleted chats for good."""
    from vaf.core.session import SessionManager
    return {"removed": await _now_or_409(SessionManager().delete_deleted, None,
                                         request_account(request)["user_scope_id"])}


@router.get("/archive/search")
async def search_archive(request: Request, q: str = "") -> Dict[str, Any]:
    """Search every archived chat this account owns, not just an opened one."""
    from vaf.core.session import SessionManager

    user = request_account(request)
    scope = user["user_scope_id"]
    return {"hits": SessionManager().search_archived(q, user_scope_id=scope)}


@router.get("/archive/chats/{chat_id}")
async def read_archived_chat(chat_id: str, request: Request) -> Dict[str, Any]:
    """One archived chat's messages, for the viewer."""
    from vaf.core.session import SessionManager

    user = request_account(request)
    scope = user["user_scope_id"]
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

    request_account(request)
    return {"rate": fx_rate(base=base, quote=quote)}


@router.get("/usage/prices")
async def get_usage_prices(request: Request) -> Dict[str, Any]:
    """Public list prices per provider, for the "what would this cost elsewhere" panel."""
    from vaf.core.cost import PRICES_AS_OF, price_catalog

    request_account(request)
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


@router.patch("/config")
async def patch_config(
    body: Dict[str, Any],
    request: Request,
    _user: Dict[str, Any] = Depends(request_account),
) -> Dict[str, Any]:
    """Merge provided keys into config and save. A sign-in without an account is refused
    (`request_account`): its own choices would be stored as the local admin's.
    Non-admins: only their own choices are stored (reading replies aloud, their connection
    switches); every shared key is ignored."""
    # Named boundary: this path strips keys other writers own (below) and refuses a body
    # nested too deep, too large or holding text UTF-8 cannot encode, but checks no shared
    # key's VALUE otherwise (an admin's; no other account writes one). A value only some writers check is caught at its reader instead, for
    # example `deepseek_reasoning_effort`: `vaf models config` refuses a bad one, here it is
    # stored, the backend ignores it with a warning and Settings shows it as ignored.
    # The shared rule (`is_admin_identity` over the request as authenticated), the one the
    # WebSocket save uses too; this path used to know only the role.
    is_admin = caller_is_admin(request)
    try:
        # A body nested deeper than any config value, or with a lone surrogate in it, would
        # break every account's config read, and a huge one would slow it down; FastAPI already
        # refused a body that is not an object. In a thread, as the save below: both walk the
        # whole body, and every request runs on this loop.
        await asyncio.to_thread(Config.require_save_body, body, is_admin=is_admin)
    except (TypeError, ValueError) as e:
        raise HTTPException(status_code=422,
                            detail=f"Settings not saved: {e}.") from e
    try:
        _, merged = await asyncio.to_thread(lambda: Config.apply_settings_save(
            body, user_scope_id=_user["user_scope_id"], is_admin=is_admin,
            username=_user["username"], checked=True))
    except OSError as e:
        # config.json cannot be read or written now, or could not when these were loaded.
        from vaf import describe_error
        logger.warning("Settings not saved: %s", e)
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                            detail=f"Settings not saved: {describe_error(e)}") from e
    # Through the same funnel as GET, never raw: `merged` carries everything the file
    # holds - estate API keys, the KEK, other users' connection configs - and this
    # response goes to whoever sent the PATCH, admin or not. Returning it unfiltered was
    # a second copy of the leak the GET route had, one save away from every reader.
    return Config.config_for_user(merged, _user["user_scope_id"], "admin" if is_admin else "user",
                                  username=_user["username"])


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
    with Config._locked():  # from load to save, so no other write in between is lost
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

    from vaf.core.api_keys import ApiKeyUnavailable, key_rejected, resolve_api_key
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

    if resp.status_code >= 400:
        try:
            body = resp.text[:4000]
        except Exception:                                   # noqa: BLE001 - body is optional evidence
            body = ""
        rejected = key_rejected(resp.status_code, body)
        return {"result": "rejected" if rejected else "unreachable", "status": resp.status_code}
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
