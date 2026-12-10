"""Small reproducible orchestration runners for the evaluation plan."""
from __future__ import annotations

import time
from dataclasses import asdict, dataclass
from typing import Any, Callable, Iterable

from .evaluation import Example, EvaluationResult, Prediction, evaluate


@dataclass(frozen=True)
class RunSpec:
    benchmark: str
    split: str
    mode: str
    model: str
    prompt: str = ""


def run_benchmark(examples: Iterable[Example], predictor: Callable[[Example, RunSpec], Prediction],
                  spec: RunSpec) -> EvaluationResult:
    """Run c-CRAB or AACR-Bench without changing the held-out data."""
    items = list(examples)
    predictions = [predictor(item, spec) for item in items]
    return evaluate(items, predictions, benchmark=spec.benchmark, split=spec.split,
                    mode=spec.mode, config=asdict(spec))


def screen_models(examples: Iterable[Example], models: Iterable[str], predictor: Callable,
                  *, benchmark: str = "groq-screen", split: str = "dev") -> list[EvaluationResult]:
    """Evaluate each model on identical examples; callers can rank quality/cost."""
    items = list(examples)
    return [run_benchmark(items, predictor, RunSpec(benchmark, split, "screen", model)) for model in models]


def architecture_pilot(examples: Iterable[Example], predictor: Callable, model: str,
                       *, benchmark: str = "architecture-pilot") -> list[EvaluationResult]:
    """Compare single-agent and subagent modes on the same pilot rows."""
    items = list(examples)
    return [run_benchmark(items, predictor, RunSpec(benchmark, "dev", mode, model))
            for mode in ("single-agent", "subagents")]


def gepa_search(examples: Iterable[Example], prompts: Iterable[str], predictor: Callable,
                *, model: str, objective: str = "recall", benchmark: str = "gepa") -> tuple[str, list[EvaluationResult]]:
    """Search prompt candidates on dev only and return the best by a declared metric.

    This is the reproducible outer loop; reflection/LLM prompt generation is
    intentionally supplied by the caller and never receives held-out examples.
    """
    items = list(examples)
    candidates = list(prompts)
    results = [run_benchmark(items, predictor, RunSpec(benchmark, "dev", "gepa", model, p))
               for p in candidates]
    if not results:
        raise ValueError("at least one prompt is required")
    if not hasattr(results[0].metrics, objective):
        raise ValueError(f"unknown objective: {objective}")
    return max(zip(candidates, results), key=lambda x: getattr(x[1].metrics, objective))[0], results


def timed_prediction(fn: Callable[[], Prediction]) -> Prediction:
    """Attach elapsed time while preserving predictor-supplied cost and metadata."""
    started = time.perf_counter()
    result = fn()
    elapsed = time.perf_counter() - started
    return Prediction(result.id, result.prediction, result.confidence, result.cost_usd,
                      elapsed, result.model, result.metadata)
