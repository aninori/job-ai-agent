"""
Job Discovery Agent
Fetches H1B-verified jobs from JobRight AI (GitHub + website).
No API key, no Apify cost -- completely free.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import List, Set

from loguru import logger

from config.settings import get_settings
from integrations.greenhouse.client import GreenhouseClient
from integrations.jobright.account_client import JobRightAccountClient
from integrations.jobright.client import JobRightClient
from integrations.lever.client import LeverClient
from models.schemas import RawJob
from storage.database import ApplicationDB

# Only these two ATS platforms are supported for automated apply
SUPPORTED_ATS_HOSTS = ["greenhouse.io", "lever.co"]


class JobDiscoveryAgent:
    """
    Responsible for:
    1. Fetching H1B-pre-verified jobs from JobRight AI
    2. Fetching jobs directly from Greenhouse/Lever boards (no bot-detection)
    3. Filtering by recency and deduplicating
    """

    def __init__(self) -> None:
        self.settings = get_settings()
        # Try account-based client first, fall back to anonymous
        self.account_client = JobRightAccountClient()
        self.anonymous_client = JobRightClient()
        self.client = self.account_client  # Will load cookies if available
        self.greenhouse = GreenhouseClient()
        self.lever = LeverClient()
        self.db = ApplicationDB()
        self._using_account = False

    async def run(
        self,
        keywords: List[str] | None = None,
        location: str | None = None,
        max_results: int | None = None,
    ) -> List[RawJob]:
        """
        Main entry point. Returns a list of fresh, unique, keyword-matched jobs.
        All jobs returned are already H1B-verified by JobRight AI.
        """
        keywords = keywords or self.settings.search_keywords_list
        max_results = max_results or self.settings.max_jobs_per_run

        logger.info("=" * 60)
        logger.info("🚀 JOB DISCOVERY AGENT — JobRight AI")
        logger.info(f"   Source   : jobright.ai (GitHub + website)")
        logger.info(f"   Keywords : {keywords}")
        logger.info(f"   Max jobs : {max_results}")
        logger.info("=" * 60)

        # 1. Try account-based client first, fall back to anonymous
        self._using_account = self.account_client.load_cookies()
        if self._using_account:
            valid = await self.account_client.verify_session()
            if not valid:
                self._using_account = False

        if self._using_account:
            self.client = self.account_client
            logger.info("🔐 Using JobRight AI account (authenticated)")
        else:
            self.client = self.anonymous_client
            logger.info("🔓 Using JobRight AI anonymous (GitHub scraping)")

        raw_jobs = await self.client.search_jobs(
            keywords=keywords,
            max_results=max_results,
        )

        # 1b. Direct Greenhouse board scraping — always direct apply URLs, no login/CAPTCHA
        try:
            gh_jobs = await self.greenhouse.search_jobs(
                keywords=keywords,
                max_results=self.settings.max_jobs_per_run // 2,
            )
            logger.info(f"🌿 Greenhouse direct: {len(gh_jobs)} jobs")
            raw_jobs.extend(gh_jobs)
        except Exception as e:
            logger.warning(f"⚠️  Greenhouse scraping failed: {e}")

        # 1c. Direct Lever board scraping — always direct apply URLs, no login/CAPTCHA
        try:
            lv_jobs = await self.lever.search_jobs(
                keywords=keywords,
                max_results=self.settings.max_jobs_per_run // 2,
            )
            logger.info(f"🔧 Lever direct: {len(lv_jobs)} jobs")
            raw_jobs.extend(lv_jobs)
        except Exception as e:
            logger.warning(f"⚠️  Lever scraping failed: {e}")

        # NOTE: JobSpy (Indeed/LinkedIn/Glassdoor) and Wellfound are intentionally disabled.
        # They produce LinkedIn/Indeed URLs that require login or CAPTCHA to apply.
        # Only Greenhouse and Lever support fully automated apply without credentials.

        # 2. Keep only jobs with direct Greenhouse or Lever apply URLs.
        #    Drops LinkedIn, Indeed, company-website, and unresolvable jobright.ai links.
        supported_jobs = [
            j for j in raw_jobs
            if any(host in (j.apply_url or "") for host in SUPPORTED_ATS_HOSTS)
        ]
        dropped = len(raw_jobs) - len(supported_jobs)
        logger.info(
            f"🎯 ATS filter: kept {len(supported_jobs)} Greenhouse/Lever jobs, "
            f"dropped {dropped} (LinkedIn/Indeed/other)"
        )

        # 3. Filter by recency
        jobs_after_recency = self._filter_by_recency(supported_jobs)
        logger.info(f"📅 After recency filter  : {len(jobs_after_recency)} jobs")

        # 4. Exclude already-applied jobs
        applied_ids: Set[str] = await self.db.get_applied_job_ids()
        applied_urls: Set[str] = await self.db.get_applied_urls()
        fresh_jobs = [
            j for j in jobs_after_recency
            if j.job_id not in applied_ids and j.apply_url not in applied_urls
        ]
        logger.info(f"🔁 After dedup filter    : {len(fresh_jobs)} new jobs")

        if not self._using_account:
            await self.anonymous_client.close()
        else:
            await self.account_client.close()
        await self.greenhouse.close()
        await self.lever.close()
        logger.info("✅ Job Discovery complete.")
        return fresh_jobs

    def _filter_by_recency(self, jobs: List[RawJob]) -> List[RawJob]:
        """Keep only jobs posted within the configured window.
        Jobs with no date are kept (GitHub data is refreshed daily so all are recent)."""
        cutoff = datetime.now(tz=timezone.utc) - timedelta(
            hours=self.settings.posted_within_hours
        )
        fresh = []
        for job in jobs:
            if job.posted_at is None:
                # GitHub jobs have no timestamp but are fresh by definition
                fresh.append(job)
            else:
                posted = job.posted_at
                if posted.tzinfo is None:
                    posted = posted.replace(tzinfo=timezone.utc)
                if posted >= cutoff:
                    fresh.append(job)
        return fresh
