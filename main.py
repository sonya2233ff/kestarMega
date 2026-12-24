#!/usr/bin/env python3
"""CLI for Kestar Property Services local ad drafts and posting.

This tool stores templates, photos, and generated copy on disk.
Posting to Kijiji or Facebook Marketplace uses Playwright and accounts.yaml.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from db.database import ALLOWED_STATUSES, EXPORT_FORMATS, Database, DatabaseError
from generators.text_generator import TextGenerator, TextGeneratorError
from scheduler import (
    DEFAULT_ACCOUNTS,
    POSTING_PLATFORMS,
    SchedulerError,
    load_accounts,
    load_app_config,
    post_stored_ad,
    resolve_platform,
)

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
        "phone": str(business.get("phone") or "647-770-4820"),
        "schedule": data.get("schedule") or {},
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
            "Generate local service-ad drafts for Kestar Property Services "
            "and post them to Kijiji or Facebook Marketplace."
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
        choices=(*ALLOWED_STATUSES, "pending"),
        help="Filter by status",
    )

    export = sub.add_parser("export", help="Export ads for manual posting")
    export.add_argument("--format", default="csv", choices=EXPORT_FORMATS, dest="fmt")
    export.add_argument("--output", required=True, help="Output file path")
    export.add_argument("--category", default=None, help="Filter by category")
    export.add_argument(
        "--status",
        default=None,
        choices=(*ALLOWED_STATUSES, "pending"),
        help="Filter by status",
    )

    mark = sub.add_parser("mark", help="Update an ad status after manual posting")
    mark.add_argument("--id", type=int, required=True, dest="ad_id")
    mark.add_argument("--status", required=True, choices=(*ALLOWED_STATUSES, "pending"))

    sub.add_parser("categories", help="List configured categories and template files")
    sub.add_parser("stats", help="Print ad totals by status, category, and platform")

    post = sub.add_parser("post", help="Publish one stored ad via Playwright")
    post.add_argument("--id", type=int, required=True, dest="ad_id")
    post.add_argument("--platform", required=True, choices=POSTING_PLATFORMS)
    post.add_argument(
        "--dry-run",
        action="store_true",
        help="Fill the poster form without submitting",
    )
    post.add_argument(
        "--accounts",
        default=str(DEFAULT_ACCOUNTS),
        help="Path to accounts.yaml (default: ./accounts.yaml)",
    )
    post.add_argument(
        "--headed",
        action="store_true",
        help="Show the browser window instead of running headless",
    )

    sched = sub.add_parser("schedule", help="Run scheduler.py")
    sched.add_argument(
        "--once",
        action="store_true",
        help="Post one draft ad and exit",
    )
    sched.add_argument(
        "--dry-run",
        action="store_true",
        help="Fill the poster form without submitting",
    )
    sched.add_argument(
        "--accounts",
        default=str(DEFAULT_ACCOUNTS),
        help="Path to accounts.yaml (default: ./accounts.yaml)",
    )
    return parser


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


def cmd_stats(db: Database) -> int:
    stats = db.get_stats()
    print(f"Total: {stats['total']}")
    print("By status:")
    for status, count in stats["by_status"].items():
        print(f"  {status}: {count}")
    print("By category:")
    if stats["by_category"]:
        for category, count in sorted(stats["by_category"].items()):
            print(f"  {category}: {count}")
    else:
        print("  (none)")
    print("By platform:")
    if stats["by_platform"]:
        for platform, count in sorted(stats["by_platform"].items()):
            print(f"  {platform}: {count}")
    else:
        print("  (none)")
    return 0


def cmd_post(args: argparse.Namespace, config: dict[str, Any], db: Database) -> int:
    ad = db.get_ad(args.ad_id)
    if ad is None:
        raise DatabaseError(f"Ad id {args.ad_id} was not found")
    accounts = load_accounts(Path(args.accounts))
    platform = resolve_platform(ad, config, override=args.platform)
    result = post_stored_ad(
        db=db,
        ad=ad,
        platform=platform,
        config=config,
        accounts=accounts,
        dry_run=args.dry_run,
        headless=not args.headed,
        update_status=not args.dry_run,
    )
    if result.get("success"):
        if args.dry_run:
            print(f"Dry-run succeeded for ad #{ad['id']} on {platform}.")
        else:
            print(f"Posted ad #{ad['id']} on {platform}: {result.get('url') or '(URL unknown)'}")
        return 0
    print(f"Posting failed for ad #{ad['id']}: {result.get('error') or 'unknown error'}", file=sys.stderr)
    return 1


def cmd_schedule(args: argparse.Namespace) -> int:
    command = [
        sys.executable,
        str(ROOT / "scheduler.py"),
        "--config",
        str(args.config),
        "--accounts",
        str(args.accounts),
    ]
    if args.once:
        command.append("--once")
    if args.dry_run:
        command.append("--dry-run")
    completed = subprocess.run(command, check=False)
    return int(completed.returncode)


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


def _store_generated_ad(db: Database, ad: dict[str, Any]) -> int:
    ad_id = db.add_ad(
        platform=ad["platform"],
        category=ad["category"],
        title=ad["title"],
        description=ad["description"],
        location=ad["location"],
        status=ad.get("status") or "draft",
    )
    db.record_template_use(
        category=ad["category"],
        template_used=ad["template_used"],
        variations_count=ad["variations_count"],
    )
    return ad_id


def _print_ad(ad_id: int, ad: dict[str, Any]) -> None:
    print(f"Saved ad #{ad_id} [{ad['status']}]")
    print(f"Category : {ad['category']}")
    print(f"Platform : {ad['platform']}")
    print(f"Location : {ad['location']}")
    print(f"Title    : {ad['title']}")
    print(f"Offer    : {ad['offer']}")
    images = ad.get("images") or []
    if images:
        print("Photos   :")
        for image in images:
            print(f"  - {image}")
    else:
        print("Photos   : none found in the category folder")
    print("Description:")
    print(ad["description"])


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        config = load_config(Path(args.config))
        # Keep scheduler config loading aligned with config.yaml, including schedule.
        scheduler_config = load_app_config(Path(args.config))
        config["phone"] = scheduler_config["phone"]
        config["images_path"] = scheduler_config["images_path"]
        db = Database(config["database_path"])
        gen = TextGenerator(
            templates_dir=config["templates_path"],
            images_dir=config["images_path"],
            business=config["business"],
        )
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
        if args.command == "stats":
            return cmd_stats(db)
        if args.command == "post":
            return cmd_post(args, config, db)
        if args.command == "schedule":
            return cmd_schedule(args)
        parser.error(f"Unknown command: {args.command}")
        return 2
    except (ConfigError, DatabaseError, TextGeneratorError, SchedulerError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Cancelled.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
