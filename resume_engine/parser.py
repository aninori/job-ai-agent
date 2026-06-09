"""
Master resume parser — extracts structured content from the candidate's .docx file.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import List

from docx import Document
from loguru import logger


@dataclass
class MasterResume:
    """Structured representation of the candidate's resume."""
    candidate_name: str = ""
    contact_line: str = ""
    experience_bullets: List[str] = field(default_factory=list)
    skills_section: str = ""
    projects: List[str] = field(default_factory=list)
    education: List[str] = field(default_factory=list)
    all_text: str = ""

    # Pre-parsed skills for matching
    core_skills: List[str] = field(default_factory=list)
    cloud_skills: List[str] = field(default_factory=list)
    ai_skills: List[str] = field(default_factory=list)
    all_skills: List[str] = field(default_factory=list)


class ResumeParser:
    """Parses a .docx master resume into structured MasterResume."""

    # Anirudh's known skills (pre-seeded from actual resume for fast matching)
    KNOWN_SKILLS = [
        # Core
        "SQL", "Python", "R", "Julia", "Spark", "Power BI", "Power Query",
        "Tableau", "Alteryx", "Excel VBA",
        # Cloud
        "Snowflake", "Databricks", "AWS", "S3", "Redshift", "Lambda", "EC2",
        "RDS", "Azure", "dbt",
        # Databases
        "PostgreSQL", "MongoDB", "ChromaDB", "Oracle DB", "SQL Server",
        # AI/GenAI
        "LangGraph", "FastAPI", "Gemini", "Streamlit", "LLM", "RAG",
        "Prompt Engineering", "LangChain",
        # Automation
        "Power Automate", "Selenium", "n8n", "Power Apps",
        # ML
        "Forecasting", "Time Series", "Random Forest", "KNN", "Decision Trees",
        # Other
        "Kafka", "ETL", "Data Engineering", "Data Warehousing", "Data Governance",
        "MLOps", "Data Quality", "A/B Testing", "Predictive Modeling",
        "Docker", "CI/CD", "Git", "REST API",
    ]

    def parse(self, docx_path: str | Path) -> MasterResume:
        """Load and parse a .docx resume file."""
        path = Path(docx_path)
        if not path.exists():
            raise FileNotFoundError(f"Resume not found: {path}")

        doc = Document(str(path))
        paragraphs = [p.text.strip() for p in doc.paragraphs if p.text.strip()]

        resume = MasterResume()
        resume.all_text = "\n".join(paragraphs)

        if paragraphs:
            resume.candidate_name = paragraphs[0]
        if len(paragraphs) > 1:
            resume.contact_line = paragraphs[1]

        resume.experience_bullets = self._extract_bullets(paragraphs)
        resume.skills_section = self._extract_skills_section(paragraphs)
        resume.education = self._extract_education(paragraphs)
        resume.projects = self._extract_projects(paragraphs)
        resume.all_skills = self.KNOWN_SKILLS

        logger.info(
            f"📄 Parsed resume: {resume.candidate_name} | "
            f"{len(resume.experience_bullets)} bullets | "
            f"{len(resume.all_skills)} skills"
        )
        return resume

    def _extract_bullets(self, paragraphs: List[str]) -> List[str]:
        """Extract experience bullet points (sentences starting with action verbs)."""
        action_verbs = {
            "built", "designed", "developed", "created", "implemented",
            "architected", "deployed", "automated", "led", "shipped",
            "engineered", "delivered", "managed", "reduced", "increased",
            "improved", "optimized", "transformed", "contributed",
            "applied", "trained", "established", "generated",
        }
        bullets = []
        for p in paragraphs:
            first_word = p.split()[0].lower().rstrip(".").rstrip(",") if p.split() else ""
            if first_word in action_verbs and len(p) > 30:
                bullets.append(p)
        return bullets

    def _extract_skills_section(self, paragraphs: List[str]) -> str:
        """Find the SKILLS section."""
        in_skills = False
        lines = []
        for p in paragraphs:
            if "SKILLS" in p.upper():
                in_skills = True
                continue
            if in_skills:
                if p.isupper() and len(p) < 30:  # Next section header
                    break
                lines.append(p)
        return "\n".join(lines)

    def _extract_education(self, paragraphs: List[str]) -> List[str]:
        """Find the EDUCATION section lines."""
        in_edu = False
        lines = []
        for p in paragraphs:
            if "EDUCATION" in p.upper():
                in_edu = True
                continue
            if in_edu:
                if p.isupper() and len(p) < 30:
                    break
                lines.append(p)
        return lines

    def _extract_projects(self, paragraphs: List[str]) -> List[str]:
        """Find the PROJECTS section."""
        in_proj = False
        lines = []
        for p in paragraphs:
            if "PROJECTS" in p.upper():
                in_proj = True
                continue
            if in_proj:
                if p.isupper() and len(p) < 30:
                    break
                lines.append(p)
        return lines
