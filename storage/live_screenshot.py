"""
Live screenshot management for streaming Playwright automation to dashboard.
Saves the latest screenshot to a shared location for the API to serve.
"""
from pathlib import Path
import asyncio
from loguru import logger


SCREENSHOT_DIR = Path("logs/live_screenshots")
CURRENT_SCREENSHOT = SCREENSHOT_DIR / "current.png"


async def init_screenshot_dir() -> None:
    """Initialize the screenshot directory."""
    SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)


async def save_screenshot(page, job_id: str) -> bool:
    """
    Take a screenshot and save it for the dashboard to display.
    Returns True if successful, False otherwise.
    """
    try:
        await init_screenshot_dir()
        await page.screenshot(path=str(CURRENT_SCREENSHOT), full_page=False)
        return True
    except Exception as e:
        logger.debug(f"Failed to save screenshot: {e}")
        return False


async def get_latest_screenshot() -> Path | None:
    """Get the path to the latest screenshot, or None if not available."""
    if CURRENT_SCREENSHOT.exists():
        return CURRENT_SCREENSHOT
    return None


def clear_screenshot() -> None:
    """Clear the current screenshot (call after job completes)."""
    try:
        if CURRENT_SCREENSHOT.exists():
            CURRENT_SCREENSHOT.unlink()
    except Exception:
        pass
