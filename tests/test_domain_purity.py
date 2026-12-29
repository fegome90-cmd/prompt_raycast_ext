"""AST purity guard for the hemdov/domain layer."""

from __future__ import annotations

import ast
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DOMAIN_ROOT = REPO_ROOT / "hemdov" / "domain"

FORBIDDEN_ROOTS = frozenset(
    {
        "dspy",
        "httpx",
        "openai",
        "anthropic",
        "litellm",
        "fastapi",
        "sqlite3",
        "pathlib",
        "io",
        "os",
        "hemdov.infrastructure",
    }
)

EXEMPT_IMPORTS: frozenset[tuple[str, str]] = frozenset(
    {
        ("hemdov/domain/dspy_modules/prompt_improver.py", "dspy"),
        ("hemdov/domain/dspy_modules/augmenter_sig.py", "dspy"),
        ("hemdov/domain/services/knn_provider.py", "dspy"),
        ("hemdov/domain/services/knn_provider.py", "os"),
        ("hemdov/domain/services/knn_provider.py", "pathlib"),
        (
            "hemdov/domain/services/knn_provider.py",
            "hemdov.infrastructure.repositories.catalog_repository",
        ),
        ("hemdov/domain/metrics/evaluators.py", "hemdov.infrastructure.pricing"),
    }
)


def _is_forbidden(module: str) -> bool:
    root = module.split(".", 1)[0]
    if root in FORBIDDEN_ROOTS:
        return True
    return module == "hemdov.infrastructure" or module.startswith(
        "hemdov.infrastructure."
    )


def _current_package(relative_path: str) -> tuple[str, ...]:
    """Return the package tuple containing ``relative_path``.

    For both ``hemdov/domain/services/sample.py`` and
    ``hemdov/domain/services/__init__.py`` the containing package is
    ``("hemdov", "domain", "services")``.
    """
    return Path(relative_path).parent.parts


def _imported_modules(
    node: ast.AST, current_package: tuple[str, ...] = ()
) -> list[str]:
    if isinstance(node, ast.Import):
        return [alias.name for alias in node.names]
    if not isinstance(node, ast.ImportFrom):
        return []

    if node.level == 0:
        base = node.module or ""
    else:
        climb = node.level - 1
        if climb <= len(current_package):
            package = current_package[: len(current_package) - climb]
        else:
            package = ()
        base = (
            ".".join((*package, node.module)) if node.module else ".".join(package)
        )

    # If the base module itself is already forbidden, check it directly so
    # imported symbols (e.g. ``resolve_rates``) match exact module exemptions
    # while explicit submodules (e.g. ``dspy.predict`` or ``pricing.extra``)
    # are checked at their exact dotted path.
    if base and _is_forbidden(base):
        return [base]

    return [
        f"{base}.{alias.name}" if base else alias.name
        for alias in node.names
        if alias.name != "*"
    ]


def _find_violations(source: str, relative_path: str) -> list[str]:
    tree = ast.parse(source, filename=relative_path)
    current_package = _current_package(relative_path)
    violations: list[str] = []

    for node in ast.walk(tree):
        for module in _imported_modules(node, current_package):
            if not _is_forbidden(module):
                continue
            if (relative_path, module) in EXEMPT_IMPORTS:
                continue
            violations.append(f"{relative_path}:{node.lineno} -> {module}")

    return violations


def test_domain_imports_are_pure():
    violations: list[str] = []

    for path in sorted(DOMAIN_ROOT.rglob("*.py")):
        relative_path = path.relative_to(REPO_ROOT).as_posix()
        violations.extend(
            _find_violations(path.read_text(encoding="utf-8"), relative_path)
        )

    assert not violations, "Forbidden imports in hemdov/domain/:\n" + "\n".join(violations)


def test_flags_package_level_infrastructure_import():
    violations = _find_violations(
        "from hemdov import infrastructure\n",
        "hemdov/domain/services/sample.py",
    )
    assert violations == ["hemdov/domain/services/sample.py:1 -> hemdov.infrastructure"]


def test_flags_relative_infrastructure_import_three_dots():
    violations = _find_violations(
        "from ...infrastructure import pricing\n",
        "hemdov/domain/services/sample.py",
    )
    assert violations == ["hemdov/domain/services/sample.py:1 -> hemdov.infrastructure"]


def test_flags_relative_infrastructure_import_four_dots():
    violations = _find_violations(
        "from ....infrastructure.adapters import deepseek_adapter\n",
        "hemdov/domain/services/sub/sample.py",
    )
    assert violations == [
        "hemdov/domain/services/sub/sample.py:1 -> hemdov.infrastructure.adapters"
    ]


def test_flags_relative_bare_infrastructure_import():
    violations = _find_violations(
        "from ... import infrastructure\n",
        "hemdov/domain/services/sample.py",
    )
    assert violations == ["hemdov/domain/services/sample.py:1 -> hemdov.infrastructure"]


def test_does_not_falsely_flag_domain_local_infrastructure_module():
    violations = _find_violations(
        "from .infrastructure import helper\n",
        "hemdov/domain/services/sample.py",
    )
    assert violations == []


def test_rejects_unintended_exempt_descendants():
    assert _find_violations(
        "import dspy.predict\n",
        "hemdov/domain/dspy_modules/prompt_improver.py",
    ) == ["hemdov/domain/dspy_modules/prompt_improver.py:1 -> dspy.predict"]
    assert _find_violations(
        "from dspy.predict import Predict\n",
        "hemdov/domain/dspy_modules/prompt_improver.py",
    ) == ["hemdov/domain/dspy_modules/prompt_improver.py:1 -> dspy.predict"]
    assert _find_violations(
        "from hemdov.infrastructure.pricing.extra import x\n",
        "hemdov/domain/metrics/evaluators.py",
    ) == [
        "hemdov/domain/metrics/evaluators.py:1 -> hemdov.infrastructure.pricing.extra"
    ]


def test_allows_exact_exempt_import_and_flags_non_exempt_in_same_file():
    assert (
        _find_violations(
            "from hemdov.infrastructure.pricing import resolve_rates\n",
            "hemdov/domain/metrics/evaluators.py",
        )
        == []
    )
    assert _find_violations(
        "from hemdov.infrastructure.adapters import deepseek_adapter\n",
        "hemdov/domain/metrics/evaluators.py",
    ) == [
        "hemdov/domain/metrics/evaluators.py:1 -> hemdov.infrastructure.adapters"
    ]
