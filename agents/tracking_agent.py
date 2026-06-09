"""
Tracking Agent — logs applications to Google Sheets and local DB.
"""
from __future__ import annotations

from typing import List

from loguru import logger

from integrations.google.sheets import GoogleSheetsTracker
from models.schemas import ApplicationStatus, DailyRunStats, JobApplication
from storage.database import ApplicationDB


class TrackingAgent:
    """
    Responsible for:
    1. Persisting application records to local SQLite
    2. Syncing to Google Sheets
    3. Deduplication guard
    """

    def __init__(self) -> None:
        self.sheets = GoogleSheetsTracker()
        self.db = ApplicationDB()
        self._applied_urls: set[str] | None = None

    async def initialize(self) -> None:
        """Call once at pipeline start to load dedup state."""
        await self.db.init()
        try:
            self.sheets.ensure_sheets()
            self._applied_urls = self.sheets.get_applied_urls()
            logger.info(f"📋 Tracking initialized: {len(self._applied_urls)} previously applied URLs loaded")
        except Exception as e:
            logger.warning(f"⚠️  Google Sheets not available: {e}. Using local DB only.")
            self._applied_urls = await self.db.get_applied_urls()

    def is_duplicate(self, apply_url: str) -> bool:
        """Return True if this URL was already applied to."""
        if self._applied_urls is None:
            return False
        return apply_url.strip() in self._applied_urls

    async def record_application(self, application: JobApplication) -> None:
        """Record a successful or attempted application."""
        # Local DB
        await self.db.save_application(application)

        # Google Sheets
        try:
            if application.status == ApplicationStatus.APPLIED:
                self.sheets.log_application(application)
                if self._applied_urls is not None:
                    self._applied_urls.add(application.job.apply_url)
            elif application.status == ApplicationStatus.FAILED:
                self.sheets.log_failure(application)
        except Exception as e:
            logger.warning(f"⚠️  Sheets logging failed: {e}")

    async def record_daily_stats(self, stats: DailyRunStats) -> None:
        """Write daily metrics row to Sheets and local DB."""
        await self.db.save_daily_stats(stats)
        try:
            self.sheets.log_daily_metrics(stats)
        except Exception as e:
            logger.warning(f"⚠️  Sheets metrics failed: {e}")
