"""Synthetic physical-transport tests for production direct DeepSeek binding."""
import asyncio
import json
import unittest
from unittest.mock import patch

import dspy
import httpx

from eval.src.strategies.moderate_strategy import ModerateStrategy
from eval.src.strategies.simple_strategy import SimpleStrategy
from hemdov.domain.errors import (
    LLMAuthenticationError,
    LLMIncompleteResponseError,
    LLMInsufficientBalanceError,
    LLMRateLimitError,
    LLMUpstreamFailureError,
    LLMUpstreamTimeoutError,
    LLMUpstreamUnavailableError,
)
from hemdov.infrastructure.adapters import deepseek_adapter as direct

PROMPT = "Revisa este ejemplo ficticio sin modificar nada."
KEY = "synthetic-dedicated-key-no-network"
CANONICAL = "https://api.deepseek.com"
REPLY = """[[ ## reasoning ## ]]
Synthetic only.
[[ ## improved_prompt ## ]]
Revisa el ejemplo sin modificar nada.
[[ ## role ## ]]
Revisor ficticio
[[ ## directive ## ]]
Revisa
[[ ## framework ## ]]
decomposition
[[ ## guardrails ## ]]
Solo lectura
[[ ## confidence ## ]]
0.5
[[ ## completed ## ]]"""


class StrictDirectTests(unittest.TestCase):
    def make(self, scenario="success"):
        calls = []
        def handler(request):
            calls.append(request)
            self.assertEqual(request.method, "POST")
            self.assertEqual(str(request.url), CANONICAL + "/chat/completions")
            body = json.loads(request.content)
            self.assertEqual(body["model"], "deepseek-flash")
            self.assertEqual(body["n"], 1)
            self.assertEqual(body["max_tokens"], 2000)
            self.assertEqual(body["thinking"], {"type": "disabled"})
            self.assertFalse(body.get("tools"))
            self.assertNotIn("response_format", body)
            if scenario in (401, 402, 429, 503):
                return httpx.Response(scenario, json={"error": {"message": "synthetic failure"}})
            if scenario == "ambiguous":
                raise httpx.ReadTimeout("synthetic delivery unknown", request=request)
            if scenario == "connection":
                raise httpx.ConnectError("synthetic connection failure", request=request)
            if scenario == "redirect":
                return httpx.Response(302, headers={"location": "https://example.invalid/never"})
            content = REPLY if scenario != "malformed" else "synthetic malformed"
            if scenario == "empty":
                content = "  "
            choice = {"index": 0, "message": {"role": "assistant", "content": content},
                      "finish_reason": "length" if scenario == "length" else "stop"}
            choices = [choice, choice] if scenario == "multiple" else [choice]
            return httpx.Response(200, json={"id":"synthetic","object":"chat.completion",
                "created":1,"model":"deepseek-flash","choices":choices,
                "usage":{"prompt_tokens":42,"completion_tokens":24,"total_tokens":66}})
        def client(**kw):
            self.assertIs(kw["follow_redirects"], False)
            self.assertIs(kw["trust_env"], False)
            self.assertEqual(kw["timeout"].connect, 10.0)
            self.assertEqual(kw["timeout"].read, 60.0)
            return httpx.Client(transport=httpx.MockTransport(handler), **kw)
        with patch.object(direct, "DefaultHttpxClient", side_effect=client):
            adapter = direct.create_deepseek_adapter(
                model="deepseek-flash", api_key=KEY, api_base=CANONICAL,
                temperature=0, use_v3_signature=True, strict_api_route=True,
            )
        self.assertEqual(adapter.client.max_retries, 0)
        self.addCleanup(adapter.client.close)
        return adapter, calls

    def test_exact_route_single_post(self):
        adapter, calls = self.make()
        self.assertEqual(adapter(prompt=PROMPT), [REPLY])
        self.assertEqual(len(calls), 1)

    def test_route_refuses_wrong_model_host_and_missing_dedicated_key_before_sdk(self):
        valid = dict(model="deepseek-flash", api_key=KEY, api_base=CANONICAL, strict_api_route=True)
        for change in ({"model":"deepseek-v4-flash"},{"api_base":None},
                       {"api_base":"https://example.invalid"},{"api_base":CANONICAL+"/v1"},
                       {"api_base":CANONICAL+"?bad=1"},{"api_key":None},{"api_key":""},{"api_key":"x y"}):
            with self.subTest(change=list(change)), patch.dict("os.environ",
                 {"DEEPSEEK_API_KEY":"synthetic-inherited-do-not-use"}), patch.object(direct,"OpenAI") as sdk:
                with self.assertRaises(direct.DeepSeekRouteConfigError):
                    direct.create_deepseek_adapter(**(valid | change))
                sdk.assert_not_called()

    def test_no_retries_on_auth_credit_transient_unknown_or_redirect(self):
        expected_errors = {
            401: LLMAuthenticationError,
            402: LLMInsufficientBalanceError,
            429: LLMRateLimitError,
            503: LLMUpstreamUnavailableError,
            "ambiguous": LLMUpstreamTimeoutError,
            "connection": LLMUpstreamUnavailableError,
            "redirect": LLMUpstreamFailureError,
        }
        for scenario, expected_error in expected_errors.items():
            with self.subTest(scenario=scenario):
                adapter,calls=self.make(scenario)
                with self.assertRaises(expected_error) as ctx:
                    adapter(prompt=PROMPT)
                self.assertIs(type(ctx.exception), expected_error)
                self.assertEqual(len(calls),1)

    def test_rejects_incomplete_empty_or_multiple_without_padding(self):
        for scenario in ("length","empty","multiple"):
            with self.subTest(scenario=scenario):
                adapter,calls=self.make(scenario)
                with self.assertRaises(LLMIncompleteResponseError) as ctx:
                    adapter(prompt=PROMPT)
                self.assertIs(type(ctx.exception), LLMIncompleteResponseError)
                self.assertEqual(len(calls),1)

    def test_strict_n_and_cap_reject_before_transport(self):
        adapter,calls=self.make()
        for kw in ({"n":2},{"n":0},{"n":True},{"n":"1"},{"n":1.0},
                   {"max_tokens":2001},{"max_tokens":0},{"max_tokens":True}):
            with self.subTest(kw=kw),self.assertRaises(ValueError):
                adapter(prompt=PROMPT,**kw)
        self.assertEqual(len(calls),0)

    def test_simple_moderate_use_same_formatter_and_no_teacher_or_json_fallback(self):
        for cls in (SimpleStrategy, ModerateStrategy):
            with self.subTest(strategy=cls.__name__):
                adapter,calls=self.make()
                with patch.object(dspy,"KNNFewShot",side_effect=AssertionError("Unexpected teacher")),                      patch.object(dspy,"BootstrapFewShot",side_effect=AssertionError("Unexpected teacher")),                      dspy.context(lm=adapter,adapter=direct.DeepSeekNoFallbackChatAdapter()):
                    out=cls().improve(PROMPT,"")
                self.assertIn("Revisa el ejemplo",out.improved_prompt)
                self.assertEqual(len(calls),1)
                adapter,calls=self.make("malformed")
                with dspy.context(lm=adapter,adapter=direct.DeepSeekNoFallbackChatAdapter()):
                    with self.assertRaises(LLMIncompleteResponseError) as ctx:
                        cls().improve(PROMPT,"")
                self.assertIs(type(ctx.exception), LLMIncompleteResponseError)
                self.assertEqual(len(calls),1)

    def test_strategies_propagate_typed_upstream_errors_without_rewrapping(self):
        for cls in (SimpleStrategy, ModerateStrategy):
            with self.subTest(strategy=cls.__name__):
                adapter,calls=self.make(429)
                with patch.object(dspy,"KNNFewShot",side_effect=AssertionError("Unexpected teacher")),                      patch.object(dspy,"BootstrapFewShot",side_effect=AssertionError("Unexpected teacher")),                      dspy.context(lm=adapter,adapter=direct.DeepSeekNoFallbackChatAdapter()):
                    with self.assertRaises(LLMRateLimitError) as ctx:
                        cls().improve(PROMPT,"")
                self.assertIs(type(ctx.exception), LLMRateLimitError)
                self.assertEqual(len(calls),1)

    def test_no_unqualified_async_fallback(self):
        adapter,calls=self.make()
        with self.assertRaises(RuntimeError):
            asyncio.run(direct.DeepSeekNoFallbackChatAdapter().acall(adapter,{},None,[],{}))
        self.assertEqual(len(calls),0)

    def test_default_selector_routes_long_input_to_moderate_without_complex(self):
        from eval.src.strategy_selector import StrategySelector
        adapter, calls = self.make()
        long_idea = "diseña una arquitectura de microservicios escalable " * 10
        self.assertGreater(len(long_idea), 305)
        with patch.object(dspy, "KNNFewShot", side_effect=AssertionError("Unexpected teacher")), \
             patch.object(dspy, "BootstrapFewShot", side_effect=AssertionError("Unexpected teacher")), \
             dspy.context(lm=adapter, adapter=direct.DeepSeekNoFallbackChatAdapter()):
            selector = StrategySelector()
            strategy = selector.select(long_idea, "con alta disponibilidad")
            self.assertEqual(strategy.name, "moderate")
            self.assertIs(
                selector.get_degradation_flags()["complex_strategy_disabled"], True
            )
            out = strategy.improve(long_idea, "con alta disponibilidad")
        self.assertIn("Revisa el ejemplo", out.improved_prompt)
        self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()
