"""Streamlit UI for the Agentic Text-to-SQL Analyst.

    streamlit run app.py
"""
from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path

import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from text2sql.config import get_settings  # noqa: E402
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
    return build_agent(get_settings())


def sidebar(settings) -> None:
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


def render_result(item: dict) -> None:
    final = item["final"]
    icon, label = STATUS_BADGE.get(final["status"], ("•", final["status"]))
    cols = st.columns(4)
    cols[0].metric("Status", f"{icon} {label}")
    cols[1].metric("SQL attempts", f"{final.get('attempts', 0)} / {item['max_attempts']}")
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
               "with a read-only role, retries on errors (max 3 attempts), and explains the result.")

    pending: str | None = None
    with st.expander("Example questions", expanded=not st.session_state["history"]):
        cols = st.columns(2)
        for i, q in enumerate(EXAMPLE_QUESTIONS):
            if cols[i % 2].button(q, key=f"ex_{i}", width="stretch"):
                st.session_state["question_input"] = q
                pending = q

    with st.form("ask", clear_on_submit=False):
        question = st.text_area("Your question", key="question_input", height=80,
                                placeholder="e.g. Average modal price of onion in Nashik district in October 2026")
        submitted = st.form_submit_button("Ask", type="primary")

    if submitted and question.strip():
        pending = question.strip()

    # Shareable links: ?q=<question> runs the question once per session.
    url_q = st.query_params.get("q")
    if url_q and not pending and st.session_state.get("url_q_done") != url_q:
        st.session_state["url_q_done"] = url_q
        pending = url_q.strip()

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


if __name__ == "__main__":
    main()
