# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
import re
import requests
import os
import threading
import hashlib
import time
import json
from pathlib import Path
from typing import Optional
from urllib.parse import quote_plus, unquote, parse_qs, urlparse

from bs4 import BeautifulSoup

from vaf.core.narration import Narration as UI
from vaf.core.config import Config
from vaf.core.platform import Platform
from vaf.tools.base import BaseTool
from vaf.tools._browser_headers import browser_headers


def answer_from_page(tool, question: str, page_title: str, page_content: str, page_url: str, *,
                     brief: bool = True, max_tokens: int = 600, timeout: int = 30):
    """Answer `question` from ONE page, in a model call of its own: the page's text goes to that
    call and only the answer comes back, so a long page never enters the conversation.

    Shared by web_search (a brief answer per result page, `brief`) and webfetch's `prompt` (the
    extraction the model asked for, as long as it needs to be). `tool` is the calling BaseTool;
    its `query_llm` decides the backend. Returns the answer, or None when no answer came - the
    caller decides what to show instead. A worker that was stopped or timed out spends no call.
    """
    from vaf.core.bounded_run import cancel_requested
    if cancel_requested():
        return ""
    lang_instruction = ("Antworte auf Deutsch." if any(
        w in str(question or "").lower() for w in ["wie", "was", "wann", "wo", "wer", "warum"])
        else "Answer in English.")
    length_rule = ("- Be precise and factual (2-3 sentences max)" if brief else
                   "- Answer as completely as the request asks, and no further; keep the page's own "
                   "wording for names, numbers, versions and dates")
    prompt = f"""User Question: "{question}"

Page Title: {page_title}
Page URL: {page_url}

Page Content:
{page_content}

{lang_instruction}

CRITICAL INSTRUCTIONS:
- Extract SPECIFIC data: numbers, temperatures, dates, facts, names
- Example for weather: "Temperature: 5°C, Conditions: Partly cloudy, Humidity: 78%"
- Example for news: "Headline: [title], Key point: [summary]"
- DON'T say "page has no information" - extract what IS available!
- If truly no relevant data, say: "No specific data in snippet - visit source for details"
{length_rule}
- Use ONLY information from this page (not your training data)

Answer:"""
    try:
        answer = tool.query_llm(
            messages=[
                {"role": "system", "content": "You are a helpful assistant that answers questions based on web page content. Always use information from the provided page, not your training data."},
                {"role": "user", "content": prompt},
            ],
            # Small by default so a reasoning model finishes fast inside web_search's per-page
            # budget; query_llm falls back to reasoning_content if cut off.
            max_tokens=max_tokens,
            temperature=0.2,
            timeout=timeout,
        )
    except Exception:
        return None
    return answer or None


def _search_google(query: str, max_results: int) -> tuple[list, str | None]:
    """Try to get search results from Google (https://www.google.com/search?q=...).
    Returns (list of dicts with keys title, href, body; reason).
    reason is None if results returned, else 'blocked'|'no_results'|'error' for fallback hint."""
    out = []
    try:
        # Google expects spaces as + in query string: "wie wird das wetter" -> wie+wird+das+wetter
        url = "https://www.google.com/search?q=" + quote_plus(query)
        # Full, consistent browser header set (keep the German Accept-Language for
        # German-language results).
        headers = browser_headers(accept_language="de-DE,de;q=0.9,en-US;q=0.8,en;q=0.7")
        r = requests.get(url, timeout=8, headers=headers)
        if r.status_code != 200:
            return ([], "error")
        raw = r.text.lower()
        if "unusual traffic" in raw or "captcha" in raw or "denied" in raw:
            return ([], "blocked")
        soup = BeautifulSoup(r.text, "html.parser")

        seen_hrefs: set[str] = set()

        def add_result(title: str, href: str, snippet: str) -> bool:
            if not href or href.startswith("/") or "google.com" in href or href in seen_hrefs:
                return False
            seen_hrefs.add(href)
            title = (title or "").strip() or "No title"
            out.append({"title": title, "href": href, "body": (snippet or "")[:500]})
            return True

        # Strategy 1: classic div.g blocks
        for div in soup.select("div.g"):
            if len(out) >= max_results:
                break
            link_el = div.find("a", href=True)
            if not link_el:
                continue
            href = (link_el.get("href") or "").strip()
            title_el = div.find("h3")
            title = (title_el.get_text(strip=True) if title_el else link_el.get_text(strip=True)) or ""
            snippet_el = (
                div.find("div", class_=lambda c: c and "VwiC3b" in str(c))
                or div.find("div", class_=lambda c: c and "IsZvec" in str(c))
                or div.find("div", class_=lambda c: c and "aCOpRe" in str(c))
                or div.find("span", class_=lambda c: c and "st" in str(c).lower())
            )
            snippet = (snippet_el.get_text(strip=True) if snippet_el else "") or ""
            add_result(title, href, snippet)

        # Strategy 2: div.yuRUbf (link container) when div.g finds nothing
        if len(out) < max_results and soup.select("div.yuRUbf"):
            for yu in soup.select("div.yuRUbf"):
                if len(out) >= max_results:
                    break
                link_el = yu.find("a", href=True)
                if not link_el:
                    continue
                href = (link_el.get("href") or "").strip()
                h3 = yu.find("h3")
                title = (h3.get_text(strip=True) if h3 else link_el.get_text(strip=True)) or ""
                parent = yu.parent
                snippet = ""
                if parent:
                    for cls in ("VwiC3b", "IsZvec", "aCOpRe", "s"):
                        sel = parent.find("div", class_=lambda c: c and cls in str(c))
                        if sel:
                            snippet = sel.get_text(strip=True)[:500]
                            break
                add_result(title, href, snippet)

        # Strategy 3: any h3 with parent/sibling <a href="http..."> (catch alternate markup)
        if len(out) < max_results:
            for h3 in soup.find_all("h3"):
                if len(out) >= max_results:
                    break
                a = h3.find_parent("a") or h3.find_next("a")
                if not a or not a.get("href"):
                    continue
                href = (a.get("href") or "").strip()
                title = h3.get_text(strip=True) or ""
                nxt = h3.find_parent("div")
                snippet = ""
                if nxt:
                    nxt = nxt.find_next_sibling()
                    if nxt:
                        snippet = nxt.get_text(strip=True)[:500]
                add_result(title, href, snippet)

        if not out:
            return ([], "no_results")
        return (out, None)
    except Exception:
        return ([], "error")


def _search_brave_api(query: str, max_results: int) -> list:
    """Brave Search API. Returns list of {title, href, body} or [] on failure."""
    key = (Config.get_api_key("brave_search") or "").strip()
    if not key:
        return []
    try:
        url = "https://api.search.brave.com/res/v1/web/search?q=" + quote_plus(query)
        headers = {"X-Subscription-Token": key, "Accept": "application/json"}
        r = requests.get(url, timeout=10, headers=headers)
        if r.status_code != 200:
            label = "Rate limit" if r.status_code == 429 else f"HTTP {r.status_code}"
            UI.event("Web Search", f"Brave API: {label}", style="dim")
            return []
        data = r.json()
        results = (data.get("web") or {}).get("results") or []
        out = []
        for item in results[:max_results]:
            title = (item.get("title") or "").strip() or "No title"
            href = (item.get("url") or "").strip()
            body = (item.get("description") or "").strip()[:500]
            if href:
                out.append({"title": title, "href": href, "body": body})
        return out
    except Exception:
        return []


def _search_google_cse(query: str, max_results: int) -> list:
    """Google Custom Search JSON API. Returns list of {title, href, body} or [] on failure."""
    key = (Config.get_api_key("google_search") or "").strip()
    cx = (Config.get("google_search_engine_id") or "").strip()
    if not key or not cx:
        return []
    try:
        num = min(max(1, max_results), 10)
        url = "https://www.googleapis.com/customsearch/v1"
        params = {"key": key, "cx": cx, "q": query, "num": num}
        r = requests.get(url, params=params, timeout=10)
        if r.status_code != 200:
            label = "Rate limit" if r.status_code == 429 else f"HTTP {r.status_code}"
            UI.event("Web Search", f"Google CSE: {label}", style="dim")
            return []
        data = r.json()
        items = data.get("items") or []
        out = []
        for item in items:
            title = (item.get("title") or "").strip() or "No title"
            href = (item.get("link") or "").strip()
            body = (item.get("snippet") or "").strip()[:500]
            if href:
                out.append({"title": title, "href": href, "body": body})
        return out
    except Exception:
        return []


def _search_duckduckgo(query: str, max_results: int) -> list:
    """
    Direct DuckDuckGo Lite search — no third-party package.
    Uses lite.duckduckgo.com (plain HTML, no bot-challenge JS unlike the main endpoint).
    Uses requests + BeautifulSoup (both already VAF dependencies).
    Returns list of {title, href, body} identical to other search functions.
    """
    try:
        import time
        s = requests.Session()
        s.headers.update(browser_headers())
        # DDG may return 202 (bot challenge) under rate limiting — retry up to 3x with 4s wait
        r = None
        for attempt in range(3):
            r = s.post("https://lite.duckduckgo.com/lite/", data={"q": query}, timeout=10)
            if r.status_code == 200:
                break
            UI.event("Web Search", f"DuckDuckGo: HTTP {r.status_code} (attempt {attempt+1}/3) — retrying in 4s", style="dim")
            if attempt < 2:
                time.sleep(4)
        if r is None or r.status_code != 200:
            UI.event("Web Search", f"DuckDuckGo: failed after 3 attempts (HTTP {r.status_code if r else 'timeout'})", style="warning")
            _note_provider_error(f"DuckDuckGo failed after 3 attempts (HTTP {r.status_code if r else 'timeout'})")
            return []

        soup = BeautifulSoup(r.text, "html.parser")
        links = soup.select("a.result-link")
        snippets = soup.select("td.result-snippet")
        out = []
        seen: set[str] = set()

        for a, snippet_el in zip(links, snippets):
            if len(out) >= max_results:
                break
            href = unquote(a.get("href", ""))
            if not href or not href.startswith("http") or href in seen:
                continue
            seen.add(href)
            title = a.get_text(strip=True) or "No title"
            body = snippet_el.get_text(strip=True)[:500] if snippet_el else ""
            out.append({"title": title, "href": href, "body": body})

        if not out:
            UI.event("Web Search", "DuckDuckGo: 200 OK but 0 results parsed from HTML", style="dim")
        return out
    except Exception as _e:
        UI.event("Web Search", f"DuckDuckGo: exception — {str(_e)[:80]}", style="warning")
        _note_provider_error(f"DuckDuckGo: {str(_e)[:120]}")
        return []


# Provider failures are swallowed per-call (each provider falls through to the
# next), which once made a full search outage (DDG IP-blocked, no API keys)
# look like "no results found". Callers like the research agent read this to
# tell outages from genuine no-hits.
_PROVIDER_ERRORS: list = []
_PROVIDER_ERRORS_LOCK = threading.Lock()


def _note_provider_error(message: str) -> None:
    try:
        with _PROVIDER_ERRORS_LOCK:
            if len(_PROVIDER_ERRORS) < 20:
                _PROVIDER_ERRORS.append(str(message)[:160])
    except Exception:
        pass


def reset_search_provider_errors() -> None:
    with _PROVIDER_ERRORS_LOCK:
        _PROVIDER_ERRORS.clear()


def get_search_provider_errors() -> list:
    with _PROVIDER_ERRORS_LOCK:
        return list(_PROVIDER_ERRORS)


def get_web_search_results(query: str, max_results: int, *,
                           user_scope_id: str | None = None,
                           no_internal_fallback: bool = False) -> tuple[list, str, str | None]:
    """Try Brave API -> Google CSE API -> scrape Google -> DuckDuckGo. Returns (results, source_name, fallback_hint).

    ``user_scope_id`` is only consulted by the last-resort memory fallback, and only the
    caller can know it - see ``_search_internal_knowledge``.

    ``no_internal_fallback`` refuses that last resort. A caller that is asking the OUTSIDE
    WORLD whether something changed must never be answered with the user's own memory: the
    two would be indistinguishable to it, and a background pass would then "find" a fact it
    had itself stored and report it back as news. With no Brave/Google key configured and
    Google serving its unusual-traffic page, that path is not exotic - it is the default
    configuration's own fall-through. Such a caller wants an honest empty result instead."""
    fallback_hint = None

    # 1) Brave API
    brave_key = (Config.get_api_key("brave_search") or "").strip()
    if brave_key:
        results = _search_brave_api(query, max_results)
        if results:
            return (results, "Brave", None)
    else:
        UI.event("Web Search", "Brave API: no key configured — skipping", style="dim")

    # 2) Google Custom Search API
    google_key = (Config.get_api_key("google_search") or "").strip()
    google_cx  = (Config.get("google_search_engine_id") or "").strip()
    if google_key and google_cx:
        results = _search_google_cse(query, max_results)
        if results:
            return (results, "Google CSE", None)
    else:
        UI.event("Web Search", "Google CSE: no key configured — skipping", style="dim")

    # 3) Scrape Google
    results, google_reason = _search_google(query, max_results)
    if results:
        return (results, "Google", None)

    # 4) DuckDuckGo fallback (direct HTML — no third-party package)
    UI.event("Web Search", "Google: no results or blocked – using DuckDuckGo", style="dim")
    results = _search_duckduckgo(query, max_results)
    fallback_hint = {"blocked": "Google blockiert.", "no_results": "Google: keine Treffer.", "error": "Google: Fehler."}.get(google_reason, "Google: keine Treffer.")
    if results:
        return (results, "DuckDuckGo", fallback_hint)

    # 5) Last resort: VAF's own long-term memory (RAG). When every web provider
    # fails (rate limit, no API keys, network down) — or the topic is internal
    # and the web genuinely knows nothing — the knowledge base often does.
    # Refused when the caller needs OUTSIDE information specifically (see the docstring).
    if no_internal_fallback:
        return (results, "DuckDuckGo", fallback_hint)
    internal = _search_internal_knowledge(query, max_results, user_scope_id=user_scope_id)
    if internal:
        UI.event("Web Search", f"Falling back to internal knowledge: {len(internal)} snippet(s)", style="dim")
        return (internal, "Internal Knowledge (RAG)", "Websuche nicht verfügbar — Treffer stammen aus dem internen Langzeitgedächtnis.")
    return (results, "DuckDuckGo", fallback_hint)


def _search_internal_knowledge(query: str, max_results: int, *,
                              user_scope_id: str | None = None) -> list:
    """Search VAF's long-term memory (RAG) and shape hits like web results.

    Results carry memory:// hrefs and an internal_knowledge marker so reports
    and the UI can label them honestly as memory, not web sources.

    WHOSE memory is asked comes from the CALLER, handed down as an argument. It used to be
    resolved here, from ``os.environ["VAF_SESSION_ID"]`` through that session's metadata -
    and that variable is process-global, rewritten by every tool call of every worker. With
    more than one main worker (``parallel_main_workers``), the session it named at this
    moment could belong to someone else, and this fallback would then answer one user's web
    search with another user's memories. Not a missing scope, which already fails closed in
    server mode, but a real and wrong one.
    """
    try:
        scope = None
        if user_scope_id:
            try:
                from uuid import UUID
                scope = UUID(str(user_scope_id))
            except (ValueError, AttributeError, TypeError):
                scope = None   # unparseable is no scope, never someone else's

        from vaf.memory.rag import run_memory_search_sync
        raw = run_memory_search_sync(
            query=query, k=max(1, min(max_results, 8)),
            user_scope_id=scope, caller="websearch_fallback",
        )
    except Exception as e:
        _note_provider_error(f"internal knowledge: {str(e)[:100]}")
        return []
    if not raw or not raw.strip():
        return []

    results = []
    for i, block in enumerate(re.split(r'\n\n---\n\n', raw)[:max_results], 1):
        m = re.match(r'\[Source \d+\]\s*\(Relevance:\s*(\d+)%\)\s*\n([\s\S]*)', block.strip())
        text = (m.group(2) if m else block).strip()
        if not text:
            continue
        relevance = f" ({m.group(1)}% relevant)" if m else ""
        first_line = text.split("\n", 1)[0][:80]
        results.append({
            "title": f"Internes Wissen: {first_line}{relevance}",
            "href": f"memory://internal/{i}",
            "body": text[:500],
            "source": "internal_knowledge",
        })
    return results


_PAGE_READER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36")


def fetch_page_text(url: str, *, timeout: float = 4, limit: int = 5000,
                    username: str = "") -> Optional[str]:
    """The visible text of one result page, cut to `limit`, or None when it cannot be read.

    A search result is a URL a stranger chose - and an indexed page can redirect anywhere -
    so it is fetched through the destination guard (vaf/network/egress.py): never this
    machine, where a tokenless request is the owner, or the cloud metadata service. One
    reader for web_search, the research agent and the coder's deep search, which used to
    carry three copies of it, each with its own raw requests.get."""
    try:
        from vaf.network.egress import egress_session
        with egress_session(username=username) as http:
            r = http.get(url, timeout=timeout, headers={"User-Agent": _PAGE_READER_UA})
            if r.status_code != 200:
                return None
            html = r.text
        html = re.sub(r'<(script|style|noscript)[^>]*>.*?</\1>', ' ', html, flags=re.DOTALL | re.IGNORECASE)
        text = re.sub(r'<[^>]+>', ' ', html)
        text = re.sub(r'\s+', ' ', text).strip()
        return text[:limit]
    except Exception:
        return None


def fetch_page_html(url: str, *, selector: str = "", timeout: float = 10, limit: int = 3000,
                    username: str = "") -> str:
    """The HTML of one page, or of the first five elements `selector` picks, cut to `limit`.
    The coder's web_fetch. Through the destination guard like every outside URL; raises on
    a refused destination or an error status, so the caller reports why."""
    from vaf.network.egress import egress_session
    with egress_session(username=username) as http:
        resp = http.get(url, headers={"User-Agent": "Mozilla/5.0 VAF-Coder/1.0"}, timeout=timeout)
        resp.raise_for_status()
        html = resp.text
    if selector:
        try:
            from bs4 import BeautifulSoup
            elements = BeautifulSoup(html, "html.parser").select(selector)
            return ("\n".join(str(e) for e in elements[:5]) if elements
                    else f"No elements found for selector: {selector}")
        except ImportError:
            pass
    return html[:limit] + "..." if len(html) > limit else html


def web_cache_scope(user_scope_id) -> str:
    """WHOSE cache entry a web result is, or "" for "do not cache".

    An entry keyed on an EMPTY scope is a bucket every unscoped caller reads from and
    writes to, and the files hold the URL or query and the result in clear text - so on a
    shared instance one person's fetch would be served to another. Resolved exactly the
    way the memory lane resolves a missing scope (vaf/memory/rag.py): nothing when more
    than one identity can reach this machine, the local admin when only one can.
    Deliberately the same rule and not a second one, so the lanes cannot drift apart; the
    web search cache and the webfetch cache both ask here."""
    scope = str(user_scope_id or "").strip()
    if scope:
        return scope
    try:
        shared_instance = bool(Config.get("local_network_enabled", False))
    except Exception:
        shared_instance = True              # cannot tell -> treat as shared
    if shared_instance:
        return ""
    try:
        from vaf.core.config import get_local_admin_scope_id
        return str(get_local_admin_scope_id() or "").strip()
    except Exception:
        return ""


class WebSearchTool(BaseTool):
    name = "web_search"
    category    = "web"
    # WHOSE memory the last-resort RAG fallback may read. Declared rather than resolved
    # inside the tool: it used to come from a process-global env var, which with several
    # main workers could name another user's session (see _search_internal_knowledge).
    identity_kwargs = ("user_scope_id",)
    permission_level = "read"
    side_effect_class = "none"
    description = """Search the web for information. Automatically fetches full page content for accurate data extraction.

**USE THIS FOR:**
- Weather queries: web_search("weather [location] today") → Returns actual temperatures, conditions
- News queries: web_search("latest news [topic]") → Returns headlines and summaries
- Facts/definitions: web_search("what is X") → Returns specific facts and data
- Person info: web_search("who is [person]") → Returns biographical data
- Quick lookups: web_search("current [X]") → Returns current data/status

**IMPORTANT:** You can call this tool MULTIPLE TIMES in ONE response!
Example: User asks "Weather + News" → Call web_search TWICE (weather, then news)

**TIP:** For multiple searches, consider max_results=3 to keep context manageable.

**Safe search:** If the user wants only trusted/safer websites (e.g. "nur vertrauenswürdige Quellen", "only trusted sites"), use trusted_sources_only=true.

**DON'T use research_agent or workflows for simple lookups!**"""

    parameters = {
        "type": "object",
        "properties": {
            "query": {"type": "string"},
            "max_results": {
                "type": "integer",
                "description": "How many results to return (default: 5)",
            },
            "deep": {
                "type": "boolean",
                "description": "If true, fetch a short text preview from top results (slower). Default: false",
            },
            "open_in_browser": {
                "type": "boolean",
                "description": "If true, open result links in the default browser (tabs). Default: from settings.",
            },
            "trusted_sources_only": {
                "type": "boolean",
                "description": "If true, restrict results to trusted sources only (news, tech, academic from VAF sources). Safer search. Default: false",
            },
        },
        "required": ["query"]
    }

    # ── result cache: identical queries are served for a short TTL instead of
    #    re-searching + re-synthesising. Mirrors the file cache in webfetch.py.
    def _ws_cache_dir(self) -> Path:
        d = Config.APP_DIR / "tmp" / "web_search_cache"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _ws_cache_key(self, query, max_results, deep, trusted_sources_only, user_question,
                      user_scope_id=None) -> str:
        """Cache identity, keyed per USER.

        The cache directory is shared and its files hold the query and the result in clear
        text, so without the scope in the key one tenant's search - and whatever private
        phrasing rode along in `user_question` - is served to, and readable by, another."""
        raw = "|".join([
            (query or "").strip().lower(),
            str(max_results),
            str(int(bool(deep))),
            str(int(bool(trusted_sources_only))),
            (user_question or "").strip().lower(),
            str(user_scope_id or ""),
        ])
        return hashlib.md5(raw.encode("utf-8")).hexdigest()

    def _ws_cache_get(self, key: str, ttl: int):
        try:
            p = self._ws_cache_dir() / f"{key}.json"
            if p.exists():
                with open(p, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if time.time() - data.get("timestamp", 0) < ttl:
                    return data.get("result")
        except Exception:
            pass
        return None

    def _ws_cache_set(self, key: str, query: str, result: str) -> None:
        try:
            with open(self._ws_cache_dir() / f"{key}.json", "w", encoding="utf-8") as f:
                json.dump({"timestamp": time.time(), "query": query, "result": result}, f, ensure_ascii=False)
        except Exception:
            pass

    def run(self, **kwargs) -> str:
        query = kwargs.get('query', '')
        max_results = int(kwargs.get("max_results", 5) or 5)
        deep = bool(kwargs.get("deep", True))  # Changed from False to True - always fetch full pages!
        open_in_browser = kwargs.get("open_in_browser", None)
        trusted_sources_only = bool(kwargs.get("trusted_sources_only", False))
        return_raw = bool(kwargs.get("return_raw", False))  # Internal: return raw results dict
        user_question = kwargs.get("user_question", query)  # Extract original user question (fallback to query)
        no_internal_fallback = bool(kwargs.get("no_internal_fallback", False))
        if not query:
            return "Error: No query provided." if not return_raw else []

        try:
            max_results = max(1, min(max_results, 10))

            # ── result cache lookup: serve identical queries from the cache ──
            _cache_ttl = int(Config.get("web_search_cache_ttl_seconds", 900) or 0)
            _cache_scope = web_cache_scope(kwargs.get("user_scope_id"))
            _cache_eligible = (
                bool(Config.get("web_search_cache_enabled", True))
                and not return_raw
                and not open_in_browser
                and _cache_ttl > 0
                and bool(_cache_scope)
            )
            _cache_key = None
            if _cache_eligible:
                _cache_key = self._ws_cache_key(query, max_results, deep, trusted_sources_only,
                                                user_question, _cache_scope)
                _cached = self._ws_cache_get(_cache_key, _cache_ttl)
                if _cached is not None:
                    UI.event("Web Search", f"Cache hit ({query[:60]})", style="dim")
                    return _cached

            # ═══════════════════════════════════════════════════════════════
            # SOURCE FILTERING: trusted_sources_only OR smart intent-based
            # ═══════════════════════════════════════════════════════════════
            query_with_filter = query
            if trusted_sources_only:
                # Restrict to high-trust domains (built-in + user custom from settings), exclude disabled
                try:
                    from vaf.core.sources import get_source_manager
                    disabled = set(Config.get("trusted_sources_disabled") or [])
                    domains = [d for d in get_source_manager().get_domains_with_min_trust(min_score=7, limit=12) if d.lower() not in disabled]
                    custom = Config.get("trusted_sources_custom") or {}
                    for cat_sources in custom.values():
                        for s in cat_sources:
                            for d in (s.get("domains") or []):
                                if d and d.lower() not in disabled and d not in domains:
                                    domains.append(d)
                    domains = domains[:15]
                    if domains:
                        site_filter = " (" + " OR ".join(f"site:{d}" for d in domains) + ")"
                        query_with_filter = query + site_filter
                        UI.event("Web Search", f"Trusted sources only ({len(domains)} sites)", style="dim")
                except Exception:
                    pass
            else:
                # Smart source selection by intent (news/tech/academic)
                try:
                    from vaf.core.query_analyzer import analyze_query
                    intent = analyze_query(query)
                    if intent.suggested_sources and intent.confidence > 0.7:
                        site_filter = " (" + " OR ".join(f"site:{domain}" for domain in intent.suggested_sources[:10]) + ")"
                        query_with_filter = query + site_filter
                        UI.event("Smart Search", f"Using {intent.intent_type} sources ({len(intent.suggested_sources)} sites)", style="dim")
                except Exception:
                    pass

            # 1) Search: Brave API -> Google CSE API -> scrape Google -> DuckDuckGo
            reset_search_provider_errors()
            results, search_source, fallback_hint = get_web_search_results(
                query_with_filter, max_results, user_scope_id=kwargs.get('user_scope_id'),
                no_internal_fallback=no_internal_fallback)
            # If the filtered query found no real web results, retry without
            # the filter. A site: filter can legitimately have zero hits (live
            # incident: a weather query against a trusted-sources list without
            # weather sites) - and the internal-knowledge fallback inside
            # get_web_search_results makes `results` non-empty, which used to
            # silently skip this retry and report "web unreachable" while the
            # web was fine. Memory snippets never preempt the plain-query web
            # search; they remain the fallback if that also finds nothing.
            if query_with_filter != query and (
                    not results or search_source == "Internal Knowledge (RAG)"):
                UI.event("Smart Search", "No web results with source filter - retrying without filter", style="dim")
                _filtered_pass = (results, search_source, fallback_hint)
                results, search_source, fallback_hint = get_web_search_results(
                    query, max_results, user_scope_id=kwargs.get('user_scope_id'),
                    no_internal_fallback=no_internal_fallback)
                if not results:
                    results, search_source, fallback_hint = _filtered_pass
            
            if not results:
                return [] if return_raw else "No results found. (All search APIs returned empty — possible rate limit or network issue)"
            
            # If return_raw is True, return the raw results list
            if return_raw:
                return results

            if search_source == "Internal Knowledge (RAG)":
                # Unmistakable header: a user once read this as a working web
                # search because the generic "Web Search Results" framing buried
                # the fallback label. The reason line must be HONEST: claim an
                # outage only when providers actually errored - a clean
                # zero-hit search is "no results", and the model repeats
                # whatever this banner says to the user (live incident:
                # "Das Web ist gerade nicht erreichbar" for a fine network).
                _prov_errors = get_search_provider_errors()
                if _prov_errors:
                    _rag_reason = (
                        "The web search providers are unreachable (rate limit / network / missing API keys): "
                        + "; ".join(_prov_errors[:3]) + ". "
                        "Tell the user explicitly that the web could not be reached and these are memory results."
                    )
                else:
                    _rag_reason = (
                        "The web search ran fine but found NO results for this query. "
                        "Tell the user the search came up empty, not that the web is down."
                    )
                title = (
                    "### INTERNAL KNOWLEDGE - NOT WEB RESULTS\n"
                    f"**{_rag_reason} "
                    "The following snippets come from VAF's own long-term memory.**\n\n"
                )
            else:
                title = f"### Web Search Results ({search_source})\n"
                if fallback_hint:
                    title += f"*{fallback_hint}*\n\n"
            title += f"Query: {query}\n\n"
            
            def fetch_text(url):
                return fetch_page_text(url, limit=5000)

            def answer_question_with_page(user_question: str, page_title: str, page_content: str, page_url: str) -> str:
                """Use separate LLM context to answer user question based on single page."""
                answer = answer_from_page(self, user_question, page_title, page_content, page_url)
                if answer is None:
                    UI.event("Debug", f"LLM answer failed for '{page_title[:30]}'", style="dim")
                return answer

            def synthesize_final_answer(user_question: str, all_answers: list) -> str:
                """Create ONE final synthesized answer from multiple source answers."""
                # An abandoned worker's synthesis result is already discarded -
                # never spend a 35s LLM call on it (see checkpoint note above).
                from vaf.core.bounded_run import cancel_requested as _cancelled
                if _cancelled():
                    return ""
                try:
                    # Detect language from user question
                    lang = "German" if any(word in user_question.lower() for word in ["wie", "was", "wann", "wo", "wer", "warum"]) else "English"
                    lang_instruction = "Antworte auf Deutsch." if lang == "German" else "Answer in English."
                    
                    # Combine all answers into one text
                    all_answers_text = ""
                    for i, ans in enumerate(all_answers, 1):
                        all_answers_text += f"\n\nSource {i} ({ans['title']}):\n{ans['answer']}"
                    
                    prompt = f"""User Question: "{user_question}"

Multiple web search results:
{all_answers_text}

{lang_instruction}

Task: Synthesize ONE clear, concise answer (2-4 sentences) that combines the most relevant and accurate information from all sources.
- Focus on directly answering the user's question
- Include specific facts, dates, numbers when available
- If sources disagree, mention the most reliable/recent information
- Be natural and conversational

Final Answer:"""

                    answer = self.query_llm(
                        messages=[
                            {"role": "system", "content": "You are a helpful assistant that synthesizes information from multiple sources into a clear, concise answer."},
                            {"role": "user", "content": prompt}
                        ],
                        max_tokens=1000,  # bounded so the final synthesis fits the time budget; query_llm falls back to reasoning_content if cut off
                        temperature=0.3,
                        timeout=35,
                    )
                    
                    if answer:
                        return answer
                    else:
                        # DEBUG: Empty answer - save snapshot for analysis
                        import json
                        from datetime import datetime
                        debug_dir = Platform.data_dir() / "debug" / "web_search"
                        debug_dir.mkdir(parents=True, exist_ok=True)
                        
                        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
                        debug_file = debug_dir / f"empty_synthesis_{timestamp}.json"
                        
                        debug_data = {
                            "timestamp": timestamp,
                            "user_question": user_question,
                            "all_answers": all_answers,
                            "prompt": prompt,
                            "response": "EMPTY"
                        }
                        
                        with open(debug_file, 'w', encoding='utf-8') as f:
                            json.dump(debug_data, f, indent=2, ensure_ascii=False)
                        
                        UI.event("Debug", f"Empty synthesis - saved snapshot: {debug_file.name}", style="yellow")
                        return None
                except Exception as e:
                    UI.event("Debug", f"Final synthesis error: {str(e)[:60]}", style="dim")
                    return None

            summary = title
            preview_limit = min(max_results, 10) if deep else 0

            # Collect links for optional auto-open (dedupe)
            links = []
            seen = set()
            all_answers = []  # Collect answers from each page
            
            # HARD LIMIT: Stop if summary gets too large (approx 4000 tokens)
            # REDUCED from 12000 to 8000 to prevent context overflow (Issue #VAF-CTX-001)
            # When multiple web_search calls are made, 12000 chars each = 36000+ total chars
            MAX_SUMMARY_CHARS = 8000

            # Time budget: stay well under the tool-timeout wrapper, which HARD-KILLS web_search at
            # tool_timeout_seconds and discards everything. We self-stop early and return the snippets
            # (already added below) plus whatever page answers we managed to gather. The per-page deep
            # fetch + LLM synthesis is the slow part with a reasoning model, so it is gated on the budget.
            import time as _t
            try:
                from vaf.core.bounded_run import tool_budget_seconds as _tbs
                _tool_budget = float(_tbs(self, kwargs))
            except Exception:
                _tool_budget = 120.0
            _budget = max(40.0, _tool_budget - 10.0)          # safety margin before the hard kill
            _t_start = _t.monotonic()
            # A synthesis call can run up to its own timeout PAST the moment it starts, so leave headroom:
            # the final synthesis (~35s) must START before _deadline, and per-page work (~30s each) must
            # START before _perpage_deadline so the last one still finishes before the final begins.
            _deadline = _t_start + max(20.0, _budget - 40.0)
            _perpage_deadline = _t_start + max(10.0, _budget - 70.0)

            for i, res in enumerate(results, 1):
                # Respect stop button between result pages. TWO signals on
                # purpose: the shared should_stop flag is cleared as soon as
                # the main loop honors the stop, so an ABANDONED bounded
                # worker polling late sees False and crawled on as a zombie,
                # still feeding the one local llama-server (live incident
                # 2026-07-16). bounded_run's thread-local cancel event has no
                # such race - it stays set for this worker forever.
                from vaf.core.bounded_run import cancel_requested as _cancelled
                if _cancelled():
                    summary += "\n\n[Web search aborted by user.]"
                    UI.event("Web Search", "Stop requested - aborting remaining reads", style="dim")
                    break
                try:
                    from vaf.core.subagent_ipc import get_current_session_id as _gcsi
                    _sid = _gcsi()
                    if _sid:
                        from vaf.core.task_queue import TaskQueue as _TQ
                        if _TQ().should_stop(_sid):
                            summary += "\n\n[Web search aborted by user.]"
                            break
                except Exception:
                    pass

                # Check total size before adding more
                if len(summary) > MAX_SUMMARY_CHARS:
                    summary += f"\n\n[Stopped reading further results to prevent context overflow. {len(results) - i + 1} results omitted.]"
                    break
                    
                page_title = res.get("title", "").strip()
                link = res.get("href", "").strip()
                snippet = res.get("body", "").strip()

                summary += f"{i}. **{page_title}**\n"
                if snippet:
                    summary += f"   - Snippet: {snippet}\n"
                if link:
                    summary += f"   - Source: {link}\n"
                    if link and link not in seen:
                        seen.add(link)
                        links.append(link)
                    # Always show link in TUI (unless suppressed, e.g. when a Live TUI is active)
                    suppress = os.environ.get("VAF_SUPPRESS_WEB_SEARCH_EVENTS", "").strip().lower() in ("1", "true", "yes")
                    if not suppress:
                        UI.event("Web Search", f"Reading {link[:60]}...", style="dim")

                # For each result, analyze it with separate LLM context — but only while we are within
                # the per-page time budget. Once it passes we stop fetching/synthesising and just let the
                # already-added snippets stand, so the tool returns gracefully before the hard kill.
                page_content = None
                _within_budget = _t.monotonic() < _perpage_deadline
                if deep and link and i <= preview_limit and _within_budget:
                    # Fetch full page content if deep=True
                    # REDUCED from 2000 to 1500 chars to prevent context overflow (Issue #VAF-CTX-001)
                    page_content = fetch_text(link)
                    if page_content and len(page_content) > 1500:
                        page_content = page_content[:1500]
                elif snippet and _within_budget:
                    # Use snippet if deep=False (limit snippet length too)
                    page_content = snippet[:500] if len(snippet) > 500 else snippet
                
                if page_content:
                    UI.event("Web Search", f"Analyzing {page_title[:40]}...", style="dim")
                    answer = answer_question_with_page(user_question, page_title, page_content, link or "")
                    if answer:
                        all_answers.append({
                            "title": page_title,
                            "url": link,
                            "answer": answer
                        })
                        # DEBUG: Show individual answer summary (full answer for debugging)
                        UI.event("Debug", f"Summary {len(all_answers)}: {answer}", style="dim")
                        # Don't add individual answers to summary - we'll synthesize them later
                    elif deep:
                        # Fallback to preview if LLM fails
                        summary += f"   - Preview: {page_content[:300]}...\n"

                summary += "\n"

            # Synthesize ONE final answer -- but only from sources that actually carried data. The
            # per-page step emits a "No specific data in snippet ..." marker when a fetched page held only
            # navigation / boilerplate (common for JavaScript-rendered sites, e.g. weather pages). Feeding
            # those into synthesis yields an empty answer and pointless retries; detect and skip them.
            _NO_DATA_MARKERS = ("no specific data", "no relevant data", "only shows navigation")
            usable_answers = [a for a in all_answers
                              if not any(m in (a.get("answer") or "").lower() for m in _NO_DATA_MARKERS)]

            if usable_answers and _t.monotonic() >= _deadline:
                # Out of time budget: skip the (slow) final synthesis and return the gathered page
                # answers raw, so the tool finishes before the hard kill instead of being discarded.
                UI.event("Web Search", "Time budget reached - returning gathered answers (synthesis skipped).", style="warning")
                summary += "\n### 📊 Results (gathered; final synthesis skipped to stay responsive)\n"
                for idx, ans in enumerate(usable_answers, 1):
                    summary += f"{idx}. **{ans['title']}**: {ans['answer']}\n"
                    summary += f"   [Source]({ans['url']})\n\n"
            elif usable_answers:
                # DEBUG: Show all collected answers before synthesis
                UI.event("Debug", f"Collected {len(usable_answers)} answer(s) for synthesis", style="dim")
                for idx, ans in enumerate(usable_answers, 1):
                    # Show full answer for debugging (no truncation)
                    UI.event("Debug", f"  {idx}. {ans['title']}: {ans['answer']}", style="dim")

                UI.event("Web Search", "Synthesizing final answer...", style="dim")

                # RETRY LOOP: Try synthesis a couple of times in case of a transient empty generation
                final_answer = None
                max_retries = 2
                retry_count = 0

                while not final_answer and retry_count < max_retries:
                    if retry_count > 0:
                        UI.event("Web Search", f"Retrying synthesis (attempt {retry_count + 1}/{max_retries})...", style="yellow")

                    final_answer = synthesize_final_answer(user_question, usable_answers)

                    if not final_answer:
                        retry_count += 1
                        if retry_count < max_retries:
                            import time
                            time.sleep(1)  # Wait 1s before retry

                if final_answer:
                    # DEBUG: Show final synthesized answer (full text for debugging)
                    UI.event("Debug", f"Final synthesis result: {final_answer}", style="dim")

                    summary += f"\n### 🎯 Answer\n{final_answer}\n\n"
                    summary += "**Sources:**\n"
                    for idx, ans in enumerate(usable_answers, 1):
                        summary += f"{idx}. [{ans['title']}]({ans['url']})\n"
                else:
                    # Final fallback after all retries failed
                    UI.event("Warning", f"Synthesis failed after {max_retries} attempts - showing raw data", style="yellow")
                    summary += "\n### 📊 Results (Synthesis unavailable - raw answers)\n"
                    for idx, ans in enumerate(usable_answers, 1):
                        # Show full answers if synthesis completely failed
                        summary += f"{idx}. **{ans['title']}**: {ans['answer']}\n"
                        summary += f"   [Source]({ans['url']})\n\n"
            elif all_answers:
                # Had per-page results, but none carried extractable data (navigation / boilerplate only --
                # typical for JavaScript-rendered pages). Skip synthesis entirely: no empty generation, no
                # retries, no debug snapshots. Report it clearly so the agent tells the user honestly.
                UI.event("Web Search", "Pages had no extractable data (navigation/boilerplate only) - skipping synthesis", style="yellow")
                summary += ("\n### Note\nThe fetched pages did not contain the concrete data (only navigation / "
                            "page structure -- typical for JavaScript-rendered sites). Tell the user the live "
                            "values could not be retrieved from these pages, and offer the source links below.\n\n"
                            "**Sources:**\n")
                for idx, ans in enumerate(all_answers, 1):
                    summary += f"{idx}. [{ans['title']}]({ans['url']})\n"
            else:
                # Fallback 2: No LLM answers generated (LLM calls failed or snippets insufficient)
                # Snippets are already shown above - the agent can use them directly
                # Just add a note for transparency
                summary += f"\n💡 **Note:** Found {len(results)} search results (shown above with snippets). "
                summary += "LLM synthesis was not available. Visit source links for full details.\n"

            # Optional UX: auto-open links in browser (tabs)
            if open_in_browser is None:
                open_in_browser = bool(Config.get("ux_auto_open_links"))

            # Never auto-open in non-interactive mode
            import time
            from vaf.core.subagent_ipc import in_automation_run
            noninteractive = (
                os.environ.get("VAF_NONINTERACTIVE", "").strip().lower() in ("1", "true", "yes")
                or in_automation_run())
            if open_in_browser and not noninteractive and links:
                max_tabs = int(Config.get("ux_auto_open_max_tabs", 8) or 8)
                max_tabs = max(1, min(max_tabs, 20))
                for url in links[:max_tabs]:
                    ok = Platform.open_url(url)
                    if not ok:
                        UI.event("Web Search", f"⚠️ Could not open: {url[:60]}...", style="warning")
                    # Small delay between opens to avoid overwhelming the browser
                    time.sleep(0.3)

            # Follow-up nudge ONLY for a shallow (snippet-only) search. With deep=True (the default) the
            # pages were already fetched and analysed above, so telling the model "these are short snippets,
            # read the full page via webfetch" is false and actively harmful: observed the model think
            # "Ich sollte die Seite lesen" and re-call web_search (-> redundant-block, no answer) instead of
            # answering from the content it already had. Only nudge toward webfetch on a bare-snippet search.
            if links and not deep:
                _ex = links[0]
                lead = (
                    "**NEXT STEP (read this first):** the results below are short search snippets, NOT full "
                    "pages. If they do not already contain the concrete answer the user asked for (e.g. the "
                    f"actual weather values, a price, a date, specific details), call `webfetch(\"{_ex}\")` on "
                    "one of the source links to read the full page, then answer from its content. Do NOT just "
                    "hand the user the links.\n\n---\n\n"
                )
                summary = lead + summary

            # Cache the final formatted result for identical future queries (real
            # web results only — never the RAG fallback, empty, or error output).
            if _cache_eligible and _cache_key and search_source != "Internal Knowledge (RAG)":
                _final = summary.strip()
                if _final:
                    self._ws_cache_set(_cache_key, query, _final)

            return summary.strip()
        except Exception as e:
            return f"Error: {e}"
