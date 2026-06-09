"""
FeedbackAgent: analyzes application failure patterns after each run,
stores insights in graph memory, and provides pre-run context to improve the next run.
"""
from __future__ import annotations

import json
from typing import TYPE_CHECKING, List, Optional

from loguru import logger
from openai import AsyncOpenAI
from tenacity import retry, stop_after_attempt, wait_exponential

from config.settings import get_settings
from memory.error_categorizer import categorize_error
from memory.error_graph import ErrorGraph
from models.schemas import ApplicationStatus, FeedbackInsight, DailyRunStats
from prompts.feedback_prompts import FAILURE_ANALYSIS_SYSTEM, FAILURE_ANALYSIS_USER
from storage.database import ApplicationDB

if TYPE_CHECKING:
    from models.schemas import JobApplication


def _detect_ats_simple(apply_url: str) -> str:
    """Fast ATS detection from URL — mirrors detect_ats() in playwright_apply_agent."""
    url = (apply_url or "").lower()
    if "greenhouse.io" in url or "boards.greenhouse" in url:
        return "greenhouse"
    if "lever.co" in url:
        return "lever"
    if "workday.com" in url or "myworkdayjobs" in url:
        return "workday"
    if "linkedin.com" in url:
        return "linkedin"
    if "ashbyhq.com" in url:
        return "ashby"
    if "icims.com" in url:
        return "icims"
    if "taleo.net" in url:
        return "taleo"
    if "smartrecruiters.com" in url:
        return "smartrecruiters"
    if "indeed.com" in url:
        return "indeed"
    return "unknown"


class FeedbackAgent:
    """Learns from past failures and improves each subsequent pipeline run."""

    def __init__(self) -> None:
        self.settings = get_settings()
        self.client = AsyncOpenAI(api_key=self.settings.openai_api_key)
        self.model = self.settings.openai_model
        self.graph = ErrorGraph()
        self.db = ApplicationDB()

    # ─────────────────────────────────────────────
    # Post-run analysis
    # ─────────────────────────────────────────────

    async def analyze_run(
        self,
        applications: List["JobApplication"],
        stats: DailyRunStats,
    ) -> FeedbackInsight:
        """
        Called after every pipeline run.
        1. Records each application result into the graph.
        2. Saves the graph to disk.
        3. Calls OpenAI to analyze patterns and generate improvements.
        4. Persists the FeedbackInsight to the DB.
        """
        logger.info("🧠 FeedbackAgent: analyzing run results...")

        # Build error_patterns count from this run
        error_patterns: dict[str, int] = {}
        for app in applications:
            ats_type = _detect_ats_simple(app.job.apply_url)
            error_cat = categorize_error(app.error_message) if app.status == ApplicationStatus.FAILED else None
            self.graph.record_result(app, ats_type, error_cat)
            if error_cat is not None:
                error_patterns[error_cat.value] = error_patterns.get(error_cat.value, 0) + 1

        # Also record learned field fixes from field_improvements in recent insights
        # (so graph stays in sync with what the LLM has previously suggested)
        self.graph.save()
        logger.debug(f"  Graph saved: {self.graph.g.number_of_nodes()} nodes, {self.graph.g.number_of_edges()} edges")

        # Fetch recent failures from DB for richer context
        recent_failures = await self.db.get_failed_applications_recent(limit=20)

        # Load current skip list from recent insights to avoid re-adding
        recent_insights = await self.db.get_recent_insights(limit=3)
        current_skip: list[str] = []
        for row in recent_insights:
            current_skip.extend(row.get("insights", {}).get("ats_skip_list", []))
        current_skip = list(set(current_skip))

        # Call OpenAI
        llm_result = await self._call_openai(
            graph_summary=self.graph.get_graph_summary(),
            recent_failures=recent_failures,
            current_skip_list=current_skip,
        )

        # Apply any field fixes back into the graph for future fast lookup
        for ats_type, fields in llm_result.get("field_improvements", {}).items():
            for field_name, value in fields.items():
                if value:
                    self.graph.record_field_fix(ats_type, field_name, value)
        self.graph.save()

        insight = FeedbackInsight(
            error_patterns=error_patterns,
            ats_skip_list=llm_result.get("skip_ats_platforms", []),
            company_blocklist=llm_result.get("company_blocklist", []),
            field_improvements=llm_result.get("field_improvements", {}),
            improvements=llm_result.get("improvements", {}),
            analysis=llm_result.get("analysis", ""),
            graph_node_count=self.graph.g.number_of_nodes(),
            graph_edge_count=self.graph.g.number_of_edges(),
        )

        await self.db.save_feedback_insight(insight)
        logger.info(f"  Insight saved | skip={insight.ats_skip_list} | analysis: {insight.analysis[:100]}...")
        return insight

    # ─────────────────────────────────────────────
    # Pre-run context
    # ─────────────────────────────────────────────

    async def get_pre_run_context(self) -> dict:
        """
        Called at the START of each pipeline run.
        Returns merged improvements from recent insights + graph analysis.
        """
        recent_insights = await self.db.get_recent_insights(limit=5)

        # Union of skip lists and blocklists from recent insights
        skip_set: set[str] = set(self.graph.get_failing_ats_platforms())
        blocklist_set: set[str] = set()
        merged_fields: dict[str, dict[str, str]] = {}

        for row in recent_insights:
            ins = row.get("insights", {})
            skip_set.update(ins.get("ats_skip_list", []))
            blocklist_set.update(ins.get("company_blocklist", []))
            # Later insights override earlier ones for field values
            for ats_type, fields in ins.get("field_improvements", {}).items():
                if ats_type not in merged_fields:
                    merged_fields[ats_type] = {}
                merged_fields[ats_type].update(fields)

        # Also pull field overrides directly from graph node attributes
        for ats_type in ("greenhouse", "lever", "ashby"):
            graph_overrides = self.graph.get_field_overrides(ats_type)
            if graph_overrides:
                if ats_type not in merged_fields:
                    merged_fields[ats_type] = {}
                # Graph values fill gaps; insight values (already merged) take priority
                for k, v in graph_overrides.items():
                    merged_fields[ats_type].setdefault(k, v)

        ctx = {
            "skip_ats_platforms": list(skip_set),
            "learned_field_overrides": merged_fields,
            "blocklisted_companies": list(blocklist_set),
        }

        if ctx["skip_ats_platforms"]:
            logger.info(f"  Pre-run: skipping ATS {ctx['skip_ats_platforms']}")
        if ctx["learned_field_overrides"]:
            logger.info(f"  Pre-run: {sum(len(v) for v in ctx['learned_field_overrides'].values())} learned field overrides loaded")
        if ctx["blocklisted_companies"]:
            logger.info(f"  Pre-run: {len(ctx['blocklisted_companies'])} companies blocklisted")

        return ctx

    # ─────────────────────────────────────────────
    # OpenAI call
    # ─────────────────────────────────────────────

    @retry(stop=stop_after_attempt(3), wait=wait_exponential(min=2, max=15))
    async def _call_openai(
        self,
        graph_summary: dict,
        recent_failures: list[dict],
        current_skip_list: list[str],
    ) -> dict:
        """Call OpenAI with failure context; return parsed JSON improvements."""
        user_content = FAILURE_ANALYSIS_USER.format(
            graph_summary_json=json.dumps(graph_summary, indent=2)[:3000],
            recent_failures_json=json.dumps(recent_failures, indent=2)[:2000],
            current_skip_list=json.dumps(current_skip_list),
        )
        try:
            response = await self.client.chat.completions.create(
                model=self.model,
                messages=[
                    {"role": "system", "content": FAILURE_ANALYSIS_SYSTEM},
                    {"role": "user", "content": user_content},
                ],
                response_format={"type": "json_object"},
                temperature=0.2,
                max_tokens=800,
            )
            return json.loads(response.choices[0].message.content or "{}")
        except Exception as e:
            logger.warning(f"  FeedbackAgent LLM call failed: {e}")
            return {
                "skip_ats_platforms": [],
                "company_blocklist": [],
                "field_improvements": {},
                "improvements": {},
                "analysis": f"LLM analysis unavailable: {e}",
            }
