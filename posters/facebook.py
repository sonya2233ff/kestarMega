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
        """Log in to Facebook with the given credentials."""
        await self.page.goto(self.LOGIN_URL, wait_until="domcontentloaded")
        await self.random_delay(3, 6)

        # Facebook login form
        await self.fill("#email", username)
        await self.fill("#pass", password)
        await self.click('button[name="login"]')
        await self.page.wait_for_load_state("networkidle")
        await self.random_delay(3, 6)

        # Handle "Save Device" dialog if it appears
        try:
            await self.click('text=Not Now')
            await self.random_delay(1, 2)
        except Exception:
            pass

        logger.info("Facebook login completed for %s", username)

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

