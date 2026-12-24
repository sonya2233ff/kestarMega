"""Scheduler for automated ad posting.

Reads config.yaml, picks draft ads from the database and posts them
at configured intervals via KijijiPoster / FacebookMarketplacePoster.

Usage:
    python scheduler.py               # start the scheduler loop
    python scheduler.py --once        # post one draft and exit
    python scheduler.py --dry-run     # fill forms but do not submit
    python scheduler.py --choose-category  # pause so the operator can pick the Kijiji category
"""

from __future__ import annotations

import argparse
import logging
import sys
import time
from datetime import datetime, time as dt_time
from pathlib import Path
from typing import Any

import schedule
import yaml

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from db.database import Database
from posters.kijiji import KijijiPoster
from posters.facebook import FacebookMarketplacePoster

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(name)s  %(message)s",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler(ROOT / "poster.log", encoding="utf-8"),
    ],
)
logger = logging.getLogger("scheduler")

DEFAULT_CONFIG = ROOT / "config.yaml"
DEFAULT_ACCOUNTS = ROOT / "accounts.yaml"
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"}


def load_config(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    return data


def load_accounts(path: Path) -> dict[str, dict[str, str]]:
    """Load platform credentials from accounts.yaml."""
    if not path.is_file():
        logger.warning("Accounts file %s not found. Create accounts.yaml first.", path)
        return {}
    with path.open("r", encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    accounts = data.get("accounts") or {}
    return {k: v for k, v in accounts.items() if isinstance(v, dict)}


def is_active_hours(start_str: str, end_str: str) -> bool:
    """Return True if current time is between start_str and end_str."""
    now = datetime.now().time()
    start = dt_time.fromisoformat(start_str)
    end = dt_time.fromisoformat(end_str)
    if start <= end:
        return start <= now <= end
    else:  # spans midnight
        return now >= start or now <= end


def _photo_paths_for_ad(ad: dict[str, Any]) -> list[str]:
    """Return existing photo files for an ad, falling back to the category folder."""
    found: list[str] = []
    seen: set[str] = set()
    for raw in ad.get("photo_paths") or []:
        path = Path(str(raw))
        if not path.is_absolute():
            path = ROOT / path
        if path.is_file():
            resolved = str(path.resolve())
            if resolved not in seen:
                seen.add(resolved)
                found.append(resolved)
    if found:
        return found

    category = str(ad.get("category") or "").strip().lower()
    folders = []
    if category:
        folders.append(ROOT / "images" / category)
    folders.append(ROOT / "images" / "general")
    for folder in folders:
        if not folder.is_dir():
            continue
        for path in sorted(folder.iterdir()):
            if path.is_file() and path.suffix.lower() in IMAGE_EXTENSIONS:
                found.append(str(path.resolve()))
        if found:
            break
    return found


def post_draft(
    db: Database,
    accounts: dict,
    dry_run: bool = False,
    choose_category: bool = False,
) -> int:
    """Fetch one draft ad and post it. Returns 0 on success, 1 on failure."""
    ad = db.get_draft_post()
    if not ad:
        logger.info("No draft ads to post")
        return 0

    platform = ad.get("platform") or "kijiji"
    account = accounts.get(platform)
    if not account:
        logger.warning("No account configured for %s — skipping", platform)
        db.update_status(ad["id"], "failed", error=f"No account for {platform}")
        return 1

    username = account.get("username", "")
    password = account.get("password", "")
    if not username or not password:
        logger.warning("Incomplete credentials for %s — skipping", platform)
        db.update_status(ad["id"], "failed", error=f"Incomplete credentials for {platform}")
        return 1

    location = str(ad.get("location") or "").strip() or "Vaughan, ON"
    photo_paths = _photo_paths_for_ad(ad)
    ad_data = {
        "category": ad.get("category", ""),
        "title": ad.get("title", ""),
        "description": ad.get("description", ""),
        "city": location.replace(", ON", "").strip() or "Vaughan",
        "location": location,
        "address": location,
        "price": ad.get("price"),
        "phone": ad.get("phone") or "647-770-4820",
        "photo_paths": photo_paths,
    }

    if platform == "kijiji":
        poster = KijijiPoster(
            headless=not dry_run,
            dry_run=dry_run,
            choose_category=choose_category,
        )
        if choose_category:
            logger.info(
                "Kijiji posting will pause at the category step for a manual choice"
            )
    elif platform == "facebook":
        poster = FacebookMarketplacePoster(headless=not dry_run, dry_run=dry_run)
    else:
        logger.warning("Unknown platform '%s' — skipping", platform)
        db.update_status(ad["id"], "failed", error=f"Unknown platform '{platform}'")
        return 1

    import asyncio

    async def _post():
        try:
            await poster.start()
            await poster.login(username, password)
            result = await poster.create_ad(ad_data)
            return result
        finally:
            await poster.close()

    try:
        result = asyncio.run(_post())
    except Exception as exc:
        db.update_status(ad["id"], "failed", error=str(exc))
        logger.error("Failed to post ad #%d on %s: %s", ad["id"], platform, exc)
        return 1

    if result.get("success"):
        if result.get("dry_run"):
            logger.info("Dry-run finished for ad #%d on %s; ad was not submitted", ad["id"], platform)
            return 0
        db.update_status(
            ad["id"],
            "posted",
            url=result.get("url"),
            error=None,
        )
        logger.info("Posted ad #%d on %s — %s", ad["id"], platform, result.get("url", ""))
        return 0
    else:
        db.update_status(ad["id"], "failed", error=result.get("error"))
        if result.get("payment_required"):
            logger.error(
                "Kijiji requires payment for ad #%d on %s: %s",
                ad["id"],
                platform,
                result.get("error"),
            )
        else:
            logger.error("Failed to post ad #%d on %s: %s", ad["id"], platform, result.get("error"))
        return 1


def run_scheduler(
    config: dict,
    db: Database,
    accounts: dict,
    dry_run: bool = False,
    choose_category: bool = False,
) -> None:
    """Run the scheduler loop until interrupted."""
    schedule_cfg = config.get("schedule", {})
    interval = schedule_cfg.get("interval_minutes", 240)
    active_start = schedule_cfg.get("active_start", "09:00")
    active_end = schedule_cfg.get("active_end", "21:00")

    def job():
        if not is_active_hours(active_start, active_end):
            logger.debug("Outside active hours — skipping")
            return
        post_draft(db, accounts, dry_run=dry_run, choose_category=choose_category)

    schedule.every(interval).minutes.do(job)

    logger.info("=" * 50)
    logger.info("Scheduler started")
    logger.info("  Interval: every %d minutes", interval)
    logger.info("  Active hours: %s – %s", active_start, active_end)
    logger.info("  Dry-run: %s", dry_run)
    logger.info("  Choose category: %s", choose_category)
    logger.info("=" * 50)

    job()  # run once immediately

    try:
        while True:
            schedule.run_pending()
            time.sleep(30)
    except KeyboardInterrupt:
        logger.info("Scheduler stopped by user")


def main() -> None:
    parser = argparse.ArgumentParser(description="Kestar ad poster scheduler")
    parser.add_argument("--config", default=str(DEFAULT_CONFIG), help="Path to config.yaml")
    parser.add_argument("--accounts", default=str(DEFAULT_ACCOUNTS), help="Path to accounts.yaml")
    parser.add_argument("--dry-run", action="store_true", help="Fill forms but do not submit")
    parser.add_argument("--once", action="store_true", help="Post one draft and exit")
    parser.add_argument(
        "--choose-category",
        action="store_true",
        help="Pause on the Kijiji category step so the operator can choose in Chrome",
    )
    args = parser.parse_args()

    config = load_config(Path(args.config))
    accounts = load_accounts(Path(args.accounts))

    db_path = config.get("settings", {}).get("databasepath", "kestar.db")
    db = Database(db_path)

    if args.once:
        sys.exit(
            post_draft(
                db,
                accounts,
                dry_run=args.dry_run,
                choose_category=args.choose_category,
            )
        )
    else:
        run_scheduler(
            config,
            db,
            accounts,
            dry_run=args.dry_run,
            choose_category=args.choose_category,
        )


if __name__ == "__main__":
    main()
