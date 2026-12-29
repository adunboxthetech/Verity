import unittest
from unittest.mock import MagicMock, patch

from api import core
from app import app


class FastPipelineTests(unittest.TestCase):
    def setUp(self):
        core._SEARCH_CACHE.clear()
        core._RESULT_CACHE.clear()
        core._EXA_EXHAUSTED_UNTIL = 0.0

    def test_simple_claim_skips_split_while_nuanced_does_not(self):
        self.assertTrue(
            core._looks_obviously_single_claim("The Eiffel Tower is in Paris.")
        )
        self.assertFalse(
            core._looks_obviously_single_claim(
                "Google launched Gemini Decision 2 in December 2026, and it costs $10 per million output tokens."
            )
        )
        self.assertFalse(
            core._looks_obviously_single_claim(
                "First sentence is true. Second sentence is false."
            )
        )

    def test_locale_detection_handles_indic_scripts(self):
        self.assertEqual(core._detect_news_locale("কলকাতা খবর আজকের"), ("bn-IN", "IN", "IN:bn"))
        self.assertEqual(core._detect_news_locale("आज की ताज़ा खबर"), ("hi-IN", "IN", "IN:hi"))
        self.assertEqual(core._detect_news_locale("Breaking Kolkata news"), ("en-IN", "IN", "IN:en"))

    def test_regional_outlets_receive_credible_authority_scores(self):
        for url in [
            "https://www.anandabazar.com/west-bengal/story",
            "https://eisamay.com/west-bengal-news/kolkata-news",
            "https://bengali.news18.com/news/west-bengal/story",
            "https://city.imd.gov.in/citywx/citywxnew.php?id=42809",
        ]:
            with self.subTest(url=url):
                score, tier, _ = core._source_authority_score(url, "general_news")
                self.assertIn(tier, {"primary", "reputable"})
                self.assertGreaterEqual(score, 60)

    def test_decision2_absence_of_coverage_never_marks_false(self):
        fake_answers = {
            "verdict": {"choice": "FALSE", "confidence": 0.78},
            "evidence_quality": {"score": 0.2},
            "sensitivity": {"choice": "LOW"},
            "freshness_fit": {"noul": 0.9},
            "location_match": {"noul": 0.9},
        }
        with patch("api.core._call_gemini_decisions", return_value=fake_answers):
            result = core._evaluate_claim_with_decision2(
                "A small road closed in a rural village in Hooghly",
                [],
                is_time_sensitive=True,
                is_local=True,
            )

        self.assertEqual(result["verdict"], "INSUFFICIENT EVIDENCE")
        self.assertIn("absence of coverage", result["policy_note"].lower())

    def test_decision2_high_sensitivity_requires_corroboration_or_primary(self):
        fake_answers = {
            "verdict": {"choice": "TRUE", "confidence": 0.91},
            "evidence_quality": {"score": 1.6},
            "sensitivity": {"choice": "HIGH"},
            "freshness_fit": {"noul": 0.95},
            "location_match": {"noul": 0.95},
        }
        single_source = [
            {
                "url": "https://www.livemint.com/story",
                "host": "livemint.com",
                "tier": "reputable",
                "authority_score": 64,
                "title": "Single report",
                "snippet": "Reported by one outlet.",
            }
        ]
        two_sources = single_source + [
            {
                "url": "https://news.google.com/rss/articles/abc",
                "host": "thehindu.com",
                "tier": "reputable",
                "authority_score": 64,
                "title": "Second report",
                "snippet": "Confirmed independently.",
            }
        ]
        with patch("api.core._call_gemini_decisions", return_value=fake_answers):
            clamped = core._evaluate_claim_with_decision2(
                "New medical drug cures diabetes",
                single_source,
                is_time_sensitive=False,
                is_local=False,
            )
            confirmed = core._evaluate_claim_with_decision2(
                "New medical drug cures diabetes",
                two_sources,
                is_time_sensitive=False,
                is_local=False,
            )

        self.assertEqual(clamped["verdict"], "INSUFFICIENT EVIDENCE")
        self.assertIn("two independent credible sources", clamped["policy_note"].lower())
        self.assertEqual(confirmed["verdict"], "TRUE")

    def test_decision2_clamps_stale_and_wrong_location_evidence(self):
        stale = {
            "verdict": {"choice": "TRUE", "confidence": 0.88},
            "evidence_quality": {"score": 1.5},
            "sensitivity": {"choice": "LOW"},
            "freshness_fit": {"noul": 0.2},
            "location_match": {"noul": 0.9},
        }
        wrong_place = {
            "verdict": {"choice": "TRUE", "confidence": 0.88},
            "evidence_quality": {"score": 1.5},
            "sensitivity": {"choice": "LOW"},
            "freshness_fit": {"noul": 0.9},
            "location_match": {"noul": 0.2},
        }
        ev = [{"url": "https://www.thehindu.com/old", "host": "thehindu.com", "tier": "reputable", "authority_score": 64}]
        with patch("api.core._call_gemini_decisions", return_value=stale):
            res_stale = core._evaluate_claim_with_decision2("Train derailed today", ev, True, True)
        with patch("api.core._call_gemini_decisions", return_value=wrong_place):
            res_loc = core._evaluate_claim_with_decision2("Kolkata metro halted", ev, True, True)

        self.assertEqual(res_stale["verdict"], "INSUFFICIENT EVIDENCE")
        self.assertEqual(res_loc["verdict"], "INSUFFICIENT EVIDENCE")

    def test_exa_402_triggers_free_tier_cooldown(self):
        fake_resp = MagicMock(status_code=402)
        fake_session = MagicMock()
        fake_session.post.return_value = fake_resp
        with (
            patch("api.core._resolve_exa_api_key", return_value="exa-test-key"),
            patch("api.core._get_http_session", return_value=fake_session),
        ):
            first = core._search_exa_sources("Test claim", max_results=3)
            second = core._search_exa_sources("Test claim two", max_results=3)

        self.assertEqual(first, [])
        self.assertEqual(second, [])
        self.assertEqual(fake_session.post.call_count, 1)

    def test_health_and_explain_routes(self):
        client = app.test_client()
        health = client.get("/api/health")
        self.assertEqual(health.status_code, 200)
        body = health.get_json()
        self.assertIn("exa_api_key_set", body)
        self.assertIn("decision_model", body)
        self.assertIn("search_provider", body)

        bad_explain = client.post("/api/fact-check/explain", json={})
        self.assertEqual(bad_explain.status_code, 400)

        with patch("api.core.explain_single_claim_fast", return_value="Confirmed by nasa.gov."):
            ok_explain = client.post(
                "/api/fact-check/explain",
                json={
                    "claims": [
                        {
                            "claim": "NASA landed Perseverance on Mars.",
                            "verdict": "TRUE",
                            "evidence": [{"url": "https://www.nasa.gov/mars", "host": "nasa.gov"}],
                        }
                    ]
                },
            )
        self.assertEqual(ok_explain.status_code, 200)
        self.assertEqual(
            ok_explain.get_json()["explanations"][0]["explanation"],
            "Confirmed by nasa.gov.",
        )

    def test_evidence_profile_counts_distinct_publisher_hosts_for_rss(self):
        ev = [
            {
                "url": "https://news.google.com/rss/articles/1",
                "host": "thehindu.com",
                "tier": "reputable",
                "authority_score": 64,
            },
            {
                "url": "https://news.google.com/rss/articles/2",
                "host": "livemint.com",
                "tier": "reputable",
                "authority_score": 64,
            },
        ]
        profile = core._evidence_profile(ev, "general_news")
        self.assertEqual(profile["distinct_hosts"], 2)
        self.assertEqual(profile["strong_source_count"], 2)
        self.assertEqual(profile["quality"], "strong")

    def test_irrelevant_reputable_sources_downgrade_evidence_profile_badge(self):
        results = [
            {
                "claim": "A bookstore in Ballygunge closed 15 minutes ago.",
                "result": {
                    "verdict": "INSUFFICIENT EVIDENCE",
                    "confidence": 95,
                    "explanation": "Unrelated hits.",
                    "evidence_quality_score": 0.16,
                    "sources": [
                        "https://www.telegraphindia.com/story",
                        "https://www.thehindu.com/story",
                    ],
                },
            }
        ]
        enriched = core._enrich_fact_check_results(results)
        self.assertEqual(enriched[0]["result"]["evidence_profile"]["quality"], "limited")

    def test_obviously_multi_claim_skips_complexity_router(self):
        text = (
            "In December 2026, Google DeepMind launched Gemini Decision 2 priced at "
            "$0.10 per 1 million input tokens, and it can evaluate up to 10,000 questions."
        )
        self.assertTrue(core._looks_obviously_multi_claim(text))
        with (
            patch("api.core._call_gemini_decisions") as mock_dec,
            patch("api.core._split_claims_fast", return_value=["c1", "c2"]) as mock_split,
        ):
            claims, skipped = core._extract_claims_for_fast_path(text)
        self.assertEqual(claims, ["c1", "c2"])
        self.assertFalse(skipped)
        mock_dec.assert_not_called()
        mock_split.assert_called_once()

    def test_bing_news_rss_unwraps_apiclick_destinations(self):
        xml = """<?xml version="1.0" encoding="utf-8"?>
        <rss version="2.0" xmlns:News="http://www.bing.com/schema/news">
          <channel>
            <item>
              <title>First story</title>
              <News:Source>NASA</News:Source>
              <link>https://www.bing.com/news/apiclick.aspx?ref=FexRss&amp;url=https%3A%2F%2Fwww.nasa.gov%2Ffirst</link>
              <description>First snippet.</description>
            </item>
            <item>
              <title>Second story</title>
              <link>https://www.bing.com/news/apiclick.aspx?ref=FexRss&amp;url=https%3A%2F%2Fwww.esa.int%2Fsecond</link>
              <description>Second snippet.</description>
            </item>
          </channel>
        </rss>"""
        fake_resp = MagicMock(status_code=200, text=xml)
        fake_session = MagicMock()
        fake_session.get.return_value = fake_resp
        with patch("api.core._get_http_session", return_value=fake_session):
            items = core._search_bing_news_rss("NASA space update", max_results=4)
        ranked = core._score_and_tag_evidence(items, "NASA space update")
        by_url = {item["url"]: core._public_evidence_item(item) for item in ranked}
        self.assertEqual(by_url["https://www.nasa.gov/first"]["publisher_name"], "NASA")
        self.assertNotIn("publisher_name", by_url["https://www.esa.int/second"])
        self.assertEqual(
            {item["url"] for item in ranked},
            {"https://www.nasa.gov/first", "https://www.esa.int/second"},
        )

    def test_split_claims_fast_falls_back_to_gemini_without_groq_key(self):
        with (
            patch("api.core._resolve_groq_api_key", return_value=""),
            patch("api.core._call_groq_fast_json") as mock_groq,
            patch(
                "api.core._call_gemini_fast_json",
                return_value={"claims": ["Paris is in France.", "Berlin is in Germany."]},
            ) as mock_gem,
        ):
            claims = core._split_claims_fast("Paris is in France.\nBerlin is in Germany.")
        self.assertEqual(claims, ["Paris is in France.", "Berlin is in Germany."])
        mock_groq.assert_not_called()
        mock_gem.assert_called_once()

    def test_split_claims_fast_preserves_valid_empty_list(self):
        with (
            patch("api.core._resolve_groq_api_key", return_value="groq-key"),
            patch("api.core._call_groq_fast_json", return_value={"claims": []}),
        ):
            claims = core._split_claims_fast("Hello, how are you?")
        self.assertEqual(claims, [])

    def test_extract_claims_preserves_newlines_during_routing(self):
        text = "Paris is in France\nBerlin is in Germany"
        with patch(
            "api.core._split_claims_fast",
            return_value=["Paris is in France", "Berlin is in Germany"],
        ) as mock_split:
            claims, skipped = core._extract_claims_for_fast_path(text)
        self.assertFalse(skipped)
        self.assertEqual(claims, ["Paris is in France", "Berlin is in Germany"])
        mock_split.assert_called_once()

    def test_explain_claims_batch_keeps_all_combined_claims_and_full_identity(self):
        long_claim = "Claim text " + ("word " * 120)
        payload = [{"claim": long_claim, "verdict": "TRUE", "evidence": []}] + [
            {"claim": f"Claim {i}", "verdict": "TRUE", "evidence": []}
            for i in range(1, 7)
        ]
        seen_inputs = []

        def fake_explain(claim, **kwargs):
            seen_inputs.append(claim)
            return "Explained."

        with patch("api.core.explain_single_claim_fast", side_effect=fake_explain):
            body, status = core.explain_claims_batch(payload)

        self.assertEqual(status, 200)
        self.assertEqual(len(body["explanations"]), 7)
        self.assertEqual(body["explanations"][0]["claim"], core._clean_text(long_claim))
        self.assertLessEqual(len(seen_inputs[0]), 501)

    def test_enrich_preserves_existing_public_evidence_when_map_misses(self):
        existing = [
            {
                "url": "https://news.google.com/rss/articles/xyz",
                "host": "thehindu.com",
                "title": "Local report",
                "snippet": "Detailed snippet kept intact.",
                "tier": "reputable",
                "authority_score": 64,
                "notes": "Reputable reporting source.",
                "published_at": "2026-12-20T12:00:00+00:00",
            }
        ]
        results = [
            {
                "claim": "Existing fast-checked claim",
                "result": {
                    "verdict": "TRUE",
                    "confidence": 92,
                    "explanation": "Supported.",
                    "sources": ["https://news.google.com/rss/articles/xyz"],
                    "evidence": existing,
                },
            }
        ]
        enriched = core._enrich_fact_check_results(results, {})
        ev = enriched[0]["result"]["evidence"]
        self.assertEqual(ev[0]["host"], "thehindu.com")
        self.assertEqual(ev[0]["snippet"], "Detailed snippet kept intact.")
        self.assertEqual(ev[0]["published_at"], "2026-12-20T12:00:00+00:00")

    def test_has_claim_signal_accepts_news_headlines_and_skips_short_titles(self):
        self.assertTrue(
            core._has_claim_signal(
                "Google's Sergey Brin Takes AI Control, Employees Bypass Sundar Pichai For Chips: Report https://www.ndtv.com/story"
            )
        )
        self.assertFalse(core._has_claim_signal("The fall of Chegg"))

    def test_post_groq_retries_without_json_mode_on_json_validate_failed(self):
        import io
        import json as _json
        from urllib import error as urllib_error

        checker = core.FactChecker(api_key="", groq_api_key="groq-key")
        sent_payloads = []

        class _FakeResp:
            status = 200
            headers = {}

            def read(self):
                return _json.dumps(
                    {"choices": [{"message": {"content": '```json\n{"claims": []}\n```'}}]}
                ).encode("utf-8")

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def fake_urlopen(req, timeout=0):
            body = _json.loads(req.data.decode("utf-8"))
            sent_payloads.append(body)
            if len(sent_payloads) == 1:
                raise urllib_error.HTTPError(
                    req.full_url,
                    400,
                    "Bad Request",
                    {},
                    io.BytesIO(
                        b'{"error":{"message":"Failed to generate JSON. Please adjust your prompt.","code":"json_validate_failed"}}'
                    ),
                )
            return _FakeResp()

        with patch("api.core.urllib_request.urlopen", side_effect=fake_urlopen):
            resp = checker._post_groq(
                {
                    "messages": [{"role": "user", "content": "test"}],
                    "response_format": {"type": "json_object"},
                },
                use_vision=True,
            )

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(sent_payloads), 2)
        self.assertIn("response_format", sent_payloads[0])
        self.assertNotIn("response_format", sent_payloads[1])

    def test_multilingual_script_detection_and_dual_query_retrieval(self):
        self.assertTrue(core._has_non_english_script("জলহস্তীর মাংস দিয়ে বনভোজন!"))
        self.assertFalse(core._has_non_english_script("Five people died in Kenya."))

        seen_queries = []

        def fake_exa(query, **kwargs):
            seen_queries.append(query)
            return [
                {
                    "url": "https://www.bbc.com/news/world-africa-example",
                    "title": "Five die in Kenya after eating hippo meat",
                    "snippet": "Five people died and nearly 200 fell ill in Kenya.",
                }
            ]

        with (
            patch("api.core._resolve_exa_api_key", return_value="exa-key"),
            patch("api.core._search_exa_sources", side_effect=fake_exa),
            patch("api.core._search_google_news_rss", return_value=[]),
            patch("api.core._search_bing_news_rss", return_value=[]),
        ):
            items = core._gather_fast_evidence(
                "জলহস্তীর মাংস দিয়ে বনভোজন! কেনিয়ায় মৃত ৫, অসুস্থ প্রায় ২০০",
                extra_queries=["Picnic with hippopotamus meat 5 dead nearly 200 sick Kenya"],
            )

        self.assertEqual(len(items), 1)
        self.assertIn("জলহস্তীর মাংস দিয়ে বনভোজন! কেনিয়ায় মৃত ৫, অসুস্থ প্রায় ২০০", seen_queries)
        self.assertIn("Picnic with hippopotamus meat 5 dead nearly 200 sick Kenya", seen_queries)

    def test_gemini_multilingual_image_extraction_skips_groq_on_valid_empty(self):
        fake_checker = MagicMock(spec=core.FactChecker)
        fake_checker.last_image_error = ""
        with (
            patch("api.core._get_checker", return_value=(fake_checker, None)),
            patch("api.core._should_use_fast_pipeline", return_value=True),
            patch("api.core._resolve_gemini_api_key", return_value="gem-key"),
            patch("api.core._extract_image_claims_multilingual", return_value=([], "")),
        ):
            resp, status = core.fact_check_image_input("data:image/png;base64,abc", None)
        self.assertEqual(status, 200)
        self.assertEqual(resp["claims_found"], 0)
        fake_checker.fact_check_image_content.assert_not_called()

    def test_partially_true_explanation_prompt_requires_calling_out_mismatch(self):
        captured = {}

        def fake_groq(prompt, **kwargs):
            captured["prompt"] = prompt
            return {"explanation": "Deaths are confirmed, but sources do not describe a picnic."}

        with patch("api.core._call_groq_fast_json", side_effect=fake_groq):
            out = core.explain_single_claim_fast(
                claim="Picnic with hippo meat killed 5 in Kenya.",
                verdict="PARTIALLY TRUE",
                evidence_items=[{"url": "https://www.bbc.com/story", "host": "bbc.com", "title": "Five die"}],
            )
        self.assertIn("BOTH what the evidence confirms AND the exact detail", captured["prompt"])
        self.assertIn("picnic", out)

    def test_score_and_tag_evidence_breaks_ties_deterministically(self):
        items = [
            {"url": "https://www.reuters.com/story-b", "title": "Story B", "snippet": "Text"},
            {"url": "https://www.apnews.com/story-a", "title": "Story A", "snippet": "Text"},
        ]
        order_1 = [i["url"] for i in core._score_and_tag_evidence(items, "generic query")]
        order_2 = [i["url"] for i in core._score_and_tag_evidence(list(reversed(items)), "generic query")]
        self.assertEqual(order_1, order_2)
        self.assertEqual(order_1[0], "https://www.apnews.com/story-a")

    def test_text_result_cache_returns_copy_and_skips_errors(self):
        fake_pipeline = {
            "results": [
                {
                    "claim": "Paris is in France.",
                    "result": {
                        "verdict": "TRUE",
                        "confidence": 99,
                        "explanation": "Confirmed.",
                        "sources": ["https://www.britannica.com/place/Paris"],
                        "is_time_sensitive": False,
                    },
                }
            ],
            "timings_ms": {"total_ms": 100},
        }
        with (
            patch("api.core._should_use_fast_pipeline", return_value=True),
            patch("api.core._run_fast_text_pipeline", return_value=fake_pipeline) as mock_run,
            patch("api.core._get_checker", return_value=(core.FactChecker(api_key="g", groq_api_key="q"), None)),
        ):
            r1, s1 = core.fact_check_text_input("Paris is in France.", fast_mode=True)
            r1["fact_check_results"][0]["result"]["verdict"] = "MUTATED"
            r2, s2 = core.fact_check_text_input("paris   is in france.", fast_mode=True)

        self.assertEqual((s1, s2), (200, 200))
        self.assertEqual(mock_run.call_count, 1)
        self.assertTrue(r2.get("cache_hit"))
        self.assertEqual(r2["fact_check_results"][0]["result"]["verdict"], "TRUE")

        # Empty/error results must not be cached.
        core._RESULT_CACHE.clear()
        with (
            patch("api.core._should_use_fast_pipeline", return_value=True),
            patch("api.core._run_fast_text_pipeline", return_value={"results": [], "timings_ms": {}}) as mock_empty,
            patch("api.core._get_checker", return_value=(core.FactChecker(api_key="g", groq_api_key="q"), None)),
        ):
            core.fact_check_text_input("Empty claim", fast_mode=True)
            core.fact_check_text_input("Empty claim", fast_mode=True)
        self.assertEqual(mock_empty.call_count, 2)

    def test_image_result_cache_uses_content_hash(self):
        extracted = [
            {
                "claim": "[Image] Test fact",
                "result": {"verdict": "TRUE", "confidence": 90, "explanation": "ok", "sources": []},
            }
        ]
        verified = (
            {
                "claim": "Test fact",
                "result": {
                    "verdict": "TRUE",
                    "confidence": 90,
                    "explanation": "Verified.",
                    "sources": ["https://www.bbc.com/news"],
                    "is_time_sensitive": True,
                },
            },
            [{"url": "https://www.bbc.com/news", "title": "BBC", "snippet": "Text"}],
            {"total_ms": 50},
        )
        with (
            patch("api.core._should_use_fast_pipeline", return_value=True),
            patch("api.core._resolve_gemini_api_key", return_value="gem-key"),
            patch("api.core._get_checker", return_value=(core.FactChecker(api_key="g", groq_api_key="q"), None)),
            patch("api.core._extract_image_claims_multilingual", return_value=(extracted, "")) as mock_ocr,
            patch("api.core._verify_single_claim_fast", return_value=verified) as mock_verify,
        ):
            r1, s1 = core.fact_check_image_input("data:image/png;base64,samebytes", None)
            r2, s2 = core.fact_check_image_input("data:image/png;base64,samebytes", None)

        self.assertEqual((s1, s2), (200, 200))
        self.assertEqual(mock_ocr.call_count, 1)
        self.assertEqual(mock_verify.call_count, 1)
        self.assertFalse(r1.get("cache_hit", False))
        self.assertTrue(r2.get("cache_hit"))
        # Time-sensitive results use the shorter TTL.
        self.assertEqual(core._result_cache_ttl(r1["fact_check_results"]), core.FAST_NEWS_CACHE_TTL_SECONDS)

    def test_true_explanation_prompt_includes_nuance_note_guidance(self):
        captured = {}

        def fake_groq(prompt, **kwargs):
            captured["prompt"] = prompt
            return {"explanation": "Confirmed by apnews.com; reports describe shared carcass meat rather than a picnic."}

        with patch("api.core._call_groq_fast_json", side_effect=fake_groq):
            out = core.explain_single_claim_fast(
                claim="A picnic with hippopotamus meat killed 5 in Kenya.",
                verdict="TRUE",
                evidence_items=[{"url": "https://apnews.com/story", "host": "apnews.com", "title": "Five die"}],
            )
        self.assertIn("briefly note that nuance", captured["prompt"])
        self.assertIn("without contradicting the TRUE verdict", captured["prompt"])
        self.assertIn("apnews.com", out)


if __name__ == "__main__":
    unittest.main()
