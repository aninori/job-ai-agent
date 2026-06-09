"""
Pydantic schemas for all domain models.
"""
from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any, Dict, List, Optional
from uuid import UUID, uuid4

from pydantic import BaseModel, Field, HttpUrl


# ─────────────────────────────────────────────
# Enums
# ─────────────────────────────────────────────

class ErrorCategory(str, Enum):
    FORM_FILL = "form_fill"
    ATS_DETECTION = "ats_detection"
    NETWORK = "network"
    ACCOUNT_REQUIRED = "account_required"
    TIMEOUT = "timeout"
    CAPTCHA = "captcha"
    UNKNOWN = "unknown"


class ApplicationStatus(str, Enum):
    PENDING = "pending"
    APPLIED = "applied"
    FAILED = "failed"
    SKIPPED = "skipped"
    RETRYING = "retrying"
    INTERVIEW = "interview"
    REJECTED = "rejected"


class WorkMode(str, Enum):
    REMOTE = "remote"
    HYBRID = "hybrid"
    ONSITE = "onsite"
    UNKNOWN = "unknown"


# ─────────────────────────────────────────────
# Job Models
# ─────────────────────────────────────────────

class RawJob(BaseModel):
    """Raw job scraped from LinkedIn via Apify."""
    job_id: str
    title: str
    company: str
    company_url: Optional[str] = None
    location: str
    description: str
    apply_url: str
    easy_apply: bool = False
    posted_at: Optional[datetime] = None
    salary_min: Optional[int] = None
    salary_max: Optional[int] = None
    work_mode: WorkMode = WorkMode.UNKNOWN
    source: str = "unknown"              # indeed / linkedin / glassdoor / zip_recruiter / jobright
    scraped_at: datetime = Field(default_factory=datetime.utcnow)


class ScoredJob(RawJob):
    """Job enriched with scoring metadata."""
    h1b_score: float = 0.0            # 0-100
    skills_match: float = 0.0         # 0-100
    ats_score: float = 0.0            # 0-100
    recency_score: float = 0.0        # 0-100
    salary_score: float = 0.0         # 0-100
    company_pref_score: float = 0.0   # 0-100
    total_score: float = 0.0          # weighted composite
    matched_skills: List[str] = Field(default_factory=list)
    missing_skills: List[str] = Field(default_factory=list)
    extracted_keywords: List[str] = Field(default_factory=list)
    sponsorship_signals: List[str] = Field(default_factory=list)


# ─────────────────────────────────────────────
# Resume Models
# ─────────────────────────────────────────────

class ResumeVariant(BaseModel):
    """Tailored resume generated for a specific job."""
    id: UUID = Field(default_factory=uuid4)
    job_id: str
    company: str
    job_title: str
    docx_path: str
    pdf_path: str
    tailored_bullets: List[str] = Field(default_factory=list)
    reordered_skills: List[str] = Field(default_factory=list)
    keyword_coverage: float = 0.0     # % of JD keywords covered
    created_at: datetime = Field(default_factory=datetime.utcnow)


# ─────────────────────────────────────────────
# Application Models
# ─────────────────────────────────────────────

class JobApplication(BaseModel):
    """Tracks a single job application end-to-end."""
    id: UUID = Field(default_factory=uuid4)
    job: ScoredJob
    resume_variant_id: Optional[UUID] = None
    status: ApplicationStatus = ApplicationStatus.PENDING
    applied_at: Optional[datetime] = None
    error_message: Optional[str] = None
    retry_count: int = 0
    notes: str = ""
    sheet_row: Optional[int] = None   # Google Sheets row reference


# ─────────────────────────────────────────────
# Daily Run Stats
# ─────────────────────────────────────────────

class DailyRunStats(BaseModel):
    run_date: datetime = Field(default_factory=datetime.utcnow)
    jobs_scraped: int = 0
    jobs_filtered: int = 0
    jobs_scored: int = 0
    applications_attempted: int = 0
    applications_succeeded: int = 0
    applications_failed: int = 0
    applications_skipped: int = 0
    resume_variants_created: int = 0
    top_match_title: str = ""
    top_match_company: str = ""
    top_match_score: float = 0.0
    avg_match_score: float = 0.0
    token_usage_estimate: int = 0
    errors: List[str] = Field(default_factory=list)
    duration_seconds: float = 0.0


# ─────────────────────────────────────────────
# H1B Company Profile
# ─────────────────────────────────────────────

class CompanyH1BProfile(BaseModel):
    company_name: str
    sponsorship_score: float = 0.0   # 0-100
    past_h1b_filings: bool = False
    is_fortune500: bool = False
    is_tech_company: bool = False
    employee_count: Optional[int] = None
    positive_signals: List[str] = Field(default_factory=list)
    negative_signals: List[str] = Field(default_factory=list)
    confidence: str = "low"          # low / medium / high


# ─────────────────────────────────────────────
# API Request / Response
# ─────────────────────────────────────────────

# ─────────────────────────────────────────────
# Feedback / Graph Memory
# ─────────────────────────────────────────────

class FeedbackInsight(BaseModel):
    """LLM-generated insight stored after each pipeline run."""
    run_date: datetime = Field(default_factory=datetime.utcnow)
    error_patterns: Dict[str, int] = Field(default_factory=dict)      # ErrorCategory.value → count
    ats_skip_list: List[str] = Field(default_factory=list)             # ATS platforms to skip next run
    company_blocklist: List[str] = Field(default_factory=list)         # companies consistently failing
    field_improvements: Dict[str, Dict[str, str]] = Field(default_factory=dict)  # {ats: {field: value}}
    improvements: Dict[str, Any] = Field(default_factory=dict)        # free-form LLM suggestions
    analysis: str = ""                                                 # 3-sentence human-readable summary
    graph_node_count: int = 0
    graph_edge_count: int = 0


class RunPipelineRequest(BaseModel):
    keywords: Optional[List[str]] = None
    location: Optional[str] = None
    max_applications: Optional[int] = None
    dry_run: bool = False


class RunPipelineResponse(BaseModel):
    run_id: UUID = Field(default_factory=uuid4)
    status: str
    message: str
    stats: Optional[DailyRunStats] = None
