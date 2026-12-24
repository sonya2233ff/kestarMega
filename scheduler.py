#!/usr/bin/env python3
"""Automatic posting scheduler for Kestar Property Services ads."""

from __future__ import annotations

import argparse
import asyncio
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

from db.database import Database, DatabaseError
from generators.text_generator import TextGenerator, TextGeneratorError
from posters.facebook import FacebookMarketplacePoster
from posters.kijiji import KijijiPoster

DEFAULT_CONFIG = ROOT / "config.yaml"
DEFAULT_ACCOUNTS = ROOT / "accounts.yaml"
LOG_FILE = ROOT / "scheduler.log"
POSTING_PLATFORMS = ("kijiji", "facebook")
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"}

logger = logging.getLogger("scheduler")


class SchedulerError(Exception):
    """Raised when scheduler configuration or posting cannot continue."""


def setup_logging() -> None:
    """Log to the console and to scheduler.log."""
    if logger.handlers:
        return
    logger.setLevel(logging.INFO)
    formatter = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")
    console = logging.StreamHandler(sys.stdout)
    console.setFormatter(formatter)
    file_handler = logging.FileHandler(LOG_FILE, encoding="utf-8")
    file_handler.setFormatter(formatter)
    logger.addHandler(console)
    logger.addHandler(file_handler)
    logger.propagate = False


def load_yaml_mapping(path: Path, label: str) -> dict[str, Any]:
    """Read a YAML file and require a mapping at the top level."""
    if not path.is_file():
        raise SchedulerError(f"{label} not found: {path}")
    try:
        with path.open("r", encoding="utf-8") as handle:
            data = yaml.safe_load(handle) or {}
    except yaml.YAMLError as exc:
        raise SchedulerError(f"Invalid YAML in {path}: {exc}") from exc
    except OSError as exc:
        raise SchedulerError(f"Cannot read {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise SchedulerError(f"{label} must be a mapping")
    return data


def load_app_config(path: Path) -> dict[str, Any]:
    """Read config.yaml, including the schedule section."""
    data = load_yaml_mapping(path, "Config file")
    business = data.get("business") or {}
    settings = data.get("settings") or {}
    schedule_cfg = data.get("schedule") or {}
    if not isinstance(business, dict) or not isinstance(settings, dict):
        raise SchedulerError("config.yaml needs 'business' and 'settings' mappings")
    if not isinstance(schedule_cfg, dict):
        raise SchedulerError("config.yaml 'schedule' must be a mapping")

    db_path = (
        settings.get("databasepath")
        or settings.get("database_path")
        or "kestar.db"
    )
    images_path = (
        settings.get("imagespath")
        or settings.get("images_path")
        or "./images"
    )
    return {
        "business": business,
        "database_path": _resolve_under_root(str(db_path)),
        "images_path": _resolve_under_root(str(images_path)),
        "templates_path": ROOT / "templates",
        "default_platform": str(settings.get("default_platform") or "manual"),
        "default_location": str(settings.get("default_location") or "Vaughan, ON"),
        "phone": str(business.get("phone") or "647-770-4820"),
        "schedule": {
            "posts_per_day": int(schedule_cfg.get("posts_per_day") or 4),
            "interval_minutes": int(schedule_cfg.get("interval_minutes") or 240),
            "active_start": str(schedule_cfg.get("active_start") or "09:00"),
            "active_end": str(schedule_cfg.get("active_end") or "21:00"),
        },
    }


def load_accounts(path: Path) -> dict[str, dict[str, str]]:
    """Read Kijiji and Facebook credentials from accounts.yaml."""
    data = load_yaml_mapping(path, "Accounts file")
    accounts = data.get("accounts") or {}
    if not isinstance(accounts, dict):
        raise SchedulerError("accounts.yaml needs an 'accounts' mapping")
    loaded: dict[str, dict[str, str]] = {}
    for platform in POSTING_PLATFORMS:
        entry = accounts.get(platform) or {}
        if not isinstance(entry, dict):
            raise SchedulerError(f"accounts.{platform} must be a mapping")
        loaded[platform] = {
            "username": str(entry.get("username") or "").strip(),
            "password": str(entry.get("password") or "").strip(),
        }
    return loaded


def _resolve_under_root(value: str) -> Path:
    path = Path(value)
    if not path.is_absolute():
        path = ROOT / path
    return path


def parse_hhmm(value: str) -> dt_time:
    """Parse an HH:MM clock value from config.yaml."""
    try:
        hour_text, minute_text = value.strip().split(":", 1)
        return dt_time(hour=int(hour_text), minute=int(minute_text))
    except (TypeError, ValueError) as exc:
        raise SchedulerError(f"Invalid time '{value}'. Use HH:MM") from exc


def in_active_window(schedule_cfg: dict[str, Any], now: datetime | None = None) -> bool:
    """Return True when local time is inside active_start/active_end."""
    current = (now or datetime.now()).time()
    start = parse_hhmm(str(schedule_cfg["active_start"]))
    end = parse_hhmm(str(schedule_cfg["active_end"]))
    if start <= end:
        return start <= current <= end
    return current >= start or current <= end


def posted_today_count(db: Database) -> int:
    """Count ads marked posted today in local time."""
    today = datetime.now().date().isoformat()
    count = 0
    for ad in db.list_ads(status="posted"):
        posted_at = str(ad.get("posted_at") or "")
        if not posted_at:
            continue
        try:
            stamp = datetime.fromisoformat(posted_at.replace("Z", "+00:00"))
        except ValueError:
            if posted_at.startswith(today):
                count += 1
            continue
        if stamp.astimezone().date().isoformat() == today:
            count += 1
    return count


def resolve_platform(ad: dict[str, Any], config: dict[str, Any], override: str | None = None) -> str:
    """Pick kijiji or facebook from the CLI, the ad row, or config."""
    candidates = [
        override,
        ad.get("platform"),
        config.get("default_platform"),
        "kijiji",
    ]
    for candidate in candidates:
        value = str(candidate or "").strip().lower()
        if value in POSTING_PLATFORMS:
            return value
    return "kijiji"


def city_from_location(location: str) -> str:
    """Turn 'Vaughan, ON' into the city value posters expect."""
    text = (location or "").strip()
    if not text:
        return "Vaughan"
    return text.split(",", 1)[0].strip() or text


def load_photo_paths(images_dir: Path, category: str) -> list[str]:
    """Collect local photos for a category, falling back to images/general."""
    folders = [images_dir / category]
    found: list[str] = []
    seen: set[str] = set()

    def collect(folder: Path) -> None:
        if not folder.is_dir():
            return
        for path in sorted(folder.iterdir()):
            if not path.is_file() or path.suffix.lower() not in IMAGE_EXTENSIONS:
                continue
            resolved = str(path.resolve())
            if resolved in seen:
                continue
            seen.add(resolved)
            found.append(resolved)

    collect(folders[0])
    if not found:
        collect(images_dir / "general")
    return found


def ad_to_poster_payload(
    ad: dict[str, Any],
    config: dict[str, Any],
    photo_paths: list[str] | None = None,
) -> dict[str, Any]:
    """Map a database row onto the keys KijijiPoster and FacebookMarketplacePoster expect."""
    photos = photo_paths
    if photos is None:
        photos = load_photo_paths(Path(config["images_path"]), str(ad.get("category") or ""))
    return {
        "category": ad.get("category") or "",
        "title": ad.get("title") or "",
        "description": ad.get("description") or "",
        "city": city_from_location(str(ad.get("location") or "")),
        "price": None,
        "phone": config.get("phone") or "647-770-4820",
        "photo_paths": photos,
    }


def poster_class_for(platform: str):
    """Return the real poster class for a platform name."""
    if platform == "kijiji":
        return KijijiPoster
    if platform == "facebook":
        return FacebookMarketplacePoster
    raise SchedulerError(f"Unsupported platform '{platform}'. Use kijiji or facebook")


async def publish_ad(
    *,
    platform: str,
    ad_data: dict[str, Any],
    username: str,
    password: str,
    dry_run: bool = False,
    headless: bool = True,
) -> dict[str, Any]:
    """Log in and create one ad through KijijiPoster or FacebookMarketplacePoster."""
    poster = poster_class_for(platform)(headless=headless, dry_run=dry_run)
    try:
        await poster.start()
        await poster.login(username, password)
        result = await poster.create_ad(ad_data)
        if not isinstance(result, dict):
            return {"success": False, "url": None, "error": "Poster returned no result"}
        return result
    except Exception as exc:
        logger.error("%s posting failed: %s", platform, exc)
        return {"success": False, "url": None, "error": str(exc)}
    finally:
        try:
            await poster.close()
        except Exception as exc:
            logger.warning("Could not close %s browser: %s", platform, exc)


def credentials_for(accounts: dict[str, dict[str, str]], platform: str) -> tuple[str, str]:
    """Return username and password, or raise if they are blank."""
    entry = accounts.get(platform) or {}
    username = str(entry.get("username") or "").strip()
    password = str(entry.get("password") or "").strip()
    if not username or not password:
        raise SchedulerError(
            f"Missing {platform} credentials in accounts.yaml. "
            f"Fill accounts.{platform}.username and password before live posting."
        )
    return username, password


def post_stored_ad(
    *,
    db: Database,
    ad: dict[str, Any],
    platform: str,
    config: dict[str, Any],
    accounts: dict[str, dict[str, str]],
    dry_run: bool = False,
    headless: bool = True,
    update_status: bool = True,
) -> dict[str, Any]:
    """Publish one stored ad and optionally write posted/failed back to SQLite."""
    username, password = credentials_for(accounts, platform)
    payload = ad_to_poster_payload(ad, config)
    logger.info(
        "Posting ad #%s to %s (dry_run=%s): %s",
        ad.get("id"),
        platform,
        dry_run,
        ad.get("title"),
    )
    result = asyncio.run(
        publish_ad(
            platform=platform,
            ad_data=payload,
            username=username,
            password=password,
            dry_run=dry_run,
            headless=headless,
        )
    )
    success = bool(result.get("success"))
    post_url = result.get("url")
    error = result.get("error")
    if dry_run:
        logger.info(
            "Dry-run finished for ad #%s on %s: success=%s",
            ad.get("id"),
            platform,
            success,
        )
        return result

    if not update_status:
        return result

    if success:
        db.update_status(int(ad["id"]), "posted", url=post_url, error=None)
        logger.info("Ad #%s posted on %s: %s", ad.get("id"), platform, post_url or "(URL unknown)")
    else:
        db.update_status(int(ad["id"]), "failed", url=post_url, error=str(error or "posting failed"))
        logger.error("Ad #%s failed on %s: %s", ad.get("id"), platform, error or "posting failed")
    return result


def post_next_draft(
    *,
    db: Database,
    config: dict[str, Any],
    accounts: dict[str, dict[str, str]],
    dry_run: bool = False,
    headless: bool = True,
    platform: str | None = None,
) -> int:
    """Take the oldest draft, post it, and return a process exit code."""
    ad = db.get_draft_post()
    if ad is None:
        logger.info("No draft ads to post.")
        return 0
    chosen = resolve_platform(ad, config, override=platform)
    try:
        result = post_stored_ad(
            db=db,
            ad=ad,
            platform=chosen,
            config=config,
            accounts=accounts,
            dry_run=dry_run,
            headless=headless,
            update_status=not dry_run,
        )
    except SchedulerError as exc:
        logger.error("%s", exc)
        return 1
    return 0 if result.get("success") else 1


def run_scheduled_job(
    *,
    db: Database,
    config: dict[str, Any],
    accounts: dict[str, dict[str, str]],
    dry_run: bool = False,
    headless: bool = True,
) -> None:
    """Post one draft when the active window and daily cap allow it."""
    schedule_cfg = config["schedule"]
    if not in_active_window(schedule_cfg):
        logger.info(
            "Outside active hours (%s-%s); skipping this run.",
            schedule_cfg["active_start"],
            schedule_cfg["active_end"],
        )
        return
    posted = posted_today_count(db)
    cap = int(schedule_cfg["posts_per_day"])
    if posted >= cap:
        logger.info("Daily cap reached (%s/%s); skipping this run.", posted, cap)
        return
    post_next_draft(
        db=db,
        config=config,
        accounts=accounts,
        dry_run=dry_run,
        headless=headless,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="scheduler.py",
        description="Post draft ads to Kijiji or Facebook Marketplace on a schedule.",
    )
    parser.add_argument(
        "--config",
        default=str(DEFAULT_CONFIG),
        help="Path to config.yaml (default: ./config.yaml)",
    )
    parser.add_argument(
        "--accounts",
        default=str(DEFAULT_ACCOUNTS),
        help="Path to accounts.yaml (default: ./accounts.yaml)",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Post one draft ad and exit",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Fill the poster form without submitting",
    )
    parser.add_argument(
        "--headed",
        action="store_true",
        help="Show the browser window instead of running headless",
    )
    parser.add_argument(
        "--platform",
        choices=POSTING_PLATFORMS,
        default=None,
        help="Force kijiji or facebook for this run",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    setup_logging()
    try:
        config = load_app_config(Path(args.config))
        accounts = load_accounts(Path(args.accounts))
        db = Database(config["database_path"])
        # Touch the generator so missing templates fail early, matching main.py.
        TextGenerator(
            templates_dir=config["templates_path"],
            images_dir=config["images_path"],
            business=config["business"],
        )
        headless = not args.headed
        if args.once:
            logger.info("Running a single posting attempt.")
            return post_next_draft(
                db=db,
                config=config,
                accounts=accounts,
                dry_run=args.dry_run,
                headless=headless,
                platform=args.platform,
            )

        interval = max(int(config["schedule"]["interval_minutes"]), 1)
        logger.info(
            "Scheduler started: every %s minute(s), %s post(s)/day, active %s-%s.",
            interval,
            config["schedule"]["posts_per_day"],
            config["schedule"]["active_start"],
            config["schedule"]["active_end"],
        )
        schedule.every(interval).minutes.do(
            run_scheduled_job,
            db=db,
            config=config,
            accounts=accounts,
            dry_run=args.dry_run,
            headless=headless,
        )
        run_scheduled_job(
            db=db,
            config=config,
            accounts=accounts,
            dry_run=args.dry_run,
            headless=headless,
        )
        while True:
            schedule.run_pending()
            time.sleep(30)
    except (SchedulerError, DatabaseError, TextGeneratorError) as exc:
        logger.error("%s", exc)
        return 1
    except KeyboardInterrupt:
        logger.info("Scheduler stopped.")
        return 130


if __name__ == "__main__":
    sys.exit(main())
