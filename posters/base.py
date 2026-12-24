"""Base class for browser-based ad posting on classifieds platforms."""

from __future__ import annotations

import asyncio
import logging
import random
from pathlib import Path
from typing import Any

from playwright.async_api import async_playwright, Browser, Page

logger = logging.getLogger("poster")


class BasePoster:
    """Base class for posting ads via Playwright-driven browser automation.

    Subclasses implement platform-specific logic (login, form filling, submission)
    while this class provides shared browser lifecycle and utility methods.
    """

    def __init__(self, headless: bool = True, dry_run: bool = False) -> None:
        self.headless = headless
        self.dry_run = dry_run
        self._playwright = None
        self.browser: Browser | None = None
        self.page: Page | None = None

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def start(self) -> None:
        """Launch a Chromium browser instance and open a new page."""
        self._playwright = await async_playwright().start()
        self.browser = await self._playwright.chromium.launch(headless=self.headless)
        self.page = await self.browser.new_page()
        self.page.set_default_timeout(30_000)
        logger.info("Browser started (headless=%s, dry_run=%s)", self.headless, self.dry_run)

    async def close(self) -> None:
        """Close the browser and release resources."""
        if self.browser:
            await self.browser.close()
        if self._playwright:
            await self._playwright.stop()
        logger.info("Browser closed")

    # ------------------------------------------------------------------
    # Utility helpers
    # ------------------------------------------------------------------

    async def random_delay(self, min_sec: float = 2.0, max_sec: float = 5.0) -> None:
        """Wait a random amount of time to appear more human-like."""
        await asyncio.sleep(random.uniform(min_sec, max_sec))

    async def fill(self, selector: str, value: str) -> None:
        """Fill a visible input field identified by a CSS selector."""
        if not self.page:
            raise RuntimeError("Poster not started. Call start() first.")
        await self.page.fill(selector, value)
        await self.random_delay(0.5, 1.5)

    async def click(self, selector: str) -> None:
        """Click an element identified by a CSS selector."""
        if not self.page:
            raise RuntimeError("Poster not started. Call start() first.")
        await self.page.click(selector)
        await self.random_delay(1.0, 2.0)

    async def screenshot(self, name: str = "debug") -> Path:
        """Take a full-page screenshot for debugging / dry-run review.

        Returns the path of the saved PNG file.
        """
        if not self.page:
            raise RuntimeError("Poster not started. Call start() first.")
        path = Path(f"{name}_{random.randint(1000, 9999)}.png")
        await self.page.screenshot(path=str(path), full_page=True)
        logger.info("Screenshot saved: %s", path)
        return path

    async def upload_files(self, selector: str, file_paths: list[str | Path]) -> None:
        """Upload one or more files via a file-input element."""
        if not self.page:
            raise RuntimeError("Poster not started. Call start() first.")
        resolved = [str(p) for p in file_paths]
        await self.page.set_input_files(selector, resolved)
        await self.random_delay(1.0, 2.0)
        logger.info("Uploaded %d file(s)", len(resolved))

    # ------------------------------------------------------------------
    // Placeholder — subclasses override
    // ------------------------------------------------------------------

    async def login(self, url: str, username_sel: str, password_sel: str,
                    username: str, password: str) -> None:
        """Navigate to a login page and authenticate."""
        if not self.page:
            raise RuntimeError("Poster not started.")
        await self.page.goto(url, wait_until="domcontentloaded")
        await self.random_delay()
        await self.fill(username_sel, username)
        await self.fill(password_sel, password)
        await self.click('button[type="submit"]')
        await self.page.wait_for_load_state("networkidle")
        logger.info("Logged in to %s", url)

    async def create_ad(self, ad_data: dict[str, Any]) -> dict[str, Any]:
        """Placeholder — subclasses implement platform-specific ad creation.

        Returns dict with keys: success (bool), url (str | None), error (str | None)
        """
        raise NotImplementedError

