"""
FastAPI Application Entry Point
Provides API endpoints to trigger, monitor, and manage the job agent.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from typing import Any, Dict

import uvicorn
from fastapi import BackgroundTasks, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from loguru import logger

import state
from config.settings import get_settings, reload_settings
from models.schemas import RunPipelineRequest, RunPipelineResponse
from scheduler.job_scheduler import JobAgentScheduler
from storage.database import ApplicationDB
from workflows.pipeline import JobApplicationPipeline


settings = get_settings()

# ─────────────────────────────────────────────
# Application Lifecycle
# ─────────────────────────────────────────────

scheduler: JobAgentScheduler | None = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Start the scheduler on startup, stop it on shutdown."""
    global scheduler

    # Initialize DB
    db = ApplicationDB()
    await db.init()
    logger.info("📦 Database initialized")

    # Start scheduler
    scheduler = JobAgentScheduler()
    scheduler.start()

    yield

    # Cleanup
    if scheduler:
        scheduler.stop()
    logger.info("👋 Job Agent API shutdown")


# ─────────────────────────────────────────────
# FastAPI App
# ─────────────────────────────────────────────

app = FastAPI(
    title="AI Job Application Agent",
    description="Autonomous job search, resume tailoring, and application system.",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

pipeline = JobApplicationPipeline()


# ─────────────────────────────────────────────
# Endpoints
# ─────────────────────────────────────────────

@app.get("/health")
async def health() -> Dict[str, str]:
    return {"status": "ok", "version": "1.0.0"}


@app.get("/status")
async def get_status() -> Dict[str, Any]:
    """Return whether a pipeline run is currently in progress."""
    return {
        "running": state.pipeline_running,
        "stop_requested": state.stop_requested,
        "mode": state.pipeline_mode,
    }


@app.get("/live-screenshot")
async def get_live_screenshot():
    """Serve the latest live screenshot from Playwright automation."""
    from storage.live_screenshot import get_latest_screenshot
    from fastapi.responses import FileResponse

    screenshot_path = await get_latest_screenshot()
    if not screenshot_path or not screenshot_path.exists():
        raise HTTPException(status_code=404, detail="No live screenshot available")
    return FileResponse(screenshot_path, media_type="image/png")


@app.post("/stop")
async def stop_pipeline() -> Dict[str, str]:
    """Signal the running pipeline to stop after the current job finishes."""
    if not state.pipeline_running:
        return {"status": "not_running", "message": "No pipeline is currently running"}
    state.stop_requested = True
    logger.info("🛑 Stop requested via /stop endpoint")
    return {"status": "stop_requested", "message": "Pipeline will stop after the current job completes"}


@app.post("/run")
async def run_pipeline(
    request: RunPipelineRequest,
    background_tasks: BackgroundTasks,
) -> Dict[str, str]:
    """
    Trigger the full job application pipeline in the background.
    Set dry_run=true to test without actually applying.
    Poll /status for progress and /stats for results.
    """
    if state.pipeline_running:
        raise HTTPException(status_code=409, detail="Pipeline is already running. POST /stop to cancel it first.")
    logger.info(f"📨 /run endpoint called | dry_run={request.dry_run}")

    async def _run(req: RunPipelineRequest) -> None:
        state.stop_requested = False
        state.pipeline_running = True
        state.pipeline_mode = "dry_run" if req.dry_run else "live"
        try:
            await pipeline.run(req)
        finally:
            state.pipeline_running = False
            state.pipeline_mode = ""
            state.stop_requested = False

    background_tasks.add_task(_run, request)
    mode = "dry_run" if request.dry_run else "live"
    return {"status": "triggered", "mode": mode, "message": "Pipeline started in background. Poll /status for progress."}


@app.post("/run/dry")
async def run_dry(background_tasks: BackgroundTasks) -> Dict[str, str]:
    """Quick dry-run trigger for testing. Runs in background — poll /status for progress."""
    if state.pipeline_running:
        raise HTTPException(status_code=409, detail="Pipeline is already running. POST /stop to cancel it first.")

    async def _run() -> None:
        state.stop_requested = False
        state.pipeline_running = True
        state.pipeline_mode = "dry_run"
        try:
            await pipeline.run(RunPipelineRequest(dry_run=True))
        finally:
            state.pipeline_running = False
            state.pipeline_mode = ""
            state.stop_requested = False

    background_tasks.add_task(_run)
    return {"status": "triggered", "mode": "dry_run", "message": "Dry-run started in background. Poll /status for progress."}


@app.get("/stats")
async def get_stats() -> Dict[str, Any]:
    """Get recent application statistics from the local database."""
    db = ApplicationDB()
    try:
        import aiosqlite
        async with aiosqlite.connect(db.db_path) as conn:
            conn.row_factory = aiosqlite.Row
            async with conn.execute(
                """
                SELECT status, COUNT(*) as count
                FROM applications
                GROUP BY status
                """
            ) as cursor:
                rows = await cursor.fetchall()
                status_counts = {row["status"]: row["count"] for row in rows}

            async with conn.execute(
                "SELECT COUNT(*) as total FROM applications"
            ) as cursor:
                total = (await cursor.fetchone())["total"]

        return {
            "total_applications": total,
            "by_status": status_counts,
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/debug/pipeline")
async def debug_pipeline() -> Dict[str, Any]:
    """
    Run each pipeline stage in isolation and report counts at each step.
    Use this to diagnose why jobs are being filtered out.
    """
    from agents.ats_match_agent import ATSMatchAgent
    from agents.h1b_scoring_agent import H1BScoringAgent
    from agents.job_discovery_agent import JobDiscoveryAgent
    from pathlib import Path

    s = get_settings()
    results: Dict[str, Any] = {"settings": {
        "min_match_score": s.min_match_score,
        "h1b_min_score": s.h1b_min_score,
        "daily_application_target": s.daily_application_target,
        "master_resume_exists": Path(s.master_resume_path).exists(),
        "openai_key_set": bool(s.openai_api_key),
        "openai_model": s.openai_model,
    }}

    try:
        # Stage 1: Discovery
        discovery = JobDiscoveryAgent()
        raw_jobs = await discovery.run(keywords=s.search_keywords_list[:2], max_results=20)
        results["stage_1_scraped"] = len(raw_jobs)
        results["sample_titles"] = [f"{j.title} @ {j.company}" for j in raw_jobs[:5]]

        # Stage 2: H1B
        h1b = H1BScoringAgent()
        h1b_scored = h1b.score_jobs_batch(raw_jobs)
        h1b_filtered = h1b.filter_by_h1b(h1b_scored)
        results["stage_2_after_h1b"] = len(h1b_filtered)
        results["h1b_scores"] = sorted(
            [{"job": f"{j.title}@{j.company}", "h1b": j.h1b_score} for j in h1b_scored],
            key=lambda x: x["h1b"], reverse=True
        )[:5]

        # Stage 3: ATS scoring
        ats = ATSMatchAgent()
        ranked = ats.score_and_rank(h1b_filtered)
        qualified = [j for j in ranked if j.total_score >= s.min_match_score]
        results["stage_3_after_ats"] = len(ranked)
        results["stage_3_qualified"] = len(qualified)
        results["score_distribution"] = {
            "min": round(min(j.total_score for j in ranked), 1) if ranked else 0,
            "avg": round(sum(j.total_score for j in ranked) / max(len(ranked), 1), 1),
            "max": round(max(j.total_score for j in ranked), 1) if ranked else 0,
        }
        results["top_scored"] = [
            {"job": f"{j.title}@{j.company}", "score": j.total_score,
             "skills": j.skills_match, "h1b": j.h1b_score}
            for j in ranked[:5]
        ]
        results["diagnosis"] = (
            "✅ Jobs are qualifying — pipeline is healthy" if qualified
            else f"❌ 0 jobs pass min_match_score={s.min_match_score} — "
                 f"lower it in settings or check scoring"
        )
    except Exception as e:
        import traceback
        results["error"] = str(e)
        results["traceback"] = traceback.format_exc()

    return results


@app.get("/debug/playwright")
async def debug_playwright(url: str = "https://boards.greenhouse.io/anthropic/jobs/4020305008") -> Dict[str, Any]:
    """
    Open a browser, navigate to a job URL, detect the ATS, and report what fields are found.
    Does NOT submit anything. Use this to verify Playwright is working.
    Pass ?url=<apply_url> to test a specific job.
    """
    import traceback
    try:
        from playwright.async_api import async_playwright
        result: Dict[str, Any] = {}

        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True, args=["--no-sandbox"])
            page = await browser.new_page(
                user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
            )
            await page.goto(url, wait_until="domcontentloaded", timeout=30000)
            await asyncio.sleep(2)

            final_url = page.url
            title = await page.title()

            from agents.playwright_apply_agent import detect_ats
            ats = detect_ats(final_url)

            # Find visible input fields
            inputs = await page.query_selector_all("input:not([type='hidden']), textarea, select")
            fields = []
            for inp in inputs[:20]:
                try:
                    name = await inp.get_attribute("name") or ""
                    id_  = await inp.get_attribute("id") or ""
                    ph   = await inp.get_attribute("placeholder") or ""
                    typ  = await inp.get_attribute("type") or "text"
                    fields.append({"name": name, "id": id_, "placeholder": ph, "type": typ})
                except Exception:
                    pass

            await browser.close()

        result = {
            "ok": True,
            "final_url": final_url,
            "page_title": title,
            "ats_detected": ats,
            "input_fields_found": len(fields),
            "sample_fields": fields[:10],
        }
        return result
    except Exception as e:
        return {"ok": False, "error": str(e), "traceback": traceback.format_exc()}


@app.post("/debug/test-apply")
async def test_apply_one(
    apply_url: str = "https://job-boards.greenhouse.io/mongodb/jobs/6217182",
    job_title: str = "Data Engineer",
    company: str = "TestCompany",
    submit: bool = False,
) -> Dict[str, Any]:
    """
    Test Playwright apply automation on ONE specific URL.
    Does NOT submit by default (submit=false). Set submit=true to actually press Submit.
    Use ?apply_url=... to test a real job.
    """
    import traceback
    from models.schemas import ApplicationStatus, JobApplication, ResumeVariant, RawJob, ScoredJob, WorkMode
    from agents.playwright_apply_agent import PlaywrightApplyAgent
    from pathlib import Path
    from uuid import uuid4

    s = get_settings()
    resume_path = s.master_resume_path
    if not Path(resume_path).exists():
        return {"error": f"Master resume not found at {resume_path}. Please add it."}

    # Build minimal ScoredJob + ResumeVariant
    job = ScoredJob(
        job_id="test-" + str(uuid4())[:8],
        title=job_title,
        company=company,
        location="New York, NY",
        description=f"{job_title} role at {company}",
        apply_url=apply_url,
        source="test",
        work_mode=WorkMode.UNKNOWN,
    )
    variant = ResumeVariant(
        job_id=job.job_id,
        company=company,
        job_title=job_title,
        pdf_path=resume_path,
        docx_path=resume_path,
    )
    application = JobApplication(job=job, resume_variant_id=variant.id)

    agent = PlaywrightApplyAgent()

    if not submit:
        # Just navigate and report - don't fill or submit
        try:
            from playwright.async_api import async_playwright
            async with async_playwright() as pw:
                browser = await pw.chromium.launch(headless=True, args=["--no-sandbox"])
                page = await browser.new_page(
                    user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
                )
                actual_url = await agent._resolve_url(page, apply_url)
                from agents.playwright_apply_agent import detect_ats
                ats = detect_ats(actual_url)
                await page.goto(actual_url, wait_until="domcontentloaded", timeout=30000)
                await asyncio.sleep(2)
                title = await page.title()
                inputs = await page.query_selector_all("input:not([type='hidden']), textarea, select")
                fields = []
                for inp in inputs[:15]:
                    try:
                        fields.append({
                            "name": await inp.get_attribute("name") or "",
                            "id": await inp.get_attribute("id") or "",
                            "type": await inp.get_attribute("type") or "text",
                        })
                    except Exception:
                        pass
                await browser.close()
            return {
                "resolved_url": actual_url,
                "page_title": title,
                "ats_detected": ats,
                "fields_found": len(fields),
                "fields": fields[:10],
                "note": "NOT submitted (submit=false). Set ?submit=true to actually apply.",
            }
        except Exception as e:
            return {"error": str(e), "traceback": traceback.format_exc()}
    else:
        # Full live apply
        try:
            await agent.apply(job=job, variant=variant, application=application)
            return {
                "status": application.status.value,
                "notes": application.notes,
                "applied_at": str(application.applied_at),
            }
        except Exception as e:
            return {
                "status": "failed",
                "error": str(e),
                "traceback": traceback.format_exc(),
            }


@app.post("/run/live-one")
async def run_live_one(background_tasks: BackgroundTasks, max_apps: int = 3) -> Dict[str, str]:
    """
    Run the LIVE pipeline (real Playwright) on the top N jobs only.
    Uses only 2 keywords to speed up discovery. Starts in background; check /stats after ~5 min.
    """
    if state.pipeline_running:
        raise HTTPException(status_code=409, detail="Pipeline is already running. POST /stop to cancel it first.")
    from models.schemas import RunPipelineRequest as Req
    s = get_settings()

    async def _run_and_reset(req: Req) -> None:
        state.stop_requested = False
        state.pipeline_running = True
        state.pipeline_mode = "live"
        try:
            await pipeline.run(req)
        finally:
            state.pipeline_running = False
            state.pipeline_mode = ""
            state.stop_requested = False

    req = Req(dry_run=False, max_applications=max_apps, keywords=s.search_keywords_list[:2])
    background_tasks.add_task(_run_and_reset, req)
    return {"status": "triggered", "message": f"LIVE pipeline started for top {max_apps} jobs (2 keywords)"}


@app.post("/debug/reset-db")
async def reset_db() -> Dict[str, Any]:
    """
    DELETE all rows from applications and discovered_jobs tables.
    Use this to clear stale dry-run data so dedup doesn't block fresh jobs.
    """
    import aiosqlite
    db = ApplicationDB()
    async with aiosqlite.connect(db.db_path) as conn:
        await conn.execute("DELETE FROM applications")
        await conn.execute("DELETE FROM discovered_jobs")
        await conn.execute("DELETE FROM daily_stats")
        await conn.commit()
    logger.info("🗑️  Database reset: all applications/discovered_jobs cleared")
    return {"reset": True, "message": "applications, discovered_jobs, and daily_stats cleared"}


@app.get("/debug/jobspy")
async def debug_jobspy() -> Dict[str, Any]:
    """
    Run JobSpy standalone (not inside the full pipeline) to verify it works.
    Tests 1 keyword, returns first 5 job titles.
    """
    import traceback
    from integrations.jobspy.client import JobSpyClient
    s = get_settings()
    client = JobSpyClient()
    try:
        jobs = await asyncio.get_running_loop().run_in_executor(
            None,
            lambda: client.search_jobs(
                keywords=["Data Engineer"],
                location=s.job_location,
                max_results=10,
                hours_old=s.posted_within_hours,
            )
        )
        return {
            "boards": client.boards,
            "count": len(jobs),
            "sample": [
                {
                    "title": f"{j.title} @ {j.company}",
                    "source": j.source,
                    "apply_url": j.apply_url,
                }
                for j in jobs[:8]
            ],
        }
    except Exception as e:
        return {"error": str(e), "traceback": traceback.format_exc()}


@app.post("/settings/reload")
async def reload_settings_endpoint() -> Dict[str, Any]:
    """Reload settings from .env without restarting the server."""
    s = reload_settings()
    return {
        "reloaded": True,
        "min_match_score": s.min_match_score,
        "h1b_min_score": s.h1b_min_score,
        "daily_application_target": s.daily_application_target,
    }


@app.get("/scheduler/status")
async def scheduler_status() -> Dict[str, Any]:
    """Check scheduler status and next run time."""
    global scheduler
    if not scheduler or not scheduler.scheduler.running:
        return {"running": False, "next_run": None}

    job = scheduler.scheduler.get_job("daily_job_agent")
    return {
        "running": True,
        "next_run": str(job.next_run_time) if job else None,
        "cron": settings.scheduler_cron,
    }


@app.post("/scheduler/trigger")
async def trigger_now(background_tasks: BackgroundTasks, dry_run: bool = False) -> Dict[str, str]:
    """Manually trigger the pipeline now (runs in background). Pass ?dry_run=true to test without applying."""
    global scheduler
    if scheduler:
        background_tasks.add_task(scheduler.run_now, dry_run)
        mode = "DRY RUN" if dry_run else "LIVE"
        return {"status": "triggered", "message": f"Pipeline started in background [{mode}]"}
    raise HTTPException(status_code=503, detail="Scheduler not initialized")


# ─────────────────────────────────────────────
# Entry Point
# ─────────────────────────────────────────────

if __name__ == "__main__":
    uvicorn.run(
        "main:app",
        host="0.0.0.0",
        port=8000,
        reload=False,
        log_level=settings.log_level.lower(),
    )
