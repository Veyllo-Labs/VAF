# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""On-demand vision inference — turn an image into text via the configured vision backend.

This is the single choke point for "describe / answer about this image", used by:
  * the one-time *base description* generated when an image is first attached
    (so follow-up text turns stay grounded without re-sending the raw image), and
  * the ``analyze_image`` tool (targeted, on-demand re-analysis the agent triggers
    when it needs detail the base description doesn't cover).

The main reasoning model is kept text-only: it never receives raw image bytes.
Vision is a separate, on-demand service that returns text.

Backend selection (first match wins):
  1. ``vision_provider`` / ``vision_model`` from config (explicit override),
  2. the main provider, if it is vision-capable (e.g. veyllo, anthropic, gpt-4o),
  3. a safe per-provider default vision model,
  4. otherwise ``None`` — no vision backend available.

Design: this runs in the hot path and must never break a turn. It never raises;
on any problem it returns ``None`` so callers degrade gracefully.
"""
from __future__ import annotations

import errno
import logging
import os
import threading
from vaf.core.cost import usage_lane
from typing import Dict, List, Optional, Tuple

_log = logging.getLogger(__name__)

# The largest image kept with a chat as a file, and the largest one read back from a file.
IMAGE_FILE_MAX_BYTES = 25 * 1024 * 1024

# Comprehensive, deliberately NEUTRAL prompt for the one-time base description. Kept
# question-agnostic so every later turn (and the analyze_image tool) shares a stable,
# objective grounding instead of an answer shaped by the first question.
BASE_DESCRIPTION_PROMPT = (
    "Describe this image comprehensively and objectively for someone who cannot see it. "
    "Cover: the overall type/layout, ALL visible text (verbatim where short), the UI "
    "elements or objects present, their colours, and their spatial arrangement (what is "
    "where), plus anything notable or unusual. Do not interpret intent or give advice — "
    "only describe what is visibly there."
)


def select_vision_backend(config=None) -> Tuple[Optional[str], Optional[str]]:
    """Return ``(provider, model)`` to use for vision, or ``(None, None)`` if none is available.

    Decided by ``model_roles.resolve_role("vision")``: an explicit ``vision_provider``,
    else the main provider when it can see images, else nothing (never another vendor
    by itself). ``config`` reads that mapping instead of the installation's.

    Network: at most one GET of the local server's ``/v1/models`` (2 s timeout), and
    only when no vision provider is set and the main provider is ``local`` (does the
    running llama server have a projector?). Nothing else, and never a cloud call;
    this was already so before the resolver took the decision over."""
    from vaf.core.model_roles import resolve_role
    a = resolve_role("vision", config)
    return (a.provider, a.model) if a.provider else (None, None)


def vision_available() -> bool:
    """True if some vision backend is configured/derivable. Cheap: no cloud call, and the
    only network touch is ``select_vision_backend``'s local-server probe (local main
    provider, no vision provider set)."""
    try:
        provider, _ = select_vision_backend()
        return bool(provider)
    except Exception:
        return False


def load_image(img: Dict, *, user_scope_id=None, user_role=None) -> Dict:
    """``img`` with its bytes in ``data``. An image that already has them, or names no file,
    comes back as it is. Bytes are final, also when there are none: an empty file's image is
    never read from its path again, which outside this call would be a read for no account.

    Judged here, at the moment of the read, and not only when the image was stored: a chat
    keeps the path, and whoever works in the account's folder can put something else at it. The
    file is held to what the account may read (`user_jail`, then the file jail of a running
    tool if there is one, so a tool passes no account), and the bytes are those of the file
    that was judged (`vaf.tools.filesystem.open_stored`). No account means a direct consumer,
    as for `read_file`.

    Raises `vaf.PathEscape` for a file the account may not read, ``OSError`` for one that is
    gone, cannot be read or is larger than `IMAGE_FILE_MAX_BYTES` (``errno.EFBIG``)."""
    path, data = img.get("path"), img.get("data")
    if data or isinstance(data, (bytes, bytearray)) or not path:
        return img
    from vaf.core.office_package import read_at_most
    from vaf.tools.filesystem import open_stored, user_jail
    with user_jail(user_scope_id, user_role, mode="read"), open_stored(path) as fh:
        # Asked of the open file, and the read is bounded as well: a file can grow meanwhile.
        if (os.fstat(fh.fileno()).st_size > IMAGE_FILE_MAX_BYTES
                or len(data := read_at_most(fh, IMAGE_FILE_MAX_BYTES)) > IMAGE_FILE_MAX_BYTES):
            raise OSError(errno.EFBIG, os.strerror(errno.EFBIG))
        return {**img, "data": data}


def image_to_b64(img: Dict, *, user_scope_id=None, user_role=None) -> Optional[Tuple[str, str]]:
    """Return ``(base64_without_prefix, mime_type)`` for an image dict, or ``None``.

    Source order: inline ``img["data"]`` (raw ``bytes``, or base64 with an optional
    ``data:...;base64,`` prefix), else the file at ``img["path"]`` (the current on-disk
    storage), read for the account in ``user_scope_id`` and ``user_role`` (`load_image`).
    Never raises - returns ``None`` if neither is usable (the file was removed, is too
    large, or this account may not read it), so callers degrade gracefully. This is the
    single accessor every byte consumer should use.

    Two shapes are accepted that callers used to convert by hand:

    * ``bytes`` in ``data``. Every producer of a fresh image holds bytes (a rendered PDF
      page, a browser screenshot) and had to base64-encode them just to be understood
      here, so the encoding lived at each call site instead of once.
    * a ``data:`` URI, whose media type is now read OUT of the URI when the dict does not
      declare one. It used to be dropped and replaced by the image/jpeg default, which
      is not a cosmetic difference: a provider that validates ``media_type`` against the
      bytes (Anthropic does) rejects a PNG labelled as JPEG, and a small image is passed
      through without the re-encode that would have made the label true.

    An explicit ``mime_type`` always wins, so no existing caller changes behaviour.
    """
    if not isinstance(img, dict):
        return None
    import base64

    try:
        img = load_image(img, user_scope_id=user_scope_id, user_role=user_role)
    except Exception as e:
        # The kind of failure only: its text may name a file of another account.
        _log.debug("image_to_b64: cannot read the image: %s", type(e).__name__)
        return None
    mime = img.get("mime_type") or ""
    raw = img.get("data")
    if isinstance(raw, (bytes, bytearray)):
        if not raw:
            return None
        return base64.b64encode(bytes(raw)).decode("ascii"), (mime or "image/jpeg")
    raw = raw or ""
    if raw:
        if raw.startswith("data:"):
            header, sep, rest = raw.partition(",")
            if not mime and ":" in header:
                mime = header.split(":", 1)[1].split(";", 1)[0]
            raw = rest if sep else raw
        return raw, (mime or "image/jpeg")
    return None


@usage_lane("vision")
def vision_infer(
    images: List[Dict],
    prompt: str,
    *,
    max_tokens: int = 1024,
    temperature: float = 0.2,
) -> Optional[str]:
    """Run vision on one or more images with a custom prompt; return the text, or ``None``.

    Args:
        images: ``[{"data": base64, "mime_type": str, "name": str}]`` — a leading
            ``data:...;base64,`` URI on ``data`` is tolerated. Oversized images are
            downscaled (vision_image_max_edge / vision_image_jpeg_quality).
        prompt: what to ask the vision model about the image(s).
        max_tokens: output bound for the vision response.

    Never raises; returns ``None`` if no vision backend is available or the call fails.
    """
    if not images or not (prompt or "").strip():
        return None
    try:
        from vaf.core.api_backend import APIBackendManager
        from vaf.core.config import Config
        from vaf.core.image_utils import downscale_image_b64

        provider, model = select_vision_backend()
        if not provider:
            return None

        max_edge = int(Config.get("vision_image_max_edge", 2000) or 2000)
        quality = int(Config.get("vision_image_jpeg_quality", 85) or 85)

        blocks: List[Dict] = [{"type": "text", "text": prompt}]
        for img in images:
            got = image_to_b64(img)
            if not got:
                continue
            raw, mime = got
            raw, mime = downscale_image_b64(raw, mime, max_edge, quality)
            blocks.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{raw}"}})
        if len(blocks) == 1:
            return None  # no usable image bytes (e.g. file gone)

        backend = APIBackendManager(provider)
        text = ""
        saw_error = False
        for chunk in backend.chat_completion(
            [{"role": "user", "content": blocks}],
            temperature=temperature,
            max_tokens=max_tokens,
            stream=True,
            model=model,
            tools=None,
        ):
            if isinstance(chunk, dict):
                text += chunk.get("content") or ""
                continue
            if not isinstance(chunk, str):
                continue
            # Providers DON'T raise on a backend failure — they yield a sentinel string
            # ("[API Error from <provider>: …]"). Treat that as a failure (return None) so a
            # poisoned error string never becomes an image description; a later turn can retry.
            if "[API Error from" in chunk:
                saw_error = True
                continue
            # Skip streamed control payloads the OpenAI-compatible backend yields alongside
            # content (tool_calls / finish_reason JSON) — same guard as BaseTool.query_llm.
            _s = chunk.strip()
            if _s.startswith("{") and any(k in chunk for k in ("tool_calls", "tool_use", "finish_reason")):
                continue
            text += chunk

        if saw_error:
            _domain_log(f"[VISION_INFER] {provider}/{model or 'default'} backend error — no description")
            return None
        from vaf.core.completion import strip_think_blocks
        text = strip_think_blocks(text) or ""  # never a model's reasoning in a stored description
        _domain_log(f"[VISION_INFER] {provider}/{model or 'default'} imgs={len(images)} -> {len(text)} chars")
        return text or None
    except Exception as e:  # never break the caller's turn
        _log.debug("vision_infer failed: %s", e)
        _domain_log(f"[VISION_INFER] FAILED: {e}")
        return None


# Process-wide memo of one-time image descriptions, keyed by the image's bytes, so a description
# is only ever given for the image that was read. Shared by the chat-upload base-description path
# (agent._ensure_image_base_descriptions) and the Image Viewer's /api/image/describe — both run
# in the same process (the headless agent is a thread inside the web server) — so the SAME image
# is described only ONCE, even in the race where the viewer is opened mid-turn. Bounded; lost on
# restart (regenerated; the persisted caches still apply). The per-key lock is held across the
# (slow) vision call so a concurrent request for the same image waits and reuses it.
_DESC_CACHE: Dict[str, str] = {}
_DESC_CACHE_MAX = 256
_DESC_KEY_LOCKS: Dict[str, "threading.Lock"] = {}
_DESC_GUARD = threading.Lock()


def _desc_cache_key(image: Dict) -> Optional[str]:
    if not isinstance(image, dict):
        return None
    data = image.get("data") or ""
    if data:
        import hashlib
        if isinstance(data, str):
            data = data.encode("utf-8", "ignore")
        return hashlib.sha256(data).hexdigest()
    return None


def describe_image_cached(image: Dict, *, max_tokens: Optional[int] = None,
                          user_scope_id=None, user_role=None) -> Optional[str]:
    """One-time base description of a single image, memoised process-wide by image identity.

    Use this (instead of calling vision_infer directly) wherever the *base description* is
    needed — the chat-upload path and the Image Viewer share this cache, so the same image is
    never described (and billed) twice. The file is read for the account in ``user_scope_id``
    and ``user_role`` before the memo is asked (`load_image`). Returns None if it cannot or may
    not be read, if there is no vision backend, or if the call fails.
    """
    try:
        image = load_image(image, user_scope_id=user_scope_id, user_role=user_role)
    except Exception:
        return None     # and never on to vision_infer with the path: it knows no account
    if max_tokens is None:
        try:
            from vaf.core.config import Config
            max_tokens = int(Config.get("vision_description_max_tokens", 1024) or 1024)
        except Exception:
            max_tokens = 1024

    key = _desc_cache_key(image)
    if not key:
        return vision_infer([image], BASE_DESCRIPTION_PROMPT, max_tokens=max_tokens)

    cached = _DESC_CACHE.get(key)
    if cached is not None:
        return cached
    with _DESC_GUARD:
        klock = _DESC_KEY_LOCKS.setdefault(key, threading.Lock())
    with klock:
        cached = _DESC_CACHE.get(key)
        if cached is not None:
            return cached
        desc = vision_infer([image], BASE_DESCRIPTION_PROMPT, max_tokens=max_tokens)
        if desc:
            _DESC_CACHE[key] = desc
            if len(_DESC_CACHE) > _DESC_CACHE_MAX:
                try:
                    _DESC_CACHE.pop(next(iter(_DESC_CACHE)))
                except Exception:
                    pass
        return desc


def build_visual_context_text(images: List[Dict], user_text: str = "") -> str:
    """Build the text block that replaces a raw image for the (text-only) main model.

    Each image becomes its persisted base description (or a clear "unavailable" marker),
    followed by an instruction to call ``analyze_image`` for anything the description
    doesn't cover. The original user text (if any) is appended after the context.
    """
    parts: List[str] = []
    for img in images or []:
        if not isinstance(img, dict):
            continue
        name = img.get("name") or "image"
        desc = (img.get("base_description") or "").strip()
        loc = ""
        path = img.get("path")
        if path:
            import os as _os
            loc = f" (file: attachments/{_os.path.basename(path)})"
        if desc:
            parts.append(f"[VISUAL CONTEXT — analysis of the attached image `{name}`{loc}:]\n{desc}")
        else:
            parts.append(f"[Attached image `{name}`{loc} — automatic analysis is unavailable.]")
    hint = (
        "(You cannot see the raw image directly — the text above IS your view of it, treat it as "
        "ground truth. The image file is saved in this chat's attachments/ folder; for anything the "
        "description doesn't cover — exact colours, positions, small text, or locating a specific "
        "object — call analyze_image(prompt=…), or read the file directly.)"
    )
    block = "\n\n".join(parts + [hint])
    return (block + "\n\n" + user_text).strip() if user_text else block


def _domain_log(msg: str) -> None:
    try:
        from vaf.core.log_helper import append_domain_log
        append_domain_log("backend", msg)
    except Exception:
        pass
