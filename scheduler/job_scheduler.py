"""
APScheduler-based job scheduler.
Triggers the pipeline daily at a configured time.
"""
from __future__ import annotations

import asyncio
from datetime import datetime

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from loguru import logger

from config.settings import get_settings
from models.schemas import RunPipelineRequest
from workflows.pipeline import JobApplicationPipeline


class JobAgentScheduler:
    """Wraps APScheduler to run the pipeline on a cron schedule."""

    def __init__(self) -> None:
        self.settings = get_settings()
        self.scheduler = AsyncIOScheduler()
        self.pipeline = JobApplicationPipeline()

    def start(self) -> None:
        """Register the job and start the scheduler."""
        cron_parts = self.settings.scheduler_cron.split()
        trigger = CronTrigger(
            minute=cron_parts[0],
            hour=cron_parts[1],
            day=cron_parts[2],
            month=cron_parts[3],
            day_of_week=cron_parts[4],
        )
        self.scheduler.add_job(
            self._run_pipeline,
            trigger=trigger,
            id="daily_job_agent",
            name="Daily Job Application Pipeline",
            replace_existing=True,
            misfire_grace_time=3600,  # Allow 1 hour late start
        )
        self.scheduler.start()
        logger.info(f"⏰ Scheduler started — cron: '{self.settings.scheduler_cron}'")
        logger.info(f"   Next run: {self.scheduler.get_job('daily_job_agent').next_run_time}")

    def stop(self) -> None:
        self.scheduler.shutdown(wait=False)
        logger.info("⏹️  Scheduler stopped")

    async def _run_pipeline(self) -> None:
        """Callback executed by the scheduler."""
        logger.info(f"⏰ Scheduled pipeline triggered at {datetime.utcnow().isoformat()}")
        request = RunPipelineRequest()
        await self.pipeline.run(request)

    async def run_now(self, dry_run: bool = False) -> None:
        """Manually trigger the pipeline immediately (for testing)."""
        logger.info(f"▶️  Manual pipeline trigger {'[DRY RUN]' if dry_run else ''}")
        request = RunPipelineRequest(dry_run=dry_run)
        await self.pipeline.run(request)
