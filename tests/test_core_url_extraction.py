import json
import unittest
from unittest.mock import patch

from api import core


class UrlExtractionTests(unittest.TestCase):
    def test_default_headers_do_not_request_brotli(self):
        self.assertNotIn("br", core.DEFAULT_HEADERS.get("Accept-Encoding", ""))

    @patch("api.core._fetch_html")
    @patch("api.core._extract_reddit")
    def test_reddit_adapter_with_image_skips_html_fallback(self, extract_reddit, fetch_html):
        extract_reddit.return_value = {
            "text": "The fall of Chegg",
            "title": "The fall of Chegg",
            "images": ["https://i.redd.it/example.jpeg"],
        }

        result = core.extract_content_from_url("https://www.reddit.com/r/test/comments/abc/example/")

        fetch_html.assert_not_called()
        self.assertEqual(result["text"], "The fall of Chegg")
        self.assertEqual(result["image_urls"], ["https://i.redd.it/example.jpeg"])

    @patch("api.core.requests.get")
    def test_reddit_json_falls_back_to_api_reddit(self, requests_get):
        class FakeResponse:
            def __init__(self, status_code, payload=None):
                self.status_code = status_code
                self._payload = payload

            def json(self):
                return self._payload

        payload = [{
            "data": {
                "children": [{
                    "data": {
                        "title": "The fall of Chegg",
                        "selftext": "",
                        "url_overridden_by_dest": "https://i.redd.it/example.jpeg",
                        "preview": {"images": []},
                    }
                }]
            }
        }]
        requests_get.side_effect = [
            FakeResponse(403),
            FakeResponse(200, payload),
        ]

        result = core._extract_reddit_json("https://www.reddit.com/r/test/comments/abc/example/")

        self.assertEqual(result["title"], "The fall of Chegg")
        self.assertEqual(result["images"], ["https://i.redd.it/example.jpeg"])
        self.assertIn("api.reddit.com", requests_get.call_args_list[1].args[0])

    @patch("api.core.requests.get")
    def test_reddit_old_html_extracts_primary_image(self, requests_get):
        class FakeResponse:
            status_code = 200
            url = "https://old.reddit.com/r/test/comments/abc/example/"
            text = """
            <div class="thing" data-fullname="t3_abc" data-url="https://i.redd.it/example.jpeg">
              <a class="title may-blank outbound" href="https://i.redd.it/example.jpeg">The fall of Chegg</a>
              <img src="//preview.redd.it/example.jpeg?width=720&auto=webp">
            </div>
            """

        requests_get.return_value = FakeResponse()

        result = core._extract_reddit_old_html("https://www.reddit.com/r/test/comments/abc/example/")

        self.assertEqual(result["title"], "The fall of Chegg")
        self.assertIn("https://i.redd.it/example.jpeg", result["images"])
        self.assertIn("https://preview.redd.it/example.jpeg?width=720&auto=webp", result["images"])

    @patch("api.core.requests.get")
    def test_reddit_unfurled_extracts_preview_image(self, requests_get):
        class FakeResponse:
            status_code = 200

            def json(self):
                return {
                    "data": {
                        "title": "The fall of Chegg : r/IndiaTech",
                        "description": "4.3K votes, 206 comments.",
                        "image": {"url": "https://s.microlink.io/?url=https%3A%2F%2Fshare.redd.it%2Fpreview%2Fpost%2Fabc"},
                    }
                }

        requests_get.return_value = FakeResponse()

        result = core._extract_reddit_unfurled("https://www.reddit.com/r/test/comments/abc/example/")

        self.assertEqual(result["title"], "The fall of Chegg : r/IndiaTech")
        self.assertEqual(result["images"], ["https://s.microlink.io/?url=https%3A%2F%2Fshare.redd.it%2Fpreview%2Fpost%2Fabc"])

    @patch("api.core._fetch_html")
    def test_direct_image_without_extension_is_kept_by_content_type(self, fetch_html):
        fetch_html.return_value = ("", "https://cdn.example.test/media?id=123", "image/jpeg")

        result = core.extract_content_from_url("https://cdn.example.test/media?id=123")

        self.assertEqual(result["image_urls"], ["https://cdn.example.test/media?id=123"])
        self.assertTrue(result["image_detection_info"]["has_images"])

    def test_invalid_hostname_without_dot_is_rejected(self):
        self.assertFalse(core.is_valid_url("https://not-a-url"))

    def test_private_url_is_rejected(self):
        self.assertFalse(core.is_valid_url("http://127.0.0.1:5001/health"))

    @patch("api.core.requests.get")
    def test_fetch_html_rejects_redirect_to_private_url(self, requests_get):
        class FakeRedirect:
            status_code = 302
            headers = {"Location": "http://127.0.0.1:5001/health"}

        requests_get.return_value = FakeRedirect()

        with self.assertRaises(ValueError):
            core._fetch_html("https://example.test/article")

    @patch("api.core._get_checker")
    def test_image_fact_check_rejects_private_image_url_before_checker(self, get_checker):
        response, status = core.fact_check_image_input(None, "http://127.0.0.1/image.png")

        self.assertEqual(status, 400)
        self.assertIn("Invalid image URL", response["error"])
        get_checker.assert_not_called()

    def test_styled_unicode_headline_is_normalized_as_claim_signal(self):
        text = "🚨 𝗧𝗶𝘁𝗮𝗴𝗮𝗿𝗵 𝘁𝗼 𝗺𝗮𝗻𝘂𝗳𝗮𝗰𝘁𝘂𝗿𝗲 𝗯𝘂𝗹𝗹𝗲𝘁 𝘁𝗿𝗮𝗶𝗻𝘀 𝗶𝗻 𝗕𝗲𝗻𝗴𝗮𝗹."

        self.assertIn("Titagarh to manufacture", core._clean_text(text))
        self.assertTrue(core._has_claim_signal(text))

    def test_filter_image_urls_dedupes_preview_variants(self):
        images = core._filter_image_urls([
            "https://i.redd.it/example.jpeg",
            "https://preview.redd.it/example.jpeg?width=720&auto=webp",
            "https://preview.redd.it/example.jpeg?width=108&auto=webp",
        ])

        self.assertEqual(images, ["https://i.redd.it/example.jpeg"])

    def test_binary_noise_is_treated_as_blocked_content(self):
        self.assertTrue(core._looks_blocked("\ufffd" * 40 + "not useful text" * 20))

    def test_jina_403_warning_is_treated_as_blocked_content(self):
        warning = (
            "Title: URL Source: https://www.reddit.com/r/IndiaTech/comments/1svx5pe/the_fall_of_chegg/ "
            "Warning: Target URL returned error 403: Forbidden Markdown Content: "
            "You've been blocked by network security. To continue, log in to your Reddit account "
            "or use your developer token. "
        )

        self.assertTrue(core._looks_blocked(warning))

    def test_upstream_error_message_handles_gemini_error_array(self):
        response = core.GeminiResponse(
            status_code=429,
            body='[{"error":{"message":"Quota exceeded. Retry later."}}]',
        )

        self.assertEqual(
            core._extract_error_message(response),
            "The AI vision/text provider is temporarily rate-limited.",
        )

    def test_retry_delay_uses_exponential_backoff(self):
        self.assertEqual(core._retry_delay_seconds(0), 1.0)
        self.assertEqual(core._retry_delay_seconds(1), 2.0)
        self.assertEqual(core._retry_delay_seconds(2), 4.0)

    def test_retry_after_parses_gemini_retry_delay(self):
        response = core.GeminiResponse(
            status_code=429,
            body='[{"error":{"details":[{"retryDelay":"29.5s"}]}}]',
        )

        self.assertEqual(core._retry_after_seconds(response), 29.5)

    def test_retry_after_parses_millisecond_error_text(self):
        response = core.GeminiResponse(
            status_code=429,
            body="Quota exceeded. Please retry in 258.066462ms.",
        )

        self.assertAlmostEqual(core._retry_after_seconds(response), 0.258066462)

    def test_gemini_payload_uses_lite_fallback_model(self):
        models = core._models_for_payload({"model": core.GEMINI_PRIMARY_MODEL})

        self.assertEqual(core.GEMINI_PRIMARY_MODEL, "gemini-3.8-flash")
        self.assertEqual(models[0], core.GEMINI_PRIMARY_MODEL)
        self.assertIn("gemini-3.5-flash-lite", models)

    def test_grounding_redirect_sources_fall_back_to_titles(self):
        response = {
            "candidates": [{
                "content": {"parts": [{"text": "{}"}]},
                "groundingMetadata": {
                    "groundingChunks": [
                        {"web": {
                            "uri": "https://vertexaisearch.cloud.google.com/grounding-api-redirect/abc",
                            "title": "bbc.com",
                        }},
                        {"web": {
                            "uri": "https://example.test/story?utm_source=x#section",
                            "title": "Example",
                        }},
                    ]
                },
            }]
        }

        self.assertEqual(
            core._extract_grounding_sources(response),
            ["https://bbc.com", "https://example.test/story"],
        )

    def test_recent_number_claim_gets_query_variants(self):
        queries = core._build_search_queries_for_claim(
            "SynthID has already watermarked over 100 billion pieces of content"
        )

        self.assertGreaterEqual(len(queries), 3)
        self.assertIn("latest official announcement", queries[-1])
        self.assertTrue(any('"100 billion"' in query for query in queries))

    def test_claim_domain_policy_prefers_medical_authorities(self):
        domain = core._classify_claim_domain("COVID vaccines cause cancer")
        authority_score, source_tier, source_notes = core._source_authority_score(
            "https://www.cdc.gov/vaccines/example", domain
        )

        self.assertEqual(domain, "medical")
        self.assertEqual(source_tier, "primary")
        self.assertGreaterEqual(authority_score, 90)
        self.assertIn("Official", source_notes)

    def test_rank_search_sources_uses_domain_authority(self):
        items = [
            {
                "url": "https://randomblog.example/vaccine-rumor",
                "title": "Vaccine rumor",
                "snippet": "A post claiming vaccines cause cancer.",
            },
            {
                "url": "https://www.cdc.gov/vaccines/safety/index.html",
                "title": "Vaccine Safety",
                "snippet": "Official vaccine safety information.",
            },
        ]

        ranked = core._rank_search_sources(
            items,
            2,
            "COVID vaccines cause cancer",
        )

        self.assertEqual(
            ranked[0]["url"],
            "https://www.cdc.gov/vaccines/safety/index.html",
        )
        self.assertEqual(ranked[0]["claim_domain"], "medical")
        self.assertEqual(ranked[0]["source_tier"], "primary")

    def test_rank_search_sources_keeps_relevant_primary_social_result(self):
        items = [
            {
                "url": "https://example-blog.test/synthid-10-billion",
                "title": "SynthID reached 10 billion",
                "snippet": "An older report about a previous milestone.",
            },
            {
                "url": "https://x.com/GoogleDeepMind/status/2059235181274202500",
                "title": "Google DeepMind on X",
                "snippet": "SynthID has already watermarked over 100 billion pieces of content.",
            },
        ]

        ranked = core._rank_search_sources(
            items,
            2,
            "SynthID has already watermarked over 100 billion pieces of content",
        )

        self.assertEqual(
            ranked[0]["url"],
            "https://x.com/GoogleDeepMind/status/2059235181274202500",
        )

    @patch("api.core._gather_web_evidence_for_claims")
    def test_refinement_receives_original_source_context(self, gather_evidence):
        gather_evidence.return_value = {
            "SynthID has already watermarked over 100 billion pieces of content": []
        }
        checker = core.FactChecker.__new__(core.FactChecker)
        checker.last_text_error = ""
        checker._post_api = lambda payload: None

        results = [{
            "claim": "SynthID has already watermarked over 100 billion pieces of content",
            "result": {
                "verdict": "FALSE",
                "confidence": 95,
                "explanation": "Older evidence says 10 billion.",
                "sources": [],
            },
        }]

        refined = checker.refine_results_with_web_evidence(
            results,
            source_urls=["https://x.com/GoogleDeepMind/status/2059235181274202500"],
            source_context="SynthID has already watermarked over 100 billion pieces of content.",
            source_title="Post by @GoogleDeepMind",
        )

        self.assertEqual(
            refined[0]["result"]["sources"],
            ["https://x.com/GoogleDeepMind/status/2059235181274202500"],
        )

    def test_clean_sources_drops_google_grounding_redirects(self):
        cleaned = core._clean_sources(
            ["https://vertexaisearch.cloud.google.com/grounding-api-redirect/abc"],
            ["https://reuters.com"],
        )

        self.assertEqual(cleaned, ["https://reuters.com"])

    def test_duckduckgo_redirect_is_unwrapped(self):
        url = "//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.test%2Fstory%3Futm_source%3Dx"

        self.assertEqual(core._unwrap_duckduckgo_url(url), "https://example.test/story?utm_source=x")

    def test_bing_redirect_is_unwrapped(self):
        url = "https://www.bing.com/ck/a?u=a1aHR0cHM6Ly9leGFtcGxlLnRlc3Qvc3Rvcnk&ntb=1"

        self.assertEqual(core._unwrap_bing_url(url), "https://example.test/story")

    def test_yahoo_redirect_is_unwrapped(self):
        url = "https://r.search.yahoo.com/x/RU=https%3a%2f%2fexample.test%2fstory/RK=2/RS=x"

        self.assertEqual(core._unwrap_yahoo_url(url), "https://example.test/story")

    @patch("api.core._gather_web_evidence_for_claims")
    @patch.object(core.FactChecker, "_post_api")
    def test_refine_results_uses_web_evidence_sources(self, post_api, gather_evidence):
        gather_evidence.return_value = {
            "Shreyovi won an international photography award at 9 years old": [{
                "url": "https://thelogicalindian.com/story",
                "title": "Nine-Year-Old Shreyovi Mehta Earns Recognition",
                "snippet": "Nine-year-old Shreyovi Mehta gained international recognition.",
            }]
        }
        post_api.return_value = core.GeminiResponse(
            status_code=200,
            body=json.dumps({
                "choices": [{
                    "message": {
                        "content": json.dumps({
                            "claims": [{
                                "claim": "Shreyovi won an international photography award at 9 years old",
                                "verdict": "TRUE",
                                "confidence": 92,
                                "explanation": "Independent coverage confirms the claim.",
                                "sources": ["https://thelogicalindian.com/story"],
                            }]
                        })
                    }
                }]
            }),
        )
        checker = core.FactChecker(api_key="test-key")
        refined = checker.refine_results_with_web_evidence([{
            "claim": "Shreyovi won an international photography award at 9 years old",
            "result": {
                "verdict": "INSUFFICIENT EVIDENCE",
                "confidence": 50,
                "explanation": "Not enough data.",
                "sources": ["https://x.com/example/status/1"],
            },
        }])

        self.assertEqual(refined[0]["result"]["verdict"], "TRUE")
        self.assertEqual(refined[0]["result"]["sources"], ["https://thelogicalindian.com/story"])

    def test_parse_json_block_handles_fenced_array(self):
        parsed = core._try_parse_json_block(
            '```json\n[{"claim":"Chegg declined","verdict":"TRUE"}]\n```'
        )

        self.assertEqual(parsed[0]["claim"], "Chegg declined")

    @patch.object(core.FactChecker, "_post_gemini")
    def test_fact_check_image_content_accepts_single_object_response(self, post_gemini):
        checker = core.FactChecker(api_key="test-key")
        post_gemini.return_value = core.GeminiResponse(
            status_code=200,
            body=json.dumps({
                "choices": [{
                    "message": {
                        "content": json.dumps({
                            "claim": "Chegg stock declined sharply.",
                            "verdict": "TRUE",
                            "confidence": "91%",
                            "explanation": "The chart shows a steep decline.",
                            "sources": ["https://example.test/source"],
                        })
                    }
                }]
            }),
        )

        results = checker.fact_check_image_content(image_url="https://i.redd.it/example.jpeg", image_data_url=None)

        self.assertEqual(results[0]["claim"], "[Image] Chegg stock declined sharply.")
        self.assertEqual(results[0]["result"]["confidence"], 91)

    @patch.object(core.FactChecker, "_post_gemini")
    def test_fact_check_image_content_falls_back_to_raw_analysis(self, post_gemini):
        checker = core.FactChecker(api_key="test-key")
        post_gemini.return_value = core.GeminiResponse(
            status_code=200,
            body=json.dumps({
                "choices": [{
                    "message": {
                        "content": "The visible chart indicates Chegg shares fell substantially."
                    }
                }]
            }),
        )

        results = checker.fact_check_image_content(image_url="https://i.redd.it/example.jpeg", image_data_url=None)

        self.assertEqual(results[0]["claim"], "[Image] Visual claim analysis")
        self.assertEqual(results[0]["result"]["verdict"], "ANALYSIS COMPLETE")

    @patch.object(core.FactChecker, "_post_api")
    def test_fact_check_text_claims_accepts_single_object_response(self, post_api):
        checker = core.FactChecker(api_key="test-key")
        post_api.return_value = core.GeminiResponse(
            status_code=200,
            body=json.dumps({
                "choices": [{
                    "message": {
                        "content": json.dumps({
                            "claim": "OpenAI released ChatGPT.",
                            "verdict": "TRUE",
                            "confidence": "98%",
                            "explanation": "OpenAI announced ChatGPT publicly.",
                            "sources": ["https://openai.com/blog/chatgpt"],
                        })
                    }
                }]
            }),
        )

        results = checker.fact_check_text_claims("OpenAI released ChatGPT.")

        self.assertEqual(results[0]["claim"], "OpenAI released ChatGPT.")
        self.assertEqual(results[0]["result"]["confidence"], 98)

    @patch.object(core.FactChecker, "_post_api")
    def test_fact_check_text_claims_falls_back_to_raw_analysis(self, post_api):
        checker = core.FactChecker(api_key="test-key")
        post_api.return_value = core.GeminiResponse(
            status_code=200,
            body=json.dumps({
                "choices": [{
                    "message": {
                        "content": "This post contains a general announcement and no specific verifiable claim."
                    }
                }]
            }),
        )

        results = checker.fact_check_text_claims("A social post.")

        self.assertEqual(results[0]["claim"], "Text claim analysis")
        self.assertEqual(results[0]["result"]["verdict"], "ANALYSIS COMPLETE")

    @patch("api.core._download_image_as_data_url", return_value=None)
    @patch("api.core.FactChecker")
    def test_image_queue_returns_per_image_failure(self, fact_checker_class, _download):
        class FakeChecker:
            def __init__(self, api_key=None):
                self.api_key = api_key or "test-key"
                self.last_image_error = ""

            def fact_check_image_content(self, image_url=None, image_data_url=None):
                if image_url and "bad" in image_url:
                    self.last_image_error = "Rate limit exceeded after retries"
                    return []
                return [{
                    "claim": "[Image] Image claim",
                    "result": {
                        "verdict": "TRUE",
                        "confidence": 90,
                        "explanation": "Verified.",
                        "sources": [],
                    },
                }]

        fact_checker_class.side_effect = lambda api_key=None: FakeChecker(api_key)
        parent_checker = FakeChecker("test-key")

        results = core._analyze_image_urls_with_queue(
            parent_checker,
            ["https://example.test/good.jpg", "https://example.test/bad.jpg"],
        )

        self.assertEqual(results[0]["status"], "ok")
        self.assertEqual(results[0]["claims"], ["[Image] Image claim"])
        self.assertEqual(results[0]["checks"][0]["result"]["verdict"], "TRUE")
        self.assertEqual(results[1]["status"], "failed")
        self.assertEqual(results[1]["reason"], "Rate limit exceeded after retries")

    @patch.object(core.FactChecker, "_post_gemini")
    def test_extract_image_claims_filters_intro_line(self, post_gemini):
        checker = core.FactChecker(api_key="test-key")
        post_gemini.return_value = core.GeminiResponse(
            status_code=200,
            body=json.dumps({
                "choices": [{
                    "message": {
                        "content": (
                            "Here are the factual claims from the image:\n"
                            "1. Chegg Inc is identified as the first company officially wiped out by AI."
                        )
                    }
                }]
            }),
        )

        claims = checker.extract_image_claims(image_url="https://i.redd.it/example.jpeg", image_data_url=None)

        self.assertEqual(claims, ["Chegg Inc is identified as the first company officially wiped out by AI."])

    @patch("api.core._analyze_image_urls_with_queue")
    @patch("api.core.extract_content_from_url")
    @patch("api.core._get_checker")
    def test_url_fact_check_skips_images_when_article_text_is_available(
        self,
        get_checker,
        extract_content,
        analyze_images,
    ):
        class FakeChecker:
            api_key = "test-key"
            last_text_error = ""

            def fact_check_text_claims(self, text):
                return [{
                    "claim": "The administration dismissed the National Science Board.",
                    "result": {
                        "verdict": "TRUE",
                        "confidence": 90,
                        "explanation": "Verified.",
                        "sources": [],
                    },
                }]

        get_checker.return_value = (FakeChecker(), None)
        extract_content.return_value = {
            "text": "The administration dismissed the National Science Board. " * 20,
            "title": "Trump fires the entire National Science Board",
            "image_urls": ["https://example.test/image.jpg"],
            "image_detection_info": {"has_images": True, "image_detected": True, "message": ""},
        }

        response, status = core.fact_check_url_input("https://example.test/article")

        self.assertEqual(status, 200)
        self.assertEqual(response["claims_found"], 1)
        self.assertEqual(response["fact_check_results"][0]["result"]["sources"], ["https://example.test/article"])
        self.assertIn("image_analysis_skipped_reason", response)
        analyze_images.assert_not_called()

    @patch("api.core._analyze_image_urls_with_queue")
    @patch("api.core.extract_content_from_url")
    @patch("api.core._get_checker")
    def test_url_fact_check_skips_short_title_text_for_image_posts(
        self,
        get_checker,
        extract_content,
        analyze_images,
    ):
        class FakeChecker:
            api_key = "test-key"
            last_text_error = ""

            def fact_check_text_claims(self, text):
                raise AssertionError("short image-post title should not consume a text model call")

        get_checker.return_value = (FakeChecker(), None)
        extract_content.return_value = {
            "text": "The fall of Chegg",
            "title": "The fall of Chegg",
            "image_urls": ["https://i.redd.it/example.jpeg"],
            "image_detection_info": {"has_images": True, "image_detected": True, "message": ""},
        }
        analyze_images.return_value = [{
            "image_url": "https://i.redd.it/example.jpeg",
            "status": "ok",
            "claims": ["[Image] Chegg fell sharply."],
            "checks": [{
                "claim": "[Image] Chegg fell sharply.",
                "result": {
                    "verdict": "TRUE",
                    "confidence": 90,
                    "explanation": "Verified.",
                    "sources": ["https://example.test/source"],
                },
            }],
        }]

        response, status = core.fact_check_url_input("https://reddit.com/r/test/comments/abc/title/")

        self.assertEqual(status, 200)
        self.assertEqual(response["claims_found"], 1)
        self.assertEqual(response["fact_check_results"][0]["claim"], "[Image] Chegg fell sharply.")

    def test_multisection_page_recovers_primary_content_over_resource_card(self):
        html = """<!DOCTYPE html>
        <html lang="en">
        <head><title>Neptune - Science Portal</title></head>
        <body>
          <header class="site-header">
            <nav aria-label="Primary">
              <a href="/">Home</a>
              <a href="/solar-system/">Solar System</a>
              <a href="/missions/">Missions</a>
            </nav>
          </header>
          <main id="primary">
            <div class="hero-banner">
              <h1>Neptune</h1>
              <p>Neptune is the eighth and most distant planet orbiting our Sun.</p>
            </div>
            <section class="content-block"><div class="section-inner">
              <h2>Overview</h2>
              <p>More than 30 times as far from the Sun as Earth, Neptune is invisible to the naked eye.</p>
              <p>In 2011 it completed its first 165-year orbit since discovery.</p>
            </div></section>
            <section class="content-block"><div class="section-inner">
              <h2>Discovery</h2>
              <p>Neptune was the first planet found through mathematics in 1846.</p>
              <p>Johann Galle observed it after predictions by Urbain Le Verrier.</p>
            </div></section>
            <section class="content-block"><div class="section-inner">
              <h2>Moons</h2>
              <p>Neptune has 16 known moons. Its largest moon is Triton.</p>
              <p>Voyager 2 flew past Neptune in August 1989.</p>
            </div></section>
            <section class="content-block"><div class="cards-wrapper"><div class="card-content">
              <h3>Ice Giant Resources</h3>
              <p>Explore posters, videos, fact sheets, interactive maps, classroom guides, and galleries about Neptune, Uranus, moons, rings, storms, and missions.</p>
              <p>Browse archives, datasets, imagery, and educator toolkits today.</p>
            </div></div></section>
            <section class="related-links" aria-label="Related">
              <h2>Keep Exploring</h2>
              <ul>
                <li><a href="/uranus/">Uranus Overview</a></li>
                <li><a href="/jupiter/">Jupiter Overview</a></li>
              </ul>
            </section>
          </main>
          <aside class="sidebar newsletter">
            <h2>Subscribe</h2>
            <p>Sign up for weekly space updates in your inbox.</p>
          </aside>
          <footer class="site-footer">
            <p>Privacy Policy. Accessibility. Contact Us. Site Map.</p>
          </footer>
        </body></html>"""

        # Confirm readability alone exhibits the exact defect (>=200 chars of resource card only).
        raw_summary = core.Document(html).summary()
        raw_summary_text = core._clean_text(core.BeautifulSoup(raw_summary, "lxml").get_text(" ", strip=True))
        self.assertGreaterEqual(len(raw_summary_text), 200)
        self.assertIn("Ice Giant Resources", raw_summary_text)
        self.assertNotIn("eighth", raw_summary_text)

        extracted = core._extract_body_text(html)
        for expected in [
            "Neptune",
            "eighth and most distant planet",
            "Overview",
            "165-year orbit",
            "Discovery",
            "1846",
            "Johann Galle",
            "Moons",
            "16 known moons",
            "Triton",
            "Voyager 2",
        ]:
            self.assertIn(expected, extracted)
        for boilerplate in [
            "Ice Giant Resources",
            "Keep Exploring",
            "Subscribe",
            "Privacy Policy",
            "Solar System Missions",
        ]:
            self.assertNotIn(boilerplate, extracted)

    def test_nested_article_recovers_when_only_slightly_longer_than_resource_card(self):
        html = """<!DOCTYPE html>
        <html lang="en">
        <head><title>Neptune</title></head>
        <body>
          <header><nav><a href="/">Home</a><a href="/planets">Planets</a></nav></header>
          <main>
            <article class="entry-content">
              <div class="hds-hero">
                <h1>Neptune</h1>
                <p>Dark, cold, and whipped by supersonic winds, ice giant Neptune is the eighth and most distant major planet orbiting our Sun.</p>
              </div>
              <div class="grid-list-wrapper"><div class="grid-list-item">
                <h2>Discovery</h2>
                <p>Neptune was the first planet located through mathematical calculations rather than empirical observation.</p>
              </div></div>
              <div class="grid-list-wrapper"><div class="grid-list-item">
                <h2>Moons</h2>
                <p>Neptune has 16 known moons. Triton is the largest moon orbiting the planet.</p>
              </div></div>
              <div class="hds-media-inner"><div class="hds-card-body">
                <h2>Ice Giant Resources</h2>
                <p>Neptune facts, Uranus comparison, Voyager gallery, storm imagery, ring diagrams, classroom posters, mission timelines, and quick links.</p>
                <p>Download educator PDFs, view images, and browse related ice giant guides.</p>
              </div></div>
            </article>
          </main>
          <footer><p>Copyright Science Agency. Privacy Policy. Terms.</p></footer>
        </body></html>"""

        extracted = core._extract_body_text(html)
        self.assertIn("eighth and most distant major planet", extracted)
        self.assertIn("Discovery", extracted)
        self.assertIn("Moons", extracted)
        self.assertIn("Triton", extracted)
        self.assertNotIn("Ice Giant Resources", extracted)
        self.assertNotIn("Copyright Science Agency", extracted)

    def test_flat_main_removes_inline_resource_heading_without_losing_later_sections(self):
        html = """<!DOCTYPE html>
        <html><body>
          <nav>Home Planets Missions</nav>
          <main>
            <h1>Neptune</h1>
            <p>Neptune is the eighth and most distant planet orbiting our Sun.</p>
            <h2>Discovery</h2>
            <p>Astronomers predicted Neptune mathematically and observed it on September 23, 1846.</p>
            <h2>Ice Giant Resources</h2>
            <div class="hds-grid">
              <a href="/neptune/facts/">Neptune Facts</a>
              <a href="/neptune/gallery/">Neptune Gallery</a>
              <a href="/uranus/">Compare Uranus</a>
            </div>
            <h2>Moons</h2>
            <p>Neptune has 16 known moons, and Triton is the largest moon.</p>
          </main>
          <footer>Footer text</footer>
        </body></html>"""

        extracted = core._extract_body_text(html)
        self.assertIn("Discovery", extracted)
        self.assertIn("September 23, 1846", extracted)
        self.assertIn("Moons", extracted)
        self.assertIn("16 known moons", extracted)
        self.assertNotIn("Ice Giant Resources", extracted)
        self.assertNotIn("Compare Uranus", extracted)
        self.assertNotIn("Footer text", extracted)

    def test_extract_body_text_preserves_substantive_natural_resources_prose(self):
        html = """<!DOCTYPE html>
        <html><body>
          <nav><a href="/">Home</a></nav>
          <main>
            <h1>Regional Geography</h1>
            <p>The plateau stretches across three river basins and supports diverse alpine ecosystems throughout the year.</p>
            <section>
              <h2>Natural Resources</h2>
              <p>The basin contains substantial deposits of iron ore, limestone, and geothermal reserves formed during ancient volcanic activity.</p>
              <p>Regional water management treaties govern seasonal irrigation and hydroelectric generation across neighboring valleys.</p>
            </section>
          </main>
          <footer>Footer text</footer>
        </body></html>"""

        extracted = core._extract_body_text(html)
        self.assertIn("Natural Resources", extracted)
        self.assertIn("deposits of iron ore", extracted)
        self.assertNotIn("Footer text", extracted)

    def test_extract_body_text_preserves_normal_news_article_and_filters_related(self):
        html = """<!DOCTYPE html>
        <html><head><title>New Telescope Image</title></head><body>
          <header><nav><a href="/">Home</a><a href="/science">Science</a></nav></header>
          <main>
            <article>
              <header class="entry-header">
                <h1>Space Telescope Captures Detailed Ring System</h1>
              </header>
              <p>Astronomers released a new infrared image on Tuesday showing faint dust rings encircling an icy outer planet in remarkable detail.</p>
              <p>The observations required six hours of exposure time using the observatory's near-infrared camera and resolved several previously unseen arcs.</p>
              <p>Researchers say the measurements will help constrain the ages of the smaller inner moons that shepherd dust along the narrow bands.</p>
              <section class="related-articles">
                <h2>Related Articles</h2>
                <ul><li><a href="/a">Another Planet</a></li><li><a href="/b">Old Mission</a></li></ul>
              </section>
            </article>
          </main>
          <footer><p>All rights reserved. Contact desk.</p></footer>
        </body></html>"""

        extracted = core._extract_body_text(html)
        self.assertIn("faint dust rings", extracted)
        self.assertIn("six hours of exposure time", extracted)
        self.assertIn("smaller inner moons", extracted)
        self.assertNotIn("Related Articles", extracted)
        self.assertNotIn("All rights reserved", extracted)

    @patch("api.core._fetch_jina_text", return_value=None)
    @patch("api.core._fetch_html")
    def test_genuine_short_article_keeps_clean_body_without_boilerplate(self, fetch_html, fetch_jina):
        html = """<!DOCTYPE html>
        <html><head><title>Transit Alert</title></head><body>
          <header class="site-header"><nav>Home Transit Schedules Maps Alerts Contact Help About Careers</nav></header>
          <main><article>
            <h1>Transit Service Notice</h1>
            <p>Line 2 trains will suspend service this Sunday from 06:00 to 14:00 for scheduled track replacement between Central Station and Harbor Park.</p>
          </article></main>
          <div hidden><p>Hidden duplicate mobile menu text should never appear.</p></div>
          <aside>Subscribe to alerts for daily updates on commuter rail and bus routes.</aside>
          <footer>Metropolitan Transit Authority. Privacy Policy. Terms of Use. Accessibility Statement.</footer>
        </body></html>"""
        fetch_html.return_value = (html, "https://example.test/alert", "text/html")

        result = core.extract_content_from_url("https://example.test/alert")

        self.assertIn("Transit Service Notice", result["text"])
        self.assertIn("Line 2 trains will suspend service", result["text"])
        self.assertNotIn("Hidden duplicate", result["text"])
        self.assertNotIn("Subscribe to alerts", result["text"])
        self.assertNotIn("Metropolitan Transit Authority", result["text"])
        self.assertNotIn("Schedules Maps Alerts", result["text"])

    @patch("api.core._fetch_jina_text", return_value=None)
    @patch("api.core._fetch_html")
    def test_short_blocked_page_is_not_promoted_as_article_body(self, fetch_html, fetch_jina):
        html = """<!DOCTYPE html>
        <html><head><title>Blocked</title></head><body>
          <main><h1>Access Denied</h1><p>Please enable JavaScript and cookies to continue viewing this protected page on our server.</p></main>
        </body></html>"""
        fetch_html.return_value = (html, "https://example.test/blocked", "text/html")

        result = core.extract_content_from_url("https://example.test/blocked")

        self.assertEqual(result["text"], "Blocked")

    def test_legacy_html_without_landmarks_strips_chrome_h1_header_and_sidebar(self):
        html = """<!DOCTYPE html>
        <html><body>
          <header class="site-header"><h1>Site Brand</h1><nav><a href="/">Home</a></nav></header>
          <div class="wrapper">
            <h1>Ancient River Trade</h1>
            <p>Merchants traveled along the broad river delta exchanging grain, copper tools, timber, and woven textiles between coastal ports and inland farming towns.</p>
            <p>Archaeologists uncovered clay tablets recording seasonal shipping manifests, tax receipts, and harbor storage rules from several centuries.</p>
            <div class="sidebar"><p>Subscribe to our newsletter for weekly stories.</p></div>
          </div>
          <div class="site-footer"><p>Copyright History Press. Privacy Policy.</p></div>
        </body></html>"""

        extracted = core._extract_body_text(html)
        self.assertIn("Ancient River Trade", extracted)
        self.assertIn("clay tablets", extracted)
        self.assertNotIn("Site Brand", extracted)
        self.assertNotIn("Subscribe to our newsletter", extracted)
        self.assertNotIn("Copyright History Press", extracted)

    def test_candidate_extraction_is_bounded_and_handles_readability_failure(self):
        many_articles = "".join(
            f"<article><h2>Item {i}</h2><p>Short fact number {i}.</p></article>"
            for i in range(30)
        )
        soup = core.BeautifulSoup(f"<html><body>{many_articles}</body></html>", "lxml")
        candidates = core._collect_primary_candidates(soup)
        self.assertEqual(len(candidates), core.MAX_EXTRACTION_CANDIDATES)

        huge_html = (
            "<html><body><main><h1>Neptune</h1>"
            + (
                "<section><h2>Facts</h2><p>"
                + ("Neptune is the eighth planet orbiting our Sun with supersonic winds. " * 20)
                + "</p></section>"
            )
            * 30
            + "</main></body></html>"
        )
        with patch("api.core.Document", side_effect=RuntimeError("boom")):
            extracted = core._extract_body_text(huge_html)
        self.assertTrue(extracted.startswith("Neptune"))
        self.assertLessEqual(len(extracted), core.MAX_TEXT_CHARS)

    @patch("api.core._fetch_html")
    @patch("api.core._get_checker")
    def test_url_fact_check_entrypoint_receives_primary_multisection_text(
        self, get_checker, fetch_html
    ):
        html = """<!DOCTYPE html>
        <html><head><title>Neptune - Science Portal</title></head><body>
          <header class="site-header"><nav><a href="/">Home</a><a href="/missions/">Missions</a></nav></header>
          <main>
            <div class="hero-banner">
              <h1>Neptune</h1>
              <p>Neptune is the eighth and most distant planet orbiting our Sun.</p>
            </div>
            <section class="content-block"><div class="section-inner">
              <h2>Discovery</h2>
              <p>Neptune was the first planet discovered through mathematical prediction in 1846.</p>
            </div></section>
            <section class="content-block"><div class="section-inner">
              <h2>Moons</h2>
              <p>Neptune has 16 known moons, and Triton is its largest moon.</p>
            </div></section>
            <section class="content-block"><div class="cards-wrapper"><div class="card-content">
              <h3>Ice Giant Resources</h3>
              <p>Explore posters, videos, fact sheets, interactive maps, classroom guides, and galleries about Neptune, Uranus, moons, rings, storms, and missions.</p>
              <p>Browse archives, datasets, imagery, and educator toolkits today.</p>
            </div></div></section>
          </main>
          <footer><p>Privacy Policy. Contact Us.</p></footer>
        </body></html>"""
        fetch_html.return_value = (html, "https://example.test/neptune/", "text/html")

        seen_texts = []

        class FakeChecker:
            api_key = "test-key"
            last_text_error = ""

            def fact_check_text_claims(self, text):
                seen_texts.append(text)
                return [{
                    "claim": "Neptune is the eighth planet orbiting the Sun.",
                    "result": {
                        "verdict": "TRUE",
                        "confidence": 99,
                        "explanation": "Confirmed by extracted primary content.",
                        "sources": [],
                    },
                }]

        get_checker.return_value = (FakeChecker(), None)
        response, status = core.fact_check_url_input("https://example.test/neptune/")

        self.assertEqual(status, 200)
        self.assertEqual(len(seen_texts), 1)
        self.assertIn("eighth and most distant planet", response["original_text"])
        self.assertIn("1846", response["original_text"])
        self.assertIn("16 known moons", response["original_text"])
        self.assertNotIn("Ice Giant Resources", response["original_text"])
        self.assertNotIn("Privacy Policy", response["original_text"])
        self.assertEqual(seen_texts[0], response["original_text"])

    def test_tabbed_primary_sections_and_related_modules_are_handled(self):
        html = """<!DOCTYPE html>
        <html lang="en">
        <head><title>Neptune</title></head>
        <body>
          <header class="site-header"><nav><a href="/">Home</a></nav></header>
          <main>
            <article class="entry-content">
              <div class="hero">
                <h1>Neptune</h1>
                <p>Neptune is the eighth and most distant planet from the Sun.</p>
              </div>
              <div class="tabs-module">
                <div role="tablist"><button>Facts</button><button>Exploration</button><button>Moons</button></div>
                <div role="tabpanel" class="tab-panel">
                  <h2>Neptune Facts</h2>
                  <p>More than 30 times farther from the Sun than Earth, Neptune was located using math.</p>
                </div>
                <div role="tabpanel" hidden class="tab-panel">
                  <h2>Neptune Exploration</h2>
                  <p>In 1989, Voyager 2 became the first spacecraft to study Neptune up close.</p>
                </div>
                <div role="tabpanel" hidden class="tab-panel">
                  <h2>Neptune Moons</h2>
                  <p>Neptune has 16 known moons. Triton was discovered on Oct. 10, 1846.</p>
                </div>
                <div role="tabpanel" hidden class="tab-panel">
                  <h2>Ice Giant Resources</h2>
                  <p>Explore a curated collection of resources about ice giants, including videos, animations, images, and posters.</p>
                </div>
              </div>
              <div class="module-outer">
                <div class="module-inner">
                  <div class="grid-row">
                    <div class="grid-col">
                      <h2>Latest News</h2>
                    </div>
                  </div>
                  <div class="news-list">
                    <p><a href="/mars/">Mars Rover Update</a></p>
                    <p><a href="/moon/">Lunar Base Report</a></p>
                  </div>
                </div>
              </div>
              <div class="featured-link-list">
                <h2>Learn More</h2>
                <a href="/kids/">For Kids: All About Neptune</a>
                <a href="/photojournal/">NASA Photojournal: Neptune</a>
              </div>
              <div class="topic-cards">
                <div class="grid-container">
                  <div class="grid-row">
                    <div class="grid-col">
                      <div class="label">Keep Exploring</div>
                      <h2>Discover More Topics From NASA</h2>
                    </div>
                  </div>
                  <a href="/solar-system/">Solar System Exploration</a>
                  <a href="/uranus/">Uranus</a>
                </div>
              </div>
            </article>
          </main>
          <footer><p>Privacy Policy. Contact Us.</p></footer>
        </body></html>"""

        extracted = core._extract_body_text(html)
        for expected in [
            "Neptune Facts",
            "located using math",
            "Neptune Exploration",
            "Voyager 2",
            "Neptune Moons",
            "16 known moons",
            "Triton",
            "Oct. 10, 1846",
        ]:
            self.assertIn(expected, extracted)
        for boilerplate in [
            "Ice Giant Resources",
            "Latest News",
            "Mars Rover Update",
            "Learn More",
            "Keep Exploring",
            "Discover More Topics From NASA",
            "Solar System Exploration",
            "Privacy Policy",
        ]:
            self.assertNotIn(boilerplate, extracted)

    def test_latest_updates_heading_with_factual_prose_is_preserved(self):
        html = """<!DOCTYPE html>
        <html><head><title>Flood situation and response</title></head><body>
          <nav><a href="/">Home</a><a href="/news">News</a></nav>
          <main><article>
            <h1>Flood situation and response</h1>
            <p>Heavy monsoon rain continued across the eastern valley overnight, prompting emergency teams to monitor river gauges and prepare evacuation routes for low-lying neighborhoods.</p>
            <section>
              <h2>Latest Updates</h2>
              <p>The river reached 7.2 metres on Tuesday. More than 4,000 residents were evacuated to five emergency shelters, according to district officials. Three roads were closed due to flooding.</p>
            </section>
            <section>
              <h2>Response</h2>
              <p>Engineers deployed mobile pumps along the main embankment and opened two relief kitchens for displaced families.</p>
            </section>
          </article></main>
          <footer><p>Privacy Policy. Contact Us.</p></footer>
        </body></html>"""

        extracted = core._extract_body_text(html)
        for expected in [
            "Flood situation and response",
            "Latest Updates",
            "7.2 metres on Tuesday",
            "More than 4,000 residents were evacuated to five emergency shelters",
            "Three roads were closed due to flooding",
            "Response",
            "mobile pumps",
        ]:
            self.assertIn(expected, extracted)
        self.assertNotIn("Privacy Policy", extracted)

    def test_resource_list_class_with_substantive_natural_resources_prose_is_preserved(self):
        html = """<!DOCTYPE html>
        <html><head><title>Water sources and usage</title></head><body>
          <nav><a href="/">Home</a></nav>
          <main><article>
            <h1>Water sources and usage</h1>
            <p>A municipal review examined how the town balanced surface water, aquifers, and seasonal capture systems during the previous calendar year.</p>
            <section class="resource-list">
              <h2>Natural Resources</h2>
              <p>In 2024 the river supplied 63 percent of the local water demand. Groundwater supplied 29 percent and harvested rainwater supplied the remaining 8 percent.</p>
            </section>
            <p>City planners said conservation upgrades reduced distribution losses across older pipelines.</p>
          </article></main>
          <footer><p>Terms of Use.</p></footer>
        </body></html>"""

        extracted = core._extract_body_text(html)
        for expected in [
            "Water sources and usage",
            "Natural Resources",
            "In 2024 the river supplied 63 percent",
            "Groundwater supplied 29 percent",
            "harvested rainwater supplied the remaining 8 percent",
            "conservation upgrades reduced distribution losses",
        ]:
            self.assertIn(expected, extracted)
        self.assertNotIn("Terms of Use", extracted)

    def test_primary_factual_link_list_under_sources_is_preserved(self):
        for intro in [
            "Regional demographers published updated population estimates for four neighboring municipalities based on civil registration records and household surveys conducted earlier this year. Analysts noted that net migration and new residential housing accounted for the majority of observed growth across the metropolitan corridor.",
            "Regional demographers published updated population estimates for four neighboring municipalities based on civil registration records and household surveys conducted earlier this year.",
            "Updated population estimates for four municipalities follow.",
        ]:
            with self.subTest(intro_len=len(intro)):
                html = f"""<!DOCTYPE html>
                <html><head><title>Population estimates</title></head><body>
                  <nav><a href="/">Home</a><a href="/data">Data</a></nav>
                  <main><article>
                    <h1>Population estimates</h1>
                    <p>{intro}</p>
                    <h2>Sources</h2>
                    <ul>
                      <li><a href="https://example.test/city-a">City A: 210,000 people</a></li>
                      <li><a href="https://example.test/city-b">City B: 190,000 people</a></li>
                      <li><a href="https://example.test/city-c">City C: 150,000 people</a></li>
                      <li><a href="https://example.test/city-d">City D: 180,000 people</a></li>
                    </ul>
                  </article></main>
                  <footer><p>Copyright Data Office.</p></footer>
                </body></html>"""

                extracted = core._extract_body_text(html)
                for expected in [
                    "Population estimates",
                    "City A: 210,000 people",
                    "City B: 190,000 people",
                    "City C: 150,000 people",
                    "City D: 180,000 people",
                ]:
                    self.assertIn(expected, extracted)
                self.assertNotIn("Copyright Data Office", extracted)

    def test_short_factual_sentence_under_latest_news_heading_is_preserved(self):
        html = """<!DOCTYPE html>
        <html><head><title>District report</title></head><body>
          <nav><a href="/">Home</a></nav>
          <main><article>
            <h1>District report</h1>
            <p>Local authorities continued monitoring river gauges, drainage channels, and emergency shelter readiness throughout the district after heavy rainfall created localized flooding risks overnight today.</p>
            <section>
              <h2>Latest News</h2>
              <p>The council approved the plan by 9 votes to 3.</p>
            </section>
            <p>The district emergency office advised residents to follow official alerts and avoid low-lying roads until further notice.</p>
          </article></main>
          <footer><p>Privacy Policy.</p></footer>
        </body></html>"""

        extracted = core._extract_body_text(html)
        for expected in [
            "District report",
            "Latest News",
            "The council approved the plan by 9 votes to 3.",
            "district emergency office advised residents",
        ]:
            self.assertIn(expected, extracted)
        self.assertNotIn("Privacy Policy", extracted)

    def test_table_under_resource_list_and_natural_resources_is_preserved(self):
        html = """<!DOCTYPE html>
        <html><head><title>District report</title></head><body>
          <nav><a href="/">Home</a></nav>
          <main><article>
            <h1>District report</h1>
            <p>Local authorities continued monitoring river gauges, drainage channels, and emergency shelter readiness throughout the district after heavy rainfall created localized flooding risks overnight today.</p>
            <section class="resource-list">
              <h2>Natural Resources</h2>
              <table>
                <tr><td>Groundwater</td><td>29 percent</td></tr>
                <tr><td>Surface water</td><td>63 percent</td></tr>
              </table>
            </section>
            <p>The district emergency office advised residents to follow official alerts and avoid low-lying roads until further notice.</p>
          </article></main>
          <footer><p>Terms of Use.</p></footer>
        </body></html>"""

        extracted = core._extract_body_text(html)
        for expected in [
            "District report",
            "Natural Resources",
            "Groundwater",
            "29 percent",
            "Surface water",
            "63 percent",
            "district emergency office advised residents",
        ]:
            self.assertIn(expected, extracted)
        self.assertNotIn("Terms of Use", extracted)

    def test_plain_list_under_latest_news_heading_is_preserved(self):
        html = """<!DOCTYPE html>
        <html><body><main><article>
          <h1>District report</h1>
          <p>Local authorities continued monitoring river gauges, drainage channels, and emergency shelter readiness throughout the district after heavy rainfall created localized flooding risks overnight today.</p>
          <section>
            <h2>Latest News</h2>
            <ul>
              <li>North bridge reopened at 06:00.</li>
              <li>Power restored to 1,200 homes.</li>
            </ul>
          </section>
          <p>The district emergency office advised residents to follow official alerts and avoid low-lying roads until further notice.</p>
        </article></main></body></html>"""

        extracted = core._extract_body_text(html)
        self.assertIn("North bridge reopened at 06:00.", extracted)
        self.assertIn("Power restored to 1,200 homes.", extracted)


if __name__ == "__main__":
    unittest.main()
