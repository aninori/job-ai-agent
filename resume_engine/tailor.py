"""
Resume Tailoring Engine -- uses OpenAI to rewrite bullets for each job.
Model: gpt-4o-mini (cheap, fast, great JSON output via response_format)
"""
from __future__ import annotations

import asyncio
import json
import re
from typing import Any, Dict, List

from loguru import logger
from openai import AsyncOpenAI
from tenacity import retry, stop_after_attempt, wait_exponential

from config.settings import get_settings
from models.schemas import ScoredJob
from prompts.resume_tailor import (
    ATS_SCORE_SYSTEM,
    ATS_SCORE_USER,
    JD_PARSER_SYSTEM,
    JD_PARSER_USER,
    RESUME_TAILOR_SYSTEM,
    RESUME_TAILOR_USER,
)
from resume_engine.parser import MasterResume


class ResumeTailor:
    """
    Uses OpenAI (gpt-4o-mini by default) to:
    1. Parse the job description for keywords / skills
    2. Tailor resume bullets to match the JD language
    3. Compute ATS match score
    """

    def __init__(self) -> None:
        self.settings = get_settings()
        self.client = AsyncOpenAI(api_key=self.settings.openai_api_key)
        self.model = self.settings.openai_model

    # -----------------------------------------
    # Public Interface
    # -----------------------------------------

    async def tailor_for_job(
        self, master: MasterResume, job: ScoredJob
    ) -> Dict[str, Any]:
        """
        Full tailoring pipeline for one job.
        Returns a dict with tailored_bullets, reordered_skills,
        keyword_coverage_pct, summary_line, ats_score, matched_keywords, etc.
        """
        logger.info(f"Tailoring resume for: {job.title} @ {job.company}")

        # Step 1: Parse JD
        jd_data = await self._parse_jd(job.description)
        if isinstance(jd_data, list):
            jd_data = jd_data[0] if jd_data else {}
        if not isinstance(jd_data, dict):
            jd_data = {}
        keywords = (
            jd_data.get("required_skills", []) +
            jd_data.get("preferred_skills", []) +
            jd_data.get("tools_and_technologies", [])
        )
        keywords_str = ", ".join(keywords[:40])

        # Step 2: Tailor bullets
        bullets_sample = "\n".join(master.experience_bullets[:20])
        tailor_result = await self._tailor_bullets(
            job_title=job.title,
            company=job.company,
            keywords=keywords_str,
            bullets=bullets_sample,
        )
        if isinstance(tailor_result, list):
            tailor_result = tailor_result[0] if tailor_result else {}
        if not isinstance(tailor_result, dict):
            tailor_result = {}

        # Step 3: ATS score
        ats_result = await self._compute_ats_score(
            keywords=keywords_str,
            resume_text=bullets_sample + "\n" + master.skills_section,
        )
        if isinstance(ats_result, list):
            ats_result = ats_result[0] if ats_result else {}
        if not isinstance(ats_result, dict):
            ats_result = {}

        return {
            **tailor_result,
            **ats_result,
            "jd_parsed": jd_data,
            "extracted_keywords": keywords,
        }

    # -----------------------------------------
    # OpenAI Calls
    # -----------------------------------------

    @retry(stop=stop_after_attempt(3), wait=wait_exponential(min=2, max=15))
    async def _parse_jd(self, job_description: str) -> Dict[str, Any]:
        """Parse job description into structured data."""
        truncated = job_description[:3000]
        prompt = f"{JD_PARSER_SYSTEM}\n\n{JD_PARSER_USER.format(job_description=truncated)}"
        return await self._call_openai(prompt, default={})

    @retry(stop=stop_after_attempt(3), wait=wait_exponential(min=2, max=15))
    async def _tailor_bullets(
        self, job_title: str, company: str, keywords: str, bullets: str
    ) -> Dict[str, Any]:
        prompt = (
            f"{RESUME_TAILOR_SYSTEM}\n\n"
            + RESUME_TAILOR_USER.format(
                job_title=job_title,
                company=company,
                keywords=keywords,
                bullets=bullets,
            )
        )
        return await self._call_openai(prompt, default={
            "tailored_bullets": bullets.split("\n"),
            "reordered_skills": [],
            "keyword_coverage_pct": 50,
            "summary_line": "",
        })

    @retry(stop=stop_after_attempt(3), wait=wait_exponential(min=2, max=15))
    async def _compute_ats_score(
        self, keywords: str, resume_text: str
    ) -> Dict[str, Any]:
        prompt = (
            f"{ATS_SCORE_SYSTEM}\n\n"
            + ATS_SCORE_USER.format(
                keywords=keywords,
                resume_text=resume_text[:2000],
            )
        )
        return await self._call_openai(prompt, default={
            "ats_score": 60,
            "matched_keywords": [],
            "missing_keywords": [],
            "recommendations": [],
        })

    async def _call_openai(self, prompt: str, default: Any = None) -> Any:
        """
        Call OpenAI and return parsed JSON.
        response_format=json_object forces valid JSON output every time.
        OpenAI AsyncClient is truly async — no blocking, no rate-limit sleep needed.
        """
        try:
            response = await self.client.chat.completions.create(
                model=self.model,
                messages=[{"role": "user", "content": prompt}],
                response_format={"type": "json_object"},
                temperature=0.3,
            )
            text = response.choices[0].message.content or ""
            return self._safe_json(text, default=default)
        except Exception as e:
            logger.warning(f"OpenAI call failed: {e}")
            return default or {}

    @staticmethod
    def _safe_json(text: str, default: Any = None) -> Any:
        """Extract JSON from response safely."""
        try:
            clean = re.sub(r"```(?:json)?|```", "", text).strip()
            return json.loads(clean)
        except json.JSONDecodeError:
            logger.warning("Failed to parse JSON from OpenAI, using default")
            return default or {}
