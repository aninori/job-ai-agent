"""
Auto Apply Agent
=================
Submits job applications using real browser automation (Playwright).
In dry_run=True mode it logs intent but does NOT open a browser or submit anything.
In dry_run=False (LIVE) mode it opens Chromium, fills forms, and submits.
"""
from __future__ import annotations

import asyncio
import random
from datetime import datetime
from typing import List, Optional, Tuple

from loguru import logger

import state
from agents.playwright_apply_agent import PlaywrightApplyAgent
from config.settings import get_settings
from models.schemas import ApplicationStatus, JobApplication, ResumeVariant, ScoredJob


class AutoApplyAgent:
    """
    Orchestrates applications for a batch of (job, resume_variant) pairs.
    Delegates all browser work to PlaywrightApplyAgent.
    """

    def __init__(self, dry_run: bool = False) -> None:
        self.settings = get_settings()
        self.dry_run = dry_run
        self._playwright_agent = PlaywrightApplyAgent()

    async def apply_to_jobs(
        self,
        job_resume_pairs: List[Tuple[ScoredJob, ResumeVariant]],
        max_applications: int | None = None,
        learned_overrides: Optional[dict] = None,
    ) -> List[JobApplication]:
        """
        Apply to each (job, resume_variant) pair up to max_applications.
        Returns a list of JobApplication records with status/notes.
        """
        max_applications = max_applications or self.settings.daily_application_target
        applications: List[JobApplication] = []
        applied_count = 0

        mode_tag = "[DRY RUN - no browser]" if self.dry_run else "[LIVE - Playwright]"
        logger.info(f"🖱️  AutoApplyAgent starting {mode_tag} | target={max_applications}")

        for job, variant in job_resume_pairs:
            if applied_count >= max_applications:
                logger.info(f"🎯 Daily target reached ({max_applications})")
                break
            if state.stop_requested:
                logger.info("🛑 Stop requested — halting apply loop")
                break

            logger.info(
                f"  → {job.title} @ {job.company}  "
                f"[score={job.total_score:.1f}] [source={job.source}] {mode_tag}"
            )

            application = JobApplication(job=job, resume_variant_id=variant.id)

            try:
                if self.dry_run:
                    # ── DRY RUN: log only, no browser ──────────────────────
                    await asyncio.sleep(0.3)
                    application.status = ApplicationStatus.APPLIED
                    application.applied_at = datetime.utcnow()
                    application.notes = (
                        f"DRY RUN — would apply via Playwright to {job.apply_url}"
                    )
                else:
                    # ── LIVE: real Playwright automation ───────────────────
                    await self._playwright_agent.apply(
                        job=job,
                        variant=variant,
                        application=application,
                        learned_overrides=learned_overrides,
                    )

                if application.status == ApplicationStatus.APPLIED:
                    applied_count += 1
                    logger.info(
                        f"    ✅ {'[DRY RUN] ' if self.dry_run else ''}Applied "
                        f"({applied_count}/{max_applications}) | {job.company}"
                    )

            except Exception as e:
                application.status = ApplicationStatus.FAILED
                application.error_message = str(e)
                logger.warning(f"    ✗ Failed [{job.company}]: {e}")

            applications.append(application)

            # Polite delay between applications (anti-bot + rate limiting)
            delay = random.uniform(
                self.settings.request_delay,
                self.settings.request_delay * 2.5,
            )
            await asyncio.sleep(delay)

        succeeded = sum(1 for a in applications if a.status == ApplicationStatus.APPLIED)
        failed    = sum(1 for a in applications if a.status == ApplicationStatus.FAILED)
        skipped   = sum(1 for a in applications if a.status == ApplicationStatus.SKIPPED)
        logger.info(
            f"✅ Apply batch done: {succeeded} applied | {failed} failed | {skipped} skipped"
        )
        return applications

    def cleanup(self) -> None:
        """No persistent browser to clean up (Playwright opens/closes per job)."""
        pass
