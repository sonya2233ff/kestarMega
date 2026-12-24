"""Kijiji ad poster using Playwright."""

from __future__ import annotations

import logging
from typing import Any

from posters.base import BasePoster

logger = logging.getLogger("poster.kijiji")


class KijijiPoster(BasePoster):
    """Post ads to Kijiji Canada via browser automation."""

    LOGIN_URL = "https://www.kijiji.ca/t-login.html"
    POST_AD_URL = "https://www.kijiji.ca/p-ad.html"

    async def login(self, username: str, password: str) -> None:
        """Log in to Kijiji with the given credentials."""
        await self.page.goto(self.LOGIN_URL, wait_until="domcontentloaded")
        await self.random_delay(3, 6)

        # Kijiji login form fields
        await self.fill("#LoginEmailOrNickname", username)
        await self.fill("#login-password", password)
        await self.click('button[type="submit"]')
        await self.page.wait_for_load_state("networkidle")
        await self.random_delay(2, 4)
        logger.info("Kijiji login completed for %s", username)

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


