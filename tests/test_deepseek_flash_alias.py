"""Offline regression tests for DeepSeek Flash V4.1 aliases."""
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from hemdov.infrastructure.adapters.deepseek_adapter import (
    DeepSeekDSPyAdapter,
    create_deepseek_adapter,
)

FLASH_ALIASES = (
    "deepseek-flash",
    "deepseek-v4-flash",
    "deepseek-v4-flash-vision-exp",
)
V4_MODELS = (*FLASH_ALIASES, "deepseek-v4-pro")
SDK = "hemdov.infrastructure.adapters.deepseek_adapter.OpenAI"
DISABLED_THINKING = {"thinking": {"type": "disabled"}}
SYNTHETIC_PROMPT = "Produce a concise synthetic test prompt."


class DeepSeekFlashAliasTests(unittest.TestCase):
    def make_adapter(self, model=None, *, v3=False, **kwargs):
        sdk_context = patch(SDK)
        sdk = sdk_context.start()
        self.addCleanup(sdk_context.stop)
        sdk.return_value.chat.completions.create.return_value = SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="synthetic output"))],
            usage=None,
        )
        args = {"api_key": "synthetic-key-no-network", "temperature": 0.0,
                "use_v3_signature": v3, **kwargs}
        adapter = create_deepseek_adapter(**args) if model is None else create_deepseek_adapter(model=model, **args)
        return adapter, sdk.return_value.chat.completions.create

    def test_canonical_defaults(self):
        adapter, create = self.make_adapter()
        self.assertEqual(adapter.model, "deepseek-flash")
        adapter.basic_request(SYNTHETIC_PROMPT)
        self.assertEqual(create.call_args.kwargs["model"], "deepseek-flash")
        with patch(SDK):
            self.assertEqual(DeepSeekDSPyAdapter(api_key="synthetic-key-no-network").model, "deepseek-flash")

    def test_flash_aliases_v2_preserve_request_settings(self):
        for model in FLASH_ALIASES:
            with self.subTest(model=model):
                adapter, create = self.make_adapter(model)
                self.assertEqual(adapter.basic_request(SYNTHETIC_PROMPT), "synthetic output")
                payload = create.call_args.kwargs
                self.assertEqual(payload["model"], model)
                self.assertEqual(payload["extra_body"], DISABLED_THINKING)
                self.assertEqual(payload["temperature"], 0.0)
                self.assertEqual(payload["max_tokens"], 2000)
                self.assertEqual(payload["messages"], [{"role": "user", "content": SYNTHETIC_PROMPT}])
                create.assert_called_once()

    def test_flash_aliases_v3_keep_list_contract(self):
        messages = [{"role": "user", "content": SYNTHETIC_PROMPT}]
        for model in FLASH_ALIASES:
            with self.subTest(model=model):
                adapter, create = self.make_adapter(model, v3=True)
                self.assertEqual(adapter(messages=messages), ["synthetic output"])
                payload = create.call_args.kwargs
                self.assertEqual(payload["model"], model)
                self.assertEqual(payload["extra_body"], DISABLED_THINKING)
                self.assertEqual(payload["messages"], messages)
                self.assertEqual(payload["n"], 1)
                self.assertEqual(payload["max_tokens"], 2000)
                create.assert_called_once()

    def test_explicit_thinking_and_empty_extra_body_preserved(self):
        for model in V4_MODELS:
            for body in ({"thinking": {"type": "enabled"}}, {}):
                with self.subTest(model=model, body=body):
                    adapter, create = self.make_adapter(model, v3=True, extra_body=body)
                    adapter(prompt=SYNTHETIC_PROMPT)
                    self.assertEqual(create.call_args.kwargs["extra_body"], body)

    def test_v4_cap_at_construction_before_sdk(self):
        for model in V4_MODELS:
            with self.subTest(model=model), patch(SDK) as sdk:
                with self.assertRaisesRegex(ValueError, "exceeds DeepSeek V4 limit"):
                    create_deepseek_adapter(
                        model=model, api_key="synthetic-key-no-network", max_tokens=384001
                    )
                sdk.assert_not_called()

    def test_v4_cap_on_both_request_interfaces(self):
        for model in V4_MODELS:
            for v3 in (False, True):
                with self.subTest(model=model, v3=v3):
                    adapter, create = self.make_adapter(model, v3=v3)
                    with self.assertRaisesRegex(ValueError, "exceeds DeepSeek V4 limit"):
                        adapter(prompt=SYNTHETIC_PROMPT, max_tokens=384001)
                    create.assert_not_called()
                    adapter(prompt=SYNTHETIC_PROMPT, max_tokens=384000)
                    self.assertEqual(create.call_args.kwargs["max_tokens"], 384000)

    def test_pro_keeps_prior_default_thinking_protection(self):
        adapter, create = self.make_adapter("deepseek-v4-pro")
        adapter.basic_request(SYNTHETIC_PROMPT)
        self.assertEqual(create.call_args.kwargs["model"], "deepseek-v4-pro")
        self.assertEqual(create.call_args.kwargs["extra_body"], DISABLED_THINKING)

    def test_unrelated_model_keeps_prior_behavior(self):
        adapter, create = self.make_adapter("deepseek-chat", max_tokens=384001)
        adapter.basic_request(SYNTHETIC_PROMPT, max_tokens=384001)
        self.assertEqual(create.call_args.kwargs["model"], "deepseek-chat")
        self.assertIsNone(create.call_args.kwargs["extra_body"])
        self.assertEqual(create.call_args.kwargs["max_tokens"], 384001)


if __name__ == "__main__":
    unittest.main()
