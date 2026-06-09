# 🤖 AI Job Application Agent

Autonomous job search, resume tailoring, and application system — built for H1B candidates in Data & AI Engineering.

## What It Does

- **Searches LinkedIn daily** via Apify for Data Engineer / AI Engineer / Analytics roles
- **Scores H1B likelihood** for every company using signal detection + known-sponsor database
- **Tailors your resume** for each job using DeepSeek AI (ATS-optimized DOCX + PDF)
- **Applies automatically** via LinkedIn Easy Apply (with Selenium)
- **Tracks everything** in Google Sheets + local SQLite
- **Sends a Slack summary** after each run
- **Costs ~$3.60/month** to operate (Apify + DeepSeek)

---

## Quick Start (Local)

### 1. Prerequisites
```bash
python 3.11+
Chrome browser (for Selenium)
```

### 2. Clone & Install
```bash
cd job-ai-agent
pip install -r requirements.txt
python -m spacy download en_core_web_sm   # optional, for NLP
```

### 3. Configure
```bash
cp .env.example .env
# Edit .env with your keys:
#   DEEPSEEK_API_KEY=...
#   APIFY_API_TOKEN=...
#   SLACK_WEBHOOK_URL=...
```

### 4. Add Your Resume
```bash
# Copy your resume to the storage folder:
cp /path/to/your/resume.docx storage/master_resume.docx
```

### 5. Run a Dry Run (no actual applications)
```bash
python main.py &                      # Start the API server
curl -X POST http://localhost:8000/run/dry   # Trigger dry run
```

### 6. Open the Dashboard
```bash
streamlit run dashboard/app.py
# Open http://localhost:8501
```

---

## Docker Setup

```bash
# 1. Add your resume
cp /path/to/resume.docx storage/master_resume.docx

# 2. Configure environment
cp .env.example .env && nano .env

# 3. Build and start
docker-compose up --build -d

# API:       http://localhost:8000
# Dashboard: http://localhost:8501
```

---

## API Endpoints

| Method | Path | Description |
|---|---|---|
| GET | `/health` | API health check |
| POST | `/run` | Trigger full pipeline |
| POST | `/run/dry` | Dry run (no actual applies) |
| GET | `/stats` | Application statistics |
| GET | `/scheduler/status` | Next scheduled run |
| POST | `/scheduler/trigger` | Trigger pipeline now |

### Trigger a live run:
```bash
curl -X POST http://localhost:8000/run \
  -H "Content-Type: application/json" \
  -d '{"dry_run": false, "max_applications": 10}'
```

---

## Configuration

All settings in `.env`. Key variables:

```bash
DAILY_APPLICATION_TARGET=20       # Max applications per run
MIN_MATCH_SCORE=65                # Minimum composite score to apply
H1B_MIN_SCORE=40                  # Minimum H1B score to consider
SCHEDULER_CRON="0 8 * * *"       # Run every day at 8 AM
EASY_APPLY_ONLY=true              # Only Easy Apply jobs
POSTED_WITHIN_HOURS=48            # Only jobs posted in last 48h
JOB_SEARCH_KEYWORDS=Data Engineer,AI Engineer,Analytics Engineer
```

---

## Project Structure

```
job-ai-agent/
├── agents/                  # 8 specialized AI agents
│   ├── job_discovery_agent.py
│   ├── h1b_scoring_agent.py
│   ├── resume_optimization_agent.py
│   ├── ats_match_agent.py
│   ├── auto_apply_agent.py
│   ├── tracking_agent.py
│   ├── notification_agent.py
│   └── recovery_agent.py
├── resume_engine/           # Resume parsing + tailoring + generation
├── integrations/
│   ├── apify/               # LinkedIn scraping
│   ├── google/              # Google Sheets
│   └── slack/               # Slack notifications
├── prompts/                 # DeepSeek prompt templates
├── workflows/               # Pipeline orchestrator
├── scheduler/               # APScheduler cron
├── dashboard/               # Streamlit UI
├── storage/                 # Resumes + SQLite DB
├── config/settings.py       # Pydantic settings
├── models/schemas.py        # Data models
├── main.py                  # FastAPI entry point
├── docker-compose.yml
├── SKILLS.md                # Developer reference
└── .env.example
```

---

## Google Sheets Setup

1. Go to [Google Cloud Console](https://console.cloud.google.com)
2. Create a project → Enable **Sheets API** and **Drive API**
3. Create a **Service Account** → download JSON key
4. Create a Google Spreadsheet
5. Share it with the service account email (Editor access)
6. Set in `.env`:
   ```
   GOOGLE_SERVICE_ACCOUNT_JSON=path/to/service-account.json
   GOOGLE_SPREADSHEET_ID=your_spreadsheet_id
   ```

The agent will auto-create sheets: `Applied Jobs`, `Failed Jobs`, `Daily Metrics`, `Resume Variants`.

---

## Slack Setup

1. Go to [api.slack.com/apps](https://api.slack.com/apps)
2. Create App → Incoming Webhooks → Enable
3. Add to workspace channel
4. Copy Webhook URL → set `SLACK_WEBHOOK_URL` in `.env`

---

## Cost Breakdown (~$3.60/month)

| Service | Cost |
|---|---|
| Apify (100 jobs/day scraping) | ~$3/month |
| DeepSeek API (tailoring + scoring) | ~$0.50/month |
| Google Sheets API | Free |
| Slack | Free |

---

## Safety Features

- ✅ Dry-run mode — test without applying
- ✅ Deduplication — never applies to same job twice
- ✅ Max applications per run — configurable daily cap
- ✅ H1B filter — skips no-sponsorship companies
- ✅ Factual integrity — AI never fabricates experience
- ✅ Screenshot on error — debugging visibility
- ✅ Retry with backoff — recovers from transient failures

---

*Built for H1B candidates in Data & AI Engineering roles.*
