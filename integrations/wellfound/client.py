"""
Wellfound (AngelList) Job Scraper
Startup jobs — low bot protection, H1B-friendly, no API key needed.
Parses Next.js __NEXT_DATA__ JSON embedded in the jobs search page.
"""
from __future__ import annotations

import asyncio
import json
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import httpx
from loguru import logger

from models.schemas import RawJob, WorkMode


WELLFOUND_SEARCH = "https://wellfound.com/jobs"
WELLFOUND_ROLE_BASE = "https://wellfound.com/role/l"

ROLE_SLUGS = [
    "data-engineer",
    "software-engineer",
    "machine-learning-engineer",
    "data-scientist",
    "backend-engineer",
    "full-stack-engineer",
]


class WellfoundClient:
    """
    Fetches startup job listings from Wellfound.
    Uses the embedded __NEXT_DATA__ JSON — no API key required.
    """

    def __init__(self) -> None:
        self._http = httpx.AsyncClient(
            timeout=30.0,
            follow_redirects=True,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/120.0.0.0 Safari/537.36"
                ),
                "Accept-Language": "en-US,en;q=0.9",
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            },
        )

    async def close(self) -> None:
        await self._http.aclose()

    async def search_jobs(
        self,
        keywords: List[str],
        max_results: int = 50,
    ) -> List[RawJob]:
        """
        Search Wellfound for startup jobs matching keywords.
        Returns RawJob objects — all startups tend to sponsor H1B.
        """
        all_jobs: List[RawJob] = []
        seen_ids: set[str] = set()

        # Map keywords to Wellfound role slugs
        target_slugs = self._keywords_to_slugs(keywords)

        for slug in target_slugs:
            if len(all_jobs) >= max_results:
                break
            url = f"{WELLFOUND_ROLE_BASE}/{slug}"
            jobs = await self._fetch_role_page(url, slug)
            for job in jobs:
                if job.job_id not in seen_ids:
                    seen_ids.add(job.job_id)
                    all_jobs.append(job)
            await asyncio.sleep(1.5)

        logger.info(f"  Wellfound: {len(all_jobs)} startup jobs found")
        return all_jobs[:max_results]

    # ─────────────────────────────────────────
    # Fetching
    # ─────────────────────────────────────────

    async def _fetch_role_page(self, url: str, slug: str) -> List[RawJob]:
        try:
            resp = await self._http.get(url)
            if resp.status_code != 200:
                logger.debug(f"  Wellfound [{slug}]: HTTP {resp.status_code}")
                return []
            return self._parse_next_data(resp.text)
        except Exception as e:
            logger.debug(f"  Wellfound [{slug}] error: {e}")
            return []

    # ─────────────────────────────────────────
    # Parsing
    # ─────────────────────────────────────────

    def _parse_next_data(self, html: str) -> List[RawJob]:
        """Extract jobs from Next.js __NEXT_DATA__ embedded JSON."""
        match = re.search(
            r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>',
            html,
            re.DOTALL,
        )
        if not match:
            return self._parse_html_fallback(html)

        try:
            data = json.loads(match.group(1))
            return self._extract_jobs_from_next_data(data)
        except Exception as e:
            logger.debug(f"  Wellfound __NEXT_DATA__ parse error: {e}")
            return self._parse_html_fallback(html)

    def _extract_jobs_from_next_data(self, data: Dict[str, Any]) -> List[RawJob]:
        """Walk the Next.js page props tree to find job listings."""
        jobs: List[RawJob] = []

        # Try common paths where Wellfound embeds job listings
        candidates: List[Any] = []
        try:
            props = data.get("props", {}).get("pageProps", {})
            # Wellfound stores jobs in various nested keys depending on page type
            for key in ("jobs", "jobListings", "startupRoles", "results", "data"):
                if key in props:
                    val = props[key]
                    if isinstance(val, list):
                        candidates.extend(val)
                    elif isinstance(val, dict):
                        candidates.append(val)
        except Exception:
            pass

        for item in candidates:
            job = self._item_to_raw_job(item)
            if job:
                jobs.append(job)

        return jobs

    def _item_to_raw_job(self, item: Any) -> Optional[RawJob]:
        """Convert a Wellfound job dict to RawJob."""
        if not isinstance(item, dict):
            return None
        try:
            # Wellfound field names vary; try common variants
            title = (
                item.get("title") or item.get("jobTitle") or
                item.get("role", {}).get("title", "") if isinstance(item.get("role"), dict) else ""
            )
            startup = item.get("startup") or item.get("company") or {}
            company = (
                startup.get("name", "") if isinstance(startup, dict)
                else str(startup)
            )
            location = item.get("locationNames") or item.get("location") or "United States"
            if isinstance(location, list):
                location = ", ".join(location)

            slug = item.get("slug") or item.get("id") or ""
            apply_url = (
                item.get("applyUrl") or item.get("apply_url") or
                f"https://wellfound.com/jobs/{slug}"
            )
            description = item.get("description") or item.get("jobDescription") or ""
            if isinstance(description, dict):
                description = description.get("text", "") or str(description)

            job_id = str(item.get("id") or re.sub(r"[^\w]", "", apply_url)[-40:])

            if not (title and company):
                return None

            return RawJob(
                job_id=f"wf_{job_id}",
                title=title,
                company=company,
                location=str(location),
                description=str(description)[:2000],
                apply_url=apply_url,
                easy_apply=False,
                posted_at=self._parse_date(item.get("createdAt") or item.get("postedAt")),
                salary_min=self._safe_int(item.get("salaryMin") or item.get("minSalary")),
                salary_max=self._safe_int(item.get("salaryMax") or item.get("maxSalary")),
                work_mode=self._parse_work_mode(
                    item.get("remote", "") or item.get("workMode", "") or str(location)
                ),
            )
        except Exception:
            return None

    def _parse_html_fallback(self, html: str) -> List[RawJob]:
        """Last-resort: extract job URLs from anchor tags."""
        jobs: List[RawJob] = []
        links = re.findall(r'href="(https://wellfound\.com/jobs/[^"]+)"', html)
        for link in links[:20]:
            job_id = link.rstrip("/").split("/")[-1]
            jobs.append(RawJob(
                job_id=f"wf_{job_id}",
                title="See Wellfound listing",
                company="Startup",
                location="United States",
                description="Startup job via Wellfound. H1B sponsorship common.",
                apply_url=link,
                easy_apply=False,
                work_mode=WorkMode.UNKNOWN,
            ))
        return jobs

    # ─────────────────────────────────────────
    # Helpers
    # ─────────────────────────────────────────

    @staticmethod
    def _keywords_to_slugs(keywords: List[str]) -> List[str]:
        """Map search keywords to Wellfound role URL slugs."""
        mapping = {
            "data engineer": "data-engineer",
            "software engineer": "software-engineer",
            "ml engineer": "machine-learning-engineer",
            "machine learning": "machine-learning-engineer",
            "mlops": "machine-learning-engineer",
            "data scientist": "data-scientist",
            "ai engineer": "machine-learning-engineer",
            "analytics engineer": "data-engineer",
            "data platform": "data-engineer",
            "backend": "backend-engineer",
        }
        slugs: List[str] = []
        for kw in keywords:
            kw_lower = kw.lower()
            for key, slug in mapping.items():
                if key in kw_lower and slug not in slugs:
                    slugs.append(slug)
        return slugs or ["software-engineer"]

    @staticmethod
    def _parse_date(value: Any) -> Optional[datetime]:
        if not value:
            return None
        try:
            if isinstance(value, (int, float)):
                return datetime.fromtimestamp(value / 1000, tz=timezone.utc)
            return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except Exception:
            return None

    @staticmethod
    def _safe_int(value: Any) -> Optional[int]:
        try:
            return int(float(str(value))) if value else None
        except Exception:
            return None

    @staticmethod
    def _parse_work_mode(text: str) -> WorkMode:
        t = str(text).lower()
        if "remote" in t or t == "true":
            return WorkMode.REMOTE
        if "hybrid" in t:
            return WorkMode.HYBRID
        if "onsite" in t or "on-site" in t:
            return WorkMode.ONSITE
        return WorkMode.UNKNOWN
