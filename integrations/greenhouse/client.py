"""
Greenhouse Job Board Scraper
============================
Fetches jobs directly from companies' public Greenhouse boards.
No login, no auth — Greenhouse has a public JSON API per company.
API: https://api.greenhouse.io/v1/boards/{company}/jobs?content=true

We query a curated list of H1B-friendly tech companies known to use Greenhouse.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import List, Optional

import httpx
from loguru import logger

from models.schemas import RawJob, WorkMode


# H1B-friendly tech companies using Greenhouse
# Add more here — full list at https://boards.greenhouse.io/{company}
GREENHOUSE_COMPANIES = [
    "anthropic", "scale", "openai", "cohere", "databricks", "snowflake",
    "figma", "notion", "stripe", "twilio", "cloudflare", "datadog",
    "confluent", "airbyte", "dbtlabs", "fivetran", "hightouch",
    "palantir", "ridgeline", "watershed", "ramp", "brex", "plaid",
    "benchling", "recursion", "tempus", "flatiron", "verily",
    "modal", "anyscale", "together-ai", "mistral", "imbue",
    "huggingface", "replit", "codeium", "cursor",
]

KEYWORDS = [
    "data engineer", "ai engineer", "machine learning", "mlops",
    "analytics engineer", "data scientist", "data platform",
    "llm", "generative ai", "software engineer",
]


class GreenhouseClient:
    """Fetches jobs from Greenhouse public boards for known companies."""

    BASE_URL = "https://api.greenhouse.io/v1/boards/{company}/jobs"

    def __init__(self) -> None:
        self.http = httpx.AsyncClient(
            timeout=15.0,
            headers={"User-Agent": "Mozilla/5.0 (compatible; JobAgent/1.0)"},
        )

    async def close(self) -> None:
        await self.http.aclose()

    async def search_jobs(
        self,
        keywords: List[str],
        max_results: int = 100,
    ) -> List[RawJob]:
        """Fetch and filter jobs from all configured Greenhouse companies."""
        import asyncio

        all_jobs: List[RawJob] = []
        kw_lower = [k.lower() for k in keywords]

        # Fetch all companies concurrently
        tasks = [self._fetch_company(company) for company in GREENHOUSE_COMPANIES]
        results = await asyncio.gather(*tasks, return_exceptions=True)

        for result in results:
            if isinstance(result, Exception):
                continue
            for job in result:
                title_lower = job.title.lower()
                if any(kw in title_lower for kw in kw_lower):
                    all_jobs.append(job)
                    if len(all_jobs) >= max_results:
                        break
            if len(all_jobs) >= max_results:
                break

        logger.info(f"🌿 Greenhouse: {len(all_jobs)} matching jobs")
        return all_jobs

    async def _fetch_company(self, company: str) -> List[RawJob]:
        """Fetch all open jobs from one company's Greenhouse board."""
        url = self.BASE_URL.format(company=company)
        try:
            resp = await self.http.get(url, params={"content": "true"})
            if resp.status_code != 200:
                return []
            data = resp.json()
            jobs_data = data.get("jobs", [])
            return [j for j in (self._parse_job(jd, company) for jd in jobs_data) if j]
        except Exception:
            return []

    def _parse_job(self, data: dict, company: str) -> Optional[RawJob]:
        try:
            title = data.get("title", "").strip()
            if not title:
                return None

            job_id_gh = str(data.get("id", ""))
            apply_url = data.get("absolute_url", "")
            if not apply_url:
                apply_url = f"https://boards.greenhouse.io/{company}/jobs/{job_id_gh}"

            # Location
            offices = data.get("offices", []) or data.get("location", {})
            if isinstance(offices, list) and offices:
                location = offices[0].get("name", "United States")
            elif isinstance(offices, dict):
                location = offices.get("name", "United States")
            else:
                location = "United States"

            # Description
            content = data.get("content", "") or ""
            description = re.sub(r"<[^>]+>", " ", content).strip()[:3000]
            if not description:
                description = f"{title} at {company.title()}."

            # Date posted
            posted_raw = data.get("updated_at") or data.get("created_at") or ""
            posted_at: Optional[datetime] = None
            if posted_raw:
                try:
                    posted_at = datetime.fromisoformat(
                        posted_raw.replace("Z", "+00:00")
                    )
                except Exception:
                    pass

            # Work mode from location/title
            loc_lower = location.lower() + title.lower()
            if "remote" in loc_lower:
                work_mode = WorkMode.REMOTE
            elif "hybrid" in loc_lower:
                work_mode = WorkMode.HYBRID
            else:
                work_mode = WorkMode.ONSITE

            job_id = f"gh_{job_id_gh}" if job_id_gh else re.sub(r"[^\w]", "", apply_url)[-40:]

            return RawJob(
                job_id=job_id,
                title=title,
                company=company.replace("-", " ").title(),
                location=location,
                description=description,
                apply_url=apply_url,
                easy_apply=False,
                posted_at=posted_at,
                work_mode=work_mode,
                source="greenhouse",
            )
        except Exception:
            return None
