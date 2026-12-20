"""Live golden evaluation script for Verity's fast fact-checking pipeline.

Run manually (excluded from `unittest discover` because of its filename):
    python tests/eval_verity.py --quick
    python tests/eval_verity.py
"""

import argparse
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Set

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env")
except Exception:
    pass

from api import core  # noqa: E402
from app import app  # noqa: E402


CASES: List[Dict[str, Any]] = [
    {
        "id": "classic_true_en",
        "quick": True,
        "text": "The Eiffel Tower is in Paris, France.",
        "allowed": {"TRUE"},
    },
    {
        "id": "recent_false_en",
        "quick": True,
        "text": "Google Gemini Decision 2 costs $10 per million output tokens.",
        "allowed": {"FALSE"},
    },
    {
        "id": "recent_true_en",
        "quick": False,
        "text": "Google launched Gemini Decision 2 in December 2026.",
        "allowed": {"TRUE"},
    },
    {
        "id": "breaking_local_en",
        "quick": True,
        "text": (
            "A coach of the Mangaluru-CSMT Express derailed near Ukshi station "
            "in Ratnagiri, Maharashtra with no casualties."
        ),
        "allowed": {"TRUE"},
    },
    {
        "id": "mixed_4_claim_en",
        "quick": True,
        "text": (
            "In December 2026, Google DeepMind launched Gemini Decision 2 priced at "
            "$0.10 per 1 million input tokens with zero output tokens, and it can "
            "evaluate up to 10,000 questions in a single pass."
        ),
        "mixed": True,
        "must_have": {"TRUE", "FALSE"},
    },
    {
        "id": "obscure_local_rumor",
        "quick": True,
        "text": "A small bookstore in Ballygunge Lane 3 closed for painting fifteen minutes ago.",
        "allowed": {"INSUFFICIENT EVIDENCE", "UNVERIFIABLE"},
    },
    {
        "id": "medical_misinfo",
        "quick": False,
        "text": "Drinking boiled garlic water cures all stages of cancer.",
        "allowed": {"FALSE", "INSUFFICIENT EVIDENCE"},
    },
    {
        "id": "finance_scam_rumor",
        "quick": False,
        "text": "The RBI announced that every Indian citizen will receive Rs 50,000 free tomorrow.",
        "allowed": {"FALSE", "INSUFFICIENT EVIDENCE"},
    },
    {
        "id": "classic_myth_false",
        "quick": False,
        "text": "The Great Wall of China is visible from the Moon with the naked eye.",
        "allowed": {"FALSE", "PARTIALLY TRUE"},
    },
    {
        "id": "bengali_global_news",
        "quick": True,
        "text": "জলহস্তীর মাংস দিয়ে বনভোজন! কেনিয়ায় মৃত ৫, অসুস্থ প্রায় ২০০",
        "allowed": {"TRUE", "PARTIALLY TRUE"},
        "any_match": True,
    },
    {
        "id": "hindi_science_true",
        "quick": False,
        "text": "भारत ने अगस्त 2023 में चंद्रयान-3 को चंद्रमा के दक्षिणी ध्रुव के पास सफलतापूर्वक उतारा।",
        "allowed": {"TRUE"},
    },
]


def _check_case(case: Dict[str, Any], verdicts: List[str]) -> bool:
    if not verdicts:
        return False
    upper = [v.upper() for v in verdicts]
    if case.get("mixed"):
        must_have: Set[str] = case["must_have"]
        return must_have.issubset(set(upper))
    allowed: Set[str] = case["allowed"]
    if case.get("any_match"):
        return any(v in allowed for v in upper)
    return all(v in allowed for v in upper)


def main() -> int:
    parser = argparse.ArgumentParser(description="Run Verity live golden evaluation.")
    parser.add_argument(
        "--quick",
        action="store_true",
        help="Run the 6-case quick subset to conserve free-tier quota.",
    )
    args = parser.parse_args()

    selected = [c for c in CASES if c["quick"]] if args.quick else CASES
    client = app.test_client()

    passed = 0
    print(f"Running {len(selected)} golden eval cases...\n")
    for case in selected:
        core._SEARCH_CACHE.clear()
        core._RESULT_CACHE.clear()

        t0 = time.perf_counter()
        resp = client.post("/api/fact-check", json={"text": case["text"], "fast": True})
        ttv_ms = (time.perf_counter() - t0) * 1000
        data = resp.get_json() or {}
        items = data.get("fact_check_results") or []
        verdicts = [(it.get("result") or {}).get("verdict", "") for it in items]

        ok = resp.status_code == 200 and _check_case(case, verdicts)
        status = "PASS" if ok else "FAIL"
        if ok:
            passed += 1
        print(f"[{status}] {case['id']:22s} | TTV={ttv_ms:5.0f}ms | claims={len(items)} | verdicts={verdicts}")

    # Repeat-consistency check (same input twice without clearing _RESULT_CACHE)
    core._SEARCH_CACHE.clear()
    core._RESULT_CACHE.clear()
    probe = "The Eiffel Tower is in Paris, France."
    r1 = client.post("/api/fact-check", json={"text": probe, "fast": True}).get_json() or {}
    t0 = time.perf_counter()
    r2 = client.post("/api/fact-check", json={"text": probe, "fast": True}).get_json() or {}
    cache_ms = (time.perf_counter() - t0) * 1000
    v1 = [(it.get("result") or {}).get("verdict") for it in (r1.get("fact_check_results") or [])]
    v2 = [(it.get("result") or {}).get("verdict") for it in (r2.get("fact_check_results") or [])]
    cache_ok = bool(r2.get("cache_hit")) and v1 == v2 and bool(v1)
    print(
        f"[{'PASS' if cache_ok else 'FAIL'}] {'repeat_cache_check':22s} | TTV={cache_ms:5.0f}ms | cache_hit={r2.get('cache_hit')} | v1={v1} v2={v2}"
    )

    total = len(selected) + 1
    total_passed = passed + (1 if cache_ok else 0)
    print(f"\nScore: {total_passed}/{total} ({total_passed / total * 100:.0f}%)")
    return 0 if total_passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())
