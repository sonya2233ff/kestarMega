"""Facebook Marketplace ad poster using Playwright."""

from __future__ import annotations

import logging
from typing import Any

from posters.base import BasePoster

logger = logging.getLogger("poster.facebook")


class FacebookMarketplacePoster(BasePoster):
    """Post ads to Facebook Marketplace via browser automation."""

    LOGIN_URL = "https://www.facebook.com"
    MARKETPLACE_URL = "https://www.facebook.com/marketplace"

    async def login(self, username: str, password: str) -> None:
        """Reuse the Facebook session in the open Chrome window, or sign in if needed."""
        if not self.page:
            raise RuntimeError("Poster not started. Call start() first.")

        await self.page.goto(self.LOGIN_URL, wait_until="domcontentloaded")
        await self.random_delay(3, 6)

        if await self._looks_logged_in():
            logger.info("Facebook session already signed in; skipping credential login")
            return

        if await self._checkpoint_pending():
            await self._wait_for_manual_verification()
            return

        if not username or not password:
            raise RuntimeError(
                "Facebook is not signed in in the open Chrome window, and no credentials were provided."
            )

        # Current logged-out form uses name=email / name=pass. Older pages used #email / #pass.
        await self.fill('input[name="email"], #email', username)
        await self.fill('input[name="pass"], #pass', password)
        try:
            await self.click('button[name="login"]')
        except Exception:
            login_button = self.page.get_by_role("button", name="Log in")
            await login_button.first.click()
            await self.random_delay(1.0, 2.0)
        await self.page.wait_for_load_state("networkidle")
        await self.random_delay(3, 6)

        # Handle "Save Device" dialog if it appears
        try:
            await self.click('text=Not Now')
            await self.random_delay(1, 2)
        except Exception:
            pass

        if await self._checkpoint_pending():
            await self._wait_for_manual_verification()
            return

        logger.info("Facebook login completed for %s", username)

    async def _looks_logged_in(self) -> bool:
        page = self.page
        if not page:
            return False
        try:
            email = page.locator('input[name="email"], #email')
            password = page.locator('input[name="pass"], #pass')
            if await email.count() and await email.first.is_visible():
                return False
            if await password.count() and await password.first.is_visible():
                return False
        except Exception:
            pass
        try:
            body = (await page.locator("body").inner_text(timeout=2_000)).lower()
            if "log into facebook" in body or "email or mobile number" in body:
                return False
        except Exception:
            pass
        url = page.url.lower()
        if "facebook.com" not in url:
            return False
        if any(token in url for token in ("/login", "checkpoint", "two_factor", "recover")):
            return False
        return True

    async def _checkpoint_pending(self) -> bool:
        page = self.page
        if not page:
            return False
        url = page.url.lower()
        if any(token in url for token in ("checkpoint", "two_factor", "two-factor")):
            return True
        try:
            body = (await page.locator("body").inner_text(timeout=2_000)).lower()
        except Exception:
            return False
        return any(
            phrase in body
            for phrase in (
                "enter the code",
                "confirmation code",
                "check your email",
                "we sent you a code",
                "approve this login",
            )
        )

    async def _wait_for_manual_verification(self) -> None:
        page = self.page
        if not page:
            return
        logger.info(
            "Facebook asked for a verification step. Complete it in the open Chrome window."
        )
        elapsed = 0
        timeout_ms = 180_000
        while elapsed <= timeout_ms:
            if await self._looks_logged_in() and not await self._checkpoint_pending():
                logger.info("Facebook verification completed in the existing Chrome session")
                return
            await page.wait_for_timeout(1_000)
            elapsed += 1_000
        raise RuntimeError(
            "Facebook is still waiting for verification. "
            "Complete the check in the open Chrome window, then retry."
        )

    async def create_ad(self, ad_data: dict[str, Any]) -> dict[str, Any]:
        """Create and publish (or dry-run) a listing on Facebook Marketplace.

        Expected ad_data keys:
            category    – e.g. "renovation", "painting"
            title       – ad headline
            description – ad body text
            city        – location, e.g. "Vaughan"
            price       – numeric or None for service listings
            phone       – contact number (default 647-770-4820)
            photo_paths – list of file paths to upload
        """
        try:
            # Navigate to Marketplace
            await self.page.goto(self.MARKETPLACE_URL, wait_until="domcontentloaded")
            await self.random_delay(3, 5)

            # Click "Create new listing"
            await self.page.get_by_text("Create new listing").click()
            await self.random_delay(2, 4)

            # Choose listing type — "Item for Sale" for services
            await self.page.get_by_text("Item for Sale").click()
            await self.random_delay(2, 3)

            # --- Photos ---
            photos = ad_data.get("photo_paths") or []
            if photos:
                await self.upload_files('input[type="file"]', photos)

            # --- Title ---
            title_input = self.page.get_by_label("Title")
            await title_input.fill(ad_data.get("title", ""))
            await self.random_delay(1, 2)

            # --- Price ---
            price = ad_data.get("price")
            if price and str(price).strip() not in ("", "0", "None"):
                price_input = self.page.get_by_label("Price")
                await price_input.fill(str(price))
                await self.random_delay(1, 2)

            # --- Description ---
            desc_input = self.page.get_by_label("Description")
            await desc_input.fill(ad_data.get("description", ""))
            await self.random_delay(1, 2)

            # --- Location ---
            city = ad_data.get("city", "Vaughan")
            location_input = self.page.get_by_label("Location")
            await location_input.fill(city)
            await self.random_delay(1, 2)
            # Pick the first suggestion
            await self.page.get_by_role("option").first.click()
            await self.random_delay(1, 2)

            # --- Category (Services) ---
            try:
                category_dropdown = self.page.get_by_label("Category")
                await category_dropdown.select_option(label="Services")
                await self.random_delay(1, 2)
            except Exception:
                pass  # might not be required

            # --- Submit or dry-run ---
            if self.dry_run:
                await self.screenshot("facebook_dry_run")
                logger.info("Dry-run: form filled, submission skipped")
                return {"success": True, "url": None, "dry_run": True}

            await self.page.get_by_text("Next").click()
            await self.random_delay(2, 3)
            await self.page.get_by_text("Publish").click()
            await self.page.wait_for_load_state("networkidle")
            await self.random_delay(3, 5)

            post_url = self.page.url if "facebook.com/marketplace" in self.page.url else None
            logger.info("Ad posted on Facebook Marketplace: %s", post_url or "(URL unknown)")
            return {"success": True, "url": post_url, "dry_run": False}

        except Exception as exc:
            logger.error("Facebook Marketplace posting failed: %s", exc)
            await self.screenshot("facebook_error")
            return {"success": False, "url": None, "error": str(exc)}

