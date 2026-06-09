"""
2Captcha solver integration.
Handles reCAPTCHA v2/v3 and image CAPTCHAs encountered during form submission.
Set TWOCAPTCHA_API_KEY in .env to enable. Leave blank to skip silently.
"""
from __future__ import annotations

import asyncio
import base64
import re
from typing import Optional

import httpx
from loguru import logger


_SUBMIT_URL = "https://2captcha.com/in.php"
_RESULT_URL = "https://2captcha.com/res.php"
_POLL_INTERVAL = 5       # seconds between polls
_MAX_WAIT = 120          # give up after 2 minutes


class CaptchaSolver:
    """
    Thin async wrapper around the 2Captcha REST API.
    All methods return None if no API key is configured.
    """

    def __init__(self, api_key: str) -> None:
        self.api_key = api_key.strip()
        self._http = httpx.AsyncClient(timeout=30.0)

    @property
    def enabled(self) -> bool:
        return bool(self.api_key)

    # ─────────────────────────────────────────
    # Public API
    # ─────────────────────────────────────────

    async def solve_recaptcha_v2(self, site_key: str, page_url: str) -> Optional[str]:
        """
        Solve a reCAPTCHA v2 challenge.
        Returns the g-recaptcha-response token, or None on failure.
        """
        if not self.enabled:
            return None

        logger.info(f"  🔐 Solving reCAPTCHA v2 via 2Captcha (sitekey={site_key[:16]}…)")
        try:
            resp = await self._http.post(_SUBMIT_URL, data={
                "key": self.api_key,
                "method": "userrecaptcha",
                "googlekey": site_key,
                "pageurl": page_url,
                "json": 1,
            })
            data = resp.json()
            if data.get("status") != 1:
                logger.warning(f"  2Captcha submit failed: {data}")
                return None

            captcha_id = data["request"]
            return await self._poll(captcha_id)

        except Exception as e:
            logger.warning(f"  2Captcha reCAPTCHA error: {e}")
            return None

    async def solve_image_captcha(self, image_bytes: bytes) -> Optional[str]:
        """
        Solve a simple image CAPTCHA (text recognition).
        Returns the recognized text, or None on failure.
        """
        if not self.enabled:
            return None

        logger.info("  🔐 Solving image CAPTCHA via 2Captcha")
        try:
            b64 = base64.b64encode(image_bytes).decode()
            resp = await self._http.post(_SUBMIT_URL, data={
                "key": self.api_key,
                "method": "base64",
                "body": b64,
                "json": 1,
            })
            data = resp.json()
            if data.get("status") != 1:
                logger.warning(f"  2Captcha submit failed: {data}")
                return None

            return await self._poll(data["request"])

        except Exception as e:
            logger.warning(f"  2Captcha image error: {e}")
            return None

    # ─────────────────────────────────────────
    # Browser Helpers
    # ─────────────────────────────────────────

    async def detect_and_solve(self, driver, page_url: str) -> bool:
        """
        Detect reCAPTCHA on the current page and solve it.
        Injects the token and triggers the callback.
        Returns True if a CAPTCHA was found and solved.
        """
        if not self.enabled:
            return False

        page_src = driver.page_source
        if "g-recaptcha" not in page_src and "recaptcha" not in page_src.lower():
            return False

        # Extract sitekey
        site_key = self._extract_sitekey(page_src)
        if not site_key:
            logger.warning("  reCAPTCHA detected but could not extract sitekey")
            return False

        token = await self.solve_recaptcha_v2(site_key, page_url)
        if not token:
            return False

        # Inject token into the hidden textarea and fire callback
        try:
            driver.execute_script(
                f"""
                document.getElementById('g-recaptcha-response').innerHTML = '{token}';
                document.getElementById('g-recaptcha-response').style.display = 'block';
                """
            )
            # Try to trigger the callback registered by the page
            driver.execute_script(
                f"""
                try {{
                    var widget = Object.keys(___grecaptcha_cfg.clients)[0];
                    var client = ___grecaptcha_cfg.clients[widget];
                    var keys = Object.keys(client);
                    for (var i = 0; i < keys.length; i++) {{
                        if (client[keys[i]] && typeof client[keys[i]].callback === 'function') {{
                            client[keys[i]].callback('{token}');
                            break;
                        }}
                    }}
                }} catch(e) {{}}
                """
            )
            logger.info("  ✅ reCAPTCHA token injected")
            await asyncio.sleep(1)
            return True
        except Exception as e:
            logger.warning(f"  Token injection failed: {e}")
            return False

    # ─────────────────────────────────────────
    # Internals
    # ─────────────────────────────────────────

    async def _poll(self, captcha_id: str) -> Optional[str]:
        """Poll 2Captcha until the solution is ready."""
        elapsed = 0
        while elapsed < _MAX_WAIT:
            await asyncio.sleep(_POLL_INTERVAL)
            elapsed += _POLL_INTERVAL
            try:
                resp = await self._http.get(_RESULT_URL, params={
                    "key": self.api_key,
                    "action": "get",
                    "id": captcha_id,
                    "json": 1,
                })
                data = resp.json()
                if data.get("status") == 1:
                    logger.info(f"  ✅ CAPTCHA solved in {elapsed}s")
                    return data["request"]
                if data.get("request") != "CAPCHA_NOT_READY":
                    logger.warning(f"  2Captcha poll error: {data}")
                    return None
            except Exception as e:
                logger.warning(f"  2Captcha poll error: {e}")
                return None

        logger.warning(f"  2Captcha timed out after {_MAX_WAIT}s")
        return None

    @staticmethod
    def _extract_sitekey(html: str) -> Optional[str]:
        for pattern in [
            r'data-sitekey=["\']([^"\']+)["\']',
            r'grecaptcha\.render\([^,]+,\s*\{[^}]*["\']sitekey["\']\s*:\s*["\']([^"\']+)["\']',
            r'"sitekey"\s*:\s*"([^"]+)"',
        ]:
            m = re.search(pattern, html)
            if m:
                return m.group(1)
        return None

    async def close(self) -> None:
        await self._http.aclose()
