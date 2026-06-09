"""
LLM prompt templates for the FeedbackAgent failure analysis.
"""

FAILURE_ANALYSIS_SYSTEM = """\
You are an expert job application automation strategist. \
You analyze failure patterns from automated job applications and recommend concrete improvements. \
Your recommendations must be conservative: only flag an ATS platform if it clearly fails \
repeatedly, and only suggest field values you are highly confident about from the error evidence. \
Always respond with valid JSON only — no markdown fences, no explanation outside the JSON.\
"""

FAILURE_ANALYSIS_USER = """\
GRAPH SUMMARY (cumulative history across all runs):
{graph_summary_json}

RECENT FAILURES (last run, up to 20 most recent):
{recent_failures_json}

CURRENT ATS SKIP LIST (already being skipped): {current_skip_list}

Analyze these failure patterns and return a JSON object with EXACTLY this structure:
{{
  "skip_ats_platforms": [],
  "company_blocklist": [],
  "field_improvements": {{
    "greenhouse": {{}},
    "lever": {{}}
  }},
  "improvements": {{
    "retry_strategy": "",
    "url_resolution": "",
    "form_fill": "",
    "other": ""
  }},
  "analysis": ""
}}

Rules you MUST follow:
1. Add to skip_ats_platforms ONLY if fail_rate > 0.80 AND total attempts >= 3 AND the platform is NOT already in the current skip list.
2. Add to company_blocklist ONLY if a company has failed 3 or more times across the graph history.
3. field_improvements must only contain field names and values you can directly infer from error messages (e.g. "country" field repeatedly failing → set "country": "United States"). Leave empty if uncertain.
4. improvements strings must each be a single actionable sentence or empty string.
5. analysis must be exactly 3 sentences: what is failing most, why it is likely failing, and one concrete next step.
6. Do NOT include any platform already in current_skip_list in skip_ats_platforms.
7. Return valid JSON only.\
"""
