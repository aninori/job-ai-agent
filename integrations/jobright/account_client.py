"""
JobRight AI Account Client
==========================
Connects to JobRight AI using browser-based login for personalized
job recommendations. Uses Playwright to authenticate and extract
session cookies, then uses those cookies for API requests.

Setup:
    1. pip install playwright
    2. python -m playwright install chromium
    3. Run this module once to authenticate: python -m integrations.jobright.account_client
"""
from __future__ import annotations

import asyncio
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx
from loguru import logger

from config.settings import get_settings
from models.schemas import RawJob, WorkMode


# ─────────────────────────────────────────────
# Constants
# ─────────────────────────────────────────────

COOKIE_FILE = Path("storage/jobright_cookies.json")
JOBRIGHT_BASE = "https://jobright.ai"
JOBRIGHT_API = "https://jobright.ai/api"
LOGIN_URL = f"{JOBRIGHT_BASE}/login"

# API endpoints discovered from jobright.ai
# These are the internal API endpoints the web app uses
JOB_SEARCH_API = f"{JOBRIGHT_API}/job/search"
SAVED_JOBS_API = f"{JOBRIGHT_API}/jobs/saved"
RECOMMENDED_JOBS_API = f"{JOBRIGHT_API}/recommendations"
APPLY_HISTORY_API = f"{JOBRIGHT_API}/applications"


class JobRightAccountClient:
    """
    Authenticated JobRight AI client that uses session cookies.
    Provides personalized job recommendations by connecting to your account.
    """

    def __init__(self) -> None:
        self.settings = get_settings()
        self.cookies: Dict[str, str] = {}
        self._loaded = False
        self.http = httpx.AsyncClient(
            timeout=30.0,
            follow_redirects=True,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/120.0.0.0 Safari/537.36"
                ),
                "Accept": "application/json, text/plain, */*",
                "Accept-Language": "en-US,en;q=0.9",
                "Origin": JOBRIGHT_BASE,
                "Referer": f"{JOBRIGHT_BASE}/",
            },
        )

    # ─────────────────────────────────────────────
    # Authentication
    # ─────────────────────────────────────────────

    def load_cookies(self) -> bool:
        """Load saved cookies from disk. Returns True if valid cookies exist."""
        if not COOKIE_FILE.exists():
            logger.warning("No JobRight cookies found. Run authentication first.")
            return False

        try:
            data = json.loads(COOKIE_FILE.read_text())
            self.cookies = {c["name"]: c["value"] for c in data}

            # Check if a session cookie exists
            has_session = any(
                k in self.cookies for k in ["token", "session", "__session", "connect.sid", "jid"]
            )
            if not has_session:
                logger.warning("JobRight cookies expired or invalid. Re-authenticate.")
                return False

            self.http.cookies.update(self.cookies)
            self._loaded = True
            logger.info(f"✅ JobRight cookies loaded ({len(self.cookies)} cookies)")
            return True

        except Exception as e:
            logger.warning(f"Failed to load JobRight cookies: {e}")
            return False

    async def authenticate_interactive(self) -> bool:
        """
        Launch a browser for the user to log into JobRight AI interactively.
        Saves the session cookies after login.

        Usage:
            python -c "import asyncio; from integrations.jobright.account_client import JobRightAccountClient; asyncio.run(JobRightAccountClient().authenticate_interactive())"
        """
        try:
            from playwright.async_api import async_playwright
        except ImportError:
            logger.error("Playwright not installed. Run: pip install playwright && python -m playwright install chromium")
            return False

        logger.info("🌐 Opening browser for JobRight login...")
        logger.info("   Please log into your JobRight AI account.")
        logger.info("   The browser will close automatically after login.")

        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=False)
            context = await browser.new_context(
                viewport={"width": 1280, "height": 800},
            )
            page = await context.new_page()

            # Navigate to login
            await page.goto(LOGIN_URL, wait_until="networkidle")
            logger.info(f"   Browser opened at {LOGIN_URL}")
            logger.info("   👉 Please log in manually in the browser...")

            # Wait for redirect away from login page (successful login)
            try:
                await page.wait_for_url(
                    lambda url: "/login" not in url and url != "about:blank",
                    timeout=120000,  # 2 minutes
                )
                logger.info("✅ Login detected!")
            except Exception:
                logger.warning("Login timeout or failed. Check the browser window.")
                await browser.close()
                return False

            # Wait a moment for session to stabilize
            await asyncio.sleep(3)

            # Get cookies and save them
            cookies = await context.cookies()
            COOKIE_FILE.parent.mkdir(parents=True, exist_ok=True)
            COOKIE_FILE.write_text(json.dumps(cookies, indent=2))
            logger.info(f"✅ Cookies saved to {COOKIE_FILE}")

            # Also save a readable version
            self.cookies = {c["name"]: c["value"] for c in cookies}
            self.http.cookies.update(self.cookies)
            self._loaded = True

            await browser.close()

        return True

    async def verify_session(self) -> bool:
        """Verify the current session is still valid by calling a lightweight endpoint."""
        try:
            resp = await self.http.get(
                f"{JOBRIGHT_BASE}/api/user/me",
                timeout=10,
            )
            return resp.status_code == 200
        except Exception:
            return False

    # ─────────────────────────────────────────────
    # Job Fetching (Personalized)
    # ─────────────────────────────────────────────

    async def search_jobs(
        self,
        keywords: List[str],
        max_results: int = 100,
    ) -> List[RawJob]:
        """Fetch personalized job recommendations from JobRight AI account."""
        if not self._loaded:
            loaded = self.load_cookies()
            if not loaded:
                logger.warning("No JobRight session. Falling back to anonymous GitHub scraping.")
                return await self._fallback_anonymous(keywords, max_results)

            # Verify session is still valid
            valid = await self.verify_session()
            if not valid:
                logger.warning("JobRight session expired. Falling back to anonymous scraping.")
                return await self._fallback_anonymous(keywords, max_results)

        logger.info("🌐 Fetching personalized jobs from JobRight AI account")
        all_jobs: List[RawJob] = []

        # Try the recommendations API first (personalized)
        rec_jobs = await self._fetch_recommended_jobs()
        logger.info(f"  → Recommendations: {len(rec_jobs)} jobs")
        all_jobs.extend(rec_jobs)

        # Try saved jobs
        saved_jobs = await self._fetch_saved_jobs()
        logger.info(f"  → Saved jobs: {len(saved_jobs)} jobs")
        all_jobs.extend(saved_jobs)

        # If we got nothing from the account, fall back
        if not all_jobs:
            logger.info("No jobs from account API. Falling back to anonymous scraping.")
            return await self._fallback_anonymous(keywords, max_results)

        # Deduplicate
        seen: set[str] = set()
        unique: List[RawJob] = []
        for job in all_jobs:
            key = job.job_id or job.apply_url
            if key and key not in seen:
                seen.add(key)
                unique.append(job)

        # Filter by keywords
        kw_lower = [k.lower() for k in keywords]
        relevant = [
            j for j in unique
            if any(kw in (j.title + " " + j.description + " " + j.company).lower() for kw in kw_lower)
        ]

        logger.info(f"✅ JobRight Account: {len(relevant)} relevant jobs")
        return relevant[:max_results]

    async def _fetch_recommended_jobs(self) -> List[RawJob]:
        """Fetch personalized job recommendations."""
        try:
            resp = await self.http.get(
                RECOMMENDED_JOBS_API,
                params={"limit": 50, "page": 1},
            )
            if resp.status_code == 200:
                data = resp.json()
                return self._parse_api_response(data)
        except Exception as e:
            logger.debug(f"Recommendations API error: {e}")

        # Try alternative endpoint
        try:
            resp = await self.http.get(
                f"{JOBRIGHT_BASE}/api/jobs/recommended",
                params={"limit": 50},
            )
            if resp.status_code == 200:
                data = resp.json()
                return self._parse_api_response(data)
        except Exception as e:
            logger.debug(f"Alt recommendations API error: {e}")

        return []

    async def _fetch_saved_jobs(self) -> List[RawJob]:
        """Fetch saved/bookmarked jobs from the account."""
        try:
            resp = await self.http.get(
                SAVED_JOBS_API,
                params={"limit": 50},
            )
            if resp.status_code == 200:
                data = resp.json()
                return self._parse_api_response(data)
        except Exception as e:
            logger.debug(f"Saved jobs API error: {e}")

        return []

    def _parse_api_response(self, data: Any) -> List[RawJob]:
        """Parse JobRight API response into RawJob objects."""
        jobs: List[RawJob] = []

        # Handle different possible response formats
        items = []

        if isinstance(data, dict):
            items = data.get("jobs", data.get("data", data.get("results", [])))
        elif isinstance(data, list):
            items = data

        if not items:
            return jobs

        for item in items:
            try:
                if isinstance(item, dict):
                    job = self._parse_job_dict(item)
                    if job:
                        jobs.append(job)
                elif isinstance(item, str):
                    # Could be a job URL
                    pass
            except Exception as e:
                logger.debug(f"Parse error for job item: {e}")

        return jobs

    def _parse_job_dict(self, item: dict) -> Optional[RawJob]:
        """Parse a single job dict from JobRight API into RawJob."""
        title = item.get("title") or item.get("jobTitle") or item.get("job_title") or ""
        company = item.get("company") or item.get("companyName") or item.get("company_name") or ""
        location = item.get("location") or item.get("jobLocation") or "United States"
        apply_url = item.get("applyUrl") or item.get("apply_url") or item.get("url") or item.get("link") or ""
        job_id = item.get("id") or item.get("jobId") or item.get("job_id") or ""
        description = item.get("description") or item.get("jobDescription") or item.get("job_description") or ""
        date_str = item.get("postedAt") or item.get("posted_at") or item.get("datePosted") or ""
        salary_min = item.get("salaryMin") or item.get("salary_min")
        salary_max = item.get("salaryMax") or item.get("salary_max")
        work_mode_str = item.get("workMode") or item.get("work_mode") or item.get("jobLocationType") or ""
        company_url = item.get("companyUrl") or item.get("company_url")

        if not title or not apply_url:
            return None

        if not job_id:
            job_id = re.sub(r"[^\w]", "", apply_url)[-40:]

        posted_at = None
        if date_str:
            try:
                posted_at = datetime.fromisoformat(date_str.replace("Z", "+00:00"))
            except (ValueError, AttributeError):
                pass

        # Parse work mode
        work_mode = WorkMode.UNKNOWN
        wt = work_mode_str.lower()
        if "remote" in wt:
            work_mode = WorkMode.REMOTE
        elif "hybrid" in wt:
            work_mode = WorkMode.HYBRID
        elif "onsite" in wt or "on-site" in wt:
            work_mode = WorkMode.ONSITE

        return RawJob(
            job_id=job_id,
            title=title,
            company=company,
            company_url=company_url,
            location=location,
            description=(description or "")[:2000],
            apply_url=apply_url,
            easy_apply=item.get("easyApply", item.get("easy_apply", False)),
            posted_at=posted_at,
            salary_min=int(salary_min) if salary_min else None,
            salary_max=int(salary_max) if salary_max else None,
            work_mode=work_mode,
        )

    # ─────────────────────────────────────────────
    # Fallback
    # ─────────────────────────────────────────────

    async def _fallback_anonymous(self, keywords: List[str], max_results: int) -> List[RawJob]:
        """Fall back to anonymous GitHub-based scraping if account auth fails."""
        from integrations.jobright.client import JobRightClient
        anonymous = JobRightClient()
        try:
            jobs = await anonymous.search_jobs(keywords, max_results)
            return jobs
        finally:
            await anonymous.close()

    async def close(self) -> None:
        await self.http.aclose()