# eval/src/strategies/complex_strategy.py
import json
import logging
from pathlib import Path

import dspy
from dspy.utils.exceptions import AdapterParseError

from eval.src.dspy_prompt_improver_fewshot import CompilationError
from hemdov.domain.errors import LLMIncompleteResponseError, UpstreamLLMError

from .base import PromptImproverStrategy

logger = logging.getLogger(__name__)


class ComplexStrategy(PromptImproverStrategy):
    """
    Few-shot strategy for complex inputs with KNNFewShot.

    Uses KNNFewShot with k=3 to find the most relevant examples
    from the training set for high-quality prompt improvement.
    """

    def __init__(
        self,
        max_length: int = 5000,
        trainset_path: str | None = None,
        compiled_path: str | None = None,
        k: int = 3
    ):
        """
        Initialize complex strategy with few-shot learning.

        Args:
            max_length: Maximum output length in characters
            trainset_path: Path to few-shot training set (JSON)
            compiled_path: Path to save/load compilation metadata
            k: Number of neighbors for KNNFewShot
        """
        self._max_length = max_length
        self._trainset_path = trainset_path
        self._compiled_path = compiled_path
        self._k = k

        # Import few-shot module lazily
        from eval.src.dspy_prompt_improver_fewshot import (
            PromptImproverWithFewShot,
            load_trainset,
        )

        # Create few-shot improver
        self.improver = PromptImproverWithFewShot(
            compiled_path=compiled_path,
            k=k,
            fallback_to_zeroshot=False  # Require few-shot for complex inputs
        )

        # Require a trainset and compile the few-shot module.
        if not trainset_path or not Path(trainset_path).exists():
            raise FileNotFoundError(f"Few-shot trainset not found: {trainset_path}")

        try:
            trainset = load_trainset(trainset_path)
            self.improver.compile(trainset, k=k)
            if not (
                self.improver._compiled is True
                and self.improver.compiled_improver is not None
            ):
                raise CompilationError("Few-shot compilation produced no compiled module.")
            logger.info(f"ComplexStrategy compiled with k={k}, trainset size={len(trainset)}")
        except (
            OSError,
            json.JSONDecodeError,
            ValueError,
            KeyError,
            TypeError,
            RuntimeError,
            CompilationError,
        ) as e:
            logger.error(f"Failed to compile ComplexStrategy: {e}")
            raise CompilationError(f"Few-shot compilation failed: {e}") from e

    def improve(self, original_idea: str, context: str) -> dspy.Prediction:
        """
        Generate high-quality prompt improvement with few-shot examples.

        Args:
            original_idea: User's original prompt idea
            context: Additional context (optional)

        Returns:
            dspy.Prediction with improved_prompt, role, directive, framework, guardrails

        Raises:
            ValueError: If DSPy Prediction validation fails
            TypeError: If inputs are not strings
            RuntimeError: If DSPy few-shot inference fails
        """
        # Input validation
        self._validate_inputs(original_idea, context)

        if not (
            self.improver._compiled is True
            and self.improver.compiled_improver is not None
        ):
            raise CompilationError("Few-shot module is not compiled.")

        try:
            result = self.improver(original_idea=original_idea, context=context)
        except UpstreamLLMError:
            raise
        except AdapterParseError:
            raise LLMIncompleteResponseError("LLM provider returned an incomplete response.") from None
        except Exception as e:
            logger.error(f"DSPy KNNFewShot error in ComplexStrategy: {e}")
            raise RuntimeError(f"DSPy PromptImprover failed: {e}") from e

        # Validate Prediction structure
        self._validate_prediction(result)

        # Truncate if exceeds max length
        if len(result.improved_prompt) > self._max_length:
            result.improved_prompt = self._truncate_at_sentence(
                result.improved_prompt,
                self._max_length,
                add_suffix=False  # Complex prompts don't need "..."
            )

        return result

    @property
    def name(self) -> str:
        return "complex"
