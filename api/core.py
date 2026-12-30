import base64
import copy
import datetime
import email.utils
import hashlib
import html as htmllib
import ipaddress
import json
import os
import re
import threading
import time
import unicodedata
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple
from urllib import error as urllib_error
from urllib import request as urllib_request
from urllib.parse import (
    parse_qs,
    parse_qsl,
    quote_plus,
    unquote,
    urlencode,
    urljoin,
    urlparse,
    urlunparse,
)

import requests
from requests.adapters import HTTPAdapter
from bs4 import BeautifulSoup
from readability import Document


def _get_env_var_insensitive(key: str) -> Optional[str]:
    for k, v in os.environ.items():
        if k.lower() == key.lower() and isinstance(v, str) and v.strip():
            return v
    return None


GEMINI_API_KEY = _get_env_var_insensitive("GEMINI_API_KEY") or _get_env_var_insensitive(
    "GOOGLE_API_KEY"
)
GEMINI_URL_BASE = "https://generativelanguage.googleapis.com/v1beta/models"
GEMINI_DECISIONS_URL = "https://generativelanguage.googleapis.com/v1beta/decisions"
GEMINI_PRIMARY_MODEL = "gemini-3.8-flash"
GEMINI_DECISION_MODEL = "gemini-decision-2"
GEMINI_FALLBACK_MODELS = ["gemini-3.5-flash-lite"]

# Exa AI search (free-tier recurring $10/mo, no card)
EXA_API_KEY = _get_env_var_insensitive("EXA_API_KEY")
EXA_SEARCH_URL = "https://api.exa.ai/search"

# Groq API configuration — primary provider (OpenAI-compatible, higher free-tier RPM)
GROQ_API_KEY = _get_env_var_insensitive("GROQ_API_KEY")
GROQ_URL_BASE = "https://api.groq.com/openai/v1/chat/completions"
GROQ_TEXT_MODEL = "openai/gpt-oss-120b"
GROQ_VISION_MODEL = "qwen/qwen3.8-27b"
# Groq's recommended replacement for Llama 3.1 8B Instant.
GROQ_FALLBACK_TEXT_MODEL = "openai/gpt-oss-20b"

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Accept-Encoding": "gzip, deflate",
    "DNT": "1",
    "Connection": "keep-alive",
    "Upgrade-Insecure-Requests": "1",
}

BROWSER_HEADERS = {
    **DEFAULT_HEADERS,
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
    "Sec-Fetch-User": "?1",
    "Cache-Control": "max-age=0",
}

BOILERPLATE_MARKERS = [
    "enable javascript",
    "javascript is not available",
    "please enable cookies",
    "sign in",
    "you’re being redirected",
    "you are being redirected",
    "access denied",
    "verify you are a human",
    "target url returned error",
    "markdown content:",
    "you've been blocked by network security",
    "you have been blocked by network security",
    "http error 403",
    "403: forbidden",
    "403 forbidden",
]

MAX_TEXT_CHARS = 12000
MAX_EXTRACTION_HTML_CHARS = 2_000_000
MAX_EXTRACTION_CANDIDATES = 12
MAX_BOILERPLATE_HEADINGS_CHECKED = 100
MAX_FLAT_BOILERPLATE_CHARS = 1200
MAX_TEXT_INPUT_CHARS = 20000
MAX_EXTENSION_TEXT_CHARS = 9000
MAX_CLAIMS = 6
MAX_IMAGE_CLAIMS = 4
MAX_IMAGES_TO_ANALYZE = 2
MAX_CONCURRENT_IMAGE_REQUESTS = 1
MAX_IMAGE_DOWNLOAD_BYTES = 8 * 1024 * 1024
MAX_WEB_EVIDENCE_SOURCES = 10
MAX_WEB_EVIDENCE_CLAIMS = 6
MAX_WEB_EVIDENCE_FETCHES = 8
MAX_SEARCH_QUERY_VARIANTS = 10
WEB_SEARCH_TIMEOUT_SECONDS = 8
WEB_EVIDENCE_FETCH_TIMEOUT_SECONDS = 6
GEMINI_RETRY_ATTEMPTS = 1
GEMINI_INITIAL_RETRY_DELAY_SECONDS = 1.0
GEMINI_BACKOFF_MULTIPLIER = 2.0
MAX_GEMINI_RETRY_DELAY_SECONDS = 4.0
GEMINI_TRANSIENT_STATUS_CODES = {429, 500, 502, 503, 504}
GEMINI_INTER_REQUEST_DELAY = 0.5  # seconds between API calls
GROQ_INTER_REQUEST_DELAY = 0.3  # Groq has higher RPM limits than Gemini
GROQ_MAX_IMAGE_SIZE_BYTES = 4 * 1024 * 1024  # Groq limits base64 images to 4MB
UPSTREAM_TIMEOUT_SECONDS = 25
SEARCH_CACHE_TTL_SECONDS = 10 * 60
FAST_NEWS_CACHE_TTL_SECONDS = 2 * 60
RESULT_CACHE_TTL_SECONDS = 10 * 60
EVIDENCE_PAGE_CACHE_TTL_SECONDS = 30 * 60
SEARCH_CACHE_MAX_ITEMS = 256
RESULT_CACHE_MAX_ITEMS = 128
EVIDENCE_PAGE_CACHE_MAX_ITEMS = 256
EXA_TIMEOUT_SECONDS = 4.0
EXA_NEWS_UPGRADE_TIMEOUT_SECONDS = 4.5
RSS_GOOGLE_TIMEOUT_SECONDS = 2.5
RSS_BING_TIMEOUT_SECONDS = 2.0
DECISION_TIMEOUT_SECONDS = 10.0
GROQ_FAST_TIMEOUT_SECONDS = 10.0
EXA_EXHAUSTED_COOLDOWN_SECONDS = 10 * 60

_CACHE_LOCK = threading.RLock()
_SEARCH_CACHE: Dict[Tuple[str, int], Tuple[float, List[Dict[str, str]]]] = {}
_EVIDENCE_PAGE_CACHE: Dict[str, Tuple[float, Dict[str, str]]] = {}
_RESULT_CACHE: Dict[Tuple[Any, ...], Tuple[float, int, Dict[str, Any]]] = {}
_THREAD_LOCAL = threading.local()
_EXA_EXHAUSTED_UNTIL = 0.0


def _get_http_session() -> requests.Session:
    session = getattr(_THREAD_LOCAL, "http_session", None)
    if session is None:
        session = requests.Session()
        adapter = HTTPAdapter(pool_connections=16, pool_maxsize=16)
        session.mount("https://", adapter)
        session.mount("http://", adapter)
        _THREAD_LOCAL.http_session = session
    return session


@dataclass
class GeminiResponse:
    status_code: int
    body: str
    headers: Dict[str, str] = field(default_factory=dict)

    def json(self) -> Dict[str, Any]:
        return json.loads(self.body or "{}")


def _prune_cache(
    cache: Dict[Any, Tuple[float, Any]], ttl_seconds: int, max_items: int, now: float
) -> None:
    expired_keys = [
        key for key, (timestamp, _) in cache.items() if now - timestamp > ttl_seconds
    ]
    for key in expired_keys:
        cache.pop(key, None)

    overflow = len(cache) - max_items
    if overflow <= 0:
        return
    oldest_keys = sorted(cache, key=lambda key: cache[key][0])[:overflow]
    for key in oldest_keys:
        cache.pop(key, None)


def _prune_caches(now: Optional[float] = None) -> None:
    now = time.time() if now is None else now
    _prune_cache(
        _SEARCH_CACHE,
        SEARCH_CACHE_TTL_SECONDS,
        SEARCH_CACHE_MAX_ITEMS,
        now,
    )
    _prune_cache(
        _EVIDENCE_PAGE_CACHE,
        EVIDENCE_PAGE_CACHE_TTL_SECONDS,
        EVIDENCE_PAGE_CACHE_MAX_ITEMS,
        now,
    )
    expired_results = [
        key
        for key, (timestamp, ttl, _) in _RESULT_CACHE.items()
        if now - timestamp > ttl
    ]
    for key in expired_results:
        _RESULT_CACHE.pop(key, None)
    overflow = len(_RESULT_CACHE) - RESULT_CACHE_MAX_ITEMS
    if overflow > 0:
        oldest_results = sorted(_RESULT_CACHE, key=lambda key: _RESULT_CACHE[key][0])[:overflow]
        for key in oldest_results:
            _RESULT_CACHE.pop(key, None)


def _get_cached_result(cache_key: Tuple[Any, ...]) -> Optional[Dict[str, Any]]:
    now = time.time()
    with _CACHE_LOCK:
        entry = _RESULT_CACHE.get(cache_key)
        if not entry:
            return None
        timestamp, ttl, payload = entry
        if now - timestamp > ttl:
            _RESULT_CACHE.pop(cache_key, None)
            return None
        copied = copy.deepcopy(payload)
        copied["cache_hit"] = True
        return copied


def _store_cached_result(
    cache_key: Tuple[Any, ...], payload: Dict[str, Any], ttl_seconds: int
) -> None:
    now = time.time()
    with _CACHE_LOCK:
        _RESULT_CACHE[cache_key] = (now, ttl_seconds, copy.deepcopy(payload))
        _prune_caches(now)


def _result_cache_ttl(results: List[Dict[str, Any]]) -> int:
    is_time_sensitive = any(
        isinstance(item, dict) and bool((item.get("result") or {}).get("is_time_sensitive"))
        for item in results
    )
    return FAST_NEWS_CACHE_TTL_SECONDS if is_time_sensitive else RESULT_CACHE_TTL_SECONDS


def _try_parse_json_block(s: Optional[str]) -> Optional[Any]:
    if s is None:
        return None
    s = s.strip()
    if s.startswith("```"):
        s = re.sub(r"^```(?:json)?\s*", "", s, flags=re.I)
        s = re.sub(r"\s*```$", "", s)
    if s.lower().startswith("json "):
        s = s[5:].strip()
    try:
        return json.loads(s)
    except Exception:
        pass
    start = s.find("{")
    end = s.rfind("}")
    if start != -1 and end != -1 and end > start:
        try:
            return json.loads(s[start : end + 1])
        except Exception:
            pass
    start = s.find("[")
    end = s.rfind("]")
    if start != -1 and end != -1 and end > start:
        try:
            return json.loads(s[start : end + 1])
        except Exception:
            pass
    return None


def _extract_error_message(response: Optional[GeminiResponse]) -> str:
    if response is None:
        return "no response from upstream model"
    parsed = _try_parse_json_block(response.body)
    if isinstance(parsed, list) and parsed and isinstance(parsed[0], dict):
        parsed = parsed[0]
    if isinstance(parsed, dict):
        error = parsed.get("error")
        if isinstance(error, dict):
            message = error.get("message")
            if isinstance(message, str) and message.strip():
                return _friendly_upstream_error(message.strip())
        if isinstance(error, str) and error.strip():
            return _friendly_upstream_error(error.strip())
    if response.body:
        return _friendly_upstream_error(response.body[:200])
    return f"upstream status {response.status_code}"


def _should_retry_groq_vision_response(
    response: GeminiResponse, model: str
) -> bool:
    """Retry Groq's intermittent Qwen vision content-parser failure."""
    return (
        model == GROQ_VISION_MODEL
        and response.status_code == 400
        and "messages[0].content must be a string" in response.body.lower()
    )


def _is_groq_json_validation_error(response: GeminiResponse) -> bool:
    """Detect Groq strict JSON-mode validation failures (HTTP 400 json_validate_failed)."""
    lowered = (response.body or "").lower()
    return response.status_code == 400 and (
        "failed to generate json" in lowered or "json_validate_failed" in lowered
    )


def _friendly_upstream_error(message: str) -> str:
    value = _clean_text(message)
    lowered = value.lower()
    if "quota exceeded" in lowered or "rate-limit" in lowered or "rate limit" in lowered:
        retry_match = re.search(r"retry in\s+([\d.]+)\s*s", value, flags=re.I)
        retry_text = ""
        if retry_match:
            retry_text = f" Please retry in about {round(float(retry_match.group(1)))} seconds."
        return (
            "The AI vision/text provider is temporarily rate-limited."
            f"{retry_text}"
        )
    return value


def _coerce_confidence(value: Any, default: int = 75) -> int:
    if isinstance(value, str):
        value = re.sub(r"[^\d]", "", value)
        value = int(value) if value else default
    else:
        try:
            value = int(value)
        except Exception:
            value = default
    return max(0, min(100, value))


def _is_google_grounding_redirect(url: str) -> bool:
    try:
        parsed = urlparse(url)
    except Exception:
        return False
    host = parsed.netloc.lower()
    return host.endswith("vertexaisearch.cloud.google.com") or host.endswith(
        "googleusercontent.com"
    )


def _source_url_from_title(title: Any) -> Optional[str]:
    if not isinstance(title, str):
        return None
    title = title.strip()
    if not title:
        return None
    match = re.search(r"([a-z0-9-]+(?:\.[a-z0-9-]+)+)", title, flags=re.I)
    if not match:
        return None
    host = match.group(1).lower()
    if host.endswith(".") or "." not in host:
        return None
    return f"https://{host}"


def _normalize_source_url(url: str) -> str:
    url = (url or "").strip().strip(".,;)]}\"'")
    if not re.match(r"^https?://", url, flags=re.I):
        return ""
    try:
        parsed = urlparse(url)
    except Exception:
        return ""
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return ""
    query_pairs = [
        (key, value)
        for key, value in parse_qsl(parsed.query, keep_blank_values=True)
        if not key.lower().startswith("utm_")
        and key.lower() not in {"fbclid", "gclid", "igshid", "mc_cid", "mc_eid"}
    ]
    return urlunparse(
        parsed._replace(query=urlencode(query_pairs, doseq=True), fragment="")
    )


def _source_key(url: str) -> str:
    parsed = urlparse(url)
    path = parsed.path.rstrip("/")
    return f"{parsed.netloc.lower()}{path.lower()}"


def _dedupe_sources(urls: List[str], limit: int = 5) -> List[str]:
    seen = set()
    cleaned: List[str] = []
    for url in urls:
        normalized = _normalize_source_url(url)
        if not normalized or _is_google_grounding_redirect(normalized):
            continue
        key = _source_key(normalized)
        if key in seen:
            continue
        seen.add(key)
        cleaned.append(normalized)
        if len(cleaned) >= limit:
            break
    return cleaned


def _source_host(url: str) -> str:
    try:
        return (urlparse(url).hostname or "").lower().removeprefix("www.")
    except Exception:
        return ""


def _status_from_verdict(verdict: Any) -> Tuple[str, str]:
    value = str(verdict or "").strip().lower()
    if "error" in value:
        return "error", "Could not verify"
    if "unverifiable" in value:
        return "unverifiable", "Unverifiable"
    if "insufficient" in value or "unknown" in value:
        return "needs_more_evidence", "Needs more evidence"
    if "partial" in value or "misleading" in value or (
        "true" in value and "false" in value
    ):
        return "partly_true", "Partly true"
    if "false" in value:
        return "misleading", "Misleading"
    if "true" in value:
        return "verified", "Verified"
    return "needs_more_evidence", "Needs more evidence"


def _public_evidence_item(source: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    url = _normalize_source_url(str(source.get("url") or ""))
    if not url:
        return None
    publisher_host = _clean_text(str(source.get("publisher_host") or ""))
    host = publisher_host or _source_host(url)
    title = _clean_text(str(source.get("title") or host or "Source"))
    snippet = _truncate(_clean_text(str(source.get("snippet") or "")), 420)
    tier = _clean_text(str(source.get("source_tier") or "unknown"))
    notes = _clean_text(str(source.get("source_notes") or ""))
    published_at = _clean_text(str(source.get("published_at") or "")) or _extract_date_hint(
        " ".join(
            str(source.get(key) or "")
            for key in ("url", "title", "snippet")
        )
    )
    fetched_at = _clean_text(str(source.get("fetched_at") or ""))
    try:
        authority_score = int(source.get("source_authority_score", 0))
    except Exception:
        authority_score = 0
    item = {
        "url": url,
        "host": host,
        "title": title,
        "snippet": snippet,
        "tier": tier,
        "authority_score": authority_score,
        "notes": notes,
    }
    if published_at:
        item["published_at"] = published_at
    if fetched_at:
        item["fetched_at"] = fetched_at
    provider = _clean_text(str(source.get("search_provider") or ""))
    if provider:
        item["search_provider"] = provider
    if source.get("publisher_name"):
        item["publisher_name"] = _clean_text(str(source["publisher_name"]))
    return item


def _evidence_profile(
    evidence: List[Dict[str, Any]], claim_domain: str
) -> Dict[str, Any]:
    sources = [item for item in evidence if isinstance(item, dict) and item.get("url")]
    hosts = _dedupe(
        [
            _clean_text(str(item.get("host") or ""))
            or _source_host(str(item.get("url") or ""))
            for item in sources
        ]
    )
    strong_tiers = {"primary", "high", "reputable", "primary_if_verified"}

    def authority_score(item: Dict[str, Any]) -> int:
        try:
            return int(item.get("authority_score") or 0)
        except Exception:
            return 0

    strong_sources = [
        item
        for item in sources
        if str(item.get("tier") or "").lower() in strong_tiers
        or authority_score(item) >= 60
    ]
    published_dates = sorted(
        {
            str(item.get("published_at"))
            for item in sources
            if str(item.get("published_at") or "").strip()
        },
        reverse=True,
    )
    return {
        "checked_at": datetime.datetime.now(datetime.timezone.utc)
        .replace(microsecond=0)
        .isoformat(),
        "claim_domain": claim_domain,
        "source_policy": _source_policy_for_domain(claim_domain),
        "source_count": len(sources),
        "strong_source_count": len(strong_sources),
        "distinct_hosts": len(hosts),
        "latest_published_at": published_dates[0] if published_dates else "",
        "quality": _evidence_quality_label(len(sources), len(strong_sources), len(hosts)),
    }


def _evidence_quality_label(
    source_count: int, strong_source_count: int, distinct_hosts: int
) -> str:
    if strong_source_count >= 2 and distinct_hosts >= 2:
        return "strong"
    if strong_source_count >= 1 or (source_count >= 3 and distinct_hosts >= 2):
        return "moderate"
    if source_count:
        return "limited"
    return "missing"


def _evidence_items_from_sources(
    urls: List[str], claim_domain: str = "general"
) -> List[Dict[str, Any]]:
    items = []
    for url in _clean_sources(urls, []):
        score, tier, notes = _source_authority_score(url, claim_domain)
        item = _public_evidence_item(
            {
                "url": url,
                "title": _source_host(url) or "Source",
                "snippet": "",
                "source_tier": tier,
                "source_authority_score": str(score),
                "source_notes": notes,
            }
        )
        if item:
            items.append(item)
    return items[:MAX_WEB_EVIDENCE_SOURCES]


def _enrich_fact_check_results(
    results: List[Dict[str, Any]],
    evidence_by_claim: Optional[Dict[str, List[Dict[str, Any]]]] = None,
) -> List[Dict[str, Any]]:
    evidence_by_claim = evidence_by_claim or {}
    enriched: List[Dict[str, Any]] = []
    for item in results:
        if not isinstance(item, dict):
            enriched.append(item)
            continue
        result = item.get("result")
        if not isinstance(result, dict):
            enriched.append(item)
            continue

        claim = _clean_text(str(item.get("claim") or ""))
        status, status_label = _status_from_verdict(result.get("verdict"))
        result["status"] = status
        result["status_label"] = status_label
        result["confidence"] = _coerce_confidence(result.get("confidence", 75))
        result["sources"] = _clean_sources(result.get("sources", []))

        claim_domain = _classify_claim_domain(claim)
        evidence = evidence_by_claim.get(_clean_search_query(claim), [])
        public_evidence = [
            public_item
            for source in evidence
            for public_item in [_public_evidence_item(source)]
            if public_item
        ]
        if not public_evidence and isinstance(result.get("evidence"), list):
            # Preserve previously gathered public evidence (RSS publisher host,
            # snippets, freshness metadata) when no replacement map entry exists.
            public_evidence = [
                existing_item
                for existing_item in result["evidence"]
                if isinstance(existing_item, dict)
                and _normalize_source_url(str(existing_item.get("url") or ""))
            ]
        if not public_evidence:
            public_evidence = _evidence_items_from_sources(
                result.get("sources", []), claim_domain
            )
        result["claim_domain"] = claim_domain
        result["evidence"] = public_evidence[:MAX_WEB_EVIDENCE_SOURCES]
        profile = _evidence_profile(result["evidence"], claim_domain)
        # Align the static domain-authority badge with Decision 2 relevance scoring
        # so unrelated reputable domains never show "strong evidence".
        d2_score_raw = result.get("evidence_quality_score")
        if isinstance(d2_score_raw, (int, float)):
            d2_score = float(d2_score_raw)
            if profile["source_count"] == 0:
                profile["quality"] = "missing"
            elif result.get("policy_note") or d2_score < 0.85:
                profile["quality"] = "limited"
            elif d2_score < 1.35 and profile["quality"] == "strong":
                profile["quality"] = "moderate"
        result["evidence_profile"] = profile
        item["check_status"] = "checked"
        enriched.append(item)
    return enriched


def _build_claim_breakdown(
    input_type: str, results: List[Dict[str, Any]], analysis_error: str = ""
) -> Dict[str, Any]:
    checked = []
    for item in results:
        result = item.get("result") if isinstance(item, dict) else None
        if not isinstance(result, dict):
            continue
        checked.append(
            {
                "claim": item.get("claim", ""),
                "status": result.get("status", "needs_more_evidence"),
                "status_label": result.get("status_label", "Needs more evidence"),
                "verdict": result.get("verdict", "UNKNOWN"),
                "confidence": _coerce_confidence(result.get("confidence", 0), 0),
                "source_count": len(_clean_sources(result.get("sources", []))),
            }
        )

    ignored = []
    if not checked and not analysis_error:
        ignored.append(
            {
                "reason": "No concrete factual claims were detected in the submitted content.",
                "count": 1,
            }
        )

    return {
        "input_type": input_type,
        "total_checked": len(checked),
        "checked_claims": checked,
        "ignored_claims": ignored,
    }


def _is_social_source_url(url: str) -> bool:
    host = _source_host(url)
    return host in {
        "x.com",
        "twitter.com",
        "mobile.twitter.com",
        "facebook.com",
        "instagram.com",
        "threads.net",
        "tiktok.com",
        "reddit.com",
        "youtube.com",
        "youtu.be",
    } or host.endswith(".reddit.com")


def _is_low_quality_source_url(url: str) -> bool:
    host = _source_host(url)
    if not host:
        return True
    return (
        host.endswith("pinterest.com")
        or host.endswith("quora.com")
        or host.endswith("medium.com")
        or host in {"www.google.com", "google.com"}
    )


def _classify_claim_domain(claim: str) -> str:
    text = _clean_text(claim).lower()
    if re.search(
        r"\b(vaccine|virus|covid|disease|doctor|hospital|medicine|medical|health|"
        r"cancer|diabetes|infection|symptom|treatment|drug|fda|who|cdc|nhs)\b",
        text,
    ):
        return "medical"
    if re.search(
        r"\b(stock|shares|revenue|profit|loss|earnings|market cap|ipo|sec|"
        r"bank|rbi|inflation|gdp|interest rate|crypto|bitcoin|investment)\b",
        text,
    ):
        return "finance"
    if re.search(
        r"\b(court|supreme court|law|legal|lawsuit|arrested|convicted|"
        r"sentenced|police|fir|bail|judge|regulation|ban|act)\b",
        text,
    ):
        return "legal"
    if re.search(
        r"\b(election|minister|government|parliament|policy|bill|president|"
        r"prime minister|modi|biden|trump|pib|ministry|rbi|ec|eci|"
        r"scheme|yojana|beneficiary|beneficiaries|application|apply|form|"
        r"portal|bhandar|bangla|bengal|west bengal|chief minister)\b",
        text,
    ):
        return "government_policy"
    if re.search(
        r"\b(study|research|paper|scientists|climate|temperature|earthquake|"
        r"space|nasa|isro|moon|mars|satellite)\b",
        text,
    ):
        return "science"
    if re.search(
        r"\b(announced|launch|launched|partnering|partnership|company|startup|"
        r"model|ai|openai|google|deepmind|microsoft|apple|nvidia|product|"
        r"watermarked|synthid)\b",
        text,
    ):
        return "company_technology"
    if re.search(
        r"\b(match|score|goal|runs|wicket|ipl|cricket|football|nba|nfl|"
        r"tournament|world cup|olympics|athletics|championship|championships|"
        r"medal|medals|gold medal|silver medal|bronze medal|relay|sprint|"
        r"marathon|javelin|discus|shot put|hurdles|podium|semifinal|final|"
        r"athlete|athletes|stadium|league|trophy|batsman|bowler|pitcher)\b",
        text,
    ):
        return "sports"
    return "general_news"


def _source_authority_score(url: str, claim_domain: str) -> Tuple[int, str, str]:
    host = _source_host(url)
    if not host:
        return -100, "weak", "Missing or invalid source host."

    official_exact = {
        "medical": {
            "who.int",
            "cdc.gov",
            "fda.gov",
            "nih.gov",
            "nhs.uk",
            "mayoclinic.org",
        },
        "finance": {
            "sec.gov",
            "rbi.org.in",
            "sebi.gov.in",
            "worldbank.org",
            "imf.org",
            "investor.gov",
        },
        "legal": {
            "supremecourt.gov",
            "sci.gov.in",
            "indiacode.nic.in",
            "justice.gov",
            "law.cornell.edu",
        },
        "government_policy": {
            "pib.gov.in",
            "india.gov.in",
            "eci.gov.in",
            "rbi.org.in",
            "parliamentofindia.nic.in",
            "whitehouse.gov",
        },
        "science": {
            "nasa.gov",
            "esa.int",
            "isro.gov.in",
            "nature.com",
            "science.org",
            "arxiv.org",
            "pubmed.ncbi.nlm.nih.gov",
        },
        "sports": {
            "espn.com",
            "espncricinfo.com",
            "icc-cricket.com",
            "fifa.com",
            "nba.com",
            "nfl.com",
            "olympics.com",
            "worldathletics.org",
            "bcci.tv",
        },
        "general_news": {
            "imd.gov.in",
            "newsonair.gov.in",
        },
    }
    official_contains = {
        "company_technology": {
            "openai.com",
            "deepmind.google",
            "googleblog.com",
            "blog.google",
            "cloud.google.com",
            "aistudio.google.com",
            "microsoft.com",
            "apple.com",
            "nvidia.com",
            "anthropic.com",
            "meta.com",
        }
    }
    reputable_news = {
        "reuters.com",
        "apnews.com",
        "bbc.com",
        "bbc.co.uk",
        "theguardian.com",
        "nytimes.com",
        "washingtonpost.com",
        "wsj.com",
        "cnn.com",
        "aljazeera.com",
        "npr.org",
        "cnbc.com",
        "cbsnews.com",
        "nbcnews.com",
        "politico.com",
        "thehindu.com",
        "indianexpress.com",
        "hindustantimes.com",
        "indiatoday.in",
        "timesofindia.indiatimes.com",
        "economictimes.indiatimes.com",
        "livemint.com",
        "business-standard.com",
        "newindianexpress.com",
        "deccanherald.com",
        "theweek.in",
        "telegraphindia.com",
        "tribuneindia.com",
        "dtnext.in",
        "ptinews.com",
        "aninews.in",
        "ndtv.com",
        "news18.com",
        "firstpost.com",
        "abplive.com",
        "mid-day.com",
        "moneycontrol.com",
        "financialexpress.com",
        "businesstoday.in",
        "cnbctv18.com",
        "timesnownews.com",
        "indiatvnews.com",
        "scroll.in",
        "thewire.in",
        "aajtak.in",
        "bangla.aajtak.in",
        # Major Indian regional & language outlets
        "anandabazar.com",
        "eisamay.com",
        "zee24ghanta.com",
        "sangbadpratidin.in",
        "bartamanpatrika.com",
        "amarujala.com",
        "jagran.com",
        "bhaskar.com",
        "manoramaonline.com",
        "mathrubhumi.com",
        "dinamalar.com",
        "eenadu.net",
        "sakshi.com",
        "oneindia.com",
        "techcrunch.com",
        "theverge.com",
        "bloomberg.com",
        "ft.com",
        "britannica.com",
        "nature.com",
        "sciencedaily.com",
        "phys.org",
        # Major sports authorities — reputable regardless of claim domain
        "olympics.com",
        "bcci.tv",
        "espncricinfo.com",
        "espn.com",
        "worldathletics.org",
    }

    if _is_low_quality_source_url(url):
        return -60, "weak", "Low-authority or user-generated source for fact-checking."
    if host.endswith((".gov", ".gov.in", ".nic.in")):
        return 90, "primary", "Official government or regulator source."
    if host.endswith(".edu"):
        return 72, "high", "Academic or educational institution source."
    if host in official_exact.get(claim_domain, set()):
        return 92, "primary", f"Top-priority source for {claim_domain} claims."
    if any(token in host for token in official_contains.get(claim_domain, set())):
        return 88, "primary", f"Official organization source for {claim_domain} claims."
    if host in reputable_news or any(host.endswith(f".{news}") for news in reputable_news):
        return 64, "reputable", "Reputable reporting source."
    if _is_social_source_url(url):
        if claim_domain == "company_technology":
            return 58, "primary_if_verified", "Can be primary evidence for current official announcements if the account is verified or official."
        return 30, "context", "Social source; useful for the original claim but weak without corroboration."
    if host.endswith(".org"):
        return 45, "moderate", "Organization source; credibility depends on relevance and expertise."
    return 20, "unknown", "No domain-specific authority signal."


def _source_policy_for_domain(claim_domain: str) -> str:
    policies = {
        "medical": "Medical claims require official health agencies, peer-reviewed research, or major medical institutions; social posts and blogs are weak unless they quote primary evidence.",
        "finance": "Finance claims require regulator filings, official company disclosures, central banks, market data, or reputable financial reporting.",
        "legal": "Legal claims require court records, statutes, regulator/police statements, or reputable reporting that cites those records.",
        "government_policy": "Government and policy claims require official government/ministry/regulator/election/court sources first, then reputable news.",
        "company_technology": "Company and technology announcement claims prefer official company blogs, press releases, regulator filings, or verified official social posts, then reputable tech/business reporting.",
        "science": "Science claims prefer papers, official research bodies, universities, NASA/ISRO-like agencies, or reputable science reporting that links to research.",
        "sports": "Sports claims prefer official league/team/tournament scoreboards and established sports outlets.",
        "general_news": "General news claims prefer primary documents, named official statements, and reputable reporting over blogs or social reposts.",
    }
    return policies.get(claim_domain, policies["general_news"])


def _extract_claim_terms(text: str) -> List[str]:
    cleaned = _clean_search_query(text, max_chars=240).lower()
    words = re.findall(r"[a-z][a-z0-9&.-]{2,}", cleaned)
    stopwords = {
        "the",
        "and",
        "for",
        "with",
        "that",
        "this",
        "from",
        "over",
        "under",
        "already",
        "have",
        "has",
        "had",
        "been",
        "will",
        "would",
        "could",
        "should",
        "their",
        "about",
        "into",
        "than",
        "then",
        "they",
        "them",
        "were",
        "what",
        "when",
        "where",
        "which",
        "while",
        "because",
    }
    return _dedupe([word for word in words if word not in stopwords])


def _source_relevance_score(source: Dict[str, str], query: str) -> int:
    url = source.get("url", "")
    host = _source_host(url)
    title = source.get("title", "")
    snippet = source.get("snippet", "")
    haystack = f"{host} {title} {snippet}".lower()
    terms = _extract_claim_terms(query)
    claim_domain = source.get("claim_domain") or _classify_claim_domain(query)
    authority_score, _, _ = _source_authority_score(url, claim_domain)
    score = authority_score

    if _is_low_quality_source_url(url):
        score -= 80
    if _is_social_source_url(url):
        score += 12
    if host.endswith((".gov", ".edu")):
        score += 28
    if host.endswith(".org"):
        score += 10
    if any(token in host for token in ("reuters", "apnews", "bbc", "techcrunch")):
        score += 12

    for term in terms:
        if term in host:
            score += 10
        if term in title.lower():
            score += 7
        if term in snippet.lower():
            score += 4

    for phrase in _important_claim_phrases(query):
        if phrase in haystack:
            score += 22
        else:
            score -= 22

    if re.search(r"\b(official|announced|statement|press release|blog)\b", haystack):
        score += 8
    if re.search(r"\b\d{4}\b", query):
        for year in re.findall(r"\b\d{4}\b", query):
            if year in haystack:
                score += 8
            else:
                score -= 16
    if re.search(r"\b(latest|today|breaking|now|current|announced)\b", haystack):
        score += 5

    return score


def _important_claim_phrases(query: str) -> List[str]:
    clean = _clean_text(query).lower()
    roman = r"(?:i|ii|iii|iv|v|vi|vii|viii|ix|x)"
    phrases = re.findall(rf"\b[a-z][a-z0-9-]+\s+{roman}\b", clean)
    return _dedupe(phrases)


def _extract_grounding_sources(response_data: Dict[str, Any]) -> List[str]:
    candidates = response_data.get("candidates", [])
    if not candidates or not isinstance(candidates[0], dict):
        return []
    metadata = (
        candidates[0].get("groundingMetadata")
        or candidates[0].get("grounding_metadata")
        or {}
    )
    chunks = metadata.get("groundingChunks") or metadata.get("grounding_chunks") or []
    urls: List[str] = []
    for chunk in chunks:
        if not isinstance(chunk, dict):
            continue
        web = chunk.get("web") if isinstance(chunk.get("web"), dict) else {}
        uri = web.get("uri") or web.get("url") or ""
        title_url = _source_url_from_title(web.get("title"))
        if isinstance(uri, str) and uri:
            normalized = _normalize_source_url(uri)
            if normalized and not _is_google_grounding_redirect(normalized):
                urls.append(normalized)
                continue
        if title_url:
            urls.append(title_url)
    return _dedupe_sources(urls)


def _clean_sources(value: Any, fallback: Optional[List[str]] = None) -> List[str]:
    urls: List[str] = []
    if isinstance(value, str):
        value = re.findall(r"https?://[^\s)\]}]+", value, flags=re.I)
    if isinstance(value, list):
        urls.extend(source for source in value if isinstance(source, str))
    cleaned = _dedupe_sources(urls)
    if cleaned:
        return cleaned
    return _dedupe_sources(fallback or [])


def _retry_delay_seconds(attempt: int) -> float:
    return GEMINI_INITIAL_RETRY_DELAY_SECONDS * (GEMINI_BACKOFF_MULTIPLIER**attempt)


def _retry_after_seconds(response: Optional[GeminiResponse]) -> Optional[float]:
    if response is None:
        return None
    header_value = response.headers.get("Retry-After") or response.headers.get(
        "retry-after"
    )
    if header_value:
        try:
            return max(0.0, float(header_value))
        except ValueError:
            pass

    parsed = _try_parse_json_block(response.body)
    if isinstance(parsed, list) and parsed and isinstance(parsed[0], dict):
        parsed = parsed[0]
    if isinstance(parsed, dict):
        details = parsed.get("error", {}).get("details", [])
        if isinstance(details, list):
            for detail in details:
                retry_delay = (
                    detail.get("retryDelay") if isinstance(detail, dict) else None
                )
                if isinstance(retry_delay, str):
                    match = re.search(r"([\d.]+)s", retry_delay)
                    if match:
                        return max(0.0, float(match.group(1)))

    match = re.search(r"retry in\s+([\d.]+)\s*(ms|s)", response.body or "", flags=re.I)
    if match:
        delay = float(match.group(1))
        if match.group(2).lower() == "ms":
            delay = delay / 1000
        return max(0.0, delay)
    return None


def _models_for_payload(payload: Dict[str, Any]) -> List[str]:
    requested_model = payload.get("model") or GEMINI_PRIMARY_MODEL
    models = [requested_model]
    if requested_model == GEMINI_PRIMARY_MODEL:
        models.extend(GEMINI_FALLBACK_MODELS)
    return _dedupe(models)


def normalize_url(url: str) -> str:
    url = (url or "").strip()
    if not url:
        return ""
    if not re.match(r"^https?://", url, flags=re.I):
        url = f"https://{url}"
    return url


def is_valid_url(url: str) -> bool:
    try:
        parsed = urlparse(url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            return False
        hostname = parsed.hostname or ""
        if not hostname or any(ch.isspace() for ch in hostname):
            return False
        try:
            ip = ipaddress.ip_address(hostname)
            return not (
                ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved
            )
        except ValueError:
            pass
        if hostname.lower() == "localhost" or "." not in hostname:
            return False
        return True
    except Exception:
        return False


def _safe_request(method: str, url: str, max_redirects: int = 5, **kwargs):
    """Make an HTTP request while rejecting redirects to unsupported URLs."""
    method = method.lower()
    request_fn = getattr(requests, method)
    current_url = normalize_url(url)
    if not is_valid_url(current_url):
        raise ValueError("Invalid URL. Only public http(s) URLs are supported.")

    kwargs.pop("allow_redirects", None)
    for _ in range(max_redirects + 1):
        response = request_fn(current_url, allow_redirects=False, **kwargs)
        is_redirect = getattr(response, "is_redirect", False) or response.status_code in {
            301,
            302,
            303,
            307,
            308,
        }
        if not is_redirect:
            return response

        location = response.headers.get("Location")
        if not location:
            return response

        next_url = urljoin(current_url, location)
        if not is_valid_url(next_url):
            raise ValueError("Redirect target is not a public http(s) URL.")
        current_url = next_url

    raise ValueError("Too many redirects.")


def _clean_text(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text or "").split())


def _truncate(text: str, max_chars: int) -> str:
    text = text or ""
    if len(text) <= max_chars:
        return text
    return text[:max_chars].rstrip() + "…"


def _resolve_url(base: str, path: str) -> Optional[str]:
    if not path:
        return None
    return urljoin(base, path)


def _is_image_like(url: str) -> bool:
    if not isinstance(url, str):
        return False
    parsed = urlparse(url)
    if re.search(r"\.(jpg|jpeg|png|gif|webp|svg)$", parsed.path, re.I):
        return True
    return any(
        host in parsed.netloc
        for host in [
            "pbs.twimg.com",
            "i.redd.it",
            "preview.redd.it",
            "external-preview.redd.it",
            "i.imgur.com",
            "imgur.com",
            "cdninstagram.com",
            "instagram.com",
            "fbcdn.net",
            "fbsbx.com",
            "twimg.com",
            "media.tumblr.com",
            "media.discordapp.net",
            "cdn.discordapp.com",
        ]
    )


def _is_image_content_type(content_type: str) -> bool:
    return (content_type or "").lower().split(";", 1)[0].strip().startswith("image/")


def _is_html_content_type(content_type: str) -> bool:
    media_type = (content_type or "").lower().split(";", 1)[0].strip()
    return not media_type or media_type in {
        "text/html",
        "application/xhtml+xml",
        "application/xml",
        "text/xml",
    }


def _remote_url_is_image(url: str) -> bool:
    try:
        headers = {
            **DEFAULT_HEADERS,
            "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
        }
        resp = _safe_request("head", url, headers=headers, timeout=6)
        if resp.status_code in {405, 403} or resp.status_code >= 500:
            resp = _safe_request("get", url, headers=headers, timeout=6, stream=True)
        return resp.status_code < 400 and _is_image_content_type(
            resp.headers.get("Content-Type", "")
        )
    except Exception:
        return False


def _image_content_key(url: str) -> str:
    parsed = urlparse(url)
    basename = parsed.path.rstrip("/").rsplit("/", 1)[-1].lower()
    if re.search(r"\.(jpg|jpeg|png|gif|webp|svg)$", basename, flags=re.I):
        return basename
    return f"{parsed.netloc.lower()}{parsed.path.lower()}"


def _filter_image_urls(
    image_urls: List[str], known_image_urls: Optional[List[str]] = None
) -> List[str]:
    known = set(known_image_urls or [])
    filtered: List[str] = []
    content_keys = set()
    for img in _dedupe([u for u in image_urls if u]):
        if img in known or _is_image_like(img) or _remote_url_is_image(img):
            content_key = _image_content_key(img)
            if content_key in content_keys:
                continue
            content_keys.add(content_key)
            filtered.append(img)
        if len(filtered) >= 10:
            break
    return filtered


def _download_image_as_data_url(
    url: str, max_bytes: int = MAX_IMAGE_DOWNLOAD_BYTES
) -> Optional[str]:
    if not url:
        return None
    try:
        headers = {
            **DEFAULT_HEADERS,
            "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
        }
        resp = _safe_request("get", url, headers=headers, timeout=15, stream=True)
        resp.raise_for_status()
        content_type = (
            resp.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
        )
        if not _is_image_content_type(content_type):
            return None

        chunks = []
        total = 0
        for chunk in resp.iter_content(chunk_size=64 * 1024):
            if not chunk:
                continue
            total += len(chunk)
            if total > max_bytes:
                return None
            chunks.append(chunk)
        if not chunks:
            return None
        encoded = base64.b64encode(b"".join(chunks)).decode("ascii")
        return f"data:{content_type};base64,{encoded}"
    except Exception:
        return None


def _detect_platform(url: str) -> str:
    netloc = urlparse(url).netloc.lower()
    if "twitter.com" in netloc or "x.com" in netloc:
        return "twitter"
    if "reddit.com" in netloc or "redd.it" in netloc:
        return "reddit"
    if "tiktok.com" in netloc:
        return "tiktok"
    if "youtube.com" in netloc or "youtu.be" in netloc:
        return "youtube"
    if "instagram.com" in netloc:
        return "instagram"
    if "facebook.com" in netloc or "fb.com" in netloc:
        return "facebook"
    return "generic"


def _has_post_adapter(platform: str) -> bool:
    return platform in {"twitter", "reddit", "tiktok", "youtube"}


def _extract_meta_text(soup: BeautifulSoup) -> Tuple[str, str]:
    title = ""
    description = ""

    og_title = soup.find("meta", property="og:title")
    if og_title and og_title.get("content"):
        title = og_title["content"].strip()

    if not title:
        title_tag = soup.find("title")
        if title_tag:
            title = title_tag.get_text(strip=True)

    og_desc = soup.find("meta", property="og:description") or soup.find(
        "meta", attrs={"name": "description"}
    )
    if og_desc and og_desc.get("content"):
        description = og_desc["content"].strip()
    else:
        tw_desc = soup.find("meta", attrs={"name": "twitter:description"})
        if tw_desc and tw_desc.get("content"):
            description = tw_desc["content"].strip()

    return title, description


def _extract_meta_images(soup: BeautifulSoup, base_url: str) -> List[str]:
    images = []
    for prop in [
        "og:image",
        "og:image:secure_url",
        "twitter:image",
        "twitter:image:src",
    ]:
        meta = soup.find("meta", property=prop) or soup.find(
            "meta", attrs={"name": prop}
        )
        if meta and meta.get("content"):
            images.append(_resolve_url(base_url, meta["content"]))
    return images


def _extract_jsonld(soup: BeautifulSoup) -> List[dict]:
    items = []
    for script in soup.find_all("script", type="application/ld+json"):
        raw = script.string or script.get_text(strip=True)
        if not raw:
            continue
        try:
            data = json.loads(raw)
        except Exception:
            continue
        if isinstance(data, list):
            items.extend([d for d in data if isinstance(d, dict)])
        elif isinstance(data, dict):
            items.append(data)
    return items


def _extract_jsonld_text(items: List[dict]) -> str:
    texts = []
    for item in items:
        for key in ["articleBody", "text", "description", "headline", "name"]:
            value = item.get(key)
            if isinstance(value, str) and value.strip():
                texts.append(value.strip())
        if isinstance(item.get("mainEntityOfPage"), dict):
            name = item["mainEntityOfPage"].get("name")
            if isinstance(name, str) and name.strip():
                texts.append(name.strip())
    return _clean_text(" ".join(texts))


def _normalize_date_value(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    value = value.strip()
    if not value:
        return ""
    match = re.search(r"\b(20\d{2}|19\d{2})[-/](\d{1,2})[-/](\d{1,2})\b", value)
    if match:
        year, month, day = (int(part) for part in match.groups())
        try:
            return datetime.date(year, month, day).isoformat()
        except ValueError:
            return ""
    try:
        parsed = datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.date().isoformat()
    except Exception:
        return ""


def _extract_date_hint(text: str) -> str:
    text = str(text or "")
    normalized = _normalize_date_value(text)
    if normalized:
        return normalized

    month_names = {
        "jan": 1,
        "january": 1,
        "feb": 2,
        "february": 2,
        "mar": 3,
        "march": 3,
        "apr": 4,
        "april": 4,
        "may": 5,
        "jun": 6,
        "june": 6,
        "jul": 7,
        "july": 7,
        "aug": 8,
        "august": 8,
        "sep": 9,
        "sept": 9,
        "september": 9,
        "oct": 10,
        "october": 10,
        "nov": 11,
        "november": 11,
        "dec": 12,
        "december": 12,
    }
    month_pattern = "|".join(sorted(month_names, key=len, reverse=True))
    patterns = [
        rf"\b({month_pattern})\.?\s+(\d{{1,2}}),?\s+((?:19|20)\d{{2}})\b",
        rf"\b(\d{{1,2}})\s+({month_pattern})\.?,?\s+((?:19|20)\d{{2}})\b",
    ]
    for pattern in patterns:
        match = re.search(pattern, text, flags=re.I)
        if not match:
            continue
        first, second, year = match.groups()
        if first.isdigit():
            day = int(first)
            month = month_names[second.lower().rstrip(".")]
        else:
            month = month_names[first.lower().rstrip(".")]
            day = int(second)
        try:
            return datetime.date(int(year), month, day).isoformat()
        except ValueError:
            continue
    return ""


def _extract_publication_date(soup: BeautifulSoup, jsonld_items: List[dict]) -> str:
    selectors = [
        ("meta", {"property": "article:published_time"}),
        ("meta", {"property": "article:modified_time"}),
        ("meta", {"name": "date"}),
        ("meta", {"name": "pubdate"}),
        ("meta", {"name": "publishdate"}),
        ("meta", {"name": "timestamp"}),
        ("meta", {"itemprop": "datePublished"}),
        ("meta", {"itemprop": "dateModified"}),
    ]
    for tag_name, attrs in selectors:
        tag = soup.find(tag_name, attrs=attrs)
        value = tag.get("content") if tag else ""
        normalized = _normalize_date_value(value)
        if normalized:
            return normalized

    time_tag = soup.find("time")
    if time_tag:
        normalized = _normalize_date_value(
            time_tag.get("datetime") or time_tag.get_text(" ", strip=True)
        )
        if normalized:
            return normalized

    for item in jsonld_items:
        for key in ("datePublished", "dateModified", "uploadDate"):
            normalized = _normalize_date_value(item.get(key))
            if normalized:
                return normalized
    return ""


def _extract_jsonld_images(items: List[dict]) -> List[str]:
    images: List[str] = []
    for item in items:
        for key in ["image", "thumbnailUrl"]:
            value = item.get(key)
            if isinstance(value, str):
                images.append(value)
            elif isinstance(value, list):
                for v in value:
                    if isinstance(v, str):
                        images.append(v)
            elif isinstance(value, dict):
                url = value.get("url") or value.get("contentUrl")
                if isinstance(url, str):
                    images.append(url)
    return images


_NON_CONTENT_TAGS = {
    "script",
    "style",
    "noscript",
    "svg",
    "canvas",
    "template",
    "iframe",
    "object",
    "embed",
    "button",
    "input",
    "select",
    "textarea",
    "option",
}
_BOILERPLATE_STRUCTURAL_TAGS = {"nav", "footer", "aside"}
_BOILERPLATE_ROLES = {
    "navigation",
    "banner",
    "contentinfo",
    "complementary",
    "search",
    "dialog",
    "alertdialog",
    "menu",
    "menubar",
    "toolbar",
    "tablist",
}
_STRICT_CHROME_ATTR_RE = re.compile(
    r"(?:^|[\s_-])(?:"
    r"(?:top|side|main|sub|primary|secondary|site|global|page)?[-_ ]?nav(?:bar|igation)?|"
    r"megamenu|submenu|menu|breadcrumb|breadcrumbs|"
    r"site[-_ ]?header|global[-_ ]?header|masthead|"
    r"site[-_ ]?footer|global[-_ ]?footer|footer|"
    r"sidebar|rail|cookie|cookies|consent|gdpr|"
    r"newsletter|subscribe|signup|sign[-_ ]?up|"
    r"social[-_ ]?share|share[-_ ]?bar|share[-_ ]?links|share[-_ ]?buttons|sharing|"
    r"advertisement|ad[-_ ]?slot|ad[-_ ]?unit|ad[-_ ]?container|"
    r"outbrain|taboola|disqus|comments|comment[-_ ]?section|"
    r"pagination|pager|skip[-_ ]?link|sr[-_ ]?only|screen[-_ ]?reader[-_ ]?text|"
    r"visually[-_ ]?hidden|visuallyhidden"
    r")(?:$|[\s_-])",
    re.I,
)
_SOFT_BOILERPLATE_ATTR_RE = re.compile(
    r"(?:^|[\s_-])(?:"
    r"related|recommended|explore[-_ ]?more|more[-_ ]?stories|keep[-_ ]?reading|"
    r"read[-_ ]?more|read[-_ ]?next|further[-_ ]?reading|"
    r"resources?[-_ ]?(?:block|panel|grid|cards?|list|links?|hub|module|box)|"
    r"featured[-_ ]?link[-_ ]?list|topic[-_ ]?cards?|"
    r"promo|promotion|sponsored"
    r")(?:$|[\s_-])",
    re.I,
)
_BOILERPLATE_HEADING_RE = re.compile(
    r"^(?:"
    r"related(?:\s+(?:articles|posts|stories|links|content|topics|news|resources|videos|pages|reading))?|"
    r"recommended(?:\s+(?:articles|posts|stories|links|content|reading|for you))?|"
    r"suggested(?:\s+(?:articles|posts|stories|reading))?|"
    r"you (?:may|might) also like|"
    r"explore more|"
    r"discover more(?:\s+(?:topics|stories|articles|pages)(?:\s+from\b.{0,40})?)?|"
    r"latest (?:news|stories|articles|posts)|"
    r"more to explore|"
    r"more (?:stories|articles|news|topics|resources|links|from\b.{0,40}|on\b.{0,40})|"
    r"keep (?:reading|exploring)|"
    r"read (?:more|next)|"
    r"further reading|"
    r"see also|"
    r"newsletter|"
    r"subscribe(?:\s+now|\s+to\b.{0,40})?|"
    r"sign up|"
    r"follow us|"
    r"share(?:\s+this(?:\s+(?:article|page|post|story))?)?|"
    r"comments?|"
    r"leave a (?:comment|reply)|"
    r"cookie (?:settings|preferences|policy)|"
    r"privacy choices|"
    r"table of contents"
    r")\s*:?$",
    re.I,
)
_RESOURCE_HEADING_RE = re.compile(
    r"^(?:learn more|(?:[\w'’&/-]+\s+){0,4}(?:resources|downloads|quick links|external links|useful links))\s*:?$",
    re.I,
)
_RESOURCE_CLASS_RE = re.compile(
    r"(?:^|[\s_-])(?:resources?|cards?|related|promo|downloads?|links?)(?:$|[\s_-])",
    re.I,
)
_RESOURCE_CTA_RE = re.compile(
    r"\b(?:explore|browse|download|view|watch|learn more|quick facts|"
    r"fact sheets?|posters?|galleries|toolkits?|pdfs?|educators?|related|"
    r"image gallery|mission timelines?|interactive maps?|curated collection|"
    r"resources for)\b",
    re.I,
)
_RESOURCE_COLLECTION_RE = re.compile(
    r"\b(?:curated collection|resources for|explore\s+(?:a\s+)?(?:curated|posters|videos|fact sheets|images|guides|more)|"
    r"browse\s+(?:archives|datasets|imagery|related|resources)|download\s+(?:educator|posters|pdfs?|fact sheets?)|"
    r"educator toolkits?|fact sheets?|posters?|galleries)\b",
    re.I,
)
_HEADING_TAGS = ("h1", "h2", "h3", "h4", "h5", "h6")


def _element_attr_text(el: Any) -> str:
    classes = el.get("class") or []
    class_str = " ".join(classes) if isinstance(classes, list) else str(classes)
    el_id = str(el.get("id") or "")
    return f"{class_str} {el_id}".strip()


def _is_inside_tag(el: Any, tag_names: set) -> bool:
    parent = getattr(el, "parent", None)
    while parent is not None and getattr(parent, "name", None):
        if parent.name in tag_names:
            return True
        if parent.name == "body":
            break
        parent = getattr(parent, "parent", None)
    return False


def _is_inside_primary_landmark(el: Any) -> bool:
    parent = getattr(el, "parent", None)
    while parent is not None and getattr(parent, "name", None):
        role = str(parent.get("role") or "").strip().lower() if parent.attrs else ""
        if parent.name in {"main", "article"} or role == "main":
            return True
        if parent.name == "body":
            break
        parent = getattr(parent, "parent", None)
    return False


def _heading_level(tag: Any) -> int:
    name = getattr(tag, "name", "")
    if len(name) == 2 and name[0] == "h" and name[1].isdigit():
        return int(name[1])
    return 7


def _collect_protected_ids(soup: BeautifulSoup) -> set:
    protected = set()
    markers: List[Any] = []
    markers.extend(soup.find_all("main"))
    markers.extend(soup.find_all(attrs={"role": re.compile(r"^main$", re.I)}))
    for h1 in soup.find_all("h1"):
        if _is_inside_tag(h1, {"nav", "footer", "aside"}):
            continue
        if _is_inside_tag(h1, {"header"}) and not _is_inside_primary_landmark(h1):
            continue
        markers.append(h1)
    for article in soup.find_all("article"):
        role = str(article.get("role") or "").strip().lower()
        if role not in _BOILERPLATE_ROLES and not _STRICT_CHROME_ATTR_RE.search(
            _element_attr_text(article)
        ):
            markers.append(article)
    for node in markers:
        curr = node
        while curr is not None and getattr(curr, "name", None):
            node_id = id(curr)
            if node_id in protected:
                break
            protected.add(node_id)
            curr = getattr(curr, "parent", None)
    return protected


def _has_resource_signals(nodes: List[Any], attr_hint: str, text: str) -> bool:
    if attr_hint and _RESOURCE_CLASS_RE.search(attr_hint):
        return True
    link_count = 0
    link_chars = 0
    for node in nodes:
        if getattr(node, "name", None) == "a":
            link_count += 1
            link_chars += len(_clean_text(node.get_text(" ", strip=True)))
        elif hasattr(node, "find_all"):
            for link in node.find_all("a"):
                link_count += 1
                link_chars += len(_clean_text(link.get_text(" ", strip=True)))
                if link_count >= 2 and link_chars >= len(text) * 0.25:
                    return True
    if link_count >= 2:
        return True
    if text and (link_chars / max(1, len(text))) >= 0.25:
        return True
    if len(text) <= 450 and _RESOURCE_CTA_RE.search(text):
        return True
    return False


def _find_scope_info(node: Any, cap: int = 2000) -> Tuple[int, bool]:
    scope = getattr(node, "parent", None)
    while scope is not None and getattr(scope, "name", None):
        role = str(scope.get("role") or "").strip().lower() if scope.attrs else ""
        if scope.name in {"main", "article", "body"} or role == "main":
            break
        scope = getattr(scope, "parent", None)
    if scope is None:
        return 0, False
    total = 0
    for piece in scope.stripped_strings:
        total += len(piece) + 1
        if total >= cap:
            total = cap
            break
    return total, scope.find("h1") is not None


def _is_resource_collection_blurb(text: str) -> bool:
    if not text or len(text) > 450:
        return False
    if re.search(r"\b\d+(?:\.\d+)?\s*(?:%|percent|metres?|meters?|km|miles?|people|years?)\b", text, re.I):
        return False
    return bool(_RESOURCE_COLLECTION_RE.search(text))


def _has_substantive_prose(nodes: List[Any], is_resource_context: bool = False) -> bool:
    """Return True when nodes contain substantive non-link factual prose."""
    total_len = 0
    link_len = 0
    prose_text_parts: List[str] = []
    for node in nodes:
        if getattr(node, "attrs", None) is None:
            continue
        node_text = _clean_text(node.get_text(" ", strip=True))
        if not node_text:
            continue
        total_len += len(node_text)
        if getattr(node, "name", None) == "a":
            link_len += len(node_text)
        else:
            for link in node.find_all("a"):
                link_len += len(_clean_text(link.get_text(" ", strip=True)))
        if getattr(node, "name", None) in {"p", "blockquote"}:
            prose_text_parts.append(node_text)
        elif hasattr(node, "find_all"):
            for p in node.find_all(["p", "blockquote"]):
                pt = _clean_text(p.get_text(" ", strip=True))
                if pt:
                    prose_text_parts.append(pt)
    if total_len == 0:
        return False
    link_density = min(1.0, link_len / total_len)
    if link_density >= 0.35:
        return False
    non_link_chars = total_len - min(total_len, link_len)
    if non_link_chars < 80:
        return False
    joined_prose = _clean_text(" ".join(prose_text_parts))
    if is_resource_context and _is_resource_collection_blurb(joined_prose or ""):
        return False
    has_sentence = bool(re.search(r"[.!?](?:\s|$)", joined_prose))
    return (has_sentence and len(joined_prose) >= 60) or non_link_chars >= 140


def _looks_resource_only(soup: BeautifulSoup) -> bool:
    headings = soup.find_all(_HEADING_TAGS, limit=MAX_BOILERPLATE_HEADINGS_CHECKED)
    if not headings or any(h.name == "h1" for h in headings):
        return False
    first_heading = headings[0]
    first_text = _clean_text(first_heading.get_text(" ", strip=True))
    is_explicit = bool(_BOILERPLATE_HEADING_RE.match(first_text))
    is_resource = (not is_explicit) and bool(_RESOURCE_HEADING_RE.match(first_text))
    if not is_explicit and not is_resource:
        return False
    h_level = _heading_level(first_heading)
    if any(
        other is not first_heading and _heading_level(other) <= h_level
        for other in headings[1:]
    ):
        return False
    if _has_substantive_prose([soup], is_resource_context=is_resource):
        return False
    if is_explicit:
        return True
    body_text = _clean_text(soup.get_text(" ", strip=True))
    return _has_resource_signals([soup], _element_attr_text(first_heading), body_text)


def _has_enough_remaining_text(scope_len: int, scope_has_h1: bool, removed_len: int) -> bool:
    remaining = scope_len - removed_len
    if remaining >= max(200, removed_len):
        return True
    return scope_has_h1 and remaining >= 80


def _strip_boilerplate_headings(soup: BeautifulSoup, protected_ids: set) -> None:
    headings = soup.find_all(["h2", "h3", "h4", "h5", "h6"], limit=MAX_BOILERPLATE_HEADINGS_CHECKED)
    for heading in headings:
        if heading.attrs is None:
            continue
        heading_text = _clean_text(heading.get_text(" ", strip=True))
        if not heading_text or len(heading_text) > 100:
            continue
        is_explicit = bool(_BOILERPLATE_HEADING_RE.match(heading_text))
        is_resource = (not is_explicit) and bool(_RESOURCE_HEADING_RE.match(heading_text))
        if not is_explicit and not is_resource:
            continue

        h_level = _heading_level(heading)
        # Walk up at most 5 levels to find a self-contained section/card/module wrapper.
        target_container = None
        curr = getattr(heading, "parent", None)
        for _ in range(5):
            if curr is None or not getattr(curr, "name", None) or curr.attrs is None:
                break
            role = str(curr.get("role") or "").strip().lower()
            if (
                curr.name in {"html", "body", "main"}
                or role == "main"
                or id(curr) in protected_ids
            ):
                break
            if curr.name in {"section", "div", "article", "aside"}:
                other_same_or_higher = any(
                    other is not heading and _heading_level(other) <= h_level
                    for other in curr.find_all(_HEADING_TAGS)
                )
                if not other_same_or_higher:
                    target_container = curr
                else:
                    break
            curr = getattr(curr, "parent", None)

        if target_container is not None:
            if _has_substantive_prose([target_container], is_resource_context=is_resource):
                continue
            container_text = _clean_text(target_container.get_text(" ", strip=True))
            if is_explicit:
                target_container.decompose()
                continue
            attr_hint = _element_attr_text(target_container)
            if _has_resource_signals([target_container], attr_hint, container_text):
                scope_len, scope_has_h1 = _find_scope_info(target_container)
                if _has_enough_remaining_text(scope_len, scope_has_h1, len(container_text)):
                    target_container.decompose()
            continue

        # Flat layout fallback: remove this heading and its following siblings up to
        # the next heading of equal/higher level or section boundary.
        slice_nodes = [heading]
        for sib in heading.find_next_siblings():
            if not getattr(sib, "name", None):
                continue
            if sib.name in {"main", "article", "section"}:
                break
            if sib.name in _HEADING_TAGS and _heading_level(sib) <= h_level:
                break
            if id(sib) in protected_ids:
                break
            slice_nodes.append(sib)

        if _has_substantive_prose(slice_nodes, is_resource_context=is_resource):
            continue
        slice_text = _clean_text(
            " ".join(node.get_text(" ", strip=True) for node in slice_nodes)
        )
        if len(slice_text) > MAX_FLAT_BOILERPLATE_CHARS:
            continue
        if is_explicit:
            for node in slice_nodes:
                if node.attrs is not None:
                    node.decompose()
        elif (
            len(slice_nodes) == 1
            or _has_resource_signals(slice_nodes, _element_attr_text(heading), slice_text)
        ):
            scope_len, scope_has_h1 = _find_scope_info(heading)
            if _has_enough_remaining_text(scope_len, scope_has_h1, len(slice_text)):
                for node in slice_nodes:
                    if node.attrs is not None:
                        node.decompose()


def _strip_boilerplate(soup: BeautifulSoup) -> BeautifulSoup:
    protected_ids = _collect_protected_ids(soup)

    for el in soup.find_all(_NON_CONTENT_TAGS):
        if el.attrs is not None:
            el.decompose()

    for el in soup.find_all(attrs={"hidden": True}):
        if el.attrs is None or el.name in {"html", "body", "main"} or id(el) in protected_ids:
            continue
        role = str(el.get("role") or "").strip().lower()
        if role == "tabpanel":
            continue
        el.decompose()

    for el in soup.find_all(attrs={"aria-hidden": re.compile(r"^true$", re.I)}):
        if el.attrs is None or el.name in {"html", "body", "main"} or id(el) in protected_ids:
            continue
        role = str(el.get("role") or "").strip().lower()
        if role == "tabpanel":
            continue
        el.decompose()

    for el in soup.find_all("form"):
        if el.attrs is not None and id(el) not in protected_ids:
            el.decompose()

    for el in soup.find_all(_BOILERPLATE_STRUCTURAL_TAGS):
        if el.attrs is not None and id(el) not in protected_ids:
            el.decompose()

    for el in soup.find_all(attrs={"role": True}):
        if el.attrs is None or el.name in {"html", "body", "main"} or id(el) in protected_ids:
            continue
        role = str(el.get("role") or "").strip().lower()
        if role in _BOILERPLATE_ROLES:
            el.decompose()

    for el in soup.find_all("header"):
        if el.attrs is None or id(el) in protected_ids:
            continue
        if not _is_inside_primary_landmark(el):
            el.decompose()

    for el in soup.find_all(True):
        if el.attrs is None or el.name in {"html", "body", "main"} or id(el) in protected_ids:
            continue
        attr_text = _element_attr_text(el)
        if _STRICT_CHROME_ATTR_RE.search(attr_text):
            el.decompose()
        elif _SOFT_BOILERPLATE_ATTR_RE.search(attr_text) and not _has_substantive_prose(
            [el], is_resource_context=True
        ):
            el.decompose()

    _strip_boilerplate_headings(soup, protected_ids)

    return soup


def _candidate_text_stats(node: Any, max_chars: int = MAX_TEXT_CHARS) -> Dict[str, Any]:
    chunks: List[str] = []
    total = 0
    link_chars = 0
    for raw_string in node.strings:
        piece = " ".join(str(raw_string).split())
        if not piece:
            continue
        chunks.append(piece)
        piece_len = len(piece)
        total += piece_len + 1
        curr = getattr(raw_string, "parent", None)
        while curr is not None and curr is not node:
            if getattr(curr, "name", None) == "a":
                link_chars += piece_len + 1
                break
            curr = getattr(curr, "parent", None)
        if total >= max_chars + 200:
            break

    text = _clean_text(" ".join(chunks))
    if len(text) > max_chars:
        text = text[:max_chars].rsplit(" ", 1)[0].strip() or text[:max_chars].strip()
    if not text:
        return {
            "text": "",
            "length": 0,
            "link_density": 1.0,
            "effective_chars": 0,
            "prose_chars": 0,
            "has_h1": False,
        }

    denom = max(1, total)
    link_density = min(1.0, link_chars / denom)
    effective_chars = int(round(len(text) * (1.0 - min(link_density, 0.9))))

    prose_chars = 0
    for block in node.find_all(["p", "h1", "h2", "h3", "h4", "blockquote", "li", "dd"]):
        if block.find(["p", "blockquote", "ul", "ol"]) is not None:
            continue
        bt = _clean_text(block.get_text(" ", strip=True))
        if bt:
            prose_chars += len(bt)
            if prose_chars >= max_chars:
                prose_chars = max_chars
                break

    return {
        "text": text,
        "length": len(text),
        "link_density": link_density,
        "effective_chars": effective_chars,
        "prose_chars": prose_chars,
        "has_h1": node.find("h1") is not None,
    }


def _collect_primary_candidates(soup: BeautifulSoup) -> List[Any]:
    candidates: List[Any] = []
    seen = set()

    def _add(node: Any) -> None:
        if len(candidates) >= MAX_EXTRACTION_CANDIDATES:
            return
        node_id = id(node)
        if node_id in seen or node.attrs is None:
            return
        seen.add(node_id)
        candidates.append(node)

    for el in soup.find_all("main"):
        _add(el)
    for el in soup.find_all(attrs={"role": re.compile(r"^main$", re.I)}):
        _add(el)
    for el in soup.find_all("article"):
        if not _is_inside_tag(el, {"article"}):
            _add(el)
    return candidates


def _select_best_primary_candidate(
    candidates: List[Any], include_node: bool = False
) -> Optional[Any]:
    scored: List[Tuple[Any, Dict[str, Any]]] = []
    for node in candidates:
        stats = _candidate_text_stats(node)
        if stats["length"] > 0:
            scored.append((node, stats))
    if not scored:
        return None

    low_link = [pair for pair in scored if pair[1]["link_density"] <= 0.65]
    pool = low_link or scored

    best_node, best_stats = max(
        pool,
        key=lambda pair: (
            pair[1]["effective_chars"],
            pair[1]["prose_chars"],
            1 if pair[1]["has_h1"] else 0,
        ),
    )

    # Prefer a tighter <article> inside the winning <main> when it preserves the
    # heading (or no h1 exists outside it) and keeps most of the clean content.
    if best_node.name != "article":
        for node, stats in pool:
            if node is best_node or node.name != "article":
                continue
            if best_node not in node.parents:
                continue
            if stats["length"] < int(best_stats["length"] * 0.7):
                continue
            if stats["link_density"] > best_stats["link_density"] + 0.05:
                continue
            if best_stats["has_h1"] and not stats["has_h1"]:
                continue
            best_node, best_stats = node, stats
            break

    return (best_node, best_stats) if include_node else best_stats


def _extract_body_text(html: str) -> str:
    if not html or not html.strip():
        return ""
    bounded_html = html[:MAX_EXTRACTION_HTML_CHARS]

    readability_stats: Dict[str, Any] = {
        "text": "",
        "length": 0,
        "link_density": 1.0,
        "effective_chars": 0,
        "prose_chars": 0,
        "has_h1": False,
    }
    readability_is_resource_only = False
    try:
        doc = Document(bounded_html)
        summary_html = doc.summary()
        summary_soup = _strip_boilerplate(BeautifulSoup(summary_html, "lxml"))
        readability_is_resource_only = _looks_resource_only(summary_soup)
        readability_stats = _candidate_text_stats(summary_soup)
    except Exception:
        pass

    full_soup = _strip_boilerplate(BeautifulSoup(bounded_html, "lxml"))
    primary_candidates = _collect_primary_candidates(full_soup)
    primary_node_and_stats = _select_best_primary_candidate(primary_candidates, include_node=True)
    is_semantic_primary = primary_node_and_stats is not None

    if primary_node_and_stats is not None:
        primary_node, primary_stats = primary_node_and_stats
    else:
        primary_node = full_soup.body or full_soup
        primary_stats = _candidate_text_stats(primary_node)

    primary_is_resource_only = _looks_resource_only(primary_node)

    if not readability_stats["text"]:
        return primary_stats["text"]
    if not primary_stats["text"]:
        return readability_stats["text"]

    if readability_is_resource_only and not primary_is_resource_only:
        return primary_stats["text"]

    if readability_stats["length"] < 200:
        if (
            primary_stats["link_density"] <= 0.50
            and primary_stats["length"] > readability_stats["length"]
            and primary_stats["effective_chars"] >= readability_stats["effective_chars"]
        ):
            return primary_stats["text"]
        if (
            primary_stats["effective_chars"] == readability_stats["effective_chars"]
            and primary_stats["has_h1"]
            and not readability_stats["has_h1"]
        ):
            return primary_stats["text"]
        if readability_stats["effective_chars"] >= primary_stats["effective_chars"]:
            return readability_stats["text"]
        return primary_stats["text"]

    if is_semantic_primary:
        if (
            primary_stats["link_density"] <= 0.45
            and primary_stats["effective_chars"] >= readability_stats["effective_chars"]
            and primary_stats["length"] >= readability_stats["length"] + 80
        ):
            return primary_stats["text"]
        if (
            primary_stats["link_density"] <= 0.50
            and primary_stats["has_h1"]
            and not readability_stats["has_h1"]
            and primary_stats["length"]
            >= max(int(readability_stats["length"] * 1.25), readability_stats["length"] + 80)
            and primary_stats["effective_chars"]
            >= readability_stats["effective_chars"] + 60
        ):
            return primary_stats["text"]
        if (
            readability_stats["link_density"] > 0.50
            and primary_stats["link_density"] <= 0.40
            and primary_stats["effective_chars"] >= readability_stats["effective_chars"]
        ):
            return primary_stats["text"]
    else:
        if (
            primary_stats["link_density"] <= 0.35
            and primary_stats["prose_chars"]
            >= max(
                int(readability_stats["prose_chars"] * 1.6),
                readability_stats["prose_chars"] + 300,
            )
            and primary_stats["effective_chars"]
            >= max(
                int(readability_stats["effective_chars"] * 1.5),
                readability_stats["effective_chars"] + 250,
            )
        ):
            return primary_stats["text"]

    return readability_stats["text"]


def _has_blocked_markers_or_noise(text: str) -> bool:
    lowered = (text or "").lower()
    replacement_chars = (text or "").count("\ufffd")
    control_chars = sum(1 for ch in (text or "") if ord(ch) < 32 and ch not in "\n\r\t")
    binary_noise = replacement_chars > 5 or control_chars > max(10, len(text or "") * 0.03)
    return binary_noise or any(marker in lowered for marker in BOILERPLATE_MARKERS)


def _looks_blocked(text: str) -> bool:
    if not text:
        return True
    return len(text) < 200 or _has_blocked_markers_or_noise(text)


def _fetch_html(url: str) -> Tuple[str, str, str]:
    resp = _safe_request("get", url, headers=DEFAULT_HEADERS, timeout=12)
    resp.raise_for_status()
    content_type = resp.headers.get("Content-Type", "")
    if not _is_html_content_type(content_type):
        return "", resp.url, content_type
    return resp.text, resp.url, content_type


def _fetch_jina_text(url: str) -> Optional[str]:
    try:
        parsed = urlparse(url)
        query = f"?{parsed.query}" if parsed.query else ""
        wrapped = (
            f"https://r.jina.ai/{parsed.scheme}://{parsed.netloc}{parsed.path}{query}"
        )
        resp = requests.get(wrapped, headers=DEFAULT_HEADERS, timeout=14)
        text = _clean_text(resp.text)
        if resp.status_code == 200 and len(text) > 200 and not _looks_blocked(text):
            return text
    except Exception:
        return None
    return None


def _unwrap_duckduckgo_url(url: str) -> str:
    if not url:
        return ""
    if url.startswith("//"):
        url = f"https:{url}"
    try:
        parsed = urlparse(url)
        if "duckduckgo.com" in parsed.netloc and parsed.path.startswith("/l/"):
            target = parse_qs(parsed.query).get("uddg", [""])[0]
            return target or url
    except Exception:
        return url
    return url


def _unwrap_bing_url(url: str) -> str:
    if not url:
        return ""
    try:
        parsed = urlparse(url)
        if "bing.com" not in parsed.netloc or not parsed.path.startswith("/ck/"):
            return url
        encoded = parse_qs(parsed.query).get("u", [""])[0]
        if not encoded:
            return url
        if encoded.startswith("http"):
            return encoded
        if encoded.startswith("a1"):
            encoded = encoded[2:]
        padding = "=" * (-len(encoded) % 4)
        decoded = base64.urlsafe_b64decode((encoded + padding).encode("ascii")).decode(
            "utf-8", errors="replace"
        )
        return decoded or url
    except Exception:
        return url


def _unwrap_yahoo_url(url: str) -> str:
    if not url:
        return ""
    try:
        parsed = urlparse(url)
        if "search.yahoo.com" not in parsed.netloc:
            return url
        match = re.search(r"/RU=([^/]+)", parsed.path)
        if match:
            return unquote(match.group(1))
    except Exception:
        return url
    return url


def _unwrap_search_result_url(url: str) -> str:
    return _unwrap_yahoo_url(_unwrap_bing_url(_unwrap_duckduckgo_url(url)))


def _clean_search_query(text: str, max_chars: int = 160) -> str:
    text = re.sub(r"^\[Image\]\s*", "", text or "", flags=re.I)
    text = re.sub(r"https?://\S+", " ", text)
    text = re.sub(r"\s+", " ", text).strip(" -:|")
    if len(text) <= max_chars:
        return text
    return text[:max_chars].rsplit(" ", 1)[0].strip()


def _quote_search_query(text: str) -> str:
    text = _clean_search_query(text, max_chars=140)
    text = text.replace('"', " ")
    text = re.sub(r"\s+", " ", text).strip()
    return f'"{text}"' if text else ""


def _extract_search_subject(text: str) -> str:
    clean = _clean_search_query(text, max_chars=120)
    patterns = [
        r"\b([a-z][a-z0-9'.-]*(?:\s+[a-z][a-z0-9'.-]*){0,3}\s+bhandar)\b",
        r"\b([a-z][a-z0-9'.-]*(?:\s+[a-z][a-z0-9'.-]*){0,3}\s+yojana)\b",
        r"\b([a-z][a-z0-9'.-]*(?:\s+[a-z][a-z0-9'.-]*){0,3}\s+scheme)\b",
    ]
    for pattern in patterns:
        match = re.search(pattern, clean, flags=re.I)
        if match:
            return _clean_text(match.group(1))
    terms = _extract_claim_terms(clean)
    return " ".join(terms[:5])


def _build_search_queries_for_claim(claim: str) -> List[str]:
    clean = _clean_search_query(claim, max_chars=180)
    if not clean:
        return []
    current_year = datetime.date.today().year
    claim_domain = _classify_claim_domain(clean)
    queries = [clean]

    if len(clean.split()) <= 18:
        queries.append(_quote_search_query(clean))

    numbers = re.findall(r"\b\d[\d,]*(?:\.\d+)?\s*(?:billion|million|trillion|%|percent)?\b", clean, flags=re.I)
    if numbers:
        terms = _extract_claim_terms(clean)
        focused_terms = " ".join(terms[:8])
        quoted_numbers = " ".join(f'"{number.strip()}"' for number in numbers[:2])
        if focused_terms and quoted_numbers:
            queries.append(f"{focused_terms} {quoted_numbers}")

    domain_modifiers = {
        "medical": "official WHO CDC FDA study",
        "finance": "official filing regulator latest",
        "legal": "official court law document",
        "government_policy": "official government ministry latest news",
        "company_technology": "official announcement press release",
        "science": "official research paper study",
        "sports": "official score result",
    }
    primary_source_queries = {
        "medical": f"{clean} site:who.int OR site:cdc.gov OR site:fda.gov",
        "finance": f"{clean} site:sec.gov OR site:rbi.org.in OR site:sebi.gov.in",
        "legal": f"{clean} site:supremecourt.gov OR site:sci.gov.in OR site:indiacode.nic.in",
        "government_policy": f"{clean} site:pib.gov.in OR site:india.gov.in OR site:gov.in",
        "company_technology": f"{clean} official announcement press release {current_year}",
        "science": f"{clean} site:nasa.gov OR site:isro.gov.in OR site:pubmed.ncbi.nlm.nih.gov",
        "sports": f"{clean} official result scoreboard {current_year}",
    }
    if claim_domain in primary_source_queries:
        queries.append(primary_source_queries[claim_domain])
    queries.append(
        f"{clean} {current_year} latest {domain_modifiers.get(claim_domain, 'official')}"
    )
    if re.search(r"\b(latest|today|now|current|breaking|announced|launched)\b", clean, flags=re.I):
        queries.append(f"{clean} after:{current_year - 1}-01-01")
    subject = _extract_search_subject(clean)
    if subject and subject.lower() != clean.lower():
        if re.search(r"\b(form|fill ?up|application|apply|online|portal)\b", clean, flags=re.I):
            queries.extend(
                [
                    f"{subject} form fill up started today news",
                    f"{subject} forms issued today news",
                    f"{subject} application process starts today",
                    f"{subject} apply online latest news {current_year}",
                ]
            )
    if claim_domain == "government_policy":
        scheme_hint = ""
        if re.search(r"\b(annapurna|lakshmir?|bhandar|bangla|bengal|west bengal)\b", clean, flags=re.I):
            scheme_hint = " West Bengal"
        queries.extend(
            [
                f"{clean}{scheme_hint} application process begins {current_year}",
                f"{clean}{scheme_hint} forms issued online offline {current_year}",
                f"{clean}{scheme_hint} apply online latest news {current_year}",
            ]
        )
    if re.search(r"\b(started|began|begins|launched|released|issued|today|now)\b", clean, flags=re.I):
        queries.append(f"{clean} today {current_year} news")
    if re.search(r"\b(form|fill ?up|application|apply|online|portal)\b", clean, flags=re.I):
        queries.append(f"{clean} application process form fill up {current_year}")
    return [query for query in _dedupe(queries) if query][:MAX_SEARCH_QUERY_VARIANTS]


def _claim_key(text: str) -> str:
    return _clean_text(re.sub(r"^\[Image\]\s*", "", text or "", flags=re.I)).lower()


def _rank_search_sources(
    items: List[Dict[str, str]], max_results: int, query: str = ""
) -> List[Dict[str, str]]:
    claim_domain = _classify_claim_domain(query)
    deduped: List[Dict[str, str]] = []
    seen = set()
    for item in items:
        url = _normalize_source_url(item.get("url", ""))
        if not url or _is_google_grounding_redirect(url):
            continue
        key = _source_key(url)
        if key in seen:
            continue
        seen.add(key)
        normalized_item = dict(item)
        normalized_item["url"] = url
        authority_score, source_tier, source_notes = _source_authority_score(
            url, claim_domain
        )
        normalized_item["claim_domain"] = claim_domain
        normalized_item["source_tier"] = source_tier
        normalized_item["source_authority_score"] = str(authority_score)
        normalized_item["source_notes"] = source_notes
        deduped.append(normalized_item)

    indexed = list(enumerate(deduped))
    indexed.sort(
        key=lambda pair: (
            _source_relevance_score(pair[1], query),
            -pair[0],
        ),
        reverse=True,
    )
    return [item for _, item in indexed[:max_results]]


def _search_duckduckgo_sources(query: str, max_results: int) -> List[Dict[str, str]]:
    query = _clean_search_query(query)
    if not query:
        return []
    try:
        resp = requests.get(
            "https://duckduckgo.com/html/",
            params={"q": query},
            headers=DEFAULT_HEADERS,
            timeout=WEB_SEARCH_TIMEOUT_SECONDS,
        )
        if resp.status_code != 200:
            return []
        soup = BeautifulSoup(resp.text, "lxml")
        items: List[Dict[str, str]] = []
        for node in soup.select(".result"):
            link = node.select_one(".result__a")
            if not link:
                continue
            url = _normalize_source_url(_unwrap_search_result_url(link.get("href", "")))
            if not url or _is_google_grounding_redirect(url):
                continue
            title = _clean_text(link.get_text(" ", strip=True))
            snippet_node = node.select_one(".result__snippet")
            snippet = _clean_text(
                snippet_node.get_text(" ", strip=True) if snippet_node else ""
            )
            items.append({"url": url, "title": title, "snippet": snippet})
            if len(items) >= max_results * 2:
                break
        return _rank_search_sources(items, max_results, query)
    except Exception:
        return []


def _search_bing_sources(query: str, max_results: int) -> List[Dict[str, str]]:
    query = _clean_search_query(query)
    if not query:
        return []
    try:
        resp = requests.get(
            "https://www.bing.com/search",
            params={"q": query},
            headers=DEFAULT_HEADERS,
            timeout=WEB_SEARCH_TIMEOUT_SECONDS,
        )
        if resp.status_code != 200:
            return []
        soup = BeautifulSoup(resp.text, "lxml")
        items: List[Dict[str, str]] = []
        for node in soup.select("li.b_algo"):
            link = node.find("a")
            if not link:
                continue
            url = _normalize_source_url(_unwrap_search_result_url(link.get("href", "")))
            if not url or _is_google_grounding_redirect(url):
                continue
            title = _clean_text(link.get_text(" ", strip=True))
            snippet_node = node.find("p")
            snippet = _clean_text(
                snippet_node.get_text(" ", strip=True) if snippet_node else ""
            )
            items.append({"url": url, "title": title, "snippet": snippet})
            if len(items) >= max_results * 2:
                break
        return _rank_search_sources(items, max_results, query)
    except Exception:
        return []


def _search_yahoo_sources(query: str, max_results: int) -> List[Dict[str, str]]:
    query = _clean_search_query(query)
    if not query:
        return []
    try:
        resp = requests.get(
            "https://search.yahoo.com/search",
            params={"p": query},
            headers=DEFAULT_HEADERS,
            timeout=WEB_SEARCH_TIMEOUT_SECONDS,
        )
        if resp.status_code != 200:
            return []
        soup = BeautifulSoup(resp.text, "lxml")
        items: List[Dict[str, str]] = []
        for node in soup.select("div.dd.algo"):
            link = node.find("a")
            if not link:
                continue
            url = _normalize_source_url(_unwrap_search_result_url(link.get("href", "")))
            if not url or _is_google_grounding_redirect(url):
                continue
            title = _clean_text(link.get_text(" ", strip=True))
            snippet_node = node.find(class_="compText")
            snippet = _clean_text(
                snippet_node.get_text(" ", strip=True) if snippet_node else ""
            )
            items.append({"url": url, "title": title, "snippet": snippet})
            if len(items) >= max_results * 2:
                break
        return _rank_search_sources(items, max_results, query)
    except Exception:
        return []


def _search_web_sources(
    query: str, max_results: int = MAX_WEB_EVIDENCE_SOURCES
) -> List[Dict[str, str]]:
    cache_key = (_clean_search_query(query), max_results)
    now = time.time()
    with _CACHE_LOCK:
        cached = _SEARCH_CACHE.get(cache_key)
        if cached and now - cached[0] <= SEARCH_CACHE_TTL_SECONDS:
            return [dict(item) for item in cached[1]]

    combined: List[Dict[str, str]] = []
    search_fns = (
        _search_duckduckgo_sources,
        _search_bing_sources,
        _search_yahoo_sources,
    )
    with ThreadPoolExecutor(max_workers=len(search_fns)) as executor:
        futures = [
            executor.submit(search_fn, query, max_results) for search_fn in search_fns
        ]
        for future in as_completed(futures):
            try:
                combined.extend(future.result() or [])
            except Exception:
                pass
    ranked = _rank_search_sources(combined, max_results, query)
    with _CACHE_LOCK:
        _SEARCH_CACHE[cache_key] = (now, [dict(item) for item in ranked])
        _prune_caches(now)
    return ranked


def _fetch_evidence_page_summary(source: Dict[str, str]) -> Dict[str, str]:
    url = source.get("url", "")
    if not url or _is_social_source_url(url):
        return source
    normalized_url = _normalize_source_url(url)
    now = time.time()
    with _CACHE_LOCK:
        cached = _EVIDENCE_PAGE_CACHE.get(normalized_url)
        if cached and now - cached[0] <= EVIDENCE_PAGE_CACHE_TTL_SECONDS:
            enriched = dict(source)
            enriched.update(cached[1])
            return enriched

    try:
        resp = _safe_request(
            "get",
            url,
            headers=DEFAULT_HEADERS,
            timeout=WEB_EVIDENCE_FETCH_TIMEOUT_SECONDS,
        )
        if resp.status_code >= 400 or not _is_html_content_type(
            resp.headers.get("Content-Type", "")
        ):
            return source
        soup = BeautifulSoup(resp.text, "lxml")
        title, description = _extract_meta_text(soup)
        jsonld_items = _extract_jsonld(soup)
        published_at = _extract_publication_date(soup, jsonld_items)
        body = _extract_body_text(resp.text)
        summary = _clean_text(
            " ".join(part for part in [description, body[:1800]] if part)
        )
        if title:
            source["title"] = title
        if summary:
            source["snippet"] = _truncate(summary, 1500)
        if published_at:
            source["published_at"] = published_at
        source["fetched_at"] = datetime.datetime.now(datetime.timezone.utc).replace(
            microsecond=0
        ).isoformat()
        with _CACHE_LOCK:
            _EVIDENCE_PAGE_CACHE[normalized_url] = (
                now,
                {
                    key: source[key]
                    for key in ("title", "snippet", "published_at", "fetched_at")
                    if source.get(key)
                },
            )
            _prune_caches(now)
    except Exception:
        pass
    return source


def _source_to_evidence_item(url: str) -> Optional[Dict[str, str]]:
    normalized = _normalize_source_url(url)
    if not normalized:
        return None
    return {
        "url": normalized,
        "title": "Original source",
        "snippet": "Primary source supplied with the claim.",
    }


def _gather_web_evidence_for_claims(
    claims: List[str],
    source_urls_by_claim: Optional[Dict[str, List[str]]] = None,
) -> Dict[str, List[Dict[str, str]]]:
    clean_claims = [
        _clean_search_query(claim) for claim in claims if _clean_search_query(claim)
    ]
    clean_claims = _dedupe(clean_claims)[:MAX_WEB_EVIDENCE_CLAIMS]
    if not clean_claims:
        return {}

    evidence: Dict[str, List[Dict[str, str]]] = {}
    searches: List[Tuple[str, str]] = []
    seen_searches = set()
    for claim in clean_claims:
        for query in _build_search_queries_for_claim(claim):
            search_key = (claim, query)
            if search_key in seen_searches:
                continue
            seen_searches.add(search_key)
            searches.append((claim, query))

    if searches:
        with ThreadPoolExecutor(max_workers=min(8, len(searches))) as executor:
            futures = {
                executor.submit(_search_web_sources, query): (claim, query)
                for claim, query in searches
            }
            for future in as_completed(futures):
                claim, query = futures[future]
                try:
                    sources = future.result() or []
                except Exception:
                    sources = []
                evidence.setdefault(claim, []).extend(sources)

    source_urls_by_claim = source_urls_by_claim or {}
    for claim in clean_claims:
        seeded = [
            item
            for url in source_urls_by_claim.get(claim, [])
            for item in [_source_to_evidence_item(url)]
            if item
        ]
        combined = seeded + evidence.get(claim, [])
        evidence[claim] = _rank_search_sources(
            combined, MAX_WEB_EVIDENCE_SOURCES, claim
        )

    fetch_candidates: List[Tuple[str, Dict[str, str]]] = []
    for claim, sources in evidence.items():
        for source in sources[:MAX_WEB_EVIDENCE_FETCHES]:
            fetch_candidates.append((claim, source))

    if fetch_candidates:
        with ThreadPoolExecutor(max_workers=min(6, len(fetch_candidates))) as executor:
            futures = {
                executor.submit(_fetch_evidence_page_summary, dict(source)): (
                    claim,
                    index,
                )
                for claim, sources in evidence.items()
                for index, source in enumerate(sources[:MAX_WEB_EVIDENCE_FETCHES])
            }
            for future in as_completed(futures):
                claim, index = futures[future]
                try:
                    evidence[claim][index] = future.result()
                except Exception:
                    pass
    return evidence


def _dedupe(items: List[str]) -> List[str]:
    seen = set()
    deduped = []
    for item in items:
        if not item:
            continue
        if item in seen:
            continue
        seen.add(item)
        deduped.append(item)
    return deduped


def _has_claim_signal(text: str) -> bool:
    if not text:
        return False
    t = text.lower()
    # Remove noisy tokens that are common in social posts but not claims.
    t = re.sub(r"https?://\S+|pic\.twitter\.com/\S+|@\w+|#\w+", " ", t)
    t = _clean_text(t)
    words = t.split()
    if len(words) < 6:
        return False
    # Headlines / multi-clause posts (8+ non-URL words) are worth checking even
    # when they use verbs outside the short list below (e.g. "Takes", "Bypass", ": Report").
    if len(words) >= 8:
        return True
    if re.search(
        r"\b(is|are|was|were|has|have|had|will|won|lost|died|born|founded|"
        r"announced|said|says|claims|report|reports|reported|files|accused|convicted|acquitted|"
        r"killed|arrested|sentenced|caused|proved|debunked|take|takes|took|bypass|bypasses|"
        r"manufacture|manufactures|manufactured|build|builds|built|produce|produces|produced|"
        r"launch|launches|launched|open|opens|opened|invest|invests|invested|export|exports|import|imports|"
        r"warn|warns|warned|cut|cuts|raise|raises|drop|drops|ban|bans|banned|confirm|confirms|deny|denies)\b",
        t,
    ):
        return True
    if re.search(
        r"\bto\s+(manufacture|build|produce|launch|open|invest|export|import|make|set up|establish)\b",
        t,
    ):
        return True
    if re.search(r"\b\d{1,4}([.,]\d+)?%?\b", t):
        return True
    return False


def _has_substantial_article_text(text: str) -> bool:
    return len(_clean_text(text)) >= 400


def _extract_images_from_html(soup: BeautifulSoup, base_url: str) -> List[str]:
    images: List[str] = []
    for img in soup.find_all("img"):
        src = img.get("src") or img.get("data-src") or img.get("data-original")
        if not src:
            srcset = img.get("srcset")
            if srcset:
                parts = [
                    p.strip().split(" ")[0] for p in srcset.split(",") if p.strip()
                ]
                if parts:
                    src = parts[-1]
        if src:
            images.append(_resolve_url(base_url, src))
    return images


def _image_detection_info(url: str, text: str, image_urls: List[str]) -> Dict[str, Any]:
    image_patterns = [
        r"reddit\.com/r/.+/comments/",
        r"pic\.twitter\.com",
        r"pbs\.twimg\.com",
        r"i\.redd\.it",
        r"preview\.redd\.it",
        r"imgur\.com",
        r"\.(jpg|jpeg|png|gif|webp|svg)",
        r"redditmedia\.com",
        r"redditstatic\.com",
        r"external-preview\.redd\.it",
        r"images\.redd\.it",
        r"media\.redd\.it",
    ]
    url_has_images = any(re.search(p, url, re.IGNORECASE) for p in image_patterns)
    text_has_images = any(
        re.search(p, text or "", re.IGNORECASE) for p in image_patterns
    )
    image_detected = bool(image_urls) or url_has_images or text_has_images
    message = ""
    if image_detected and not image_urls:
        message = (
            "Images detected in this post, but they cannot be accessed directly from the URL. "
            "Please provide a screenshot of the image for visual fact-checking."
        )
    return {
        "has_images": bool(image_urls),
        "image_detected": image_detected,
        "message": message,
    }


def _build_reddit_json_url(url: str) -> str:
    parsed = urlparse(url)
    path = parsed.path.rstrip("/")
    if not path.endswith(".json"):
        path += ".json"
    return urlunparse(parsed._replace(path=path, query=urlencode({"raw_json": "1"})))


def _reddit_post_id(url: str) -> Optional[str]:
    match = re.search(r"/comments/([a-z0-9]+)/", urlparse(url).path, flags=re.I)
    return match.group(1) if match else None


def _reddit_request_candidates(url: str) -> List[str]:
    parsed = urlparse(url)
    path = parsed.path.rstrip("/")
    candidates = [_build_reddit_json_url(url)]
    if path:
        candidates.append(
            urlunparse(
                parsed._replace(
                    netloc="api.reddit.com",
                    path=path,
                    query=urlencode({"raw_json": "1"}),
                )
            )
        )
    post_id = _reddit_post_id(url)
    if post_id:
        candidates.append(f"https://www.reddit.com/by_id/t3_{post_id}.json?raw_json=1")
        candidates.append(f"https://api.reddit.com/by_id/t3_{post_id}?raw_json=1")
    return _dedupe(candidates)


def _reddit_old_url(url: str) -> str:
    parsed = urlparse(url)
    return urlunparse(parsed._replace(netloc="old.reddit.com", query="", fragment=""))


def _reddit_post_from_json(data: Any) -> Optional[Dict[str, Any]]:
    try:
        if isinstance(data, list):
            return data[0]["data"]["children"][0]["data"]
        if isinstance(data, dict):
            children = data.get("data", {}).get("children", [])
            if children:
                return children[0].get("data")
    except Exception:
        return None
    return None


def _extract_reddit_json(url: str) -> Optional[Dict[str, Any]]:
    headers = {
        **BROWSER_HEADERS,
        "User-Agent": "Verity/1.0 by u/ad_unboxthetech",
        "Accept": "application/json,text/html;q=0.9,*/*;q=0.8",
    }
    for json_url in _reddit_request_candidates(url):
        try:
            resp = requests.get(json_url, headers=headers, timeout=10)
            if resp.status_code != 200:
                continue
            post = _reddit_post_from_json(resp.json())
            if not post:
                continue
            title = post.get("title", "")
            body = post.get("selftext", "")
            text = _clean_text(f"{title} {body}")
            images: List[str] = []
            if post.get("url_overridden_by_dest") and _is_image_like(
                post["url_overridden_by_dest"]
            ):
                images.append(post["url_overridden_by_dest"])
            preview = post.get("preview", {}).get("images", [])
            for img in preview:
                source = img.get("source", {}).get("url")
                if source:
                    images.append(source.replace("&amp;", "&"))
                for resolution in img.get("resolutions", []) or []:
                    url_value = resolution.get("url")
                    if url_value:
                        images.append(url_value.replace("&amp;", "&"))
            media_meta = post.get("media_metadata") or {}
            for media in media_meta.values():
                if media.get("e") == "Image" and media.get("s"):
                    src = media["s"].get("u") or media["s"].get("gif")
                    if src:
                        images.append(src.replace("&amp;", "&"))
            return {"text": text, "title": title, "images": _dedupe(images)}
        except Exception:
            continue
    return None


def _extract_reddit_old_html(url: str) -> Optional[Dict[str, Any]]:
    try:
        post_id = _reddit_post_id(url)
        resp = requests.get(_reddit_old_url(url), headers=BROWSER_HEADERS, timeout=10)
        if resp.status_code != 200:
            return None
        soup = BeautifulSoup(resp.text, "lxml")
        thing = soup.find(attrs={"data-fullname": f"t3_{post_id}"}) if post_id else None
        if thing is None:
            thing = soup.find(
                "div", class_=lambda value: value and "thing" in value.split()
            )
        if thing is None:
            return None

        title_node = thing.find(
            "a", class_=lambda value: value and "title" in value.split()
        )
        title = title_node.get_text(" ", strip=True) if title_node else ""
        body_node = soup.find(
            "div", class_=lambda value: value and "usertext-body" in value.split()
        )
        body = body_node.get_text(" ", strip=True) if body_node else ""
        text = _clean_text(f"{title} {body}")
        images: List[str] = []

        for attr in ["data-url", "data-media-url"]:
            value = thing.get(attr)
            if value and _is_image_like(value):
                images.append(value)
        for link in thing.find_all("a"):
            href = link.get("href")
            if href and _is_image_like(href):
                images.append(_resolve_url(resp.url, href))
        for img in thing.find_all("img"):
            src = img.get("src")
            if src:
                images.append(_resolve_url(resp.url, src))

        if not text and not images:
            return None
        return {
            "text": text,
            "title": title,
            "images": _dedupe([img for img in images if img]),
        }
    except Exception:
        return None


def _extract_reddit_unfurled(url: str) -> Optional[Dict[str, Any]]:
    try:
        resp = requests.get(
            "https://api.microlink.io/",
            params={"url": url},
            headers=DEFAULT_HEADERS,
            timeout=12,
        )
        if resp.status_code != 200:
            return None
        data = resp.json().get("data") or {}
        title = data.get("title") or ""
        description = data.get("description") or ""
        images = []
        image = data.get("image") or {}
        if isinstance(image, dict) and image.get("url"):
            images.append(image["url"])
        if not title and not description and not images:
            return None
        return {
            "text": _clean_text(f"{title} {description}"),
            "title": title,
            "images": images,
        }
    except Exception:
        return None


def _extract_twitter(url: str) -> Optional[Dict[str, Any]]:
    match = re.search(r"/status/(\d+)", url)
    if not match:
        return None
    tweet_id = match.group(1)

    def _clean_media_url(media_url: Optional[str]) -> Optional[str]:
        if not media_url:
            return None
        # Prefer full-size images from pbs.twimg.com
        if "pbs.twimg.com" in media_url and "?" not in media_url:
            return f"{media_url}?format=jpg&name=orig"
        return media_url

    def _pick_screen_name(data: Dict[str, Any]) -> Optional[str]:
        if isinstance(data.get("user"), dict) and data["user"].get("screen_name"):
            return data["user"]["screen_name"]
        try:
            core = data.get("core", {})
            user = core.get("user_results", {}).get("result", {})
            legacy = user.get("legacy", {})
            return legacy.get("screen_name")
        except Exception:
            return None

    def _pick_text(data: Dict[str, Any]) -> str:
        text = data.get("text") or data.get("full_text") or ""
        if text:
            return text
        note = None
        if isinstance(data.get("note_tweet"), dict):
            note = data["note_tweet"].get("text")
        if not note:
            note = data.get("note_tweet_results", {}).get("result", {}).get("text")
        return note or ""

    def _sanitize_twitter_text(text: str) -> str:
        text = _clean_text(text or "")
        # oEmbed often appends author/date after an em dash.
        if " — " in text:
            text = text.split(" — ", 1)[0].strip()
        text = re.sub(r"\s*https?://t\.co/\w+\s*$", "", text, flags=re.I)
        text = re.sub(r"\s*pic\.twitter\.com/\w+\s*$", "", text, flags=re.I)
        return _clean_text(text)

    best_text = ""
    best_title = "Twitter/X post"
    images: List[str] = []

    def _merge_candidate(text: str, title: str, candidate_images: List[str]) -> None:
        nonlocal best_text, best_title, images
        text = _sanitize_twitter_text(text)
        if text and not best_text:
            best_text = text
        if title and best_title == "Twitter/X post":
            best_title = title
        for media_url in candidate_images:
            cleaned = _clean_media_url(media_url)
            if cleaned:
                images.append(cleaned)
        images = _dedupe(images)

    def _fetch_syndication_result() -> Optional[Tuple[str, str, List[str]]]:
        try:
            resp = requests.get(
                "https://cdn.syndication.twimg.com/tweet-result",
                params={"id": tweet_id, "lang": "en"},
                headers=DEFAULT_HEADERS,
                timeout=5,
            )
            if resp.status_code != 200:
                return None
            data = resp.json()
            text = _pick_text(data)
            screen_name = _pick_screen_name(data)
            title = f"Post by @{screen_name}" if screen_name else "Twitter/X post"
            candidate_images: List[str] = []
            for media in data.get("mediaDetails", []) or []:
                media_type = (media.get("type") or "").lower()
                if media_type in {"photo", "image"}:
                    media_url = media.get("media_url_https") or media.get("media_url")
                    if media_url:
                        candidate_images.append(media_url)
                elif media_type in {"video", "animated_gif"}:
                    preview = (
                        media.get("media_url_https")
                        or media.get("media_url")
                        or media.get("preview_image_url")
                    )
                    if preview:
                        candidate_images.append(preview)
            if not candidate_images:
                for photo in data.get("photos", []) or []:
                    if photo.get("url"):
                        candidate_images.append(photo.get("url"))
            if not candidate_images and isinstance(data.get("extended_entities"), dict):
                for media in data["extended_entities"].get("media", []) or []:
                    media_url = media.get("media_url_https") or media.get("media_url")
                    if media_url:
                        candidate_images.append(media_url)
            return text, title, candidate_images
        except Exception:
            return None

    def _fetch_syndication_widget() -> Optional[Tuple[str, str, List[str]]]:
        try:
            resp = requests.get(
                "https://cdn.syndication.twimg.com/widgets/tweet",
                params={"id": tweet_id, "lang": "en"},
                headers=DEFAULT_HEADERS,
                timeout=5,
            )
            if resp.status_code != 200:
                return None
            data = resp.json()
            text = data.get("text") or data.get("full_text") or ""
            user = data.get("user") or {}
            title = (
                f"Post by @{user.get('screen_name', 'user')}"
                if user
                else "Twitter/X post"
            )
            candidate_images: List[str] = []
            for photo in data.get("photos", []) or []:
                if photo.get("url"):
                    candidate_images.append(photo.get("url"))
            if data.get("video") and data["video"].get("poster"):
                candidate_images.append(data["video"]["poster"])
            return text, title, candidate_images
        except Exception:
            return None

    def _fetch_proxy() -> Optional[Tuple[str, str, List[str]]]:
        proxy = _extract_twitter_via_proxy(url)
        if not proxy:
            return None
        return (
            proxy.get("text", ""),
            proxy.get("title", "Twitter/X post"),
            proxy.get("images", []),
        )

    def _fetch_oembed() -> Optional[Tuple[str, str, List[str]]]:
        try:
            oembed = requests.get(
                "https://publish.twitter.com/oembed",
                params={"url": url},
                headers=DEFAULT_HEADERS,
                timeout=5,
            )
            if oembed.status_code != 200:
                return None
            data = oembed.json()
            html = data.get("html", "")
            text = (
                BeautifulSoup(html, "lxml").get_text(" ", strip=True)
                if html
                else data.get("title", "")
            )
            return text, data.get("author_name") or "Twitter/X post", []
        except Exception:
            return None

    # Fetch all X extraction endpoints in parallel and return early once both
    # text and image URLs are available (fxtwitter typically wins in ~300ms).
    executor = ThreadPoolExecutor(max_workers=4)
    try:
        future_order = [
            executor.submit(_fetch_syndication_result),
            executor.submit(_fetch_syndication_widget),
            executor.submit(_fetch_proxy),
            executor.submit(_fetch_oembed),
        ]
        results_by_future: Dict[Any, Optional[Tuple[str, str, List[str]]]] = {}
        for future in as_completed(future_order):
            try:
                candidate = future.result()
            except Exception:
                candidate = None
            results_by_future[future] = candidate
            if candidate:
                _merge_candidate(*candidate)
                if best_text and images:
                    break
        # Apply preferred merge ordering when multiple endpoints finished.
        if best_text or images:
            ordered_text = ""
            ordered_title = "Twitter/X post"
            ordered_images: List[str] = []
            for future in future_order:
                cand = results_by_future.get(future)
                if not cand:
                    continue
                c_text, c_title, c_images = cand
                c_text = _sanitize_twitter_text(c_text)
                if c_text and not ordered_text:
                    ordered_text = c_text
                if c_title and ordered_title == "Twitter/X post":
                    ordered_title = c_title
                for media_url in c_images:
                    cleaned = _clean_media_url(media_url)
                    if cleaned:
                        ordered_images.append(cleaned)
            best_text = ordered_text or best_text
            best_title = ordered_title if ordered_title != "Twitter/X post" else best_title
            images = _dedupe(ordered_images or images)
    finally:
        executor.shutdown(wait=False, cancel_futures=True)

    if best_text or images:
        return {"text": best_text, "title": best_title, "images": images}

    return None


def _extract_twitter_media_from_jina(url: str) -> List[str]:
    """Best-effort media URL extraction from Jina text for X posts."""
    try:
        jina_text = _fetch_jina_text(url)
        if not jina_text:
            return []
        media_urls = re.findall(r"https?://pbs\.twimg\.com/[^\s)\]}\"']+", jina_text)
        cleaned = []
        for u in media_urls:
            if "pbs.twimg.com" in u and "?" not in u:
                u = f"{u}?format=jpg&name=orig"
            cleaned.append(u)
        return _dedupe(cleaned)
    except Exception:
        return []


def _extract_twitter_via_proxy(url: str) -> Optional[Dict[str, Any]]:
    """Fallback to a public X proxy that exposes media URLs."""
    match = re.search(r"/status/(\d+)", url)
    if not match:
        return None
    tweet_id = match.group(1)
    try:
        proxy_url = f"https://api.fxtwitter.com/i/status/{tweet_id}"
        resp = requests.get(proxy_url, headers=DEFAULT_HEADERS, timeout=5)
        if resp.status_code != 200:
            return None
        data = resp.json()
        tweet = data.get("tweet") or {}
        text = tweet.get("text") or tweet.get("raw_text", {}).get("text") or ""
        author = tweet.get("author") or {}
        title = (
            f"Post by @{author.get('screen_name')}"
            if author.get("screen_name")
            else "Twitter/X post"
        )
        images = []
        media = tweet.get("media") or {}
        for photo in media.get("photos", []) or []:
            if photo.get("url"):
                images.append(photo["url"])
        for item in media.get("all", []) or []:
            if item.get("type") == "photo" and item.get("url"):
                images.append(item["url"])
        return {"text": text, "title": title, "images": _dedupe(images)}
    except Exception:
        return None


def _extract_reddit(url: str) -> Optional[Dict[str, Any]]:
    return (
        _extract_reddit_json(url)
        or _extract_reddit_old_html(url)
        or _extract_reddit_unfurled(url)
    )


def _extract_oembed(url: str, endpoint: str) -> Optional[Dict[str, Any]]:
    try:
        resp = requests.get(
            endpoint,
            params={"url": url, "format": "json"},
            headers=DEFAULT_HEADERS,
            timeout=10,
        )
        if resp.status_code != 200:
            return None
        data = resp.json()
        text = data.get("title") or data.get("author_name") or ""
        images = []
        thumb = data.get("thumbnail_url")
        if thumb:
            images.append(thumb)
        return {"text": text, "title": data.get("title") or "", "images": images}
    except Exception:
        return None


def extract_content_from_url(url: str) -> Dict[str, Any]:
    url = normalize_url(url)
    if not is_valid_url(url):
        raise ValueError("Invalid URL. Only http(s) URLs are supported.")

    if _is_image_like(url):
        return {
            "text": "",
            "title": "",
            "image_urls": [url],
            "image_detection_info": _image_detection_info(url, "", [url]),
        }

    platform = _detect_platform(url)
    extracted: Optional[Dict[str, Any]] = None

    if platform == "twitter":
        extracted = _extract_twitter(url)
    elif platform == "reddit":
        extracted = _extract_reddit(url)
    elif platform == "tiktok":
        extracted = _extract_oembed(url, "https://www.tiktok.com/oembed")
    elif platform == "youtube":
        extracted = _extract_oembed(url, "https://www.youtube.com/oembed")

    text_content = ""
    title = ""
    image_urls: List[str] = []
    known_image_urls: List[str] = []
    prefer_extracted = False

    if extracted:
        text_content = extracted.get("text", "") or ""
        title = extracted.get("title", "") or ""
        image_urls.extend(extracted.get("images", []) or [])
        if _has_post_adapter(platform) and (text_content or image_urls):
            prefer_extracted = True
    if platform == "twitter":
        # Avoid generic HTML/Jina fallbacks for X posts to prevent unrelated content.
        prefer_extracted = True

    html = ""
    body_text = ""
    content_type = ""
    final_url = url

    if not prefer_extracted and (not text_content or len(text_content.strip()) < 80):
        try:
            html, final_url, content_type = _fetch_html(url)
        except Exception:
            html = ""

    if html:
        soup = BeautifulSoup(html, "lxml")
        meta_title, meta_desc = _extract_meta_text(soup)
        title = title or meta_title

        jsonld_items = _extract_jsonld(soup)
        jsonld_text = _extract_jsonld_text(jsonld_items)

        body_text = _extract_body_text(html)
        if not prefer_extracted and (
            not text_content or len(text_content.strip()) < 80
        ):
            if not _looks_blocked(body_text):
                text_content = body_text
            elif jsonld_text:
                text_content = jsonld_text
            elif meta_desc:
                text_content = meta_desc

        image_urls.extend(_extract_meta_images(soup, final_url))
        image_urls.extend(_extract_jsonld_images(jsonld_items))
        image_urls.extend(_extract_images_from_html(soup, final_url))
    elif _is_image_content_type(content_type):
        image_urls.append(final_url)
        known_image_urls.append(final_url)

    text_content = _clean_text(text_content)

    if not text_content and title and platform != "twitter":
        text_content = title

    if not prefer_extracted and (_looks_blocked(text_content) or not text_content):
        jina_text = _fetch_jina_text(url)
        if jina_text:
            text_content = jina_text
        elif (
            body_text
            and len(body_text) >= 80
            and len(body_text) > len(text_content)
            and not _has_blocked_markers_or_noise(body_text)
        ):
            text_content = body_text

    if platform == "twitter" and not image_urls:
        image_urls.extend(_extract_twitter_media_from_jina(url))

    text_content = _truncate(text_content, MAX_TEXT_CHARS)

    image_urls = _filter_image_urls(image_urls, known_image_urls)

    image_detection_info = _image_detection_info(url, text_content, image_urls)

    return {
        "text": text_content or "",
        "title": title or "",
        "image_urls": image_urls[:10],
        "image_detection_info": image_detection_info,
    }


class FactChecker:
    _is_real_fact_checker = True

    def __init__(
        self, api_key: Optional[str] = None, groq_api_key: Optional[str] = None
    ):
        # Gemini key (fallback provider)
        resolved_gemini = (
            api_key
            or _get_env_var_insensitive("GEMINI_API_KEY")
            or GEMINI_API_KEY
            or _get_env_var_insensitive("GOOGLE_API_KEY")
            or ""
        )
        self.gemini_api_key = resolved_gemini.strip()

        # Groq key (primary provider — higher RPM, dedicated LPU hardware)
        resolved_groq = (
            groq_api_key
            or _get_env_var_insensitive("GROQ_API_KEY")
            or GROQ_API_KEY
            or ""
        )
        self.groq_api_key = resolved_groq.strip()

        # At least one provider must be configured
        if not self.gemini_api_key and not self.groq_api_key:
            raise ValueError(
                "No API key configured. Set GROQ_API_KEY and/or GEMINI_API_KEY."
            )

        # Keep legacy attribute for compatibility with _analyze_single_image_url
        self.api_key = self.gemini_api_key or self.groq_api_key

        self.headers = {
            "Content-Type": "application/json",
        }
        self.last_image_error = ""
        self.last_text_error = ""

    @staticmethod
    def _translate_messages_to_contents(
        messages: List[Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        """Convert OpenAI-style messages to native Gemini 'contents' format."""
        contents = []
        for msg in messages:
            role = "user" if msg.get("role") in ("user", "system") else "model"
            content = msg.get("content", "")
            if isinstance(content, str):
                contents.append({"role": role, "parts": [{"text": content}]})
            elif isinstance(content, list):
                parts = []
                for item in content:
                    if isinstance(item, dict):
                        if item.get("type") == "text":
                            parts.append({"text": item.get("text", "")})
                        elif item.get("type") == "image_url":
                            image_url = item.get("image_url", {}).get("url", "")
                            if image_url.startswith("data:"):
                                # Parse data URL: data:mime;base64,DATA
                                match = re.match(
                                    r"data:([^;]+);base64,(.+)", image_url, re.DOTALL
                                )
                                if match:
                                    mime_type = match.group(1)
                                    b64_data = match.group(2)
                                    parts.append(
                                        {
                                            "inline_data": {
                                                "mime_type": mime_type,
                                                "data": b64_data,
                                            }
                                        }
                                    )
                            else:
                                # Remote URL — use file_data for Gemini
                                mime_type = "image/jpeg"
                                if image_url.lower().endswith(".png"):
                                    mime_type = "image/png"
                                elif image_url.lower().endswith(".gif"):
                                    mime_type = "image/gif"
                                elif image_url.lower().endswith(".webp"):
                                    mime_type = "image/webp"
                                parts.append(
                                    {
                                        "file_data": {
                                            "mime_type": mime_type,
                                            "file_uri": image_url,
                                        }
                                    }
                                )
                if parts:
                    contents.append({"role": role, "parts": parts})
        return contents

    @staticmethod
    def _translate_native_response(body: str) -> str:
        """Convert native Gemini response to OpenAI-compatible format for downstream parsing."""
        try:
            data = json.loads(body)
            candidates = data.get("candidates", [])
            if not candidates:
                return body
            content = candidates[0].get("content", {})
            parts = content.get("parts", [])
            text = "".join(p.get("text", "") for p in parts if isinstance(p, dict))
            grounding_sources = _extract_grounding_sources(data)
            # Return in OpenAI-compatible format so all downstream parsing works unchanged
            return json.dumps(
                {
                    "choices": [{"message": {"role": "assistant", "content": text}}],
                    "grounding_sources": grounding_sources,
                }
            )
        except Exception:
            return body

    def _post_gemini(
        self, payload: Dict[str, Any], retries: int = GEMINI_RETRY_ATTEMPTS
    ) -> Optional[GeminiResponse]:
        """Call native Gemini API with retry and model fallback on ANY non-200."""
        last_response: Optional[GeminiResponse] = None
        last_error: Optional[str] = None
        models = _models_for_payload(payload)

        # Translate OpenAI-style messages to native Gemini contents
        messages = payload.get("messages", [])
        contents = self._translate_messages_to_contents(messages)

        use_search = bool(payload.get("use_web_search"))

        # Build generation config
        # CRITICAL: Gemini does NOT support response_mime_type together with tools
        # (googleSearch). When search is enabled, we ask for JSON in the prompt instead.
        generation_config: Dict[str, Any] = {}
        if (
            payload.get("response_format", {}).get("type") == "json_object"
            and not use_search
        ):
            generation_config["response_mime_type"] = "application/json"
        # Disable thinking on 2.5+ models for speed — we don't need reasoning traces
        # (thinkingConfig is silently ignored by models that don't support it)

        for model_index, model in enumerate(models):
            api_url = (
                f"{GEMINI_URL_BASE}/{model}:generateContent?key={self.gemini_api_key}"
            )
            native_payload = {"contents": contents}
            if generation_config:
                native_payload["generationConfig"] = generation_config
            if use_search:
                native_payload["tools"] = [{"googleSearch": {}}]
            encoded_payload = json.dumps(native_payload).encode("utf-8")
            model_failed = False
            for attempt in range(retries):
                try:
                    req = urllib_request.Request(
                        api_url,
                        data=encoded_payload,
                        headers=self.headers,
                        method="POST",
                    )
                    with urllib_request.urlopen(
                        req, timeout=UPSTREAM_TIMEOUT_SECONDS
                    ) as upstream:
                        body = upstream.read().decode("utf-8", errors="replace")
                        status_code = int(getattr(upstream, "status", 200))
                        # Translate native response to OpenAI-compatible format
                        translated_body = self._translate_native_response(body)
                        response = GeminiResponse(
                            status_code=status_code,
                            body=translated_body,
                            headers=dict(upstream.headers),
                        )
                except urllib_error.HTTPError as err:
                    body = ""
                    try:
                        body = err.read().decode("utf-8", errors="replace")
                    except Exception:
                        body = ""
                    response = GeminiResponse(
                        status_code=int(err.code),
                        body=body,
                        headers=dict(err.headers or {}),
                    )
                except Exception as err:
                    last_error = f"{type(err).__name__}: {err}"
                    response = None

                if response is not None:
                    last_response = response
                    if response.status_code == 200:
                        return response
                    # Non-transient errors (400, 403, 404, etc.) → try next model immediately
                    if response.status_code not in GEMINI_TRANSIENT_STATUS_CODES:
                        model_failed = True
                        break
                    # Transient error (429, 5xx) with more models available → try next model
                    if model_index < len(models) - 1:
                        model_failed = True
                        break
                if attempt < retries - 1:
                    retry_after = _retry_after_seconds(last_response)
                    delay = (
                        retry_after
                        if retry_after is not None
                        else _retry_delay_seconds(attempt)
                    )
                    delay = min(delay, MAX_GEMINI_RETRY_DELAY_SECONDS)
                    time.sleep(delay)
            if model_failed and model_index < len(models) - 1:
                # Brief pause before trying next model
                time.sleep(1.0)
                continue
        if last_response is None and last_error:
            return GeminiResponse(status_code=0, body=json.dumps({"error": last_error}))
        return last_response

    def _post_groq(
        self,
        payload: Dict[str, Any],
        retries: int = GEMINI_RETRY_ATTEMPTS,
        use_vision: bool = False,
    ) -> Optional[GeminiResponse]:
        """Call Groq API (OpenAI-compatible) with retry and model fallback."""
        if not self.groq_api_key:
            return None

        last_response: Optional[GeminiResponse] = None
        last_error: Optional[str] = None

        # Select models based on whether vision is needed
        if use_vision:
            models = [GROQ_VISION_MODEL]
        else:
            models = [GROQ_TEXT_MODEL, GROQ_FALLBACK_TEXT_MODEL]

        for model_index, model in enumerate(models):
            groq_payload: Dict[str, Any] = {
                "model": model,
                "messages": payload.get("messages", []),
            }
            # Groq supports response_format for JSON mode
            if payload.get("response_format", {}).get("type") == "json_object":
                groq_payload["response_format"] = {"type": "json_object"}
                if model == GROQ_VISION_MODEL:
                    # Qwen 3.8 requires a non-raw reasoning format with JSON mode.
                    groq_payload["reasoning_format"] = "hidden"

            encoded = json.dumps(groq_payload).encode("utf-8")
            headers = {
                "Content-Type": "application/json",
                "Accept": "application/json",
                "User-Agent": "Verity/1.0 (+https://veritycheck.vercel.app)",
                "Authorization": f"Bearer {self.groq_api_key}",
            }
            model_failed = False
            retried_without_json_mode = False
            attempt = 0
            while attempt < retries:
                try:
                    req = urllib_request.Request(
                        GROQ_URL_BASE,
                        data=encoded,
                        headers=headers,
                        method="POST",
                    )
                    with urllib_request.urlopen(
                        req, timeout=UPSTREAM_TIMEOUT_SECONDS
                    ) as upstream:
                        body = upstream.read().decode("utf-8", errors="replace")
                        status_code = int(getattr(upstream, "status", 200))
                        # Groq responses are already in OpenAI format — no translation needed
                        response = GeminiResponse(
                            status_code=status_code,
                            body=body,
                            headers=dict(upstream.headers),
                        )
                except urllib_error.HTTPError as err:
                    body = ""
                    try:
                        body = err.read().decode("utf-8", errors="replace")
                    except Exception:
                        body = ""
                    response = GeminiResponse(
                        status_code=int(err.code),
                        body=body,
                        headers=dict(err.headers or {}),
                    )
                except Exception as err:
                    last_error = f"{type(err).__name__}: {err}"
                    response = None

                if response is not None:
                    last_response = response
                    if response.status_code == 200:
                        return response
                    if response.status_code not in GEMINI_TRANSIENT_STATUS_CODES:
                        if _should_retry_groq_vision_response(response, model):
                            attempt += 1
                            continue
                        if (
                            not retried_without_json_mode
                            and groq_payload.get("response_format")
                            and _is_groq_json_validation_error(response)
                        ):
                            # Retry once without strict JSON mode so _try_parse_json_block
                            # can handle fenced JSON or empty-claim responses from Qwen.
                            retried_without_json_mode = True
                            groq_payload.pop("response_format", None)
                            encoded = json.dumps(groq_payload).encode("utf-8")
                            continue
                        model_failed = True
                        break
                    if model_index < len(models) - 1:
                        model_failed = True
                        break
                if attempt < retries - 1:
                    retry_after = _retry_after_seconds(last_response)
                    delay = (
                        retry_after
                        if retry_after is not None
                        else _retry_delay_seconds(attempt)
                    )
                    delay = min(delay, MAX_GEMINI_RETRY_DELAY_SECONDS)
                    time.sleep(delay)
                attempt += 1
            if model_failed and model_index < len(models) - 1:
                time.sleep(0.5)
                continue

        if last_response is None and last_error:
            return GeminiResponse(status_code=0, body=json.dumps({"error": last_error}))
        return last_response

    def _has_vision_content(self, payload: Dict[str, Any]) -> bool:
        """Check if payload contains image content (vision request)."""
        for msg in payload.get("messages", []):
            content = msg.get("content", "")
            if isinstance(content, list):
                for item in content:
                    if isinstance(item, dict) and item.get("type") == "image_url":
                        return True
        return False

    def _post_api(self, payload: Dict[str, Any]) -> Optional[GeminiResponse]:
        """Unified API call with smart provider routing.

        Image requests prefer Groq's configured vision model. The resulting
        claims are refined with web evidence later in the fact-check flow.

        For text requests that need web search, Gemini is preferred because it
        supports Google Search grounding.

        For non-search calls, Groq is preferred because:
        - Higher free-tier RPM (30-60 vs 15)
        - Dedicated LPU hardware (fewer 503 "high demand" errors)
        - OpenAI-compatible format (simpler, no translation needed)
        """
        use_vision = self._has_vision_content(payload)
        use_search = bool(payload.get("use_web_search"))
        groq_response: Optional[GeminiResponse] = None

        # Keep image analysis on the dedicated vision model. Gemini's grounded
        # JSON generation can reject complex screenshots before analysis starts.
        if use_vision and self.groq_api_key:
            groq_payload = {k: v for k, v in payload.items() if k != "use_web_search"}
            groq_response = self._post_groq(groq_payload, use_vision=True)
            if groq_response is not None and groq_response.status_code == 200:
                return groq_response

        # When web search is requested, prefer Gemini (Google Search grounding)
        if use_search and self.gemini_api_key:
            gemini_response = self._post_gemini(payload)
            if gemini_response is not None and gemini_response.status_code == 200:
                return gemini_response
            # Gemini failed — fall through to Groq as last resort

        if self.groq_api_key and not use_vision:
            # Strip use_web_search from Groq payloads (not supported)
            groq_payload = {k: v for k, v in payload.items() if k != "use_web_search"}
            groq_response = self._post_groq(groq_payload, use_vision=use_vision)
            if groq_response is not None and groq_response.status_code == 200:
                return groq_response

        # For non-search calls, try Gemini as fallback
        if not use_search and self.gemini_api_key:
            gemini_response = self._post_gemini(payload)
            if gemini_response is not None:
                return gemini_response

        return groq_response if self.groq_api_key else None

    def _rate_limit_pause(self):
        """Brief pause between API calls to respect free-tier RPM limits."""
        delay = (
            GROQ_INTER_REQUEST_DELAY
            if self.groq_api_key
            else GEMINI_INTER_REQUEST_DELAY
        )
        time.sleep(delay)

    def extract_claims(self, text: str, max_claims: int = MAX_CLAIMS) -> List[str]:
        if not text:
            return []
        clipped = _truncate(text, 6000)
        current_date = datetime.date.today().isoformat()
        prompt = (
            f"Today's date is {current_date}. "
            "Extract up to {max_claims} factual claims EXPLICITLY stated in this text. "
            "The text might be an article, a short statement, a question, or a rumor. "
            "If it's a short statement or a direct claim, extract it directly. "
            "Do not infer, assume, or use outside knowledge. "
            "Do not generate claims about people/entities unless directly asserted in the text. "
            "CRITICAL: Preserve the EXACT original wording of all names, entities, and proper nouns from the text. "
            "Never truncate or split multi-word names (e.g., 'Claude Monet' must stay 'Claude Monet', not become 'Claude'). "
            "Return ONLY a numbered list. If there are absolutely no factual claims or premises, reply with EXACTLY 'NONE'.\n\n"
            "Text: {text}"
        ).format(max_claims=max_claims, text=clipped)

        payload = {
            "model": GEMINI_PRIMARY_MODEL,
            "messages": [{"role": "user", "content": prompt}],
        }
        response = self._post_api(payload)
        if response is None or response.status_code != 200:
            return []
        try:
            content = response.json()["choices"][0]["message"]["content"]
        except Exception:
            return []
        normalized = re.sub(r"[\s\.\!\:]+", " ", content.strip().lower()).strip()
        if normalized in {"none", "no claims", "no factual claims"}:
            return []
        claims = []
        for line in content.split("\n"):
            line = line.strip().lstrip("-*")
            if re.match(r"^\d+[\).]", line):
                line = re.sub(r"^\d+[\).]\s*", "", line).strip()
            # Defensive filter in case model returns prose instead of list.
            if line.lower() in {"none", "no claims", "no factual claims"}:
                continue
            if line:
                claims.append(line)
        return claims[:max_claims]

    def fact_check_claim(self, claim: str) -> Dict[str, Any]:
        current_date = datetime.date.today().isoformat()
        prompt = (
            f"Today's date is {current_date}. "
            "Fact-check this claim with high accuracy using web search results. Provide:\n"
            "1. Verdict (TRUE/FALSE/PARTIALLY TRUE/INSUFFICIENT EVIDENCE/UNVERIFIABLE)\n"
            "2. Confidence level (0-100%)\n"
            "3. Brief explanation (2-3 sentences) based ONLY on what you found from searching. "
            "NEVER say 'as of my knowledge cutoff' or 'I do not have information' — you MUST search for current information and base your answer on what you find. "
            "If search results are insufficient, say 'No reliable sources found to confirm or deny this claim.'\n"
            "4. Key sources used as a list of canonical URLs. Each source MUST be a full http(s) URL. "
            "Do not include reference numbers or titles, only URLs.\n\n"
            "For latest/current/today/recent claims, verify freshness carefully and mark INSUFFICIENT EVIDENCE if the available sources are stale or indirect.\n\n"
            "Claim: {claim}\n\n"
            "Format your response as JSON with keys: verdict, confidence, explanation, sources"
        ).format(claim=claim)

        payload = {
            "model": GEMINI_PRIMARY_MODEL,
            "messages": [{"role": "user", "content": prompt}],
            "response_format": {"type": "json_object"},
            "use_web_search": True,
        }
        response = self._post_api(payload)

        if response is None or response.status_code != 200:
            status = response.status_code if response is not None else "no-response"
            error_detail = ""
            if response and response.body:
                parsed = _try_parse_json_block(response.body)
                if isinstance(parsed, dict) and "error" in parsed:
                    if isinstance(parsed["error"], str):
                        error_detail = f"; {parsed['error']}"
                    else:
                        error_detail = f"; {json.dumps(parsed['error'])}"
                elif response.body:
                    error_detail = f"; {response.body[:200]}"
            return {
                "verdict": "ERROR",
                "confidence": 0,
                "explanation": f"Failed to verify claim (upstream status: {status}{error_detail})",
                "sources": [],
            }

        try:
            response_json = response.json()
            content = response_json["choices"][0]["message"]["content"]
            grounding_sources = _clean_sources(
                response_json.get("grounding_sources", [])
            )
        except Exception:
            return {
                "verdict": "ERROR",
                "confidence": 0,
                "explanation": "Upstream returned an unreadable response",
                "sources": [],
            }
        parsed = _try_parse_json_block(content)
        if parsed is not None:
            urls: List[str] = []
            if isinstance(parsed.get("sources"), list):
                for item in parsed["sources"]:
                    if isinstance(item, str) and re.match(
                        r"^https?://", item.strip(), flags=re.I
                    ):
                        urls.append(item.strip())
            if not urls and isinstance(parsed.get("explanation"), str):
                urls = re.findall(
                    r"https?://[^\s)\]}]+", parsed["explanation"], flags=re.I
                )
            parsed["sources"] = _clean_sources(urls, grounding_sources)
            conf_val = parsed.get("confidence", 75)
            if isinstance(conf_val, str):
                conf_val = re.sub(r"[^\d]", "", conf_val)
                conf_val = int(conf_val) if conf_val else 75
            else:
                try:
                    conf_val = int(conf_val)
                except Exception:
                    conf_val = 75
            return {
                "verdict": parsed.get("verdict", "INSUFFICIENT EVIDENCE"),
                "confidence": conf_val,
                "explanation": parsed.get("explanation", "Analysis completed"),
                "sources": parsed.get("sources", []),
            }

        urls = re.findall(r"https?://[^\s)\]}]+", content, flags=re.I)
        return {
            "verdict": "ANALYSIS COMPLETE",
            "confidence": 75,
            "explanation": content,
            "sources": _clean_sources(urls, grounding_sources),
        }

    def fact_check_text_claims(
        self, text: str, max_claims: int = MAX_CLAIMS
    ) -> List[Dict[str, Any]]:
        self.last_text_error = ""
        if not text:
            return []
        clipped = _truncate(text, 7000)
        current_date = datetime.date.today().isoformat()
        prompt = (
            f"Today's date is {current_date}. "
            f"Extract and fact-check up to {max_claims} concrete factual claims from the provided text. "
            "The text might be an article, a short statement, a question, or a rumor. "
            "If it's a short statement or a direct claim, fact-check it directly. "
            "You MUST search the web for current information to verify every claim. "
            "NEVER say 'as of my knowledge cutoff', 'I do not have information beyond', or 'my training data only goes up to'. "
            "You have access to web search — USE IT. Base your explanations ONLY on what you find from searching. "
            "If search results are insufficient for a claim, say 'No reliable sources found to confirm or deny this claim' and mark it INSUFFICIENT EVIDENCE. "
            "For claims involving latest, today, now, current status, recent launches, active applications, prices, elections, legal status, or other time-sensitive facts, treat freshness as essential and prefer the newest directly relevant source. "
            "If sources are old, indirect, or do not establish the current state, mark INSUFFICIENT EVIDENCE or UNVERIFIABLE instead of guessing. "
            "CRITICAL: When extracting claims, preserve the EXACT original wording of ALL names, entities, and proper nouns from the text. "
            "Never truncate, shorten, or split multi-word names. For example, 'Claude Monet' must remain 'Claude Monet' and NOT be shortened to 'Claude'. "
            "'Elon Musk' must NOT become 'Elon'. A claim about one entity must not be confused with a different entity that shares a partial name. "
            "Return ONLY JSON with this exact shape: "
            '{"claims":[{"claim":"...","verdict":"TRUE|FALSE|PARTIALLY TRUE|INSUFFICIENT EVIDENCE|UNVERIFIABLE",'
            '"confidence":85,"explanation":"2-3 sentences based on search results","sources":["https://..."]}]}. '
            "Confidence must be an integer from 1 to 100. "
            "Even if the text is short or conversational, identify the core premise and fact-check it. "
            'Only return {"claims":[]} if absolutely no claim can be derived.\n\n'
            f"Text to analyze: {clipped}"
        )

        payload = {
            "model": GEMINI_PRIMARY_MODEL,
            "messages": [{"role": "user", "content": prompt}],
            "response_format": {"type": "json_object"},
            "use_web_search": True,
        }
        response = self._post_api(payload)
        if response is None or response.status_code != 200:
            error_msg = _extract_error_message(response)
            print(
                f"DEBUG: Gemini API Error ({response.status_code if response else 'None'}): {error_msg}"
            )
            self.last_text_error = error_msg
            return []
        try:
            response_json = response.json()
            content = response_json["choices"][0]["message"]["content"]
            grounding_sources = _clean_sources(
                response_json.get("grounding_sources", [])
            )
        except Exception:
            self.last_text_error = (
                "Upstream returned an unreadable text analysis response"
            )
            return []

        parsed = _try_parse_json_block(content)
        if isinstance(parsed, list):
            claim_items = parsed
        elif isinstance(parsed, dict):
            if isinstance(parsed.get("claims"), list):
                claim_items = parsed["claims"]
            elif isinstance(parsed.get("claims"), dict):
                claim_items = [parsed["claims"]]
            elif (
                parsed.get("claim")
                or parsed.get("verdict")
                or parsed.get("explanation")
            ):
                claim_items = [parsed]
            else:
                claim_items = []
        else:
            fallback_text = _clean_text(content)
            if not fallback_text or fallback_text.lower() in {
                "none",
                "no claims",
                "no factual claims",
            }:
                return []
            urls = re.findall(r"https?://[^\s)\]}]+", content, flags=re.I)
            return [
                {
                    "claim": "Text claim analysis",
                    "result": {
                        "verdict": "ANALYSIS COMPLETE",
                        "confidence": 60,
                        "explanation": fallback_text,
                        "sources": _clean_sources(urls, grounding_sources),
                    },
                }
            ]
        if not isinstance(claim_items, list):
            return []

        results: List[Dict[str, Any]] = []
        for item in claim_items[:max_claims]:
            if not isinstance(item, dict):
                continue
            claim = _clean_text(str(item.get("claim", "")))
            if not claim:
                claim = _clean_text(
                    str(item.get("statement", "") or item.get("text", ""))
                )
            if not claim and item.get("explanation"):
                claim = "Text claim analysis"
            if not claim:
                continue
            results.append(
                {
                    "claim": claim,
                    "result": {
                        "verdict": item.get("verdict", "INSUFFICIENT EVIDENCE"),
                        "confidence": _coerce_confidence(item.get("confidence", 75)),
                        "explanation": item.get("explanation", "Analysis completed"),
                        "sources": _clean_sources(
                            item.get("sources", []), grounding_sources
                        ),
                    },
                }
            )
        return results

    def refine_results_with_web_evidence(
        self,
        results: List[Dict[str, Any]],
        source_urls: Optional[List[str]] = None,
        source_context: str = "",
        source_title: str = "",
    ) -> List[Dict[str, Any]]:
        """Search the public web for each claim and rerank/rewrite verdicts against evidence snippets."""
        self.last_text_error = ""
        claims = [
            _clean_search_query(item.get("claim", ""))
            for item in results[:MAX_WEB_EVIDENCE_CLAIMS]
            if isinstance(item, dict) and item.get("claim")
        ]
        source_urls_by_claim = {
            claim: _clean_sources(source_urls or []) for claim in claims
        }
        evidence_by_claim = _gather_web_evidence_for_claims(
            claims, source_urls_by_claim=source_urls_by_claim
        )
        seeded_source_items = []
        for source_url in _clean_sources(source_urls or []):
            seeded_source_items.append(
                {
                    "url": source_url,
                    "title": source_title or "Original source",
                    "snippet": _truncate(
                        source_context or "Primary source supplied with the claim.",
                        900,
                    ),
                }
            )
        if seeded_source_items:
            for claim in claims:
                evidence_by_claim[claim] = _rank_search_sources(
                    seeded_source_items + evidence_by_claim.get(claim, []),
                    MAX_WEB_EVIDENCE_SOURCES,
                    claim,
                )
        if not any(evidence_by_claim.values()):
            return _enrich_fact_check_results(results)

        def evidence_sources_for(claim: str) -> List[str]:
            evidence = evidence_by_claim.get(_clean_search_query(claim), [])
            return _clean_sources([item.get("url", "") for item in evidence])

        evidence_payload = []
        for item in results[:MAX_WEB_EVIDENCE_CLAIMS]:
            if not isinstance(item, dict) or not item.get("claim"):
                continue
            clean_claim = _clean_search_query(item["claim"])
            evidence = evidence_by_claim.get(clean_claim, [])
            if not evidence:
                continue
            claim_domain = _classify_claim_domain(item["claim"])
            evidence_payload.append(
                {
                    "claim": item["claim"],
                    "claim_domain": claim_domain,
                    "source_policy": _source_policy_for_domain(claim_domain),
                    "current_verdict": item.get("result", {}).get("verdict"),
                    "current_explanation": item.get("result", {}).get("explanation"),
                    "evidence": evidence[:MAX_WEB_EVIDENCE_SOURCES],
                }
            )

        if not evidence_payload:
            return results

        current_date = datetime.date.today().isoformat()
        prompt = (
            f"Today's date is {current_date}. You are a careful fact-checking editor. "
            "Your job is to re-evaluate each claim using the web evidence snippets provided below. "
            "READ EACH EVIDENCE SNIPPET CAREFULLY. The evidence has already been gathered from the web for you. "
            "\n\nRULES FOR VERDICTS:\n"
            "- If ANY reputable or primary source snippet contains information that directly confirms the claim, mark it TRUE. "
            "- If the evidence contradicts the claim, mark FALSE or PARTIALLY TRUE. "
            "- Only mark INSUFFICIENT EVIDENCE if the snippets genuinely do not address the claim at all, or only repeat an unverified social post with zero corroboration. "
            "- Do NOT mark a claim as INSUFFICIENT EVIDENCE or UNVERIFIABLE simply because the event is recent. If reputable news outlets report it, that IS evidence. "
            "\n\nSOURCE EVALUATION:\n"
            "Use source_tier and source_authority_score to weigh evidence. "
            "Primary (government, official org) and reputable (major news outlets) sources are strong evidence. "
            "If a reputable source like sportstar.thehindu.com, espn.com, olympics.com, reuters.com, bbc.com, or newsonair.gov.in reports a fact, treat that as reliable confirmation. "
            "For current announcements, a verified original post or official company/government post can be strong primary evidence. "
            "Check dates carefully and prefer the newest directly relevant source. "
            "\n\nCRITICAL CHECKS:\n"
            "- Verify that each claim accurately represents what was originally stated. "
            "- Watch for partial name matches, stale numbers, and wrong-date evidence. "
            "- If the claim text was incorrectly extracted (names truncated, entities confused), mark it FALSE or UNVERIFIABLE. "
            "- Use only URLs that appear in the evidence list as sources. "
            "\n\nOUTPUT RULES:\n"
            "Write a NEW explanation citing specific evidence from the snippets. "
            "NEVER say 'knowledge cutoff', 'training data', 'I cannot verify', or 'information might not be available'. "
            "State what the evidence shows. For example: 'According to sportstar.thehindu.com, India won 19 medals and finished second.' "
            "Return ONLY JSON with this exact shape: "
            '{"claims":[{"claim":"...","verdict":"TRUE|FALSE|PARTIALLY TRUE|INSUFFICIENT EVIDENCE|UNVERIFIABLE",'
            '"confidence":85,"explanation":"2-3 sentences citing specific evidence from the snippets","sources":["https://..."]}]}. '
            f"\n\nEvidence package: {json.dumps(evidence_payload, ensure_ascii=False)}"
        )
        payload = {
            "model": GEMINI_PRIMARY_MODEL,
            "messages": [{"role": "user", "content": prompt}],
            "response_format": {"type": "json_object"},
            "use_web_search": True,
        }
        response = self._post_api(payload)

        updates: Dict[str, Dict[str, Any]] = {}
        if response is not None and response.status_code == 200:
            try:
                content = response.json()["choices"][0]["message"]["content"]
                parsed = _try_parse_json_block(content)
                claim_items = (
                    parsed.get("claims", []) if isinstance(parsed, dict) else parsed
                )
                if isinstance(claim_items, dict):
                    claim_items = [claim_items]
                if isinstance(claim_items, list):
                    for item in claim_items:
                        if isinstance(item, dict) and item.get("claim"):
                            updates[_claim_key(item["claim"])] = item
            except Exception:
                updates = {}
        elif response is not None:
            self.last_text_error = _extract_error_message(response)

        def _find_best_update(claim_text: str) -> Optional[Dict[str, Any]]:
            """Find the best matching update for a claim, with fuzzy fallback."""
            key = _claim_key(claim_text)
            # Exact match
            if key in updates:
                return updates[key]
            # Fuzzy match: try substring containment and word overlap
            best_match = None
            best_score = 0
            claim_words = set(key.split())
            for update_key, update_val in updates.items():
                # Substring containment (either direction)
                if key in update_key or update_key in key:
                    return update_val
                # Word overlap score
                update_words = set(update_key.split())
                overlap = len(claim_words & update_words)
                total = max(len(claim_words), len(update_words), 1)
                score = overlap / total
                if score > best_score and score >= 0.6:
                    best_score = score
                    best_match = update_val
            return best_match

        refined: List[Dict[str, Any]] = []
        for item in results:
            if (
                not isinstance(item, dict)
                or not item.get("claim")
                or not isinstance(item.get("result"), dict)
            ):
                refined.append(item)
                continue
            update = _find_best_update(item["claim"])
            evidence_sources = evidence_sources_for(item["claim"])
            if update:
                model_sources = _clean_sources(update.get("sources", []))
                item = {
                    "claim": item["claim"],
                    "result": {
                        "verdict": update.get(
                            "verdict",
                            item["result"].get("verdict", "INSUFFICIENT EVIDENCE"),
                        ),
                        "confidence": _coerce_confidence(
                            update.get(
                                "confidence", item["result"].get("confidence", 75)
                            )
                        ),
                        "explanation": update.get(
                            "explanation",
                            item["result"].get("explanation", "Analysis completed"),
                        ),
                        "sources": _dedupe_sources(
                            model_sources + evidence_sources, MAX_WEB_EVIDENCE_SOURCES
                        ),
                    },
                }
            elif evidence_sources and not _clean_sources(
                item["result"].get("sources", [])
            ):
                item["result"]["sources"] = evidence_sources
            refined.append(item)

        # Safety net: detect cases where strong/moderate evidence was gathered
        # but the model still returned INSUFFICIENT EVIDENCE / UNVERIFIABLE.
        # This catches intermittent model failures where evidence clearly
        # supports the claim but the model dismissed it.
        enriched = _enrich_fact_check_results(refined, evidence_by_claim)
        for item in enriched:
            result = item.get("result") if isinstance(item, dict) else None
            if not isinstance(result, dict):
                continue
            verdict = str(result.get("verdict", "")).upper()
            profile = result.get("evidence_profile", {})
            quality = profile.get("quality", "")
            strong_count = profile.get("strong_source_count", 0)

            # If evidence quality is moderate/strong but verdict is weak,
            # the model failed to properly analyze the evidence. Build a
            # corrected explanation from the evidence snippets.
            if verdict in ("INSUFFICIENT EVIDENCE", "UNVERIFIABLE") and quality in (
                "moderate",
                "strong",
            ):
                evidence_items = result.get("evidence", [])
                # Find the best evidence snippets
                best_snippets = []
                has_reputable = False
                for ev in evidence_items:
                    tier = str(ev.get("tier", "")).lower()
                    snippet = str(ev.get("snippet", ""))
                    host = ev.get("host", "")
                    is_rep = tier in ("primary", "reputable", "high")
                    if is_rep and len(snippet) > 50:
                        best_snippets.append((host, snippet[:200], True))
                        has_reputable = True
                    elif len(snippet) > 100:
                        best_snippets.append((host, snippet[:200], False))

                if best_snippets and has_reputable:
                    # Filter and prioritize reputable sources
                    selected_snippets = [b for b in best_snippets if b[2]][:2]

                    # Build explanation from evidence
                    source_desc = "; ".join(
                        f"{host} reports: {snip}..." for host, snip, _ in selected_snippets
                    )
                    result["verdict"] = "TRUE"
                    result["explanation"] = (
                        f"Web evidence from {len(evidence_items)} sources addresses this claim. "
                        f"{source_desc} "
                        "The claim is verified as true based on reports from reputable sources."
                    )
                    result["confidence"] = max(
                        result.get("confidence", 0),
                        80 if quality == "moderate" else 90,
                    )
                    # Re-compute status from updated verdict
                    status, status_label = _status_from_verdict(result["verdict"])
                    result["status"] = status
                    result["status_label"] = status_label

            # Contradiction detector: the model sometimes says FALSE but its
            # own explanation confirms the claim.  E.g. explanation says
            # "China topped the standings with 14 gold medals" but verdict is
            # FALSE.  Detect this by checking whether the claim's key numbers
            # appear in the explanation without negation language.
            if verdict in ("FALSE", "MISLEADING") and quality in (
                "moderate",
                "strong",
            ):
                evidence_items = result.get("evidence", [])
                explanation = str(result.get("explanation", "")).lower()
                claim_text = str(item.get("claim", "")).lower()
                # Strip [Image] prefix for matching
                claim_text = re.sub(r"^\[image\]\s*", "", claim_text)

                has_reputable_ev = any(
                    str(ev.get("tier", "")).lower() in ("primary", "reputable", "high")
                    for ev in evidence_items
                    if isinstance(ev, dict)
                )

                if has_reputable_ev and explanation:
                    # Extract numbers from the claim (e.g. "14" from "14 gold medals")
                    claim_numbers = set(re.findall(r"\b\d+\b", claim_text))
                    explanation_numbers = set(re.findall(r"\b\d+\b", explanation))
                    numbers_confirmed = (
                        claim_numbers and claim_numbers.issubset(explanation_numbers)
                    )

                    # Phrases that indicate the explanation actually contradicts
                    # the claim (legitimate FALSE)
                    contradiction_phrases = [
                        "however",
                        "incorrect",
                        "inaccurate",
                        "not true",
                        "is false",
                        "actually",
                        "does not match",
                        "contradicts",
                        "differs from",
                        "different from",
                        "not confirmed",
                        "no evidence",
                        "cannot confirm",
                        "but the actual",
                        "but in reality",
                        "not accurate",
                        "was not",
                        "did not",
                        "does not",
                        "isn't",
                        "wasn't",
                        "didn't",
                        "rather than",
                        "instead of",
                    ]
                    has_contradiction = any(
                        phrase in explanation for phrase in contradiction_phrases
                    )
                    # Also check for negated claim numbers (e.g. "not 20")
                    if not has_contradiction and claim_numbers:
                        for num in claim_numbers:
                            if re.search(
                                rf"\bnot\s+{re.escape(num)}\b", explanation
                            ):
                                has_contradiction = True
                                break

                    if numbers_confirmed and not has_contradiction:
                        # The model's own explanation confirms the claim but
                        # verdict says FALSE — override.
                        result["verdict"] = "TRUE"
                        result["confidence"] = max(
                            result.get("confidence", 0), 85
                        )
                        status, status_label = _status_from_verdict(
                            result["verdict"]
                        )
                        result["status"] = status
                        result["status_label"] = status_label

        return enriched

    def extract_image_claims(
        self,
        image_url: Optional[str],
        image_data_url: Optional[str],
        max_claims: int = MAX_IMAGE_CLAIMS,
    ) -> List[str]:
        self.last_image_error = ""
        if not image_url and not image_data_url:
            return []
        current_date = datetime.date.today().isoformat()
        messages = [
            {
                "role": "user",
                "content": [
                    {
                        "type": "text",
                        "text": (
                            f"Today's date is {current_date}. "
                            "Analyze this image. It may be a social-media post image, meme, screenshot, chart, news card, headline, or article. "
                            "Focus ONLY on substantive text, numbers, charts, quotes, and statistics visible inside the image. "
                            "CRITICAL: DO NOT just describe what objects or things are in the image (e.g., 'The image displays a flag'). "
                            "Extract the main factual assertions and text-based claims from that content that a third-party could verify. "
                            "Ignore all UI elements, metadata, timestamps, usernames, profile pictures, and engagement metrics (likes/retweets). "
                            "Do NOT extract claims about who posted what or when. "
                            "If the text is short or a single statement, treat it as a claim. "
                            "Return ONLY the claims as a numbered list. If none, respond with 'NONE'."
                        ),
                    }
                ],
            }
        ]
        if image_data_url:
            messages[0]["content"].append(
                {"type": "image_url", "image_url": {"url": image_data_url}}
            )
        else:
            messages[0]["content"].append(
                {"type": "image_url", "image_url": {"url": image_url}}
            )

        payload = {
            "model": GEMINI_PRIMARY_MODEL,
            "messages": messages,
        }
        response = self._post_api(payload)
        if response is None or response.status_code != 200:
            self.last_image_error = _extract_error_message(response)
            return []
        try:
            content = response.json()["choices"][0]["message"]["content"]
        except Exception:
            self.last_image_error = "Upstream returned an unreadable vision response"
            return []
        normalized = content.strip().lower()
        if normalized in {"none", "no claims", "no factual claims"}:
            return []
        claims = []
        for line in content.split("\n"):
            line = line.strip().lstrip("-*")
            if re.match(r"^\d+[\).]", line):
                line = re.sub(r"^\d+[\).]\s*", "", line).strip()
            if re.match(
                r"^(here are|factual claims|claims from the image)\b", line, flags=re.I
            ):
                continue
            if line:
                claims.append(line)
        return claims[:max_claims]

    def fact_check_image_content(
        self,
        image_url: Optional[str],
        image_data_url: Optional[str],
        max_claims: int = MAX_IMAGE_CLAIMS,
    ) -> List[Dict[str, Any]]:
        """Analyze visible image claims and fact-check them in one Gemini call."""
        self.last_image_error = ""
        if not image_url and not image_data_url:
            return []
        current_date = datetime.date.today().isoformat()
        messages = [
            {
                "role": "user",
                "content": [
                    {
                        "type": "text",
                        "text": (
                            f"Today's date is {current_date}. Analyze this image and extract up to {max_claims} substantive factual claims visible in its text, numbers, quotes, charts, or headlines. "
                            "Ignore browser controls, usernames, timestamps, engagement metrics, and visual descriptions. "
                            "Do not invent claims that are not visible in the image. "
                            "Return ONLY JSON with this exact shape: "
                            '{"claims":[{"claim":"...","verdict":"TRUE|FALSE|PARTIALLY TRUE|INSUFFICIENT EVIDENCE|UNVERIFIABLE",'
                            '"confidence":85,"explanation":"brief analysis","sources":[]}]}. '
                            'Return {"claims":[]} only when the image has no factual assertion.'
                        ),
                    }
                ],
            }
        ]
        if image_data_url:
            messages[0]["content"].append(
                {"type": "image_url", "image_url": {"url": image_data_url}}
            )
        else:
            messages[0]["content"].append(
                {"type": "image_url", "image_url": {"url": image_url}}
            )

        payload = {
            "model": GEMINI_PRIMARY_MODEL,
            "messages": messages,
            "response_format": {"type": "json_object"},
            "use_web_search": True,
        }
        response = self._post_api(payload)
        if response is None or response.status_code != 200:
            self.last_image_error = _extract_error_message(response)
            return []
        try:
            response_json = response.json()
            content = response_json["choices"][0]["message"]["content"]
            grounding_sources = _clean_sources(
                response_json.get("grounding_sources", [])
            )
        except Exception:
            self.last_image_error = "Upstream returned an unreadable vision response"
            return []

        parsed = _try_parse_json_block(content)
        if isinstance(parsed, list):
            claim_items = parsed
        elif isinstance(parsed, dict):
            if isinstance(parsed.get("claims"), list):
                claim_items = parsed["claims"]
            elif isinstance(parsed.get("claims"), dict):
                claim_items = [parsed["claims"]]
            elif (
                parsed.get("claim")
                or parsed.get("verdict")
                or parsed.get("explanation")
            ):
                claim_items = [parsed]
            else:
                claim_items = []
        else:
            fallback_text = _clean_text(content)
            if not fallback_text or fallback_text.lower() in {
                "none",
                "no claims",
                "no factual claims",
            }:
                return []
            urls = re.findall(r"https?://[^\s)\]}]+", content, flags=re.I)
            return [
                {
                    "claim": "[Image] Visual claim analysis",
                    "result": {
                        "verdict": "ANALYSIS COMPLETE",
                        "confidence": 60,
                        "explanation": fallback_text,
                        "sources": _clean_sources(urls, grounding_sources),
                    },
                }
            ]
        if not isinstance(claim_items, list):
            return []

        results: List[Dict[str, Any]] = []
        for item in claim_items[:max_claims]:
            if not isinstance(item, dict):
                continue
            claim = _clean_text(str(item.get("claim", "")))
            if not claim:
                claim = _clean_text(
                    str(item.get("statement", "") or item.get("text", ""))
                )
            if not claim and item.get("explanation"):
                claim = "Visual claim analysis"
            if not claim:
                continue
            results.append(
                {
                    "claim": f"[Image] {claim}",
                    "result": {
                        "verdict": item.get("verdict", "INSUFFICIENT EVIDENCE"),
                        "confidence": _coerce_confidence(item.get("confidence", 75)),
                        "explanation": item.get(
                            "explanation", "Visual analysis completed"
                        ),
                        "sources": _clean_sources(
                            item.get("sources", []), grounding_sources
                        ),
                    },
                }
            )
        return results


def _get_checker() -> Tuple[Optional[FactChecker], Optional[str]]:
    try:
        return FactChecker(), None
    except Exception as exc:
        return None, str(exc)


def _resolve_exa_api_key() -> str:
    return (
        _get_env_var_insensitive("EXA_API_KEY") or EXA_API_KEY or ""
    ).strip()


def _resolve_gemini_api_key() -> str:
    return (
        _get_env_var_insensitive("GEMINI_API_KEY")
        or _get_env_var_insensitive("GOOGLE_API_KEY")
        or GEMINI_API_KEY
        or ""
    ).strip()


def _resolve_groq_api_key() -> str:
    return (
        _get_env_var_insensitive("GROQ_API_KEY") or GROQ_API_KEY or ""
    ).strip()


def _detect_news_locale(text: str) -> Tuple[str, str, str]:
    """Return (hl, gl, ceid) for Google News RSS based on script."""
    value = text or ""
    if re.search(r"[\u0980-\u09FF]", value):
        return ("bn-IN", "IN", "IN:bn")
    if re.search(r"[\u0900-\u097F]", value):
        return ("hi-IN", "IN", "IN:hi")
    if re.search(r"[\u0B80-\u0BFF]", value):
        return ("ta-IN", "IN", "IN:ta")
    if re.search(r"[\u0C00-\u0C7F]", value):
        return ("te-IN", "IN", "IN:te")
    if re.search(r"[\u0C80-\u0CFF]", value):
        return ("kn-IN", "IN", "IN:kn")
    if re.search(r"[\u0D00-\u0D7F]", value):
        return ("ml-IN", "IN", "IN:ml")
    if re.search(r"[\u0A80-\u0AFF]", value):
        return ("gu-IN", "IN", "IN:gu")
    if re.search(r"[\u0A00-\u0A7F]", value):
        return ("pa-IN", "IN", "IN:pa")
    return ("en-IN", "IN", "IN:en")


def _has_non_latin_indic_script(text: str) -> bool:
    return bool(re.search(r"[\u0900-\u0D7F]", text or ""))


def _has_non_english_script(text: str) -> bool:
    """Detect scripts where adding an English search query improves global coverage."""
    return bool(
        re.search(
            r"[\u0400-\u04FF\u0590-\u06FF\u0900-\u0DFF\u0E00-\u0E7F"
            r"\u3040-\u30FF\u4E00-\u9FFF\uAC00-\uD7AF]",
            text or "",
        )
    )


def _translate_claim_for_search(claim: str) -> str:
    """Translate a non-English claim into a concise English search query."""
    clean = _clean_text(claim)
    if not clean or not _has_non_english_script(clean):
        return ""
    prompt = (
        "Translate this factual claim into a concise, accurate English search query "
        "preserving all names, places, animals/objects, numbers, and counts. "
        'Return ONLY JSON: {"english_query":"..."}.\n\n'
        f"Claim: {_truncate(clean, 500)}"
    )
    parsed: Optional[Dict[str, Any]] = None
    # Prefer Gemini Flash-Lite for non-English translation accuracy (Indic, Arabic, CJK, etc.).
    if _resolve_gemini_api_key():
        parsed = _call_gemini_fast_json(prompt, timeout=8.0)
    if not (isinstance(parsed, dict) and parsed.get("english_query")) and _resolve_groq_api_key():
        parsed = _call_groq_fast_json(
            prompt,
            reasoning_effort=None,
            timeout=6.0,
            model=GROQ_VISION_MODEL,
            reasoning_format="hidden",
        )
    if isinstance(parsed, dict):
        translated = _clean_search_query(str(parsed.get("english_query") or ""), max_chars=200)
        if translated and translated.lower() != clean.lower():
            return translated
    return ""


def _extract_image_claims_multilingual(
    image_url: Optional[str],
    image_data_url: Optional[str],
    max_claims: int = MAX_IMAGE_CLAIMS,
    timeout: float = 12.0,
) -> Tuple[List[Dict[str, Any]], str]:
    """Use Gemini 3.5 Flash-Lite (non-grounded, $0 free tier) for accurate multilingual OCR + claim extraction."""
    gemini_key = _resolve_gemini_api_key()
    if not gemini_key:
        return [], "missing_gemini_key"

    resolved_data_url = image_data_url
    if not resolved_data_url and image_url:
        resolved_data_url = _download_image_as_data_url(image_url)

    image_part: Optional[Dict[str, Any]] = None
    if resolved_data_url:
        match = re.match(r"data:([^;]+);base64,(.+)", resolved_data_url, re.DOTALL)
        if match:
            image_part = {
                "inline_data": {
                    "mime_type": match.group(1),
                    "data": match.group(2),
                }
            }
    elif image_url:
        mime_type = "image/jpeg"
        lower = image_url.lower()
        if ".png" in lower:
            mime_type = "image/png"
        elif ".webp" in lower:
            mime_type = "image/webp"
        elif ".gif" in lower:
            mime_type = "image/gif"
        image_part = {"file_data": {"mime_type": mime_type, "file_uri": image_url}}

    if image_part is None:
        return [], "unreadable_image"

    current_date = datetime.date.today().isoformat()
    prompt = (
        f"Today's date is {current_date}. Analyze this image (it may be a news graphic, screenshot, meme, chart, headline, or social post in ANY language — Bengali, Hindi, Tamil, Telugu, Arabic, Spanish, Chinese, English, etc.). "
        "Focus ONLY on substantive text, headlines, numbers, quotes, charts, and statistics visible inside the image. "
        "Ignore UI chrome, buttons, timestamps, usernames, profile pictures, channel watermarks, and engagement counts. "
        "Step 1: Transcribe the exact visible text in its ORIGINAL language into raw_text. "
        "Step 2: Set language to the ISO code (e.g. 'bn', 'hi', 'en'). "
        f"Step 3: Extract up to {max_claims} concrete, verifiable factual claims written accurately in English into claims, preserving EXACT names, places, entities, numbers, and counts. "
        "Never guess or invent unreadable text. Do not describe background objects unless stated in the text. "
        'Return ONLY JSON: {"raw_text":"...","language":"...","claims":["..."]}. '
        'If the image has no factual claims or readable news text, return {"raw_text":"","language":"","claims":[]}.'
    )
    model = GEMINI_FALLBACK_MODELS[0] if GEMINI_FALLBACK_MODELS else GEMINI_PRIMARY_MODEL
    url = f"{GEMINI_URL_BASE}/{model}:generateContent"
    payload = {
        "contents": [{"role": "user", "parts": [{"text": prompt}, image_part]}],
        "generationConfig": {
            "response_mime_type": "application/json",
            "temperature": 0,
        },
    }
    headers = {
        "x-goog-api-key": gemini_key,
        "Content-Type": "application/json",
    }
    try:
        resp = _get_http_session().post(url, json=payload, headers=headers, timeout=timeout)
        if resp.status_code != 200:
            return [], f"gemini_status_{resp.status_code}"
        candidates = resp.json().get("candidates", [])
        if not candidates or not isinstance(candidates[0], dict):
            return [], "gemini_empty_candidates"
        parts = candidates[0].get("content", {}).get("parts", [])
        text = "".join(p.get("text", "") for p in parts if isinstance(p, dict))
        parsed = _try_parse_json_block(text)
        if not isinstance(parsed, dict) or not isinstance(parsed.get("claims"), list):
            return [], "gemini_invalid_json"
        raw_text = _clean_text(str(parsed.get("raw_text") or ""))
        language = _clean_text(str(parsed.get("language") or "")).lower()
        results: List[Dict[str, Any]] = []
        for entry in parsed["claims"][:max_claims]:
            claim_text = _clean_text(str(entry or ""))
            if not claim_text:
                continue
            item: Dict[str, Any] = {
                "claim": f"[Image] {claim_text}",
                "result": {
                    "verdict": "INSUFFICIENT EVIDENCE",
                    "confidence": 0,
                    "explanation": "Checking extracted image claim…",
                    "sources": [],
                },
            }
            if raw_text and language and language != "en":
                item["original_text"] = raw_text
                item["language"] = language
            results.append(item)
        return results, ""
    except Exception as exc:
        return [], f"{type(exc).__name__}: {exc}"


def _is_time_sensitive_claim(text: str) -> bool:
    value = _clean_text(text).lower()
    if not value:
        return False
    if _has_non_latin_indic_script(value):
        return True
    current_year = str(datetime.date.today().year)
    if current_year in value:
        return True
    return bool(
        re.search(
            r"\b(today|now|just|breaking|latest|recent|recently|minute|minutes|hour|hours|"
            r"tonight|yesterday|morning|evening|currently|live|update|updated|ongoing|"
            r"this week|this month|right now|derailed|crashed|collapsed|arrested|died|"
            r"killed|injured|attacked|flooded|fire|blast|earthquake|cyclone|alert|"
            r"resigned|appointed|announced|launched|started|began|begins|issued|"
            r"released|hacked|fraud|breach|ban|banned|verdict|won|lost|scored|"
            r"payment|payments|price|prices|rate|rates|stock|election|poll|result|results)\b",
            value,
        )
    )


def _is_local_or_regional_claim(text: str) -> bool:
    value = _clean_text(text).lower()
    if not value:
        return False
    if _has_non_latin_indic_script(value):
        return True
    return bool(
        re.search(
            r"\b(kolkata|calcutta|west bengal|bengal|howrah|siliguri|durgapur|asansol|"
            r"delhi|mumbai|chennai|bengaluru|bangalore|hyderabad|pune|jaipur|lucknow|"
            r"patna|guwahati|bhubaneswar|ahmedabad|kochi|chandigarh|ratnagiri|sonamarg|"
            r"maharashtra|karnataka|tamil nadu|kerala|telangana|andhra|odisha|bihar|"
            r"assam|gujarat|rajasthan|punjab|haryana|uttar pradesh|madhya pradesh|"
            r"jharkhand|bhandar|yojana|scheme|district|station|village|rural|panchayat|"
            r"municipal|municipality|corporation|ward|town|locality|block|tehsil|taluka|"
            r"police|train|bus|metro|road|highway|school|college|hospital|weather|rain|"
            r"fog|storm|power cut|electricity|water supply|local)\b",
            value,
        )
    )


def _looks_obviously_single_claim(text: str) -> bool:
    """Fast heuristic to skip LLM routing/splitting for tiny single factual claims."""
    cleaned = _clean_text(text)
    if not cleaned:
        return True
    if "\n" in text or ";" in cleaned or "•" in cleaned or len(cleaned) > 180:
        return False
    words = cleaned.split()
    if len(words) > 22:
        return False
    sentences = [s for s in re.split(r"[.!?।]+", cleaned) if s.strip()]
    if len(sentences) > 1:
        return False
    if re.search(
        r"(,\s*(?:and|but|while|yet|however|although|whereas|also|plus)\b|"
        r"\b(?:and\s+(?:it|they|he|she|we|the|also|was|were|is|are|has|have|will)|"
        r"however|whereas|although|moreover|furthermore|additionally)\b)",
        cleaned,
        flags=re.I,
    ):
        return False
    return True


def _parse_iso_pubdate(raw_date: str) -> str:
    value = _clean_text(raw_date)
    if not value:
        return ""
    try:
        dt = email.utils.parsedate_to_datetime(value)
        return (
            dt.astimezone(datetime.timezone.utc)
            .replace(microsecond=0)
            .isoformat()
        )
    except Exception:
        return _normalize_date_value(value)


def _score_and_tag_evidence(
    items: List[Dict[str, str]], query: str
) -> List[Dict[str, str]]:
    """Deduplicate and attach authority metadata using publisher_host when present."""
    claim_domain = _classify_claim_domain(query)
    deduped: List[Dict[str, str]] = []
    seen_urls = set()
    seen_titles = set()
    for item in items:
        url = _normalize_source_url(item.get("url", ""))
        if not url or _is_google_grounding_redirect(url):
            continue
        url_key = _source_key(url)
        title_norm = re.sub(r"[^a-z0-9\u0900-\u0d7f]+", " ", (item.get("title") or "").lower()).strip()
        if url_key in seen_urls:
            continue
        if title_norm and len(title_norm) >= 24 and title_norm in seen_titles:
            continue
        seen_urls.add(url_key)
        if title_norm and len(title_norm) >= 24:
            seen_titles.add(title_norm)

        normalized = dict(item)
        normalized["url"] = url
        auth_target = normalized.get("publisher_url") or url
        score, tier, notes = _source_authority_score(auth_target, claim_domain)
        normalized["claim_domain"] = claim_domain
        normalized["source_tier"] = tier
        normalized["source_authority_score"] = str(score)
        normalized["source_notes"] = notes
        deduped.append(normalized)

    # Tie-break deterministically by host and URL instead of network arrival order
    # so identical evidence sets always enter Decision 2 in the exact same sequence.
    def _rank_key(item: Dict[str, str]) -> Tuple[int, str, str]:
        score = (
            int(item.get("source_authority_score") or 0)
            + (18 if item.get("published_at") else 0)
            + (10 if item.get("snippet") else 0)
            + sum(
                5
                for term in _extract_claim_terms(query)[:8]
                if term
                in (
                    f"{item.get('publisher_host', '')} "
                    f"{item.get('title', '')} "
                    f"{item.get('snippet', '')}"
                ).lower()
            )
        )
        host = (item.get("publisher_host") or _source_host(item.get("url", ""))).lower()
        return (-score, host, item.get("url", ""))

    deduped.sort(key=_rank_key)
    return deduped


def _search_exa_sources(
    query: str,
    max_results: int = 5,
    search_type: str = "lite",
    category: Optional[str] = None,
    timeout: float = EXA_TIMEOUT_SECONDS,
    cache_ttl: int = SEARCH_CACHE_TTL_SECONDS,
) -> List[Dict[str, str]]:
    """Query Exa Search API using cached highlights only (no slow livecrawl)."""
    global _EXA_EXHAUSTED_UNTIL
    exa_key = _resolve_exa_api_key()
    clean_query = _clean_search_query(query, max_chars=240)
    if not exa_key or not clean_query:
        return []
    now = time.time()
    if now < _EXA_EXHAUSTED_UNTIL:
        return []

    cache_tag = f"exa:{search_type}:{category or ''}:{clean_query}"
    cache_key = (cache_tag, max_results)
    with _CACHE_LOCK:
        cached = _SEARCH_CACHE.get(cache_key)
        if cached and now - cached[0] <= cache_ttl:
            return [dict(item) for item in cached[1]]

    payload: Dict[str, Any] = {
        "query": clean_query,
        "type": search_type,
        "numResults": max_results,
        "contents": {"highlights": {"maxCharacters": 500}},
    }
    if category:
        payload["category"] = category

    headers = {
        "x-api-key": exa_key,
        "Content-Type": "application/json",
        "User-Agent": "Verity/1.0",
    }
    fetched_at = (
        datetime.datetime.now(datetime.timezone.utc)
        .replace(microsecond=0)
        .isoformat()
    )
    try:
        resp = _get_http_session().post(
            EXA_SEARCH_URL,
            json=payload,
            headers=headers,
            timeout=timeout,
        )
        if resp.status_code == 402:
            # Strict $0 protection: pause Exa calls when free credits run out.
            _EXA_EXHAUSTED_UNTIL = time.time() + EXA_EXHAUSTED_COOLDOWN_SECONDS
            return []
        if resp.status_code != 200:
            return []
        data = resp.json()
        items: List[Dict[str, str]] = []
        for entry in data.get("results", []) or []:
            if not isinstance(entry, dict):
                continue
            url = _normalize_source_url(str(entry.get("url") or ""))
            if not url:
                continue
            highlights = entry.get("highlights") or []
            snippet = _clean_text(
                " ".join(str(h) for h in highlights if h)
                if isinstance(highlights, list)
                else str(highlights)
            )
            published_at = _clean_text(str(entry.get("publishedDate") or ""))
            items.append(
                {
                    "url": url,
                    "title": _clean_text(str(entry.get("title") or _source_host(url))),
                    "snippet": _truncate(snippet, 500),
                    "published_at": published_at[:19] if len(published_at) >= 19 else published_at,
                    "fetched_at": fetched_at,
                    "search_provider": f"exa_{search_type}",
                }
            )
        ranked = _score_and_tag_evidence(items, clean_query)[:max_results]
        with _CACHE_LOCK:
            _SEARCH_CACHE[cache_key] = (now, [dict(item) for item in ranked])
            _prune_caches(now)
        return ranked
    except Exception:
        return []


def _search_google_news_rss(
    query: str,
    max_results: int = 4,
    timeout: float = RSS_GOOGLE_TIMEOUT_SECONDS,
) -> List[Dict[str, str]]:
    """Zero-cost, no-key Google News RSS search with script-based locale."""
    clean_query = _clean_search_query(query, max_chars=180)
    if not clean_query:
        return []
    hl, gl, ceid = _detect_news_locale(clean_query)
    now = time.time()
    cache_key = (f"rss:gn:{hl}:{clean_query}", max_results)
    with _CACHE_LOCK:
        cached = _SEARCH_CACHE.get(cache_key)
        if cached and now - cached[0] <= FAST_NEWS_CACHE_TTL_SECONDS:
            return [dict(item) for item in cached[1]]

    rss_url = (
        f"https://news.google.com/rss/search?q={quote_plus(clean_query)}"
        f"&hl={hl}&gl={gl}&ceid={ceid}"
    )
    fetched_at = (
        datetime.datetime.now(datetime.timezone.utc)
        .replace(microsecond=0)
        .isoformat()
    )
    try:
        resp = _get_http_session().get(
            rss_url,
            headers=DEFAULT_HEADERS,
            timeout=timeout,
        )
        if resp.status_code != 200 or not resp.text:
            return []
        root = ET.fromstring(resp.text)
        items: List[Dict[str, str]] = []
        for node in root.findall("./channel/item")[: max_results * 2]:
            link = _normalize_source_url(node.findtext("link", ""))
            title = _clean_text(htmllib.unescape(node.findtext("title", "")))
            if not link or not title:
                continue
            source_node = node.find("source")
            publisher_name = _clean_text(source_node.text if source_node is not None and source_node.text else "")
            publisher_url = _normalize_source_url(source_node.attrib.get("url", "")) if source_node is not None else ""
            publisher_host = _source_host(publisher_url) if publisher_url else ""
            desc_raw = htmllib.unescape(node.findtext("description", ""))
            desc = _clean_text(re.sub(r"<[^>]+>", " ", desc_raw))
            pub_iso = _parse_iso_pubdate(node.findtext("pubDate", ""))
            if publisher_name and title.endswith(f" - {publisher_name}"):
                title = title[: -(len(publisher_name) + 3)].strip()
            snippet = desc if len(desc) > len(title) + 10 else f"{publisher_name}: {title}" if publisher_name else title
            entry: Dict[str, str] = {
                "url": link,
                "title": title,
                "snippet": _truncate(snippet, 420),
                "published_at": pub_iso,
                "fetched_at": fetched_at,
                "search_provider": "google_news_rss",
            }
            if publisher_url:
                entry["publisher_url"] = publisher_url
            if publisher_host:
                entry["publisher_host"] = publisher_host
            if publisher_name:
                entry["publisher_name"] = publisher_name
            items.append(entry)
            if len(items) >= max_results:
                break
        with _CACHE_LOCK:
            _SEARCH_CACHE[cache_key] = (now, [dict(item) for item in items])
            _prune_caches(now)
        return items
    except Exception:
        return []


def _clean_text_preserve_lines(text: str) -> str:
    """Normalize whitespace per line while keeping line boundaries for routing."""
    normalized = unicodedata.normalize("NFKC", text or "").replace("\r\n", "\n").replace("\r", "\n")
    lines = [" ".join(line.split()) for line in normalized.split("\n")]
    return "\n".join(line for line in lines if line)


def _unwrap_bing_news_rss_url(url: str) -> str:
    """Decode Bing News RSS /news/apiclick.aspx redirect links to their target URL."""
    if not url:
        return ""
    try:
        parsed = urlparse(url)
        if "bing.com" in parsed.netloc.lower() and parsed.path.lower().startswith("/news/apiclick"):
            target = parse_qs(parsed.query).get("url", [""])[0]
            if re.match(r"^https?://", target, flags=re.I):
                return target
    except Exception:
        return _unwrap_bing_url(url)
    return _unwrap_bing_url(url)


def _search_bing_news_rss(
    query: str,
    max_results: int = 4,
    timeout: float = RSS_BING_TIMEOUT_SECONDS,
) -> List[Dict[str, str]]:
    """Zero-cost, no-key Bing News RSS search for minutes-old breaking coverage."""
    clean_query = _clean_search_query(query, max_chars=160)
    if not clean_query:
        return []
    now = time.time()
    cache_key = (f"rss:bn:{clean_query}", max_results)
    with _CACHE_LOCK:
        cached = _SEARCH_CACHE.get(cache_key)
        if cached and now - cached[0] <= FAST_NEWS_CACHE_TTL_SECONDS:
            return [dict(item) for item in cached[1]]

    rss_url = f"https://www.bing.com/news/search?q={quote_plus(clean_query)}&format=rss"
    fetched_at = (
        datetime.datetime.now(datetime.timezone.utc)
        .replace(microsecond=0)
        .isoformat()
    )
    try:
        resp = _get_http_session().get(
            rss_url,
            headers=DEFAULT_HEADERS,
            timeout=timeout,
        )
        if resp.status_code != 200 or not resp.text:
            return []
        root = ET.fromstring(resp.text)
        items: List[Dict[str, str]] = []
        for node in root.findall("./channel/item")[: max_results * 2]:
            raw_link = node.findtext("link", "")
            link = _normalize_source_url(_unwrap_bing_news_rss_url(raw_link))
            title = _clean_text(htmllib.unescape(node.findtext("title", "")))
            if not link or not title:
                continue
            desc = _clean_text(re.sub(r"<[^>]+>", " ", htmllib.unescape(node.findtext("description", ""))))
            pub_iso = _parse_iso_pubdate(node.findtext("pubDate", ""))
            source_el = node.find("{http://www.bing.com/schema/news}Source")
            publisher_name = _clean_text(source_el.text if source_el is not None and source_el.text else "")
            snippet = desc or (f"{publisher_name}: {title}" if publisher_name else title)
            items.append(
                {
                    "url": link,
                    "title": title,
                    "snippet": _truncate(snippet, 420),
                    "published_at": pub_iso,
                    "fetched_at": fetched_at,
                    "search_provider": "bing_news_rss",
                    "publisher_name": publisher_name,
                }
            )
            if len(items) >= max_results:
                break
        with _CACHE_LOCK:
            _SEARCH_CACHE[cache_key] = (now, [dict(item) for item in items])
            _prune_caches(now)
        return items
    except Exception:
        return []


def _gather_fast_evidence(
    claim: str,
    max_results: int = 6,
    is_time_sensitive: Optional[bool] = None,
    is_local: Optional[bool] = None,
    extra_queries: Optional[List[str]] = None,
) -> List[Dict[str, str]]:
    """Fast, strictly-$0 evidence retrieval: Exa lite + breaking/local RSS in parallel."""
    clean_claim = _clean_search_query(claim, max_chars=240)
    if not clean_claim:
        return []
    alt_queries = [
        q
        for q in _dedupe([_clean_search_query(eq, max_chars=240) for eq in (extra_queries or [])])
        if q and q.lower() != clean_claim.lower()
    ][:2]
    all_queries = [clean_claim] + alt_queries

    if is_time_sensitive is None:
        is_time_sensitive = any(_is_time_sensitive_claim(q) for q in all_queries)
    if is_local is None:
        is_local = any(_is_local_or_regional_claim(q) for q in all_queries)

    exa_available = bool(_resolve_exa_api_key()) and time.time() >= _EXA_EXHAUSTED_UNTIL
    use_rss = is_time_sensitive or is_local or not exa_available or bool(alt_queries)
    exa_ttl = FAST_NEWS_CACHE_TTL_SECONDS if is_time_sensitive else SEARCH_CACHE_TTL_SECONDS

    tasks: List[Tuple[str, Any]] = []
    for query in all_queries:
        if exa_available:
            tasks.append(
                (
                    "exa",
                    lambda q=query: _search_exa_sources(
                        q,
                        max_results=5,
                        search_type="lite",
                        cache_ttl=exa_ttl,
                    ),
                )
            )
        if use_rss:
            tasks.append(("gn", lambda q=query: _search_google_news_rss(q, max_results=4)))
            tasks.append(("bn", lambda q=query: _search_bing_news_rss(q, max_results=4)))

    combined: List[Dict[str, str]] = []
    if tasks:
        with ThreadPoolExecutor(max_workers=min(6, len(tasks))) as executor:
            futures = [executor.submit(fn) for _, fn in tasks]
            for future in as_completed(futures):
                try:
                    combined.extend(future.result() or [])
                except Exception:
                    pass

    # If Exa-only missed on a non-breaking claim, pull free RSS feeds before giving up.
    if not use_rss and len(combined) < 2:
        with ThreadPoolExecutor(max_workers=2) as executor:
            f_gn = executor.submit(_search_google_news_rss, clean_claim, 4)
            f_bn = executor.submit(_search_bing_news_rss, clean_claim, 4)
            for fut in (f_gn, f_bn):
                try:
                    combined.extend(fut.result() or [])
                except Exception:
                    pass

    # Emergency snippet-only fallback (skipping DDG 202 and Yahoo 500 scrapers).
    if len(combined) < 2:
        try:
            combined.extend(_search_bing_sources(clean_claim, max_results=4))
        except Exception:
            pass

    rank_query = alt_queries[0] if (alt_queries and _has_non_english_script(clean_claim)) else clean_claim
    return _score_and_tag_evidence(combined, rank_query)[:max_results]


def _call_gemini_decisions(
    input_text: str,
    questions: Dict[str, Any],
    timeout: float = DECISION_TIMEOUT_SECONDS,
) -> Optional[Dict[str, Any]]:
    """Call Gemini Decision 2 (/v1beta/decisions) — free tier, zero output tokens."""
    gemini_key = _resolve_gemini_api_key()
    if not gemini_key:
        return None
    payload = {
        "model": GEMINI_DECISION_MODEL,
        "input": input_text,
        "questions": questions,
    }
    headers = {
        "x-goog-api-key": gemini_key,
        "Content-Type": "application/json",
    }
    try:
        resp = _get_http_session().post(
            GEMINI_DECISIONS_URL,
            json=payload,
            headers=headers,
            timeout=timeout,
        )
        if resp.status_code != 200:
            return None
        data = resp.json()
        answers = data.get("answers")
        return answers if isinstance(answers, dict) else None
    except Exception:
        return None


def _looks_obviously_multi_claim(text: str) -> bool:
    """Skip the ~260ms complexity router when input clearly has multiple facts."""
    cleaned = _clean_text(text)
    if not cleaned:
        return False
    if "\n" in text or ";" in cleaned or "•" in cleaned:
        return True
    sentences = [s for s in re.split(r"[.!?।]+", cleaned) if s.strip()]
    if len(sentences) >= 2:
        return True
    if len(cleaned) >= 120 and re.search(
        r"(,\s*(?:and|but|while|whereas|also|plus)\b|"
        r"\b(?:and\s+(?:it|they|he|she|we|also)\b))",
        cleaned,
        flags=re.I,
    ):
        return True
    return False


def _call_groq_fast_json(
    prompt: str,
    reasoning_effort: Optional[str] = "low",
    timeout: float = GROQ_FAST_TIMEOUT_SECONDS,
    model: str = GROQ_FALLBACK_TEXT_MODEL,
    reasoning_format: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Call a fast Groq model in JSON mode (defaults to openai/gpt-oss-20b)."""
    groq_key = _resolve_groq_api_key()
    if not groq_key:
        return None
    payload: Dict[str, Any] = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "response_format": {"type": "json_object"},
    }
    if reasoning_effort:
        payload["reasoning_effort"] = reasoning_effort
    if reasoning_format:
        payload["reasoning_format"] = reasoning_format
    headers = {
        "Authorization": f"Bearer {groq_key}",
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "Verity/1.0 (+https://veritycheck.vercel.app)",
    }
    try:
        resp = _get_http_session().post(
            GROQ_URL_BASE,
            json=payload,
            headers=headers,
            timeout=timeout,
        )
        if resp.status_code == 400 and payload.get("response_format"):
            lowered = (resp.text or "").lower()
            if "failed to generate json" in lowered or "json_validate_failed" in lowered:
                fallback_payload = {k: v for k, v in payload.items() if k != "response_format"}
                resp = _get_http_session().post(
                    GROQ_URL_BASE,
                    json=fallback_payload,
                    headers=headers,
                    timeout=timeout,
                )
        if resp.status_code != 200:
            return None
        content = resp.json()["choices"][0]["message"]["content"]
        parsed = _try_parse_json_block(content)
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


def _call_gemini_fast_json(
    prompt: str,
    timeout: float = 12.0,
) -> Optional[Dict[str, Any]]:
    """Non-grounded Gemini Flash-Lite JSON helper for Gemini-only setups."""
    gemini_key = _resolve_gemini_api_key()
    if not gemini_key:
        return None
    model = GEMINI_FALLBACK_MODELS[0] if GEMINI_FALLBACK_MODELS else GEMINI_PRIMARY_MODEL
    url = f"{GEMINI_URL_BASE}/{model}:generateContent"
    payload = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {
            "response_mime_type": "application/json",
            "temperature": 0,
        },
    }
    headers = {
        "x-goog-api-key": gemini_key,
        "Content-Type": "application/json",
    }
    try:
        resp = _get_http_session().post(
            url,
            json=payload,
            headers=headers,
            timeout=timeout,
        )
        if resp.status_code != 200:
            return None
        candidates = resp.json().get("candidates", [])
        if not candidates or not isinstance(candidates[0], dict):
            return None
        parts = candidates[0].get("content", {}).get("parts", [])
        text = "".join(p.get("text", "") for p in parts if isinstance(p, dict))
        parsed = _try_parse_json_block(text)
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


def _split_claims_fast(text: str, max_claims: int = MAX_CLAIMS) -> List[str]:
    """Split nuanced/multi-claim text via Groq (Qwen/gpt-oss-20b) or Gemini Flash-Lite."""
    clipped = _truncate(_clean_text_preserve_lines(text), 6000)
    if not clipped:
        return []
    prompt = (
        f"Split the text into up to {max_claims} distinct, atomic factual claims (one simple verifiable fact per string). "
        "Preserve EXACT names, numbers, dates, locations, currencies, and original language. "
        "Keep shared subject/location context (country, event, person) inside each split claim so no claim stands without context. "
        "Do not split trivial geographic facts like 'X is in Y' or standalone date fragments into separate claims. "
        "Do not invent claims. "
        'Return ONLY JSON: {"claims": ["..."]}. If there are no verifiable claims, return {"claims": []}.\n\n'
        f"Text: {clipped}"
    )
    parsed: Optional[Dict[str, Any]] = None
    if _resolve_groq_api_key():
        # Qwen 3.8 27B is ~2.5-3.7x faster than gpt-oss-20b for atomic claim splitting.
        parsed = _call_groq_fast_json(
            prompt,
            reasoning_effort=None,
            timeout=8.0,
            model=GROQ_VISION_MODEL,
            reasoning_format="hidden",
        )
        if not (isinstance(parsed, dict) and isinstance(parsed.get("claims"), list)):
            parsed = _call_groq_fast_json(prompt, reasoning_effort=None, timeout=12.0)
    if not (isinstance(parsed, dict) and isinstance(parsed.get("claims"), list)):
        parsed = _call_gemini_fast_json(prompt, timeout=12.0)
    if isinstance(parsed, dict) and isinstance(parsed.get("claims"), list):
        # Preserve a valid empty list when the splitter detects no factual claims.
        claims = [_clean_text(str(c)) for c in parsed["claims"] if _clean_text(str(c))]
        return _dedupe(claims)[:max_claims]
    return [_truncate(_clean_text(clipped), 400)]


def _extract_claims_for_fast_path(
    text: str, max_claims: int = MAX_CLAIMS
) -> Tuple[List[str], bool]:
    """Return (claims, skipped_split). Short simple claims skip both router and splitter."""
    structured = _clean_text_preserve_lines(text)
    cleaned = _clean_text(structured)
    if not cleaned:
        return [], True
    if _looks_obviously_single_claim(structured):
        return [cleaned], True

    # Obviously multi-claim inputs go straight to the fast splitter (saves ~260ms).
    if _looks_obviously_multi_claim(structured):
        claims = _split_claims_fast(structured, max_claims=max_claims)
        return claims, False

    # Ambiguous middle ground: fast ~260ms Decision 2 check before splitting.
    answers = _call_gemini_decisions(
        f"User input: {_truncate(cleaned, 3000)}",
        {
            "complexity": {
                "type": "choice",
                "instructions": "Classify whether this input is a single self-contained factual claim or contains multiple independently verifiable facts.",
                "criteria": {
                    "SIMPLE_SINGLE": "One self-contained factual assertion.",
                    "MULTI_CLAIM": "Two or more distinct facts, numbers, dates, or assertions that could be individually true or false.",
                },
            },
            "is_multi_claim": {
                "type": "noul",
                "instructions": "Does this text contain more than one independently verifiable factual claim?",
            },
        },
        timeout=6.0,
    )
    if answers:
        comp = answers.get("complexity", {})
        multi = answers.get("is_multi_claim", {})
        if (
            comp.get("choice") == "SIMPLE_SINGLE"
            and float(multi.get("noul", 0.0)) < 0.55
            and len(cleaned) <= 320
        ):
            return [cleaned], True

    claims = _split_claims_fast(cleaned, max_claims=max_claims)
    return claims, False


def _normalize_decision_verdict(raw: str) -> str:
    value = str(raw or "").strip().upper().replace("_", " ")
    if value in {
        "TRUE",
        "FALSE",
        "PARTIALLY TRUE",
        "INSUFFICIENT EVIDENCE",
        "UNVERIFIABLE",
    }:
        return value
    return "INSUFFICIENT EVIDENCE"


def _build_fast_placeholder_explanation(
    verdict: str,
    evidence_items: List[Dict[str, Any]],
    policy_note: str = "",
    is_time_sensitive: bool = False,
    is_local: bool = False,
) -> str:
    if policy_note:
        return policy_note
    hosts = _dedupe(
        [
            _clean_text(str(item.get("host") or ""))
            or _source_host(str(item.get("url") or ""))
            for item in evidence_items
        ]
    )[:3]
    if verdict in {"INSUFFICIENT EVIDENCE", "UNVERIFIABLE"} and not hosts:
        if is_time_sensitive or is_local:
            return (
                "No credible reporting found yet — this may be too recent or local "
                "to verify. Absence of coverage does not mean the claim is false."
            )
        return "No reliable sources found yet to confirm or deny this claim."
    if hosts:
        return f"Checked {len(evidence_items)} sources ({', '.join(hosts)}). Generating summary…"
    return "Evaluating available evidence…"


def _evaluate_claim_with_decision2(
    claim: str,
    evidence_items: List[Dict[str, Any]],
    is_time_sensitive: bool,
    is_local: bool,
    original_text: str = "",
) -> Optional[Dict[str, Any]]:
    now_utc = (
        datetime.datetime.now(datetime.timezone.utc)
        .replace(microsecond=0)
        .isoformat()
    )
    compact_evidence = [
        {
            "host": item.get("host") or _source_host(item.get("url", "")),
            "tier": item.get("tier", "unknown"),
            "title": item.get("title", ""),
            "published_at": item.get("published_at", ""),
            "snippet": item.get("snippet", "")[:420],
        }
        for item in evidence_items[:6]
    ]
    orig_line = f"Original untranslated text: {original_text}\n" if original_text else ""
    input_text = (
        f"Current UTC time: {now_utc}\n"
        f"Time-sensitive claim: {is_time_sensitive}\n"
        f"Local/regional claim: {is_local}\n"
        f"Claim: {claim}\n"
        f"{orig_line}\n"
        f"Retrieved evidence:\n{json.dumps(compact_evidence, ensure_ascii=False)}"
    )
    questions = {
        "verdict": {
            "type": "choice",
            "instructions": (
                "Based ONLY on the retrieved evidence, determine the verdict. "
                "Evidence may be in English or another language (e.g. Bengali, Hindi, Arabic, etc.) — "
                "compare meaning faithfully across languages, and never treat a language mismatch alone as insufficient evidence. "
                "Do NOT penalize minor translation nuances or idiomatic headline phrasing (e.g. 'feast' vs 'picnic') when the underlying event is accurate; "
                "choose PARTIALLY_TRUE only for substantive factual errors (wrong numbers, dates, locations, entities, or materially misleading core assertions). "
                "CRITICAL: Absence of global or major-media coverage is NEVER FALSE. "
                "Mark FALSE only when credible evidence directly contradicts the claim. "
                "For local or regional news, established regional newspapers, wire services, "
                "and official municipal/state/weather/police sources count as credible evidence. "
                "For low/medium-sensitivity company, tech, or job-listing quotes, multiple independent "
                "specialist outlets or indexed copies of the same primary posting also count as credible corroboration. "
                "If coverage is missing, stale, too early, or only uncorroborated social/blog noise, "
                "choose INSUFFICIENT_EVIDENCE."
            ),
            "criteria": {
                "TRUE": "Credible evidence directly confirms the core facts of the claim.",
                "FALSE": "Credible evidence directly contradicts or refutes the claim.",
                "PARTIALLY_TRUE": "Core claim is partly confirmed but has a substantive factual error (wrong number, date, location, entity, or materially misleading claim).",
                "INSUFFICIENT_EVIDENCE": "Evidence is missing, stale, indirect, or uncorroborated — cannot confirm or refute yet.",
                "UNVERIFIABLE": "The claim is an opinion, prediction, or cannot be checked with public sources.",
            },
        },
        "evidence_quality": {
            "type": "score",
            "instructions": (
                "Rate how directly and credibly the retrieved evidence addresses the exact claim "
                "(treating established local/regional outlets and official agencies as credible for local claims)."
            ),
            "criteria": [
                "Irrelevant, empty, or wrong topic/entity",
                "Weak, indirect, stale, or single uncorroborated non-authoritative source",
                "Direct confirmation or contradiction from credible primary, official, or reputable regional/national reporting",
            ],
        },
        "sensitivity": {
            "type": "choice",
            "instructions": "Classify the misinformation risk and harm sensitivity of this claim.",
            "criteria": {
                "LOW": "Everyday civic, weather, sports, entertainment, or harmless local update.",
                "MEDIUM": "General news, business, politics, local crime, or institutional announcement.",
                "HIGH": "Medical/health advice, financial/scam/payment rumor, legal accusation, emergency/violence/riot, election claim, or viral government-scheme rumor.",
            },
        },
        "freshness_fit": {
            "type": "noul",
            "instructions": (
                "Do the retrieved sources match the time window stated or implied by the claim "
                "(relative to the current UTC time)? Answer no if the claim is about something happening today/just now and sources are outdated."
            ),
        },
        "location_match": {
            "type": "noul",
            "instructions": (
                "Do the retrieved sources refer to the exact same person, entity, city/district/state, "
                "scheme, or event named in the claim?"
            ),
        },
    }
    answers = _call_gemini_decisions(input_text, questions)
    if not answers:
        return None

    v_obj = answers.get("verdict") or {}
    q_obj = answers.get("evidence_quality") or {}
    s_obj = answers.get("sensitivity") or {}
    f_obj = answers.get("freshness_fit") or {}
    l_obj = answers.get("location_match") or {}

    verdict = _normalize_decision_verdict(v_obj.get("choice", "INSUFFICIENT_EVIDENCE"))
    confidence_raw = float(v_obj.get("confidence", 0.5))
    quality_score = float(q_obj.get("score", 0.0))
    sensitivity = str(s_obj.get("choice", "MEDIUM")).lower()
    if sensitivity not in {"low", "medium", "high"}:
        sensitivity = "medium"
    freshness_fit = float(f_obj.get("noul", 1.0))
    location_match = float(l_obj.get("noul", 1.0))
    policy_note = ""

    strong_tiers = {"primary", "high", "reputable", "primary_if_verified"}
    credible_hosts = {
        _clean_text(str(item.get("host") or ""))
        for item in evidence_items
        if str(item.get("tier") or "").lower() in strong_tiers
        or int(item.get("authority_score") or 0) >= 60
    }
    credible_hosts.discard("")
    has_primary = any(
        str(item.get("tier") or "").lower() == "primary"
        or int(item.get("authority_score") or 0) >= 85
        for item in evidence_items
    )

    # Sensitivity-aware guardrails: never falsely debunk missing local news,
    # and never amplify uncorroborated high-sensitivity rumors.
    if evidence_items and location_match < 0.35 and verdict in {
        "TRUE",
        "FALSE",
        "PARTIALLY TRUE",
    }:
        verdict = "INSUFFICIENT EVIDENCE"
        policy_note = (
            "Available sources appear to cover a different place, entity, or event — "
            "not enough matching evidence to verify this claim."
        )
    elif is_time_sensitive and freshness_fit < 0.35 and verdict in {
        "TRUE",
        "FALSE",
        "PARTIALLY TRUE",
    }:
        verdict = "INSUFFICIENT EVIDENCE"
        policy_note = (
            "Available sources appear older than the event claimed — "
            "it may be too recent to confirm or refute yet."
        )
    elif verdict == "FALSE" and quality_score < 0.85:
        verdict = "INSUFFICIENT EVIDENCE"
        policy_note = (
            "No credible reporting found to refute this yet — "
            "absence of coverage does not mean a local or recent claim is false."
        )
    elif (
        sensitivity == "high"
        and verdict == "TRUE"
        and not (has_primary or len(credible_hosts) >= 2)
    ):
        verdict = "INSUFFICIENT EVIDENCE"
        policy_note = (
            "This is a high-sensitivity claim and needs official confirmation "
            "or at least two independent credible sources before marking it verified."
        )

    confidence = max(1, min(100, round(confidence_raw * 100)))
    if policy_note:
        confidence = min(confidence, 65)

    return {
        "verdict": verdict,
        "confidence": confidence,
        "sensitivity": sensitivity,
        "evidence_quality_score": round(quality_score, 2),
        "freshness_fit": round(freshness_fit, 2),
        "location_match": round(location_match, 2),
        "policy_note": policy_note,
    }


_EXPLANATION_STYLE = (
    "Start with the specific observation, measurement, or event that explains the verdict. "
    "Write 1-2 short, neutral sentences, ideally under 40 words. Preserve qualifications "
    "and uncertainty. Do not list publishers or domains in the explanation. They appear "
    "separately in Sources. Include individual attribution only when essential to meaning. "
)


def _evaluate_claim_with_groq_fallback(
    claim: str, evidence_items: List[Dict[str, Any]]
) -> Dict[str, Any]:
    """Fallback verdict scorer via Groq gpt-oss-20b (low reasoning) if Decision 2 fails."""
    prompt = (
        "Based ONLY on the evidence below, fact-check this claim. "
        "Absence of major-media coverage is NEVER FALSE — mark INSUFFICIENT EVIDENCE instead. "
        "Mark FALSE only if credible evidence directly contradicts the claim. "
        f"{_EXPLANATION_STYLE}"
        'Return ONLY JSON: {"verdict":"TRUE|FALSE|PARTIALLY TRUE|INSUFFICIENT EVIDENCE|UNVERIFIABLE","confidence":75,"explanation":"..."}\n'
        f"Claim: {claim}\n"
        f"Evidence: {json.dumps(evidence_items[:5], ensure_ascii=False)}"
    )
    parsed = _call_groq_fast_json(prompt, reasoning_effort="low", timeout=10.0)
    if parsed:
        return {
            "verdict": _normalize_decision_verdict(parsed.get("verdict", "")),
            "confidence": _coerce_confidence(parsed.get("confidence", 60), 60),
            "explanation": _clean_text(str(parsed.get("explanation") or "")),
            "sensitivity": "medium",
            "evidence_quality_score": 0.0,
            "freshness_fit": 1.0,
            "location_match": 1.0,
            "policy_note": "",
        }
    return {
        "verdict": "INSUFFICIENT EVIDENCE",
        "confidence": 0,
        "explanation": "Could not reach the verification model. Please try again in a moment.",
        "sensitivity": "medium",
        "evidence_quality_score": 0.0,
        "freshness_fit": 1.0,
        "location_match": 1.0,
        "policy_note": "",
    }


def _build_fallback_explanation(
    verdict: str,
    evidence_items: List[Dict[str, Any]],
    policy_note: str = "",
    is_time_sensitive: bool = False,
    is_local: bool = False,
) -> str:
    if policy_note:
        return policy_note
    if not evidence_items:
        if is_time_sensitive or is_local:
            return (
                "No credible reporting found yet — this may be too recent or local "
                "to verify. Absence of coverage does not mean the claim is false."
            )
        return "No reliable sources found to confirm or deny this claim."
    top = evidence_items[:2]
    parts = []
    for item in top:
        host = item.get("host") or _source_host(str(item.get("url") or "")) or "a source"
        title = _truncate(_clean_text(str(item.get("title") or "")), 100)
        parts.append(f"{host} ({title})" if title else host)
    joined = " and ".join(parts)
    if verdict == "TRUE":
        return f"Confirmed by {joined}."
    if verdict == "FALSE":
        return f"Contradicted by reporting from {joined}."
    if verdict == "PARTIALLY TRUE":
        return f"Partially supported by {joined}, though key details differ."
    return f"Checked {joined}, but evidence is not yet conclusive."


def explain_single_claim_fast(
    claim: str,
    verdict: str,
    evidence_items: List[Dict[str, Any]],
    sensitivity: str = "medium",
    is_time_sensitive: bool = False,
    is_local: bool = False,
    policy_note: str = "",
) -> str:
    """Generate a concise 1-2 sentence explanation via Groq gpt-oss-20b (reasoning=low)."""
    if not evidence_items:
        return _build_fallback_explanation(
            verdict, evidence_items, policy_note, is_time_sensitive, is_local
        )
    compact = [
        {
            "host": item.get("host") or _source_host(str(item.get("url") or "")),
            "title": _truncate(str(item.get("title") or ""), 140),
            "published_at": str(item.get("published_at") or ""),
            "snippet": _truncate(str(item.get("snippet") or ""), 380),
        }
        for item in evidence_items[:4]
        if isinstance(item, dict)
    ]
    note_line = f"Safety note: {policy_note}\n" if policy_note else ""
    if verdict == "PARTIALLY TRUE":
        verdict_guidance = (
            "IMPORTANT: Clearly state BOTH what the evidence confirms AND the exact detail, "
            "wording, number, date, or framing in the claim that is inaccurate, unsupported, or exaggerated.\n"
        )
    elif verdict == "TRUE":
        verdict_guidance = (
            "If the claim uses informal headline framing or rounded/differing counts "
            "compared to the sources, briefly note that nuance in one short clause without contradicting the TRUE verdict.\n"
        )
    else:
        verdict_guidance = ""
    prompt = (
        f"Verdict is already determined as: {verdict} (sensitivity: {sensitivity}).\n"
        f"{note_line}"
        f"{verdict_guidance}"
        "Base your explanation ONLY on the evidence below. "
        f"{_EXPLANATION_STYLE}"
        "Do NOT contradict the verdict, do NOT invent URLs, and never mention knowledge cutoffs or training data.\n"
        'Return ONLY JSON: {"explanation":"..."}\n'
        f"Claim: {claim}\n"
        f"Evidence: {json.dumps(compact, ensure_ascii=False)}"
    )
    parsed = _call_groq_fast_json(prompt, reasoning_effort="low", timeout=8.0)
    if not (parsed and isinstance(parsed.get("explanation"), str) and parsed["explanation"].strip()):
        # Fall back to non-grounded Gemini Flash-Lite when Groq hits free-tier RPD/RPM limits.
        parsed = _call_gemini_fast_json(prompt, timeout=8.0)
    if parsed and isinstance(parsed.get("explanation"), str) and parsed["explanation"].strip():
        return _clean_text(parsed["explanation"])
    return _build_fallback_explanation(
        verdict, evidence_items, policy_note, is_time_sensitive, is_local
    )


MAX_EXPLAIN_CLAIMS = MAX_CLAIMS + MAX_IMAGES_TO_ANALYZE * MAX_IMAGE_CLAIMS


def explain_claims_batch(claims_payload: Any) -> Tuple[Dict[str, Any], int]:
    """Second step of progressive UI: generate Groq low explanations without extra searches."""
    if not isinstance(claims_payload, list) or not claims_payload:
        return {"error": "Provide a non-empty claims list."}, 400
    t0 = time.perf_counter()
    items = claims_payload[:MAX_EXPLAIN_CLAIMS]

    def _run_one(entry: Dict[str, Any]) -> Dict[str, str]:
        # Preserve original claim identity for browser matching; clip only model input.
        raw_claim = _clean_text(str(entry.get("claim") or ""))
        model_claim = _truncate(raw_claim, 500)
        verdict = _normalize_decision_verdict(entry.get("verdict") or "")
        sensitivity = str(entry.get("sensitivity") or "medium").lower()
        if sensitivity not in {"low", "medium", "high"}:
            sensitivity = "medium"
        is_time_sensitive = bool(entry.get("is_time_sensitive"))
        is_local = bool(entry.get("is_local"))
        policy_note = _truncate(_clean_text(str(entry.get("policy_note") or "")), 260)
        raw_ev = entry.get("evidence") if isinstance(entry.get("evidence"), list) else []
        evidence = [
            ev
            for ev in raw_ev[:6]
            if isinstance(ev, dict) and _normalize_source_url(str(ev.get("url") or ""))
        ]
        explanation = explain_single_claim_fast(
            claim=model_claim,
            verdict=verdict,
            evidence_items=evidence,
            sensitivity=sensitivity,
            is_time_sensitive=is_time_sensitive,
            is_local=is_local,
            policy_note=policy_note,
        )
        return {"claim": raw_claim, "explanation": explanation}

    valid_entries = [entry for entry in items if isinstance(entry, dict) and entry.get("claim")]
    if not valid_entries:
        return {"error": "No valid claims provided."}, 400

    with ThreadPoolExecutor(max_workers=min(8, len(valid_entries))) as executor:
        explanations = list(executor.map(_run_one, valid_entries))

    return {
        "explanations": explanations,
        "timings_ms": {"explain_total": round((time.perf_counter() - t0) * 1000)},
    }, 200


def _verify_single_claim_fast(
    claim: str,
    seed_evidence: Optional[List[Dict[str, str]]] = None,
    include_explanation: bool = True,
    extra_queries: Optional[List[str]] = None,
) -> Tuple[Dict[str, Any], List[Dict[str, str]], Dict[str, Any]]:
    t_claim = time.perf_counter()
    query_extras = list(extra_queries or [])
    if _has_non_english_script(claim):
        translated_query = _translate_claim_for_search(claim)
        if translated_query:
            query_extras.insert(0, translated_query)
    is_time_sensitive = _is_time_sensitive_claim(claim) or any(
        _is_time_sensitive_claim(q) for q in query_extras
    )
    is_local = _is_local_or_regional_claim(claim) or any(
        _is_local_or_regional_claim(q) for q in query_extras
    )

    t_search = time.perf_counter()
    raw_evidence = _gather_fast_evidence(
        claim,
        max_results=6,
        is_time_sensitive=is_time_sensitive,
        is_local=is_local,
        extra_queries=query_extras,
    )
    if seed_evidence:
        raw_evidence = _score_and_tag_evidence(
            list(seed_evidence) + raw_evidence, claim
        )[:8]
    search_ms = round((time.perf_counter() - t_search) * 1000)

    public_evidence = [
        p for s in raw_evidence for p in [_public_evidence_item(s)] if p
    ]

    original_text = next(
        (eq for eq in query_extras if eq and _has_non_english_script(eq)), ""
    )
    t_dec = time.perf_counter()
    decision = _evaluate_claim_with_decision2(
        claim, public_evidence, is_time_sensitive, is_local, original_text=original_text
    )
    used_news_upgrade = False
    # Narrow auto-upgrade for fresh/breaking/local misses: catches ~5-min-old articles
    # without paying Exa auto+news latency or cost on normal claims.
    if (
        decision is not None
        and (is_time_sensitive or is_local)
        and decision["evidence_quality_score"] < 1.0
        and _resolve_exa_api_key()
        and time.time() >= _EXA_EXHAUSTED_UNTIL
    ):
        upgraded = _search_exa_sources(
            claim,
            max_results=5,
            search_type="auto",
            category="news",
            timeout=EXA_NEWS_UPGRADE_TIMEOUT_SECONDS,
            cache_ttl=FAST_NEWS_CACHE_TTL_SECONDS,
        )
        if upgraded:
            used_news_upgrade = True
            raw_evidence = _score_and_tag_evidence(
                upgraded + raw_evidence, claim
            )[:8]
            public_evidence = [
                p for s in raw_evidence for p in [_public_evidence_item(s)] if p
            ]
            re_decision = _evaluate_claim_with_decision2(
                claim, public_evidence, is_time_sensitive, is_local, original_text=original_text
            )
            if re_decision is not None:
                decision = re_decision
    decision_ms = round((time.perf_counter() - t_dec) * 1000)

    if decision is None:
        decision = _evaluate_claim_with_groq_fallback(claim, public_evidence)

    verdict = decision["verdict"]
    policy_note = decision.get("policy_note", "")
    existing_exp = decision.get("explanation", "")
    explain_ms = 0
    explanation_pending = False
    if include_explanation:
        if existing_exp:
            explanation = existing_exp
        else:
            t_exp = time.perf_counter()
            explanation = explain_single_claim_fast(
                claim=claim,
                verdict=verdict,
                evidence_items=public_evidence,
                sensitivity=decision["sensitivity"],
                is_time_sensitive=is_time_sensitive,
                is_local=is_local,
                policy_note=policy_note,
            )
            explain_ms = round((time.perf_counter() - t_exp) * 1000)
    else:
        explanation = existing_exp or _build_fast_placeholder_explanation(
            verdict, public_evidence, policy_note, is_time_sensitive, is_local
        )
        explanation_pending = not bool(existing_exp)

    sources = _dedupe_sources([item.get("url", "") for item in raw_evidence], MAX_WEB_EVIDENCE_SOURCES)
    item = {
        "claim": claim,
        "result": {
            "verdict": verdict,
            "confidence": decision["confidence"],
            "explanation": explanation,
            "explanation_pending": explanation_pending,
            "sources": sources,
            "sensitivity": decision["sensitivity"],
            "is_time_sensitive": is_time_sensitive,
            "is_local": is_local,
            "evidence_quality_score": decision["evidence_quality_score"],
            "freshness_fit": decision["freshness_fit"],
            "location_match": decision["location_match"],
            "policy_note": policy_note,
        },
    }
    timing = {
        "search_ms": search_ms,
        "decision_ms": decision_ms,
        "explain_ms": explain_ms,
        "news_upgrade": used_news_upgrade,
        "total_ms": round((time.perf_counter() - t_claim) * 1000),
    }
    return item, raw_evidence, timing


def _run_fast_text_pipeline(
    text: str,
    input_type: str = "text",
    fast_mode: bool = False,
    seed_evidence: Optional[List[Dict[str, str]]] = None,
) -> Dict[str, Any]:
    t0 = time.perf_counter()
    t_split = time.perf_counter()
    claims, skipped_split = _extract_claims_for_fast_path(text, max_claims=MAX_CLAIMS)
    split_ms = round((time.perf_counter() - t_split) * 1000)

    if not claims:
        return {
            "results": [],
            "timings_ms": {
                "split_ms": split_ms,
                "skipped_split": skipped_split,
                "total_ms": round((time.perf_counter() - t0) * 1000),
            },
            "skipped_split": skipped_split,
        }

    evidence_by_claim: Dict[str, List[Dict[str, Any]]] = {}
    results: List[Dict[str, Any]] = []
    claim_timings: List[Dict[str, Any]] = []

    with ThreadPoolExecutor(max_workers=min(MAX_CLAIMS, len(claims))) as executor:
        futures = [
            executor.submit(
                _verify_single_claim_fast,
                claim,
                seed_evidence,
                not fast_mode,
            )
            for claim in claims
        ]
        for future in futures:
            item, raw_ev, timing = future.result()
            results.append(item)
            evidence_by_claim[_clean_search_query(item["claim"])] = raw_ev
            claim_timings.append(timing)

    enriched = _enrich_fact_check_results(results, evidence_by_claim)
    return {
        "results": enriched,
        "skipped_split": skipped_split,
        "timings_ms": {
            "split_ms": split_ms,
            "skipped_split": skipped_split,
            "claims": claim_timings,
            "total_ms": round((time.perf_counter() - t0) * 1000),
        },
    }


def _should_use_fast_pipeline() -> bool:
    return bool(
        _resolve_exa_api_key()
        or _resolve_gemini_api_key()
        or _resolve_groq_api_key()
    )


def fact_check_text_input(
    text: str, fast_mode: bool = False
) -> Tuple[Dict[str, Any], int]:
    structured_text = _clean_text_preserve_lines(text)
    text = _clean_text(structured_text)
    if not text:
        return {"error": "No text provided"}, 400
    if len(text) > MAX_TEXT_INPUT_CHARS:
        return {
            "error": f"Text is too long. Please keep it under {MAX_TEXT_INPUT_CHARS:,} characters."
        }, 400

    checker, checker_error = _get_checker()
    if checker is None:
        return {
            "error": checker_error
            or "No API key configured (set GROQ_API_KEY and/or GEMINI_API_KEY)"
        }, 500

    timings_ms: Optional[Dict[str, Any]] = None
    use_fast_text = isinstance(checker, FactChecker) and _should_use_fast_pipeline()
    cache_key: Optional[Tuple[Any, ...]] = None
    if use_fast_text:
        cache_key = ("text", bool(fast_mode), text.lower())
        cached = _get_cached_result(cache_key)
        if cached is not None:
            return cached, 200
        pipeline = _run_fast_text_pipeline(
            structured_text, input_type="text", fast_mode=fast_mode
        )
        results = pipeline["results"]
        timings_ms = pipeline["timings_ms"]
    else:
        results = checker.fact_check_text_claims(text)
        if results and hasattr(checker, "refine_results_with_web_evidence"):
            results = checker.refine_results_with_web_evidence(results)
        else:
            results = _enrich_fact_check_results(results)

    response = {
        "original_text": text,
        "claims_found": len(results),
        "claim_breakdown": _build_claim_breakdown(
            "text", results, checker.last_text_error
        ),
        "fact_check_results": results,
        "timestamp": time.time(),
        "fast_mode": bool(fast_mode),
        "explanations_pending": bool(
            fast_mode
            and any(
                (item.get("result") or {}).get("explanation_pending")
                for item in results
                if isinstance(item, dict)
            )
        ),
    }
    if timings_ms is not None:
        response["timings_ms"] = timings_ms
    if checker.last_text_error and not results:
        response["analysis_error"] = checker.last_text_error
    elif use_fast_text and cache_key is not None and results:
        _store_cached_result(cache_key, response, _result_cache_ttl(results))
    return response, 200


def fact_check_image_input(
    image_data_url: Optional[str], image_url: Optional[str]
) -> Tuple[Dict[str, Any], int]:
    image_url = normalize_url(image_url or "") if image_url else None
    if image_url and not is_valid_url(image_url):
        return {"error": "Invalid image URL. Only public http(s) URLs are supported."}, 400

    checker, checker_error = _get_checker()
    if checker is None:
        return {"error": checker_error or "No AI provider API key configured"}, 500

    original_image = image_url or ("data_url" if image_data_url else None)
    use_fast_image = isinstance(checker, FactChecker) and _should_use_fast_pipeline()
    cache_key: Optional[Tuple[Any, ...]] = None
    if use_fast_image:
        digest_source = image_data_url or image_url or ""
        img_hash = hashlib.sha256(digest_source.encode("utf-8", errors="ignore")).hexdigest()
        cache_key = ("image", img_hash)
        cached = _get_cached_result(cache_key)
        if cached is not None:
            return cached, 200

    if not image_data_url and image_url:
        image_data_url = _download_image_as_data_url(image_url)

    results: List[Dict[str, Any]] = []
    gem_err = ""
    if use_fast_image and _resolve_gemini_api_key():
        results, gem_err = _extract_image_claims_multilingual(
            image_url=image_url, image_data_url=image_data_url
        )
    if not results and (not use_fast_image or not _resolve_gemini_api_key() or gem_err):
        results = checker.fact_check_image_content(
            image_url=image_url, image_data_url=image_data_url
        )
    if results and use_fast_image:
        seed = (
            [
                {
                    "url": image_url,
                    "title": "Submitted image",
                    "snippet": "Image submitted by the user for fact-checking.",
                }
            ]
            if image_url
            else None
        )
        evidence_by_claim: Dict[str, List[Dict[str, Any]]] = {}
        new_results: List[Dict[str, Any]] = []
        with ThreadPoolExecutor(max_workers=min(4, len(results))) as ex:
            futs = [
                (
                    str(item.get("claim") or ""),
                    str(item.get("original_text") or ""),
                    ex.submit(
                        _verify_single_claim_fast,
                        re.sub(r"^\[Image\]\s*", "", str(item.get("claim") or ""), flags=re.I),
                        seed,
                        True,
                        [str(item.get("original_text") or "")] if item.get("original_text") else None,
                    ),
                )
                for item in results
                if isinstance(item, dict) and item.get("claim")
            ]
            for orig_claim, raw_orig_text, fut in futs:
                new_item, raw_ev, _ = fut.result()
                if orig_claim.startswith("[Image]") and not str(new_item["claim"]).startswith("[Image]"):
                    new_item["claim"] = f"[Image] {new_item['claim']}"
                if raw_orig_text:
                    new_item["result"]["original_text"] = raw_orig_text
                new_results.append(new_item)
                evidence_by_claim[_clean_search_query(new_item["claim"])] = raw_ev
        results = _enrich_fact_check_results(new_results, evidence_by_claim)
    elif results and hasattr(checker, "refine_results_with_web_evidence"):
        results = checker.refine_results_with_web_evidence(
            results,
            source_urls=[image_url] if image_url else None,
            source_context="Image submitted by the user for fact-checking.",
        )
    else:
        results = _enrich_fact_check_results(results)
    image_analysis_error = checker.last_image_error

    response = {
        "original_image": original_image,
        "claims_found": len(results),
        "claim_breakdown": _build_claim_breakdown(
            "image", results, image_analysis_error
        ),
        "fact_check_results": results,
        "timestamp": time.time(),
        "source_url": image_url or None,
    }
    if image_analysis_error and not results:
        response["image_analysis_error"] = image_analysis_error
    elif use_fast_image and cache_key is not None and results:
        _store_cached_result(cache_key, response, _result_cache_ttl(results))
    return response, 200


def _analyze_single_image_url(api_key: str, image_url: str) -> Dict[str, Any]:
    try:
        checker = FactChecker(api_key=api_key)
        image_data_url = _download_image_as_data_url(image_url)
        checks: List[Dict[str, Any]] = []
        gem_err = ""
        use_gemini_img = (
            bool(getattr(checker, "_is_real_fact_checker", False))
            and _should_use_fast_pipeline()
            and bool(_resolve_gemini_api_key())
        )
        if use_gemini_img:
            checks, gem_err = _extract_image_claims_multilingual(
                image_url=None if image_data_url else image_url,
                image_data_url=image_data_url,
            )
        if not checks and (not use_gemini_img or gem_err):
            checks = checker.fact_check_image_content(
                image_url=None if image_data_url else image_url,
                image_data_url=image_data_url,
            )
        if checker.last_image_error:
            return {
                "image_url": image_url,
                "status": "failed",
                "reason": checker.last_image_error,
                "claims": [],
                "checks": [],
            }
        return {
            "image_url": image_url,
            "status": "ok",
            "claims": [item.get("claim", "") for item in checks if item.get("claim")],
            "checks": checks,
        }
    except Exception as exc:
        return {
            "image_url": image_url,
            "status": "failed",
            "reason": f"{type(exc).__name__}: {exc}",
            "claims": [],
        }


def _analyze_image_urls_with_queue(
    checker: FactChecker, image_urls: List[str]
) -> List[Dict[str, Any]]:
    """Analyze images sequentially to avoid rate-limit exhaustion on free tier."""
    candidates = [url for url in image_urls[:MAX_IMAGES_TO_ANALYZE] if url]
    if not candidates:
        return []

    results: List[Dict[str, Any]] = []
    for image_url in candidates:
        # Rate-limit pause between image analysis calls
        if results:
            time.sleep(GEMINI_INTER_REQUEST_DELAY)
        try:
            result = _analyze_single_image_url(checker.api_key, image_url)
            results.append(result)
        except Exception as exc:
            results.append(
                {
                    "image_url": image_url,
                    "status": "failed",
                    "reason": f"{type(exc).__name__}: {exc}",
                    "claims": [],
                    "checks": [],
                }
            )

    return results


def fact_check_url_input(
    url: str, fast_mode: bool = False
) -> Tuple[Dict[str, Any], int]:
    checker, checker_error = _get_checker()
    if checker is None:
        return {"error": checker_error or "No AI provider API key configured"}, 500

    url = normalize_url(url)
    if not is_valid_url(url):
        return {"error": "Invalid URL. Only http(s) URLs are supported."}, 400

    t_url_start = time.perf_counter()
    content = extract_content_from_url(url)
    extract_ms = round((time.perf_counter() - t_url_start) * 1000)
    text = content.get("text", "")
    title = content.get("title", "")
    image_urls = content.get("image_urls", [])
    image_detection_info = content.get("image_detection_info", {})

    results: List[Dict[str, Any]] = []
    text_analysis_error = ""
    timings_ms: Optional[Dict[str, Any]] = None
    use_fast = isinstance(checker, FactChecker) and _should_use_fast_pipeline()
    seed_evidence = (
        [
            {
                "url": url,
                "title": title or "Original source",
                "snippet": _truncate(text, 600),
            }
        ]
        if text
        else None
    )

    should_analyze_text = bool(text) and (
        not image_urls or _has_substantial_article_text(text) or _has_claim_signal(text)
    )
    image_analysis_results: List[Dict[str, Any]] = []
    image_analysis_skipped_reason = ""
    should_analyze_images = bool(image_urls) and not _has_substantial_article_text(text)
    if image_urls and not should_analyze_images:
        image_analysis_skipped_reason = "Visual analysis skipped because article text was available; image analysis is reserved for image-first posts."

    if use_fast and should_analyze_text and should_analyze_images:
        # Run fast text verification and image claim extraction concurrently to stay well under serverless timeouts.
        with ThreadPoolExecutor(max_workers=2) as executor:
            text_future = executor.submit(
                _run_fast_text_pipeline,
                text,
                "url",
                fast_mode,
                seed_evidence,
            )
            image_future = executor.submit(
                _analyze_image_urls_with_queue,
                checker,
                image_urls,
            )
            pipeline = text_future.result()
            image_analysis_results = image_future.result()
        results.extend(pipeline["results"])
        timings_ms = {"extract_ms": extract_ms, **pipeline["timings_ms"]}
    else:
        if should_analyze_text:
            if use_fast:
                pipeline = _run_fast_text_pipeline(
                    text,
                    input_type="url",
                    fast_mode=fast_mode,
                    seed_evidence=seed_evidence,
                )
                results.extend(pipeline["results"])
                timings_ms = {"extract_ms": extract_ms, **pipeline["timings_ms"]}
            else:
                results.extend(checker.fact_check_text_claims(text))
                text_analysis_error = checker.last_text_error
                if results and image_urls and hasattr(checker, "_rate_limit_pause"):
                    checker._rate_limit_pause()

        if should_analyze_images:
            image_analysis_results = _analyze_image_urls_with_queue(checker, image_urls)

    if should_analyze_images:
        for image_result in image_analysis_results:
            checks = image_result.get("checks", [])
            if isinstance(checks, list):
                for item in checks:
                    if (
                        isinstance(item, dict)
                        and item.get("claim")
                        and item.get("result")
                    ):
                        results.append(item)

    source_fallback = _clean_sources([url])
    if use_fast:
        # Refine any image-derived claims through the fast Exa+RSS+Decision2 path.
        image_claims = [
            item
            for item in results
            if isinstance(item, dict)
            and str(item.get("claim") or "").startswith("[Image]")
            and not (item.get("result") or {}).get("sensitivity")
        ]
        if image_claims:
            evidence_by_claim: Dict[str, List[Dict[str, Any]]] = {}
            refined_map: Dict[int, Dict[str, Any]] = {}
            with ThreadPoolExecutor(max_workers=min(4, len(image_claims))) as ex:
                futs = {
                    ex.submit(
                        _verify_single_claim_fast,
                        re.sub(r"^\[Image\]\s*", "", str(item.get("claim") or ""), flags=re.I),
                        seed_evidence,
                        not fast_mode,
                        [str(item.get("original_text") or "")] if item.get("original_text") else None,
                    ): (id(item), str(item.get("claim") or ""), str(item.get("original_text") or ""))
                    for item in image_claims
                }
                for fut in as_completed(futs):
                    item_id, orig_claim, raw_orig_text = futs[fut]
                    new_item, raw_ev, _ = fut.result()
                    if orig_claim.startswith("[Image]") and not str(new_item["claim"]).startswith("[Image]"):
                        new_item["claim"] = f"[Image] {new_item['claim']}"
                    if raw_orig_text:
                        new_item["result"]["original_text"] = raw_orig_text
                    refined_map[item_id] = new_item
                    evidence_by_claim[_clean_search_query(new_item["claim"])] = raw_ev
            results = [refined_map.get(id(item), item) for item in results]
            results = _enrich_fact_check_results(results, evidence_by_claim)
    elif results and hasattr(checker, "refine_results_with_web_evidence"):
        results = checker.refine_results_with_web_evidence(
            results,
            source_urls=source_fallback,
            source_context=text,
            source_title=title,
        )
    else:
        results = _enrich_fact_check_results(results)

    for item in results:
        result = item.get("result") if isinstance(item, dict) else None
        if isinstance(result, dict):
            result["sources"] = _dedupe_sources(
                _clean_sources(result.get("sources", [])) + source_fallback
            )
    if not use_fast:
        results = _enrich_fact_check_results(results)

    response = {
        "original_text": text,
        "claims_found": len(results),
        "claim_breakdown": _build_claim_breakdown(
            "url", results, text_analysis_error
        ),
        "fact_check_results": results,
        "timestamp": time.time(),
        "source_url": url,
        "source_title": title,
        "images_detected": len(image_urls),
        "debug_image_urls": image_urls[:10],
        "image_analysis_results": image_analysis_results,
        "image_detection_info": image_detection_info,
        "fast_mode": bool(fast_mode),
        "explanations_pending": bool(
            fast_mode
            and any(
                (item.get("result") or {}).get("explanation_pending")
                for item in results
                if isinstance(item, dict)
            )
        ),
    }
    if timings_ms is not None:
        response["timings_ms"] = timings_ms
    if text_analysis_error and not results:
        response["analysis_error"] = text_analysis_error
    if image_analysis_skipped_reason:
        response["image_analysis_skipped_reason"] = image_analysis_skipped_reason

    if image_detection_info.get("image_detected") and not image_urls:
        response["image_detection_message"] = image_detection_info.get("message", "")

    if image_urls:
        response["selected_image_url"] = image_urls[0]
        image_analysis_errors = [
            item.get("reason", "")
            for item in image_analysis_results
            if item.get("status") == "failed" and item.get("reason")
        ]
        if (
            not any(item.get("claim", "").startswith("[Image]") for item in results)
            and image_analysis_errors
        ):
            response["image_analysis_error"] = image_analysis_errors[0]

    return response, 200


def _clean_extension_image_urls(value: Any) -> List[str]:
    if not isinstance(value, list):
        return []
    urls = []
    for item in value:
        if not isinstance(item, str):
            continue
        normalized = _normalize_source_url(item)
        if normalized and is_valid_url(normalized):
            urls.append(normalized)
    return _dedupe_sources(urls, limit=5)


def _extension_source_fallbacks(payload: Dict[str, Any]) -> List[str]:
    urls = []
    for key in ("post_url", "url", "page_url"):
        value = payload.get(key)
        if isinstance(value, str):
            urls.append(value)
    return _dedupe_sources(urls, limit=3)


def _build_extension_context(payload: Dict[str, Any], text: str) -> str:
    context_parts = []
    title = _clean_text(str(payload.get("title") or ""))
    author = _clean_text(str(payload.get("author") or ""))
    platform = _clean_text(str(payload.get("platform") or ""))
    post_url = _normalize_source_url(str(payload.get("post_url") or ""))
    page_url = _normalize_source_url(
        str(payload.get("page_url") or payload.get("url") or "")
    )

    if title:
        context_parts.append(f"Post title: {title}")
    if author:
        context_parts.append(f"Post author: {author}")
    if platform:
        context_parts.append(f"Platform: {platform}")
    if post_url:
        context_parts.append(f"Post URL: {post_url}")
    elif page_url:
        context_parts.append(f"Page URL: {page_url}")
    context_parts.append(f"Visible post text: {text}")
    return _truncate("\n".join(context_parts), MAX_EXTENSION_TEXT_CHARS)


def fact_check_extension_post_input(
    payload: Dict[str, Any]
) -> Tuple[Dict[str, Any], int]:
    raw_text = _clean_text_preserve_lines(str(payload.get("text") or ""))
    if len(raw_text) > MAX_EXTENSION_TEXT_CHARS:
        raw_text = _truncate(raw_text, MAX_EXTENSION_TEXT_CHARS)
    text = _clean_text(raw_text)
    image_urls = _clean_extension_image_urls(payload.get("image_urls"))
    image_url = _normalize_source_url(str(payload.get("image_url") or ""))
    if image_url and not is_valid_url(image_url):
        image_url = ""
    if not image_url and image_urls:
        image_url = image_urls[0]
    screenshot_data_url = payload.get("screenshot_data_url")
    if not isinstance(screenshot_data_url, str) or not screenshot_data_url.startswith(
        "data:image/"
    ):
        screenshot_data_url = None

    if screenshot_data_url and len(screenshot_data_url) > 10 * 1024 * 1024:
        return {
            "error": "Screenshot is too large. Try again with less page content visible."
        }, 400

    if not text and not image_url and not screenshot_data_url:
        return {"error": "No visible post text or image content was provided."}, 400

    checker, checker_error = _get_checker()
    if checker is None:
        return {
            "error": checker_error
            or "No AI provider API key configured. Set GROQ_API_KEY and/or GEMINI_API_KEY."
        }, 500

    source_fallback = _extension_source_fallbacks(payload)
    results: List[Dict[str, Any]] = []
    text_analysis_error = ""
    image_analysis_error = ""

    if text:
        if isinstance(checker, FactChecker) and _should_use_fast_pipeline():
            seed_ext = (
                [
                    {
                        "url": source_fallback[0],
                        "title": _clean_text(str(payload.get("title") or "")) or "Original post",
                        "snippet": _truncate(text, 600),
                    }
                ]
                if source_fallback
                else None
            )
            results.extend(
                _run_fast_text_pipeline(
                    raw_text,
                    input_type="extension",
                    fast_mode=False,
                    seed_evidence=seed_ext,
                )["results"]
            )
        else:
            context = _build_extension_context(payload, text)
            results.extend(checker.fact_check_text_claims(context))
            text_analysis_error = checker.last_text_error
            if results and (image_url or screenshot_data_url):
                checker._rate_limit_pause()

    should_analyze_image = bool(screenshot_data_url) and (
        not results or not _has_claim_signal(text)
    )
    if should_analyze_image:
        results.extend(
            checker.fact_check_image_content(
                image_url=None,
                image_data_url=screenshot_data_url,
                max_claims=min(3, MAX_IMAGE_CLAIMS),
            )
        )
        image_analysis_error = checker.last_image_error
    elif image_url and not results:
        results.extend(
            checker.fact_check_image_content(
                image_url=image_url,
                image_data_url=None,
                max_claims=min(3, MAX_IMAGE_CLAIMS),
            )
        )
        image_analysis_error = checker.last_image_error

    if isinstance(checker, FactChecker) and _should_use_fast_pipeline():
        unrefined = [
            item
            for item in results
            if isinstance(item, dict)
            and item.get("claim")
            and not (item.get("result") or {}).get("sensitivity")
        ]
        if unrefined:
            evidence_by_claim: Dict[str, List[Dict[str, Any]]] = {}
            refined_map: Dict[int, Dict[str, Any]] = {}
            with ThreadPoolExecutor(max_workers=min(4, len(unrefined))) as ex:
                futs = {
                    ex.submit(
                        _verify_single_claim_fast,
                        re.sub(r"^\[Image\]\s*", "", str(item.get("claim") or ""), flags=re.I),
                        None,
                        True,
                    ): (id(item), str(item.get("claim") or ""))
                    for item in unrefined
                }
                for fut in as_completed(futs):
                    item_id, orig_claim = futs[fut]
                    new_item, raw_ev, _ = fut.result()
                    if orig_claim.startswith("[Image]") and not str(new_item["claim"]).startswith("[Image]"):
                        new_item["claim"] = f"[Image] {new_item['claim']}"
                    refined_map[item_id] = new_item
                    evidence_by_claim[_clean_search_query(new_item["claim"])] = raw_ev
            results = [refined_map.get(id(item), item) for item in results]
            results = _enrich_fact_check_results(results, evidence_by_claim)
    elif results and hasattr(checker, "refine_results_with_web_evidence"):
        results = checker.refine_results_with_web_evidence(
            results,
            source_urls=source_fallback,
            source_context=text,
            source_title=_clean_text(str(payload.get("title") or "")),
        )
    else:
        results = _enrich_fact_check_results(results)

    for item in results:
        result = item.get("result") if isinstance(item, dict) else None
        if isinstance(result, dict):
            result["sources"] = _dedupe_sources(
                _clean_sources(result.get("sources", [])) + source_fallback,
                MAX_WEB_EVIDENCE_SOURCES,
            )
    results = _enrich_fact_check_results(results)

    response = {
        "original_text": text,
        "claims_found": len(results),
        "claim_breakdown": _build_claim_breakdown(
            "extension", results, text_analysis_error or image_analysis_error
        ),
        "fact_check_results": results,
        "timestamp": time.time(),
        "source_url": source_fallback[0] if source_fallback else None,
        "source_title": _clean_text(str(payload.get("title") or "")),
        "platform": _clean_text(str(payload.get("platform") or "")) or "unknown",
        "extraction": {
            "method": _clean_text(str(payload.get("extraction_method") or "dom")),
            "text_length": len(text),
            "images_detected": len(image_urls)
            + (1 if image_url and image_url not in image_urls else 0),
            "screenshot_used": bool(should_analyze_image),
        },
        "debug_image_urls": image_urls,
    }
    if text_analysis_error and not results:
        response["analysis_error"] = text_analysis_error
    if image_analysis_error and not results:
        response["image_analysis_error"] = image_analysis_error
    return response, 200
