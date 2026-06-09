"""
Google Sheets Integration
Tracks all job applications with deduplication and daily metrics.
"""
from __future__ import annotations

import os
from datetime import datetime
from typing import Any, Dict, List, Optional, Set

from google.oauth2 import service_account
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from loguru import logger

from config.settings import get_settings
from models.schemas import ApplicationStatus, DailyRunStats, JobApplication


SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
]

# Column order for "Applied Jobs" sheet
APPLIED_HEADERS = [
    "Date", "Company", "Job Title", "Job URL",
    "Match Score", "H1B Score", "ATS Score",
    "Resume Version", "Application Status",
    "Sponsorship Probability", "Applied Time",
    "Easy Apply", "Location", "Salary", "Notes",
]

FAILED_HEADERS = [
    "Date", "Company", "Job Title", "Job URL",
    "Error", "Retry Count", "Match Score",
]

METRICS_HEADERS = [
    "Date", "Jobs Scraped", "Jobs Filtered", "Applied",
    "Failed", "Skipped", "Resume Variants",
    "Avg Match Score", "Top Match", "Top Company",
    "Token Usage", "Duration (s)",
]


class GoogleSheetsTracker:
    """Read/write job application data to Google Sheets."""

    def __init__(self) -> None:
        self.settings = get_settings()
        self.spreadsheet_id = self.settings.google_spreadsheet_id
        self._service = None

    def _get_service(self):
        """Lazy-initialize the Sheets API service."""
        if self._service is None:
            creds_path = self.settings.google_service_account_json
            if not creds_path or not os.path.exists(creds_path):
                raise FileNotFoundError(
                    f"Google service account JSON not found: {creds_path}\n"
                    "See DEPLOYMENT.md for setup instructions."
                )
            creds = service_account.Credentials.from_service_account_file(
                creds_path, scopes=SCOPES
            )
            self._service = build("sheets", "v4", credentials=creds)
        return self._service

    # ─────────────────────────────────────────
    # Sheet Initialization
    # ─────────────────────────────────────────

    def ensure_sheets(self) -> None:
        """Create required sheets and headers if they don't exist."""
        sheets_config = {
            "Applied Jobs": APPLIED_HEADERS,
            "Failed Jobs": FAILED_HEADERS,
            "Daily Metrics": METRICS_HEADERS,
            "Resume Variants": ["Date", "Job Title", "Company", "DOCX Path", "PDF Path", "Coverage %"],
        }
        service = self._get_service()
        existing = self._get_existing_sheet_names()

        requests = []
        for sheet_name in sheets_config:
            if sheet_name not in existing:
                requests.append({
                    "addSheet": {"properties": {"title": sheet_name}}
                })

        if requests:
            service.spreadsheets().batchUpdate(
                spreadsheetId=self.spreadsheet_id,
                body={"requests": requests},
            ).execute()
            logger.info(f"📊 Created {len(requests)} new sheets")

        # Write headers
        for sheet_name, headers in sheets_config.items():
            self._write_row(sheet_name, "1", [headers])

    def _get_existing_sheet_names(self) -> Set[str]:
        service = self._get_service()
        meta = service.spreadsheets().get(
            spreadsheetId=self.spreadsheet_id
        ).execute()
        return {s["properties"]["title"] for s in meta.get("sheets", [])}

    # ─────────────────────────────────────────
    # Application Logging
    # ─────────────────────────────────────────

    def log_application(self, application: JobApplication) -> None:
        """Append an application row to the Applied Jobs sheet."""
        job = application.job
        row = [
            datetime.now().strftime("%Y-%m-%d"),
            job.company,
            job.title,
            job.apply_url,
            f"{job.total_score:.1f}",
            f"{job.h1b_score:.1f}",
            f"{job.ats_score:.1f}",
            str(application.resume_variant_id or ""),
            application.status.value,
            f"{job.h1b_score:.1f}",
            (application.applied_at or datetime.now()).strftime("%H:%M:%S"),
            str(job.easy_apply),
            job.location,
            f"${job.salary_max:,}" if job.salary_max else "",
            application.notes,
        ]
        self._append_row("Applied Jobs", row)

    def log_failure(self, application: JobApplication) -> None:
        """Append a failed application to the Failed Jobs sheet."""
        job = application.job
        row = [
            datetime.now().strftime("%Y-%m-%d"),
            job.company,
            job.title,
            job.apply_url,
            application.error_message or "",
            application.retry_count,
            f"{job.total_score:.1f}",
        ]
        self._append_row("Failed Jobs", row)

    def log_daily_metrics(self, stats: DailyRunStats) -> None:
        """Append a daily summary row to Daily Metrics sheet."""
        row = [
            stats.run_date.strftime("%Y-%m-%d"),
            stats.jobs_scraped,
            stats.jobs_filtered,
            stats.applications_succeeded,
            stats.applications_failed,
            stats.applications_skipped,
            stats.resume_variants_created,
            f"{stats.avg_match_score:.1f}",
            stats.top_match_title,
            stats.top_match_company,
            stats.token_usage_estimate,
            f"{stats.duration_seconds:.1f}",
        ]
        self._append_row("Daily Metrics", row)

    # ─────────────────────────────────────────
    # Deduplication
    # ─────────────────────────────────────────

    def get_applied_urls(self) -> Set[str]:
        """Return all job URLs already in the Applied Jobs sheet."""
        try:
            values = self._read_column("Applied Jobs", "D")  # Job URL column
            return {str(v).strip() for v in values if v}
        except Exception as e:
            logger.warning(f"Could not read applied URLs: {e}")
            return set()

    # ─────────────────────────────────────────
    # Low-level Helpers
    # ─────────────────────────────────────────

    def _append_row(self, sheet_name: str, row: List[Any]) -> None:
        try:
            service = self._get_service()
            service.spreadsheets().values().append(
                spreadsheetId=self.spreadsheet_id,
                range=f"'{sheet_name}'!A1",
                valueInputOption="USER_ENTERED",
                insertDataOption="INSERT_ROWS",
                body={"values": [row]},
            ).execute()
        except HttpError as e:
            logger.error(f"Sheets append error ({sheet_name}): {e}")

    def _write_row(self, sheet_name: str, row_num: str, values: List[List[Any]]) -> None:
        try:
            service = self._get_service()
            service.spreadsheets().values().update(
                spreadsheetId=self.spreadsheet_id,
                range=f"'{sheet_name}'!A{row_num}",
                valueInputOption="USER_ENTERED",
                body={"values": values},
            ).execute()
        except HttpError as e:
            logger.error(f"Sheets write error ({sheet_name}): {e}")

    def _read_column(self, sheet_name: str, column: str) -> List[str]:
        service = self._get_service()
        result = service.spreadsheets().values().get(
            spreadsheetId=self.spreadsheet_id,
            range=f"'{sheet_name}'!{column}:{column}",
        ).execute()
        return [row[0] for row in result.get("values", []) if row]
