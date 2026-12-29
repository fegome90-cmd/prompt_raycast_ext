"""Raw ``httpx`` adapter for OpenAI-compatible provider profiles."""

from __future__ import annotations

from typing import Any

import httpx

from hemdov.domain.errors import LLMIncompleteResponseError
from hemdov.domain.ports.structured_llm_port import (
    LLMCallMetadata,
    StructuredLLMResponse,
)
from hemdov.domain.value_objects.model_spec import ModelSpec
from hemdov.infrastructure.llm.profile_loader import ProviderProfileConfig
from hemdov.infrastructure.llm.transport import (
    build_httpx_client,
    post_json,
    resolve_effective_max_tokens,
)


class OpenAICompatibleAdapter:
    """Structured LLM adapter speaking the OpenAI chat-completions protocol."""

    def __init__(
        self,
        profile: ProviderProfileConfig,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._profile = profile
        self._spec = profile.spec
        self._client = build_httpx_client(
            profile.transport_policy,
            proxy_url=profile.proxy_url,
            transport=transport,
        )

    @property
    def model_spec(self) -> ModelSpec:
        return self._spec

    async def generate_structured(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        max_tokens: int | None = None,
    ) -> StructuredLLMResponse:
        effective_max_tokens = resolve_effective_max_tokens(
            default_max_tokens=self._spec.max_tokens,
            requested_max_tokens=max_tokens,
            strict_deepseek_policy=self._profile.strict_deepseek_policy,
        )

        headers: dict[str, str] = {"Content-Type": "application/json"}
        if self._profile.api_key is not None:
            headers["Authorization"] = (
                f"Bearer {self._profile.api_key.get_secret_value()}"
            )

        payload: dict[str, Any] = {
            "model": self._spec.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": self._spec.temperature,
            "max_tokens": effective_max_tokens,
            "n": 1,
            "stream": False,
        }
        if self._spec.supports_json_mode is True:
            payload["response_format"] = {"type": "json_object"}
        if self._profile.strict_deepseek_policy is True:
            payload["thinking"] = {"type": "disabled"}
        payload.update(self._profile.extra_body)

        url = f"{self._profile.base_url.rstrip('/')}/chat/completions"
        data = await post_json(
            self._client,
            url=url,
            headers=headers,
            payload=payload,
        )

        raw_text = self._parse_content(data)

        input_tokens: int | None = None
        output_tokens: int | None = None
        usage = data.get("usage")
        if isinstance(usage, dict):
            prompt_tokens = usage.get("prompt_tokens")
            if type(prompt_tokens) is int:
                input_tokens = prompt_tokens
            completion_tokens = usage.get("completion_tokens")
            if type(completion_tokens) is int:
                output_tokens = completion_tokens

        metadata = LLMCallMetadata(
            provider=self._spec.provider,
            model=self._spec.model,
            profile_id=self._spec.profile_id,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            http_requests=1,
        )
        return StructuredLLMResponse(raw_text=raw_text, metadata=metadata)

    @staticmethod
    def _parse_content(data: dict[str, Any]) -> str:
        choices = data.get("choices")
        if not isinstance(choices, list) or len(choices) != 1:
            raise LLMIncompleteResponseError()
        choice = choices[0]
        if not isinstance(choice, dict):
            raise LLMIncompleteResponseError()
        if choice.get("finish_reason") != "stop":
            raise LLMIncompleteResponseError()
        message = choice.get("message")
        if not isinstance(message, dict):
            raise LLMIncompleteResponseError()
        content = message.get("content")
        if not isinstance(content, str) or not content.strip():
            raise LLMIncompleteResponseError()
        return content

    async def aclose(self) -> None:
        await self._client.aclose()

    def __repr__(self) -> str:
        return (
            f"{type(self).__name__}(profile_id={self._spec.profile_id!r}, "
            f"provider={self._spec.provider!r}, model={self._spec.model!r}, "
            "api_key='[REDACTED]')"
        )
