"""Kijiji ad poster using Playwright."""

from __future__ import annotations

import logging
import re
from typing import Any
from urllib.parse import urlparse

from playwright.async_api import Locator, TimeoutError as PlaywrightTimeoutError

from posters.base import BasePoster

logger = logging.getLogger("poster.kijiji")


class KijijiLoginError(RuntimeError):
    """Raised when Kijiji sign-in cannot complete."""


class KijijiPoster(BasePoster):
    """Post ads to Kijiji Canada via browser automation."""

    HOME_URL = "https://www.kijiji.ca/"
    # Old /t-login.html now 404s. Current sign-in starts here and redirects to id.kijiji.ca.
    LOGIN_URL = "https://www.kijiji.ca/consumer/login"
    # /p-ad.html currently 404s. Kijiji's Post Ad button opens this category page.
    POST_AD_URL = "https://www.kijiji.ca/p-select-category.html"
    MANUAL_VERIFY_TIMEOUT_MS = 180_000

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
            email = await self._wait_for_login_field(
                self.EMAIL_SELECTORS,
                self.EMAIL_LABELS,
                "email/username",
            )
            await email.fill(username)
            await self.random_delay(0.5, 1.5)

            password_field = await self._wait_for_login_field(
                self.PASSWORD_SELECTORS,
                self.PASSWORD_LABELS,
                "password",
            )
            await password_field.fill(password)
            await self.random_delay(0.5, 1.5)

            submit = await self._wait_for_submit()
            await submit.click()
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
            price       – numeric or None / "0" for no-price listings
            phone       – contact number (default 647-770-4820)
            photo_paths – list of file paths to upload
        """
        try:
            await self.page.goto(self.POST_AD_URL, wait_until="domcontentloaded")
            await self.random_delay(3, 5)

            # --- Step 1: Category ---
            category_label = ad_data.get("category", "").strip().lower()
            # Try to select the appropriate sub‑category under "Services"
            await self.page.get_by_role("combobox", name="Category").select_option(label=category_label.title())
            await self.random_delay(1, 2)

            # --- Step 2: Title ---
            await self.fill('input[name="title"]', ad_data.get("title", ""))

            # --- Step 3: Description ---
            await self.fill('textarea[name="description"]', ad_data.get("description", ""))

            # --- Step 4: Price ---
            price = ad_data.get("price")
            if price and str(price).strip() not in ("", "0", "None"):
                await self.fill('input[name="price"]', str(price))
            else:
                # Mark as "Free" / "To be discussed"
                try:
                    await self.click('label:has-text("Free")')
                except Exception:
                    pass  # field may not exist

            # --- Step 5: Location ---
            city = ad_data.get("city", "Vaughan")
            await self.fill('input[name="city"]', city)

            # --- Step 6: Phone ---
            phone = ad_data.get("phone", "647-770-4820")
            await self.fill('input[name="phone"]', phone)

            # --- Step 7: Photos ---
            photos = ad_data.get("photo_paths") or []
            if photos:
                await self.upload_files('input[type="file"]', photos)

            # --- Step 8: Submit or dry-run ---
            if self.dry_run:
                await self.screenshot("kijiji_dry_run")
                logger.info("Dry-run: ad form filled, submission skipped")
                return {"success": True, "url": None, "dry_run": True}

            await self.click('button:has-text("Post Ad")')
            await self.page.wait_for_load_state("networkidle")
            await self.random_delay(3, 5)

            # Try to grab the published ad URL
            post_url = self.page.url if "kijiji.ca/v-" in self.page.url else None
            logger.info("Ad posted on Kijiji: %s", post_url or "(URL unknown)")
            return {"success": True, "url": post_url, "dry_run": False}

        except Exception as exc:
            logger.error("Kijiji posting failed: %s", exc)
            await self.screenshot("kijiji_error")
            return {"success": False, "url": None, "error": str(exc)}
