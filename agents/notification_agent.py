"""
Notification Agent — wraps Slack sending with rich summaries.
"""
from __future__ import annotations

from typing import List, Optional

from loguru import logger

from integrations.slack.notifier import SlackNotifier
from models.schemas import DailyRunStats, FeedbackInsight


class NotificationAgent:
    def __init__(self) -> None:
        self.notifier = SlackNotifier()

    async def send_start(self, keywords: List[str], location: str) -> None:
        await self.notifier.send_start_notification(keywords, location)

    async def send_completion(
        self, stats: DailyRunStats, feedback_insight: Optional[FeedbackInsight] = None
    ) -> None:
        success = await self.notifier.send_daily_summary(stats, feedback_insight=feedback_insight)
        if not success:
            logger.info("📋 Daily stats (Slack unavailable):")
            logger.info(f"   Applied: {stats.applications_succeeded}")
            logger.info(f"   Failed:  {stats.applications_failed}")
            logger.info(f"   Avg Score: {stats.avg_match_score:.1f}")
            if feedback_insight and feedback_insight.analysis:
                logger.info(f"   Feedback: {feedback_insight.analysis}")

    async def send_error(self, error: str, context: str = "") -> None:
        await self.notifier.send_error_alert(error, context)
