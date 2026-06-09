"""
Local SQLite database for application tracking and deduplication.
"""
from __future__ import annotations

import json
from datetime import datetime
from typing import List, Optional, Set
from uuid import UUID

import aiosqlite
from loguru import logger

from models.schemas import ApplicationStatus, DailyRunStats, FeedbackInsight, JobApplication, ScoredJob


DB_PATH = "job_agent.db"

CREATE_APPLICATIONS = """
CREATE TABLE IF NOT EXISTS applications (
    id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL,
    company TEXT,
    job_title TEXT,
    apply_url TEXT,
    total_score REAL,
    h1b_score REAL,
    ats_score REAL,
    status TEXT,
    applied_at TEXT,
    resume_variant_id TEXT,
    error_message TEXT,
    retry_count INTEGER DEFAULT 0,
    notes TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
"""

CREATE_DAILY_STATS = """
CREATE TABLE IF NOT EXISTS daily_stats (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_date TEXT,
    jobs_scraped INTEGER,
    applications_succeeded INTEGER,
    applications_failed INTEGER,
    avg_match_score REAL,
    top_match_title TEXT,
    top_match_company TEXT,
    duration_seconds REAL,
    stats_json TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
"""

CREATE_FEEDBACK_INSIGHTS = """
CREATE TABLE IF NOT EXISTS feedback_insights (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_date TEXT,
    insights_json TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
"""

CREATE_DISCOVERED_JOBS = """
CREATE TABLE IF NOT EXISTS discovered_jobs (
    job_id TEXT PRIMARY KEY,
    title TEXT,
    company TEXT,
    company_url TEXT,
    location TEXT,
    description TEXT,
    apply_url TEXT,
    easy_apply INTEGER DEFAULT 0,
    posted_at TEXT,
    salary_min INTEGER,
    salary_max INTEGER,
    work_mode TEXT DEFAULT 'unknown',
    h1b_score REAL DEFAULT 0.0,
    skills_match REAL DEFAULT 0.0,
    ats_score REAL DEFAULT 0.0,
    recency_score REAL DEFAULT 0.0,
    salary_score REAL DEFAULT 0.0,
    company_pref_score REAL DEFAULT 0.0,
    total_score REAL DEFAULT 0.0,
    matched_skills TEXT DEFAULT '',
    missing_skills TEXT DEFAULT '',
    extracted_keywords TEXT DEFAULT '',
    sponsorship_signals TEXT DEFAULT '',
    source TEXT DEFAULT 'jobright',
    status TEXT DEFAULT 'new',
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(job_id)
);
"""


class ApplicationDB:
    """Async SQLite wrapper for application storage."""

    def __init__(self, db_path: str = DB_PATH) -> None:
        self.db_path = db_path

    async def init(self) -> None:
        """Create tables if they don't exist."""
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(CREATE_APPLICATIONS)
            await db.execute(CREATE_DAILY_STATS)
            await db.execute(CREATE_DISCOVERED_JOBS)
            await db.execute(CREATE_FEEDBACK_INSIGHTS)
            await db.commit()
        logger.debug(f"📦 Database initialized: {self.db_path}")

    async def save_application(self, app: JobApplication) -> None:
        """Insert or replace an application record."""
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                """
                INSERT OR REPLACE INTO applications
                (id, job_id, company, job_title, apply_url, total_score, h1b_score,
                 ats_score, status, applied_at, resume_variant_id, error_message,
                 retry_count, notes)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    str(app.id),
                    app.job.job_id,
                    app.job.company,
                    app.job.title,
                    app.job.apply_url,
                    app.job.total_score,
                    app.job.h1b_score,
                    app.job.ats_score,
                    app.status.value,
                    app.applied_at.isoformat() if app.applied_at else None,
                    str(app.resume_variant_id) if app.resume_variant_id else None,
                    app.error_message,
                    app.retry_count,
                    app.notes,
                ),
            )
            await db.commit()

    async def save_daily_stats(self, stats: DailyRunStats) -> None:
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                """
                INSERT INTO daily_stats
                (run_date, jobs_scraped, applications_succeeded, applications_failed,
                 avg_match_score, top_match_title, top_match_company,
                 duration_seconds, stats_json)
                VALUES (?,?,?,?,?,?,?,?,?)
                """,
                (
                    stats.run_date.strftime("%Y-%m-%d"),
                    stats.jobs_scraped,
                    stats.applications_succeeded,
                    stats.applications_failed,
                    stats.avg_match_score,
                    stats.top_match_title,
                    stats.top_match_company,
                    stats.duration_seconds,
                    stats.model_dump_json(),
                ),
            )
            await db.commit()

    async def save_discovered_job(self, job: ScoredJob, source: str = "jobright") -> None:
        """Insert or update a discovered/scored job record."""
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                """
                INSERT OR REPLACE INTO discovered_jobs
                (job_id, title, company, company_url, location, description, apply_url,
                 easy_apply, posted_at, salary_min, salary_max, work_mode,
                 h1b_score, skills_match, ats_score, recency_score, salary_score,
                 company_pref_score, total_score,
                 matched_skills, missing_skills, extracted_keywords, sponsorship_signals,
                 source, status, created_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,
                        COALESCE((SELECT created_at FROM discovered_jobs WHERE job_id = ?), CURRENT_TIMESTAMP))
                """,
                (
                    job.job_id,
                    job.title,
                    job.company,
                    job.company_url,
                    job.location,
                    job.description[:2000] if job.description else "",
                    job.apply_url,
                    1 if job.easy_apply else 0,
                    job.posted_at.isoformat() if job.posted_at else None,
                    job.salary_min,
                    job.salary_max,
                    job.work_mode.value,
                    job.h1b_score,
                    job.skills_match,
                    job.ats_score,
                    job.recency_score,
                    job.salary_score,
                    job.company_pref_score,
                    job.total_score,
                    ",".join(job.matched_skills),
                    ",".join(job.missing_skills),
                    ",".join(job.extracted_keywords),
                    ",".join(job.sponsorship_signals),
                    source,
                    "new",
                    job.job_id,
                ),
            )
            await db.commit()

    async def save_discovered_jobs_batch(self, jobs: List[ScoredJob], source: str = "jobright") -> None:
        """Batch insert discovered jobs."""
        for job in jobs:
            await self.save_discovered_job(job, source)

    async def get_discovered_jobs(self, status: Optional[str] = None, limit: int = 200) -> List[dict]:
        """Get discovered jobs, optionally filtered by status."""
        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            if status:
                async with db.execute(
                    "SELECT * FROM discovered_jobs WHERE status = ? ORDER BY total_score DESC LIMIT ?",
                    (status, limit),
                ) as cursor:
                    rows = await cursor.fetchall()
            else:
                async with db.execute(
                    "SELECT * FROM discovered_jobs ORDER BY total_score DESC LIMIT ?",
                    (limit,),
                ) as cursor:
                    rows = await cursor.fetchall()
            return [dict(r) for r in rows]

    async def get_all_discovered_jobs(self, limit: int = 500) -> List[dict]:
        """Get all discovered jobs."""
        return await self.get_discovered_jobs(limit=limit)

    async def update_discovered_job_status(self, job_id: str, status: str) -> None:
        """Update the status of a discovered job (new/applied/skipped/failed)."""
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                "UPDATE discovered_jobs SET status = ? WHERE job_id = ?",
                (status, job_id),
            )
            await db.commit()

    async def get_applied_job_ids(self) -> Set[str]:
        """Return all job_ids that have been applied to."""
        async with aiosqlite.connect(self.db_path) as db:
            async with db.execute(
                "SELECT job_id FROM applications WHERE status = ?",
                (ApplicationStatus.APPLIED.value,),
            ) as cursor:
                rows = await cursor.fetchall()
        return {row[0] for row in rows}

    async def get_applied_urls(self) -> Set[str]:
        """Return all apply_urls that have been applied to."""
        async with aiosqlite.connect(self.db_path) as db:
            async with db.execute(
                "SELECT apply_url FROM applications WHERE status = ?",
                (ApplicationStatus.APPLIED.value,),
            ) as cursor:
                rows = await cursor.fetchall()
        return {row[0] for row in rows if row[0]}

    async def get_failed_for_retry(self) -> list:
        """Return applications that failed and haven't exceeded retry limit."""
        async with aiosqlite.connect(self.db_path) as db:
            async with db.execute(
                "SELECT * FROM applications WHERE status = ? AND retry_count < 3",
                (ApplicationStatus.FAILED.value,),
            ) as cursor:
                return await cursor.fetchall()

    async def save_feedback_insight(self, insight: FeedbackInsight) -> None:
        """Persist a FeedbackInsight to the feedback_insights table."""
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                "INSERT INTO feedback_insights (run_date, insights_json) VALUES (?, ?)",
                (insight.run_date.strftime("%Y-%m-%d"), insight.model_dump_json()),
            )
            await db.commit()

    async def get_recent_insights(self, limit: int = 5) -> list[dict]:
        """Return the most recent FeedbackInsight rows as dicts."""
        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                "SELECT * FROM feedback_insights ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ) as cursor:
                rows = await cursor.fetchall()
        result = []
        for row in rows:
            d = dict(row)
            try:
                d["insights"] = json.loads(d["insights_json"])
            except Exception:
                d["insights"] = {}
            result.append(d)
        return result

    async def get_failed_applications_recent(self, limit: int = 20) -> list[dict]:
        """Return the most recent failed applications with error details."""
        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                """SELECT company, job_title, apply_url, error_message, retry_count, created_at
                   FROM applications
                   WHERE status = ?
                   ORDER BY created_at DESC LIMIT ?""",
                (ApplicationStatus.FAILED.value, limit),
            ) as cursor:
                rows = await cursor.fetchall()
        return [dict(r) for r in rows]