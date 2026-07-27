"""
NLaC Builder - Compiles structured PromptObjects.

The "Compiler" for NLaC - builds structured prompts using:
- Domain Classification (deterministic, keyword-based)
- Role Injection (domain-aware via RoleRegistry)
- Directive Generation (deterministic from intent+idea+domain)
- RaR (Rephrase and Respond) for complex inputs
- Context Injection for SQL schemas
- Strategy selection based on complexity + intent
- KNN few-shot examples from ComponentCatalog
"""

import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from hemdov.domain.dto.nlac_models import (
    NLaCRequest,
    PromptObject,
)
from hemdov.domain.services.complexity_analyzer import ComplexityAnalyzer, ComplexityLevel
from hemdov.domain.services.directive_generator import DirectiveGenerator
from hemdov.domain.services.domain_classifier import DomainClassifier
from hemdov.domain.services.fewshot_eligibility import FewShotEligibilityGate
from hemdov.domain.services.intent_classifier import IntentClassifier
from hemdov.domain.services.knn_provider import (
    FewShotExample,
    FindExamplesResult,
    KNNProvider,
    KNNProviderError,
    handle_knn_failure,
)
from hemdov.domain.services.role_registry import RoleRegistry

logger = logging.getLogger(__name__)

# Default guardrails applied when not specified
_DEFAULT_GUARDRAILS = [
    "Provide concrete, actionable steps.",
    "State assumptions and constraints explicitly.",
    "Define clear success criteria.",
]

# --- Few-shot injection budget constants ---
# These limits prevent KNN examples from dominating the prompt.
# A 141-char base template should never be inflated to 5000+ chars.
MAX_FEWSHOT_EXAMPLES: int = 2
MAX_EXAMPLE_INPUT_CHARS: int = 200
MAX_EXAMPLE_OUTPUT_CHARS: int = 600
MAX_TOTAL_FEWSHOT_CHARS: int = 1_200
MAX_FEWSHOT_RATIO: float = 0.50  # examples ≤ 50% of base template


@dataclass(frozen=True)
class FewShotBudget:
    """Tracks injection budget consumption."""

    max_examples: int = MAX_FEWSHOT_EXAMPLES
    max_output_chars: int = MAX_EXAMPLE_OUTPUT_CHARS
    max_total_chars: int = MAX_TOTAL_FEWSHOT_CHARS
    injected_chars: int = 0
    rejected_count: int = 0
    rejected_reasons: list[str] | None = None

    def remaining(self) -> int:
        """Characters remaining in budget."""
        return max(0, self.max_total_chars - self.injected_chars)

    def can_fit(self, example_chars: int) -> bool:
        """Check if an example fits within budget."""
        return (
            self.injected_chars + example_chars <= self.max_total_chars
            and self.rejected_count + (1 if not self.can_fit(example_chars) else 0) < self.max_examples
        )


def render_fewshot_example(
    example: FewShotExample,
    max_input_chars: int = MAX_EXAMPLE_INPUT_CHARS,
    max_output_chars: int = MAX_EXAMPLE_OUTPUT_CHARS,
) -> str | None:
    """
    Render a few-shot example within budget limits.

    Truncates input/output to preserve complete structural units
    (objective, pattern, constraints, expected format).
    If the output cannot be meaningfully summarized, returns None.

    Args:
        example: The few-shot example to render
        max_input_chars: Maximum characters for input section
        max_output_chars: Maximum characters for output section

    Returns:
        Rendered string or None if example should be excluded
    """
    # Truncate input
    input_text = example.input_idea
    if len(input_text) > max_input_chars:
        input_text = input_text[:max_input_chars].rsplit(" ", 1)[0] + "..."

    # Truncate output — try to cut at a natural boundary
    output_text = example.improved_prompt
    if len(output_text) > max_output_chars:
        # Try to cut at a section boundary (## or numbered list)
        cut_at = max_output_chars
        for marker in ["\n## ", "\n### ", "\n1. ", "\n- "]:
            last_marker = output_text.rfind(marker, 0, max_output_chars)
            if last_marker > max_output_chars // 2:
                cut_at = last_marker
                break
        output_text = output_text[:cut_at].rstrip()
        # Only include if we have at least 30% of the original
        if len(output_text) < len(example.improved_prompt) * 0.3:
            return None

    parts = [f"**Input:** {input_text}"]
    if example.input_context:
        context = example.input_context
        if len(context) > max_input_chars:
            context = context[:max_input_chars].rsplit(" ", 1)[0] + "..."
        parts.append(f"**Context:** {context}")
    parts.append(f"**Output:** {output_text}")

    return "\n".join(parts)


class NLaCBuilder:
    """
    Compiles prompts using Role + RaR + Context Injection.

    Based on:
    - DSPy compiler pattern (prompt optimization)
    - MultiAIGCD techniques (role injection, RaR)
    - KNN few-shot learning (ComponentCatalog)
    """

    def __init__(self, knn_provider: KNNProvider | None = None):
        """
        Initialize builder with dependencies.

        Args:
            knn_provider: Optional KNNProvider for few-shot examples
        """
        self.complexity_analyzer = ComplexityAnalyzer()
        self.intent_classifier = IntentClassifier()
        self.domain_classifier = DomainClassifier()
        self.role_registry = RoleRegistry()
        self.directive_generator = DirectiveGenerator()
        self.knn_provider = knn_provider

    def build(self, request: NLaCRequest) -> PromptObject:
        """
        Construct a structured PromptObject from NLaCRequest.

        Pipeline:
        1. Classify intent
        2. Analyze complexity
        3. Classify domain from idea + context
        4. Select strategy
        5. Select role from domain + intent + complexity
        6. Generate directive from intent + idea + domain
        7. Determine techniques
        8. Fetch KNN examples (if KNNProvider available)
        9. Build template (with RaR if complex, with few-shot examples)
        10. Compile complete metadata

        Args:
            request: NLaCRequest with idea, context, inputs

        Returns:
            PromptObject with structured template and metadata
        """
        # Step 1: Classify intent
        intent_str = self.intent_classifier.classify(request)
        intent_type = self.intent_classifier.get_intent_type(intent_str)

        logger.debug(
            f"Building PromptObject | intent={intent_type} | idea_length={len(request.idea)}"
        )

        # Step 2: Analyze complexity
        complexity = self.complexity_analyzer.analyze(request.idea, request.context)

        # Step 3: Classify domain from idea + context
        domain_classification = self.domain_classifier.classify(request.idea, request.context)

        # Step 4: Select strategy
        strategy = self._select_strategy(complexity, intent_str)

        # Step 5: Select role from domain + intent + complexity
        role_selection = self.role_registry.select(
            domain=domain_classification.domain,
            intent=intent_str,
            complexity=complexity.value,
        )

        # Step 6: Generate directive
        directive = self.directive_generator.generate(
            intent=intent_str,
            idea=request.idea,
            domain=domain_classification.domain,
        )

        # Step 7: Determine techniques used
        techniques: list[str] = ["role-injection"]
        if complexity == ComplexityLevel.COMPLEX:
            techniques.append("rephrase-and-respond")

        # Step 8: Fetch KNN examples (with domain eligibility, budget, and abstention)
        knn_failed = False
        knn_error = None
        fewshot_examples: list[FewShotExample] = []
        fewshot_budget = FewShotBudget()
        fewshot_highest_similarity = 0.0
        fewshot_met_threshold = False
        fewshot_rejected_reason: str | None = None
        fewshot_total_candidates = 0
        fewshot_domain_candidates = 0
        fewshot_domain_rejected_count = 0

        if self.knn_provider:
            techniques.append("knn-few-shot")
            # Determine k based on complexity (k=3 for simple/moderate, k=5 for complex)
            k = 5 if complexity == ComplexityLevel.COMPLEX else 3

            # For REFACTOR, filter by expected_output (CRITICAL for MultiAIGCD Scenario III)
            has_expected_output = intent_str.startswith("refactor")

            try:
                # Fetch candidates from KNN
                result: FindExamplesResult = self.knn_provider.find_examples_with_metadata(
                    intent=intent_str,
                    complexity=complexity.value,
                    k=k,
                    has_expected_output=has_expected_output,
                    user_input=request.idea,
                )

                fewshot_highest_similarity = result.highest_similarity
                fewshot_met_threshold = result.met_threshold
                fewshot_total_candidates = result.total_candidates

                # Step 8b: Filter by domain eligibility BEFORE budget
                eligibility_gate = FewShotEligibilityGate(
                    query_domain=domain_classification.domain,
                )
                eligibility_result = eligibility_gate.filter(result.examples)
                fewshot_domain_candidates = len(eligibility_result.accepted)
                fewshot_domain_rejected_count = eligibility_result.rejected_count

                if eligibility_result.rejected_count > 0:
                    logger.info(
                        f"KNN domain filter: {eligibility_result.rejected_count} examples "
                        f"rejected for domain mismatch (query_domain={domain_classification.domain})"
                    )

                if not eligibility_result.accepted:
                    # No domain-compatible examples
                    fewshot_rejected_reason = "no_domain_candidates"
                    logger.info(
                        f"KNN abstained: no domain-compatible examples for "
                        f"domain={domain_classification.domain}. "
                        f"Returning clean base template."
                    )
                elif not result.met_threshold:
                    # ABSTAIN: no examples met similarity threshold
                    fewshot_rejected_reason = "below_threshold"
                    logger.info(
                        f"KNN abstained: highest similarity {result.highest_similarity:.3f} "
                        f"< threshold {result.threshold_used:.3f}. "
                        f"Returning clean base template."
                    )
                else:
                    # Apply budget limits to domain-compatible examples
                    fewshot_examples, fewshot_budget = self._apply_fewshot_budget(
                        eligibility_result.accepted
                    )
                    if fewshot_budget.rejected_count > 0:
                        fewshot_rejected_reason = "budget_exceeded"

                logger.info(
                    f"KNN retrieval: {fewshot_total_candidates} total, "
                    f"{fewshot_domain_candidates} domain-compatible, "
                    f"{len(fewshot_examples)} injected, "
                    f"highest_sim={result.highest_similarity:.3f}, "
                    f"met_threshold={result.met_threshold}"
                )
            except (KNNProviderError, ConnectionError, TimeoutError) as e:
                # Expected transient failures - degrade gracefully
                knn_failed, knn_error = handle_knn_failure(logger, "NLaCBuilder.build", e)
                # Continue with empty examples list
            except (RuntimeError, KeyError, TypeError, ValueError) as e:
                # Code bugs - should propagate to surface the issue
                logger.exception(
                    f"Unexpected KNN error (code bug) in NLaCBuilder.build: {type(e).__name__}"
                )
                raise

        # Step 9: Build template
        if complexity == ComplexityLevel.COMPLEX:
            template = self._build_rar_template(request, role_selection.role, fewshot_examples)
        else:
            template = self._build_simple_template(request, role_selection.role, fewshot_examples)

        # Step 10: Build complete strategy metadata
        base_template_length = len(template) - sum(
            len(render_fewshot_example(ex) or "") for ex in fewshot_examples
        )
        strategy_meta = {
            "strategy": strategy,
            "complexity": complexity.value,
            "intent": intent_str,
            "role": role_selection.role,
            "directive": directive,
            "framework": "general",
            "guardrails": _DEFAULT_GUARDRAILS,
            "domain": domain_classification.domain,
            "domain_confidence": domain_classification.confidence,
            "role_source": role_selection.source,
            "techniques": techniques,
            "rar_used": complexity == ComplexityLevel.COMPLEX,
            # KNN observability
            "fewshot_count": len(fewshot_examples),
            "fewshot_injected_chars": fewshot_budget.injected_chars,
            "fewshot_highest_similarity": fewshot_highest_similarity,
            "fewshot_met_threshold": fewshot_met_threshold,
            "fewshot_rejected_reason": fewshot_rejected_reason,
            "fewshot_total_candidates": fewshot_total_candidates,
            "fewshot_domain_candidates": fewshot_domain_candidates,
            "fewshot_domain_rejected_count": fewshot_domain_rejected_count,
            "query_domain": domain_classification.domain,
            "compatible_domains": list(eligibility_gate.compatible_domains) if self.knn_provider else [],
            "knn_enabled": self.knn_provider is not None,
            "knn_failed": knn_failed,
            "knn_error": knn_error,
        }

        # Step 11: Build constraints
        constraints = self._build_constraints(request, complexity)

        return PromptObject(
            id=str(uuid.uuid4()),
            version="1.0.0",
            intent_type=intent_type,
            template=template,
            strategy_meta=strategy_meta,
            constraints=constraints,
            created_at=datetime.now(UTC).isoformat(),
            updated_at=datetime.now(UTC).isoformat(),
            knn_failed=knn_failed,
            knn_error=knn_error,
        )

    def _select_strategy(self, complexity: ComplexityLevel, intent: str) -> str:
        """Select strategy based on complexity + intent."""
        # Debug intent always uses debug-focused strategy
        if intent.startswith("debug"):
            if complexity == ComplexityLevel.SIMPLE:
                return "simple_debug"
            elif complexity == ComplexityLevel.MODERATE:
                return "moderate_debug"
            else:
                return "complex_debug"

        # Refactor intent
        elif intent.startswith("refactor"):
            if complexity == ComplexityLevel.SIMPLE:
                return "simple_refactor"
            else:
                return "complex_refactor"

        # Explain intent
        elif intent == "explain":
            return "explain"

        # Generate/Default
        else:
            return complexity.value  # "simple", "moderate", "complex"

    def _apply_fewshot_budget(
        self, examples: list[FewShotExample]
    ) -> tuple[list[FewShotExample], FewShotBudget]:
        """
        Apply budget limits to few-shot examples.

        Enforces:
        - Max examples count
        - Max output chars per example
        - Max total injected chars

        Args:
            examples: Ranked examples from KNN (already sorted by similarity)

        Returns:
            Tuple of (filtered_examples, budget_used)
        """
        budget = FewShotBudget()
        accepted: list[FewShotExample] = []
        rejected_reasons: list[str] = []

        for ex in examples:
            # Check example count limit
            if len(accepted) >= budget.max_examples:
                rejected_reasons.append("max_examples")
                break

            # Render with budget limits
            rendered = render_fewshot_example(ex)
            if rendered is None:
                rejected_reasons.append("output_too_large")
                continue

            # Check total char budget
            if budget.injected_chars + len(rendered) > budget.max_total_chars:
                rejected_reasons.append("budget_exceeded")
                continue

            accepted.append(ex)
            budget = FewShotBudget(
                max_examples=budget.max_examples,
                max_output_chars=budget.max_output_chars,
                max_total_chars=budget.max_total_chars,
                injected_chars=budget.injected_chars + len(rendered),
                rejected_count=budget.rejected_count + (1 if rejected_reasons else 0),
                rejected_reasons=rejected_reasons or None,
            )

        if rejected_reasons:
            logger.info(
                f"KNN budget: {len(accepted)}/{len(examples)} examples accepted, "
                f"rejected reasons: {rejected_reasons}"
            )

        return accepted, budget

    def _build_simple_template(
        self, request: NLaCRequest, role: str, fewshot_examples: list[FewShotExample] | None = None
    ) -> str:
        """Build simple template without RaR, optionally with few-shot examples."""
        template_parts = [
            f"# Role\nYou are a {role}.",
            "",
            "# Task",
        ]

        # Add the core idea
        template_parts.append(request.idea)

        # Add context if provided
        if request.context and request.context.strip():
            template_parts.extend(
                [
                    "",
                    "# Context",
                    request.context,
                ]
            )

        # Add structured inputs (code snippet, error log)
        if request.inputs:
            if request.inputs.code_snippet:
                template_parts.extend(
                    [
                        "",
                        "# Code",
                        "```",
                        request.inputs.code_snippet,
                        "```",
                    ]
                )

            if request.inputs.error_log:
                template_parts.extend(
                    [
                        "",
                        "# Error",
                        request.inputs.error_log,
                    ]
                )

            if request.inputs.target_language:
                template_parts.extend(
                    [
                        "",
                        f"# Target Language: {request.inputs.target_language}",
                    ]
                )

        # Add few-shot examples if available (budget already applied)
        if fewshot_examples:
            template_parts.extend(
                [
                    "",
                    "# Examples",
                    "Here are some similar examples to guide you:",
                    "",
                ]
            )
            for i, ex in enumerate(fewshot_examples, 1):
                rendered = render_fewshot_example(ex)
                if rendered:
                    template_parts.extend(
                        [
                            f"## Example {i}",
                            rendered,
                            "",
                        ]
                    )

        return "\n".join(template_parts)

    def _build_rar_template(
        self, request: NLaCRequest, role: str, fewshot_examples: list[FewShotExample] | None = None
    ) -> str:
        """
        Build template with RaR (Rephrase and Respond) and few-shot examples.

        For complex inputs, we first rephrase the request to:
        1. Clarify ambiguity
        2. Expand implicit requirements
        3. Structure the problem space

        Few-shot examples are added after RaR for guidance.
        """
        template_parts = [
            "# Role",
            f"You are a {role}.",
            "",
            "# Understanding the Request",
            "First, let me rephrase the request to ensure clarity:",
            "",
        ]

        # Rephrase section (RaR)
        rephrase = self._rephrase_request(request)
        template_parts.append(f"**Original Request:** {request.idea}")
        template_parts.append(f"**Rephrased Understanding:** {rephrase}")

        # Add the structured response section
        template_parts.extend(
            [
                "",
                "# Task",
                "Based on the above understanding, please:",
            ]
        )

        # Add context if provided
        if request.context and request.context.strip():
            template_parts.extend(
                [
                    "",
                    "## Additional Context",
                    request.context,
                ]
            )

        # Add structured inputs
        if request.inputs:
            if request.inputs.code_snippet:
                template_parts.extend(
                    [
                        "",
                        "## Code to Work With",
                        "```",
                        request.inputs.code_snippet,
                        "```",
                    ]
                )

            if request.inputs.error_log:
                template_parts.extend(
                    [
                        "",
                        "## Error Information",
                        request.inputs.error_log,
                    ]
                )

            if request.inputs.target_framework:
                template_parts.append(f"\n**Framework:** {request.inputs.target_framework}")

        # Add few-shot examples if available (budget already applied)
        if fewshot_examples:
            template_parts.extend(
                [
                    "",
                    "## Reference Examples",
                    "These examples may help guide your approach:",
                    "",
                ]
            )
            for i, ex in enumerate(fewshot_examples[:3], 1):  # Limit to 3 for RAR
                rendered = render_fewshot_example(ex)
                if rendered:
                    template_parts.extend(
                        [
                            f"### Example {i}",
                            rendered,
                            "",
                        ]
                    )

        # Add requirements
        template_parts.extend(
            [
                "",
                "## Requirements",
                "- Provide a clear, well-structured response",
                "- Include code examples where applicable",
                "- Explain your reasoning",
            ]
        )

        return "\n".join(template_parts)

    def _rephrase_request(self, request: NLaCRequest) -> str:
        """Rephrase complex request for clarity (RaR technique)."""
        # This is a simplified rephrasing - in production could use LLM
        idea = request.idea

        # Detect key elements
        has_code = request.inputs and request.inputs.code_snippet
        has_error = request.inputs and request.inputs.error_log

        # Build rephrased version
        rephrase_parts = []

        if has_error:
            rephrase_parts.append("debug and fix the error")
        elif "optimizar" in idea.lower() or "refactor" in idea.lower():
            rephrase_parts.append("optimize the code for better performance and maintainability")
        else:
            rephrase_parts.append("implement the requested functionality")

        if request.context:
            rephrase_parts.append("considering the provided context and requirements")

        if has_code:
            rephrase_parts.append("for the given code snippet")

        # Capitalize and join
        result = " ".join(rephrase_parts)
        return result[0].upper() + result[1:] if result else "Process the request"

    def _build_constraints(
        self, request: NLaCRequest, complexity: ComplexityLevel
    ) -> dict[str, object]:
        """Build constraints dict for the prompt."""
        constraints: dict[str, object] = {}

        # Length constraint based on complexity
        if complexity == ComplexityLevel.SIMPLE:
            constraints["max_tokens"] = 500
        elif complexity == ComplexityLevel.MODERATE:
            constraints["max_tokens"] = 1000
        else:
            constraints["max_tokens"] = 2000

        # Format constraints
        if request.inputs and request.inputs.target_language:
            constraints["format"] = f"code in {request.inputs.target_language}"

        # Quality constraints
        constraints["include_examples"] = complexity != ComplexityLevel.SIMPLE
        constraints["include_explanation"] = complexity == ComplexityLevel.COMPLEX

        return constraints
