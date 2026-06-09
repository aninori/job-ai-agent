"""
External Apply Agent
Handles job applications on external ATS portals (Greenhouse, Lever, Workday, generic).
Uses Selenium + OpenAI LLM for intelligent form filling, including EEO/demographic fields.
"""
from __future__ import annotations

import asyncio
import json
import random
from datetime import datetime
from typing import Dict, List, Optional, Tuple

from openai import OpenAI
from loguru import logger

from config.settings import get_settings
from integrations.captcha.solver import CaptchaSolver
from models.schemas import ApplicationStatus, JobApplication, ResumeVariant, ScoredJob


# ─────────────────────────────────────────────
# ATS Detection
# ─────────────────────────────────────────────

ATS_URL_PATTERNS: Dict[str, List[str]] = {
    "greenhouse": ["greenhouse.io", "boards.greenhouse.io"],
    "lever":      ["lever.co"],
    "workday":    ["myworkdayjobs.com", "myworkday.com", "wd1.myworkday", "wd3.myworkday", "wd5.myworkday"],
    "icims":      ["icims.com"],
    "smartrecruiters": ["smartrecruiters.com"],
    "ashby":      ["ashbyhq.com"],
    "jobvite":    ["jobvite.com"],
    "bamboohr":   ["bamboohr.com/jobs"],
}

def _race_prefs(race: str) -> List[str]:
    """Build ordered match list for race/ethnicity dropdowns."""
    base = [race]
    if "asian" in race.lower():
        base += ["Asian or Pacific Islander", "Two or More Races"]
    base += ["Prefer Not to Say", "Decline to State", "I choose not to self identify"]
    return base


def _gender_prefs(gender: str) -> List[str]:
    base = [gender]
    if gender.lower() == "male":
        base += ["Man"]
    elif gender.lower() == "female":
        base += ["Woman"]
    base += ["Prefer Not to Say", "Decline to State"]
    return base


_VETERAN_DEFAULT = ["I am not a protected veteran", "Not a protected veteran", "No"]
_DISABILITY_DEFAULT = ["No, I don't have a disability", "No, I Don't Have a Disability", "No"]
_SPONSORSHIP_YES = ["Yes", "I will require sponsorship", "Will require sponsorship"]


# ─────────────────────────────────────────────
# Agent
# ─────────────────────────────────────────────

class ExternalApplyAgent:
    """
    Applies to jobs on external company portals.
    Dispatches to platform-specific handlers; falls back to LLM-assisted generic fill.
    """

    def __init__(self) -> None:
        self.settings = get_settings()
        self.llm = OpenAI(api_key=self.settings.openai_api_key)
        self.captcha = CaptchaSolver(self.settings.twocaptcha_api_key)

    # ─────────────────────────────────────────
    # Public
    # ─────────────────────────────────────────

    def detect_ats(self, url: str) -> str:
        url_lower = url.lower()
        for ats, patterns in ATS_URL_PATTERNS.items():
            if any(p in url_lower for p in patterns):
                return ats
        return "generic"

    async def apply(
        self,
        driver,
        job: ScoredJob,
        variant: ResumeVariant,
        application: JobApplication,
    ) -> None:
        """
        Navigate to job URL and complete the application.
        Raises on unrecoverable failure so the caller can mark status FAILED.
        """
        ats = self.detect_ats(job.apply_url)
        logger.info(f"  🌐 External apply [{ats.upper()}]: {job.title} @ {job.company}")

        try:
            driver.get(job.apply_url)
            await asyncio.sleep(random.uniform(2.0, 3.5))

            if ats == "greenhouse":
                await self._apply_greenhouse(driver, variant)
            elif ats == "lever":
                await self._apply_lever(driver, variant)
            elif ats == "workday":
                await self._apply_workday(driver, variant)
            else:
                await self._apply_generic_llm(driver, job, variant)

            application.status = ApplicationStatus.APPLIED
            application.applied_at = datetime.utcnow()
            application.notes = f"External apply via {ats}"

        except Exception:
            try:
                driver.save_screenshot(f"logs/error_{job.job_id}.png")
            except Exception:
                pass
            raise

    # ─────────────────────────────────────────
    # Platform Handlers
    # ─────────────────────────────────────────

    async def _apply_greenhouse(self, driver, variant: ResumeVariant) -> None:
        """Greenhouse boards.greenhouse.io form."""
        from selenium.webdriver.common.by import By
        from selenium.webdriver.support import expected_conditions as EC
        from selenium.webdriver.support.ui import WebDriverWait

        wait = WebDriverWait(driver, 15)
        s = self.settings
        name_parts = s.candidate_name.split(maxsplit=1)

        self._fill("#first_name", name_parts[0], driver)
        self._fill("#last_name", name_parts[1] if len(name_parts) > 1 else "", driver)
        self._fill("#email", s.candidate_email, driver)
        self._fill("#phone", s.candidate_phone, driver)
        self._fill("#job_application_location", s.candidate_location, driver)

        self._upload("input[type='file']", variant.pdf_path, driver)
        await asyncio.sleep(1.5)

        await self._fill_demographics(driver)
        await self.captcha.detect_and_solve(driver, driver.current_url)

        submit = wait.until(
            EC.element_to_be_clickable((By.CSS_SELECTOR, "#submit_app, [data-qa='btn-submit'], [type='submit']"))
        )
        submit.click()
        await asyncio.sleep(3)
        self._assert_no_errors(driver)

    async def _apply_lever(self, driver, variant: ResumeVariant) -> None:
        """Lever jobs.lever.co form."""
        from selenium.webdriver.common.by import By
        from selenium.webdriver.support import expected_conditions as EC
        from selenium.webdriver.support.ui import WebDriverWait

        wait = WebDriverWait(driver, 15)
        s = self.settings

        self._fill("input[name='name']", s.candidate_name, driver)
        self._fill("input[name='email']", s.candidate_email, driver)
        self._fill("input[name='phone']", s.candidate_phone, driver)
        self._fill("input[name='location']", s.candidate_location, driver)

        self._upload("input[type='file']", variant.pdf_path, driver)
        await asyncio.sleep(1.5)

        # Lever EEO section (optional — appears at bottom)
        await self._fill_demographics(driver)
        await self.captcha.detect_and_solve(driver, driver.current_url)

        submit = wait.until(
            EC.element_to_be_clickable((By.CSS_SELECTOR, ".application-btn, [type='submit']"))
        )
        submit.click()
        await asyncio.sleep(3)
        self._assert_no_errors(driver)

    async def _apply_workday(self, driver, variant: ResumeVariant) -> None:
        """
        Workday multi-step wizard (best-effort).
        Handles: account creation → resume upload → personal info → self-identify → review.
        """
        from selenium.webdriver.common.by import By
        from selenium.webdriver.support import expected_conditions as EC
        from selenium.webdriver.support.ui import WebDriverWait

        wait = WebDriverWait(driver, 20)
        s = self.settings

        # Click the main "Apply" button on the job page
        try:
            apply_btn = wait.until(
                EC.element_to_be_clickable(
                    (By.CSS_SELECTOR, "[data-automation-id='applyButton'], .apply-button, [aria-label*='Apply']")
                )
            )
            apply_btn.click()
            await asyncio.sleep(2)
        except Exception:
            logger.warning("  ⚠️  Workday: could not find Apply button — proceeding on current page")

        # Handle account modal (create account or guest)
        await self._workday_handle_account(driver)

        # Step through the wizard
        max_steps = 12
        for step in range(max_steps):
            await asyncio.sleep(random.uniform(1.5, 2.5))
            page_src = driver.page_source.lower()

            # Resume upload step
            if "resume" in page_src or "cv" in page_src:
                file_inputs = driver.find_elements(By.CSS_SELECTOR, "input[type='file']")
                if file_inputs:
                    file_inputs[0].send_keys(variant.pdf_path)
                    await asyncio.sleep(2)

            # Personal info step
            if "first name" in page_src or "fname" in page_src:
                name_parts = s.candidate_name.split(maxsplit=1)
                self._fill_by_label("First Name", name_parts[0], driver)
                self._fill_by_label("Last Name", name_parts[1] if len(name_parts) > 1 else "", driver)
                self._fill_by_label("Email", s.candidate_email, driver)
                self._fill_by_label("Phone", s.candidate_phone, driver)

            # Self-identify / demographics step
            if any(kw in page_src for kw in ["self identify", "equal opportunity", "gender", "race", "veteran"]):
                await self._fill_demographics(driver)

            # Sponsorship question
            if "sponsor" in page_src:
                await self._answer_sponsorship(driver)

            # Look for Next/Continue/Submit button
            done = await self._workday_advance(driver)
            if done:
                break

        await asyncio.sleep(2)
        self._assert_no_errors(driver)

    async def _apply_generic_llm(
        self, driver, job: ScoredJob, variant: ResumeVariant
    ) -> None:
        """
        LLM-assisted fallback for unknown ATS platforms.
        Extracts visible form fields, asks Gemini what to fill, then executes.
        """
        from selenium.webdriver.common.by import By
        from selenium.webdriver.support import expected_conditions as EC
        from selenium.webdriver.support.ui import WebDriverWait

        wait = WebDriverWait(driver, 15)
        s = self.settings

        # First: try to upload resume wherever there's a file input
        self._upload("input[type='file']", variant.pdf_path, driver)
        await asyncio.sleep(1.5)

        # Extract form fields
        fields = self._extract_form_fields(driver)
        if not fields:
            raise RuntimeError("No form fields found on page")

        # Ask Gemini to map fields → values
        fill_map = await self._llm_map_fields(fields, job)

        # Execute fills
        for selector, value in fill_map.items():
            try:
                self._fill(selector, value, driver)
                await asyncio.sleep(0.3)
            except Exception as e:
                logger.debug(f"  Could not fill {selector}: {e}")

        # Demographic fields
        await self._fill_demographics(driver)
        await self._answer_sponsorship(driver)

        # Submit
        try:
            submit = wait.until(
                EC.element_to_be_clickable((By.CSS_SELECTOR, "[type='submit'], .submit-btn, #submit"))
            )
            submit.click()
            await asyncio.sleep(3)
        except Exception:
            logger.warning("  ⚠️  Generic: could not find submit button")

        self._assert_no_errors(driver)

    # ─────────────────────────────────────────
    # Demographic / EEO Filling
    # ─────────────────────────────────────────

    async def _fill_demographics(self, driver) -> None:
        """Scan for EEO/demographic dropdowns and selects on the current page."""
        from selenium.webdriver.common.by import By
        from selenium.webdriver.support.ui import Select

        s = self.settings
        race_prefs = _race_prefs(s.candidate_race)
        gender_prefs = _gender_prefs(s.candidate_gender)

        selects = driver.find_elements(By.TAG_NAME, "select")
        for sel_el in selects:
            try:
                label_text = self._get_label_for(sel_el, driver).lower()
                select = Select(sel_el)
                options = [o.text.strip() for o in select.options]

                if any(k in label_text for k in ["race", "ethnicity"]):
                    self._pick_best_option(select, options, race_prefs)

                elif "gender" in label_text or "sex" in label_text:
                    self._pick_best_option(select, options, gender_prefs)

                elif "veteran" in label_text:
                    self._pick_best_option(select, options, _VETERAN_DEFAULT)

                elif "disability" in label_text or "disabled" in label_text:
                    self._pick_best_option(select, options, _DISABILITY_DEFAULT)

            except Exception as e:
                logger.debug(f"  Demographic select skip: {e}")

        # Also handle radio buttons for demographic questions
        await self._fill_demographic_radios(driver)

    async def _fill_demographic_radios(self, driver) -> None:
        """Handle radio-button style EEO questions."""
        from selenium.webdriver.common.by import By

        s = self.settings
        race_prefs = _race_prefs(s.candidate_race)
        gender_prefs = _gender_prefs(s.candidate_gender)

        fieldsets = driver.find_elements(By.TAG_NAME, "fieldset")
        for fieldset in fieldsets:
            try:
                legend = fieldset.find_element(By.TAG_NAME, "legend").text.lower()
                radios = fieldset.find_elements(By.CSS_SELECTOR, "input[type='radio']")
                if not radios:
                    continue

                radio_labels = []
                for r in radios:
                    try:
                        lbl = driver.find_element(By.CSS_SELECTOR, f"label[for='{r.get_attribute('id')}']")
                        radio_labels.append((r, lbl.text.strip()))
                    except Exception:
                        radio_labels.append((r, r.get_attribute("value") or ""))

                if any(k in legend for k in ["race", "ethnicity"]):
                    self._click_best_radio(radio_labels, race_prefs)
                elif "gender" in legend or "sex" in legend:
                    self._click_best_radio(radio_labels, gender_prefs)
                elif "veteran" in legend:
                    self._click_best_radio(radio_labels, _VETERAN_DEFAULT)
                elif "disability" in legend:
                    self._click_best_radio(radio_labels, _DISABILITY_DEFAULT)
                elif "sponsor" in legend:
                    self._click_best_radio(radio_labels, _SPONSORSHIP_YES)

            except Exception as e:
                logger.debug(f"  Fieldset radio skip: {e}")

    async def _answer_sponsorship(self, driver) -> None:
        """Find and answer sponsorship questions (select or radio)."""
        from selenium.webdriver.common.by import By
        from selenium.webdriver.support.ui import Select

        # Selects
        selects = driver.find_elements(By.TAG_NAME, "select")
        for sel_el in selects:
            try:
                label = self._get_label_for(sel_el, driver).lower()
                if "sponsor" in label or "work authorization" in label or "visa" in label:
                    select = Select(sel_el)
                    options = [o.text.strip() for o in select.options]
                    self._pick_best_option(select, options, _SPONSORSHIP_YES)
            except Exception:
                pass

        # Radios / checkboxes labeled with "sponsorship"
        inputs = driver.find_elements(By.CSS_SELECTOR, "input[type='radio'], input[type='checkbox']")
        for inp in inputs:
            try:
                inp_id = inp.get_attribute("id") or ""
                val = (inp.get_attribute("value") or "").lower()
                label_text = ""
                if inp_id:
                    try:
                        lbl = driver.find_element(By.CSS_SELECTOR, f"label[for='{inp_id}']")
                        label_text = lbl.text.lower()
                    except Exception:
                        pass
                if "sponsor" in label_text or "yes" in val:
                    if not inp.is_selected():
                        inp.click()
                    break
            except Exception:
                pass

    # ─────────────────────────────────────────
    # Workday Helpers
    # ─────────────────────────────────────────

    async def _workday_handle_account(self, driver) -> None:
        """Handle Workday's sign-in / create-account modal."""
        from selenium.webdriver.common.by import By
        from selenium.webdriver.support import expected_conditions as EC
        from selenium.webdriver.support.ui import WebDriverWait

        await asyncio.sleep(2)
        try:
            # Try "Apply without signing in" / guest path
            guest_btn = WebDriverWait(driver, 5).until(
                EC.element_to_be_clickable(
                    (By.XPATH, "//*[contains(text(),'without') or contains(text(),'Guest') or contains(text(),'Continue')]")
                )
            )
            guest_btn.click()
            await asyncio.sleep(2)
            return
        except Exception:
            pass

        # Fall back: create account with email
        s = self.settings
        try:
            email_input = driver.find_element(By.CSS_SELECTOR, "input[type='email'], input[name='email']")
            email_input.clear()
            email_input.send_keys(s.candidate_email)
            await asyncio.sleep(0.5)

            next_btn = driver.find_element(
                By.CSS_SELECTOR, "[data-automation-id='click_filter'], [type='submit'], button"
            )
            next_btn.click()
            await asyncio.sleep(2)
        except Exception:
            logger.debug("  Workday: could not handle account modal — continuing anyway")

    async def _workday_advance(self, driver) -> bool:
        """Click 'Next' or 'Submit'. Returns True when application submitted."""
        from selenium.webdriver.common.by import By
        from selenium.webdriver.support import expected_conditions as EC
        from selenium.webdriver.support.ui import WebDriverWait

        page_src = driver.page_source.lower()

        # Check if already on confirmation page
        if any(kw in page_src for kw in ["application submitted", "thank you", "you've applied", "successfully submitted"]):
            return True

        # Try Submit first, then Next / Continue
        for css in [
            "[data-automation-id='bottom-navigation-next-button']",
            "[data-automation-id='bottom-navigation-done-button']",
            "button[aria-label='Submit']",
            "button[aria-label='Next']",
            "[type='submit']",
        ]:
            try:
                btn = WebDriverWait(driver, 3).until(EC.element_to_be_clickable((By.CSS_SELECTOR, css)))
                btn.click()
                await asyncio.sleep(random.uniform(2, 3))
                return False
            except Exception:
                continue

        return False

    # ─────────────────────────────────────────
    # LLM Field Mapping
    # ─────────────────────────────────────────

    def _extract_form_fields(self, driver) -> List[Dict[str, str]]:
        """Extract visible input fields with their labels from the page."""
        from selenium.webdriver.common.by import By

        fields = []
        inputs = driver.find_elements(
            By.CSS_SELECTOR,
            "input:not([type='hidden']):not([type='file']):not([type='submit']), textarea, select",
        )
        for inp in inputs:
            try:
                field_id = inp.get_attribute("id") or ""
                name = inp.get_attribute("name") or ""
                placeholder = inp.get_attribute("placeholder") or ""
                input_type = inp.get_attribute("type") or inp.tag_name
                label = ""
                if field_id:
                    try:
                        lbl_el = driver.find_element(By.CSS_SELECTOR, f"label[for='{field_id}']")
                        label = lbl_el.text.strip()
                    except Exception:
                        pass
                label = label or placeholder or name
                if label and input_type not in ("radio", "checkbox"):
                    fields.append({
                        "label": label,
                        "id": field_id,
                        "name": name,
                        "type": input_type,
                    })
            except Exception:
                continue
        return fields

    async def _llm_map_fields(
        self, fields: List[Dict[str, str]], job: ScoredJob
    ) -> Dict[str, str]:
        """Ask OpenAI to map form field labels to candidate values. Returns {css_selector: value}."""
        s = self.settings
        candidate_profile = {
            "name": s.candidate_name,
            "email": s.candidate_email,
            "phone": s.candidate_phone,
            "location": s.candidate_location,
            "visa_status": s.visa_status,
            "requires_sponsorship": s.requires_sponsorship,
            "applying_for": f"{job.title} at {job.company}",
        }

        prompt = f"""You are filling a job application form for this candidate:
{json.dumps(candidate_profile, indent=2)}

Form fields detected:
{json.dumps(fields, indent=2)}

Return a JSON object mapping CSS selectors to fill values.
Use "#id" if the field has an id, otherwise "[name='...']".
Only include fields you can confidently fill from the candidate profile.
Skip demographic/EEO fields (race, gender, veteran, disability).
Return only valid JSON, no markdown.

Example: {{"#email": "user@example.com", "[name='phone']": "555-1234"}}"""

        try:
            response = await asyncio.to_thread(
                lambda: self.llm.chat.completions.create(
                    model=self.settings.openai_model,
                    messages=[{"role": "user", "content": prompt}],
                    response_format={"type": "json_object"},
                    temperature=0.1,
                ).choices[0].message.content
            )
            return json.loads(response.strip())
        except Exception as e:
            logger.warning(f"  ⚠️  LLM field mapping failed: {e}")
            # Fallback: fill common fields directly
            return self._basic_field_map(fields)

    def _basic_field_map(self, fields: List[Dict[str, str]]) -> Dict[str, str]:
        """Heuristic fallback when LLM is unavailable."""
        s = self.settings
        name_parts = s.candidate_name.split(maxsplit=1)
        result: Dict[str, str] = {}

        keyword_map = {
            ("first", "fname"): name_parts[0],
            ("last", "lname", "surname"): name_parts[1] if len(name_parts) > 1 else "",
            ("email",): s.candidate_email,
            ("phone", "mobile", "cell"): s.candidate_phone,
            ("location", "city", "address"): s.candidate_location,
            ("name",): s.candidate_name,
        }

        for field in fields:
            label_lower = field["label"].lower()
            selector = f"#{field['id']}" if field["id"] else f"[name='{field['name']}']"
            if not field["id"] and not field["name"]:
                continue
            for keywords, value in keyword_map.items():
                if any(k in label_lower for k in keywords):
                    result[selector] = value
                    break

        return result

    # ─────────────────────────────────────────
    # DOM Helpers
    # ─────────────────────────────────────────

    def _fill(self, css: str, value: str, driver) -> None:
        """Clear and type into a CSS-selected input."""
        from selenium.webdriver.common.by import By

        try:
            el = driver.find_element(By.CSS_SELECTOR, css)
            el.clear()
            el.send_keys(value)
        except Exception:
            pass

    def _fill_by_label(self, label_text: str, value: str, driver) -> None:
        """Find an input by its label text and fill it."""
        from selenium.webdriver.common.by import By

        try:
            label = driver.find_element(
                By.XPATH, f"//label[contains(normalize-space(), '{label_text}')]"
            )
            inp_id = label.get_attribute("for")
            if inp_id:
                inp = driver.find_element(By.ID, inp_id)
            else:
                inp = label.find_element(By.XPATH, "following-sibling::input | following::input[1]")
            inp.clear()
            inp.send_keys(value)
        except Exception:
            pass

    def _upload(self, css: str, file_path: str, driver) -> None:
        """Send a file path to a file input element."""
        from selenium.webdriver.common.by import By

        try:
            inputs = driver.find_elements(By.CSS_SELECTOR, css)
            if inputs:
                inputs[0].send_keys(file_path)
        except Exception:
            pass

    def _get_label_for(self, element, driver) -> str:
        """Return the label text associated with a form element."""
        from selenium.webdriver.common.by import By

        el_id = element.get_attribute("id") or ""
        if el_id:
            try:
                return driver.find_element(By.CSS_SELECTOR, f"label[for='{el_id}']").text
            except Exception:
                pass
        # Try parent label
        try:
            return element.find_element(By.XPATH, "ancestor::label[1]").text
        except Exception:
            pass
        return ""

    def _pick_best_option(self, select, options: List[str], preferences: List[str]) -> None:
        """Select the first option whose text contains any preference string (case-insensitive)."""
        for pref in preferences:
            for opt in options:
                if pref.lower() in opt.lower():
                    select.select_by_visible_text(opt)
                    return
        # Last resort: pick "prefer not to say" / "decline" if available
        for opt in options:
            if any(k in opt.lower() for k in ["prefer not", "decline", "choose not"]):
                select.select_by_visible_text(opt)
                return

    def _click_best_radio(
        self, radio_labels: List[Tuple], preferences: List[str]
    ) -> None:
        """Click the radio whose label best matches preferences."""
        for pref in preferences:
            for radio, label in radio_labels:
                if pref.lower() in label.lower():
                    try:
                        if not radio.is_selected():
                            radio.click()
                    except Exception:
                        pass
                    return

    def _assert_no_errors(self, driver) -> None:
        """Raise if the page shows a visible form error after submission."""
        page = driver.page_source.lower()
        error_signals = ["required field", "please fix", "error submitting", "invalid email"]
        for sig in error_signals:
            if sig in page:
                raise RuntimeError(f"Form submission error detected: '{sig}'")
