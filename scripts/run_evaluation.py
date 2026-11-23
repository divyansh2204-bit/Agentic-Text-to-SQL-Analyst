"""Run the 30-question benchmark.

    python scripts/run_evaluation.py                  # LLM from .env (default: Ollama)
    python scripts/run_evaluation.py --provider mock  # pipeline smoke test (NOT a model metric)
    python scripts/run_evaluation.py --ids S01 C02

Writes evaluation/results/<timestamp>_<llm>.json and evaluation/results/latest_<provider>.md
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from text2sql.agent.graph import build_agent  # noqa: E402
from text2sql.config import EVAL_DIR, get_settings  # noqa: E402
from text2sql.db.engine import readonly_engine  # noqa: E402
from text2sql.db.executor import ReadOnlyExecutor  # noqa: E402
from text2sql.evaluation.runner import (compute_metrics, evaluate_item, load_benchmark,  # noqa: E402
                                        render_markdown)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--provider", choices=["ollama", "mock"], default=None)
    ap.add_argument("--ids", nargs="*", default=None)
    ap.add_argument("--no-explain", action="store_true", help="skip the LLM explanation step (faster)")
    args = ap.parse_args()

    overrides = {"llm_provider": args.provider} if args.provider else {}
    settings = get_settings(**overrides)
    bench = load_benchmark(EVAL_DIR / "benchmark.json")
    if args.ids:
        bench = [b for b in bench if b["id"] in set(args.ids)]

    llm = None
    note = ""
    if settings.llm_provider == "mock":
        from text2sql.llm.mock import MockLLM
        # The mock is handed the reference SQL: this exercises the pipeline end to end
        # but says NOTHING about model quality.
        llm = MockLLM(sql_overrides={b["question"]: b["reference_sql"] for b in bench if b["reference_sql"]})
        note = ("PIPELINE SMOKE TEST with the deterministic MockLLM, which is given the reference SQL. "
                "These numbers verify plumbing (retrieval, validation, execution, comparison), not model accuracy.")
    agent = build_agent(settings, llm=llm, explain_with_llm=not args.no_explain)
    executor = ReadOnlyExecutor(readonly_engine(settings), settings)

    started = datetime.now()
    t0 = time.perf_counter()
    results = []
    for i, item in enumerate(bench, 1):
        r = evaluate_item(agent, executor, item, settings.max_result_rows)
        results.append(r)
        print(f"[{i:2d}/{len(bench)}] {r.id} {r.status:22s} attempts={r.attempts} "
              f"{'OK ' if r.correct else 'BAD'} {r.latency_ms / 1000:5.1f}s  {r.reason[:90]}", flush=True)
    duration = time.perf_counter() - t0
    metrics = compute_metrics(results)
    llm_name = agent.deps.llm.name
    meta = {"llm": llm_name, "started_at": started.isoformat(timespec="seconds"), "duration_s": duration,
            "database": settings.db_name, "max_attempts": settings.max_attempts,
            "embeddings": settings.embedding_backend, "note": note, "subset": args.ids}

    out_dir = EVAL_DIR / "results"
    out_dir.mkdir(parents=True, exist_ok=True)
    safe = llm_name.replace(":", "_").replace("/", "_")
    stamp = started.strftime("%Y%m%d_%H%M%S")
    (out_dir / f"{stamp}_{safe}.json").write_text(json.dumps(
        {"meta": meta, "metrics": metrics, "results": [r.to_dict() for r in results]}, indent=2, default=str))
    if not args.ids:
        (out_dir / f"latest_{settings.llm_provider}.md").write_text(render_markdown(meta, metrics, results))
    print(json.dumps(metrics, indent=2))


if __name__ == "__main__":
    main()
