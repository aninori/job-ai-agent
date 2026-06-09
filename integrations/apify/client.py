"""
Apify integration for LinkedIn job scraping.
Uses the LinkedIn Jobs Scraper actor with anti-bot rotation.
"""
from __future__ import annotations

import asyncio
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import httpx
from loguru import logger
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from config.settings import get_settings
from models.schemas import RawJob, WorkMode


class ApifyLinkedInScraper:
    """
    Wraps the Apify LinkedIn Jobs Scraper actor.
    Handles authentication, pagination, and result normalization.
    """

    BASE_URL = "https://api.apify.com/v2"

    def __init__(self) -> None:
        self.settings = get_settings()
        self.token = self.settings.apify_api_token
        self.actor_id = self.settings.apify_linkedin_actor_id
        self.client = httpx.AsyncClient(timeout=120.0)

    async def close(self) -> None:
        await self.client.aclose()

    # ─────────────────────────────────────────
    # Public Interface
    # ─────────────────────────────────────────

    async def search_jobs(
        self,
        keywords: List[str],
        location: str = "United States",
        posted_within_hours: int = 48,
        max_results: int = 100,
        easy_apply_only: bool = True,
        remote_only: bool = False,
    ) -> List[RawJob]:
        """
        Search LinkedIn for jobs matching the given keywords.
        Returns normalized RawJob objects.
        """
        all_jobs: List[RawJob] = []

        for keyword in keywords:
            logger.info(f"🔍 Searching LinkedIn for: '{keyword}' in {location}")
            try:
                raw = await self._run_actor(
                    keyword=keyword,
                    location=location,
                    posted_within_hours=posted_within_hours,
                    max_results=max_results // len(keywords),
                    easy_apply_only=easy_apply_only,
                    remote_only=remote_only,
                )
                jobs = self._normalize_jobs(raw, keyword)
                logger.info(f"  → Found {len(jobs)} jobs for '{keyword}'")
                all_jobs.extend(jobs)
                await asyncio.sleep(self.settings.apify_rate_limit_delay)
            except Exception as e:
                logger.error(f"  ✗ Apify error for '{keyword}': {e}")

        # Deduplicate by job_id
        seen: set[str] = set()
        unique_jobs: List[RawJob] = []
        for job in all_jobs:
            if job.job_id not in seen:
                seen.add(job.job_id)
                unique_jobs.append(job)

        logger.info(f"✅ Total unique jobs scraped: {len(unique_jobs)}")
        return unique_jobs

    # ─────────────────────────────────────────
    # Actor Execution
    # ─────────────────────────────────────────

    @retry(
        retry=retry_if_exception_type(httpx.HTTPError),
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=4, max=30),
    )
    async def _run_actor(
        self,
        keyword: str,
        location: str,
        posted_within_hours: int,
        max_results: int,
        easy_apply_only: bool,
        remote_only: bool,
    ) -> List[Dict[str, Any]]:
        """Start an Apify actor run and wait for completion."""

        # Build actor input
        actor_input = {
            "queries": keyword,
            "location": location,
            "count": min(max_results, 50),
            "proxy": {"useApifyProxy": True, "apifyProxyGroups": ["RESIDENTIAL"]},
            "filterByPostedDate": self._hours_to_linkedin_filter(posted_within_hours),
        }
        if easy_apply_only:
            actor_input["filterByEasyApply"] = True
        if remote_only:
            actor_input["filterByRemote"] = True

        # Start actor run
        run_resp = await self.client.post(
            f"{self.BASE_URL}/acts/{self.actor_id}/runs",
            params={"token": self.token},
            json=actor_input,
        )
        run_resp.raise_for_status()
        run_id = run_resp.json()["data"]["id"]
        logger.debug(f"  Actor run started: {run_id}")

        # Poll for completion
        return await self._poll_run(run_id)

    async def _poll_run(
        self, run_id: str, timeout_seconds: int = 300
    ) -> List[Dict[str, Any]]:
        """Poll an actor run until finished, then return dataset items."""
        start = time.time()
        while time.time() - start < timeout_seconds:
            resp = await self.client.get(
                f"{self.BASE_URL}/actor-runs/{run_id}",
                params={"token": self.token},
            )
            resp.raise_for_status()
            status = resp.json()["data"]["status"]

            if status == "SUCCEEDED":
                dataset_id = resp.json()["data"]["defaultDatasetId"]
                return await self._fetch_dataset(dataset_id)
            elif status in ("FAILED", "ABORTED", "TIMED-OUT"):
                raise RuntimeError(f"Apify actor run {run_id} ended with status: {status}")

            await asyncio.sleep(5)

        raise TimeoutError(f"Apify actor run {run_id} timed out after {timeout_seconds}s")

    async def _fetch_dataset(self, dataset_id: str) -> List[Dict[str, Any]]:
        """Download all items from an Apify dataset."""
        resp = await self.client.get(
            f"{self.BASE_URL}/datasets/{dataset_id}/items",
            params={"token": self.token, "format": "json", "clean": "true"},
        )
        resp.raise_for_status()
        return resp.json()

    # ─────────────────────────────────────────
    # Normalization
    # ─────────────────────────────────────────

    def _normalize_jobs(
        self, raw_items: List[Dict[str, Any]], search_keyword: str
    ) -> List[RawJob]:
        """Convert raw Apify actor output into RawJob objects."""
        jobs: List[RawJob] = []
        for item in raw_items:
            try:
                job = RawJob(
                    job_id=str(item.get("jobId") or item.get("id", "")),
                    title=item.get("title", ""),
                    company=item.get("companyName", ""),
                    company_url=item.get("companyUrl"),
                    location=item.get("location", ""),
                    description=item.get("description", ""),
                    apply_url=item.get("applyUrl") or item.get("url", ""),
                    easy_apply=bool(item.get("easyApply", False)),
                    posted_at=self._parse_date(item.get("postedAt")),
                    salary_min=self._safe_int(item.get("salaryMin")),
                    salary_max=self._safe_int(item.get("salaryMax")),
                    work_mode=self._parse_work_mode(item),
                )
                if job.job_id and job.title and job.company:
                    jobs.append(job)
            except Exception as e:
                logger.debug(f"  Skipping malformed job item: {e}")
        return jobs

    @staticmethod
    def _parse_date(value: Any) -> Optional[datetime]:
        if not value:
            return None
        if isinstance(value, datetime):
            return value
        try:
            return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except Exception:
            return None

    @staticmethod
    def _safe_int(value: Any) -> Optional[int]:
        try:
            return int(float(str(value).replace(",", "").replace("$", "")))
        except Exception:
            return None

    @staticmethod
    def _parse_work_mode(item: Dict[str, Any]) -> WorkMode:
        text = " ".join([
            str(item.get("workType", "")),
            str(item.get("workplaceType", "")),
            str(item.get("location", "")),
        ]).lower()
        if "remote" in text:
            return WorkMode.REMOTE
        if "hybrid" in text:
            return WorkMode.HYBRID
        if "onsite" in text or "on-site" in text or "on site" in text:
            return WorkMode.ONSITE
        return WorkMode.UNKNOWN

    @staticmethod
    def _hours_to_linkedin_filter(hours: int) -> str:
        """Convert hours into LinkedIn's date filter value."""
        if hours <= 24:
            return "past-24h"
        if hours <= 72:
            return "past-week"
        return "past-month"
