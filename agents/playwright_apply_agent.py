"""
Playwright Apply Agent
======================
Real browser automation using Playwright (async).
Navigates to job application pages, fills forms, uploads resume, and submits.

Supports: Greenhouse, Lever, Workday, iCIMS, LinkedIn Easy Apply, and generic ATS.
"""
from __future__ import annotations

import asyncio
import json
import random
import re
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from loguru import logger
from openai import OpenAI

from config.settings import get_settings
from models.schemas import ApplicationStatus, JobApplication, ResumeVariant, ScoredJob
from storage.live_screenshot import save_screenshot, clear_screenshot


# ─────────────────────────────────────────────
# ATS URL Patterns
# ─────────────────────────────────────────────

ATS_PATTERNS: Dict[str, List[str]] = {
    "greenhouse":     ["greenhouse.io", "boards.greenhouse.io"],
    "lever":          ["lever.co", "jobs.lever.co"],
    "workday":        ["myworkdayjobs.com", "myworkday.com", "wd1.myworkday", "wd3.myworkday"],
    "icims":          ["icims.com"],
    "smartrecruiters":["smartrecruiters.com"],
    "ashby":          ["ashbyhq.com"],
    "jobvite":        ["jobvite.com"],
    "taleo":          ["taleo.net", "oracle.com/taleo"],
    "linkedin":       ["linkedin.com/jobs"],
}


def detect_ats(url: str) -> str:
    url_lower = url.lower()
    for ats, patterns in ATS_PATTERNS.items():
        if any(p in url_lower for p in patterns):
            return ats
    return "generic"


# ─────────────────────────────────────────────
# Agent
# ─────────────────────────────────────────────

class PlaywrightApplyAgent:
    """
    Applies to jobs using Playwright for browser automation.
    Each call opens a browser, navigates, fills the form, and closes.
    """

    def __init__(self) -> None:
        self.settings = get_settings()
        self.llm = OpenAI(api_key=self.settings.openai_api_key)

    async def apply(
        self,
        job: ScoredJob,
        variant: ResumeVariant,
        application: JobApplication,
        cover_letter_path: Optional[str] = None,
        learned_overrides: Optional[dict] = None,
    ) -> None:
        """
        Open a browser, navigate to the apply URL, fill and submit the form.
        learned_overrides: per-ATS dict of field→value learned from past failures.
        Raises on failure so the caller can mark the application FAILED.
        """
        from playwright.async_api import async_playwright

        async with async_playwright() as pw:
            browser = await pw.chromium.launch(
                headless=self.settings.browser_headless,
                args=[
                    "--no-sandbox",
                    "--disable-blink-features=AutomationControlled",
                    "--disable-infobars",
                ],
            )
            context = await browser.new_context(
                user_agent=(
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/124.0.0.0 Safari/537.36"
                ),
                viewport={"width": 1920, "height": 1080},
                locale="en-US",
            )
            page = await context.new_page()

            # Mask automation fingerprint
            await page.add_init_script(
                "Object.defineProperty(navigator, 'webdriver', {get: () => undefined})"
            )

            try:
                # Step 1: Resolve the real apply URL (follow redirects)
                actual_url = await self._resolve_url(page, job.apply_url)
                logger.info(f"  🌐 Resolved URL → {actual_url[:80]}")

                ats = detect_ats(actual_url)
                logger.info(f"  🏢 ATS detected: {ats.upper()}")

                # Only support Greenhouse and Lever — skip everything else
                if ats not in ("greenhouse", "lever"):
                    application.status = ApplicationStatus.SKIPPED
                    application.notes = f"Skipped: unsupported ATS '{ats}' (only Greenhouse/Lever)"
                    logger.info(f"  ⏭️  Skipping {job.company} — ATS is {ats}, not Greenhouse/Lever")
                    return

                # Step 2: Navigate to actual apply page
                await page.goto(actual_url, wait_until="domcontentloaded", timeout=30000)
                await asyncio.sleep(random.uniform(1.5, 2.5))

                # Handle cookie consent banners before form filling
                await self._handle_cookie_consent(page)

                await save_screenshot(page, job.job_id)  # Live feed: initial page

                # Step 3: Platform-specific form filling
                overrides = learned_overrides or {}
                if ats == "greenhouse":
                    await self._apply_greenhouse(page, variant, cover_letter_path, overrides.get("greenhouse", {}))
                elif ats == "lever":
                    await self._apply_lever(page, variant, cover_letter_path, overrides.get("lever", {}))
                elif ats == "workday":
                    await self._apply_workday(page, variant, cover_letter_path)
                elif ats == "ashby":
                    await self._apply_ashby(page, variant, cover_letter_path)
                elif ats == "linkedin":
                    await self._apply_linkedin_easy(page, variant)
                else:
                    await self._apply_generic(page, job, variant, cover_letter_path)

                application.status = ApplicationStatus.APPLIED
                application.applied_at = datetime.utcnow()
                application.notes = f"Applied via Playwright [{ats}]"
                logger.info(f"  ✅ Successfully submitted: {job.title} @ {job.company}")
                clear_screenshot()  # Clear live feed after successful apply

            except Exception as e:
                screenshot_path = None
                try:
                    screenshot_path = f"logs/error_{job.job_id[:20]}.png"
                    await page.screenshot(path=screenshot_path, full_page=True)
                    logger.debug(f"  📸 Screenshot: {screenshot_path}")
                except Exception:
                    pass
                raise RuntimeError(
                    f"{e}" + (f" [screenshot: {screenshot_path}]" if screenshot_path else "")
                ) from e

            finally:
                await browser.close()

    # ─────────────────────────────────────────
    # URL Resolution
    # ─────────────────────────────────────────

    async def _resolve_url(self, page, url: str) -> str:
        """
        Navigate to the given URL and return the real ATS apply URL.

        Handles:
          - jobright.ai/jobs/info/... → wait for JS render, intercept new-tab navigation
          - indeed.com/viewjob?jk=... → click "Apply now" to reach company ATS
          - linkedin.com/jobs/view/... → kept as-is (handled by _apply_linkedin_easy)
          - Direct ATS URLs           → returned immediately
        """
        DIRECT_ATS = ["greenhouse.io", "lever.co", "myworkdayjobs", "ashbyhq.com",
                      "icims.com", "smartrecruiters.com", "jobvite.com", "bamboohr.com",
                      "taleo.net", "successfactors", "jazz.co", "applytojob.com"]
        SKIP_HOSTS = ["linkedin.com"]

        # Already a direct ATS URL — no need to resolve
        if any(ats in url for ats in DIRECT_ATS):
            return url
        if any(h in url for h in SKIP_HOSTS):
            return url

        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=25000)
            await asyncio.sleep(2)
            await self._handle_cookie_consent(page)
            final_url = page.url

            # ── JobRight AI ─────────────────────────────────────────────────
            if "jobright.ai" in final_url:
                # Wait for React to render the job detail panel
                try:
                    await page.wait_for_load_state("networkidle", timeout=8000)
                except Exception:
                    pass

                # Strategy 1: find <a> links with ATS hostnames (static or JS-rendered)
                for ats_host in DIRECT_ATS:
                    try:
                        link = await page.query_selector(f"a[href*='{ats_host}']")
                        if link:
                            href = await link.get_attribute("href")
                            if href and href.startswith("http"):
                                logger.info(f"  JobRight ATS link found → {href[:70]}")
                                return href
                    except Exception:
                        pass

                # Strategy 2: intercept new tab that opens when Apply is clicked
                try:
                    async with page.context.expect_page(timeout=8000) as new_page_info:
                        apply_btn = await page.query_selector(
                            "button:text('Apply'), a:text('Apply'), "
                            "[data-testid='apply-button'], .apply-btn, "
                            "a:text('Apply Now'), button:text('Apply Now')"
                        )
                        if apply_btn:
                            await apply_btn.click()
                    new_page = await new_page_info.value
                    await new_page.wait_for_load_state("domcontentloaded", timeout=10000)
                    new_url = new_page.url
                    await new_page.close()
                    if new_url and "jobright.ai" not in new_url and new_url != "about:blank":
                        logger.info(f"  JobRight new-tab → {new_url[:70]}")
                        return new_url
                except Exception:
                    pass

                # Strategy 3: extract URL from page HTML via JavaScript
                try:
                    apply_url = await page.evaluate("""
                        () => {
                            const selectors = [
                                'a[href*="greenhouse"]', 'a[href*="lever.co"]',
                                'a[href*="myworkday"]', 'a[href*="ashby"]',
                                'a[href*="icims"]', 'a[href*="smartrecruiter"]',
                                'a[href*="jobvite"]', 'a[href*="bamboohr"]'
                            ];
                            for (const sel of selectors) {
                                const el = document.querySelector(sel);
                                if (el && el.href) return el.href;
                            }
                            return null;
                        }
                    """)
                    if apply_url:
                        logger.info(f"  JobRight JS extract → {apply_url[:70]}")
                        return apply_url
                except Exception:
                    pass

                logger.warning(f"  Could not resolve JobRight URL, skipping: {url[:60]}")
                return url

            # ── Indeed ──────────────────────────────────────────────────────
            if "indeed.com" in final_url:
                for selector in [
                    "a[href*='smartapply']",
                    "button:text('Apply now')", "a:text('Apply now')",
                    ".ia-IndeedApplyButton", "#indeedApplyButton",
                ]:
                    try:
                        btn = await page.query_selector(selector)
                        if btn and await btn.is_visible():
                            href = await btn.get_attribute("href")
                            if href and href.startswith("http") and "indeed.com" not in href:
                                return href
                            if not href:
                                try:
                                    async with page.context.expect_page(timeout=8000) as p_info:
                                        await btn.click()
                                    np = await p_info.value
                                    await np.wait_for_load_state("domcontentloaded", timeout=8000)
                                    new_url = np.url
                                    await np.close()
                                    if new_url and "indeed.com" not in new_url:
                                        return new_url
                                except Exception:
                                    pass
                    except Exception:
                        pass
                return final_url

            return final_url

        except Exception as e:
            logger.debug(f"  URL resolve error: {e}")
            return url

    # ─────────────────────────────────────────
    # Cookie Consent Handling
    # ─────────────────────────────────────────

    async def _handle_cookie_consent(self, page) -> None:
        """
        Automatically detect and accept cookie consent banners.
        Covers common patterns: Accept All, Accept, Agree, etc.
        """
        try:
            # Common cookie accept button selectors
            selectors = [
                "button:has-text('Accept All')",
                "button:has-text('Accept')",
                "button:has-text('Accept Cookies')",
                "button:has-text('Agree')",
                "button:has-text('Agree and Continue')",
                "button[id*='accept'], button[class*='accept']",
                "button[aria-label*='Accept']",
                "button[data-testid*='accept']",
                ".cookie-accept, .accept-cookies, .cookie-consent-accept",
                "button:text('I accept')",
                "button:text('OK')",
            ]

            for selector in selectors:
                try:
                    button = await page.query_selector(selector)
                    if button and await button.is_visible():
                        await button.click()
                        await asyncio.sleep(1)
                        logger.debug(f"  🍪 Accepted cookie consent")
                        return
                except Exception:
                    pass
        except Exception as e:
            logger.debug(f"  Cookie consent handling: {e}")

    # ─────────────────────────────────────────
    # Greenhouse
    # ─────────────────────────────────────────

    async def _apply_greenhouse(
        self, page, variant: ResumeVariant, cover_letter_path: Optional[str],
        learned_overrides: Optional[dict] = None,
    ) -> None:
        s = self.settings
        words = s.candidate_name.split()
        first_name = words[0]
        last_name = words[-1] if len(words) > 1 else ""

        # Apply learned field overrides first (highest priority, from graph memory)
        if learned_overrides:
            for field_name, value in learned_overrides.items():
                await self._fill_field(page, f"#{field_name}", value)
                await self._fill_field(page, f"[name='{field_name}']", value)

        # Core personal info — try multiple selector variants used by different Greenhouse tenants
        # Use triple_click+fill so browser autocomplete can't override the values
        await self._force_fill(page, "#first_name", first_name)
        await self._force_fill(page, "#last_name", last_name)
        await self._force_fill(page, "#email", s.candidate_email)
        await self._force_fill(page, "#phone", s.candidate_phone)

        # Preferred name (some Greenhouse tenants show this)
        await self._fill_field(page, "#preferred_name", first_name)

        # Location: Greenhouse uses different field IDs per tenant
        await self._fill_field(page, "#job_application_location", s.candidate_location)
        await self._fill_field(page, "#candidate-location", s.candidate_location)
        await self._fill_field(page, "#city", s.candidate_location.split(",")[0].strip())

        await save_screenshot(page, "greenhouse_personal_info")  # Live feed: personal info filled

        # Country: newer Greenhouse boards show a country autocomplete
        try:
            country_el = await page.query_selector("#country")
            if country_el and await country_el.is_visible():
                await country_el.fill("United States")
                await asyncio.sleep(0.5)
                # Pick first dropdown suggestion if it appears
                suggestion = await page.query_selector("[role='option']:first-child, .select2-option:first-child")
                if suggestion:
                    await suggestion.click()
        except Exception:
            pass

        # Resume upload — Greenhouse hides the <input type="file"> behind a custom button.
        # set_input_files works on hidden inputs in Playwright.
        await self._greenhouse_upload_resume(page, variant.pdf_path)
        await asyncio.sleep(3.0)  # give Greenhouse time to parse resume and auto-populate fields

        await save_screenshot(page, "greenhouse_resume_uploaded")  # Live feed: resume uploaded

        # Cover letter
        if cover_letter_path:
            inputs = await page.query_selector_all("input[type='file']")
            if len(inputs) > 1:
                await inputs[1].set_input_files(cover_letter_path)

        # Broad autofill handles LinkedIn URL, portfolio, custom questions
        await self._autofill_visible_fields(page)

        # EEO demographic dropdowns
        await asyncio.sleep(0.5)
        await self._fill_eeo_greenhouse(page)

        await save_screenshot(page, "greenhouse_before_submit")  # Live feed: form complete, before submit

        # Submit — Greenhouse uses different button selectors across tenants
        await self._click_submit(
            page,
            "#submit_app, [data-qa='btn-submit'], "
            "button[type='submit'], input[type='submit'], "
            "button:text('Submit Application'), button:text('Submit')"
        )
        await asyncio.sleep(3)
        await save_screenshot(page, "greenhouse_after_submit")  # Live feed: after submit
        await self._assert_no_error(page)

    async def _fill_eeo_greenhouse(self, page) -> None:
        """Fill EEO / demographic dropdowns on Greenhouse forms."""
        s = self.settings
        try:
            # Gender
            gender_sel = await page.query_selector("select#gender, select[id*='gender']")
            if gender_sel:
                opts = await gender_sel.evaluate("el => [...el.options].map(o => o.text)")
                best = self._best_option(opts, [s.candidate_gender, "Prefer not to say", "Decline"])
                if best:
                    await gender_sel.select_option(label=best)

            # Race/ethnicity
            race_sel = await page.query_selector("select#race, select[id*='race'], select[id*='ethnicity']")
            if race_sel:
                opts = await race_sel.evaluate("el => [...el.options].map(o => o.text)")
                best = self._best_option(opts, [s.candidate_race, "Asian", "Prefer not to say", "Decline"])
                if best:
                    await race_sel.select_option(label=best)

            # Veteran status
            vet_sel = await page.query_selector("select#veteran_status, select[id*='veteran']")
            if vet_sel:
                opts = await vet_sel.evaluate("el => [...el.options].map(o => o.text)")
                best = self._best_option(opts, ["I am not a protected veteran", "Not a veteran", "No", "Decline"])
                if best:
                    await vet_sel.select_option(label=best)

            # Disability
            dis_sel = await page.query_selector("select#disability_status, select[id*='disability']")
            if dis_sel:
                opts = await dis_sel.evaluate("el => [...el.options].map(o => o.text)")
                best = self._best_option(opts, ["No, I don't have a disability", "No", "Decline"])
                if best:
                    await dis_sel.select_option(label=best)

        except Exception as e:
            logger.debug(f"  EEO fill skipped: {e}")

    # ─────────────────────────────────────────
    # Lever
    # ─────────────────────────────────────────

    async def _apply_lever(
        self, page, variant: ResumeVariant, cover_letter_path: Optional[str],
        learned_overrides: Optional[dict] = None,
    ) -> None:
        s = self.settings

        # Apply learned field overrides first (highest priority, from graph memory)
        if learned_overrides:
            for field_name, value in learned_overrides.items():
                await self._fill_field(page, f"input[name='{field_name}']", value)
                await self._fill_field(page, f"#{field_name}", value)

        await self._fill_field(page, "input[name='name']", s.candidate_name)
        await self._fill_field(page, "input[name='email']", s.candidate_email)
        await self._fill_field(page, "input[name='phone']", s.candidate_phone)
        await self._fill_field(page, "input[name='location']", s.candidate_location)
        await self._fill_field(page, "input[name='org']", "")  # current company (optional)

        await self._upload_file(page, "input[type='file']", variant.pdf_path)

        if cover_letter_path:
            inputs = await page.query_selector_all("input[type='file']")
            if len(inputs) > 1:
                await inputs[1].set_input_files(cover_letter_path)

        await asyncio.sleep(1)

        await save_screenshot(page, "lever_personal_info")  # Live feed: personal info filled

        # Sponsorship question (common on Lever)
        await self._answer_sponsorship(page)

        await save_screenshot(page, "lever_before_submit")  # Live feed: before submit

        await self._click_submit(page, ".application-submit button, button[type='submit']")
        await asyncio.sleep(3)
        await save_screenshot(page, "lever_after_submit")  # Live feed: after submit
        await self._assert_no_error(page)

    # ─────────────────────────────────────────
    # Ashby HQ
    # ─────────────────────────────────────────

    async def _apply_ashby(
        self, page, variant: ResumeVariant, cover_letter_path: Optional[str]
    ) -> None:
        """Apply on Ashby HQ (ashbyhq.com) — clean single-page form."""
        s = self.settings
        words = s.candidate_name.split()

        # Wait for the form to load
        try:
            await page.wait_for_selector("input[name='_systemfield_name']", timeout=8000)
        except Exception:
            pass

        # Ashby uses _systemfield_ prefixed names
        await self._fill_field(page, "input[name='_systemfield_name']", s.candidate_name)
        await self._fill_field(page, "input[name='_systemfield_email']", s.candidate_email)
        await self._fill_field(page, "input[name='_systemfield_phone']", s.candidate_phone)
        await self._fill_field(page, "input[name='_systemfield_location']", s.candidate_location)

        # Also try generic selectors
        await self._fill_field(page, "input[placeholder*='Full name' i]", s.candidate_name)
        await self._fill_field(page, "input[placeholder*='Email' i]", s.candidate_email)
        await self._fill_field(page, "input[placeholder*='Phone' i]", s.candidate_phone)

        # Resume upload
        await self._upload_file(page, "input[type='file']", variant.pdf_path)
        await asyncio.sleep(1)

        # Autofill remaining visible fields
        await self._autofill_visible_fields(page)
        await self._answer_sponsorship(page)

        # Ashby submit button
        await self._click_submit(
            page,
            "button[data-testid='submit-application-button'], "
            "button:text('Submit Application'), button:text('Submit'), "
            "button[type='submit']"
        )
        await asyncio.sleep(3)
        await self._assert_no_error(page)

    # ─────────────────────────────────────────
    # Workday
    # ─────────────────────────────────────────

    async def _apply_workday(
        self, page, variant: ResumeVariant, cover_letter_path: Optional[str]
    ) -> None:
        """
        Workday multi-step form handler.
        Raises RuntimeError if account creation is required (can't automate without stored credentials).
        """
        s = self.settings

        # Click the main "Apply" button
        try:
            await page.click(
                "a[data-uxi-element-id*='applyButton'], button:text('Apply')",
                timeout=5000
            )
            await asyncio.sleep(2)
        except Exception:
            pass

        # Detect if Workday requires account creation — if so, we can't proceed
        page_text = (await page.content()).lower()
        if any(phrase in page_text for phrase in [
            "create account", "sign in to apply", "create a workday account",
            "sign in with workday"
        ]):
            raise RuntimeError(
                "Workday requires account creation — cannot auto-apply without stored credentials"
            )

        # Handle "Apply Manually" option (vs Apply with LinkedIn)
        try:
            manual_btn = await page.query_selector(
                "button:text('Apply Manually'), a:text('Apply Manually')"
            )
            if manual_btn:
                await manual_btn.click()
                await asyncio.sleep(2)
        except Exception:
            pass

        # Resume upload
        await self._upload_file(page, "input[type='file']", variant.pdf_path)
        await asyncio.sleep(2)

        submitted = False
        for step in range(10):
            await self._autofill_visible_fields(page)

            # Check for final Submit button
            try:
                submit = await page.query_selector(
                    "button[data-automation-id='bottom-navigation-next-button']:has-text('Submit'), "
                    "button:text('Submit')"
                )
                if submit and await submit.is_visible():
                    await submit.click()
                    submitted = True
                    break
            except Exception:
                pass

            next_clicked = await self._workday_next(page)
            if not next_clicked:
                break
            await asyncio.sleep(2)

        if not submitted:
            raise RuntimeError("Workday: reached end of steps without finding Submit button")

        await asyncio.sleep(3)

    async def _workday_next(self, page) -> bool:
        """Click Next/Continue/Submit on a Workday step. Returns True if clicked."""
        selectors = [
            "button[data-automation-id='bottom-navigation-next-button']",
            "button[data-automation-id='pageFooter'] button:last-child",
            "button:text('Next')",
            "button:text('Continue')",
            "button:text('Submit')",
            "button[type='submit']",
        ]
        for sel in selectors:
            try:
                btn = await page.query_selector(sel)
                if btn and await btn.is_visible():
                    await btn.click()
                    return True
            except Exception:
                pass
        return False

    # ─────────────────────────────────────────
    # LinkedIn Easy Apply
    # ─────────────────────────────────────────

    async def _apply_linkedin_easy(self, page, variant: ResumeVariant) -> None:
        """Handle LinkedIn Easy Apply modal."""
        s = self.settings

        # Click Easy Apply button
        try:
            await page.click(
                "button.jobs-apply-button, .jobs-s-apply button, button:has-text('Easy Apply')",
                timeout=8000
            )
            await asyncio.sleep(1.5)
        except Exception as e:
            raise RuntimeError(f"Could not find LinkedIn Easy Apply button: {e}")

        # Upload resume if prompted
        try:
            file_input = await page.query_selector("input[type='file']")
            if file_input:
                await file_input.set_input_files(variant.pdf_path)
                await asyncio.sleep(1)
        except Exception:
            pass

        # Step through modal pages
        for step in range(10):
            await asyncio.sleep(1)

            # Fill visible text/select fields
            await self._autofill_visible_fields(page)

            # Check for submit
            submit = await page.query_selector("button[aria-label='Submit application']")
            if submit and await submit.is_visible():
                await submit.click()
                await asyncio.sleep(2)
                return

            # Next step
            next_btn = await page.query_selector("button[aria-label='Continue to next step']")
            if next_btn and await next_btn.is_visible():
                await next_btn.click()
            else:
                break

    # ─────────────────────────────────────────
    # Generic / Unknown ATS (AI-powered)
    # ─────────────────────────────────────────

    async def _apply_generic(
        self,
        page,
        job: ScoredJob,
        variant: ResumeVariant,
        cover_letter_path: Optional[str],
    ) -> None:
        """
        For unknown ATS platforms:
        1. Find and click an Apply button if we're on a job-details page
        2. Extract visible form fields, use OpenAI to map values
        3. Upload resume, fill fields, submit
        """
        # ── Step 1: Click Apply button if job-detail page ─────────────────
        apply_selectors = [
            "a:text-is('Apply Now')", "a:text-is('Apply')",
            "button:text-is('Apply Now')", "button:text-is('Apply')",
            "a[href*='apply']", "button[id*='apply' i]",
            ".apply-button", "#apply-button",
        ]
        for sel in apply_selectors:
            try:
                btn = await page.query_selector(sel)
                if btn and await btn.is_visible():
                    async with page.expect_navigation(timeout=8000):
                        await btn.click()
                    await asyncio.sleep(2)
                    break
            except Exception:
                pass

        # ── Step 2: Upload resume ─────────────────────────────────────────
        await self._upload_file(page, "input[type='file']", variant.pdf_path)
        await asyncio.sleep(1)

        # ── Step 3: Fill fields (heuristic + LLM) ────────────────────────
        # Always run heuristic autofill first (fast, covers common fields)
        await self._autofill_visible_fields(page)

        # Then use OpenAI to fill any remaining unmapped fields
        fields = await self._extract_fields(page)
        if fields:
            fill_map = await self._llm_map_fields(fields, job)
            for selector, value in fill_map.items():
                try:
                    await page.fill(selector, str(value))
                    await asyncio.sleep(0.2)
                except Exception:
                    pass

        await self._answer_sponsorship(page)
        await self._click_submit(
            page,
            "button[type='submit'], input[type='submit'], "
            "button:text('Submit'), button:text('Submit Application')"
        )
        await asyncio.sleep(3)
        await self._assert_no_error(page)

    # ─────────────────────────────────────────
    # Smart Field Autofill
    # ─────────────────────────────────────────

    async def _autofill_visible_fields(self, page) -> None:
        """Fill common fields by label/placeholder/name heuristics."""
        s = self.settings
        words = s.candidate_name.split()
        first_name = words[0]
        last_name = words[-1] if len(words) > 1 else ""

        loc_parts = s.candidate_location.split(",")
        city = loc_parts[0].strip() if loc_parts else s.candidate_location
        state = loc_parts[1].strip() if len(loc_parts) > 1 else ""

        mappings = [
            # (selector patterns, value)
            (["input[name*='first'][type='text']", "input[id*='first'][type='text']",
              "input[placeholder*='First'][type='text']",
              "input[name='resumator-firstname-value']"], first_name),
            (["input[name*='last'][type='text']", "input[id*='last'][type='text']",
              "input[placeholder*='Last'][type='text']",
              "input[name='resumator-lastname-value']"], last_name),
            (["input[type='email']", "input[name*='email']", "input[id*='email']",
              "input[name='resumator-email-value']"], s.candidate_email),
            (["input[type='tel']", "input[name*='phone']", "input[id*='phone']",
              "input[placeholder*='phone' i]",
              "input[name='resumator-phone-value']"], s.candidate_phone),
            # City
            (["input[name*='city']", "input[id*='city']", "input[placeholder*='city' i]",
              "input[name='resumator-city-value']"], city),
            # State
            (["input[name*='state']", "input[id*='state']",
              "input[name='resumator-state-value']"], state),
            # Location / full address line
            (["input[name*='location']", "input[id*='location']",
              "input[placeholder*='location' i]"], s.candidate_location),
        ]

        # Zip code — extract 5-digit code from candidate_location if present
        zip_code = ""
        for part in s.candidate_location.replace(",", " ").split():
            if part.isdigit() and len(part) == 5:
                zip_code = part
                break
        mappings += [
            (["input[name*='zip']", "input[id*='zip']", "input[name*='postal']",
              "input[id*='postal']", "input[name='resumator-postal-value']"], zip_code),
        ]

        for selectors, value in mappings:
            for sel in selectors:
                try:
                    el = await page.query_selector(sel)
                    if el and await el.is_visible() and value:
                        current = await el.input_value()
                        if not current:  # don't overwrite pre-filled
                            await el.fill(str(value))
                            await asyncio.sleep(0.15)
                        break
                except Exception:
                    pass

    async def _answer_sponsorship(self, page) -> None:
        """Answer visa/sponsorship questions (Yes, we need sponsorship)."""
        s = self.settings
        if not s.requires_sponsorship:
            return
        try:
            # <select> dropdowns (Greenhouse and others use these for custom visa questions)
            selects = await page.query_selector_all("select")
            for sel_el in selects:
                label = await self._get_label_text(page, sel_el)
                if any(kw in label.lower() for kw in ["sponsor", "visa", "authorization", "work auth"]):
                    opts = await sel_el.evaluate("el => [...el.options].map(o => o.text)")
                    best = self._best_option(opts, ["Yes", "Will require", "Require sponsorship"])
                    if best:
                        await sel_el.select_option(label=best)
        except Exception:
            pass
        try:
            # Radio buttons (Lever, generic)
            radios = await page.query_selector_all("input[type='radio']")
            for radio in radios:
                label = await self._get_label_text(page, radio)
                if any(kw in label.lower() for kw in ["yes", "will require", "sponsorship"]):
                    if not await radio.is_checked():
                        await radio.click()
                        break
        except Exception:
            pass

    # ─────────────────────────────────────────
    # OpenAI Field Mapping
    # ─────────────────────────────────────────

    async def _extract_fields(self, page) -> List[Dict]:
        """Extract visible input fields from the current page."""
        try:
            return await page.evaluate("""() => {
                const fields = [];
                const inputs = document.querySelectorAll('input:not([type="hidden"]):not([type="file"]):not([type="submit"]), textarea, select');
                inputs.forEach(el => {
                    if (!el.offsetParent) return;  // skip hidden
                    const label = (
                        document.querySelector(`label[for="${el.id}"]`)?.innerText ||
                        el.placeholder || el.name || el.id || ''
                    ).trim().substring(0, 80);
                    if (label) {
                        fields.push({
                            selector: el.id ? `#${el.id}` : (el.name ? `[name="${el.name}"]` : ''),
                            label: label,
                            type: el.tagName.toLowerCase(),
                            inputType: el.type || '',
                        });
                    }
                });
                return fields.slice(0, 20);
            }""")
        except Exception:
            return []

    async def _llm_map_fields(self, fields: List[Dict], job: ScoredJob) -> Dict[str, str]:
        """Ask OpenAI which values to fill for each form field."""
        s = self.settings
        candidate = {
            "name": s.candidate_name,
            "email": s.candidate_email,
            "phone": s.candidate_phone,
            "location": s.candidate_location,
            "visa_status": s.visa_status,
            "requires_sponsorship": s.requires_sponsorship,
            "applying_for": f"{job.title} at {job.company}",
        }
        prompt = f"""You are filling a job application for:
{json.dumps(candidate, indent=2)}

Form fields:
{json.dumps(fields, indent=2)}

Return ONLY a JSON object mapping CSS selector → value.
Only include fields you can fill from the candidate data.
Skip file, submit, demographic/EEO fields.
Example: {{"#email": "user@example.com", "[name=\\"phone\\"]": "555-1234"}}"""

        try:
            resp = await asyncio.to_thread(
                lambda: self.llm.chat.completions.create(
                    model=s.openai_model,
                    messages=[{"role": "user", "content": prompt}],
                    response_format={"type": "json_object"},
                    temperature=0.1,
                ).choices[0].message.content
            )
            return json.loads(resp or "{}")
        except Exception as e:
            logger.debug(f"  LLM field map failed: {e}")
            return {}

    # ─────────────────────────────────────────
    # Helpers
    # ─────────────────────────────────────────

    async def _fill_field(self, page, selector: str, value: str) -> None:
        """Fill a field if it exists and value is non-empty."""
        if not value:
            return
        try:
            el = await page.query_selector(selector)
            if el and await el.is_visible():
                await el.fill(value)
                await asyncio.sleep(0.1)
        except Exception:
            pass

    async def _force_fill(self, page, selector: str, value: str) -> None:
        """Fill a field, clearing browser autocomplete by triple-clicking first."""
        if not value:
            return
        try:
            el = await page.query_selector(selector)
            if el and await el.is_visible():
                await el.click(click_count=3)  # select all existing text
                await el.fill(value)
                # Dispatch input/change so frameworks (React, Vue) register the value
                await el.evaluate("el => { el.dispatchEvent(new Event('input', {bubbles:true})); el.dispatchEvent(new Event('change', {bubbles:true})); }")
                await asyncio.sleep(0.15)
        except Exception:
            pass

    async def _greenhouse_upload_resume(self, page, file_path: str) -> None:
        """Upload resume on Greenhouse — handles the hidden file input behind their custom button."""
        if not file_path or not Path(file_path).exists():
            logger.warning(f"  ⚠️  Resume not found: {file_path}")
            return
        try:
            # Greenhouse puts a hidden <input type="file" id="resume"> under a styled button.
            # set_input_files works on hidden inputs in Playwright.
            selectors = ["#resume", "input[id*='resume'][type='file']", "input[type='file']"]
            for sel in selectors:
                el = await page.query_selector(sel)
                if el:
                    await el.set_input_files(file_path)
                    logger.debug(f"  📎 Uploaded resume via {sel}")
                    return
            logger.warning("  ⚠️  No file input found for resume upload")
        except Exception as e:
            logger.warning(f"  ⚠️  Resume upload failed: {e}")

    async def _upload_file(self, page, selector: str, file_path: str) -> None:
        """Set a file upload input."""
        if not file_path or not Path(file_path).exists():
            logger.warning(f"  ⚠️  Resume file not found: {file_path}")
            return
        try:
            inputs = await page.query_selector_all(selector)
            if inputs:
                await inputs[0].set_input_files(file_path)
                await asyncio.sleep(1.5)
                logger.debug(f"  📎 Uploaded: {file_path}")
        except Exception as e:
            logger.warning(f"  ⚠️  Upload failed: {e}")

    async def _click_submit(self, page, selector: str) -> None:
        """Click the first visible submit button matching selector."""
        for sel in selector.split(","):
            sel = sel.strip()
            try:
                btn = await page.query_selector(sel)
                if btn and await btn.is_visible():
                    await btn.click()
                    return
            except Exception:
                pass
        raise RuntimeError(f"No submit button found ({selector})")

    async def _assert_no_error(self, page) -> None:
        """Check page for obvious error messages after submit."""
        try:
            content = (await page.content()).lower()
            error_signals = [
                "error occurred", "something went wrong", "invalid email", "required field",
                "please complete this field", "this field is required", "there was a problem",
                "application could not be submitted", "please fill in", "cannot be blank",
            ]
            for signal in error_signals:
                if signal in content:
                    raise RuntimeError(f"Form submission error detected: '{signal}'")
        except RuntimeError:
            raise
        except Exception:
            pass

    async def _get_label_text(self, page, element) -> str:
        """Get the label text associated with a form element."""
        try:
            el_id = await element.get_attribute("id")
            if el_id:
                label = await page.query_selector(f"label[for='{el_id}']")
                if label:
                    return await label.inner_text()
            return await element.get_attribute("name") or ""
        except Exception:
            return ""

    def _best_option(self, options: List[str], preferences: List[str]) -> Optional[str]:
        """Find the best matching option from a list of preferences."""
        pref_lower = [p.lower() for p in preferences]
        for pref in pref_lower:
            for opt in options:
                if pref in opt.lower():
                    return opt
        return None
