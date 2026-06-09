"""
H1B Sponsorship Scoring Agent

Scores each company's likelihood to sponsor H1B visas using
positive/negative signal detection + a curated known-sponsor dataset.
"""
from __future__ import annotations

import re
from typing import Dict, List, Tuple

from loguru import logger

from models.schemas import CompanyH1BProfile, RawJob, ScoredJob


# ─────────────────────────────────────────────
# Signal Dictionaries
# ─────────────────────────────────────────────

POSITIVE_SIGNALS: Dict[str, int] = {
    # Explicit sponsorship language (high weight)
    "will sponsor": 20,
    "visa sponsorship": 20,
    "h1b": 20,
    "h-1b": 20,
    "sponsorship available": 18,
    "sponsorship provided": 18,
    "we sponsor": 15,
    "sponsorship considered": 15,
    "opt": 10,
    "cpt": 10,
    "work authorization": 8,
    "relocation assistance": 5,
    "global mobility": 5,
    # Company signals (moderate weight)
    "fortune 500": 12,
    "nasdaq": 10,
    "nyse": 10,
    "publicly traded": 8,
    "multinational": 8,
    "global company": 8,
    "international team": 6,
    "diverse workforce": 5,
    # Tech-focus signals (lower weight)
    "tech company": 5,
    "software company": 5,
    "ai company": 5,
    "data company": 5,
}

NEGATIVE_SIGNALS: Dict[str, int] = {
    # Explicit blockers (hard stop)
    "us citizen only": -100,
    "us citizens only": -100,
    "citizenship required": -100,
    "security clearance required": -60,
    "secret clearance": -60,
    "top secret": -60,
    "itar": -60,
    "no sponsorship": -100,
    "sponsorship not available": -100,
    "will not sponsor": -100,
    "cannot sponsor": -100,
    "government only": -50,
    "federal contract": -30,
    "defense contractor": -30,
    "must be authorized": -20,
    "must be eligible": -15,
}

# Known H1B-friendly companies (curated, expand as needed)
KNOWN_H1B_SPONSORS: Dict[str, int] = {
    # Big Tech
    "google": 95, "meta": 95, "amazon": 95, "microsoft": 95,
    "apple": 90, "netflix": 90, "uber": 90, "lyft": 85,
    "salesforce": 90, "oracle": 90, "ibm": 85, "sap": 85,
    "servicenow": 88, "workday": 85, "adobe": 85, "nvidia": 90,
    "intel": 85, "qualcomm": 85, "amd": 85, "cisco": 85,
    # Data & Cloud
    "snowflake": 90, "databricks": 90, "palantir": 85,
    "tableau": 85, "looker": 85, "dbt labs": 88,
    "confluent": 88, "mongodb": 85, "elastic": 83,
    # Finance & Consulting
    "jpmorgan": 85, "goldman sachs": 85, "morgan stanley": 80,
    "deloitte": 80, "accenture": 85, "mckinsey": 80,
    "cognizant": 90, "infosys": 92, "tcs": 92, "wipro": 90,
    "hcl": 88, "coforge": 90,
    # Healthcare & Other
    "unitedhealth": 80, "optum": 80, "cigna": 78,
    "johnson & johnson": 80, "pfizer": 80,
    # Staffing (caution — check individual postings)
    "indeed": 70, "linkedin": 90,
}


class H1BScoringAgent:
    """
    Computes H1B sponsorship probability for each job's company.
    Returns an updated ScoredJob with h1b_score populated.
    """

    def score_job(self, job: RawJob) -> Tuple[float, CompanyH1BProfile]:
        """Score a single job for H1B likelihood. Returns (score, profile)."""
        desc_lower = (job.description or "").lower()
        company_lower = (job.company or "").lower()

        positive: List[str] = []
        negative: List[str] = []
        score = 50.0  # Start neutral

        # 1. Check known sponsor list
        for company_name, base_score in KNOWN_H1B_SPONSORS.items():
            if company_name in company_lower:
                score = float(base_score)
                positive.append(f"Known H1B sponsor: {company_name}")
                break

        # 2. Scan job description for positive signals
        for signal, weight in POSITIVE_SIGNALS.items():
            if signal in desc_lower:
                score += weight
                positive.append(signal)

        # 3. Scan for negative signals
        for signal, weight in NEGATIVE_SIGNALS.items():
            if signal in desc_lower:
                score += weight  # weight is already negative
                negative.append(signal)

        # 4. Location signals (US-based = slightly more likely)
        if "united states" in (job.location or "").lower():
            score += 3

        # Clamp to 0-100
        score = max(0.0, min(100.0, score))

        # Determine confidence
        confidence = "low"
        if score >= 70:
            confidence = "high"
        elif score >= 45:
            confidence = "medium"

        profile = CompanyH1BProfile(
            company_name=job.company,
            sponsorship_score=score,
            positive_signals=positive,
            negative_signals=negative,
            confidence=confidence,
        )

        return score, profile

    def score_jobs_batch(self, jobs: List[RawJob]) -> List[ScoredJob]:
        """Score a list of jobs, returning ScoredJob objects with h1b_score filled."""
        scored: List[ScoredJob] = []
        for job in jobs:
            h1b_score, profile = self.score_job(job)
            scored_job = ScoredJob(
                **job.model_dump(),
                h1b_score=h1b_score,
                sponsorship_signals=profile.positive_signals + profile.negative_signals,
            )
            scored.append(scored_job)

        logger.info(
            f"🏢 H1B scoring complete: "
            f"{sum(1 for j in scored if j.h1b_score >= 70)} high-confidence sponsors, "
            f"{sum(1 for j in scored if j.h1b_score < 30)} likely blockers"
        )
        return scored

    def filter_by_h1b(
        self, scored_jobs: List[ScoredJob], min_score: float | None = None
    ) -> List[ScoredJob]:
        """Remove jobs below the minimum H1B score threshold."""
        settings_min = min_score
        if settings_min is None:
            from config.settings import get_settings
            settings_min = get_settings().h1b_min_score

        filtered = [j for j in scored_jobs if j.h1b_score >= settings_min]
        logger.info(
            f"🔒 H1B filter: kept {len(filtered)}/{len(scored_jobs)} jobs "
            f"(min score: {settings_min})"
        )
        return filtered
