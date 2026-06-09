"""
Slack Notification Integration
Sends rich daily summaries via Slack Incoming Webhooks.
"""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

import httpx
from loguru import logger

from datetime import datetime
from pathlib import Path

from config.settings import get_settings
from models.schemas import DailyRunStats, FeedbackInsight


class SlackNotifier:
    """Sends formatted Slack notifications via webhook."""

    def __init__(self) -> None:
        self.settings = get_settings()
        self.webhook_url = self.settings.slack_webhook_url
        self.channel = self.settings.slack_channel

    async def send_daily_summary(
        self, stats: DailyRunStats, feedback_insight: Optional["FeedbackInsight"] = None
    ) -> bool:
        """Send a rich daily completion summary to Slack."""
        blocks = self._build_summary_blocks(stats, feedback_insight)
        return await self._post({"blocks": blocks, "channel": self.channel})

    async def send_error_alert(self, error: str, context: str = "") -> bool:
        """Send an error alert to Slack."""
        message = {
            "channel": self.channel,
            "blocks": [
                {
                    "type": "section",
                    "text": {
                        "type": "mrkdwn",
                        "text": f"🚨 *Job Agent Error*\n```{error}```\n_{context}_",
                    },
                }
            ],
        }
        return await self._post(message)

    async def send_start_notification(self, keywords: List[str], location: str) -> bool:
        """Notify Slack when the pipeline starts."""
        message = {
            "channel": self.channel,
            "text": (
                f"🤖 *Job Agent Started*\n"
                f"Keywords: `{', '.join(keywords)}`\n"
                f"Location: `{location}`"
            ),
        }
        return await self._post(message)

    # ─────────────────────────────────────────
    # Block Builder
    # ─────────────────────────────────────────

    def _build_summary_blocks(
        self, stats: DailyRunStats, feedback_insight: Optional["FeedbackInsight"] = None
    ) -> List[Dict[str, Any]]:
        success_rate = (
            stats.applications_succeeded / max(stats.applications_attempted, 1) * 100
        )
        errors_text = "\n".join(f"• {e}" for e in stats.errors[:5]) or "None"

        blocks: List[Dict[str, Any]] = [
            # Header
            {
                "type": "header",
                "text": {
                    "type": "plain_text",
                    "text": "✅ Job Automation Completed",
                    "emoji": True,
                },
            },
            # Date
            {
                "type": "context",
                "elements": [
                    {
                        "type": "mrkdwn",
                        "text": f"📅 {stats.run_date.strftime('%A, %B %d %Y')} | "
                                f"⏱️ {stats.duration_seconds:.0f}s runtime",
                    }
                ],
            },
            {"type": "divider"},
            # Main stats
            {
                "type": "section",
                "fields": [
                    {"type": "mrkdwn", "text": f"*Applied:*\n`{stats.applications_succeeded}`"},
                    {"type": "mrkdwn", "text": f"*Skipped:*\n`{stats.applications_skipped}`"},
                    {"type": "mrkdwn", "text": f"*Failed:*\n`{stats.applications_failed}`"},
                    {"type": "mrkdwn", "text": f"*Jobs Scraped:*\n`{stats.jobs_scraped}`"},
                    {"type": "mrkdwn", "text": f"*Success Rate:*\n`{success_rate:.0f}%`"},
                    {"type": "mrkdwn", "text": f"*Resume Variants:*\n`{stats.resume_variants_created}`"},
                ],
            },
            {"type": "divider"},
            # Top match
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": (
                        f"🏆 *Top Match:* {stats.top_match_title} @ _{stats.top_match_company}_\n"
                        f"📊 *Avg Match Score:* `{stats.avg_match_score:.1f}%`"
                    ),
                },
            },
        ]

        # Errors (if any)
        if stats.errors:
            blocks.append({"type": "divider"})
            blocks.append({
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": f"⚠️ *Errors ({len(stats.errors)}):*\n{errors_text}",
                },
            })

        # Resume folder
        if stats.resume_variants_created > 0:
            today = stats.run_date.strftime("%Y-%m-%d")
            resume_folder = Path(self.settings.resume_output_dir) / today
            blocks.append({
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": f"📁 *Resumes saved to:* `{resume_folder}`",
                },
            })

        # Feedback insight (if available)
        if feedback_insight and feedback_insight.analysis:
            blocks.append({"type": "divider"})
            skip_text = (
                f" | Skipping: `{'`, `'.join(feedback_insight.ats_skip_list)}`"
                if feedback_insight.ats_skip_list else ""
            )
            blocks.append({
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": (
                        f"🧠 *Feedback Loop Analysis:*\n{feedback_insight.analysis}{skip_text}"
                    ),
                },
            })

        # Footer
        blocks.append({
            "type": "context",
            "elements": [
                {"type": "mrkdwn", "text": "📋 Google Sheet Updated | 🤖 Powered by GPT-4o-mini + JobRight"},
            ],
        })

        return blocks

    # ─────────────────────────────────────────
    # HTTP
    # ─────────────────────────────────────────

    async def _post(self, payload: Dict[str, Any]) -> bool:
        """POST to Slack webhook. Returns True on success."""
        if not self.webhook_url or "hooks.slack.com" not in self.webhook_url:
            logger.warning("⚠️  Slack webhook not configured. Skipping notification.")
            return False

        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.post(
                    self.webhook_url,
                    content=json.dumps(payload),
                    headers={"Content-Type": "application/json"},
                )
                resp.raise_for_status()
                logger.info("📣 Slack notification sent")
                return True
        except Exception as e:
            logger.error(f"Slack notification failed: {e}")
            return False
