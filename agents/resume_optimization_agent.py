"""
Resume Optimization Agent
Orchestrates JD parsing → bullet tailoring → DOCX/PDF generation.
"""
from __future__ import annotations

from pathlib import Path
from typing import List, Tuple

from loguru import logger

from config.settings import get_settings
from models.schemas import ResumeVariant, ScoredJob
from resume_engine.generator import ResumeGenerator
from resume_engine.parser import MasterResume, ResumeParser
from resume_engine.tailor import ResumeTailor


class ResumeOptimizationAgent:
    """
    Responsible for producing one ATS-optimized resume variant per job.
    """

    def __init__(self) -> None:
        self.settings = get_settings()
        self.parser = ResumeParser()
        self.tailor = ResumeTailor()
        self.generator = ResumeGenerator()
        self._master: MasterResume | None = None

    def _get_master(self) -> MasterResume:
        """Lazy-load master resume (parse once, reuse)."""
        if self._master is None:
            path = Path(self.settings.master_resume_path)
            if not path.exists():
                uploads = Path("uploads")
                candidates = list(uploads.glob("*.docx")) if uploads.exists() else []
                if not candidates:
                    raise FileNotFoundError(
                        f"Master resume not found at {path}. "
                        "Copy your resume .docx file to storage/master_resume.docx"
                    )
                path = candidates[0]

            self._master = self.parser.parse(path)

            # Warn loudly if the resume appears to be an empty placeholder
            if not self._master.experience_bullets and not self._master.candidate_name:
                logger.warning(
                    "⚠️  Master resume parsed but appears EMPTY — "
                    f"0 bullets, no name found in {path}. "
                    "Make sure you copied your actual resume .docx to storage/master_resume.docx"
                )
            else:
                logger.info(
                    f"✅ Master resume loaded: {self._master.candidate_name} | "
                    f"{len(self._master.experience_bullets)} bullets | "
                    f"{len(self._master.all_skills)} skills"
                )

        return self._master

    async def optimize_for_jobs(
        self, jobs: List[ScoredJob]
    ) -> List[Tuple[ScoredJob, ResumeVariant]]:
        """
        Generate a tailored resume for each job.
        Returns list of (job, resume_variant) tuples.
        """
        master = self._get_master()
        results: List[Tuple[ScoredJob, ResumeVariant]] = []

        logger.info(f"✍️  Generating {len(jobs)} resume variants…")

        for i, job in enumerate(jobs):
            try:
                tailor_data = await self.tailor.tailor_for_job(master, job)
                variant = self.generator.generate(master, job, tailor_data)
                results.append((job, variant))

                # Update job with ATS score from tailor
                job.ats_score = float(tailor_data.get("ats_score", 0))
                job.matched_skills = tailor_data.get("matched_keywords", [])
                job.missing_skills = tailor_data.get("missing_keywords", [])
                job.extracted_keywords = tailor_data.get("extracted_keywords", [])

                logger.info(
                    f"  [{i+1}/{len(jobs)}] ✅ {job.company}: "
                    f"ATS={job.ats_score:.0f}% | "
                    f"Coverage={tailor_data.get('keyword_coverage_pct', 0):.0f}%"
                )

            except Exception as e:
                logger.error(f"  [{i+1}/{len(jobs)}] ✗ {job.company}: {e}")

        logger.info(f"✅ Resume optimization complete: {len(results)}/{len(jobs)} succeeded")
        return results
