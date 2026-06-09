"""
ATS Match Agent + Composite Scorer
Computes the final weighted match score for each job.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import List

from loguru import logger

from models.schemas import ScoredJob


# Match Score Formula:
#   40% Skills Match
#   20% Sponsorship Probability
#   15% Recency
#   10% ATS Score
#   10% Salary Estimate
#    5% Company Preference

WEIGHTS = {
    "skills_match": 0.40,
    "h1b_score": 0.20,
    "recency_score": 0.15,
    "ats_score": 0.10,
    "salary_score": 0.10,
    "company_pref_score": 0.05,
}

# Preferred companies get a bonus
PREFERRED_COMPANIES = {
    "google", "meta", "amazon", "microsoft", "snowflake", "databricks",
    "nvidia", "openai", "anthropic", "cohere", "stripe", "airbnb",
    "doordash", "coinbase", "palantir", "cloudflare",
}

# Skills known to be in Anirudh's resume
CANDIDATE_SKILLS = {
    s.lower() for s in [
        "SQL", "Python", "Spark", "Power BI", "Tableau", "Alteryx",
        "Snowflake", "Databricks", "AWS", "Azure", "dbt", "PostgreSQL",
        "MongoDB", "ChromaDB", "Oracle", "LangGraph", "FastAPI", "Gemini",
        "Streamlit", "LLM", "RAG", "Prompt Engineering", "Power Automate",
        "Selenium", "n8n", "Forecasting", "Time Series", "Random Forest",
        "KNN", "Kafka", "ETL", "MLOps", "Data Engineering", "Docker",
        "Git", "REST API", "LangChain", "Redshift", "Lambda", "S3",
        # Job-title-level terms (matched against title when description is minimal)
        "Data Engineer", "AI Engineer", "Analytics Engineer", "ML Engineer",
        "Machine Learning", "Data Scientist", "Software Engineer",
        "Platform Engineer", "Data Platform", "Data Analyst", "Backend",
        "Full Stack", "Cloud Engineer", "ML", "NLP", "GenAI",
    ]
}


class ATSMatchAgent:
    """Computes weighted composite scores and ranks jobs."""

    def score_and_rank(self, jobs: List[ScoredJob]) -> List[ScoredJob]:
        """Score all jobs and return them sorted by total_score descending."""
        for job in jobs:
            self._compute_skills_match(job)
            self._compute_recency_score(job)
            self._compute_salary_score(job)
            self._compute_company_pref(job)
            self._compute_total(job)

        ranked = sorted(jobs, key=lambda j: j.total_score, reverse=True)

        logger.info(
            f"📊 Scoring complete: avg={sum(j.total_score for j in ranked)/max(len(ranked),1):.1f} | "
            f"top={ranked[0].total_score:.1f} ({ranked[0].title} @ {ranked[0].company})"
            if ranked else "No jobs to score"
        )
        return ranked

    def _compute_skills_match(self, job: ScoredJob) -> None:
        """Score how many of the job's required skills the candidate has.

        Title matches get 25 pts each — compensates for GitHub/JobRight jobs that
        have minimal descriptions (just title + company + location).
        Description matches get 8 pts each on top of that.
        """
        title_lower = (job.title or "").lower()
        desc_lower = (job.description or "").lower()

        title_matched = [s for s in CANDIDATE_SKILLS if s in title_lower]
        desc_only_matched = [
            s for s in CANDIDATE_SKILLS
            if s in desc_lower and s not in title_matched
        ]

        job.matched_skills = title_matched + desc_only_matched
        score = min(100.0, len(title_matched) * 25.0 + len(desc_only_matched) * 8.0)
        job.skills_match = score

    def _compute_recency_score(self, job: ScoredJob) -> None:
        """Score based on how recently the job was posted."""
        if job.posted_at is None:
            job.recency_score = 50.0
            return
        posted = job.posted_at
        if posted.tzinfo is None:
            posted = posted.replace(tzinfo=timezone.utc)
        hours_ago = (datetime.now(tz=timezone.utc) - posted).total_seconds() / 3600
        if hours_ago <= 6:
            job.recency_score = 100.0
        elif hours_ago <= 24:
            job.recency_score = 90.0
        elif hours_ago <= 48:
            job.recency_score = 75.0
        elif hours_ago <= 72:
            job.recency_score = 55.0
        else:
            job.recency_score = 30.0

    def _compute_salary_score(self, job: ScoredJob) -> None:
        """Score salary attractiveness (target ~$140K-$180K range)."""
        if job.salary_max is None:
            job.salary_score = 50.0
            return
        sal = job.salary_max
        if sal >= 180_000:
            job.salary_score = 100.0
        elif sal >= 140_000:
            job.salary_score = 85.0
        elif sal >= 110_000:
            job.salary_score = 65.0
        elif sal >= 90_000:
            job.salary_score = 45.0
        else:
            job.salary_score = 20.0

    def _compute_company_pref(self, job: ScoredJob) -> None:
        """Bonus for preferred high-value companies."""
        company_lower = (job.company or "").lower()
        if any(pref in company_lower for pref in PREFERRED_COMPANIES):
            job.company_pref_score = 100.0
        else:
            job.company_pref_score = 50.0

    def _compute_total(self, job: ScoredJob) -> None:
        """Compute weighted composite score."""
        job.total_score = round(
            job.skills_match * WEIGHTS["skills_match"] +
            job.h1b_score * WEIGHTS["h1b_score"] +
            job.recency_score * WEIGHTS["recency_score"] +
            job.ats_score * WEIGHTS["ats_score"] +
            job.salary_score * WEIGHTS["salary_score"] +
            job.company_pref_score * WEIGHTS["company_pref_score"],
            2,
        )
