"""
Recovery Agent — retries failed applications with exponential backoff.
"""
from __future__ import annotations

import asyncio
from typing import List

import aiosqlite
from loguru import logger

from config.settings import get_settings
from models.schemas import ApplicationStatus, JobApplication
from storage.database import ApplicationDB


class RecoveryAgent:
    """
    Scans the database for failed applications and retries them.
    Respects max_retries and backoff settings.
    """

    def __init__(self) -> None:
        self.settings = get_settings()
        self.db = ApplicationDB()

    async def retry_failed(self) -> int:
        """
        Retry all failed applications. Returns count of recovered applications.
        """
        failed_rows = await self.db.get_failed_for_retry()

        if not failed_rows:
            logger.info("♻️  Recovery Agent: no failed applications to retry")
            return 0

        logger.info(f"♻️  Recovery Agent: found {len(failed_rows)} applications to retry")
        recovered = 0

        for row in failed_rows:
            # Column order: id(0) job_id(1) company(2) job_title(3) apply_url(4)
            #   total_score(5) h1b_score(6) ats_score(7) status(8) applied_at(9)
            #   resume_variant_id(10) error_message(11) retry_count(12) notes(13)
            app_id = row[0]
            apply_url = row[4]
            retry_count = int(row[12]) if len(row) > 12 and row[12] is not None else 0

            try:
                logger.info(f"  Retrying: {row[2]} - {row[3]} (attempt {retry_count + 1})")

                # Exponential backoff
                wait_time = self.settings.retry_backoff ** retry_count
                await asyncio.sleep(min(wait_time, 30))

                # In a full implementation this would re-invoke AutoApplyAgent.
                # For now, mark for manual review if max retries exceeded.
                if retry_count >= self.settings.max_retries:
                    logger.warning(f"  Max retries exceeded for {apply_url}")
                    async with aiosqlite.connect(self.db.db_path) as db:
                        await db.execute(
                            "UPDATE applications SET status=?, notes=? WHERE id=?",
                            (ApplicationStatus.FAILED.value, "Max retries exceeded", app_id),
                        )
                        await db.commit()
                else:
                    recovered += 1
                    logger.info(f"  Queued for retry")

            except Exception as e:
                logger.error(f"  Recovery error: {e}")

        logger.info(f"♻️  Recovery complete: {recovered} applications queued")
        return recovered
