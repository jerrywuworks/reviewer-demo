"""Reproducible, JSONL-friendly evaluation primitives for the reviewer.

The runners deliberately accept a callable instead of owning an API client.  This
makes benchmark runs replayable from prediction files and keeps credentials out
of the evaluation code.
"""
from __future__ import annotations

import json
import math
import random
import statistics
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence


@dataclass(frozen=True)
class Example:
    id: str
    benchmark: str
    split: str
    label: bool
    confidence: float = 0.5
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Prediction:
    id: str
    prediction: bool
    confidence: float
    cost_usd: float = 0.0
    latency_s: float = 0.0
    model: str = "unknown"
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self):
        if not 0 <= self.confidence <= 1:
            raise ValueError("confidence must be in [0, 1]")


@dataclass(frozen=True)
class Metrics:
    n: int
    precision: float
    recall: float
    accuracy: float
    brier: float
    ece: float
    cost_usd: float = 0.0
    latency_s: float = 0.0


@dataclass(frozen=True)
class EvaluationResult:
    benchmark: str
    split: str
    mode: str
    metrics: Metrics
    confidence_intervals: dict[str, tuple[float, float]] = field(default_factory=dict)
    predictions: list[dict[str, Any]] = field(default_factory=list)
    config: dict[str, Any] = field(default_factory=dict)


def _metrics(labels: Sequence[bool], predictions: Sequence[Prediction]) -> Metrics:
    if len(labels) != len(predictions):
        raise ValueError("labels and predictions have different lengths")
    n = len(labels)
    tp = sum(y and p.prediction for y, p in zip(labels, predictions))
    fp = sum(not y and p.prediction for y, p in zip(labels, predictions))
    fn = sum(y and not p.prediction for y, p in zip(labels, predictions))
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    accuracy = sum(y == p.prediction for y, p in zip(labels, predictions)) / n if n else 0.0
    brier = sum((p.confidence - y) ** 2 for y, p in zip(labels, predictions)) / n if n else 0.0
    bins = [[] for _ in range(10)]
    for y, p in zip(labels, predictions):
        bins[min(9, int(p.confidence * 10))].append((y, p.confidence))
    ece = sum(len(b) / n * abs(statistics.mean(y for y, _ in b) - statistics.mean(c for _, c in b))
              for b in bins if b) if n else 0.0
    return Metrics(n, precision, recall, accuracy, brier, ece,
                   sum(p.cost_usd for p in predictions), sum(p.latency_s for p in predictions))


def bootstrap_ci(labels: Sequence[bool], predictions: Sequence[Prediction], metric: str,
                 *, samples: int = 2000, seed: int = 0, level: float = .95) -> tuple[float, float]:
    """Non-parametric bootstrap CI. A fixed seed makes reports reproducible."""
    if not labels:
        return (0.0, 0.0)
    rng = random.Random(seed)
    values = []
    for _ in range(samples):
        ix = [rng.randrange(len(labels)) for _ in labels]
        values.append(getattr(_metrics([labels[i] for i in ix], [predictions[i] for i in ix]), metric))
    values.sort()
    alpha = (1 - level) / 2
    return (values[int(alpha * (len(values) - 1))], values[int((1 - alpha) * (len(values) - 1))])


def evaluate(examples: Sequence[Example], predictions: Sequence[Prediction], *,
             benchmark: str, split: str, mode: str, config: dict[str, Any] | None = None) -> EvaluationResult:
    by_id = {p.id: p for p in predictions}
    ordered = [by_id[e.id] for e in examples if e.id in by_id]
    labels = [e.label for e in examples if e.id in by_id]
    m = _metrics(labels, ordered)
    ci = {name: bootstrap_ci(labels, ordered, name) for name in ("precision", "recall", "brier", "ece")}
    return EvaluationResult(benchmark, split, mode, m, ci, [asdict(p) for p in ordered], config or {})


def read_jsonl(path: str | Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in Path(path).read_text().splitlines() if line.strip()]


def write_result(result: EvaluationResult, path: str | Path) -> None:
    Path(path).write_text(json.dumps(asdict(result), indent=2, sort_keys=True) + "\n")


def run_dataset(path: str | Path, predictor: Callable[[dict[str, Any]], Prediction], *,
                benchmark: str, split: str, mode: str, output: str | Path | None = None) -> EvaluationResult:
    """Run a dataset adapter. Input rows need id and label; extra fields go to metadata."""
    rows = read_jsonl(path)
    examples = [Example(str(r["id"]), benchmark, split, bool(r["label"]), metadata=r) for r in rows]
    predictions = [predictor(r) for r in rows]
    result = evaluate(examples, predictions, benchmark=benchmark, split=split, mode=mode)
    if output:
        write_result(result, output)
    return result


def compare(results: Iterable[EvaluationResult]) -> dict[str, dict[str, Any]]:
    """Return a stable model/mode comparison table suitable for README reports."""
    return {f"{r.benchmark}:{r.split}:{r.mode}": asdict(r.metrics) for r in results}
