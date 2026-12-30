"""
Main FastAPI application for DSPy Prompt Improver backend.

This server exposes the PromptImprover module via REST API for integration
with the Raycast TypeScript frontend.
"""

import logging
import os
import sys
from contextlib import asynccontextmanager
from enum import Enum
from pathlib import Path

_REPO_ROOT = str(Path(__file__).resolve().parent.parent)
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

# Settings explicitly reads its .env; dependencies must not implicitly load it
# into the process or fetch an external model cost map during import.
os.environ["LITELLM_MODE"] = "PRODUCTION"
os.environ["PYTHON_DOTENV_DISABLED"] = "1"
os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"

import dspy
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware

from api.capabilities_api import router as capabilities_router
from api.exception_utils import create_exception_handlers
from api.metrics_api import router as metrics_router
from api.middleware import RequestIDMiddleware
from api.prompt_history_api import router as history_router
from api.prompt_improver_api import (
    _metrics_calculator,
    resolve_direct_prompt_repository,
    router as prompt_improver_router,
)
from api.rate_limiter import limiter
from hemdov.application import INSTRUCTION_VERSION, ImprovePromptUseCase
from hemdov.infrastructure.adapters.deepseek_adapter import (
    DeepSeekNoFallbackChatAdapter,
    DeepSeekRouteConfigError,
    create_deepseek_adapter,
)
from hemdov.infrastructure.adapters.litellm_dspy_adapter_prompt import (
    create_anthropic_adapter,
    create_gemini_adapter,
    create_ollama_adapter,
    create_openai_adapter,
)
from hemdov.infrastructure.config import settings
from hemdov.infrastructure.llm import (
    KeyedCircuitBreaker,
    ProviderRegistry,
    load_profiles,
)
from hemdov.infrastructure.llm.prompt_bundle_loader import load_prompt_bundle
from hemdov.infrastructure.persistence.metrics_repository import SQLiteMetricsRepository
from hemdov.interfaces import container

# Global LM instance for DSPy
lm = None

# Temperature defaults per provider (for consistency)
DEFAULT_TEMPERATURE = {
    "ollama": 0.1,    # Local models need some variability
    "gemini": 0.0,    # Gemini is deterministic at 0.0
    "deepseek": 0.0,  # CRITICAL: 0.0 for maximum consistency
    "openai": 0.0,    # OpenAI is deterministic at 0.0
    "anthropic": 0.0, # Anthropic is deterministic at 0.0
}

logger = logging.getLogger(__name__)


def _is_locally_valid_key(key: str | None, *, prefix: str | None = None) -> bool:
    """Local-only credential shape check; never performs remote auth calls."""
    if not isinstance(key, str) or not key:
        return False
    if any(character.isspace() for character in key):
        return False
    if prefix is not None and not key.startswith(prefix):
        return False
    return True


def _warn_provider_unavailable(provider: str) -> None:
    logger.warning(
        "Provider %r credentials are missing or locally malformed; "
        "legacy model disabled while local NLaC remains available.",
        provider,
    )


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Manage application lifecycle for the selected execution engine."""
    global lm

    registry = None
    engine = settings.EXECUTION_ENGINE

    if engine == "direct":
        lm = None
        loaded_profiles = load_profiles(settings)
        loaded_bundle = load_prompt_bundle(
            settings, expected_instruction_version=INSTRUCTION_VERSION
        )
        registry = ProviderRegistry(
            loaded_profiles,
            transport_factory=getattr(app.state, "direct_transport_factory", None),
        )
        inference_breaker = KeyedCircuitBreaker(
            max_failures=settings.INFERENCE_BREAKER_MAX_FAILURES,
            cooldown_seconds=settings.INFERENCE_BREAKER_COOLDOWN_SECONDS,
        )
        persistence_breaker = KeyedCircuitBreaker(
            max_failures=5,
            cooldown_seconds=300.0,
        )
        use_case = ImprovePromptUseCase(
            registry=registry,
            inference_breaker=inference_breaker,
            persistence_breaker=persistence_breaker,
            prompt_repository_getter=lambda: resolve_direct_prompt_repository(settings),
            metrics_calculator=_metrics_calculator,
            total_timeout_seconds=119.0,
            inference_timeout_seconds=115.0,
            persistence_timeout_seconds=settings.PERSISTENCE_TIMEOUT_SECONDS,
            sqlite_enabled=settings.SQLITE_ENABLED,
            prompt_bundle=(loaded_bundle.bundle if loaded_bundle else None),
            max_bundle_demos=settings.PROMPT_BUNDLE_MAX_DEMOS,
        )
        app.state.execution_engine = "direct"
        app.state.provider_registry = registry
        app.state.inference_circuit_breaker = inference_breaker
        app.state.persistence_circuit_breaker = persistence_breaker
        app.state.improve_prompt_use_case = use_case
        app.state.prompt_bundle = loaded_bundle.bundle if loaded_bundle else None
        app.state.legacy_available = registry.is_default_available()
        if loaded_bundle is not None:
            logger.info(
                "PromptBundle loaded: bundle_id=%s demos=%d content_sha256=%s "
                "file_sha256=%s",
                loaded_bundle.bundle.bundle_id,
                len(loaded_bundle.bundle.demos),
                loaded_bundle.bundle.content_sha256,
                loaded_bundle.file_sha256,
            )
    else:
        # Unconditionally disable DSPy caches before configuring settings so
        # any cache lookup returns early without touching orjson serialization.
        dspy.configure_cache(enable_disk_cache=False, enable_memory_cache=False)
        app.state.prompt_bundle = None

        # Initialize DSPy with appropriate LM
        provider = settings.LLM_PROVIDER.lower()
        temp = DEFAULT_TEMPERATURE.get(provider, 0.0)

        if provider == "ollama":
            lm = create_ollama_adapter(
                model=settings.LLM_MODEL,
                base_url=settings.LLM_BASE_URL,
                temperature=temp,  # Uses 0.1 from DEFAULT_TEMPERATURE
            )
        elif provider == "gemini":
            api_key = settings.resolve_api_key("GEMINI_API_KEY", "LLM_API_KEY")
            if not _is_locally_valid_key(api_key):
                lm = None
                _warn_provider_unavailable(provider)
            else:
                lm = create_gemini_adapter(
                    model=settings.LLM_MODEL,
                    api_key=api_key,
                    temperature=temp,  # Uses 0.0 from DEFAULT_TEMPERATURE
                )
        elif provider == "deepseek":
            api_key = settings.resolve_api_key("DEEPSEEK_API_KEY")
            if api_key is not None and not _is_locally_valid_key(api_key, prefix="sk-"):
                lm = None
                _warn_provider_unavailable(provider)
            else:
                try:
                    lm = create_deepseek_adapter(
                        model=settings.LLM_MODEL,
                        api_key=api_key,
                        api_base=settings.DEEPSEEK_API_BASE,
                        temperature=temp,
                        use_v3_signature=True,
                        strict_api_route=True,
                    )
                except DeepSeekRouteConfigError:
                    lm = None
                    _warn_provider_unavailable(provider)
        elif provider == "openai":
            api_key = settings.resolve_api_key("OPENAI_API_KEY", "LLM_API_KEY")
            if not _is_locally_valid_key(api_key):
                lm = None
                _warn_provider_unavailable(provider)
            else:
                lm = create_openai_adapter(
                    model=settings.LLM_MODEL,
                    api_key=api_key,
                    temperature=temp,  # Uses 0.0 from DEFAULT_TEMPERATURE
                )
        elif provider == "anthropic":
            api_key = settings.resolve_api_key(
                "ANTHROPIC_API_KEY",
                "HEMDOV_ANTHROPIC_API_KEY",
                "LLM_API_KEY",
            )
            if not _is_locally_valid_key(api_key):
                lm = None
                _warn_provider_unavailable(provider)
            else:
                lm = create_anthropic_adapter(
                    model=settings.LLM_MODEL,
                    api_key=api_key,
                    base_url=settings.LLM_BASE_URL,
                    temperature=temp,  # Uses 0.0 from DEFAULT_TEMPERATURE
                )
        else:
            raise ValueError(f"Unsupported LLM provider: {settings.LLM_PROVIDER}")

        # Configure Legacy separately from the local structural NLaC path.
        if provider == "deepseek":
            dspy.settings.configure(lm=lm, adapter=DeepSeekNoFallbackChatAdapter())
        else:
            dspy.settings.configure(lm=lm)
        app.state.legacy_available = lm is not None
        app.state.execution_engine = "dspy"
        app.state.provider_registry = None
        app.state.inference_circuit_breaker = None
        app.state.persistence_circuit_breaker = None
        app.state.improve_prompt_use_case = None

    app.state.nlac_available = True
    app.state.provider_auth_status = "not_verified"

    # Register metrics repository for metrics endpoints (shared by both engines)
    try:
        metrics_db_path = "data/metrics.db"  # Separate from prompt_history.db
        metrics_repo = SQLiteMetricsRepository(metrics_db_path)
        await metrics_repo.initialize()  # Must call async initialize before use
        container.register(SQLiteMetricsRepository, metrics_repo)
        logger.info("SQLiteMetricsRepository registered in container")
    except (ConnectionError, OSError, RuntimeError) as e:
        logger.warning(f"Failed to initialize metrics repository: {type(e).__name__}: {e}")

    logger.info(
        "Execution engine=%s; legacy configured=%s; local NLaC available; "
        "provider auth not tested",
        engine,
        getattr(app.state, "legacy_available", False),
    )

    try:
        yield
    finally:
        logger.info("Shutting down backend...")
        try:
            if registry is not None:
                await registry.aclose()
        finally:
            await container.shutdown()


# Create FastAPI app
app = FastAPI(
    title="DSPy Prompt Improver API",
    description="Backend service for improving raw ideas into structured SOTA prompts using DSPy",
    version="1.0.0",
    lifespan=lifespan,
)
app.state.legacy_available = False
app.state.nlac_available = True
app.state.provider_auth_status = "not_verified"
app.state.execution_engine = settings.EXECUTION_ENGINE
app.state.provider_registry = None
app.state.inference_circuit_breaker = None
app.state.persistence_circuit_breaker = None
app.state.improve_prompt_use_case = None
app.state.direct_transport_factory = None
app.state.prompt_bundle = None

# Rate limiting setup
app.state.limiter = limiter


async def rate_limit_exceeded_handler(request: Request, exc: RateLimitExceeded) -> JSONResponse:
    return JSONResponse(
        status_code=429,
        content={
            "detail": "Rate limit exceeded. Please try again later.",
            "error_code": "rate_limit_exceeded",
        },
    )


app.add_exception_handler(RateLimitExceeded, rate_limit_exceeded_handler)
app.add_middleware(SlowAPIMiddleware)

# Restrict accepted Host headers (IPv4 loopback + localhost + TestClient)
app.add_middleware(
    TrustedHostMiddleware,
    allowed_hosts=["127.0.0.1", "localhost", "testserver"],
)

# Add CORS middleware (credentials are never allowed)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.parsed_cors_origins(),
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Add request ID middleware for tracing
app.add_middleware(RequestIDMiddleware)


class CSPMiddleware(BaseHTTPMiddleware):
    """Add Content-Security-Policy headers for static files."""

    async def dispatch(self, request, call_next):
        response = await call_next(request)
        if request.url.path.startswith("/static/"):
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; "
                "script-src 'self' 'unsafe-inline' https://cdn.tailwindcss.com; "
                "style-src 'self' 'unsafe-inline' https://cdn.tailwindcss.com;"
            )
        return response


app.add_middleware(CSPMiddleware)

# Include routers
app.include_router(prompt_improver_router)
app.include_router(capabilities_router)
app.include_router(metrics_router)
app.include_router(history_router)

# Mount static files for prompt viewer UI (with existence check)
static_dir = "static"
if os.path.isdir(static_dir):
    app.mount("/static", StaticFiles(directory=static_dir), name="static")
else:
    logger.warning(f"Static directory '{static_dir}' not found, viewer will be unavailable")

# Register global exception handlers
exception_handlers = create_exception_handlers()
for exc_type, handler in exception_handlers.items():
    app.add_exception_handler(exc_type, handler)


# Health check endpoint
class HealthState(str, Enum):
    HEALTHY = "healthy"
    DEGRADED = "degraded"
    UNAVAILABLE = "unavailable"


@app.get("/health")
async def health_check(
    simulate: HealthState = Query(
        default=HealthState.HEALTHY,
        description="Simulate health state for testing"
    )
):
    """
    Health check endpoint with state simulation for testing.

    Security note: In production, consider rate limiting this endpoint
    to prevent DoS attacks. Use nginx rate limiting or similar.
    """
    # Block simulation in production environment
    if simulate != HealthState.HEALTHY and os.getenv("ENVIRONMENT") == "production":
        raise HTTPException(
            status_code=403,
            detail="Simulation not allowed in production environment"
        )

    if simulate == HealthState.UNAVAILABLE:
        raise HTTPException(status_code=503, detail="Service unavailable (simulated)")

    legacy_ready = getattr(app.state, "legacy_available", False) is True
    provider = settings.LLM_PROVIDER
    model = settings.LLM_MODEL
    engine = getattr(app.state, "execution_engine", settings.EXECUTION_ENGINE)
    if engine == "direct":
        registry = getattr(app.state, "provider_registry", None)
        if registry is not None:
            summary = registry.get_default_summary()
            if summary is not None:
                provider = summary.provider
                model = summary.model

    if simulate == HealthState.DEGRADED:
        return {
            "status": "degraded",
            "provider": provider,
            "model": model,
            "dspy_configured": legacy_ready,
            "legacy_available": legacy_ready,
            "nlac_available": True,
            "provider_auth_status": "not_verified",
            "degradation_flags": {"knn_disabled": True}
        }

    return {
        "status": "healthy",
        "provider": provider,
        "model": model,
        "dspy_configured": legacy_ready,
        "legacy_available": legacy_ready,
        "nlac_available": True,
        "provider_auth_status": "not_verified",
    }


@app.get("/")
async def root():
    """Root endpoint with API information."""
    return {
        "message": "DSPy Prompt Improver API",
        "version": "1.0.0",
        "endpoints": {
            "health": "/health",
            "capabilities": "/api/v1/capabilities",
            "improve_prompt": "/api/v1/improve-prompt",
            "evaluate_quality": "/api/v1/evaluate-quality",
            "history": "/api/v1/history/",
            "history_search": "/api/v1/history/search",
            "history_stats": "/api/v1/history/stats",
            "viewer": "/static/viewer.html",
            "docs": "/docs",
        },
    }


if __name__ == "__main__":
    from api.launcher import main

    main(sys.argv[1:])
