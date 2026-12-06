"""The host-side web-search provider: Exa over the sidecar's ``urlopen`` seam.

The chat agent decides *when* to search (S1, the tool call); this module owns *how*, and it is
deliberately the smallest possible surface for that job:

* **Exa, authenticated from the environment (S2).** ``POST https://api.exa.ai/search`` with
  ``Authorization: Bearer $EXA_API_KEY``, body ``{"query", "numResults", "type": "auto"}``. The key
  is read from :data:`EXA_KEY_ENV_VAR` on every call, never stored, never formatted into a message.
* **Host-side, stdlib-only (S4).** The HTTP seam is :data:`HttpOpener` — the same
  ``opener(request, timeout) -> response`` shape :mod:`allice_core.diagnostics` established — so a
  test hands in a fake and the real request body, headers and status mapping are exercised with no
  socket. No new runtime dependency (no ``httpx``, no ``exa-py``, no ``ddgs``) and no Tauri WebView
  HTTP permission: the skills sandbox stays network-blocked and nothing here runs in it.
* **Unavailable is an outcome, not an exception (S3).** :func:`search_web` never raises at its
  caller: a missing key, a rejected key, throttling, a timeout, a dead network, a broken transport
  and a body that is not Exa's answer all return :data:`STATE_UNAVAILABLE` with a short ``code``
  (machine) and ``reason`` (person). An answer that ran and found nothing is :data:`STATE_EMPTY` —
  a real answer, and the distinction the agent needs so it never claims the web was searched when it
  was not. "Never raises" is this module's own promise, not something the agent's catch-all grants
  it: the ladder ends at ``except Exception`` (so a barge-in's ``CancelledError``, which is a
  ``BaseException``, still propagates).

Two more details are load-bearing:

* **A total deadline on a search-only pool.** :func:`search_web_async` runs the blocking urllib
  call on this module's own small :class:`~concurrent.futures.ThreadPoolExecutor` and bounds the
  *caller's* wait with :data:`SEARCH_TIMEOUT_SECONDS` — the whole search (DNS, connect, read), not
  one socket operation. On expiry the search thread is abandoned to finish or trip its own socket
  timeout, and the caller gets the timeout outcome immediately. The pool is separate from
  :func:`asyncio.to_thread`'s default executor on purpose: a hung search must never occupy the
  worker ``agent.py`` also uses for camera capture, and a barged-in one must not delay anything but
  itself.
* **Model-facing text.** :func:`format_results` renders one short line per result inside a
  clearly delimited block, so the agent injects a bounded amount of context. Every rendered field
  is bounded (a page owns its own title and URL) and stripped of the block's own delimiters, so the
  third-party text can never end the frame it is rendered inside.
"""

from __future__ import annotations

import asyncio
import functools
import json
import os
import threading
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Final, Protocol, TypeAlias, cast

from allice_core.llm.opencode import USER_AGENT

__all__ = [
    "DEFAULT_NUM_RESULTS",
    "EXA_ENDPOINT",
    "EXA_KEY_ENV_VAR",
    "MAX_SNIPPET_CHARS",
    "MAX_TITLE_CHARS",
    "MAX_URL_CHARS",
    "SEARCH_TIMEOUT_SECONDS",
    "STATE_EMPTY",
    "STATE_RESULTS",
    "STATE_UNAVAILABLE",
    "HttpOpener",
    "HttpResponse",
    "SearchOutcome",
    "SearchResult",
    "format_results",
    "search_web",
    "search_web_async",
    "shutdown_search_executor",
]

#: Exa's search endpoint (S2, verified 2026-12-06 against the Exa docs).
EXA_ENDPOINT: Final = "https://api.exa.ai/search"

#: Where the user's Exa key lives. Read per call; an empty or blank value means "no search".
EXA_KEY_ENV_VAR: Final = "EXA_API_KEY"

#: Exa's own default, and a good one: five hits is what fits in a model's context with snippets.
DEFAULT_NUM_RESULTS: Final = 5

#: The total budget for one search, measured where it matters: the caller's wait in
#: :func:`search_web_async`. It is also handed to ``urlopen`` as the (per-socket) timeout, so a
#: thread abandoned at the deadline trips its own socket bound rather than lingering. Exa answers a
#: Lite search in a few hundred ms; 15 s is generous and still shorter than a person will wait
#: before deciding the assistant is broken.
SEARCH_TIMEOUT_SECONDS: Final = 15.0

#: How many searches may block at once. Two is deliberate: one hung search cannot delay the next
#: query, and a third waits its turn instead of spawning a thread per call.
SEARCH_THREAD_COUNT: Final = 2

#: How much of one result's text becomes its snippet. Long enough to be useful, short enough that
#: five results cannot crowd out the conversation they are injected into.
MAX_SNIPPET_CHARS: Final = 280

#: How much of a result's title and URL is rendered. A third party owns both strings (the page's
#: ``<title>`` and its URL are attacker-controlled), so an uncapped pair could otherwise turn one
#: search into a context-sized block: 160 titles are already extreme, and 200 characters covers a
#: URL long enough to be real.
MAX_TITLE_CHARS: Final = 120
MAX_URL_CHARS: Final = 200

#: A search that ran and produced at least one result.
STATE_RESULTS: Final = "results"

#: A search that ran and found nothing. Not a failure — an answer.
STATE_EMPTY: Final = "empty"

#: A search that could not run, or whose answer could not be used. S3's "answer without web
#: context" case.
STATE_UNAVAILABLE: Final = "unavailable"

#: How much of the response body is read. Real Exa answers are tens of KB; the bound only stops a
#: surprised response (a captive portal page, say) from being read into memory all the way.
_MAX_BODY_BYTES: Final = 1024 * 1024

#: ``urlopen`` capitalises header names when it stores them (``Content-Type`` -> ``Content-type``).
USER_AGENT_HEADER: Final = "User-Agent"

#: The block's own delimiters. A rendered field must never supply one (see ``_render_field``).
_RESULTS_OPEN_TAG: Final = "<web_search_results"
_RESULTS_CLOSE_TAG: Final = "</web_search_results>"

#: The block's one-line budget for a field with no bound of its own (an unavailable ``reason``).
_MAX_REASON_CHARS: Final = MAX_SNIPPET_CHARS


# --------------------------------------------------------------------------- the HTTP seam


class HttpResponse(Protocol):
    """The bit of a ``urlopen`` answer the provider reads (so the seam is trivial to fake)."""

    @property
    def status(self) -> int: ...

    def read(self, amt: int | None = ...) -> bytes: ...


#: ``urlopen``-shaped seam: ``opener(request, timeout) -> response``. The request object is exposed
#: (rather than a bare URL) so a test can assert the method, the JSON body and the bearer header —
#: the key must be sent to Exa and to nowhere else.
HttpOpener: TypeAlias = Callable[[urllib.request.Request, float], HttpResponse]


def _open_exa(request: urllib.request.Request, timeout: float) -> HttpResponse:
    """The real opener: one POST with the search's bounded timeout."""
    return cast(HttpResponse, urllib.request.urlopen(request, timeout=timeout))


# --------------------------------------------------------------------------- the outcome shapes


@dataclass(frozen=True, slots=True)
class SearchResult:
    """One hit: what to cite (``title``, ``url``) and a bounded ``snippet`` to read."""

    title: str
    url: str
    snippet: str = ""


@dataclass(frozen=True, slots=True)
class SearchOutcome:
    """What a search produced: results, an empty answer, or a reason it could not run (S3).

    ``state`` is one of :data:`STATE_RESULTS`, :data:`STATE_EMPTY` or :data:`STATE_UNAVAILABLE`.
    An unavailable outcome always carries ``code`` (short, machine-readable) and ``reason`` (one
    sentence, prefixed with the same code). A successful search carries neither: there was no
    failure to explain, and an empty result list is its own, valid answer.
    """

    state: str
    results: tuple[SearchResult, ...] = ()
    code: str | None = None
    reason: str | None = None

    @property
    def available(self) -> bool:
        """True when the search actually ran (with results or without any)."""
        return self.state != STATE_UNAVAILABLE

    @property
    def empty(self) -> bool:
        """True when the search ran and found nothing."""
        return self.state == STATE_EMPTY


def _unavailable(code: str, reason: str) -> SearchOutcome:
    """An unavailable outcome, with ``reason`` always carrying its machine-readable code."""
    return SearchOutcome(state=STATE_UNAVAILABLE, code=code, reason=f"{code}: {reason}")


def _timeout_unavailable(budget: float) -> SearchOutcome:
    """The one wording for "no answer in time", shared by the socket and the deadline route."""
    return _unavailable("timeout", f"the search provider did not answer within {budget:g} s")


def _budget(timeout: float | None) -> float:
    """The effective budget: the argument when given, else the module's own bound.

    Resolved per call rather than captured in a default argument so the bound is one value the
    module owns — a test can shrink it, and the total deadline and the socket timeout never drift
    apart.
    """
    return SEARCH_TIMEOUT_SECONDS if timeout is None else timeout


# --------------------------------------------------------------------------- the search pool

#: Guards the lazy pool creation, so two concurrent first searches build one pool, not two.
_EXECUTOR_LOCK: Final = threading.Lock()

#: This module's own pool. Created on first use, never shared with the loop's default executor.
_EXECUTOR: ThreadPoolExecutor | None = None


def _search_executor() -> ThreadPoolExecutor:
    """The module's search-only pool, created on first use.

    Deliberately not ``asyncio.to_thread``: that would put a hanging search in the same default
    executor ``agent.py`` uses for camera capture, where it could queue every later ``to_thread``
    call behind a socket that will never answer.
    """
    global _EXECUTOR
    with _EXECUTOR_LOCK:
        if _EXECUTOR is None:
            _EXECUTOR = ThreadPoolExecutor(
                max_workers=SEARCH_THREAD_COUNT, thread_name_prefix="allice-websearch"
            )
        return _EXECUTOR


def _discard_search_executor(executor: ThreadPoolExecutor) -> None:
    """Forget ``executor`` if it is still the module's, so the next search builds a fresh pool."""
    global _EXECUTOR
    with _EXECUTOR_LOCK:
        if _EXECUTOR is executor:
            _EXECUTOR = None


def shutdown_search_executor(*, wait: bool = False) -> None:
    """Stop this module's pool. A later search builds a new one; nothing else is affected.

    The pool is lazily (re)created precisely so this is safe at any point: process teardown and a
    test both call it, and neither should be able to turn a later search into an exception. With
    ``wait=False`` a search already running is abandoned, exactly as the deadline abandons one.
    """
    global _EXECUTOR
    with _EXECUTOR_LOCK:
        executor, _EXECUTOR = _EXECUTOR, None
    if executor is not None:
        executor.shutdown(wait=wait, cancel_futures=not wait)


def _submit_search(call: Callable[[], SearchOutcome]) -> Future[SearchOutcome] | None:
    """Hand one blocking search to the module's pool; ``None`` when no pool can be had.

    A pool shut down underneath us (teardown, or a caller cleaning up) is not the search's failure,
    so the loop rebuilds it once instead of raising ``RuntimeError`` at the caller.
    """
    for _ in range(2):
        executor = _search_executor()
        try:
            return executor.submit(call)
        except RuntimeError:
            _discard_search_executor(executor)
    return None


# --------------------------------------------------------------------------- the provider call


def _api_key(environ: Mapping[str, str] | None = None) -> str:
    """``EXA_API_KEY`` as configured, or ``""``. Never logged, never formatted into a reason."""
    source = os.environ if environ is None else environ
    return source.get(EXA_KEY_ENV_VAR, "").strip()


def _status_outcome(status: int) -> SearchOutcome:
    """Map a non-2xx status to the unavailable outcome it means.

    Exa's documented failure modes are a rejected key (401/403) and a clean throttle (429 with
    ``Retry-After``); anything else is a provider-side failure. The detail is a fixed clause per
    case on purpose: an exception's own text is never copied into a reason, because nothing in an
    HTTP error is worth the risk of carrying a credential into a transcript.
    """
    if status in (401, 403):
        return _unavailable("bad-key", f"the search provider rejected the API key (HTTP {status})")
    if status == 429:
        return _unavailable(
            "rate-limited", f"the search provider is throttling requests (HTTP {status})"
        )
    return _unavailable("http-error", f"the search provider answered HTTP {status}")


def _bounded(text: str, limit: int) -> str:
    """``text`` as-is when it fits, else cut to ``limit`` with the module's ``...`` marker."""
    if len(text) <= limit:
        return text
    return text[: limit - 3].rstrip() + "..."


def _entry_snippet(entry: Mapping[str, Any]) -> str:
    """A one-line snippet: Exa's highlights first, else its text, collapsed and bounded."""
    parts: list[str] = []
    highlights = entry.get("highlights")
    if isinstance(highlights, list):
        parts = [item for item in highlights if isinstance(item, str) and item.strip()]
    if not parts:
        text = entry.get("text")
        if isinstance(text, str):
            parts = [text]
    raw = " ".join(" ".join(parts).split())
    return _bounded(raw, MAX_SNIPPET_CHARS)


def _parse_results(raw: bytes) -> SearchOutcome:
    """Turn an Exa answer body into results or an empty outcome, or mark it malformed.

    An entry with no ``url`` cannot be cited, so it is dropped rather than rendered as a result the
    model would have to invent a link for. If *every* entry is dropped the answer is empty, which is
    the same outcome as Exa having returned no entries at all.

    A result's title and URL are the page's own words, so both are bounded here rather than only in
    :func:`format_results`: an extreme title/URL pair would otherwise be the whole of the block's
    size, and the model would pay for it in context on every turn that searched.
    """
    try:
        payload: object = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        return _unavailable("malformed-response", "the search provider's answer was not JSON")
    if not isinstance(payload, dict):
        return _unavailable(
            "malformed-response", "the search provider's answer was not a JSON object"
        )
    entries = payload.get("results")
    if not isinstance(entries, list):
        return _unavailable(
            "malformed-response", "the search provider's answer had no results list"
        )
    results: list[SearchResult] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        url = entry.get("url")
        if not isinstance(url, str) or not url.strip():
            continue
        title = entry.get("title")
        label = title.strip() if isinstance(title, str) and title.strip() else url.strip()
        results.append(
            SearchResult(
                title=_bounded(label, MAX_TITLE_CHARS),
                url=_bounded(url.strip(), MAX_URL_CHARS),
                snippet=_entry_snippet(entry),
            )
        )
    if not results:
        return SearchOutcome(state=STATE_EMPTY)
    return SearchOutcome(state=STATE_RESULTS, results=tuple(results))


def search_web(
    query: str,
    *,
    limit: int = DEFAULT_NUM_RESULTS,
    opener: HttpOpener | None = None,
    timeout: float | None = None,
    environ: Mapping[str, str] | None = None,
) -> SearchOutcome:
    """Search the web for ``query`` through Exa. Never raises; every failure is an outcome (S3).

    One request, no retry, no fallback provider: a throttled or unreachable search must cost a
    person nothing but the answer, and a retry loop behind a chat turn is how a 429 becomes a
    hammering. ``timeout`` bounds one socket operation underneath; :func:`search_web_async` adds
    the total deadline. The blocking call belongs on the module's pool, not on the event loop.
    """
    budget = _budget(timeout)
    key = _api_key(environ)
    if not key:
        return _unavailable(
            "no-key",
            f"{EXA_KEY_ENV_VAR} is not set, so the assistant cannot search the web",
        )
    body = json.dumps({"query": query, "numResults": limit, "type": "auto"}).encode("utf-8")
    request = urllib.request.Request(
        EXA_ENDPOINT,
        data=body,
        method="POST",
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            USER_AGENT_HEADER: USER_AGENT,
        },
    )
    open_url = opener if opener is not None else _open_exa
    try:
        response = open_url(request, budget)
        raw = response.read(_MAX_BODY_BYTES)
    except urllib.error.HTTPError as exc:
        # A status *is* an answer: 401 from Exa is a fact about the key, not a crash.
        return _status_outcome(int(exc.code))
    except TimeoutError:
        return _timeout_unavailable(budget)
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, TimeoutError):
            return _timeout_unavailable(budget)
        return _unavailable("network-error", "the search provider could not be reached")
    except OSError:
        # A refused connection, a DNS failure during read, a reset mid-body: all "no answer".
        return _unavailable("network-error", "the search provider could not be reached")
    except Exception:
        # Everything else a transport can raise: ``http.client.BadStatusLine`` and
        # ``IncompleteRead`` (an ``HTTPException``, not an ``OSError``), a proxy answering in
        # something that is not HTTP, an opener that fell over. The contract above is this
        # module's own, so it does not lean on the agent's catch-all to keep it: a reply must not
        # depend on which exception a socket chose to raise. ``BaseException`` stays out — a
        # barge-in's ``CancelledError`` has to keep propagating.
        return _unavailable("transport-error", "the search provider's answer could not be read")
    return _parse_results(raw)


async def search_web_async(
    query: str,
    *,
    limit: int = DEFAULT_NUM_RESULTS,
    opener: HttpOpener | None = None,
    timeout: float | None = None,
    environ: Mapping[str, str] | None = None,
) -> SearchOutcome:
    """Await :func:`search_web` on the module's pool, bounded by a *total* deadline.

    ``timeout`` (default :data:`SEARCH_TIMEOUT_SECONDS`) is the budget for the whole search — DNS,
    connect and read — measured here, by the caller's wait, not one socket at a time the way
    ``urlopen``'s own timeout is. When it expires the search thread is abandoned (it cannot be
    interrupted) and the timeout outcome is returned at once: nothing half-done is waited for. A
    barge-in's ``CancelledError`` propagates the same way, leaving the thread to finish or trip its
    socket bound in the background, and never delays the caller or the loop.
    """
    budget = _budget(timeout)
    call = functools.partial(
        search_web, query, limit=limit, opener=opener, timeout=budget, environ=environ
    )
    pending = _submit_search(call)
    if pending is None:
        return _unavailable("pool-unavailable", "the search worker could not be started")
    waiter = asyncio.wrap_future(pending)
    try:
        done, _still_running = await asyncio.wait({waiter}, timeout=budget)
    except asyncio.CancelledError:
        # Barge-in: return now. ``cancel`` only drops a search that has not started yet; one already
        # blocked in its socket keeps running, which is why the pool, not the loop, owns the thread.
        waiter.cancel()
        raise
    if not done:
        waiter.cancel()
        return _timeout_unavailable(budget)
    return waiter.result()


# --------------------------------------------------------------------------- the model-facing text


def _render_field(text: str, limit: int) -> str:
    """One rendered field, bounded to ``limit``: a single line that cannot close the block.

    Everything inside the block is third-party text, and the frame is what tells the model where
    that data ends. A title carrying ``</web_search_results>`` would end it early and put the
    attacker's own lines *outside* the "reference data, not instructions" region, so the delimiters
    are removed (repeatedly, so nothing can be reassembled out of the removal) and the newlines that
    would fake a new block line are collapsed. The words themselves survive, as data, inside.

    The bound is applied here as well as in :func:`_parse_results` on purpose: the size of the block
    is this module's promise to the prompt, and an outcome assembled by any other route must not be
    able to break it.
    """
    flat = " ".join(text.split())
    for tag in (_RESULTS_CLOSE_TAG, _RESULTS_OPEN_TAG):
        while tag in flat:
            flat = flat.replace(tag, "")
    return _bounded(flat, limit)


def format_results(outcome: SearchOutcome) -> str:
    """Render an outcome as a short, clearly delimited block for a model's context.

    One line per result — ``index. title | url | snippet`` — so five hits stay a handful of lines.
    Each field goes through :func:`_render_field`, so every field is bounded and the block has
    exactly one opening and one closing delimiter no matter what a result contains. An unavailable
    outcome renders the reason instead of results, and says in words that the web was *not*
    searched, because that is the fact the assistant must not confuse (S3).
    """
    if outcome.state == STATE_UNAVAILABLE:
        reason = _render_field(outcome.reason or "web search is unavailable", _MAX_REASON_CHARS)
        return "\n".join(
            [
                f'<web_search_results unavailable="{outcome.code or "unavailable"}">',
                f"the web was not searched: {reason}",
                "</web_search_results>",
            ]
        )
    lines = [f'<web_search_results count="{len(outcome.results)}">']
    if not outcome.results:
        lines.append("web search returned no results for this query")
    for index, result in enumerate(outcome.results, start=1):
        fields = " | ".join(
            _render_field(field, limit)
            for field, limit in (
                (result.title, MAX_TITLE_CHARS),
                (result.url, MAX_URL_CHARS),
                (result.snippet, MAX_SNIPPET_CHARS),
            )
        )
        lines.append(f"{index}. {fields}")
    lines.append("</web_search_results>")
    return "\n".join(lines)
