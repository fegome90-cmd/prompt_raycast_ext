"""Raw ``httpx`` adapter for Ollama ``/api/chat`` profiles."""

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


class OllamaAdapter:
    """Structured LLM adapter speaking Ollama's ``/api/chat`` protocol."""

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
        payload: dict[str, Any] = {
            "model": self._spec.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "stream": False,
            "options": {
                "temperature": self._spec.temperature,
                "num_predict": effective_max_tokens,
            },
        }
        if self._spec.supports_json_mode is True:
            payload["format"] = "json"
        payload.update(self._profile.extra_body)

        url = f"{self._profile.base_url.rstrip('/')}/api/chat"
        data = await post_json(
            self._client,
            url=url,
            headers=headers,
            payload=payload,
        )

        raw_text = self._parse_content(data)

        input_tokens: int | None = None
        output_tokens: int | None = None
        prompt_eval_count = data.get("prompt_eval_count")
        if type(prompt_eval_count) is int:
            input_tokens = prompt_eval_count
        eval_count = data.get("eval_count")
        if type(eval_count) is int:
            output_tokens = eval_count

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
        if data.get("done") is not True:
            raise LLMIncompleteResponseError()
        done_reason = data.get("done_reason")
        if done_reason not in ("stop", None):
            raise LLMIncompleteResponseError()
        message = data.get("message")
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
            f"provider={self._spec.provider!r}, model={self._spec.model!r})"
        )
