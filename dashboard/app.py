"""
Streamlit Dashboard — Real-time monitoring of job applications.
Shows both discovered jobs from JobRight AI and application history.
Run with: streamlit run dashboard/app.py
"""
from __future__ import annotations

import json
import sqlite3
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st

# Ensure the project root is on sys.path so all internal packages are importable
# regardless of which directory Streamlit is launched from.
_PROJECT_ROOT = Path(__file__).parent.parent.resolve()
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

# Absolute paths so relative CWD doesn't matter
DB_PATH = str(_PROJECT_ROOT / "job_agent.db")
API_URL = "http://localhost:8000"

st.set_page_config(
    page_title="AI Job Agent Dashboard",
    page_icon="🤖",
    layout="wide",
    initial_sidebar_state="expanded",
)


# ─────────────────────────────────────────────
# Data Loading
# ─────────────────────────────────────────────

@st.cache_data(ttl=30)
def load_applications() -> pd.DataFrame:
    if not Path(DB_PATH).exists():
        return pd.DataFrame()
    try:
        conn = sqlite3.connect(DB_PATH)
        df = pd.read_sql_query(
            "SELECT * FROM applications ORDER BY created_at DESC",
            conn,
        )
        conn.close()
        return df
    except Exception:
        return pd.DataFrame()


@st.cache_data(ttl=30)
def load_daily_stats() -> pd.DataFrame:
    if not Path(DB_PATH).exists():
        return pd.DataFrame()
    try:
        conn = sqlite3.connect(DB_PATH)
        df = pd.read_sql_query(
            "SELECT * FROM daily_stats ORDER BY run_date DESC LIMIT 30",
            conn,
        )
        conn.close()
        return df
    except Exception:
        return pd.DataFrame()


@st.cache_data(ttl=30)
def load_feedback_insights() -> list[dict]:
    """Load the most recent feedback insights from the DB."""
    if not Path(DB_PATH).exists():
        return []
    try:
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='feedback_insights'"
        )
        if not cursor.fetchone():
            conn.close()
            return []
        cursor = conn.execute(
            "SELECT run_date, insights_json, created_at FROM feedback_insights ORDER BY created_at DESC LIMIT 10"
        )
        rows = cursor.fetchall()
        conn.close()
        results = []
        for run_date, insights_json, created_at in rows:
            try:
                insights = json.loads(insights_json)
            except Exception:
                insights = {}
            results.append({"run_date": run_date, "created_at": created_at, **insights})
        return results
    except Exception:
        return []


@st.cache_data(ttl=30)
def load_error_graph_summary() -> dict:
    """Load error graph summary directly from JSON file."""
    graph_path = _PROJECT_ROOT / "storage" / "error_graph.json"
    if not graph_path.exists():
        return {}
    try:
        data = json.loads(graph_path.read_text(encoding="utf-8"))
        nodes = data.get("nodes", [])
        ats_nodes = [n for n in nodes if n.get("node_type") == "ats_platform"]
        error_nodes = [n for n in nodes if n.get("node_type") == "error_category"]
        return {
            "total_nodes": len(nodes),
            "total_edges": len(data.get("links", [])),
            "ats_platforms": ats_nodes,
            "error_categories": error_nodes,
        }
    except Exception:
        return {}


@st.cache_data(ttl=30)
def load_discovered_jobs() -> pd.DataFrame:
    """Load the discovered jobs table for the Job Browser tab."""
    if not Path(DB_PATH).exists():
        return pd.DataFrame()
    try:
        conn = sqlite3.connect(DB_PATH)
        # Check if table exists
        cursor = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='discovered_jobs'")
        if not cursor.fetchone():
            conn.close()
            return pd.DataFrame()
        df = pd.read_sql_query(
            "SELECT * FROM discovered_jobs ORDER BY total_score DESC",
            conn,
        )
        conn.close()
        return df
    except Exception as e:
        st.sidebar.error(f"DB error: {e}")
        return pd.DataFrame()


# ─────────────────────────────────────────────
# Sidebar
# ─────────────────────────────────────────────

with st.sidebar:
    st.title("🤖 Job Agent")
    st.caption("AI Job Application Agent")
    st.divider()

    # ── Pipeline Status Banner ──────────────────
    try:
        import requests as _req
        _status = _req.get(f"{API_URL}/status", timeout=2).json()
        if _status.get("running"):
            _mode = _status.get("mode", "")
            _label = "DRY RUN" if _mode == "dry_run" else "LIVE"
            st.warning(f"Pipeline running [{_label}]", icon="⏳")
        else:
            st.success("Pipeline idle", icon="✅")
    except Exception:
        _status = {}

    st.subheader("⚡ Quick Actions")

    _is_running = _status.get("running", False)

    if st.button("▶ Run Pipeline (Dry Run)", use_container_width=True, disabled=_is_running):
        import requests
        try:
            r = requests.post(f"{API_URL}/run/dry", timeout=10)
            if r.status_code == 409:
                st.warning("Pipeline already running — stop it first.")
            else:
                st.success("Dry run triggered!")
                st.rerun()
        except Exception as e:
            st.error(f"API not running: {e}")

    if st.button("▶ Run Pipeline (LIVE)", type="primary", use_container_width=True, disabled=_is_running):
        import requests
        try:
            r = requests.post(f"{API_URL}/run", json={"dry_run": False}, timeout=10)
            if r.status_code == 409:
                st.warning("Pipeline already running — stop it first.")
            else:
                st.success("Pipeline triggered!")
                st.rerun()
        except Exception as e:
            st.error(f"API not running: {e}")

    if st.button("⏹ Stop Pipeline", use_container_width=True, disabled=not _is_running, type="secondary"):
        import requests
        try:
            r = requests.post(f"{API_URL}/stop", timeout=5)
            msg = r.json().get("message", "")
            st.info(msg)
            st.rerun()
        except Exception as e:
            st.error(f"Stop failed: {e}")

    if st.button("🔄 Refresh Data", use_container_width=True):
        st.cache_data.clear()
        st.rerun()

    st.divider()

    # ── JobRight Connection Status ──────────────
    st.subheader("🔗 JobRight AI Status")
    cookie_file = _PROJECT_ROOT / "storage" / "jobright_cookies.json"
    if cookie_file.exists():
        try:
            cookies = json.loads(cookie_file.read_text())
            if cookies:
                st.success(f"✅ Connected (account session active)")
                st.caption(f"Session cookies: {len(cookies)}")
            else:
                st.warning("⚠️ Session expired")
        except Exception:
            st.warning("⚠️ Invalid cookie file")
    else:
        st.info("🔓 Anonymous mode (no account)")
        st.caption("Log in to get personalized recommendations")

    if st.button("🔑 Login to JobRight", use_container_width=True, help="Opens browser for JobRight login"):
        import asyncio
        from integrations.jobright.account_client import JobRightAccountClient
        try:
            client = JobRightAccountClient()
            success = asyncio.run(client.authenticate_interactive())
            if success:
                st.success("✅ JobRight login successful! Refresh data.")
                st.cache_data.clear()
            else:
                st.error("❌ Login failed or timed out")
        except Exception as e:
            st.error(f"Login error: {e}")

    st.divider()
    st.subheader("⚙️ Settings")
    try:
        import requests
        health = requests.get(f"{API_URL}/health", timeout=3).json()
        st.success(f"API: {health['status'].upper()}")
        sched = requests.get(f"{API_URL}/scheduler/status", timeout=3).json()
        if sched["running"]:
            st.info(f"Scheduler next run: {sched['next_run'][:16] if sched.get('next_run') else 'N/A'}")
    except Exception:
        st.warning("API offline — start with: `python main.py`")


# ─────────────────────────────────────────────
# Main Dashboard with Tabs
# ─────────────────────────────────────────────

st.title("🤖 AI Job Application Agent")
st.caption(f"Last refreshed: {datetime.now().strftime('%H:%M:%S')}")

apps_df = load_applications()
stats_df = load_daily_stats()
jobs_df = load_discovered_jobs()
feedback_insights = load_feedback_insights()
graph_summary = load_error_graph_summary()

# ── Tabs ──────────────────────────────────────
tab1, tab2, tab3, tab4, tab5 = st.tabs(["📊 Dashboard", "📋 Discovered Jobs", "📝 Applications", "🎥 Live Feed", "🧠 Feedback Insights"])

# ══════════════════════════════════════════════
# TAB 1: Dashboard Overview
# ══════════════════════════════════════════════
with tab1:
    # ── KPI Cards ────────────────────────────────
    col1, col2, col3, col4, col5 = st.columns(5)

    total = len(apps_df)
    applied = len(apps_df[apps_df["status"] == "applied"]) if total else 0
    failed = len(apps_df[apps_df["status"] == "failed"]) if total else 0
    skipped = len(apps_df[apps_df["status"] == "skipped"]) if total else 0
    avg_score = apps_df["total_score"].mean() if total else 0

    # Also show discovered jobs count
    total_discovered = len(jobs_df)

    col1.metric("📤 Total Applied", applied)
    col2.metric("❌ Failed", failed)
    col3.metric("⏭️ Skipped", skipped)
    col4.metric("📊 Avg Score", f"{avg_score:.1f}" if avg_score else "—")
    col5.metric("🔍 Discovered Jobs", total_discovered)

    st.divider()

    # ── Charts Row ───────────────────────────────
    if not apps_df.empty:
        chart_col1, chart_col2 = st.columns(2)

        with chart_col1:
            st.subheader("📊 Application Status Breakdown")
            status_counts = apps_df["status"].value_counts().reset_index()
            status_counts.columns = ["Status", "Count"]
            color_map = {
                "applied": "#00C851",
                "failed": "#FF4444",
                "skipped": "#FFBB33",
                "pending": "#33B5E5",
            }
            fig = px.pie(
                status_counts,
                names="Status",
                values="Count",
                color="Status",
                color_discrete_map=color_map,
                hole=0.4,
            )
            st.plotly_chart(fig, use_container_width=True)

        with chart_col2:
            st.subheader("🎯 Match Score Distribution")
            if "total_score" in apps_df.columns:
                fig2 = px.histogram(
                    apps_df,
                    x="total_score",
                    nbins=20,
                    color_discrete_sequence=["#667eea"],
                    labels={"total_score": "Match Score"},
                )
                fig2.add_vline(
                    x=apps_df["total_score"].mean(),
                    line_dash="dash",
                    annotation_text="Avg",
                    line_color="orange",
                )
                st.plotly_chart(fig2, use_container_width=True)

        # ── Daily trend ──────────────────────────
        if not stats_df.empty:
            st.subheader("📈 Daily Applications Trend")
            fig3 = go.Figure()
            fig3.add_trace(go.Bar(
                x=stats_df["run_date"],
                y=stats_df["applications_succeeded"],
                name="Applied",
                marker_color="#00C851",
            ))
            fig3.add_trace(go.Bar(
                x=stats_df["run_date"],
                y=stats_df["applications_failed"],
                name="Failed",
                marker_color="#FF4444",
            ))
            fig3.update_layout(barmode="stack", xaxis_title="Date", yaxis_title="Count")
            st.plotly_chart(fig3, use_container_width=True)

        # ── H1B Score distribution ───────────────
        if "h1b_score" in apps_df.columns:
            st.subheader("🏢 H1B Score Distribution")
            fig4 = px.histogram(
                apps_df,
                x="h1b_score",
                nbins=20,
                color_discrete_sequence=["#f093fb"],
                labels={"h1b_score": "H1B Sponsorship Score"},
            )
            st.plotly_chart(fig4, use_container_width=True)

    else:
        st.info("No applications tracked yet. Run the pipeline to get started!")
        st.code(
            "# Start the API server first:\npython main.py\n\n"
            "# Then trigger a dry run:\ncurl -X POST http://localhost:8000/run/dry",
            language="bash",
        )

# ══════════════════════════════════════════════
# TAB 2: Discovered Jobs (from JobRight)
# ══════════════════════════════════════════════
with tab2:
    st.subheader("🔍 Jobs Discovered from JobRight AI")

    if jobs_df.empty:
        st.info("No jobs discovered yet. Run the pipeline to discover jobs from JobRight AI!")
        if st.button("▶ Run Pipeline Now", type="primary"):
            import requests
            try:
                r = requests.post(f"{API_URL}/run/dry", timeout=10)
                st.success("Pipeline triggered! Refresh in a moment.")
            except Exception as e:
                st.error(f"API not running: {e}")
    else:
        # ── Filters ──────────────────────────────
        col1, col2, col3 = st.columns(3)
        with col1:
            status_filter = st.multiselect(
                "Filter by status",
                options=jobs_df["status"].unique().tolist() if "status" in jobs_df.columns else [],
                default=[],
            )
        with col2:
            score_threshold = st.slider(
                "Min match score",
                min_value=0, max_value=100, value=0,
                help="Only show jobs with total_score >= this value",
            )
        with col3:
            source_filter = st.multiselect(
                "Source",
                options=jobs_df["source"].unique().tolist() if "source" in jobs_df.columns else [],
                default=[],
            )

        # Apply filters
        filtered_jobs = jobs_df.copy()

        if status_filter:
            filtered_jobs = filtered_jobs[filtered_jobs["status"].isin(status_filter)]

        if score_threshold > 0 and "total_score" in filtered_jobs.columns:
            filtered_jobs = filtered_jobs[filtered_jobs["total_score"] >= score_threshold]

        if source_filter and "source" in filtered_jobs.columns:
            filtered_jobs = filtered_jobs[filtered_jobs["source"].isin(source_filter)]

        # ── Stats row ────────────────────────────
        st.caption(f"Showing {len(filtered_jobs)} of {len(jobs_df)} total discovered jobs")

        # Score distribution for discovered jobs
        if "total_score" in filtered_jobs.columns:
            chart_col1, chart_col2 = st.columns(2)
            with chart_col1:
                score_fig = px.histogram(
                    filtered_jobs,
                    x="total_score",
                    nbins=20,
                    color_discrete_sequence=["#667eea"],
                    labels={"total_score": "Match Score"},
                )
                st.plotly_chart(score_fig, use_container_width=True)
            with chart_col2:
                status_counts = filtered_jobs["status"].value_counts().reset_index()
                status_counts.columns = ["Status", "Count"]
                status_fig = px.pie(
                    status_counts,
                    names="Status",
                    values="Count",
                    hole=0.4,
                    color="Status",
                    color_discrete_map={
                        "new": "#33B5E5",
                        "applied": "#00C851",
                        "skipped": "#FFBB33",
                        "failed": "#FF4444",
                    },
                )
                st.plotly_chart(status_fig, use_container_width=True)

        # ── Jobs table ───────────────────────────
        display_cols = [
            c for c in [
                "title", "company", "location", "total_score", "h1b_score",
                "ats_score", "status", "work_mode", "source", "apply_url",
            ]
            if c in filtered_jobs.columns
        ]

        if not filtered_jobs.empty and display_cols:
            st.dataframe(
                filtered_jobs[display_cols].rename(columns={
                    "title": "Job Title",
                    "company": "Company",
                    "location": "Location",
                    "total_score": "Score",
                    "h1b_score": "H1B",
                    "ats_score": "ATS",
                    "status": "Status",
                    "work_mode": "Work Mode",
                    "source": "Source",
                    "apply_url": "Apply URL",
                }),
                use_container_width=True,
                hide_index=True,
                column_config={
                    "Apply URL": st.column_config.LinkColumn("Apply URL", display_text="Open"),
                },
            )
        else:
            st.info("No jobs match the current filters.")

# ══════════════════════════════════════════════
# TAB 3: Applications
# ══════════════════════════════════════════════
with tab3:
    st.subheader("📋 All Applications")
    if apps_df.empty:
        st.info("No applications yet. Run the pipeline to start applying!")
    else:
        display_cols = [
            c for c in [
                "created_at", "company", "job_title", "status",
                "total_score", "h1b_score", "ats_score", "apply_url",
            ]
            if c in apps_df.columns
        ]

        status_filter = st.multiselect(
            "Filter by status",
            options=apps_df["status"].unique().tolist() if "status" in apps_df.columns else [],
            default=[],
            key="app_status_filter",
        )
        filtered_df = apps_df[apps_df["status"].isin(status_filter)] if status_filter else apps_df

        st.dataframe(
            filtered_df[display_cols].rename(columns={
                "created_at": "Date",
                "company": "Company",
                "job_title": "Job Title",
                "status": "Status",
                "total_score": "Score",
                "h1b_score": "H1B",
                "ats_score": "ATS",
                "apply_url": "URL",
            }),
            use_container_width=True,
            hide_index=True,
            column_config={
                "URL": st.column_config.LinkColumn("Apply URL", display_text="Open"),
            },
        )

        # ── App stats ────────────────────────────
        st.divider()
        st.subheader("📈 Application Statistics")
        col1, col2, col3, col4 = st.columns(4)
        col1.metric("✅ Applied", len(apps_df[apps_df["status"] == "applied"]))
        col2.metric("❌ Failed", len(apps_df[apps_df["status"] == "failed"]))
        col3.metric("⏭️ Skipped", len(apps_df[apps_df["status"] == "skipped"]))
        col4.metric("⏳ Pending", len(apps_df[apps_df["status"] == "pending"]))

# ══════════════════════════════════════════════
# TAB 4: Live Browser Feed
# ══════════════════════════════════════════════
with tab4:
    st.subheader("🎥 Live Playwright Automation Feed")

    if _status.get("running"):
        st.info("🔴 Pipeline is running — live screenshot below refreshes every 1 second", icon="🔴")

        # Create a container for the live feed with auto-refresh
        feed_placeholder = st.empty()

        # Auto-refresh every 1 second while pipeline is running
        import time
        while _status.get("running"):
            try:
                import requests
                resp = requests.get(f"{API_URL}/live-screenshot", timeout=2)
                if resp.status_code == 200:
                    feed_placeholder.image(resp.content, caption="Live browser automation", use_container_width=True)
                else:
                    feed_placeholder.info("⏳ Waiting for Playwright to start filling forms...")
            except Exception as e:
                feed_placeholder.warning(f"⏳ Loading... (refreshing every second)")

            time.sleep(1)
            _status = _req.get(f"{API_URL}/status", timeout=2).json() if '_req' in dir() else {}

        st.success("✅ Pipeline completed! Check the Dashboard tab for results.")
    else:
        st.info("🟢 Pipeline is idle. Click 'Run Pipeline (LIVE)' in the sidebar to see live automation here!", icon="🟢")

        col1, col2 = st.columns(2)
        with col1:
            st.markdown("""
            **How it works:**
            1. Click Run Pipeline (LIVE) in sidebar
            2. This feed automatically displays Playwright browser activity
            3. You'll see the form being filled in real-time
            4. Once done, check Dashboard tab for results
            """)
        with col2:
            st.markdown("""
            **Pro tip:**
            - Make sure `BROWSER_HEADLESS=True` in `.env` (default)
            - The browser runs on the server (not visible on your desktop)
            - This feed captures what the browser is doing
            - Perfect for debugging form issues
            """)

# ══════════════════════════════════════════════
# TAB 5: Feedback Insights
# ══════════════════════════════════════════════
with tab5:
    st.subheader("🧠 Feedback Loop — Graph Memory & LLM Insights")

    # ── Graph memory stats ────────────────────
    st.markdown("#### Graph Memory")
    if graph_summary:
        g_col1, g_col2, g_col3 = st.columns(3)
        g_col1.metric("Graph Nodes", graph_summary.get("total_nodes", 0))
        g_col2.metric("Graph Edges", graph_summary.get("total_edges", 0))
        g_col3.metric("ATS Platforms Tracked", len(graph_summary.get("ats_platforms", [])))

        # ATS platform stats
        ats_platforms = graph_summary.get("ats_platforms", [])
        if ats_platforms:
            st.markdown("**ATS Platform Performance:**")
            ats_data = []
            for n in ats_platforms:
                total = n.get("success_count", 0) + n.get("fail_count", 0)
                ats_data.append({
                    "Platform": n.get("id", "?"),
                    "Applied": n.get("success_count", 0),
                    "Failed": n.get("fail_count", 0),
                    "Total": total,
                    "Fail Rate": f"{n['fail_count'] / total:.0%}" if total else "—",
                })
            ats_df = pd.DataFrame(ats_data)
            st.dataframe(ats_df, use_container_width=True, hide_index=True)

        # Error category distribution
        error_cats = graph_summary.get("error_categories", [])
        if error_cats:
            st.markdown("**Error Category Breakdown (cumulative):**")
            err_df = pd.DataFrame([
                {"Category": n.get("id", "?"), "Count": n.get("count", 0), "Last Seen": n.get("last_seen", "")}
                for n in error_cats
            ]).sort_values("Count", ascending=False)
            fig_err = px.bar(err_df, x="Category", y="Count", color="Count",
                             color_continuous_scale="Reds",
                             labels={"Category": "Error Category", "Count": "Occurrences"})
            st.plotly_chart(fig_err, use_container_width=True)
    else:
        st.info("Graph memory not yet built. Run the pipeline once to populate it.")

    st.divider()

    # ── LLM Insights history ──────────────────
    st.markdown("#### LLM Feedback Insights (most recent runs)")
    if not feedback_insights:
        st.info("No feedback insights yet — they are generated at the end of each pipeline run.")
    else:
        for i, ins in enumerate(feedback_insights):
            label = f"Run {ins.get('run_date', '?')} — {ins.get('created_at', '')[:16]}"
            with st.expander(label, expanded=(i == 0)):
                analysis = ins.get("analysis", "")
                if analysis:
                    st.markdown(f"**LLM Analysis:**\n> {analysis}")
                else:
                    st.caption("No analysis text.")

                col_a, col_b = st.columns(2)
                with col_a:
                    skip_list = ins.get("ats_skip_list", [])
                    st.markdown(f"**ATS Skip List:** `{'`, `'.join(skip_list) if skip_list else 'none'}`")
                    blocklist = ins.get("company_blocklist", [])
                    st.markdown(f"**Company Blocklist:** `{'`, `'.join(blocklist) if blocklist else 'none'}`")

                with col_b:
                    err_patterns = ins.get("error_patterns", {})
                    if err_patterns:
                        st.markdown("**Error Patterns (this run):**")
                        for cat, count in sorted(err_patterns.items(), key=lambda x: -x[1]):
                            st.markdown(f"- `{cat}`: {count}")

                field_improvements = ins.get("field_improvements", {})
                if any(field_improvements.values()):
                    st.markdown("**Learned Field Values:**")
                    for ats_type, fields in field_improvements.items():
                        if fields:
                            st.markdown(f"  *{ats_type}*: " + ", ".join(f"`{k}={v}`" for k, v in fields.items()))

                improvements = ins.get("improvements", {})
                if any(v for v in improvements.values() if v):
                    st.markdown("**Strategy Improvements:**")
                    for key, val in improvements.items():
                        if val:
                            st.markdown(f"- **{key}**: {val}")