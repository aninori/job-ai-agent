"""
Prompt templates for resume tailoring via DeepSeek.
Optimized for minimal token usage while maintaining quality.
"""

RESUME_TAILOR_SYSTEM = """You are an expert ATS resume optimizer and technical writer.
Rules:
- Rewrite bullets to match job keywords naturally
- Never add fake experience, tools, or companies
- Preserve all factual details (dates, companies, metrics)
- Use action verbs matching the JD's language
- Respond ONLY with valid JSON, no markdown fences"""

RESUME_TAILOR_USER = """JOB: {job_title} at {company}

JD KEYWORDS TO COVER: {keywords}

MASTER RESUME BULLETS:
{bullets}

Return JSON:
{{
  "tailored_bullets": ["bullet1", "bullet2", ...],
  "reordered_skills": ["skill1", "skill2", ...],
  "keyword_coverage_pct": 85,
  "summary_line": "one-line professional summary for this specific role"
}}"""


JD_PARSER_SYSTEM = """Extract structured data from a job description. Return valid JSON only."""

JD_PARSER_USER = """JOB DESCRIPTION:
{job_description}

Extract:
{{
  "required_skills": [],
  "preferred_skills": [],
  "tools_and_technologies": [],
  "key_responsibilities": [],
  "experience_years": null,
  "education_requirement": "",
  "sponsorship_mentioned": false,
  "salary_range": ""
}}"""


ATS_SCORE_SYSTEM = """You are an ATS system evaluator. Score resume-to-JD match. JSON only."""

ATS_SCORE_USER = """JD KEYWORDS: {keywords}
RESUME TEXT: {resume_text}

Return:
{{
  "ats_score": 78,
  "matched_keywords": [],
  "missing_keywords": [],
  "recommendations": []
}}"""


COVER_LETTER_SYSTEM = """Write concise, personalized cover letters. 3 paragraphs max. No fluff."""

COVER_LETTER_USER = """Candidate: {candidate_name}
Role: {job_title} at {company}
Key match skills: {matched_skills}
One impressive achievement: {top_achievement}

Write a cover letter that:
1. Opens with the specific role and company
2. Highlights 2-3 relevant achievements with metrics
3. Closes with a call to action

Keep under 250 words."""
