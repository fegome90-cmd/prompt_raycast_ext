"""
DSPy Prompt Improver Evaluation Scripts.
"""

from __future__ import annotations

import importlib

__all__ = [
    "PromptImprover",
    "PromptImproverZeroShot",
    "compile_prompt_improver",
    "prompt_improver_metric",
    "load_prompt_improvement_examples",
]

_LAZY_MODULES = {
    "PromptImprover": "eval.src.dspy_prompt_improver",
    "PromptImproverZeroShot": "eval.src.dspy_prompt_improver",
    "compile_prompt_improver": "eval.src.dspy_prompt_optimizer",
    "prompt_improver_metric": "eval.src.dspy_prompt_optimizer",
    "load_prompt_improvement_examples": "eval.src.prompt_improvement_dataset",
}


def __getattr__(name: str):
    module_name = _LAZY_MODULES.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module = importlib.import_module(module_name)
    value = getattr(module, name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
