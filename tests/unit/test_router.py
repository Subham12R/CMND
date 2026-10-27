import json
import os
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request
from unittest import mock

from odessus.router import LocalRouter, RouterCandidate, RouterUnavailable


class RouterTests(unittest.TestCase):
    def setUp(self):
        # Keep tests independent of the operator's shell (e.g. ODESSUS_ROUTER_MODEL in ~/.zshrc).
        ambient = {key: "" for key in os.environ if key.startswith("ODESSUS_ROUTER_")}
        patcher = mock.patch.dict(os.environ, ambient)
        patcher.start()
        for key in ambient:
            del os.environ[key]
        self.addCleanup(patcher.stop)

    def test_routes_to_a_connected_candidate_with_a_structured_local_request(self):
        calls = []

        def request_json(method, url, payload, timeout):
            calls.append((method, url, payload, timeout))
            return {
                "choices": [{
                    "message": {
                        "content": json.dumps({
                            "recommended_profile_id": "profile-pi",
                            "ranked_profile_ids": ["profile-pi", "profile-claude"],
                            "confidence": 0.87,
                            "rationale": "Pi is the best fit for a focused repository change.",
                        }),
                    },
                }],
            }

        decision = LocalRouter(
            model="local-router",
            request_json=request_json,
        ).route(
            "Fix the failing tests.",
            repository=Path("/tmp/repository"),
            candidates=(
                RouterCandidate("profile-pi", "pi", "connected"),
                RouterCandidate("profile-claude", "claude", "connected"),
            ),
        )

        self.assertEqual(decision.recommended_profile_id, "profile-pi")
        self.assertEqual(decision.ranked_profile_ids, ("profile-pi", "profile-claude"))
        self.assertEqual(decision.model, "local-router")
        self.assertEqual(decision.eligible_profile_ids, ("profile-pi", "profile-claude"))
        self.assertEqual(len(calls), 1)
        method, url, payload, timeout = calls[0]
        self.assertEqual(method, "POST")
        self.assertEqual(url, "http://127.0.0.1:1234/v1/chat/completions")
        self.assertGreater(timeout, 0)
        self.assertEqual(payload["model"], "local-router")
        self.assertEqual(payload["temperature"], 0)
        self.assertEqual(payload["response_format"]["type"], "json_schema")
        self.assertIn("Fix the failing tests.", payload["messages"][1]["content"])

    def test_uses_an_explicit_model_override_without_mutating_the_default(self):
        calls = []

        def request_json(method, url, payload, timeout):
            calls.append((method, payload))
            return {
                "choices": [{
                    "message": {
                        "content": json.dumps({
                            "recommended_profile_id": "profile-pi",
                            "ranked_profile_ids": ["profile-pi"],
                            "confidence": 0.7,
                            "rationale": "The connected profile is eligible.",
                        }),
                    },
                }],
            }

        router = LocalRouter(model="default-router", request_json=request_json)
        decision = router.route(
            "Inspect the repository.",
            repository=Path("/tmp/repository"),
            candidates=(RouterCandidate("profile-pi", "pi", "connected"),),
            model="panel-selected-router",
        )

        self.assertEqual(decision.model, "panel-selected-router")
        self.assertEqual(router.model, "default-router")
        self.assertEqual(calls[0][1]["model"], "panel-selected-router")

    def test_lists_local_models_for_panel_selection(self):
        def request_json(method, url, payload, timeout):
            self.assertEqual(method, "GET")
            return {"data": [
                {"id": "router-a"},
                {"id": "router-b"},
                {"id": "router-a"},
            ]}

        self.assertEqual(
            LocalRouter(request_json=request_json).available_models(),
            ("router-a", "router-b"),
        )

    def test_rejects_a_router_choice_that_is_not_connected(self):
        def request_json(method, url, payload, timeout):
            return {
                "choices": [{
                    "message": {
                        "content": json.dumps({
                            "recommended_profile_id": "profile-claude",
                            "ranked_profile_ids": ["profile-claude"],
                            "confidence": 0.9,
                            "rationale": "Use Claude.",
                        }),
                    },
                }],
            }

        with self.assertRaisesRegex(RouterUnavailable, "eligible"):
            LocalRouter(model="local-router", request_json=request_json).route(
                "Review the repository.",
                repository=Path("/tmp/repository"),
                candidates=(
                    RouterCandidate("profile-pi", "pi", "connected"),
                    RouterCandidate("profile-claude", "claude", "unavailable"),
                ),
            )

    def test_discovers_the_only_visible_model_when_no_model_is_configured(self):
        calls = []

        def request_json(method, url, payload, timeout):
            calls.append((method, url))
            if method == "GET":
                return {"data": [{"id": "loaded-router"}]}
            return {
                "choices": [{
                    "message": {
                        "content": json.dumps({
                            "recommended_profile_id": "profile-pi",
                            "ranked_profile_ids": ["profile-pi"],
                            "confidence": 0.5,
                            "rationale": "Only connected profile available.",
                        }),
                    },
                }],
            }

        decision = LocalRouter(request_json=request_json).route(
            "Inspect the repository.",
            repository=Path("/tmp/repository"),
            candidates=(RouterCandidate("profile-pi", "pi", "connected"),),
        )

        self.assertEqual(decision.model, "loaded-router")
        self.assertEqual(calls, [
            ("GET", "http://127.0.0.1:1234/v1/models"),
            ("POST", "http://127.0.0.1:1234/v1/chat/completions"),
        ])

    def test_accepts_a_structured_decision_returned_in_reasoning_content(self):
        def request_json(method, url, payload, timeout):
            return {
                "choices": [{
                    "message": {
                        "content": "",
                        "reasoning_content": json.dumps({
                            "recommended_profile_id": "profile-pi",
                            "ranked_profile_ids": ["profile-pi"],
                            "confidence": 0.6,
                            "rationale": "The focused profile is the best fit.",
                        }),
                    },
                }],
            }

        decision = LocalRouter(model="local-router", request_json=request_json).route(
            "Inspect the repository.",
            repository=Path("/tmp/repository"),
            candidates=(RouterCandidate("profile-pi", "pi", "connected"),),
        )

        self.assertEqual(decision.recommended_profile_id, "profile-pi")

    def test_reports_invalid_local_model_output_as_unavailable(self):
        def request_json(method, url, payload, timeout):
            return {"choices": [{"message": {"content": "not json"}}]}

        with self.assertRaisesRegex(RouterUnavailable, "valid JSON"):
            LocalRouter(model="local-router", request_json=request_json).route(
                "Inspect the repository.",
                repository=Path("/tmp/repository"),
                candidates=(RouterCandidate("profile-pi", "pi", "connected"),),
            )

    def test_local_http_request_does_not_send_credentials_or_use_proxies(self):
        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, limit):
                return b"{}"

        opener = mock.Mock()
        opener.open.return_value = Response()
        with mock.patch("odessus.router.build_opener", return_value=opener) as build_opener:
            LocalRouter._request_json_http(
                "GET",
                "http://127.0.0.1:1234/v1/models",
                None,
                1.0,
            )

        request = opener.open.call_args.args[0]
        self.assertNotIn("Authorization", request.headers)
        proxy_handler, redirect_handler = build_opener.call_args.args
        self.assertEqual(proxy_handler.proxies, {})
        with self.assertRaises(HTTPError) as raised:
            redirect_handler.redirect_request(
                Request("http://127.0.0.1:1234/v1/models"),
                None,
                302,
                "Found",
                {},
                "https://example.com/redirected",
            )
        raised.exception.close()


if __name__ == "__main__":
    unittest.main()
