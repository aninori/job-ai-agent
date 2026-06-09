# SKILLS.md — AI Job Application Agent
### Complete Developer Reference

---

## 1. System Architecture

```
Scheduler (APScheduler cron)
        ↓
JobDiscoveryAgent  ←──── Apify LinkedIn Scraper
        ↓
H1BScoringAgent    ←──── Signal detection + known-sponsor DB
        ↓
ATSMatchAgent      ←──── Weighted composite scoring (formula below)
        ↓
ResumeOptimizationAgent  ←── DeepSeek: parse JD → tailor bullets
        ↓
ResumeGenerator    ←──── python-docx + ReportLab → .docx + .pdf
        ↓
AutoApplyAgent     ←──── Selenium Easy Apply (or dry-run mode)
        ↓
TrackingAgent      ←──── SQLite (local) + Google Sheets (cloud)
        ↓
NotificationAgent  ←──── Slack Webhook
        ↓
RecoveryAgent      ←──── Exponential backoff retry
```

**Tech stack summary:**
- API: FastAPI + Uvicorn
- Scheduler: APScheduler AsyncIOScheduler
- AI: DeepSeek (via OpenAI SDK, compatible URL)
- Scraping: Apify (LinkedIn Jobs Scraper actor)
- Docs: python-docx + ReportLab
- Storage: SQLite (aiosqlite) + Google Sheets API
- Dashboard: Streamlit + Plotly
- Container: Docker + docker-compose

---

## 2. Match Score Formula

```
Total Score = 40% Skills Match
            + 20% H1B Sponsorship Score
            + 15% Recency Score
            + 10% ATS Score
            + 10% Salary Score
            + 5%  Company Preference Score
```

Each sub-score is 0–100. Total is a weighted average → final 0–100.

**Threshold:** Jobs below `MIN_MATCH_SCORE` (default 65) are skipped.

---

## 3. H1B Scoring Logic

The H1B scorer uses a signal-based approach:

**Positive signals (add to score):**
- Explicit: "will sponsor", "h1b", "visa sponsorship" → +15 to +20
- Company type: Fortune 500, multinational, tech company → +5 to +12
- Known sponsors list (e.g., Google=95, Snowflake=90, Infosys=92)

**Negative signals (subtract from score):**
- "US citizens only", "no sponsorship" → -100 (hard blockers)
- "security clearance required" → -60
- "ITAR", "federal contract" → -30 to -60

**Starting score:** 50 (neutral) unless the company is in the known-sponsors list.

**How to extend:**
```python
# In agents/h1b_scoring_agent.py, add to KNOWN_H1B_SPONSORS:
KNOWN_H1B_SPONSORS["your_company"] = 85  # score 0-100
```

---

## 4. Resume Tailoring (ATS Optimization)

### Pipeline:
1. **Parse JD** → DeepSeek extracts required_skills, preferred_skills, tools, keywords
2. **Tailor bullets** → DeepSeek rewrites master resume bullets to match JD language
3. **Reorder skills** → Most relevant skills moved to top
4. **ATS score** → DeepSeek computes keyword coverage %
5. **Generate docs** → python-docx (DOCX) + ReportLab (PDF)

### Rules enforced:
- ❌ Never fabricate experience, tools, or company names
- ❌ Never add fake metrics or dates
- ✅ Rewrite wording to match JD vocabulary
- ✅ Reorder bullets to lead with most relevant
- ✅ Highlight transferable skills
- ✅ Maximize keyword overlap naturally

### Token optimization:
- JD truncated to 3000 chars before parsing
- Bullets capped at 20 for tailoring
- Resume text capped at 2000 chars for ATS scoring
- All prompts use `max_tokens` caps

---

## 5. Apify LinkedIn Scraping

**Actor used:** `curious_coder/linkedin-jobs-scraper`

**Actor input:**
```json
{
  "queries": "Data Engineer",
  "location": "United States",
  "count": 50,
  "proxy": {"useApifyProxy": true, "apifyProxyGroups": ["RESIDENTIAL"]},
  "filterByPostedDate": "past-24h",
  "filterByEasyApply": true
}
```

**How it works:**
1. POST to `/v2/acts/{actor_id}/runs` → starts run, returns `run_id`
2. Poll `/v2/actor-runs/{run_id}` every 5s until status = SUCCEEDED
3. Fetch `/v2/datasets/{dataset_id}/items` → raw job JSON array
4. Normalize to `RawJob` Pydantic model

**Anti-bot:** Residential proxy rotation is handled by Apify automatically.

**Rate limiting:** `APIFY_RATE_LIMIT_DELAY` seconds between keyword searches.

---

## 6. DeepSeek Optimization

DeepSeek provides OpenAI-compatible API at ~10x lower cost than GPT-4.

**Usage pattern:**
```python
client = AsyncOpenAI(
    api_key=DEEPSEEK_API_KEY,
    base_url="https://api.deepseek.com",
)
response = await client.chat.completions.create(
    model="deepseek-chat",
    messages=[{"role": "system", "content": system_prompt},
              {"role": "user", "content": user_prompt}],
    max_tokens=800,
    temperature=0.3,
)
```

**Cost optimization strategies:**
1. Truncate JD to 3000 chars (covers key info without wasting tokens)
2. Cap bullet list at 20 items for tailoring
3. Use low temperature (0.3) for consistent JSON output
4. Add `max_tokens` to every call
5. Use system prompt to force JSON-only response (no markdown fences)
6. Cache master resume parse (parse once per run, not once per job)

---

## 7. Google Sheets Automation

**Setup:** Service Account with Sheets + Drive API scopes.

**Sheet structure:**
- `Applied Jobs` — one row per application
- `Failed Jobs` — failed attempts for review
- `Daily Metrics` — one row per pipeline run
- `Resume Variants` — tracks which resume was used for each job

**Deduplication:** On startup, `TrackingAgent` loads all `apply_url` values already in the sheet. `is_duplicate(url)` is checked before every application attempt.

**Adding Google Sheets (first-time setup):**
1. Go to Google Cloud Console → Create Project
2. Enable Sheets API + Drive API
3. Create Service Account → download JSON key
4. Share your spreadsheet with the service account email
5. Set `GOOGLE_SERVICE_ACCOUNT_JSON=path/to/key.json`
6. Set `GOOGLE_SPREADSHEET_ID=your_sheet_id`

---

## 8. Slack Webhook Integration

**Setup:** Create an Incoming Webhook in your Slack workspace.
1. Go to `api.slack.com/apps` → Create App → Incoming Webhooks
2. Enable and add to a channel
3. Copy the Webhook URL to `SLACK_WEBHOOK_URL` in `.env`

**Message format:** Block Kit layout with:
- Header with date + runtime
- KPI grid (applied/failed/skipped/resume variants/success rate)
- Top match job highlight
- Error summary (if any)
- Context footer

---

## 9. Docker Deployment

```bash
# Build and start all services
docker-compose up --build -d

# View logs
docker-compose logs -f agent

# Trigger a dry run via API
curl -X POST http://localhost:8000/run/dry

# View dashboard
open http://localhost:8501
```

**Services:**
- `agent` (port 8000) — FastAPI + scheduler
- `dashboard` (port 8501) — Streamlit UI

**Volumes:**
- `./storage` — resume files + SQLite DB
- `./logs` — agent logs

---

## 10. Retry & Recovery Logic

**Failed applications** are stored in SQLite with `status=failed` and `retry_count`.

**RecoveryAgent** runs at the end of every pipeline:
1. Queries all `status=failed AND retry_count < MAX_RETRIES`
2. Applies exponential backoff: `retry_backoff ^ retry_count` seconds
3. After `MAX_RETRIES` exhausted, marks as permanently failed

**Tenacity decorators** on all API calls:
```python
@retry(
    stop=stop_after_attempt(3),
    wait=wait_exponential(min=2, max=10)
)
async def _call_deepseek(...):
    ...
```

---

## 11. Anti-Detection Strategies

**For LinkedIn / Browser automation:**
- Randomized delays between applications (`random.uniform(3, 7.5)s`)
- User-agent spoofing to mimic real Chrome
- Disable `navigator.webdriver` flag via JS injection
- Residential proxy rotation via Apify
- Screenshot on error for debugging
- Captcha detection: if captcha found, log and skip (don't retry)

**For Apify:**
- RESIDENTIAL proxy group
- Delay between keyword searches (`APIFY_RATE_LIMIT_DELAY`)
- Max results per actor run capped at 50

---

## 12. Logging & Monitoring

**loguru** for structured logging:
```python
from loguru import logger
logger.info("Message")  # stdout
logger.add("logs/agent.log", rotation="1 day", retention="30 days")
```

**Log levels:** DEBUG → INFO → WARNING → ERROR

**Key log events:**
- Pipeline start/end with stats
- Each job scored (company, score)
- Each resume tailored (ATS %, coverage %)
- Each application submitted/failed
- Slack notification sent/failed

---

## 13. Extending the System

### Adding a new job source (e.g., Indeed):
1. Create `integrations/indeed/client.py` with the same interface as `ApifyLinkedInScraper`
2. Update `JobDiscoveryAgent.run()` to call both scrapers and merge results
3. Add Indeed actor ID to `.env.example`

### Adding a new AI model:
- All LLM calls go through `ResumeTailor._call_deepseek()`
- Swap `base_url` and `api_key` to point at any OpenAI-compatible provider

### Adding more H1B signals:
- Edit `POSITIVE_SIGNALS` or `NEGATIVE_SIGNALS` dicts in `h1b_scoring_agent.py`
- Add companies to `KNOWN_H1B_SPONSORS` dict

### Adding cover letter generation:
- The `cover_letter` prompt is in `prompts/resume_tailor.py`
- Call `ResumeTailor._call_deepseek(system=COVER_LETTER_SYSTEM, user=...)` in the optimizer

---

## 14. Cost Estimate

| Component | Estimated Cost |
|---|---|
| Apify LinkedIn scraping (100 jobs/day) | ~$0.10/day |
| DeepSeek JD parsing (100 jobs × 500 tokens) | ~$0.01/day |
| DeepSeek resume tailoring (20 jobs × 1200 tokens) | ~$0.01/day |
| Google Sheets API | Free (within quota) |
| Slack webhook | Free |
| **Total** | **~$0.12/day → ~$3.60/month** |

---

## 15. Environment Variable Reference

| Variable | Required | Description |
|---|---|---|
| `DEEPSEEK_API_KEY` | ✅ | DeepSeek API key |
| `APIFY_API_TOKEN` | ✅ | Apify API token |
| `SLACK_WEBHOOK_URL` | ✅ | Slack webhook URL |
| `GOOGLE_SERVICE_ACCOUNT_JSON` | Optional | Path to Google SA JSON |
| `GOOGLE_SPREADSHEET_ID` | Optional | Sheets doc ID |
| `DAILY_APPLICATION_TARGET` | Optional | Default: 20 |
| `MIN_MATCH_SCORE` | Optional | Default: 65 |
| `SCHEDULER_CRON` | Optional | Default: `0 8 * * *` |
| `EASY_APPLY_ONLY` | Optional | Default: true |

---

*AI Job Application Agent — Developer Reference*
