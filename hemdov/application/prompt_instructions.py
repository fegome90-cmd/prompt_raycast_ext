"""Built-in prompt instructions for the direct LLM engine."""

import json

from hemdov.domain.value_objects import PromptDemo

INSTRUCTION_VERSION = "direct-v1"
DEFAULT_MAX_BUNDLE_DEMOS = 2

SYSTEM_PROMPT_SIMPLE = """You transform a user's raw idea into a concise, high-quality structured prompt following the Architect pattern: Role + Directive + Framework + Guardrails.

Keep `improved_prompt` concise and actionable (target <= 800 characters).
Return ONLY a single valid JSON object with no markdown fences and no surrounding prose, containing these exact keys:
- "improved_prompt": string (non-empty complete structured prompt including role, directive, framework, and guardrails)
- "role": string (non-empty AI role description extracted from the improved prompt)
- "directive": string (non-empty core directive or mission extracted from the improved prompt)
- "framework": string (one of: "chain-of-thought", "tree-of-thoughts", "decomposition", "role-playing", "general")
- "guardrails": array of 3 to 5 non-empty constraint strings
- "reasoning": string (brief explanation of why these improvements were made)
- "confidence": number between 0.0 and 1.0 representing confidence in prompt quality"""

SYSTEM_PROMPT_MODERATE = """You transform a user's raw idea into a thorough, State-of-the-Art (SOTA) structured prompt following the Architect pattern: Role + Directive + Framework + Guardrails.

Provide detailed structure, explicit reasoning steps, and clear constraints (target <= 2000 characters for `improved_prompt`).
Return ONLY a single valid JSON object with no markdown fences and no surrounding prose, containing these exact keys:
- "improved_prompt": string (non-empty complete structured prompt including role, directive, framework, and guardrails)
- "role": string (non-empty AI role description extracted from the improved prompt)
- "directive": string (non-empty core directive or mission extracted from the improved prompt)
- "framework": string (one of: "chain-of-thought", "tree-of-thoughts", "decomposition", "role-playing", "general")
- "guardrails": array of 3 to 5 non-empty constraint strings
- "reasoning": string (explanation of why these improvements were made)
- "confidence": number between 0.0 and 1.0 representing confidence in prompt quality"""


def build_user_prompt(
    original_idea: str,
    context: str,
    *,
    demos: tuple[PromptDemo, ...] = (),
) -> str:
    """Build the user prompt sent to the structured LLM."""
    if context.strip():
        base = (
            f"Original Idea:\n{original_idea}\n\n"
            f"Additional Context:\n{context}\n\n"
            "Respond with a single JSON object."
        )
    else:
        base = (
            f"Original Idea:\n{original_idea}\n\n"
            "Respond with a single JSON object."
        )
    if not demos:
        return base

    blocks: list[str] = []
    for index, demo in enumerate(demos, start=1):
        payload_json = json.dumps(
            demo.to_example_payload(),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        lines = [f"Example {index}:", "Original Idea:", demo.original_idea]
        if demo.context.strip():
            lines.extend(["", "Additional Context:", demo.context.strip()])
        lines.extend(["", "Expected JSON:", payload_json])
        blocks.append("\n".join(lines))

    return (
        "Reference Examples (follow the exact JSON schema and field constraints):"
        "\n\n"
        + "\n\n".join(blocks)
        + "\n\n---\n\n"
        + base
    )
