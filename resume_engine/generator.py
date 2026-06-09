"""
Resume Document Generator
Produces tailored .docx and .pdf resume files for each job application.
"""
from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Inches, Pt, RGBColor
from loguru import logger
from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import inch
from reportlab.platypus import (
    Paragraph, SimpleDocTemplate, Spacer, HRFlowable
)

from config.settings import get_settings
from models.schemas import ResumeVariant, ScoredJob
from resume_engine.parser import MasterResume


class ResumeGenerator:
    """
    Generates tailored DOCX and PDF resume files.
    One variant per job application.
    """

    def __init__(self) -> None:
        self.settings = get_settings()
        self.base_output_dir = Path(self.settings.resume_output_dir)
        self.base_output_dir.mkdir(parents=True, exist_ok=True)
        # Daily subfolder keeps runs organized
        today = datetime.now().strftime("%Y-%m-%d")
        self.output_dir = self.base_output_dir / today
        self.output_dir.mkdir(parents=True, exist_ok=True)

    def generate(
        self,
        master: MasterResume,
        job: ScoredJob,
        tailor_data: Dict[str, Any],
    ) -> ResumeVariant:
        """
        Generate both DOCX and PDF resume variants for a given job.
        Returns a ResumeVariant with file paths.
        """
        slug = self._make_slug(job.company, job.title)
        docx_path = self.output_dir / f"{slug}.docx"
        pdf_path = self.output_dir / f"{slug}.pdf"

        tailored_bullets = tailor_data.get("tailored_bullets", master.experience_bullets[:10])
        reordered_skills = tailor_data.get("reordered_skills", master.all_skills[:15])
        summary_line = tailor_data.get("summary_line", "")
        keyword_coverage = float(tailor_data.get("keyword_coverage_pct", 50)) / 100

        self._generate_docx(
            master=master,
            docx_path=docx_path,
            tailored_bullets=tailored_bullets,
            reordered_skills=reordered_skills,
            summary_line=summary_line,
            job=job,
        )

        self._generate_pdf(
            master=master,
            pdf_path=pdf_path,
            tailored_bullets=tailored_bullets,
            reordered_skills=reordered_skills,
            summary_line=summary_line,
            job=job,
        )

        logger.info(f"📄 Resume saved → {docx_path}")
        logger.info(f"📄 Resume saved → {pdf_path}")

        return ResumeVariant(
            job_id=job.job_id,
            company=job.company,
            job_title=job.title,
            docx_path=str(docx_path),
            pdf_path=str(pdf_path),
            tailored_bullets=tailored_bullets,
            reordered_skills=reordered_skills,
            keyword_coverage=keyword_coverage,
        )

    # ─────────────────────────────────────────
    # DOCX Generation
    # ─────────────────────────────────────────

    def _generate_docx(
        self,
        master: MasterResume,
        docx_path: Path,
        tailored_bullets: List[str],
        reordered_skills: List[str],
        summary_line: str,
        job: ScoredJob,
    ) -> None:
        doc = Document()

        # Page margins
        for section in doc.sections:
            section.top_margin = Inches(0.5)
            section.bottom_margin = Inches(0.5)
            section.left_margin = Inches(0.75)
            section.right_margin = Inches(0.75)

        # Header — Name
        name_para = doc.add_paragraph()
        name_para.alignment = WD_ALIGN_PARAGRAPH.CENTER
        run = name_para.add_run(master.candidate_name)
        run.bold = True
        run.font.size = Pt(16)
        run.font.color.rgb = RGBColor(0x1A, 0x1A, 0x2E)

        # Contact
        contact_para = doc.add_paragraph()
        contact_para.alignment = WD_ALIGN_PARAGRAPH.CENTER
        contact_para.add_run(master.contact_line).font.size = Pt(10)

        # Summary (if generated)
        if summary_line:
            doc.add_paragraph()
            self._add_section_header(doc, "PROFESSIONAL SUMMARY")
            doc.add_paragraph(summary_line)

        # Skills
        self._add_section_header(doc, "SKILLS")
        skills_text = " • ".join(reordered_skills[:20])
        doc.add_paragraph(skills_text)

        # Experience
        self._add_section_header(doc, "WORK EXPERIENCE")
        for bullet in tailored_bullets[:15]:
            p = doc.add_paragraph(style="List Bullet")
            p.add_run(bullet)
            p.paragraph_format.space_after = Pt(2)

        # Education
        self._add_section_header(doc, "EDUCATION")
        for line in master.education:
            doc.add_paragraph(line)

        doc.save(str(docx_path))

    def _add_section_header(self, doc: Document, text: str) -> None:
        p = doc.add_paragraph()
        run = p.add_run(text)
        run.bold = True
        run.font.size = Pt(11)
        run.font.color.rgb = RGBColor(0x1A, 0x1A, 0x2E)
        p.paragraph_format.space_before = Pt(8)
        p.paragraph_format.space_after = Pt(2)

    # ─────────────────────────────────────────
    # PDF Generation
    # ─────────────────────────────────────────

    def _generate_pdf(
        self,
        master: MasterResume,
        pdf_path: Path,
        tailored_bullets: List[str],
        reordered_skills: List[str],
        summary_line: str,
        job: ScoredJob,
    ) -> None:
        doc = SimpleDocTemplate(
            str(pdf_path),
            pagesize=letter,
            rightMargin=0.75 * inch,
            leftMargin=0.75 * inch,
            topMargin=0.5 * inch,
            bottomMargin=0.5 * inch,
        )

        styles = getSampleStyleSheet()
        accent = colors.HexColor("#1A1A2E")

        name_style = ParagraphStyle(
            "Name", parent=styles["Title"],
            fontSize=18, textColor=accent,
            spaceAfter=4, alignment=1,
        )
        section_style = ParagraphStyle(
            "Section", parent=styles["Heading2"],
            fontSize=11, textColor=accent,
            spaceBefore=10, spaceAfter=2, fontName="Helvetica-Bold",
        )
        body_style = ParagraphStyle(
            "Body", parent=styles["Normal"],
            fontSize=10, spaceAfter=3,
        )
        bullet_style = ParagraphStyle(
            "Bullet", parent=styles["Normal"],
            fontSize=9.5, leftIndent=12, spaceAfter=2,
            bulletIndent=4,
        )

        story = []

        # Name & contact
        story.append(Paragraph(master.candidate_name, name_style))
        story.append(Paragraph(master.contact_line, styles["Normal"]))
        story.append(HRFlowable(width="100%", thickness=1, color=accent))
        story.append(Spacer(1, 6))

        # Summary
        if summary_line:
            story.append(Paragraph("PROFESSIONAL SUMMARY", section_style))
            story.append(Paragraph(summary_line, body_style))
            story.append(Spacer(1, 4))

        # Skills
        story.append(Paragraph("SKILLS", section_style))
        story.append(Paragraph(" • ".join(reordered_skills[:20]), body_style))
        story.append(Spacer(1, 4))

        # Experience
        story.append(Paragraph("WORK EXPERIENCE", section_style))
        for bullet in tailored_bullets[:15]:
            story.append(Paragraph(f"• {bullet}", bullet_style))

        story.append(Spacer(1, 6))

        # Education
        story.append(Paragraph("EDUCATION", section_style))
        for line in master.education:
            story.append(Paragraph(line, body_style))

        doc.build(story)

    @staticmethod
    def _make_slug(company: str, title: str) -> str:
        import re
        date_str = datetime.now().strftime("%Y%m%d")
        raw = f"{date_str}_{company}_{title}"
        return re.sub(r"[^\w]", "_", raw)[:80]
