#!/usr/bin/env python3
"""CLI for Kestar Property Services local ad drafts.

This tool stores templates, photos, and generated copy on disk.
It does not post to classifieds sites and does not need API keys.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from db.database import ALLOWED_STATUSES, EXPORT_FORMATS, Database, DatabaseError
from generators.text_generator import TextGenerator, TextGeneratorError

DEFAULT_CONFIG = ROOT / "config.yaml"


class ConfigError(Exception):
    """Raised when config.yaml is missing or invalid."""


def load_config(path: Path) -> dict[str, Any]:
    """Read config.yaml and normalize setting key names."""
    if not path.is_file():
        raise ConfigError(f"Config file not found: {path}")
    try:
        with path.open("r", encoding="utf-8") as handle:
            data = yaml.safe_load(handle) or {}
    except yaml.YAMLError as exc:
        raise ConfigError(f"Invalid YAML in {path}: {exc}") from exc
    except OSError as exc:
        raise ConfigError(f"Cannot read {path}: {exc}") from exc

    if not isinstance(data, dict):
        raise ConfigError("config.yaml must be a mapping")

    business = data.get("business") or {}
    settings = data.get("settings") or {}
    if not isinstance(business, dict) or not isinstance(settings, dict):
        raise ConfigError("config.yaml needs 'business' and 'settings' mappings")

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
    categories = business.get("categories") or []
    if not isinstance(categories, list) or not categories:
        raise ConfigError("business.categories must be a non-empty list")

    return {
        "business": business,
        "categories": [str(item).strip().lower() for item in categories if str(item).strip()],
        "database_path": _resolve_under_root(str(db_path)),
        "images_path": _resolve_under_root(str(images_path)),
        "templates_path": ROOT / "templates",
        "default_platform": str(settings.get("default_platform") or "manual"),
        "default_location": str(settings.get("default_location") or "Vaughan, ON"),
    }


def _resolve_under_root(value: str) -> Path:
    path = Path(value)
    if not path.is_absolute():
        path = ROOT / path
    return path


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="main.py",
        description=(
            "Generate local service-ad drafts for Kestar Property Services. "
            "Copy is stored in SQLite for manual posting."
        ),
    )
    parser.add_argument(
        "--config",
        default=str(DEFAULT_CONFIG),
        help="Path to config.yaml (default: ./config.yaml)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    add = sub.add_parser("add", help="Generate and store one ad")
    add.add_argument("--category", required=True, help="Template category, e.g. painting")
    add.add_argument("--location", default=None, help="City or area, e.g. Vaughan")
    add.add_argument("--platform", default=None, help="Target board label (default: manual)")

    add_all = sub.add_parser("add-all", help="Generate one ad for every configured category")
    add_all.add_argument("--location", default=None, help="City or area for every new ad")
    add_all.add_argument("--platform", default=None, help="Target board label (default: manual)")

    listing = sub.add_parser("list", help="Show stored ads")
    listing.add_argument("--category", default=None, help="Filter by category")
    listing.add_argument(
        "--status",
        default=None,
        choices=ALLOWED_STATUSES,
        help="Filter by status",
    )

    export = sub.add_parser("export", help="Export ads for manual posting")
    export.add_argument("--format", default="csv", choices=EXPORT_FORMATS, dest="fmt")
    export.add_argument("--output", required=True, help="Output file path")
    export.add_argument("--category", default=None, help="Filter by category")
    export.add_argument(
        "--status",
        default=None,
        choices=ALLOWED_STATUSES,
        help="Filter by status",
    )

    mark = sub.add_parser("mark", help="Update an ad status after manual posting")
    mark.add_argument("--id", type=int, required=True, dest="ad_id")
    mark.add_argument("--status", required=True, choices=ALLOWED_STATUSES)

    sub.add_parser("categories", help="List configured categories and template files")

    # === NEW COMMANDS ===
    sub.add_parser("stats", help="Show ad statistics (total, by status, by category, by platform)")

    post_cmd = sub.add_parser("post", help="Post one ad via browser automation (Playwright)")
    post_cmd.add_argument("--id", type=int, required=True, dest="post_id", help="Ad ID to post")
    post_cmd.add_argument("--platform", choices=["kijiji", "facebook"], default=None,
                          help="Target platform (default: ad's platform field)")
    post_cmd.add_argument("--dry-run", action="store_true",
                          help="Fill the form but do not submit (saves screenshot)")
    post_cmd.add_argument(
        "--choose-category",
        action="store_true",
        help="Pause on the Kijiji category step so the operator can choose in Chrome",
    )

    schedule_cmd = sub.add_parser("schedule", help="Start the automated posting scheduler")
    schedule_cmd.add_argument("--dry-run", action="store_true",
                              help="Fill forms but do not submit")
    schedule_cmd.add_argument("--once", action="store_true", help="Post one draft and exit")
    schedule_cmd.add_argument(
        "--choose-category",
        action="store_true",
        help="Pause on the Kijiji category step so the operator can choose in Chrome",
    )
    return parser


# ------------------------------------------------------------------
# Existing command handlers (unchanged)
# ------------------------------------------------------------------

def cmd_add(args: argparse.Namespace, config: dict[str, Any], db: Database, gen: TextGenerator) -> int:
    platform = args.platform or config["default_platform"]
    location = args.location or config["default_location"]
    ad = gen.generate(args.category, location=location, platform=platform)
    ad_id = _store_generated_ad(db, ad)
    _print_ad(ad_id, ad)
    return 0


def cmd_add_all(
    args: argparse.Namespace, config: dict[str, Any], db: Database, gen: TextGenerator
) -> int:
    platform = args.platform or config["default_platform"]
    location = args.location or config["default_location"]
    created = 0
    for category in config["categories"]:
        ad = gen.generate(category, location=location, platform=platform)
        ad_id = _store_generated_ad(db, ad)
        _print_ad(ad_id, ad)
        print()
        created += 1
    print(f"Created {created} ads.")
    return 0


def cmd_list(args: argparse.Namespace, db: Database) -> int:
    ads = db.list_ads(category=args.category, status=args.status)
    if not ads:
        print("No ads found.")
        return 0
    for ad in ads:
        print(
            f"#{ad['id']:>3}  {ad['status']:<8}  {ad['category']:<12}  "
            f"{ad['location']:<20}  {ad['title']}"
        )
    print(f"\n{len(ads)} ad(s).")
    return 0


def cmd_export(args: argparse.Namespace, db: Database) -> int:
    output = Path(args.output)
    if not output.is_absolute():
        output = Path.cwd() / output
    path = db.export_ads(
        output,
        fmt=args.fmt,
        category=args.category,
        status=args.status,
    )
    print(f"Exported ads to {path}")
    return 0


def cmd_mark(args: argparse.Namespace, db: Database) -> int:
    ad = db.update_status(args.ad_id, args.status)
    print(f"Ad #{ad['id']} status is now {ad['status']}")
    return 0


def cmd_categories(config: dict[str, Any], gen: TextGenerator) -> int:
    templates = set(gen.available_categories())
    print("Configured categories:")
    for category in config["categories"]:
        flag = "template ok" if category in templates else "MISSING TEMPLATE"
        images = gen.load_images(category)
        print(f"  - {category:<12}  {flag:<18}  photos: {len(images)}")
    extra = sorted(templates - set(config["categories"]))
    if extra:
        print("Extra templates:", ", ".join(extra))
    return 0


# ------------------------------------------------------------------
# New command handlers
# ------------------------------------------------------------------

def cmd_stats(args: argparse.Namespace, db: Database) -> int:
    """Show statistics about stored ads."""
    all_ads = db.list_ads()
    total = len(all_ads)

    statuses: dict[str, int] = {}
    categories_count: dict[str, int] = {}
    platforms: dict[str, int] = {}

    for ad in all_ads:
        s = ad.get("status", "unknown")
        statuses[s] = statuses.get(s, 0) + 1
        c = ad.get("category", "unknown")
        categories_count[c] = categories_count.get(c, 0) + 1
        p = ad.get("platform", "unknown")
        platforms[p] = platforms.get(p, 0) + 1

    print(f"📊  Kestar Ad Statistics")
    print(f"    Total ads:  {total}")
    print()
    print("  By status:")
    for s, count in sorted(statuses.items()):
        print(f"    {s:<10}  {count}")
    print()
    print("  By category:")
    for c, count in sorted(categories_count.items(), key=lambda x: -x[1]):
        print(f"    {c:<12}  {count}")
    print()
    print("  By platform:")
    for p, count in sorted(platforms.items(), key=lambda x: -x[1]):
        print(f"    {p:<12}  {count}")
    return 0


def cmd_post(args: argparse.Namespace, db: Database, config: dict[str, Any]) -> int:
    """Post one ad via browser automation."""
    ad = db.get_ad(args.post_id)
    if not ad:
        print(f"❌ Ad #{args.post_id} not found.")
        return 1

    platform = args.platform or ad.get("platform", "kijiji")
    if platform == "manual":
        print("ℹ️  Ad platform is 'manual'. Use --platform kijiji or facebook to override.")
        platform = "kijiji"

    print(f"🚀  Posting ad #{ad['id']} to {platform}...")
    if args.dry_run:
        print("    (dry-run mode — form will be filled but NOT submitted)")
    choose_category = bool(getattr(args, "choose_category", False))
    if choose_category and platform == "kijiji":
        print("    (choose-category — posting will pause at the Kijiji category step)")
    elif choose_category:
        print("    (--choose-category applies to Kijiji only; continuing without a pause)")

    if platform == "kijiji":
        from posters.kijiji import KijijiPoster
        poster = KijijiPoster(
            headless=False,
            dry_run=args.dry_run,
            choose_category=choose_category,
        )
    elif platform == "facebook":
        from posters.facebook import FacebookMarketplacePoster
        poster = FacebookMarketplacePoster(headless=False, dry_run=args.dry_run)
    else:
        print(f"❌ Unknown platform: {platform}")
        return 1

    accounts_path = ROOT / "accounts.yaml"
    if not accounts_path.is_file():
        print("❌ accounts.yaml not found. Create it with your credentials first.")
        return 1
    with accounts_path.open("r", encoding="utf-8") as f:
        accounts_data = yaml.safe_load(f) or {}
    accounts = accounts_data.get("accounts") or {}
    account = accounts.get(platform, {})
    username = account.get("username", "")
    password = account.get("password", "")

    if not username or not password:
        print(f"❌ No credentials for {platform} in accounts.yaml")
        return 1

    import asyncio

    async def run():
        try:
            await poster.start()
            await poster.login(username, password)
            location = str(ad.get("location") or "").strip() or "Vaughan, ON"
            photo_paths = _photo_paths_for_ad(ad, config)
            ad_data = {
                "category": ad.get("category", ""),
                "title": ad.get("title", ""),
                "description": ad.get("description", ""),
                "city": location.replace(", ON", "").strip() or "Vaughan",
                "location": location,
                "address": location,
                "price": ad.get("price"),
                "phone": ad.get("phone") or config.get("business", {}).get("phone") or "647-770-4820",
                "photo_paths": photo_paths,
            }
            result = await poster.create_ad(ad_data)
            return result
        finally:
            await poster.close()

    try:
        result = asyncio.run(run())
    except Exception as exc:
        print(f"❌  Posting failed: {exc}")
        return 1

    if result.get("success"):
        if result.get("dry_run"):
            print(f"✅  Dry-run finished for ad #{ad['id']} on {platform}; ad was not submitted")
            return 0
        db.update_status(ad["id"], "posted", url=result.get("url"))
        print(f"✅  Ad #{ad['id']} posted on {platform}")
        if result.get("url"):
            print(f"    URL: {result['url']}")
    else:
        error = result.get("error", "Unknown error")
        db.update_status(ad["id"], "failed", error=error)
        if result.get("payment_required"):
            print(f"❌  Kijiji requires payment: {error}")
        else:
            print(f"❌  Posting failed: {error}")
        return 1
    return 0


def cmd_schedule(args: argparse.Namespace) -> int:
    """Start the scheduler process."""
    import subprocess
    scheduler_path = ROOT / "scheduler.py"
    if not scheduler_path.is_file():
        print("❌ scheduler.py not found.")
        return 1
    cmd = [sys.executable, str(scheduler_path)]
    if getattr(args, "dry_run", False):
        cmd.append("--dry-run")
    if getattr(args, "once", False):
        cmd.append("--once")
    if getattr(args, "choose_category", False):
        cmd.append("--choose-category")
    print("⏳ Starting scheduler...")
    subprocess.run(cmd)
    return 0


# ------------------------------------------------------------------
# Helpers
# ------------------------------------------------------------------

def _print_ad(ad_id: int, ad: dict[str, Any]) -> None:
    print(f"#{ad_id}  {ad['category']} | {ad['location']} | {ad['platform']}")
    print(f"      Title: {ad['title']}")
    desc = ad["description"]
    if len(desc) > 150:
        desc = desc[:147] + "..."
    print(f"      Desc:  {desc}")


def _store_generated_ad(db: Database, ad: dict[str, Any]) -> int:
    """Insert a generated ad dict into the database and return its id."""
    payload = dict(ad)
    payload["photo_paths"] = ad.get("photo_paths") or ad.get("images") or []
    return db.add_ad(payload)


def _photo_paths_for_ad(ad: dict[str, Any], config: dict[str, Any]) -> list[str]:
    """Return existing photo files for an ad, falling back to the category folder."""
    candidates = list(ad.get("photo_paths") or [])
    existing = _existing_files(candidates)
    if existing:
        return existing
    category = str(ad.get("category") or "").strip().lower()
    images_root = Path(config.get("images_path") or (ROOT / "images"))
    folders = [images_root / category] if category else []
    folders.append(images_root / "general")
    found: list[str] = []
    seen: set[str] = set()
    for folder in folders:
        if not folder.is_dir():
            continue
        for path in sorted(folder.iterdir()):
            if not path.is_file():
                continue
            if path.suffix.lower() not in {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"}:
                continue
            resolved = str(path.resolve())
            if resolved in seen:
                continue
            seen.add(resolved)
            found.append(resolved)
        if found:
            break
    return found


def _existing_files(paths: list[Any]) -> list[str]:
    found: list[str] = []
    for raw in paths:
        path = Path(str(raw))
        if not path.is_absolute():
            path = ROOT / path
        if path.is_file():
            found.append(str(path.resolve()))
    return found


# ------------------------------------------------------------------
# Entry point
# ------------------------------------------------------------------

def main() -> int:
    parser = build_parser()
    args = parser.parse_args()

    if args.command == "schedule":
        return cmd_schedule(args)

    try:
        config = load_config(Path(args.config))
    except ConfigError as exc:
        print(f"Config error: {exc}")
        return 1

    db = Database(config["database_path"])

    if args.command == "stats":
        return cmd_stats(args, db)

    if args.command == "post":
        return cmd_post(args, db, config)

    try:
        gen = TextGenerator(
            templates_dir=config["templates_path"],
            images_dir=config["images_path"],
            business=config["business"],
        )
    except TextGeneratorError as exc:
        print(f"Generator error: {exc}")
        return 1

    if args.command == "add":
        return cmd_add(args, config, db, gen)
    if args.command == "add-all":
        return cmd_add_all(args, config, db, gen)
    if args.command == "list":
        return cmd_list(args, db)
    if args.command == "export":
        return cmd_export(args, db)
    if args.command == "mark":
        return cmd_mark(args, db)
    if args.command == "categories":
        return cmd_categories(config, gen)
    parser.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())
