from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import hashlib
import threading
import time
from urllib.parse import urlencode

from .network import NetworkError, fetch_url


class TrendError(RuntimeError):
    pass


@dataclass(frozen=True)
class ThreadsTrendSample:
    """A transparent summary of Threads keyword-search results."""

    count: int | None
    per_query: dict[str, int]
    error: str = ""

    @property
    def available(self) -> bool:
        return self.count is not None


def _error_detail(response: object) -> str:
    status = int(getattr(response, "status", 0) or 0)
    detail = f"HTTP {status}." if status else "Threads API error."
    try:
        payload = response.json()  # type: ignore[attr-defined]
    except Exception:
        return detail
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict):
            message = str(error.get("message") or "").strip()
            if message:
                return message
    return detail


# Cache only explicit permission denials, never a token or a zero trend count.
# The explicit probe always makes a live request and clears the pause on success.
_KEYWORD_DENIAL_SECONDS = 900.0
_keyword_lock = threading.Lock()
_keyword_denials: dict[str, tuple[float, str]] = {}


def is_keyword_permission_denial(detail: str) -> bool:
    text = str(detail or "").casefold()
    return any(marker in text for marker in (
        "application does not have permission", "missing threads_keyword_search",
        "permission denied", "insufficient permission", "requires threads_keyword_search",
        "does not have the permission", "not authorized to access keyword_search",
        "advanced access required",
    ))


def _keyword_key(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _record_keyword_denial(token: str, detail: str) -> None:
    with _keyword_lock:
        now = time.monotonic()
        for key, (until, _) in list(_keyword_denials.items()):
            if until <= now:
                _keyword_denials.pop(key, None)
        _keyword_denials[_keyword_key(token)] = (now + _KEYWORD_DENIAL_SECONDS, detail[:500])
        if len(_keyword_denials) > 16:
            _keyword_denials.pop(next(iter(_keyword_denials)))


def _cached_keyword_denial(token: str) -> str:
    with _keyword_lock:
        until, detail = _keyword_denials.get(_keyword_key(token), (0.0, ""))
        return detail if until > time.monotonic() else ""


def check_threads_keyword_access(token: str, query: str = "Україна") -> tuple[bool, str]:
    """Check whether a Threads token can call keyword_search without exposing it."""
    token = token.strip()
    if not token:
        return False, "Токен порожній."
    url = "https://graph.threads.net/keyword_search?" + urlencode(
        {
            "q": query[:100],
            "search_type": "RECENT",
            "search_mode": "KEYWORD",
            "fields": "id",
            "limit": "1",
        }
    )
    try:
        response = fetch_url(
            url,
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            max_bytes=512 * 1024,
            allowed_content_types={"application/json", "text/javascript"},
            timeout=12,
            max_redirects=0,
            allow_http_errors=True,
        )
    except NetworkError as exc:
        return False, str(exc)
    if response.status >= 400:
        detail = _error_detail(response).replace(token, "[redacted]")
        if is_keyword_permission_denial(detail):
            _record_keyword_denial(token, detail)
        return False, detail
    try:
        payload = response.json()
    except Exception:
        return False, "Threads повернув неочікувану відповідь."
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
        return False, "Threads не повернув список результатів."
    with _keyword_lock:
        _keyword_denials.pop(_keyword_key(token), None)
    return True, "Дозвіл threads_keyword_search працює."


def threads_keyword_sample(
    token: str,
    queries: list[str] | tuple[str, ...],
    *,
    since: datetime | None = None,
    until: datetime | None = None,
) -> ThreadsTrendSample:
    """Search several human-readable queries and return deduplicated post counts.

    A single long headline-like query often returns zero even when the subject is
    active. The caller therefore supplies a compact specific query plus fallback
    entity/action queries. Results are shown per query so zero is distinguishable
    from an unavailable permission or API error.
    """
    token = token.strip()
    unique_queries: list[str] = []
    for raw in queries:
        query = " ".join(str(raw).split()).strip()
        if query and query.casefold() not in {item.casefold() for item in unique_queries}:
            unique_queries.append(query[:100])
        if len(unique_queries) >= 4:
            break
    if not token or not unique_queries:
        return ThreadsTrendSample(None, {}, "Немає токена або пошукових запитів.")

    denied = _cached_keyword_denial(token)
    if denied:
        return ThreadsTrendSample(None, {}, "Meta обмежує пошук трендів (тимчасова пауза): " + denied)

    all_ids: set[str] = set()
    per_query: dict[str, int] = {}
    successful_requests = 0
    errors: list[str] = []

    for query in unique_queries:
        query_ids: set[str] = set()
        query_succeeded = False
        for search_type in ("RECENT", "TOP"):
            params: dict[str, str] = {
                "q": query,
                "search_type": search_type,
                "search_mode": "KEYWORD",
                "fields": "id,text,timestamp,permalink",
                "limit": "50",
            }
            if since is not None:
                params["since"] = since.isoformat(timespec="seconds")
            if until is not None:
                params["until"] = until.isoformat(timespec="seconds")
            url = "https://graph.threads.net/keyword_search?" + urlencode(params)
            try:
                response = fetch_url(
                    url,
                    headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                    max_bytes=4 * 1024 * 1024,
                    allowed_content_types={"application/json", "text/javascript"},
                    timeout=15,
                    max_redirects=0,
                    allow_http_errors=True,
                )
            except NetworkError as exc:
                errors.append(f"{query}: {exc}")
                continue
            if response.status >= 400:
                detail = _error_detail(response).replace(token, "[redacted]")
                if is_keyword_permission_denial(detail):
                    _record_keyword_denial(token, detail)
                    return ThreadsTrendSample(None, {}, "Meta обмежує пошук трендів: " + detail)
                errors.append(f"{query}: {detail}")
                continue
            try:
                payload = response.json()
            except Exception:
                errors.append(f"{query}: неочікувана відповідь Threads")
                continue
            data = payload.get("data") if isinstance(payload, dict) else None
            if not isinstance(data, list):
                errors.append(f"{query}: Threads не повернув список")
                continue
            successful_requests += 1
            query_succeeded = True
            for item in data:
                if not isinstance(item, dict):
                    continue
                identifier = str(item.get("id") or "").strip()
                if identifier:
                    query_ids.add(identifier)
                    all_ids.add(identifier)
        if query_succeeded:
            per_query[query] = len(query_ids)

    if successful_requests == 0:
        detail = errors[0] if errors else "Threads keyword search недоступний."
        return ThreadsTrendSample(None, {}, detail)
    return ThreadsTrendSample(len(all_ids), per_query, "; ".join(errors[:2]))


def threads_keyword_count(token: str, query: str) -> int | None:
    """Backward-compatible single-query count."""
    return threads_keyword_sample(token, [query]).count
