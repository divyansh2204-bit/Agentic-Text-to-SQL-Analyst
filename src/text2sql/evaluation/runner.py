"""Benchmark runner and metrics.

Metrics (answerable = simple + intermediate + complex items):
* execution_success_rate   - answerable items whose final SQL executed (answered / no_data)
* semantic_accuracy        - answerable items whose result is equivalent to the reference
* first_attempt_success    - correct with attempts == 1
* retry_assisted_success   - correct with attempts > 1
* final_failure_rate       - answerable items ending in status 'failed'
* false_abstention_rate    - answerable items wrongly routed to clarification/unsupported
* clarification_accuracy   - ambiguous items answered with a clarification request
* abstention_accuracy      - unsupported items answered with an abstention
* overall_behavior_accuracy - all 30 items behaving as expected (correct answer / clarify / abstain)

An executable but non-equivalent query counts as an execution success and a
semantic FAILURE.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pandas as pd

from text2sql.db.executor import ReadOnlyExecutor
from text2sql.evaluation.compare import results_equivalent
from text2sql.security.validator import validate_sql

ANSWERABLE = ("simple", "intermediate", "complex")
STATUS_FOR = {"clarify": "clarification_needed", "abstain": "unsupported"}


def load_benchmark(path: Path) -> list[dict]:
    return json.loads(path.read_text())


@dataclass
class ItemResult:
    id: str
    category: str
    question: str
    expected_behavior: str
    status: str
    attempts: int
    correct: bool
    executed: bool
    reason: str
    sql: str | None
    latency_ms: float
    errors: list[dict]
    pred_rows: int | None
    ref_rows: int | None

    def to_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


def reference_result(executor: ReadOnlyExecutor, sql: str, max_rows: int) -> pd.DataFrame:
    v = validate_sql(sql, max_rows)
    if not v.is_valid:
        raise ValueError(f"Reference SQL failed validation: {v.errors}")
    r = executor.execute(v.safe_sql)
    if not r.ok:
        raise RuntimeError(f"Reference SQL failed: {r.error}")
    return r.dataframe


def evaluate_item(agent, executor: ReadOnlyExecutor, item: dict, max_rows: int) -> ItemResult:
    t0 = time.perf_counter()
    state = agent.run(item["question"])
    latency = (time.perf_counter() - t0) * 1000
    final = state["final"]
    status = final["status"]
    attempts = final.get("attempts", 0)
    executed = status in ("answered", "no_data")
    ref_rows = None
    pred_df = state.get("result") if executed else None

    if item["expected_behavior"] == "answer":
        ref = reference_result(executor, item["reference_sql"], max_rows)
        ref_rows = len(ref)
        if executed:
            cmp = item.get("compare", {})
            correct, reason = results_equivalent(
                pred_df, ref, order_matters=cmp.get("order_matters", False),
                abs_tol=cmp.get("abs_tol", 0.01), rel_tol=cmp.get("rel_tol", 1e-4))
        else:
            correct, reason = False, f"no executed result (status {status})"
    else:
        wanted = STATUS_FOR[item["expected_behavior"]]
        correct = status == wanted
        reason = f"expected {wanted}, got {status}"

    return ItemResult(
        id=item["id"], category=item["category"], question=item["question"],
        expected_behavior=item["expected_behavior"], status=status, attempts=attempts, correct=correct,
        executed=executed, reason=reason, sql=final.get("sql"), latency_ms=round(latency, 1),
        errors=[{k: h.get(k) for k in ("attempt", "stage", "category", "message")}
                for h in state.get("error_history", [])],
        pred_rows=None if pred_df is None else len(pred_df), ref_rows=ref_rows)


def compute_metrics(results: list[ItemResult]) -> dict[str, Any]:
    def rate(n: int, d: int) -> float | None:
        return round(n / d, 4) if d else None

    ans = [r for r in results if r.category in ANSWERABLE]
    amb = [r for r in results if r.category == "ambiguous"]
    uns = [r for r in results if r.category == "unsupported"]
    m: dict[str, Any] = {
        "n_items": len(results), "n_answerable": len(ans), "n_ambiguous": len(amb), "n_unsupported": len(uns),
        "execution_success_rate": rate(sum(r.executed for r in ans), len(ans)),
        "semantic_accuracy": rate(sum(r.correct for r in ans), len(ans)),
        "first_attempt_success": rate(sum(r.correct and r.attempts == 1 for r in ans), len(ans)),
        "retry_assisted_success": rate(sum(r.correct and r.attempts > 1 for r in ans), len(ans)),
        "final_failure_rate": rate(sum(r.status == "failed" for r in ans), len(ans)),
        "false_abstention_rate": rate(sum(r.status in ("clarification_needed", "unsupported") for r in ans), len(ans)),
        "executable_but_wrong": sum(r.executed and not r.correct for r in ans),
        "clarification_accuracy": rate(sum(r.correct for r in amb), len(amb)),
        "abstention_accuracy": rate(sum(r.correct for r in uns), len(uns)),
        "overall_behavior_accuracy": rate(sum(r.correct for r in results), len(results)),
        "mean_attempts_answerable": round(sum(r.attempts for r in ans) / len(ans), 3) if ans else None,
        "mean_latency_ms": round(sum(r.latency_ms for r in results) / len(results), 1) if results else None,
        "by_category": {},
    }
    for cat in ("simple", "intermediate", "complex", "ambiguous", "unsupported"):
        items = [r for r in results if r.category == cat]
        if items:
            m["by_category"][cat] = {"n": len(items), "correct": sum(r.correct for r in items),
                                     "accuracy": rate(sum(r.correct for r in items), len(items))}
    return m


def render_markdown(meta: dict, metrics: dict, results: list[ItemResult]) -> str:
    def pct(v):
        return "n/a" if v is None else f"{v * 100:.1f}%"

    lines = [f"# Benchmark results - {meta['llm']}", "",
             f"- Run at: {meta['started_at']} (duration {meta['duration_s']:.0f} s)",
             f"- Benchmark: `evaluation/benchmark.json` ({metrics['n_items']} items; reference answers "
             "NEEDS HUMAN VERIFICATION)",
             f"- Database: `{meta['database']}`; max attempts {meta['max_attempts']}; embeddings `{meta['embeddings']}`",
             ""]
    if meta.get("note"):
        lines += [f"> {meta['note']}", ""]
    lines += ["## Metrics", "", "| Metric | Value |", "|---|---|"]
    for key in ("execution_success_rate", "semantic_accuracy", "first_attempt_success", "retry_assisted_success",
                "final_failure_rate", "false_abstention_rate", "clarification_accuracy", "abstention_accuracy",
                "overall_behavior_accuracy"):
        lines.append(f"| {key} | {pct(metrics[key])} |")
    lines += [f"| executable_but_wrong (count) | {metrics['executable_but_wrong']} |",
              f"| mean_attempts_answerable | {metrics['mean_attempts_answerable']} |",
              f"| mean_latency_ms | {metrics['mean_latency_ms']} |", "",
              "## By category", "", "| Category | Correct / N | Accuracy |", "|---|---|---|"]
    for cat, v in metrics["by_category"].items():
        lines.append(f"| {cat} | {v['correct']} / {v['n']} | {pct(v['accuracy'])} |")
    lines += ["", "## Per item", "", "| ID | Status | Attempts | Correct | Reason |", "|---|---|---|---|---|"]
    for r in results:
        reason = r.reason.replace("|", "\\|")
        if len(reason) > 140:
            reason = reason[:137] + "..."
        lines.append(f"| {r.id} | {r.status} | {r.attempts} | {'yes' if r.correct else 'NO'} | {reason} |")
    return "\n".join(lines) + "\n"
