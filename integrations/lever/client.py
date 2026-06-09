"""
Lever Job Board Scraper
=======================
Fetches jobs directly from companies' public Lever boards.
No login, no auth — Lever has a free public JSON API.
API: https://api.lever.co/v0/postings/{company}?mode=json

We query a curated list of H1B-friendly companies known to use Lever.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import List, Optional

import httpx
from loguru import logger

from models.schemas import RawJob, WorkMode


LEVER_COMPANIES = [
    "netflix", "reddit", "lyft", "coinbase", "robinhood", "braintree",
    "aurora", "nuro", "cruise", "zoox", "waymo",
    "duolingo", "canva", "airtable", "asana", "monday",
    "hashicorp", "cockroachdb", "yugabyte", "supabase",
    "weights-biases", "hugging-face", "comet-ml",
    "numerable", "hex", "metaplane", "monte-carlo-data",
    "turntable", "preset", "lightdash",
]


class LeverClient:
    """Fetches jobs from Lever public boards for known companies."""

    BASE_URL = "https://api.lever.co/v0/postings/{company}"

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
        """Fetch and filter jobs from all configured Lever companies."""
        import asyncio

        all_jobs: List[RawJob] = []
        kw_lower = [k.lower() for k in keywords]

        tasks = [self._fetch_company(company) for company in LEVER_COMPANIES]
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

        logger.info(f"🔧 Lever: {len(all_jobs)} matching jobs")
        return all_jobs

    async def _fetch_company(self, company: str) -> List[RawJob]:
        """Fetch all open jobs from one company's Lever board."""
        url = self.BASE_URL.format(company=company)
        try:
            resp = await self.http.get(url, params={"mode": "json"})
            if resp.status_code != 200:
                return []
            jobs_data = resp.json()
            if not isinstance(jobs_data, list):
                return []
            return [j for j in (self._parse_job(jd, company) for jd in jobs_data) if j]
        except Exception:
            return []

    def _parse_job(self, data: dict, company: str) -> Optional[RawJob]:
        try:
            title = data.get("text", "").strip()
            if not title:
                return None

            job_id_lv = data.get("id", "")
            apply_url = data.get("hostedUrl", "") or f"https://jobs.lever.co/{company}/{job_id_lv}"

            categories = data.get("categories", {}) or {}
            location = categories.get("location", "United States") or "United States"
            commitment = categories.get("commitment", "")
            team = categories.get("team", "")

            # Description from plain text or lists
            desc_parts = []
            for section in (data.get("lists") or []):
                desc_parts.append(section.get("text", ""))
                for item in (section.get("content") or "").split("<li>"):
                    clean = re.sub(r"<[^>]+>", "", item).strip()
                    if clean:
                        desc_parts.append(f"• {clean}")
            description = " ".join(desc_parts)[:3000] or f"{title} at {company.title()}."

            # Date
            created_ms = data.get("createdAt", 0)
            posted_at: Optional[datetime] = None
            if created_ms:
                try:
                    posted_at = datetime.fromtimestamp(created_ms / 1000, tz=timezone.utc)
                except Exception:
                    pass

            loc_lower = (location + commitment).lower()
            if "remote" in loc_lower:
                work_mode = WorkMode.REMOTE
            elif "hybrid" in loc_lower:
                work_mode = WorkMode.HYBRID
            else:
                work_mode = WorkMode.ONSITE

            return RawJob(
                job_id=f"lv_{job_id_lv}" if job_id_lv else re.sub(r"[^\w]", "", apply_url)[-40:],
                title=title,
                company=company.replace("-", " ").title(),
                location=location,
                description=description,
                apply_url=apply_url,
                easy_apply=False,
                posted_at=posted_at,
                work_mode=work_mode,
                source="lever",
            )
        except Exception:
            return None
