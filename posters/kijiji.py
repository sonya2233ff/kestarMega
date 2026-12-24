"""Kijiji ad poster using Playwright."""

from __future__ import annotations

import asyncio
import logging
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from playwright.async_api import Locator, TimeoutError as PlaywrightTimeoutError

from posters.base import BasePoster
from posters.vision import VisionFallbackError, locate_control

logger = logging.getLogger("poster.kijiji")


class KijijiLoginError(RuntimeError):
    """Raised when Kijiji sign-in cannot complete."""


class KijijiPaymentRequiredError(RuntimeError):
    """Raised when Kijiji requires payment after a category choice."""


class KijijiPoster(BasePoster):
    """Post ads to Kijiji Canada via browser automation."""

    HOME_URL = "https://www.kijiji.ca/"
    # Old /t-login.html now 404s. Current sign-in starts here and redirects to id.kijiji.ca.
    LOGIN_URL = "https://www.kijiji.ca/consumer/login"
    # /p-ad.html currently 404s. Kijiji's Post Ad button opens this category page.
    POST_AD_URL = "https://www.kijiji.ca/p-select-category.html"
    MANUAL_VERIFY_TIMEOUT_MS = 180_000
    MANUAL_CATEGORY_TIMEOUT_MS = 600_000
    TITLE_MAX_LEN = 64
    DEFAULT_LOCATION_ID = 1700274  # Markham / York Region, covers Vaughan
    DEFAULT_LOCATION_URL = "https://www.kijiji.ca/b-markham-york-region/l1700274"

    # Live j-select-category.json tree, Dec 2026. These are service leaves, not a combobox.
    SERVICE_CATEGORY_PATHS: dict[str, tuple[str, ...]] = {
        "renovation": (
            "Services",
            "Skilled Trades",
            "Renovations, General Contracting & Handyman",
        ),
        "demolition": (
            "Services",
            "Skilled Trades",
            "Excavation, Demolition & Waterproofing",
        ),
        "drywall": ("Services", "Skilled Trades", "Drywall & Stucco Removal"),
        "painting": ("Services", "Skilled Trades", "Painters & Painting"),
        "tiling": ("Services", "Skilled Trades", "Flooring"),
        "general": (
            "Services",
            "Skilled Trades",
            "Renovations, General Contracting & Handyman",
        ),
    }
    CITY_LOCATION_IDS: dict[str, int] = {
        "vaughan": 1700274,
        "woodbridge": 1700274,
        "maple": 1700274,
        "kleinburg": 1700274,
        "richmond hill": 1700274,
        "thornhill": 1700274,
        "toronto": 1700273,
        "north york": 1700273,
        "scarborough": 1700273,
        "etobicoke": 1700273,
        "mississauga": 1700272,
        "brampton": 1700272,
        "oakville": 1700272,
        "burlington": 1700272,
        "milton": 1700272,
        "hamilton": 1700272,
    }
    PLACEHOLDER_ADDRESS = "Vaughan, ON"
    DEFAULT_POSTAL_CODE = "L4K"
    PHOTO_LIMIT = 10
    NATIVE_PHOTO_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".bmp"}
    REPO_ROOT = Path(__file__).resolve().parent.parent
    # Kijiji posting location needs a postal code or street address, not a bare city.
    CITY_POSTAL_CODES: dict[str, str] = {
        "vaughan": "L4K",
        "woodbridge": "L4H",
        "maple": "L6A",
        "kleinburg": "L0J",
        "richmond hill": "L4C",
        "thornhill": "L4J",
        "toronto": "M5V",
        "north york": "M2N",
        "scarborough": "M1P",
        "etobicoke": "M9C",
        "mississauga": "L5B",
        "brampton": "L6Y",
        "oakville": "L6H",
        "burlington": "L7L",
        "milton": "L9T",
        "hamilton": "L8P",
    }

    EMAIL_SELECTORS = (
        "#username",
        'input[name="username"]',
        'input[type="email"]',
        'input[autocomplete="username email"]',
        "#emailOrNickname",
        "#LoginEmailOrNickname",
    )
    PASSWORD_SELECTORS = (
        "#password",
        'input[name="password"]',
        'input[type="password"]',
        "#login-password",
    )
    SUBMIT_SELECTORS = (
        "#login-submit",
        'button[type="submit"]#login-submit',
        'button[type="submit"]:has-text("Sign in")',
        'button[type="submit"]:has-text("Sign In")',
        "#SignInButton",
    )
    EMAIL_LABELS = ("Email Address", "Email", "Adresse courriel", "Adresse e-mail")
    PASSWORD_LABELS = ("Password", "Mot de passe")
    SUBMIT_NAMES = ("Sign in", "Sign In", "Se connecter", "Connexion")

    CONSENT_ACCEPT_NAMES = (
        "Accept all",
        "Accept All",
        "Accept",
        "Tout accepter",
        "Accepter",
        "I Accept",
        "Agree",
    )

    CHALLENGE_TEXT = re.compile(
        r"verify you(?:'| a)?re (?:a )?human|"
        r"i(?:'| a)?m not a robot|"
        r"unusual (?:traffic|activity)|"
        r"security check|"
        r"enter the (?:verification |security )?code|"
        r"two[- ]factor|"
        r"multi[- ]factor|"
        r"confirm it(?:'| i)?s you|"
        r"we sent (?:you )?a (?:code|text)|"
        r"captcha",
        re.I,
    )
    LOGIN_ERROR_TEXT = re.compile(
        r"incorrect|invalid|does(?:n't| not) match|try again|"
        r"couldn't sign|could not sign|unable to sign|"
        r"wrong (?:email|password)|account (?:locked|disabled)",
        re.I,
    )
    EMAIL_CODE_TEXT = re.compile(
        r"enter the (?:verification |security )?code|"
        r"we sent (?:you )?a (?:code|text)|"
        r"confirm it(?:'| i)?s you|"
        r"two[- ]factor|"
        r"multi[- ]factor|"
        r"verification code|"
        r"email code",
        re.I,
    )
    PAYMENT_URL_TOKENS = (
        "payment",
        "billing",
        "purchase",
        "checkout",
        "paywall",
    )
    PAYMENT_TEXT = re.compile(
        r"payment required|"
        r"enter (?:your )?(?:payment|card)|"
        r"credit card|"
        r"card number|"
        r"pay now|"
        r"pay \$|"
        r"complete (?:your )?payment|"
        r"purchase (?:this|a) (?:listing|package|ad)|"
        r"this category requires|"
        r"paid listing|"
        r"billing information|"
        r"add a payment method",
        re.I,
    )
    PAID_CONTROL_TEXT = re.compile(
        r"pay now|pay \$|purchase|complete payment|place order|buy now|credit card",
        re.I,
    )

    def __init__(
        self,
        headless: bool = True,
        dry_run: bool = False,
        choose_category: bool = False,
    ) -> None:
        super().__init__(headless=headless, dry_run=dry_run)
        self.choose_category = choose_category

    async def login(self, username: str, password: str) -> None:
        """Log in to Kijiji with the given credentials."""
        if not self.page:
            raise RuntimeError("Poster not started. Call start() first.")

        page = self.page
        try:
            await page.goto(self.HOME_URL, wait_until="domcontentloaded")
            await self.random_delay(1.5, 3.0)
            await self._dismiss_consent()
            if await self._looks_logged_in():
                logger.info("Kijiji session already signed in; skipping credential login")
                return

            await page.goto(self.LOGIN_URL, wait_until="domcontentloaded")
            await self.random_delay(1.5, 3.0)
            await self._wait_for_login_page_ready()

            if await self._looks_logged_in():
                logger.info("Kijiji already signed in for %s", username)
                return

            if not username or not password:
                raise KijijiLoginError(
                    "Kijiji is not signed in in the open Chrome window, and no credentials were provided."
                )

            await self._raise_if_challenge("before credentials")
            try:
                email = await self._wait_for_login_field(
                    self.EMAIL_SELECTORS,
                    self.EMAIL_LABELS,
                    "email/username",
                )
                await email.fill(username)
            except KijijiLoginError as exc:
                if "could not find the email/username field" not in str(exc):
                    raise
                logger.info(
                    "Kijiji email field selectors missed; asking local vision fallback"
                )
                try:
                    await self._vision_fill("the Kijiji email or username field", username)
                except VisionFallbackError as vision_exc:
                    raise KijijiLoginError(str(vision_exc)) from vision_exc
            await self.random_delay(0.5, 1.5)

            try:
                password_field = await self._wait_for_login_field(
                    self.PASSWORD_SELECTORS,
                    self.PASSWORD_LABELS,
                    "password",
                )
                await password_field.fill(password)
            except KijijiLoginError as exc:
                if "could not find the password field" not in str(exc):
                    raise
                logger.info(
                    "Kijiji password field selectors missed; asking local vision fallback"
                )
                try:
                    await self._vision_fill("the Kijiji password field", password)
                except VisionFallbackError as vision_exc:
                    raise KijijiLoginError(str(vision_exc)) from vision_exc
            await self.random_delay(0.5, 1.5)

            try:
                submit = await self._wait_for_submit()
                await submit.click()
            except KijijiLoginError as exc:
                if "could not find the Sign in button" not in str(exc):
                    raise
                logger.info(
                    "Kijiji Sign in button selectors missed; asking local vision fallback"
                )
                try:
                    await self._vision_click("the Sign in button")
                except VisionFallbackError as vision_exc:
                    raise KijijiLoginError(str(vision_exc)) from vision_exc
            await self.random_delay(2.0, 4.0)
            await self._wait_for_login_result()
        except KijijiLoginError:
            await self._safe_screenshot("kijiji_login_error")
            raise
        except PlaywrightTimeoutError as exc:
            await self._safe_screenshot("kijiji_login_error")
            raise KijijiLoginError(
                self._unexpected_page_message(
                    "Kijiji login timed out while waiting for the sign-in form."
                )
            ) from exc
        except Exception as exc:
            await self._safe_screenshot("kijiji_login_error")
            raise KijijiLoginError(
                self._unexpected_page_message(f"Kijiji login failed: {exc}")
            ) from exc

        logger.info("Kijiji login completed for %s", username)

    async def _wait_for_login_page_ready(self) -> None:
        """Wait until the identity form is visible or Kijiji already looks signed in."""
        page = self.page
        if not page:
            return
        for _ in range(40):
            await self._dismiss_consent()
            if await self._looks_logged_in() or await self._login_form_visible():
                return
            await self._raise_if_challenge("while opening the sign-in page")
            await page.wait_for_timeout(500)
        await self._raise_if_challenge("while opening the sign-in page")

    async def _dismiss_consent(self) -> None:
        """Close cookie, privacy, or consent UI when it is present."""
        page = self.page
        if not page:
            return

        # Homepage / kijiji.ca personalization notice.
        psa_close = page.locator('[data-testid="psa-banner"] button[aria-label="Close"]')
        if await self._click_if_visible(psa_close):
            logger.info("Dismissed Kijiji personalization banner")
            await self.random_delay(0.3, 0.8)

        cookie_banner = page.locator(
            '[data-testid="cookie-preferences-banner"], '
            'div[aria-label^="Cookies"], '
            'div[aria-label^="Témoins"], '
            '[id*="cookie-banner" i], '
            '[class*="cookieBanner" i]'
        )
        if await cookie_banner.count():
            banner = cookie_banner.first
            if await banner.is_visible():
                for name in self.CONSENT_ACCEPT_NAMES:
                    button = banner.get_by_role("button", name=name)
                    if await self._click_if_visible(button):
                        logger.info("Accepted Kijiji cookie consent (%s)", name)
                        await self.random_delay(0.3, 0.8)
                        break
                else:
                    close_btn = banner.get_by_role("button", name=re.compile(r"close|fermer", re.I))
                    if await self._click_if_visible(close_btn):
                        logger.info("Closed Kijiji cookie consent")
                        await self.random_delay(0.3, 0.8)

        for selector in (
            "#onetrust-accept-btn-handler",
            "#didomi-notice-agree-button",
            'button:has-text("Accept all")',
            'button:has-text("Accept All")',
        ):
            if await self._click_if_visible(page.locator(selector)):
                logger.info("Dismissed consent control %s", selector)
                await self.random_delay(0.3, 0.8)
                break

    async def _wait_for_login_field(
        self,
        selectors: tuple[str, ...],
        labels: tuple[str, ...],
        field_name: str,
    ) -> Locator:
        page = self.page
        assert page is not None
        await self._raise_if_challenge(f"while waiting for the {field_name} field")
        combined = page.locator(", ".join(selectors)).first
        try:
            await combined.wait_for(state="visible", timeout=30_000)
            return combined
        except PlaywrightTimeoutError:
            pass

        for label in labels:
            by_label = page.get_by_label(label, exact=False)
            try:
                await by_label.first.wait_for(state="visible", timeout=2_000)
                return by_label.first
            except PlaywrightTimeoutError:
                continue
            except Exception:
                continue

        for label in labels:
            by_role = page.get_by_role("textbox", name=label)
            try:
                await by_role.first.wait_for(state="visible", timeout=2_000)
                return by_role.first
            except PlaywrightTimeoutError:
                continue
            except Exception:
                continue

        await self._raise_if_challenge(f"while waiting for the {field_name} field")
        raise KijijiLoginError(
            self._unexpected_page_message(
                f"Kijiji login could not find the {field_name} field. "
                "The sign-in page layout may have changed."
            )
        )

    async def _wait_for_submit(self) -> Locator:
        page = self.page
        assert page is not None
        combined = page.locator(", ".join(self.SUBMIT_SELECTORS)).first
        try:
            await combined.wait_for(state="visible", timeout=10_000)
            return combined
        except PlaywrightTimeoutError:
            pass

        for name in self.SUBMIT_NAMES:
            button = page.get_by_role("button", name=name)
            try:
                await button.first.wait_for(state="visible", timeout=2_000)
                return button.first
            except PlaywrightTimeoutError:
                continue

        raise KijijiLoginError(
            self._unexpected_page_message(
                "Kijiji login could not find the Sign in button."
            )
        )

    async def _wait_for_login_result(self) -> None:
        page = self.page
        assert page is not None
        deadline_ms = 30_000
        elapsed = 0
        step = 500
        while elapsed <= deadline_ms:
            if await self._email_code_pending():
                await self._wait_for_manual_verification("after submitting credentials")
                return
            await self._raise_if_challenge("after submitting credentials")
            if await self._looks_logged_in():
                return
            error_text = await self._visible_login_error()
            if error_text:
                raise KijijiLoginError(
                    f"Kijiji login was rejected: {error_text} (url={page.url})"
                )
            if await self._looks_like_unexpected_auth_page():
                raise KijijiLoginError(
                    self._unexpected_page_message(
                        "Kijiji login landed on an unexpected page after submit."
                    )
                )
            await page.wait_for_timeout(step)
            elapsed += step

        await self._raise_if_challenge("after waiting for sign-in to finish")
        if await self._login_form_visible():
            raise KijijiLoginError(
                self._unexpected_page_message(
                    "Kijiji login did not complete. The sign-in form is still visible."
                )
            )
        raise KijijiLoginError(
            self._unexpected_page_message(
                "Kijiji login did not reach a signed-in Kijiji page."
            )
        )

    async def _looks_logged_in(self) -> bool:
        page = self.page
        if not page:
            return False
        host = urlparse(page.url).hostname or ""
        path = urlparse(page.url).path or ""
        if host.endswith("kijiji.ca") and host != "id.kijiji.ca":
            if "login" in path or path.startswith("/consumer/login"):
                return False
            if await self._login_form_visible():
                return False
            # Sign-in header is gone, or we left the identity host.
            sign_in = page.get_by_role("button", name=re.compile(r"^sign in$", re.I))
            sign_in_link = page.get_by_role("link", name=re.compile(r"sign in", re.I))
            try:
                if await sign_in.count() and await sign_in.first.is_visible():
                    return False
                if await sign_in_link.count() and await sign_in_link.first.is_visible():
                    return False
            except Exception:
                pass
            return True
        return False

    async def _login_form_visible(self) -> bool:
        page = self.page
        if not page:
            return False
        email = page.locator("#username, input[name='username'], input[type='email']")
        password = page.locator("#password, input[name='password'], input[type='password']")
        try:
            return (
                await email.count() > 0
                and await email.first.is_visible()
                and await password.count() > 0
                and await password.first.is_visible()
            )
        except Exception:
            return False

    async def _raise_if_challenge(self, when: str) -> None:
        page = self.page
        if not page:
            return

        challenge_frame = page.locator(
            'iframe[title*="recaptcha challenge" i], '
            'iframe[src*="recaptcha"][src*="bframe"], '
            'iframe[title*="challenge" i]'
        )
        try:
            count = await challenge_frame.count()
            for i in range(count):
                frame = challenge_frame.nth(i)
                if await frame.is_visible():
                    raise KijijiLoginError(
                        self._unexpected_page_message(
                            f"Kijiji presented a CAPTCHA or verification challenge {when}. "
                            "Complete it in the browser, then retry."
                        )
                    )
        except KijijiLoginError:
            raise
        except Exception:
            pass

        try:
            body = await page.locator("body").inner_text(timeout=3_000)
        except Exception:
            body = ""
        # Ignore the invisible reCAPTCHA badge label on the normal sign-in form.
        cleaned = re.sub(r"protected by reCAPTCHA", "", body, flags=re.I)
        if self.EMAIL_CODE_TEXT.search(cleaned):
            await self._wait_for_manual_verification(when)
            return
        if self.CHALLENGE_TEXT.search(cleaned) and not await self._login_form_visible():
            match = self.CHALLENGE_TEXT.search(cleaned)
            snippet = match.group(0) if match else "challenge"
            raise KijijiLoginError(
                self._unexpected_page_message(
                    f"Kijiji presented a challenge or verification step {when}: {snippet}."
                )
            )

        title = ""
        try:
            title = await page.title()
        except Exception:
            pass
        if re.search(r"something went wrong|page not found|access denied", title, re.I):
            raise KijijiLoginError(
                self._unexpected_page_message(
                    f"Kijiji login opened an error page {when}."
                )
            )

    async def _email_code_pending(self) -> bool:
        page = self.page
        if not page:
            return False
        try:
            body = await page.locator("body").inner_text(timeout=2_000)
        except Exception:
            return False
        return bool(self.EMAIL_CODE_TEXT.search(body))

    async def _wait_for_manual_verification(self, when: str) -> None:
        """Wait while the operator enters a Kijiji email/SMS code in the open Chrome window."""
        page = self.page
        if not page:
            return
        logger.info(
            "Kijiji asked for a verification code %s. Enter it in the open Chrome window.",
            when,
        )
        elapsed = 0
        step = 1_000
        while elapsed <= self.MANUAL_VERIFY_TIMEOUT_MS:
            if await self._looks_logged_in():
                logger.info("Kijiji verification completed in the existing Chrome session")
                return
            if not await self._email_code_pending() and not await self._login_form_visible():
                host = urlparse(page.url).hostname or ""
                if host.endswith("kijiji.ca") and host != "id.kijiji.ca":
                    return
            await page.wait_for_timeout(step)
            elapsed += step
        raise KijijiLoginError(
            self._unexpected_page_message(
                "Kijiji is still waiting for the email verification code. "
                "Enter the code in the open Chrome window, then retry."
            )
        )

    async def _visible_login_error(self) -> str | None:
        page = self.page
        if not page or not await self._login_form_visible():
            return None
        candidates = page.locator('[role="alert"], .error, .errors, [class*="error" i], [id*="error" i]')
        try:
            count = await candidates.count()
        except Exception:
            count = 0
        for i in range(min(count, 8)):
            node = candidates.nth(i)
            try:
                if not await node.is_visible():
                    continue
                text = (await node.inner_text()).strip()
            except Exception:
                continue
            if text and self.LOGIN_ERROR_TEXT.search(text):
                return text[:240]
        try:
            body = await page.locator("body").inner_text(timeout=2_000)
        except Exception:
            return None
        match = self.LOGIN_ERROR_TEXT.search(body)
        if match and await self._login_form_visible():
            start = max(0, match.start() - 40)
            return body[start : match.end() + 80].strip()[:240]
        return None

    async def _looks_like_unexpected_auth_page(self) -> bool:
        page = self.page
        if not page:
            return False
        host = urlparse(page.url).hostname or ""
        if host.endswith("kijiji.ca"):
            return False
        # Identity provider or Kijiji hosts are expected during login.
        return True

    async def _vision_locate(self, instruction: str) -> dict[str, Any]:
        """Screenshot the current viewport and ask local Ollama where to act."""
        page = self.page
        if not page:
            raise RuntimeError("Poster not started. Call start() first.")
        screenshot = await page.screenshot(full_page=False, type="png")
        viewport = page.viewport_size or {"width": 1280, "height": 720}
        width = int(viewport.get("width") or 1280)
        height = int(viewport.get("height") or 720)
        return await asyncio.to_thread(
            locate_control,
            screenshot,
            instruction,
            width,
            height,
        )

    async def _vision_click(self, instruction: str) -> None:
        """Click a control using the local vision model after selectors fail."""
        page = self.page
        if not page:
            raise RuntimeError("Poster not started. Call start() first.")
        target = await self._vision_locate(instruction)
        label = str(target.get("label") or "").strip()
        if label:
            for locator in (
                page.get_by_role("button", name=re.compile(rf"^{re.escape(label)}$", re.I)),
                page.get_by_role("link", name=re.compile(rf"^{re.escape(label)}$", re.I)),
            ):
                try:
                    if await locator.count() and await locator.first.is_visible():
                        await locator.first.click(timeout=3_000)
                        await self.random_delay(0.4, 1.0)
                        return
                except Exception:
                    continue
        await page.mouse.click(int(target["x"]), int(target["y"]))
        await self.random_delay(0.4, 1.0)

    async def _vision_fill(self, instruction: str, value: str) -> None:
        """Focus a field with local vision, then type the value with Playwright."""
        page = self.page
        if not page:
            raise RuntimeError("Poster not started. Call start() first.")
        target = await self._vision_locate(instruction)
        await page.mouse.click(int(target["x"]), int(target["y"]))
        await page.keyboard.press("Control+A")
        await page.keyboard.type(value)
        await self.random_delay(0.3, 0.8)

    async def _location_already_set(self, address: str) -> bool:
        page = self.page
        if not page:
            return False
        city = self._city_key(address)
        postal = self._postal_code_for_address(address).lower()
        try:
            body = (await page.locator("body").inner_text(timeout=2_000)).lower()
        except Exception:
            return False
        if postal and postal in body:
            return True
        return bool(city) and city in body and "postal" not in body

    async def _vision_set_location(self, address: str) -> None:
        page = self.page
        if not page:
            raise RuntimeError("Poster not started. Call start() first.")
        query = self._location_queries(address)[0]
        await self._vision_fill(
            "the location, postal code, or street address field",
            query,
        )
        await self.random_delay(0.6, 1.2)
        await self._vision_click("the first matching location suggestion")
        logger.info("Filled Kijiji location with local vision using query %s", query)

    async def _vision_upload_photos(self, prepared: list[Path]) -> bool:
        page = self.page
        if not page:
            raise RuntimeError("Poster not started. Call start() first.")
        try:
            async with page.expect_file_chooser(timeout=8_000) as chooser_info:
                await self._vision_click("the Select images or Add photos button")
            chooser = await chooser_info.value
            await chooser.set_files([str(path) for path in prepared])
            return True
        except VisionFallbackError:
            raise
        except Exception as exc:
            logger.info("Local vision photo upload failed: %s", exc)
            return False

    async def _click_if_visible(self, locator: Locator) -> bool:
        try:
            if await locator.count() == 0:
                return False
            target = locator.first
            if not await target.is_visible():
                return False
            await target.click(timeout=3_000)
            return True
        except Exception:
            return False

    async def _safe_screenshot(self, name: str) -> None:
        try:
            await self.screenshot(name)
        except Exception:
            logger.debug("Could not save Kijiji login screenshot", exc_info=True)

    def _unexpected_page_message(self, prefix: str) -> str:
        page = self.page
        url = page.url if page else "(no page)"
        title = ""
        return f"{prefix} url={url}" + (f" title={title}" if title else "")

    async def create_ad(self, ad_data: dict[str, Any]) -> dict[str, Any]:
        """Create and publish (or dry-run) a single ad on Kijiji.

        Expected ad_data keys:
            category    – e.g. "renovation", "painting"
            title       – ad headline
            description – ad body text
            city        – location, e.g. "Vaughan"
            location    – full location string, e.g. "Vaughan, ON"
            address     – optional street address
            price       – numeric or None / "0" for no-price listings
            phone       – contact number (default 647-770-4820)
            photo_paths – list of file paths to upload
        """
        self._converted_photo_dir: Path | None = None
        try:
            if not self.page:
                raise RuntimeError("Poster not started. Call start() first.")

            title = self._clip_title(str(ad_data.get("title") or "").strip())
            description = str(ad_data.get("description") or "").strip()
            if len(title) < 8:
                raise RuntimeError("Kijiji titles need at least 8 characters.")
            if len(description) < 10:
                raise RuntimeError("Kijiji descriptions need at least 10 characters.")

            address = self._listing_address(ad_data)
            await self.page.goto(self.POST_AD_URL, wait_until="domcontentloaded")
            await self.random_delay(2, 4)
            await self._dismiss_consent()
            await self._raise_if_login_required()
            await self._ensure_site_location(address)

            # Kijiji's category page is title-first: Ad title, Next, then a
            # button tree. There is no combobox named Category.
            await self._enter_seed_title(title)
            if self.choose_category:
                await self._wait_for_operator_category()
                await self._raise_if_payment_required("after the operator chose a category")
            else:
                await self._choose_service_category(str(ad_data.get("category") or ""))
            await self._open_details_form()
            if self.choose_category:
                await self._raise_if_payment_required("after the operator chose a category")
            await self._fill_details_form(ad_data, title, description, address)

            if self.dry_run:
                await self.screenshot("kijiji_dry_run")
                logger.info("Dry-run: ad form filled, submission skipped")
                return {"success": True, "url": None, "dry_run": True}

            await self._submit_ad()
            post_url = await self._wait_for_post_result()
            logger.info("Ad posted on Kijiji: %s", post_url or "(URL unknown)")
            return {"success": True, "url": post_url, "dry_run": False}

        except KijijiPaymentRequiredError as exc:
            logger.error("Kijiji posting stopped: %s", exc)
            await self._safe_screenshot("kijiji_payment_required")
            return {
                "success": False,
                "url": None,
                "error": str(exc),
                "payment_required": True,
            }
        except Exception as exc:
            logger.error("Kijiji posting failed: %s", exc)
            await self._safe_screenshot("kijiji_error")
            return {"success": False, "url": None, "error": str(exc)}
        finally:
            if self._converted_photo_dir is not None:
                shutil.rmtree(self._converted_photo_dir, ignore_errors=True)
                self._converted_photo_dir = None

    def _clip_title(self, title: str) -> str:
        if len(title) <= self.TITLE_MAX_LEN:
            return title
        clipped = title[: self.TITLE_MAX_LEN].rstrip(" |-")
        return clipped or title[: self.TITLE_MAX_LEN]

    def _category_path(self, category: str) -> tuple[str, ...]:
        key = category.strip().lower()
        return self.SERVICE_CATEGORY_PATHS.get(
            key,
            self.SERVICE_CATEGORY_PATHS["general"],
        )

    def _location_id_for_city(self, city: str) -> int:
        key = city.strip().lower().replace(", on", "").strip()
        return self.CITY_LOCATION_IDS.get(key, self.DEFAULT_LOCATION_ID)

    async def _raise_if_login_required(self) -> None:
        page = self.page
        assert page is not None
        host = urlparse(page.url).hostname or ""
        path = urlparse(page.url).path or ""
        if host == "id.kijiji.ca" or "login" in path or path.startswith("/consumer/login"):
            raise RuntimeError(
                "Kijiji asked for sign-in before the post-ad category page. "
                "Sign in in the open Chrome window, then retry."
            )
        if await self._login_form_visible():
            raise RuntimeError(
                "Kijiji showed the sign-in form instead of the post-ad page. "
                "Sign in in the open Chrome window, then retry."
            )

    async def _ensure_site_location(self, city: str) -> None:
        """Kijiji may ask for an area before it will show the post-ad form."""
        page = self.page
        assert page is not None
        prompt = page.get_by_text(re.compile(r"to see classifieds ads or post your own ad", re.I))
        try:
            needs_location = await prompt.count() > 0 and await prompt.first.is_visible()
        except Exception:
            needs_location = False
        if not needs_location:
            return
        location_id = self._location_id_for_city(city)
        location_url = f"https://www.kijiji.ca/b-markham-york-region/l{location_id}"
        if location_id == 1700273:
            location_url = "https://www.kijiji.ca/b-city-of-toronto/l1700273"
        elif location_id == 1700272:
            location_url = "https://www.kijiji.ca/b-gta-greater-toronto-area/l1700272"
        logger.info("Setting Kijiji posting area via %s", location_url)
        await page.goto(location_url, wait_until="domcontentloaded")
        await self.random_delay(1, 2)
        await self._dismiss_consent()
        await page.goto(self.POST_AD_URL, wait_until="domcontentloaded")
        await self.random_delay(1.5, 3)
        await self._dismiss_consent()
        await self._raise_if_login_required()

    async def _first_visible(self, locators: list[Locator], timeout_ms: int = 8_000) -> Locator | None:
        deadline_steps = max(1, timeout_ms // 250)
        for _ in range(deadline_steps):
            for locator in locators:
                try:
                    if await locator.count() == 0:
                        continue
                    target = locator.first
                    if await target.is_visible():
                        return target
                except Exception:
                    continue
            if self.page:
                await self.page.wait_for_timeout(250)
        return None

    async def _enter_seed_title(self, title: str) -> None:
        page = self.page
        assert page is not None
        if await self._details_form_visible():
            return
        field = await self._first_visible(
            [
                page.get_by_role("textbox", name=re.compile(r"ad title|titre", re.I)),
                page.locator("textarea#AdTitleForm"),
                page.locator('textarea[name="AdTitleForm"]'),
                page.locator('input[data-testid="category-search-input"]'),
                page.locator('input[placeholder*="title" i]'),
                page.locator('input[name="categoryKeyword"]'),
                page.get_by_label(re.compile(r"ad title|titre", re.I)),
            ],
            timeout_ms=20_000,
        )
        if field is None:
            # Some sessions land on the category tree without a title seed.
            if await self._category_option_visible("Services"):
                return
            logger.info(
                "Kijiji Ad title selectors missed; asking local vision fallback"
            )
            try:
                await self._vision_fill("the Ad title field", title)
            except VisionFallbackError as exc:
                raise RuntimeError(
                    self._unexpected_page_message(
                        "Kijiji post-ad page did not show the Ad title field or category list. "
                        f"{exc}"
                    )
                ) from exc
        else:
            await field.click()
            await field.fill(title)
        await self.random_delay(0.4, 1.0)
        next_btn = await self._first_visible(
            [
                page.get_by_role("button", name=re.compile(r"^(next|suivant|continue)$", re.I)),
                page.locator('button[aria-controls="CategorySuggestion"]'),
                page.locator('button[data-testid="next-button"]'),
            ],
            timeout_ms=8_000,
        )
        if next_btn is not None:
            await next_btn.click()
        elif field is not None:
            await field.press("Enter")
        else:
            await page.keyboard.press("Enter")
        await self.random_delay(1.0, 2.0)

    async def _category_option_visible(self, label: str) -> bool:
        page = self.page
        assert page is not None
        option = await self._category_option(label)
        return option is not None

    async def _category_option(self, label: str) -> Locator | None:
        page = self.page
        assert page is not None
        pattern = re.compile(rf"^{re.escape(label)}$", re.I)
        return await self._first_visible(
            [
                page.get_by_role("button", name=pattern),
                page.get_by_role("link", name=pattern),
                page.get_by_role("option", name=pattern),
                page.locator("#CategorySuggestion").get_by_role("button", name=pattern),
                page.locator(f'button:text-is("{label}")'),
            ],
            timeout_ms=12_000,
        )

    async def _choose_service_category(self, category: str) -> None:
        page = self.page
        assert page is not None
        if await self._details_form_visible():
            change = await self._first_visible(
                [
                    page.get_by_role("button", name=re.compile(r"change category", re.I)),
                    page.get_by_role("link", name=re.compile(r"change category", re.I)),
                    page.get_by_text(re.compile(r"^change category$", re.I)),
                ],
                timeout_ms=2_000,
            )
            if change is None:
                logger.info("Kijiji details form already open; keeping the current category")
                return
            await change.click()
            await self.random_delay(0.8, 1.5)

        manual = await self._first_visible(
            [
                page.get_by_role("button", name=re.compile(r"manually select a category", re.I)),
                page.get_by_text(re.compile(r"manually select a category", re.I)),
            ],
            timeout_ms=2_000,
        )
        if manual is not None:
            await manual.click()
            await self.random_delay(0.5, 1.0)

        path = self._category_path(category)
        for index, label in enumerate(path):
            if await self._details_form_visible():
                return
            option = await self._category_option(label)
            if option is None:
                logger.info(
                    'Kijiji category selectors missed %r; asking local vision fallback',
                    label,
                )
                try:
                    await self._vision_click(f'the category button labeled "{label}"')
                except VisionFallbackError as exc:
                    raise RuntimeError(
                        self._unexpected_page_message(
                            f'Kijiji did not offer category "{label}" '
                            f'while walking {" > ".join(path[: index + 1])}. {exc}'
                        )
                    ) from exc
            else:
                await option.click()
            await self.random_delay(0.8, 1.6)
        logger.info("Selected Kijiji category path: %s", " > ".join(path))

    async def _wait_for_operator_category(self) -> None:
        """Pause until the operator picks a Kijiji category in the open Chrome window."""
        page = self.page
        assert page is not None
        if await self._details_form_visible():
            logger.info("Kijiji details form already open; skipping the category pause")
            return
        if await self._payment_required():
            await self._raise_if_payment_required("on the Kijiji posting page")

        message = (
            "Paused for Kijiji category choice. "
            "Select the category in the already-open Chrome window. "
            "Posting will continue after the category is chosen."
        )
        logger.info(message)
        print(message, flush=True)

        elapsed = 0
        step = 1_000
        while elapsed <= self.MANUAL_CATEGORY_TIMEOUT_MS:
            if await self._payment_required():
                await self._raise_if_payment_required("after the operator chose a category")
            if await self._operator_category_chosen():
                logger.info("Operator chose a Kijiji category; continuing")
                print("Category selected. Continuing Kijiji posting.", flush=True)
                return
            await page.wait_for_timeout(step)
            elapsed += step

        raise RuntimeError(
            self._unexpected_page_message(
                "Kijiji is still waiting for a category. "
                "Select it in the open Chrome window, then retry."
            )
        )

    async def _operator_category_chosen(self) -> bool:
        """True once the category picker is gone and posting can continue."""
        if await self._details_form_visible():
            return True
        if await self._package_step_visible():
            return True
        if await self._category_picker_visible():
            return False
        page = self.page
        if not page:
            return False
        url = page.url.lower()
        if "p-post-ad" in url:
            return True
        return False

    async def _category_picker_visible(self) -> bool:
        page = self.page
        if not page:
            return False
        if await self._details_form_visible():
            return False
        url = page.url.lower()
        if "p-select-category" in url:
            return True
        for label in ("Services", "Buy & Sell", "Real Estate", "Jobs"):
            if await self._quick_category_option_visible(label):
                return True
        manual = page.get_by_text(re.compile(r"manually select a category|select a category", re.I))
        return await self._quick_visible(manual)

    async def _quick_category_option_visible(self, label: str) -> bool:
        page = self.page
        if not page:
            return False
        pattern = re.compile(rf"^{re.escape(label)}$", re.I)
        return await self._quick_visible(page.get_by_role("button", name=pattern)) or await self._quick_visible(
            page.get_by_role("link", name=pattern)
        )

    async def _quick_visible(self, locator: Locator) -> bool:
        try:
            if await locator.count() == 0:
                return False
            return await locator.first.is_visible()
        except Exception:
            return False

    async def _package_step_visible(self) -> bool:
        page = self.page
        if not page or await self._details_form_visible():
            return False
        free = page.get_by_role(
            "button",
            name=re.compile(r"free listing|post for free|^free$", re.I),
        )
        if await self._quick_visible(free):
            return True
        package = page.locator('[data-testid^="package-"]')
        if await self._quick_visible(package):
            return True
        paid = page.get_by_role("button", name=re.compile(r"\$\s*\d|featured|urgent", re.I))
        return await self._quick_visible(paid)

    async def _free_listing_visible(self) -> bool:
        page = self.page
        if not page:
            return False
        candidates = [
            page.get_by_role("button", name=re.compile(r"free listing|post for free|^free$", re.I)),
            page.get_by_role("radio", name=re.compile(r"free", re.I)),
            page.locator('label:has-text("Free")'),
            page.locator('[data-testid="package-0-bottom-select"]').filter(
                has_text=re.compile(r"free", re.I)
            ),
        ]
        for locator in candidates:
            if await self._quick_visible(locator):
                return True
        return False

    async def _payment_required(self) -> bool:
        page = self.page
        if not page:
            return False
        if await self._looks_posted():
            return False

        url = page.url.lower()
        if any(token in url for token in self.PAYMENT_URL_TOKENS):
            if await self._free_listing_visible():
                return False
            if "checkout" in url and await self._free_checkout_visible():
                return False
            return True

        if await self._card_fields_visible():
            return True

        try:
            body = await page.locator("body").inner_text(timeout=2_000)
        except Exception:
            body = ""
        if self.PAYMENT_TEXT.search(body) and not await self._free_listing_visible():
            pay_button = page.get_by_role("button", name=self.PAID_CONTROL_TEXT)
            if await self._quick_visible(pay_button) or not await self._details_form_visible():
                return True

        if await self._details_form_visible():
            return False

        if await self._package_step_visible() and not await self._free_listing_visible():
            paid = page.get_by_role(
                "button",
                name=re.compile(r"pay|purchase|buy|\$\s*\d|featured|urgent", re.I),
            )
            if await self._quick_visible(paid):
                return True
        return False

    async def _card_fields_visible(self) -> bool:
        page = self.page
        if not page:
            return False
        fields = page.locator(
            'input[autocomplete="cc-number"], '
            'input[name*="cardNumber" i], '
            'input[name*="card-number" i], '
            'input[id*="cardNumber" i], '
            'iframe[title*="card" i], '
            'iframe[name*="card" i]'
        )
        return await self._quick_visible(fields)

    async def _free_checkout_visible(self) -> bool:
        page = self.page
        if not page:
            return False
        checkout = page.get_by_role("button", name=re.compile(r"checkout & post", re.I))
        if not await self._quick_visible(checkout):
            checkout = page.locator('[data-testid="checkout-post-btn"]')
            if not await self._quick_visible(checkout):
                return False
        try:
            label = (await checkout.first.inner_text()).strip()
        except Exception:
            label = ""
        return not self.PAID_CONTROL_TEXT.search(label)

    async def _raise_if_payment_required(self, when: str) -> None:
        if not await self._payment_required():
            return
        raise KijijiPaymentRequiredError(
            self._unexpected_page_message(
                f"Kijiji requires payment {when}. "
                "Posting stopped because payment is required. Payment was not submitted."
            )
        )

    async def _details_form_visible(self) -> bool:
        page = self.page
        if not page:
            return False
        if "p-post-ad.html" in page.url:
            return True
        field = await self._first_visible(
            [
                page.get_by_role("textbox", name=re.compile(r"^description", re.I)),
                page.locator('textarea[name="description"]'),
                page.locator("#pstad-descrptn"),
                page.locator('textarea[data-testid="description-input"]'),
            ],
            timeout_ms=500,
        )
        return field is not None

    async def _open_details_form(self) -> None:
        page = self.page
        assert page is not None
        if await self._details_form_visible():
            return
        if self.choose_category:
            await self._raise_if_payment_required("after the operator chose a category")
        # Services can show a free vs paid visibility step before the form.
        await self._choose_free_package_if_needed()
        if self.choose_category:
            await self._raise_if_payment_required("after the operator chose a category")
        for _ in range(20):
            if await self._details_form_visible():
                return
            if self.choose_category:
                await self._raise_if_payment_required("after the operator chose a category")
            await page.wait_for_timeout(500)
        logger.info(
            "Kijiji details form selectors missed; asking local vision fallback"
        )
        try:
            await self._vision_click(
                "the Next or Continue button that opens the ad details form"
            )
            await self.random_delay(1.0, 2.0)
            if await self._details_form_visible():
                return
        except VisionFallbackError as exc:
            raise RuntimeError(
                self._unexpected_page_message(
                    "Kijiji did not open the ad details form after category selection. "
                    f"{exc}"
                )
            ) from exc
        raise RuntimeError(
            self._unexpected_page_message(
                "Kijiji did not open the ad details form after category selection."
            )
        )

    async def _choose_free_package_if_needed(self) -> None:
        page = self.page
        assert page is not None
        if await self._details_form_visible():
            return
        free = await self._first_visible(
            [
                page.get_by_role("button", name=re.compile(r"free listing|post for free|^free$", re.I)),
                page.get_by_role("radio", name=re.compile(r"free", re.I)),
                page.locator('label:has-text("Free")'),
                page.locator('[data-testid="package-0-bottom-select"]').filter(
                    has_text=re.compile(r"free", re.I)
                ),
            ],
            timeout_ms=2_500,
        )
        if free is None:
            return
        label = ""
        try:
            label = (await free.inner_text()).strip()
        except Exception:
            pass
        # Never continue into a paid checkout from this helper.
        if re.search(r"checkout|pay|purchase|buy", label, re.I):
            return
        logger.info("Selecting Kijiji free listing option before the details form")
        await free.click()
        await self.random_delay(1.0, 2.0)

    async def _fill_details_form(
        self,
        ad_data: dict[str, Any],
        title: str,
        description: str,
        address: str,
    ) -> Path | None:
        page = self.page
        assert page is not None

        title_field = await self._first_visible(
            [
                page.locator('input[name="title"]'),
                page.locator("#postad-title"),
                page.locator('input[data-testid="title-input"]'),
                page.get_by_role("textbox", name=re.compile(r"ad title", re.I)),
                page.get_by_label(re.compile(r"ad title", re.I)),
            ],
            timeout_ms=8_000,
        )
        if title_field is not None:
            current = ""
            try:
                current = await title_field.input_value()
            except Exception:
                current = ""
            if current.strip() != title:
                await title_field.fill(title)
                await self.random_delay(0.3, 0.8)

        description_field = await self._first_visible(
            [
                page.get_by_role("textbox", name=re.compile(r"^description", re.I)),
                page.locator('textarea[name="description"]'),
                page.locator("#pstad-descrptn"),
                page.locator('textarea[data-testid="description-input"]'),
                page.get_by_label(re.compile(r"description", re.I)),
                page.locator('[contenteditable="true"][role="textbox"]'),
            ],
            timeout_ms=12_000,
        )
        if description_field is None:
            logger.info(
                "Kijiji description selectors missed; asking local vision fallback"
            )
            try:
                await self._vision_fill("the Description field", description)
            except VisionFallbackError as exc:
                raise RuntimeError(
                    self._unexpected_page_message(
                        f"Kijiji ad form has no description field. {exc}"
                    )
                ) from exc
        else:
            try:
                await description_field.fill(description)
            except Exception:
                await description_field.click()
                await page.keyboard.type(description)
        await self.random_delay(0.4, 1.0)

        await self._fill_price(ad_data.get("price"))
        await self._fill_location(address)
        await self._fill_phone(str(ad_data.get("phone") or "647-770-4820"))
        return await self._upload_photos(ad_data)

    async def _fill_price(self, price: Any) -> None:
        page = self.page
        assert page is not None
        price_text = "" if price is None else str(price).strip()
        has_price = price_text not in ("", "0", "None")
        if has_price:
            field = await self._first_visible(
                [
                    page.locator("#PriceAmount"),
                    page.locator('input[name="price"]'),
                    page.locator('input[data-testid="price-input"]'),
                    page.get_by_label(re.compile(r"^price", re.I)),
                    page.get_by_role("textbox", name=re.compile(r"price", re.I)),
                ],
                timeout_ms=5_000,
            )
            if field is not None:
                await field.fill(price_text)
                await self.random_delay(0.3, 0.8)
                return
        contact = await self._first_visible(
            [
                page.get_by_role("radio", name=re.compile(r"please contact|contact", re.I)),
                page.get_by_label(re.compile(r"please contact", re.I)),
                page.locator('label:has-text("Please Contact")'),
                page.get_by_role("radio", name=re.compile(r"^free$", re.I)),
                page.locator('label:has-text("Free")'),
            ],
            timeout_ms=3_000,
        )
        if contact is not None:
            await contact.click()
            await self.random_delay(0.3, 0.8)

    def _listing_address(self, ad_data: dict[str, Any]) -> str:
        """Return the ad address, or Vaughan, ON when the listing has none."""
        for key in ("address", "location", "city"):
            value = str(ad_data.get(key) or "").strip()
            if value:
                return self._normalize_address(value)
        logger.info("Ad has no address; using placeholder %s", self.PLACEHOLDER_ADDRESS)
        return self.PLACEHOLDER_ADDRESS

    def _normalize_address(self, value: str) -> str:
        text = re.sub(r"\s+", " ", value).strip(" ,")
        if not text:
            return self.PLACEHOLDER_ADDRESS
        if re.search(r"\bON\b", text, re.I) or "," in text:
            return text
        return f"{text}, ON"

    def _city_key(self, address: str) -> str:
        text = address.strip().lower()
        text = re.sub(r"\b[a-z]\d[a-z](?:\s*\d[a-z]\d)?\b", " ", text)
        text = text.replace(", on", " ").replace(" ontario", " ")
        text = re.sub(r"[^a-z\s]", " ", text)
        return re.sub(r"\s+", " ", text).strip()

    def _postal_code_for_address(self, address: str) -> str:
        match = re.search(r"\b([A-Za-z]\d[A-Za-z])(?:\s*\d[A-Za-z]\d)?\b", address)
        if match:
            return match.group(1).upper()
        city = self._city_key(address)
        if city in self.CITY_POSTAL_CODES:
            return self.CITY_POSTAL_CODES[city]
        for name, postal in self.CITY_POSTAL_CODES.items():
            if name in city or city in name:
                return postal
        return self.DEFAULT_POSTAL_CODE

    def _location_queries(self, address: str) -> list[str]:
        normalized = self._normalize_address(address)
        postal = self._postal_code_for_address(normalized)
        queries = [
            f"{postal} {normalized}",
            normalized,
            postal,
        ]
        seen: set[str] = set()
        unique: list[str] = []
        for query in queries:
            key = query.strip().lower()
            if key and key not in seen:
                seen.add(key)
                unique.append(query.strip())
        return unique

    async def _fill_location(self, address: str) -> None:
        page = self.page
        assert page is not None
        change = await self._first_visible(
            [
                page.get_by_role("button", name=re.compile(r"change( my)? location", re.I)),
                page.locator("#FESLocationModuleWrapper").get_by_role("button", name=re.compile(r"change", re.I)),
            ],
            timeout_ms=1_500,
        )
        if change is not None:
            await change.click()
            await self.random_delay(0.4, 0.9)

        field = await self._first_visible(
            [
                page.locator("#location"),
                page.locator("textarea#location"),
                page.locator('input[name="location"]'),
                page.locator('input[name="city"]'),
                page.locator('input[placeholder*="postal" i]'),
                page.locator('input[placeholder*="address" i]'),
                page.get_by_label(re.compile(r"location|postal|city|address", re.I)),
                page.get_by_role("textbox", name=re.compile(r"location|postal|city|address", re.I)),
                page.get_by_placeholder(re.compile(r"postal|street address|location", re.I)),
            ],
            timeout_ms=8_000,
        )
        if field is None:
            if await self._location_already_set(address):
                logger.info("Kijiji location field already set or not shown")
                return
            logger.info(
                "Kijiji location selectors missed; asking local vision fallback"
            )
            try:
                await self._vision_set_location(address)
                return
            except VisionFallbackError as exc:
                raise RuntimeError(
                    self._unexpected_page_message(
                        f"Kijiji location field was not found for {address}. {exc}"
                    )
                ) from exc

        last_error = ""
        for query in self._location_queries(address):
            try:
                await field.click()
                await field.fill("")
                await field.press_sequentially(query, delay=40)
                await self.random_delay(0.6, 1.2)
                suggestion = await self._first_visible(
                    [
                        page.get_by_role("option").filter(
                            has_text=re.compile(re.escape(self._city_key(address) or "vaughan"), re.I)
                        ),
                        page.get_by_role("option"),
                        page.locator('div[id^="LocationSelector-item"]'),
                        page.locator('ul[role="listbox"] li'),
                        page.locator('[role="listbox"] [role="option"]'),
                    ],
                    timeout_ms=4_000,
                )
                if suggestion is None:
                    last_error = f"no suggestion for {query!r}"
                    continue
                await suggestion.click()
                await self.random_delay(0.4, 0.9)
                logger.info("Filled Kijiji location with %s using query %s", address, query)
                return
            except Exception as exc:
                last_error = str(exc)
                continue
        logger.info(
            "Kijiji location suggestion selectors missed; asking local vision fallback"
        )
        try:
            await self._vision_click("the first matching location suggestion")
            await self.random_delay(0.4, 0.9)
            logger.info("Clicked Kijiji location suggestion with local vision")
            return
        except VisionFallbackError as exc:
            raise RuntimeError(
                self._unexpected_page_message(
                    f"Kijiji location could not be set to {address}. {last_error} {exc}".strip()
                )
            ) from exc

    def _existing_photo_files(self, ad_data: dict[str, Any]) -> list[Path]:
        found: list[Path] = []
        seen: set[str] = set()
        for raw in ad_data.get("photo_paths") or []:
            path = Path(str(raw))
            if not path.is_absolute():
                path = self.REPO_ROOT / path
            if not path.is_file():
                continue
            resolved = str(path.resolve())
            if resolved in seen:
                continue
            seen.add(resolved)
            found.append(path.resolve())
        if found:
            return found[: self.PHOTO_LIMIT]

        category = str(ad_data.get("category") or "").strip().lower()
        folders = []
        if category:
            folders.append(self.REPO_ROOT / "images" / category)
        folders.append(self.REPO_ROOT / "images" / "general")
        for folder in folders:
            if not folder.is_dir():
                continue
            for path in sorted(folder.iterdir()):
                if path.is_file() and path.suffix.lower() in {
                    ".jpg",
                    ".jpeg",
                    ".png",
                    ".webp",
                    ".gif",
                    ".bmp",
                }:
                    found.append(path.resolve())
            if found:
                break
        return found[: self.PHOTO_LIMIT]

    def _prepare_kijiji_photos(self, photos: list[Path]) -> tuple[list[Path], Path | None]:
        """Convert WebP and other unsupported files to JPEG for Kijiji upload."""
        prepared: list[Path] = []
        converted_dir: Path | None = None
        for photo in photos:
            suffix = photo.suffix.lower()
            if suffix in self.NATIVE_PHOTO_EXTS:
                prepared.append(photo)
                continue
            if converted_dir is None:
                converted_dir = Path(tempfile.mkdtemp(prefix="kijiji-photos-"))
            dest = converted_dir / f"{photo.stem}.jpg"
            try:
                subprocess.run(
                    [
                        "ffmpeg",
                        "-y",
                        "-i",
                        str(photo),
                        "-q:v",
                        "3",
                        str(dest),
                    ],
                    check=True,
                    capture_output=True,
                )
            except (OSError, subprocess.CalledProcessError) as exc:
                logger.warning("Could not convert %s for Kijiji upload: %s", photo, exc)
                continue
            if dest.is_file():
                prepared.append(dest)
        return prepared, converted_dir

    async def _upload_photos(self, ad_data: dict[str, Any]) -> Path | None:
        page = self.page
        assert page is not None
        photos = self._existing_photo_files(ad_data)
        if not photos:
            logger.info("No photo files exist for this ad; continuing without photos")
            return None

        prepared, converted_dir = self._prepare_kijiji_photos(photos)
        self._converted_photo_dir = converted_dir
        if not prepared:
            logger.warning("Photo files were found but none could be prepared for Kijiji upload")
            return converted_dir

        select_btn = await self._first_visible(
            [
                page.get_by_role("button", name=re.compile(r"select images|add photos|upload photos", re.I)),
                page.locator("#ImageUploadButton"),
                page.get_by_text(re.compile(r"^select images$", re.I)),
                page.locator('[aria-label*="photo" i], [aria-label*="image" i]'),
            ],
            timeout_ms=4_000,
        )

        uploaded = False
        file_input = page.locator(
            'input[type="file"], #FileUploadInput, input[accept*="image" i]'
        )
        try:
            if await file_input.count():
                await file_input.first.set_input_files([str(path) for path in prepared])
                uploaded = True
        except Exception as exc:
            logger.info("Direct Kijiji file input upload failed: %s", exc)

        if not uploaded and select_btn is not None:
            try:
                async with page.expect_file_chooser(timeout=5_000) as chooser_info:
                    await select_btn.click()
                chooser = await chooser_info.value
                await chooser.set_files([str(path) for path in prepared])
                uploaded = True
            except Exception as exc:
                logger.info("Kijiji file chooser upload failed: %s", exc)

        if not uploaded:
            logger.info(
                "Kijiji photo upload selectors missed; asking local vision fallback"
            )
            try:
                uploaded = await self._vision_upload_photos(prepared)
            except VisionFallbackError as exc:
                raise RuntimeError(
                    self._unexpected_page_message(
                        "Kijiji photo upload control was not found, so listing photos "
                        f"were not added. {exc}"
                    )
                ) from exc

        if not uploaded:
            raise RuntimeError(
                self._unexpected_page_message(
                    "Kijiji photo upload control was not found, so listing photos were not added."
                )
            )

        await self.random_delay(2.0, 4.0)
        logger.info("Uploaded %d photo(s) to the Kijiji listing", len(prepared))
        return converted_dir

    async def _fill_phone(self, phone: str) -> None:
        page = self.page
        assert page is not None
        field = await self._first_visible(
            [
                page.locator('input[name="phone"]'),
                page.locator('input[name="phoneNumber"]'),
                page.locator('input[type="tel"]'),
                page.get_by_role("textbox", name=re.compile(r"phone|e\.g\. 123", re.I)),
                page.get_by_placeholder(re.compile(r"123 456|phone", re.I)),
                page.get_by_label(re.compile(r"phone", re.I)),
            ],
            timeout_ms=4_000,
        )
        if field is None:
            logger.info("Kijiji phone field was not shown")
            return
        await field.fill(phone)
        await self.random_delay(0.3, 0.8)

    async def _submit_ad(self) -> None:
        page = self.page
        assert page is not None
        button = await self._first_visible(
            [
                page.get_by_role("button", name=re.compile(r"post your ad|post my ad", re.I)),
                page.locator('[data-testid="checkout-post-btn"]'),
                page.locator('button[data-testid="post-ad-button"]'),
                page.get_by_role("button", name=re.compile(r"^post ad$", re.I)),
                page.get_by_role("button", name=re.compile(r"checkout & post", re.I)),
            ],
            timeout_ms=8_000,
        )
        if button is None:
            if self.choose_category:
                await self._raise_if_payment_required("before submit")
            logger.info(
                "Kijiji Post Your Ad selectors missed; asking local vision fallback"
            )
            try:
                await self._vision_click("the Post Your Ad button")
            except VisionFallbackError as exc:
                raise RuntimeError(
                    self._unexpected_page_message(
                        f"Kijiji Post Your Ad button was not found. {exc}"
                    )
                ) from exc
            logger.info("Submitting Kijiji ad via local vision fallback")
        else:
            label = ""
            try:
                label = (await button.inner_text()).strip()
            except Exception:
                pass
            if self.choose_category and self.PAID_CONTROL_TEXT.search(label):
                raise KijijiPaymentRequiredError(
                    self._unexpected_page_message(
                        "Kijiji requires payment before this ad can be posted. "
                        "Posting stopped. Payment was not submitted."
                    )
                )
            logger.info("Submitting Kijiji ad")
            await button.click()
        await self.random_delay(2, 4)
        if self.choose_category:
            await self._raise_if_payment_required("after submit")
        await self._finish_free_checkout_if_needed()

    async def _finish_free_checkout_if_needed(self) -> None:
        """Services ads can show a free package step after Post Your Ad."""
        page = self.page
        assert page is not None
        if await self._looks_posted():
            return
        await self._choose_free_package_if_needed()
        checkout = await self._first_visible(
            [
                page.locator('[data-testid="checkout-post-btn"]'),
                page.get_by_role("button", name=re.compile(r"checkout & post", re.I)),
                page.locator('[data-testid="package-0-bottom-select"]').filter(
                    has_text=re.compile(r"free", re.I)
                ),
            ],
            timeout_ms=4_000,
        )
        if checkout is None:
            return
        label = ""
        try:
            label = (await checkout.inner_text()).strip()
        except Exception:
            pass
        if re.search(r"pay|purchase|buy now|credit", label, re.I):
            if self.choose_category:
                raise KijijiPaymentRequiredError(
                    self._unexpected_page_message(
                        "Kijiji requires payment after the selected category. "
                        "Posting stopped. Payment was not submitted."
                    )
                )
            logger.info("Skipping paid Kijiji checkout control: %s", label)
            return
        logger.info("Confirming Kijiji free listing checkout")
        await checkout.click()
        await self.random_delay(2, 4)

    async def _looks_posted(self) -> bool:
        page = self.page
        if not page:
            return False
        url = page.url.lower()
        if "kijiji.ca/v-" in url or "/m-my-ads" in url or "p-ad-submitted" in url:
            return True
        try:
            body = (await page.locator("body").inner_text(timeout=2_000)).lower()
        except Exception:
            return False
        return any(
            phrase in body
            for phrase in (
                "your ad has been posted",
                "your listing is now live",
                "successfully posted",
                "your ad is now live",
            )
        )

    async def _visible_post_error(self) -> str | None:
        page = self.page
        if not page:
            return None
        try:
            body = await page.locator("body").inner_text(timeout=2_000)
        except Exception:
            return None
        patterns = (
            r"please enter a valid postal code[^.]*",
            r"please enter a valid postal code or street address[^.]*",
            r"location not found[^.]*",
            r"your description must include at least 10 characters",
            r"please enter a title",
            r"sorry, something went wrong",
        )
        for pattern in patterns:
            match = re.search(pattern, body, re.I)
            if match:
                return match.group(0)[:240]
        return None

    async def _wait_for_post_result(self) -> str | None:
        page = self.page
        assert page is not None
        elapsed = 0
        step = 500
        checkout_retried = False
        while elapsed <= 25_000:
            if await self._looks_posted():
                url = page.url
                return url if "kijiji.ca" in url else None
            if self.choose_category:
                await self._raise_if_payment_required("after submit")
            error_text = await self._visible_post_error()
            if error_text and ("p-post-ad" in page.url or "p-select-category" in page.url):
                raise RuntimeError(
                    self._unexpected_page_message(
                        f"Kijiji rejected the ad form: {error_text}"
                    )
                )
            if not checkout_retried:
                await self._finish_free_checkout_if_needed()
                checkout_retried = True
            await page.wait_for_timeout(step)
            elapsed += step

        if await self._looks_posted():
            return page.url
        if self.choose_category:
            await self._raise_if_payment_required("after submit")
        raise RuntimeError(
            self._unexpected_page_message(
                "Kijiji did not confirm that the ad was published."
            )
        )
