"""Streamlit UI for the Agentic Text-to-SQL Analyst.

    streamlit run app.py
"""
from __future__ import annotations

import os
import sys
import traceback
from datetime import datetime
from pathlib import Path

import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

CLOUD = (os.getenv("CLOUD_DEMO") or "0").strip().lower() in ("1", "true", "yes", "on")
if CLOUD:
    # Live demo: ChromaDB needs SQLite >= 3.35 (must be fixed before chromadb is imported).
    from text2sql.cloud.support import ensure_modern_sqlite  # noqa: E402
    SQLITE_INFO = ensure_modern_sqlite()
    os.environ.setdefault("ANONYMIZED_TELEMETRY", "False")

from text2sql.config import EVAL_DIR, LOCAL_MAX_ATTEMPTS, get_settings  # noqa: E402
from text2sql.presentation.charts import ChartSpec, build_figure, format_result  # noqa: E402

st.set_page_config(page_title="Agmarknet Text-to-SQL Analyst", page_icon="🌾", layout="wide")

EXAMPLE_QUESTIONS = [
    "What was the average modal price of onion in Nashik district in October 2026?",
    "Show the monthly average price of tomato in Kolar district during 2026",
    "Which 5 markets had the highest average potato price in 2025?",
    "Compare average onion prices in Pune and Nashik districts by month in 2026",
    "Which commodities were reported most often in Bengaluru?",
    "How did the average price of green chilli change month over month at Pune market in 2026?",
    "Is Lasalgaon a good market?",               # ambiguous
    "How many tonnes of onion arrived in Lasalgaon?",  # unsupported
]

STATUS_BADGE = {
    "answered": ("✅", "Answered"),
    "no_data": ("ℹ️", "No matching data"),
    "clarification_needed": ("❓", "Clarification needed"),
    "unsupported": ("🚫", "Unsupported question"),
    "failed": ("❌", "Failed"),
}


@st.cache_resource(show_spinner="Connecting to PostgreSQL (read-only role), ChromaDB and the LLM...")
def load_agent():
    from text2sql.agent.graph import build_agent
    settings = get_settings()
    if CLOUD:
        from text2sql.cloud.budget import PacedLLM
        from text2sql.llm.base import make_llm
        return build_agent(settings, llm=PacedLLM(make_llm(settings), shared_budget()))
    return build_agent(settings)


# ---------------------------------------------------------------------------
# Live demo (CLOUD_DEMO=1) only
CLOUD_BANNER = ("Live answers from {model} via Groq on a Neon copy of the database. The recorded benchmark "
                "(18/22 answerable, 26/30 overall) is from qwen2.5-coder:7b locally.")
ATTEMPTS_LABEL = "live demo: up to {n} attempts; local version: {local}"


@st.cache_resource
def shared_budget():
    from text2sql.cloud.budget import Budget
    return Budget()


@st.cache_resource
def shared_cache():
    from text2sql.cloud.support import AnswerCache
    return AnswerCache()


def log_start_failure(e: Exception) -> None:
    """Server log only: exception type and the failing frame (file:line in function), never the message,
    which can contain the connection URL."""
    frames = traceback.extract_tb(e.__traceback__)
    where = f" at {Path(frames[-1].filename).name}:{frames[-1].lineno} in {frames[-1].name}" if frames else ""
    print(f"live demo: agent start failed: {type(e).__name__}{where}", file=sys.stderr, flush=True)


def live_unavailable_reason(settings) -> str:
    """Why live answers cannot run (empty string if they can). Never reveals secret values."""
    missing = []
    if settings.llm_provider == "groq":
        from text2sql.llm.groq import resolve_api_key
        if not resolve_api_key():
            missing.append("GROQ_API_KEY")
    if not settings.readonly_database_url:
        missing.append("READONLY_DATABASE_URL")
    return ("Live answers are unavailable: " + " and ".join(missing) + " not configured. "
            "The recorded benchmark results are shown in the 'Recorded benchmark' tab.") if missing else ""


def sanitize_for_visitors(item: dict) -> dict:
    """Live demo: keep the error category and hint, drop raw database error text and host names."""
    item = dict(item)
    final = dict(item["final"])
    history = [dict(h) for h in item.get("error_history", [])]
    for h in history:
        if h.get("stage") == "execution":
            h["message"] = ""
    if final.get("status") == "failed" and history:
        last = history[-1]
        final["message"] = (f"Could not produce a valid answer after {final.get('attempts', 0)} attempt(s). "
                            f"Last problem: {last['category']}. {last.get('hint') or ''}").strip()
    item["final"], item["error_history"] = final, history
    return item


def sidebar(settings) -> None:
    if CLOUD:
        return cloud_sidebar(settings)
    with st.sidebar:
        st.header("Configuration")
        st.markdown(
            f"- **LLM:** `{settings.llm_provider}`"
            + (f" · `{settings.ollama_model}`" if settings.llm_provider == "ollama" else "")
            + f"\n- **DB role:** `{settings.readonly_user}` (read-only)"
            f"\n- **Database:** `{settings.db_name}` @ `{settings.db_host}:{settings.db_port}`"
            f"\n- **Max attempts:** {settings.max_attempts}"
            f"\n- **Statement timeout:** {settings.statement_timeout_ms} ms"
            f"\n- **Row limit:** {settings.max_result_rows}")
        if settings.llm_provider == "ollama":
            from text2sql.llm.ollama import OllamaLLM
            ok, msg = OllamaLLM(settings.ollama_base_url, settings.ollama_model).health()
            (st.success if ok else st.error)(f"Ollama: {msg}")
        st.divider()
        st.subheader("Session history")
        history = st.session_state.get("history", [])
        if not history:
            st.caption("No questions yet.")
        for i, item in enumerate(reversed(history)):
            icon, _ = STATUS_BADGE.get(item["status"], ("•", item["status"]))
            if st.button(f"{icon} {item['question'][:60]}", key=f"hist_{i}", width="stretch"):
                st.session_state["selected"] = len(history) - 1 - i
        if history and st.button("Clear history", type="secondary"):
            st.session_state["history"] = []
            st.session_state.pop("selected", None)
            st.rerun()
        st.divider()
        st.caption("Data: Agmarknet variety-wise daily market prices (data.gov.in), Nashik, Pune, Bengaluru and "
                   "Kolar districts, Jan 2025 - Oct 2026. Prices in Rs/quintal (livestock: Rs/head).")


def cloud_sidebar(settings) -> None:
    with st.sidebar:
        st.header("Live demo")
        model = settings.groq_model if settings.llm_provider == "groq" else settings.llm_provider
        st.markdown(
            f"- **LLM:** `{model}`" + (" via Groq" if settings.llm_provider == "groq" else "")
            + f"\n- **Database:** Neon copy, read-only role"
            f"\n- **Max attempts:** {settings.max_attempts} ({ATTEMPTS_LABEL.format(n=settings.max_attempts, local=LOCAL_MAX_ATTEMPTS)})"
            f"\n- **Statement timeout:** {settings.statement_timeout_ms} ms"
            f"\n- **Row limit:** {settings.max_result_rows}")
        from text2sql.cloud.support import LIVE_QUESTIONS_PER_SESSION
        snap = shared_budget().snapshot()
        used = st.session_state.get("live_count", 0)
        st.caption(f"Your live questions this session: {used} / {LIVE_QUESTIONS_PER_SESSION}. "
                   f"Shared budget today: about {snap['questions_left']} live questions left "
                   f"(resets 00:00 UTC). Repeated questions are answered from a shared cache.")
        st.divider()
        st.subheader("Session history")
        history = st.session_state.get("history", [])
        if not history:
            st.caption("No questions yet.")
        for i, item in enumerate(reversed(history)):
            icon, _ = STATUS_BADGE.get(item["status"], ("•", item["status"]))
            if st.button(f"{icon} {item['question'][:60]}", key=f"hist_{i}", width="stretch"):
                st.session_state["selected"] = len(history) - 1 - i
        st.divider()
        st.caption("Data: Agmarknet variety-wise daily market prices (data.gov.in), Nashik, Pune, Bengaluru and "
                   "Kolar districts, Jan 2025 - Oct 2026. Prices in Rs/quintal (livestock: Rs/head).")


def render_result(item: dict) -> None:
    if CLOUD:
        item = sanitize_for_visitors(item)
    final = item["final"]
    icon, label = STATUS_BADGE.get(final["status"], ("•", final["status"]))
    cols = st.columns(4)
    cols[0].metric("Status", f"{icon} {label}")
    cols[1].metric("SQL attempts", f"{final.get('attempts', 0)} / {item['max_attempts']}",
                   help=ATTEMPTS_LABEL.format(n=item["max_attempts"], local=LOCAL_MAX_ATTEMPTS) if CLOUD else None)
    cols[2].metric("Rows", final.get("row_count", 0))
    cols[3].metric("Total time", f"{item['total_ms'] / 1000:.1f} s")

    status = final["status"]
    if status == "clarification_needed":
        st.warning(f"**I need more detail before writing SQL.** {final['message']}")
    elif status == "unsupported":
        st.error(f"**This question can't be answered from the price database.** {final['message']}")
    elif status == "failed":
        st.error(final["message"])
    elif status == "no_data":
        st.info(final["message"])
    else:
        st.success(final.get("explanation") or final["message"])

    for w in final.get("warnings", []):
        st.warning(w)
    if item.get("cached"):
        st.caption("Answered from the shared cache: this question was asked before, so no new model call was made.")

    df = item.get("result")
    if df is not None and len(df) > 0 and status in ("answered",):
        tab_chart, tab_table = st.tabs(["Chart", "Table"])
        with tab_chart:
            if final.get("chart"):
                spec = ChartSpec(**final["chart"])
                st.plotly_chart(build_figure(df, spec), width="stretch")
            else:
                st.caption(f"No chart: {final.get('chart_reason', 'not suitable for this result')}")
        with tab_table:
            st.dataframe(format_result(df), width="stretch", hide_index=True)
            st.download_button("Download CSV", df.to_csv(index=False).encode(), file_name="result.csv",
                               mime="text/csv")
        if final.get("truncated"):
            st.caption(f"Result truncated to {item['max_rows']} rows.")

    if item.get("raw_sql") or item.get("safe_sql"):
        with st.expander("SQL", expanded=status in ("answered", "no_data")):
            if item.get("raw_sql"):
                st.markdown("**Generated by the model (latest attempt)**")
                st.code(item["raw_sql"], language="sql")
            if item.get("safe_sql"):
                st.markdown("**Executed after validation** (re-rendered from the AST, LIMIT enforced, read-only role)")
                st.code(item["safe_sql"], language="sql")

    if item.get("error_history"):
        with st.expander(f"Errors and retries ({len(item['error_history'])})", expanded=status == "failed"):
            for h in item["error_history"]:
                st.markdown(f"**Attempt {h['attempt']}** - {h['stage']} / `{h['category']}`")
                if h["message"] or not CLOUD:
                    st.code(h["message"] or "", language="text")
                st.caption(f"Hint given to the model: {h['hint']}")
                if h.get("sql"):
                    st.code(h["sql"], language="sql")

    with st.expander("Agent trace"):
        interp = item.get("interpretation", {})
        st.markdown(f"**Interpretation:** `{interp.get('status')}` ({interp.get('source')}) - "
                    f"{interp.get('reason', '')}")
        if interp.get("restated_question"):
            st.markdown(f"**Restated:** {interp['restated_question']}")
        if item.get("entities"):
            st.markdown("**Recognised names:** " + ", ".join(
                f"{e['type']} `{e['value']}`" for e in item["entities"]))
        if item.get("examples"):
            st.markdown("**Retrieved reference examples:** " + ", ".join(
                f"{e['id']} ({e['distance']:.2f})" for e in item["examples"]))
        if item.get("schema_context"):
            st.markdown("**Retrieved schema docs:** " + ", ".join(d["id"] for d in item["schema_context"]))
        st.dataframe(item.get("trace", []), width="stretch", hide_index=True)


def main() -> None:
    settings = get_settings()
    st.session_state.setdefault("history", [])
    sidebar(settings)

    st.title("🌾 Agmarknet Text-to-SQL Analyst")
    st.caption("Ask questions about wholesale commodity prices in plain English. The agent interprets the question, "
               "retrieves schema docs and reference SQL from ChromaDB, generates PostgreSQL, validates it, runs it "
               f"with a read-only role, retries on errors (max {settings.max_attempts} attempts), and explains the "
               "result.")
    if CLOUD:
        model = settings.groq_model if settings.llm_provider == "groq" else settings.llm_provider
        st.info(CLOUD_BANNER.format(model=model))
        if not live_unavailable_reason(settings):
            try:
                load_agent()   # build the ChromaDB index and connect once, at startup
            except Exception as e:  # noqa: BLE001 - details stay in the server log
                log_start_failure(e)
        tab_ask, tab_bench = st.tabs(["Ask a question", "Recorded benchmark"])
        with tab_ask:
            ask(settings)
        with tab_bench:
            recorded_benchmark()
        return
    ask(settings)


def ask(settings) -> None:
    pending: str | None = None
    with st.expander("Example questions", expanded=not st.session_state["history"]):
        cols = st.columns(2)
        for i, q in enumerate(EXAMPLE_QUESTIONS):
            if cols[i % 2].button(q, key=f"ex_{i}", width="stretch"):
                st.session_state["question_input"] = q
                pending = q

    if CLOUD:
        from text2sql.cloud.support import MAX_QUESTION_CHARS
        unavailable = live_unavailable_reason(settings)
        if unavailable:
            st.warning(unavailable)
    with st.form("ask", clear_on_submit=False):
        question = st.text_area("Your question", key="question_input", height=80,
                                placeholder="e.g. Average modal price of onion in Nashik district in October 2026",
                                **({"max_chars": MAX_QUESTION_CHARS} if CLOUD else {}))
        submitted = st.form_submit_button("Ask", type="primary")

    if submitted and question.strip():
        pending = question.strip()

    # Shareable links: ?q=<question> runs the question once per session.
    url_q = st.query_params.get("q")
    if url_q and not pending and st.session_state.get("url_q_done") != url_q:
        st.session_state["url_q_done"] = url_q
        pending = url_q.strip()

    if pending and CLOUD:
        pending = cloud_run(settings, pending)   # handled here (cache / limits / live run); None when done
    if pending:
        try:
            agent = load_agent()
        except Exception as e:  # noqa: BLE001 - show setup problems in the UI
            st.error(f"Could not start the agent: {e}\n\nSee README 'Setup' (database, read-only role, Ollama).")
            return
        with st.spinner("Thinking: interpret → retrieve → generate → validate → execute → verify..."):
            state = agent.run(pending)
        item = {
            "question": pending, "time": datetime.now().strftime("%H:%M:%S"),
            "final": state["final"], "status": state["final"]["status"], "result": state.get("result"),
            "raw_sql": state.get("sql"), "safe_sql": state.get("safe_sql"),
            "error_history": state.get("error_history", []), "interpretation": state.get("interpretation", {}),
            "entities": state.get("entities", []), "examples": state.get("examples", []),
            "schema_context": state.get("schema_context", []), "trace": state.get("trace", []),
            "total_ms": state.get("total_ms", 0), "max_attempts": settings.max_attempts,
            "max_rows": settings.max_result_rows,
        }
        st.session_state["history"].append(item)
        st.session_state["selected"] = len(st.session_state["history"]) - 1

    history = st.session_state["history"]
    if history:
        idx = st.session_state.get("selected", len(history) - 1)
        item = history[min(idx, len(history) - 1)]
        st.subheader(f"Q: {item['question']}")
        st.caption(f"Asked at {item['time']}")
        render_result(item)


def cloud_run(settings, question: str) -> None:
    """Live demo: answer from the shared cache, or run the agent within the shared limits."""
    from text2sql.cloud.support import LIVE_QUESTIONS_PER_SESSION, MAX_QUESTION_CHARS

    question = question.strip()
    if len(question) > MAX_QUESTION_CHARS:
        st.warning(f"Please keep questions under {MAX_QUESTION_CHARS} characters (yours has {len(question)}).")
        return None
    cached = shared_cache().get(question)
    if cached is not None:
        add_history({**cached, "question": question, "time": datetime.now().strftime("%H:%M:%S"), "cached": True})
        return None
    unavailable = live_unavailable_reason(settings)
    if unavailable:
        st.warning(unavailable)
        return None
    if st.session_state.get("live_count", 0) >= LIVE_QUESTIONS_PER_SESSION:
        st.warning(f"You have used the {LIVE_QUESTIONS_PER_SESSION} live questions for this session. Questions "
                   "that were asked before are still answered from the shared cache, and the recorded benchmark "
                   "is available in its tab.")
        return None
    status = shared_budget().question_status()
    if not status.ok:
        st.warning(status.message)
        return None
    try:
        agent = load_agent()
    except Exception as e:  # noqa: BLE001 - never show connection details to visitors
        log_start_failure(e)
        st.error("Live answers are unavailable right now (the database or model connection failed). "
                 "The recorded benchmark results are still available in their tab.")
        return None
    st.session_state["live_count"] = st.session_state.get("live_count", 0) + 1
    with st.spinner("Thinking: interpret → retrieve → generate → validate → execute → verify..."):
        state = agent.run(question)
    item = make_item(settings, question, state)
    shared_cache().put(question, item)
    add_history(item)
    return None


def make_item(settings, question: str, state: dict) -> dict:
    return {
        "question": question, "time": datetime.now().strftime("%H:%M:%S"),
        "final": state["final"], "status": state["final"]["status"], "result": state.get("result"),
        "raw_sql": state.get("sql"), "safe_sql": state.get("safe_sql"),
        "error_history": state.get("error_history", []), "interpretation": state.get("interpretation", {}),
        "entities": state.get("entities", []), "examples": state.get("examples", []),
        "schema_context": state.get("schema_context", []), "trace": state.get("trace", []),
        "total_ms": state.get("total_ms", 0), "max_attempts": settings.max_attempts,
        "max_rows": settings.max_result_rows,
    }


def add_history(item: dict) -> None:
    st.session_state["history"].append(item)
    st.session_state["selected"] = len(st.session_state["history"]) - 1


def recorded_benchmark() -> None:
    import pandas as pd
    from text2sql.cloud.support import load_recorded_runs

    st.markdown("**Recorded results, not re-run live.** The 30-question benchmark (22 answerable, 4 ambiguous, "
                "4 unsupported) was run with the files shown below. Reference answers are AI-assisted, executed "
                "but not independently verified.")
    runs = load_recorded_runs(EVAL_DIR / "results")
    local = [r for r in runs if r["kind"] == "local"]
    groq = [r for r in runs if r["kind"] == "groq"]
    sections = [("Recorded locally: Ollama qwen2.5-coder:7b, up to 3 attempts", local)]
    sections.append(("Recorded with Groq (same benchmark, Neon copy of the database)", groq))
    for title, group in sections:
        st.subheader(title)
        if not group:
            st.caption("No recorded run yet.")
            continue
        labels = [r["label"] for r in group]
        choice = st.radio("Run", labels, index=len(labels) - 1, key=f"run_{title}", horizontal=True,
                          label_visibility="collapsed")
        run = group[labels.index(choice)]
        m, meta = run["metrics"], run["meta"]
        st.caption(f"File `evaluation/results/{run['file']}` · model `{meta['llm']}` · recorded {meta['started_at']}"
                   f" · max attempts {meta['max_attempts']}")
        ans = m["n_answerable"]
        cols = st.columns(4)
        cols[0].metric("Answerable correct", f"{round(m['semantic_accuracy'] * ans)} / {ans}")
        cols[1].metric("Overall behaviour", f"{round(m['overall_behavior_accuracy'] * m['n_items'])} / {m['n_items']}")
        cols[2].metric("Execution success", f"{m['execution_success_rate'] * 100:.1f}%")
        cols[3].metric("Mean latency", f"{m['mean_latency_ms'] / 1000:.1f} s")
        st.dataframe(pd.DataFrame([{"category": k, "correct": f"{v['correct']} / {v['n']}"}
                                   for k, v in m["by_category"].items()]), hide_index=True)
        st.dataframe(pd.DataFrame([{"id": r["id"], "category": r["category"], "question": r["question"],
                                    "status": r["status"], "attempts": r["attempts"],
                                    "correct": "yes" if r["correct"] else "NO", "sql": r["sql"] or ""}
                                   for r in run["results"]]), hide_index=True, width="stretch")


if __name__ == "__main__":
    main()
