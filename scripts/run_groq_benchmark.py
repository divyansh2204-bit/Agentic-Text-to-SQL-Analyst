"""Run the 30-question benchmark with Groq on the Neon copy, live-demo settings, paced and resumable.

    python scripts/run_groq_benchmark.py            # start or resume
    python scripts/run_groq_benchmark.py --status   # show progress only

* Provider groq, model GROQ_MODEL (default openai/gpt-oss-120b), CLOUD_DEMO settings (max 2
  SQL attempts), READONLY_DATABASE_URL (Neon, read-only role) from .env.
* Paced under 7,000 tokens/min, 180,000 tokens/day and 90 requests/day (shared Budget, synced
  with Groq's rate-limit headers). Stops before a question that could exceed the daily
  budget; rerun the next UTC day to resume.
* Progress is saved after every question in evaluation/results/.groq_progress.json (git-ignored).
  A question interrupted by a rate limit or model error is not recorded; it is retried once
  after a pause, then the run stops for a later resume.
* Writes a NEW results file <stamp>_groq_<model>_2attempts.json and groq_<model>_2attempts.md.
  The recorded Ollama runs are never touched. Uses the unchanged evaluation runner.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from text2sql.cloud.budget import Budget, PacedLLM  # noqa: E402
from text2sql.config import EVAL_DIR, get_settings  # noqa: E402
from text2sql.evaluation.runner import ItemResult, compute_metrics, evaluate_item, load_benchmark  # noqa: E402
from text2sql.evaluation.runner import render_markdown  # noqa: E402

PROGRESS = EVAL_DIR / "results" / ".groq_progress.json"


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def load_progress() -> dict:
    return json.loads(PROGRESS.read_text()) if PROGRESS.exists() else {}


def save_progress(p: dict) -> None:
    tmp = PROGRESS.with_suffix(".tmp")
    tmp.write_text(json.dumps(p, indent=2, default=str))
    tmp.replace(PROGRESS)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--status", action="store_true")
    args = ap.parse_args()

    url = os.getenv("READONLY_DATABASE_URL", "")
    if not url or not os.getenv("GROQ_API_KEY"):
        sys.exit("READONLY_DATABASE_URL and GROQ_API_KEY must be set in .env")
    settings = get_settings(cloud_demo=True, llm_provider="groq", readonly_database_url=url,
                            chroma_dir=Path(tempfile.gettempdir()) / "text2sql_chroma_groq_bench")
    bench = load_benchmark(EVAL_DIR / "benchmark.json")
    progress = load_progress() or {"started_at": utc_now().isoformat(timespec="seconds"), "items": {},
                                   "days": {}}
    done = progress["items"]
    if args.status:
        print(f"{len(done)}/{len(bench)} done; usage by UTC day: {progress['days']}")
        return

    from text2sql.agent.graph import build_agent
    from text2sql.db.engine import readonly_engine
    from text2sql.db.executor import ReadOnlyExecutor
    from text2sql.llm.groq import GroqLLM

    waited = [0.0]

    def tracked_sleep(s: float) -> None:
        waited[0] += s
        time.sleep(s)

    budget = Budget(sleep=tracked_sleep)
    today = utc_now().date().isoformat()
    used = progress["days"].get(today, {"requests": 0, "tokens": 0})
    budget.question_status()                     # initialises today's counters
    budget.day_requests, budget.day_tokens = used["requests"], used["tokens"]

    groq = GroqLLM(settings.groq_model, settings.groq_fallback_model, settings.groq_timeout_s)
    llm = PacedLLM(groq, budget)
    agent = build_agent(settings, llm=llm, explain_with_llm=True)
    executor = ReadOnlyExecutor(readonly_engine(settings), settings)
    print(f"model {groq.name}; max attempts {settings.max_attempts}; {len(done)}/{len(bench)} already done; "
          f"today so far {used}", flush=True)

    for item in bench:
        if item["id"] in done:
            continue
        for try_no in (1, 2):
            status = budget.question_status()
            if status.reason == "day":
                print(f"STOP: daily budget would be exceeded before {item['id']} "
                      f"({budget.snapshot()['day_requests']} requests, {budget.day_tokens} tokens today). "
                      "Resume after 00:00 UTC.", flush=True)
                return
            before = (llm.calls, llm.prompt_tokens, llm.completion_tokens, llm.errors, waited[0])
            if status.wait_s:
                tracked_sleep(status.wait_s + 0.5)
            r: ItemResult = evaluate_item(agent, executor, item, settings.max_result_rows)
            calls, pt, ct, errs, w = (a - b for a, b in zip(
                (llm.calls, llm.prompt_tokens, llm.completion_tokens, llm.errors, waited[0]), before))
            day = progress["days"].setdefault(today, {"requests": 0, "tokens": 0})
            day["requests"] += calls
            day["tokens"] += pt + ct
            if errs:
                print(f"[{item['id']}] model/rate-limit error during the question (not recorded): {llm.last_error}; "
                      f"{'retrying after 65 s' if try_no == 1 else 'stopping'}", flush=True)
                save_progress(progress)
                if try_no == 2:
                    return
                tracked_sleep(65)
                continue
            done[item["id"]] = {**r.to_dict(), "llm_calls": calls, "prompt_tokens": pt, "completion_tokens": ct,
                                "pacing_wait_s": round(w, 1)}
            save_progress(progress)
            print(f"[{len(done):2d}/{len(bench)}] {r.id} {r.status:22s} attempts={r.attempts} "
                  f"{'OK ' if r.correct else 'BAD'} calls={calls} tokens={pt + ct} wait={w:.0f}s "
                  f"{r.latency_ms / 1000:5.1f}s  {r.reason[:70]}", flush=True)
            break

    # all items done: write the result files
    results = [ItemResult(**{k: v for k, v in done[b["id"]].items() if k in ItemResult.__dataclass_fields__})
               for b in bench]
    metrics = compute_metrics(results)
    per = [done[b["id"]] for b in bench]
    usage = {"llm_calls": sum(x["llm_calls"] for x in per), "prompt_tokens": sum(x["prompt_tokens"] for x in per),
             "completion_tokens": sum(x["completion_tokens"] for x in per),
             "pacing_wait_s": round(sum(x["pacing_wait_s"] for x in per), 1), "by_utc_day": progress["days"]}
    usage["total_tokens"] = usage["prompt_tokens"] + usage["completion_tokens"]
    started = datetime.fromisoformat(progress["started_at"])
    model_slug = settings.groq_model.split("/")[-1]
    meta = {"llm": groq.name, "provider": "groq", "model": settings.groq_model, "started_at": progress["started_at"],
            "finished_at": utc_now().isoformat(timespec="seconds"),
            "duration_s": (utc_now() - started).total_seconds(), "database": "Neon copy of agmarknet (read-only role)",
            "max_attempts": settings.max_attempts, "embeddings": settings.embedding_backend, "cloud_demo": True,
            "temperature": 0, "seed": 7, "reasoning_effort": "low",
            "note": ("Live-demo settings: Groq free plan, 2 SQL attempts, Neon. Latency includes network and "
                     "pacing waits for the free-plan rate limits (see usage.pacing_wait_s). Reference answers "
                     "are AI-assisted, executed but not independently verified."),
            "usage": usage}
    stamp = started.strftime("%Y%m%d_%H%M%S")
    out = EVAL_DIR / "results" / f"{stamp}_groq_{model_slug}_2attempts.json"
    out.write_text(json.dumps({"meta": meta, "metrics": metrics, "results": per}, indent=2, default=str))
    md = render_markdown(meta, metrics, results)
    md += (f"\n## Usage\n\n| | Value |\n|---|---|\n| LLM calls | {usage['llm_calls']} |\n"
           f"| Prompt tokens | {usage['prompt_tokens']:,} |\n| Completion tokens | {usage['completion_tokens']:,} |\n"
           f"| Total tokens | {usage['total_tokens']:,} |\n| Pacing wait (s) | {usage['pacing_wait_s']} |\n")
    (EVAL_DIR / "results" / f"groq_{model_slug}_2attempts.md").write_text(md)
    print(json.dumps({"file": out.name, **{k: metrics[k] for k in ("semantic_accuracy", "overall_behavior_accuracy")},
                      "by_category": metrics["by_category"], "usage": usage}, indent=2), flush=True)


if __name__ == "__main__":
    main()
