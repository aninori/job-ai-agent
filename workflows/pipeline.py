"""
Main Pipeline Orchestrator
Chains all agents in sequence:
Scheduler → Scrape → Score → Filter → Tailor Resume → Apply → Track → Notify
"""
from __future__ import annotations

import asyncio
import time
from datetime import datetime
from typing import List, Optional

from loguru import logger

from agents.ats_match_agent import ATSMatchAgent
from agents.auto_apply_agent import AutoApplyAgent
from agents.feedback_agent import FeedbackAgent
from agents.h1b_scoring_agent import H1BScoringAgent
from agents.job_discovery_agent import JobDiscoveryAgent
from agents.notification_agent import NotificationAgent
from agents.recovery_agent import RecoveryAgent
from agents.resume_optimization_agent import ResumeOptimizationAgent
from agents.tracking_agent import TrackingAgent
import state
from config.settings import get_settings
from models.schemas import (
    ApplicationStatus,
    DailyRunStats,
    JobApplication,
    RunPipelineRequest,
    RunPipelineResponse,
    ScoredJob,
)
from storage.database import ApplicationDB


class JobApplicationPipeline:
    """
    Full end-to-end pipeline.
    Call run() to execute one complete job search + application cycle.
    """

    def __init__(self) -> None:
        self.settings = get_settings()
        self.discovery = JobDiscoveryAgent()
        self.h1b_scorer = H1BScoringAgent()
        self.ats_scorer = ATSMatchAgent()
        self.resume_optimizer = ResumeOptimizationAgent()
        self.tracker = TrackingAgent()
        self.notifier = NotificationAgent()
        self.recovery = RecoveryAgent()

    async def run(
        self, request: RunPipelineRequest | None = None
    ) -> RunPipelineResponse:
        """
        Execute the full pipeline. Returns a RunPipelineResponse with stats.
        """
        # Always get fresh settings (handles /settings/reload)
        self.settings = get_settings()

        req = request or RunPipelineRequest()
        keywords = req.keywords or self.settings.search_keywords_list
        location = req.location or self.settings.job_location
        max_apps = req.max_applications or self.settings.daily_application_target
        dry_run = req.dry_run

        # Recreate discovery agent each run so its HTTP clients are fresh
        self.discovery = JobDiscoveryAgent()

        stats = DailyRunStats(run_date=datetime.utcnow())
        start_time = time.time()

        logger.info("=" * 70)
        logger.info("🚀 JOB APPLICATION PIPELINE STARTING")
        logger.info(f"   Mode     : {'DRY RUN' if dry_run else 'LIVE'}")
        logger.info(f"   Keywords : {keywords}")
        logger.info(f"   Location : {location}")
        logger.info(f"   Max Apps : {max_apps}")
        logger.info("=" * 70)

        # ── Step 0: Initialize tracking ──────────────────────────────────
        await self.tracker.initialize()
        await self.notifier.send_start(keywords, location)

        # ── Step 0.5: Load feedback pre-run context ───────────────────────
        feedback_agent = FeedbackAgent()
        try:
            pre_run_ctx = await feedback_agent.get_pre_run_context()
        except Exception as _fb_err:
            logger.warning(f"  FeedbackAgent pre-run load failed (non-critical): {_fb_err}")
            pre_run_ctx = {"skip_ats_platforms": [], "learned_field_overrides": {}, "blocklisted_companies": []}

        try:
            # ── Step 1: Scrape LinkedIn ───────────────────────────────────
            logger.info("\n📡 STEP 1: Job Discovery")
            raw_jobs = await self.discovery.run(
                keywords=keywords,
                location=location,
                max_results=self.settings.max_jobs_per_run,
            )
            stats.jobs_scraped = len(raw_jobs)

            if not raw_jobs:
                logger.warning("No jobs found. Exiting pipeline.")
                stats.duration_seconds = time.time() - start_time
                await self.notifier.send_completion(stats, feedback_insight=None)
                return RunPipelineResponse(
                    status="completed",
                    message="No jobs found",
                    stats=stats,
                )

            if state.stop_requested:
                logger.info("🛑 Stop requested — aborting after discovery")
                return RunPipelineResponse(status="stopped", message="Stopped by user after discovery", stats=stats)

            # ── Step 2: H1B Scoring ───────────────────────────────────────
            logger.info(f"\n🏢 STEP 2: H1B Scoring ({len(raw_jobs)} jobs)")
            h1b_scored = self.h1b_scorer.score_jobs_batch(raw_jobs)
            h1b_filtered = self.h1b_scorer.filter_by_h1b(h1b_scored)

            # ── Step 3: ATS + Composite Scoring ──────────────────────────
            logger.info(f"\n📊 STEP 3: ATS Scoring + Ranking ({len(h1b_filtered)} jobs)")
            ranked_jobs = self.ats_scorer.score_and_rank(h1b_filtered)
            stats.jobs_filtered = len(ranked_jobs)

            # Log score distribution so filter problems are visible in logs
            if ranked_jobs:
                scores = [j.total_score for j in ranked_jobs]
                logger.info(
                    f"  Score range: min={min(scores):.1f} avg={sum(scores)/len(scores):.1f} "
                    f"max={max(scores):.1f} | threshold={self.settings.min_match_score}"
                )
                below = [j for j in ranked_jobs if j.total_score < self.settings.min_match_score]
                if below:
                    logger.warning(
                        f"  ⚠️  {len(below)}/{len(ranked_jobs)} jobs BELOW threshold "
                        f"(raise min_match_score or lower it in .env / settings.py)"
                    )

            # Apply min match score filter
            qualified = [
                j for j in ranked_jobs
                if j.total_score >= self.settings.min_match_score
            ]
            logger.info(
                f"  ✓ {len(qualified)} jobs above min score threshold "
                f"({self.settings.min_match_score})"
            )

            # Save all scored jobs to discovered_jobs table for dashboard display
            db = ApplicationDB()
            await db.init()
            await db.save_discovered_jobs_batch(ranked_jobs, source="jobright")
            logger.info(f"  ✓ Saved {len(ranked_jobs)} jobs to discovered_jobs table")

            # Dedup against already-applied jobs
            fresh_qualified = [
                j for j in qualified
                if not self.tracker.is_duplicate(j.apply_url)
            ]
            logger.info(f"  ✓ {len(fresh_qualified)} fresh (not previously applied)")

            # Only apply to Greenhouse and Lever — these work without stored account credentials
            SUPPORTED_ATS = ["greenhouse.io", "lever.co"]
            blocklisted_companies = set(pre_run_ctx.get("blocklisted_companies", []))
            supported_jobs = [
                j for j in fresh_qualified
                if any(h in j.apply_url for h in SUPPORTED_ATS)
                and j.company not in blocklisted_companies
            ]
            skipped_jobs = [j for j in fresh_qualified if not any(h in j.apply_url for h in SUPPORTED_ATS)]
            if blocklisted_companies:
                logger.info(f"  🚫 Blocked {len(blocklisted_companies)} companies from feedback history")

            logger.info(
                f"  🎯 {len(supported_jobs)} Greenhouse/Lever jobs | "
                f"{len(skipped_jobs)} other ATS skipped (not supported)"
            )

            # Take top N for this run
            jobs_for_this_run = supported_jobs[:max_apps]
            stats.jobs_scored = len(jobs_for_this_run)

            if not jobs_for_this_run:
                logger.warning(
                    "⚠️  No qualifying jobs after filtering.\n"
                    f"   Scraped={stats.jobs_scraped} | After H1B={len(h1b_filtered)} | "
                    f"After scoring={len(ranked_jobs)} | After threshold={len(qualified)} | "
                    f"After dedup={len(fresh_qualified)}\n"
                    "   Fix: lower MIN_MATCH_SCORE in .env (currently "
                    f"{self.settings.min_match_score}) or check H1B_MIN_SCORE "
                    f"({self.settings.h1b_min_score})"
                )
                stats.duration_seconds = time.time() - start_time
                await self.notifier.send_completion(stats)
                return RunPipelineResponse(
                    status="completed",
                    message=(
                        f"No qualifying jobs — scraped {stats.jobs_scraped}, "
                        f"0 passed min_match_score={self.settings.min_match_score}"
                    ),
                    stats=stats,
                )

            # Top match tracking
            top_job = jobs_for_this_run[0]
            stats.top_match_title = top_job.title
            stats.top_match_company = top_job.company
            stats.top_match_score = top_job.total_score
            stats.avg_match_score = sum(j.total_score for j in jobs_for_this_run) / len(jobs_for_this_run)

            if state.stop_requested:
                logger.info("🛑 Stop requested — aborting before resume tailoring")
                return RunPipelineResponse(status="stopped", message="Stopped by user before resume tailoring", stats=stats)

            # ── Step 4: Resume Tailoring ──────────────────────────────────
            logger.info(f"\n✍️  STEP 4: Resume Tailoring ({len(jobs_for_this_run)} jobs)")
            job_resume_pairs = await self.resume_optimizer.optimize_for_jobs(jobs_for_this_run)
            stats.resume_variants_created = len(job_resume_pairs)

            # Recompute total_score now that LLM has populated ats_score
            for job, _ in job_resume_pairs:
                self.ats_scorer._compute_total(job)

            if state.stop_requested:
                logger.info("🛑 Stop requested — aborting before apply")
                return RunPipelineResponse(status="stopped", message="Stopped by user before applying", stats=stats)

            # ── Step 5: Auto Apply ────────────────────────────────────────
            logger.info(f"\n🖱️  STEP 5: Auto Apply ({len(job_resume_pairs)} jobs) {'[DRY RUN]' if dry_run else ''}")
            apply_agent = AutoApplyAgent(dry_run=dry_run)
            applications = await apply_agent.apply_to_jobs(
                job_resume_pairs=job_resume_pairs,
                max_applications=max_apps,
                learned_overrides=pre_run_ctx.get("learned_field_overrides", {}),
            )
            apply_agent.cleanup()

            # Update discovered_jobs status based on application results
            for app in applications:
                await db.update_discovered_job_status(
                    app.job.job_id,
                    app.status.value,
                )

            # ── Step 6: Track Results ─────────────────────────────────────
            logger.info("\n📋 STEP 6: Tracking Results")
            for app in applications:
                await self.tracker.record_application(app)
                if app.status == ApplicationStatus.APPLIED:
                    stats.applications_succeeded += 1
                elif app.status == ApplicationStatus.FAILED:
                    stats.applications_failed += 1
                    stats.errors.append(f"{app.job.company}: {app.error_message}")
                elif app.status == ApplicationStatus.SKIPPED:
                    stats.applications_skipped += 1

            stats.applications_attempted = len(applications)

            # ── Step 7: Recovery ──────────────────────────────────────────
            logger.info("\n♻️  STEP 7: Recovery Agent")
            await self.recovery.retry_failed()

            # ── Step 7.5: Feedback Analysis ───────────────────────────────
            logger.info("\n🧠 STEP 7.5: Feedback Analysis")
            feedback_insight = None
            try:
                feedback_insight = await feedback_agent.analyze_run(applications, stats)
            except Exception as _fb_err:
                logger.warning(f"  FeedbackAgent analysis failed (non-critical): {_fb_err}")

            # ── Step 8: Notify ────────────────────────────────────────────
            stats.duration_seconds = time.time() - start_time
            await self.tracker.record_daily_stats(stats)

            logger.info("\n📣 STEP 8: Slack Notification")
            await self.notifier.send_completion(stats, feedback_insight=feedback_insight)

            logger.info("=" * 70)
            logger.info(f"✅ PIPELINE COMPLETE in {stats.duration_seconds:.1f}s")
            logger.info(f"   Applied: {stats.applications_succeeded}")
            logger.info(f"   Failed:  {stats.applications_failed}")
            logger.info(f"   Avg Score: {stats.avg_match_score:.1f}")
            logger.info("=" * 70)

            return RunPipelineResponse(
                status="success",
                message=(
                    f"Applied to {stats.applications_succeeded} jobs, "
                    f"{stats.applications_failed} failed"
                ),
                stats=stats,
            )

        except Exception as e:
            import traceback
            stats.duration_seconds = time.time() - start_time
            stats.errors.append(str(e))
            logger.exception(f"❌ Pipeline error: {e}")
            logger.error(f"Full traceback:\n{traceback.format_exc()}")
            await self.notifier.send_error(str(e), "Main pipeline crashed")
            return RunPipelineResponse(
                status="error",
                message=str(e),
                stats=stats,
            )
