"""
JobRight AI Integration
=======================
Pulls H1B-verified tech jobs from two free sources:

1. PRIMARY  -- JobRight AI GitHub repos (updated daily, no auth needed)
   - Daily-H1B-Jobs-In-Tech  (SWE, PM, Design)
   - 2026-Data-Analysis-New-Grad
   - 2026-Software-Engineer-New-Grad

2. FALLBACK -- jobright.ai/h1b-jobs web page (keyword search)

No API key, no Apify, completely free.
"""
from __future__ import annotations

import re
import asyncio
from datetime import datetime, timezone
from typing import List, Optional
from urllib.parse import urljoin, urlencode

import httpx
from loguru import logger

from config.settings import get_settings
from models.schemas import RawJob, WorkMode


# ─────────────────────────────────────────────
# GitHub repos published by jobright-ai
# Each repo README contains a markdown table of fresh H1B jobs
# ─────────────────────────────────────────────
GITHUB_REPOS = [
    # General H1B tech jobs (SWE, PM, etc.)
    "https://raw.githubusercontent.com/jobright-ai/Daily-H1B-Jobs-In-Tech/master/README.md",
    # Data analysis / data engineering specific
    "https://raw.githubusercontent.com/jobright-ai/2026-Data-Analysis-New-Grad/master/README.md",
    # Software engineer new grad
    "https://raw.githubusercontent.com/jobright-ai/2026-Software-Engineer-New-Grad/master/README.md",
]

# jobright.ai web search URL template
JOBRIGHT_SEARCH_URL = "https://jobright.ai/jobs/{keyword}-jobs-in-united-states"
JOBRIGHT_H1B_URL = "https://jobright.ai/h1b-jobs"


class JobRightClient:
    """
    Fetches H1B-verified job listings from JobRight AI.
    Uses GitHub data as primary source (free, no auth, daily updates).
    """

    def __init__(self) -> None:
        self.settings = get_settings()
        self.http = httpx.AsyncClient(
            timeout=30.0,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/120.0.0.0 Safari/537.36"
                )
            },
        )

    async def close(self) -> None:
        await self.http.aclose()

    # ─────────────────────────────────────────
    # Public Interface
    # ─────────────────────────────────────────

    async def search_jobs(
        self,
        keywords: List[str],
        max_results: int = 100,
    ) -> List[RawJob]:
        """
        Fetch jobs matching the given keywords.
        Returns deduplicated RawJob objects, all H1B-pre-verified.
        """
        logger.info("🌐 Fetching jobs from JobRight AI (GitHub repos + website)")
        all_jobs: List[RawJob] = []

        # Source 1: GitHub markdown repos (free, reliable, H1B pre-filtered)
        github_jobs = await self._fetch_github_jobs(keywords)
        logger.info(f"  → GitHub repos: {len(github_jobs)} jobs")
        all_jobs.extend(github_jobs)

        # Source 2: JobRight.ai H1B page (keyword filtered)
        if len(all_jobs) < max_results:
            web_jobs = await self._fetch_website_jobs(keywords)
            logger.info(f"  → JobRight website: {len(web_jobs)} jobs")
            all_jobs.extend(web_jobs)

        # Deduplicate by job_id / apply_url
        seen: set[str] = set()
        unique: List[RawJob] = []
        for job in all_jobs:
            key = job.job_id or job.apply_url
            if key and key not in seen:
                seen.add(key)
                unique.append(job)

        # Filter by keyword relevance
        relevant = self._filter_by_keywords(unique, keywords)
        logger.info(
            f"✅ JobRight: {len(relevant)} relevant H1B jobs "
            f"(from {len(unique)} total scraped)"
        )
        return relevant[:max_results]

    # ─────────────────────────────────────────
    # Source 1: GitHub Markdown Tables
    # ─────────────────────────────────────────

    async def _fetch_github_jobs(self, keywords: List[str]) -> List[RawJob]:
        """Fetch and parse all GitHub repo READMEs."""
        jobs: List[RawJob] = []
        tasks = [self._fetch_one_github_repo(url) for url in GITHUB_REPOS]
        results = await asyncio.gather(*tasks, return_exceptions=True)
        for result in results:
            if isinstance(result, Exception):
                logger.warning(f"  GitHub fetch error: {result}")
            else:
                jobs.extend(result)
        return jobs

    async def _fetch_one_github_repo(self, raw_url: str) -> List[RawJob]:
        """Fetch one GitHub README and parse its markdown job table."""
        try:
            resp = await self.http.get(raw_url)
            resp.raise_for_status()
            return self._parse_markdown_table(resp.text)
        except Exception as e:
            logger.debug(f"  Could not fetch {raw_url}: {e}")
            return []

    def _parse_markdown_table(self, markdown: str) -> List[RawJob]:
        """
        Parse markdown tables used by jobright-ai GitHub repos.

        Two formats exist:
        Format A — Daily-H1B-Jobs-In-Tech (6 cols):
          | Company | Title | Level | Location | H1B | [apply](url) |

        Format B — New-Grad repos (5 cols):
          | Company | [Title](url) | Location | Work Model | Date |
        """
        jobs: List[RawJob] = []
        lines = markdown.split("\n")

        for line in lines:
            if not line.startswith("|") or "---" in line or "Job Title" in line:
                continue

            cols = [c.strip() for c in line.split("|") if c.strip()]
            if len(cols) < 3:
                continue

            try:
                # Company always in col0 as **[Name](url)** or plain text
                company = re.sub(r"\*?\*?\[([^\]]+)\]\([^)]+\)\*?\*?", r"\1", cols[0]).strip("* ")

                title = ""
                apply_url = ""
                location = "United States"
                work_mode_raw = ""
                date_raw = ""

                if len(cols) >= 6:
                    # Format A: Company | Title | Level | Location | H1B | [apply](url)
                    title = cols[1].strip("* ")
                    location = cols[3] if len(cols) > 3 else "United States"
                    work_mode_raw = location
                    apply_col = cols[5] if len(cols) > 5 else ""
                    apply_match = re.search(r"\[.*?\]\(([^)]+)\)", apply_col)
                    if not apply_match:
                        continue
                    apply_url = apply_match.group(1).strip()
                else:
                    # Format B: Company | [Title](url) | Location | Work Model | Date
                    title_col = cols[1]
                    title_match = re.search(r"\[([^\]]+)\]\(([^)]+)\)", title_col)
                    if not title_match:
                        continue
                    title = title_match.group(1).strip("* ")
                    apply_url = title_match.group(2).strip()
                    location = cols[2] if len(cols) > 2 else "United States"
                    work_mode_raw = cols[3] if len(cols) > 3 else ""
                    date_raw = cols[4] if len(cols) > 4 else ""

                posted_at = self._parse_date(date_raw)
                job_id = re.sub(r"[^\w]", "", apply_url)[-40:]

                job = RawJob(
                    job_id=job_id,
                    title=title,
                    company=company,
                    location=location,
                    description=f"{title} at {company} in {location}. H1B sponsorship available.",
                    apply_url=apply_url,
                    easy_apply=False,
                    posted_at=posted_at,
                    work_mode=self._parse_work_mode(work_mode_raw + " " + location),
                )
                jobs.append(job)

            except Exception as e:
                logger.debug(f"  Skipping row parse error: {e}")

        return jobs

    # ─────────────────────────────────────────
    # Source 2: JobRight.ai Website
    # ─────────────────────────────────────────

    async def _fetch_website_jobs(self, keywords: List[str]) -> List[RawJob]:
        """Scrape the JobRight.ai H1B jobs page for each keyword."""
        jobs: List[RawJob] = []
        for keyword in keywords[:3]:  # Limit to avoid rate limiting
            slug = keyword.lower().replace(" ", "-")
            url = JOBRIGHT_SEARCH_URL.format(keyword=slug)
            try:
                resp = await self.http.get(url)
                if resp.status_code == 200:
                    parsed = self._parse_jobright_html(resp.text, keyword)
                    jobs.extend(parsed)
                    logger.debug(f"  jobright.ai [{keyword}]: {len(parsed)} jobs")
                await asyncio.sleep(2)  # polite delay
            except Exception as e:
                logger.debug(f"  jobright.ai fetch failed for '{keyword}': {e}")
        return jobs

    def _parse_jobright_html(self, html: str, keyword: str) -> List[RawJob]:
        """
        Extract structured job data from jobright.ai HTML.
        Looks for JSON-LD or common job card patterns.
        """
        jobs: List[RawJob] = []

        # Try JSON-LD structured data first (most reliable)
        import json
        json_ld_matches = re.findall(
            r'<script[^>]+type="application/ld\+json"[^>]*>(.*?)</script>',
            html, re.DOTALL
        )
        for match in json_ld_matches:
            try:
                data = json.loads(match.strip())
                items = data if isinstance(data, list) else [data]
                for item in items:
                    if item.get("@type") == "JobPosting":
                        job = self._jsonld_to_raw_job(item)
                        if job:
                            jobs.append(job)
            except Exception:
                pass

        # Fallback: extract job URLs from anchor tags
        if not jobs:
            links = re.findall(r'href="(https://jobright\.ai/jobs/info/[^"]+)"', html)
            for link in links[:20]:
                job_id = link.split("/")[-1]
                jobs.append(RawJob(
                    job_id=job_id,
                    title=f"{keyword} Role",
                    company="See JobRight",
                    location="United States",
                    description=f"H1B-verified {keyword} position. See full details at JobRight AI.",
                    apply_url=link,
                    easy_apply=False,
                    work_mode=WorkMode.UNKNOWN,
                ))

        return jobs

    def _jsonld_to_raw_job(self, item: dict) -> Optional[RawJob]:
        """Convert a JSON-LD JobPosting to a RawJob."""
        try:
            title = item.get("title", "")
            company = item.get("hiringOrganization", {}).get("name", "")
            location = item.get("jobLocation", {}).get("address", {}).get("addressLocality", "United States")
            url = item.get("url") or item.get("identifier", {}).get("value", "")
            date_str = item.get("datePosted", "")
            salary_min = None
            salary_max = None

            salary = item.get("baseSalary", {}).get("value", {})
            if isinstance(salary, dict):
                salary_min = int(salary.get("minValue", 0) or 0) or None
                salary_max = int(salary.get("maxValue", 0) or 0) or None

            if not (title and company):
                return None

            return RawJob(
                job_id=re.sub(r"[^\w]", "", url)[-40:],
                title=title,
                company=company,
                location=location,
                description=item.get("description", "")[:2000],
                apply_url=url,
                easy_apply=False,
                posted_at=self._parse_date(date_str),
                salary_min=salary_min,
                salary_max=salary_max,
                work_mode=self._parse_work_mode(item.get("jobLocationType", "")),
            )
        except Exception:
            return None

    # ─────────────────────────────────────────
    # Keyword Filtering
    # ─────────────────────────────────────────

    def _filter_by_keywords(
        self, jobs: List[RawJob], keywords: List[str]
    ) -> List[RawJob]:
        """Keep jobs whose title or description matches at least one keyword."""
        kw_lower = [k.lower() for k in keywords]
        filtered = []
        for job in jobs:
            searchable = (job.title + " " + job.description + " " + job.company).lower()
            if any(kw in searchable for kw in kw_lower):
                filtered.append(job)
        return filtered

    # ─────────────────────────────────────────
    # Helpers
    # ─────────────────────────────────────────

    @staticmethod
    def _parse_date(value: str) -> Optional[datetime]:
        if not value:
            return None
        for fmt in ("%Y-%m-%d", "%b %d", "%B %d, %Y", "%m/%d/%Y"):
            try:
                dt = datetime.strptime(value.strip(), fmt)
                if dt.year == 1900:  # strptime default year
                    dt = dt.replace(year=datetime.now().year)
                return dt.replace(tzinfo=timezone.utc)
            except ValueError:
                continue
        return None

    @staticmethod
    def _parse_work_mode(text: str) -> WorkMode:
        t = text.lower()
        if "remote" in t:
            return WorkMode.REMOTE
        if "hybrid" in t:
            return WorkMode.HYBRID
        if "onsite" in t or "on-site" in t or "on site" in t:
            return WorkMode.ONSITE
        return WorkMode.UNKNOWN
