"""
Central configuration using Pydantic Settings.
All values loaded from environment variables / .env file.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import List

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # --- OpenAI ---
    # Get key: https://platform.openai.com/api-keys
    openai_api_key: str = Field(..., description="OpenAI API key")
    openai_model: str = "gpt-4o-mini"

    # --- JobRight AI (free, no API key needed) ---
    # GitHub repos refreshed daily by jobright-ai org
    jobright_github_repos: str = (
        "https://raw.githubusercontent.com/jobright-ai/Daily-H1B-Jobs-In-Tech/master/README.md,"
        "https://raw.githubusercontent.com/jobright-ai/2026-Data-Analysis-New-Grad/master/README.md,"
        "https://raw.githubusercontent.com/jobright-ai/2026-Software-Engineer-New-Grad/master/README.md"
    )
    jobright_use_website: bool = True   # also scrape jobright.ai website

    @property
    def jobright_repo_list(self) -> List[str]:
        return [r.strip() for r in self.jobright_github_repos.split(",")]

    # --- Google Sheets (optional) ---
    google_service_account_json: str = Field(default="", description="Path to service account JSON")
    google_spreadsheet_id: str = Field(default="", description="Google Sheets ID")

    # --- Slack ---
    slack_webhook_url: str = Field(default="", description="Slack Incoming Webhook URL")
    slack_channel: str = "#job-applications"

    # --- Database ---
    database_url: str = "sqlite+aiosqlite:///./job_agent.db"

    # --- Application Logic ---
    daily_application_target: int = 20
    min_match_score: int = 35        # lowered: JobRight pre-filters H1B, minimal descriptions are expected
    max_jobs_per_run: int = 150
    h1b_min_score: int = 40          # JobRight jobs are pre-H1B-verified
    scheduler_cron: str = "0 8 * * *"

    job_search_keywords: str = (
        "Data Engineer,AI Engineer,Analytics Engineer,"
        "MLOps Engineer,Data Scientist,Data Platform Engineer"
    )
    job_location: str = "United States"
    remote_only: bool = False
    easy_apply_only: bool = False     # JobRight links to company pages, not just Easy Apply
    posted_within_hours: int = 72    # GitHub repos update daily, be slightly generous

    @property
    def search_keywords_list(self) -> List[str]:
        return [kw.strip() for kw in self.job_search_keywords.split(",")]

    # --- Candidate (set these in .env) ---
    candidate_name: str = "Your Full Name"
    candidate_email: str = "your.email@example.com"
    candidate_phone: str = "123-456-7890"
    candidate_location: str = "City, State"
    visa_status: str = "H1B"
    requires_sponsorship: bool = True

    # --- Candidate Demographics (EEO / self-identify forms) ---
    candidate_race: str = "Asian"           # Used when portals ask race/ethnicity
    candidate_gender: str = "Male"          # Used when portals ask gender
    candidate_veteran: str = "not_veteran"  # not_veteran | veteran | disabled_veteran
    candidate_disability: str = "no"        # no | yes | decline

    # --- Resume ---
    master_resume_path: str = "storage/master_resume.docx"
    resume_output_dir: str = "storage/tailored_resumes"

    # --- Logging ---
    log_level: str = "INFO"
    log_file: str = "logs/agent.log"

    # --- CAPTCHA Solving (2Captcha) ---
    twocaptcha_api_key: str = Field(default="", description="2Captcha API key — leave empty to skip CAPTCHA solving")

    # --- Wellfound (AngelList) ---
    wellfound_enabled: bool = False
    wellfound_max_jobs: int = 50

    # --- Browser Automation ---
    browser_headless: bool = True        # set False to watch the browser fill forms
    jobspy_enabled: bool = False         # use python-jobspy for real job board scraping
    jobspy_boards: str = "indeed,linkedin,glassdoor,zip_recruiter"
    jobspy_results_per_keyword: int = 30

    @property
    def jobspy_boards_list(self) -> List[str]:
        return [b.strip() for b in self.jobspy_boards.split(",")]

    # --- Rate Limiting ---
    request_delay: float = 2.0
    max_retries: int = 3
    retry_backoff: float = 2.0

    # Kept for backwards compatibility in other modules
    @property
    def linkedin_request_delay(self) -> float:
        return self.request_delay

    @property
    def apify_rate_limit_delay(self) -> float:
        return self.request_delay

    @field_validator("resume_output_dir", mode="before")
    @classmethod
    def ensure_output_dir(cls, v: str) -> str:
        Path(v).mkdir(parents=True, exist_ok=True)
        return v


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached settings singleton. Call get_settings.cache_clear() to reload."""
    return Settings()


def reload_settings() -> Settings:
    """Force-reload settings from .env (clears the cache first)."""
    get_settings.cache_clear()
    return get_settings()
