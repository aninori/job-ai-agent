"""
JobSpy Integration — Real job board scraping.
Scrapes Indeed, LinkedIn, Glassdoor, ZipRecruiter, Google Jobs
using python-jobspy (no API keys required).
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import List, Optional

from loguru import logger

from config.settings import get_settings
from models.schemas import RawJob, WorkMode


class JobSpyClient:
    """
    Scrapes job listings from multiple boards using python-jobspy.
    Returns RawJob objects ready for the pipeline.
    """

    def __init__(self) -> None:
        self.settings = get_settings()

    @property
    def boards(self) -> List[str]:
        """Get enabled boards from settings (respects JOBSPY_BOARDS in .env)."""
        return self.settings.jobspy_boards_list

    def search_jobs(
        self,
        keywords: List[str],
        location: str = "United States",
        max_results: int = 50,
        hours_old: int = 72,
    ) -> List[RawJob]:
        """
        Scrape jobs from all configured boards.
        Returns deduplicated RawJob list.
        """
        from jobspy import scrape_jobs  # import here to avoid slow startup

        all_jobs: List[RawJob] = []
        seen_urls: set[str] = set()
        boards = self.boards
        logger.info(f"  📋 JobSpy boards enabled: {boards}")

        for keyword in keywords:
            logger.info(f"  🔍 JobSpy scraping: '{keyword}' on {boards}")
            try:
                df = scrape_jobs(
                    site_name=boards,
                    search_term=keyword,
                    location=location,
                    results_wanted=max_results // len(keywords),
                    hours_old=hours_old,
                    country_indeed="USA",
                    linkedin_fetch_description=True,  # get full JD from LinkedIn
                    verbose=0,
                )

                if df is None or df.empty:
                    logger.warning(f"  ⚠️  No results for '{keyword}'")
                    continue

                logger.info(f"  ✅ '{keyword}': {len(df)} raw results")

                for _, row in df.iterrows():
                    job = self._row_to_raw_job(row)
                    if job and job.apply_url and job.apply_url not in seen_urls:
                        seen_urls.add(job.apply_url)
                        all_jobs.append(job)

            except Exception as e:
                logger.warning(f"  ⚠️  JobSpy failed for '{keyword}': {e}")

        logger.info(f"📋 JobSpy total: {len(all_jobs)} unique jobs across all keywords")
        return all_jobs

    def _row_to_raw_job(self, row) -> Optional[RawJob]:
        """Convert a jobspy DataFrame row to a RawJob."""
        try:
            title = str(row.get("title") or "").strip()
            company = str(row.get("company") or "").strip()

            # Prefer job_url_direct (real company ATS URL, bypasses Indeed Cloudflare).
            # Fall back to job_url (Indeed/LinkedIn wrapper) if direct not available.
            job_url_direct = str(row.get("job_url_direct") or "").strip()
            job_url        = str(row.get("job_url") or "").strip()
            # Discard "direct" URLs that are still on indeed.com (not actually direct)
            if job_url_direct and "indeed.com" not in job_url_direct and job_url_direct.startswith("http"):
                apply_url = job_url_direct
            else:
                apply_url = job_url

            if not title or not company or not apply_url:
                return None

            # Description: prefer full text, fall back to snippet
            description = (
                str(row.get("description") or "")
                or str(row.get("job_description") or "")
            ).strip()

            location = str(row.get("location") or "United States").strip()

            # Parse posting date
            posted_at: Optional[datetime] = None
            date_val = row.get("date_posted") or row.get("date_posted_str")
            if date_val:
                try:
                    if isinstance(date_val, datetime):
                        posted_at = date_val.replace(tzinfo=timezone.utc) if date_val.tzinfo is None else date_val
                    else:
                        posted_at = datetime.fromisoformat(str(date_val)).replace(tzinfo=timezone.utc)
                except Exception:
                    pass

            # Salary
            salary_min: Optional[int] = None
            salary_max: Optional[int] = None
            try:
                min_val = row.get("min_amount") or row.get("salary_min")
                max_val = row.get("max_amount") or row.get("salary_max")
                if min_val and float(min_val) > 0:
                    salary_min = int(float(min_val))
                if max_val and float(max_val) > 0:
                    salary_max = int(float(max_val))
            except Exception:
                pass

            # Work mode
            job_type = str(row.get("job_type") or row.get("work_type") or "").lower()
            is_remote = row.get("is_remote", False)
            if is_remote or "remote" in job_type or "remote" in location.lower():
                work_mode = WorkMode.REMOTE
            elif "hybrid" in job_type or "hybrid" in location.lower():
                work_mode = WorkMode.HYBRID
            elif "onsite" in job_type or "on-site" in job_type:
                work_mode = WorkMode.ONSITE
            else:
                work_mode = WorkMode.UNKNOWN

            # Source board
            source = str(row.get("site") or "unknown")

            # Easy apply flag (LinkedIn Easy Apply)
            easy_apply = bool(row.get("easy_apply", False))

            # Unique job ID from the original job_url (stable across direct/wrapper variants)
            job_id = re.sub(r"[^\w]", "", job_url or apply_url)[-48:]

            return RawJob(
                job_id=job_id,
                title=title,
                company=company,
                location=location,
                description=description[:3000] if description else f"{title} at {company}. {location}.",
                apply_url=apply_url,
                easy_apply=easy_apply,
                posted_at=posted_at,
                salary_min=salary_min,
                salary_max=salary_max,
                work_mode=work_mode,
                source=source,
            )

        except Exception as e:
            logger.debug(f"  Row conversion error: {e}")
            return None
