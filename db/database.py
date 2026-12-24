"""SQLite storage for generated ads and template usage history."""

from __future__ import annotations

import csv
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator


ALLOWED_STATUSES = ("draft", "posted", "failed")
# Older databases and CLI flags used "pending" for unpublished ads.
STATUS_ALIASES = {"pending": "draft"}
EXPORT_FORMATS = ("csv", "json", "txt")
ADS_COLUMNS = (
    "id",
    "platform",
    "category",
    "title",
    "description",
    "location",
    "status",
    "posted_at",
    "created_at",
    "post_url",
    "error_log",
    "schedule_at",
)


class DatabaseError(Exception):
    """Raised when a SQLite operation cannot be completed."""


def utc_now() -> str:
    """Return an ISO-8601 UTC timestamp."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def normalize_status(status: str) -> str:
    """Map legacy status names onto the current allowed set."""
    value = (status or "").strip().lower()
    return STATUS_ALIASES.get(value, value)


class Database:
    """Thin SQLite wrapper for ads and templates_history."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        try:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise DatabaseError(f"Cannot create database folder: {exc}") from exc
        self.initialize()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        """Open a connection with row dicts and foreign keys enabled."""
        conn: sqlite3.Connection | None = None
        try:
            conn = sqlite3.connect(self.db_path)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            yield conn
            conn.commit()
        except sqlite3.Error as exc:
            if conn is not None:
                conn.rollback()
            raise DatabaseError(f"SQLite error: {exc}") from exc
        finally:
            if conn is not None:
                conn.close()

    def initialize(self) -> None:
        """Create tables if they do not exist yet and migrate older schemas."""
        schema = """
        CREATE TABLE IF NOT EXISTS ads (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            platform TEXT NOT NULL,
            category TEXT NOT NULL,
            title TEXT NOT NULL,
            description TEXT NOT NULL,
            location TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'draft'
                CHECK (status IN ('draft', 'posted', 'failed')),
            posted_at TEXT,
            created_at TEXT NOT NULL,
            post_url TEXT,
            error_log TEXT,
            schedule_at TEXT
        );

        CREATE TABLE IF NOT EXISTS templates_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            category TEXT NOT NULL,
            template_used TEXT NOT NULL,
            variations_count INTEGER NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_ads_category ON ads(category);
        CREATE INDEX IF NOT EXISTS idx_ads_status ON ads(status);
        """
        with self.connect() as conn:
            conn.executescript(schema)
            self._ensure_ads_columns(conn)
            self._migrate_ads_status_constraint(conn)
            conn.execute("UPDATE ads SET status = 'draft' WHERE status = 'pending'")

    def _ensure_ads_columns(self, conn: sqlite3.Connection) -> None:
        """Add posting columns to an existing ads table."""
        existing = {
            str(row[1]) for row in conn.execute("PRAGMA table_info(ads)").fetchall()
        }
        additions = (
            ("post_url", "TEXT"),
            ("error_log", "TEXT"),
            ("schedule_at", "TEXT"),
        )
        for name, col_type in additions:
            if name not in existing:
                conn.execute(f"ALTER TABLE ads ADD COLUMN {name} {col_type}")

    def _migrate_ads_status_constraint(self, conn: sqlite3.Connection) -> None:
        """Rebuild ads when the CHECK constraint still requires pending."""
        row = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'ads'"
        ).fetchone()
        table_sql = str(row[0] or "") if row else ""
        if "draft" in table_sql and "pending" not in table_sql:
            return

        existing = {
            str(col[1]) for col in conn.execute("PRAGMA table_info(ads)").fetchall()
        }
        conn.execute("ALTER TABLE ads RENAME TO ads_legacy")
        conn.execute(
            """
            CREATE TABLE ads (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                platform TEXT NOT NULL,
                category TEXT NOT NULL,
                title TEXT NOT NULL,
                description TEXT NOT NULL,
                location TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'draft'
                    CHECK (status IN ('draft', 'posted', 'failed')),
                posted_at TEXT,
                created_at TEXT NOT NULL,
                post_url TEXT,
                error_log TEXT,
                schedule_at TEXT
            )
            """
        )
        post_url_expr = "post_url" if "post_url" in existing else "NULL"
        error_log_expr = "error_log" if "error_log" in existing else "NULL"
        schedule_at_expr = "schedule_at" if "schedule_at" in existing else "NULL"
        conn.execute(
            f"""
            INSERT INTO ads (
                id, platform, category, title, description, location,
                status, posted_at, created_at, post_url, error_log, schedule_at
            )
            SELECT
                id, platform, category, title, description, location,
                CASE WHEN status = 'pending' THEN 'draft' ELSE status END,
                posted_at, created_at,
                {post_url_expr}, {error_log_expr}, {schedule_at_expr}
            FROM ads_legacy
            """
        )
        conn.execute("DROP TABLE ads_legacy")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_ads_category ON ads(category)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_ads_status ON ads(status)")

    def add_ad(
        self,
        *,
        platform: str,
        category: str,
        title: str,
        description: str,
        location: str,
        status: str = "draft",
        posted_at: str | None = None,
        post_url: str | None = None,
        error_log: str | None = None,
        schedule_at: str | None = None,
    ) -> int:
        """Insert one generated ad and return its id."""
        status = normalize_status(status)
        if status not in ALLOWED_STATUSES:
            raise DatabaseError(
                f"Invalid status '{status}'. Use one of: {', '.join(ALLOWED_STATUSES)}"
            )
        created_at = utc_now()
        with self.connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO ads (
                    platform, category, title, description, location,
                    status, posted_at, created_at, post_url, error_log, schedule_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    platform,
                    category,
                    title,
                    description,
                    location,
                    status,
                    posted_at,
                    created_at,
                    post_url,
                    error_log,
                    schedule_at,
                ),
            )
            ad_id = int(cursor.lastrowid)
        return ad_id

    def record_template_use(
        self, category: str, template_used: str, variations_count: int
    ) -> int:
        """Log which template combination was used for a generated ad."""
        with self.connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO templates_history (
                    category, template_used, variations_count
                ) VALUES (?, ?, ?)
                """,
                (category, template_used, int(variations_count)),
            )
            return int(cursor.lastrowid)

    def list_ads(
        self,
        *,
        category: str | None = None,
        status: str | None = None,
    ) -> list[dict[str, Any]]:
        """Return ads newest-first, optionally filtered."""
        query = "SELECT * FROM ads"
        clauses: list[str] = []
        params: list[Any] = []
        if category:
            clauses.append("category = ?")
            params.append(category)
        if status:
            status = normalize_status(status)
            if status not in ALLOWED_STATUSES:
                raise DatabaseError(
                    f"Invalid status '{status}'. Use one of: {', '.join(ALLOWED_STATUSES)}"
                )
            clauses.append("status = ?")
            params.append(status)
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY id DESC"
        with self.connect() as conn:
            rows = conn.execute(query, params).fetchall()
        return [dict(row) for row in rows]

    def get_ad(self, ad_id: int) -> dict[str, Any] | None:
        """Return one ad by id, or None if it does not exist."""
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM ads WHERE id = ?", (ad_id,)).fetchone()
        return dict(row) if row else None

    def get_draft_post(self) -> dict[str, Any] | None:
        """Return the oldest draft ad, or None when the queue is empty."""
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM ads
                WHERE status = 'draft'
                ORDER BY created_at
                LIMIT 1
                """
            ).fetchone()
        return dict(row) if row else None

    def update_status(
        self,
        ad_id: int,
        status: str,
        url: str | None = None,
        error: str | None = None,
    ) -> dict[str, Any]:
        """Mark an ad draft, posted, or failed and store URL or error text."""
        status = normalize_status(status)
        if status not in ALLOWED_STATUSES:
            raise DatabaseError(
                f"Invalid status '{status}'. Use one of: {', '.join(ALLOWED_STATUSES)}"
            )
        posted_at = utc_now() if status == "posted" else None
        with self.connect() as conn:
            cursor = conn.execute(
                """
                UPDATE ads
                SET status = ?,
                    posted_at = CASE
                        WHEN ? = 'posted' THEN ?
                        ELSE posted_at
                    END,
                    post_url = CASE
                        WHEN ? IS NOT NULL THEN ?
                        ELSE post_url
                    END,
                    error_log = CASE
                        WHEN ? IS NOT NULL THEN ?
                        ELSE error_log
                    END
                WHERE id = ?
                """,
                (status, status, posted_at, url, url, error, error, ad_id),
            )
            if cursor.rowcount == 0:
                raise DatabaseError(f"Ad id {ad_id} was not found")
        ad = self.get_ad(ad_id)
        if ad is None:
            raise DatabaseError(f"Ad id {ad_id} was not found after update")
        return ad

    def get_stats(self) -> dict[str, Any]:
        """Return totals grouped by status, category, and platform."""
        ads = self.list_ads()
        by_status: dict[str, int] = {status: 0 for status in ALLOWED_STATUSES}
        by_category: dict[str, int] = {}
        by_platform: dict[str, int] = {}
        for ad in ads:
            status = str(ad.get("status") or "")
            by_status[status] = by_status.get(status, 0) + 1
            category = str(ad.get("category") or "")
            by_category[category] = by_category.get(category, 0) + 1
            platform = str(ad.get("platform") or "")
            by_platform[platform] = by_platform.get(platform, 0) + 1
        return {
            "total": len(ads),
            "by_status": by_status,
            "by_category": by_category,
            "by_platform": by_platform,
        }

    def export_ads(
        self,
        output_path: str | Path,
        fmt: str = "csv",
        *,
        category: str | None = None,
        status: str | None = None,
    ) -> Path:
        """Write ads to csv, json, or txt for manual posting."""
        fmt = fmt.lower().strip()
        if fmt not in EXPORT_FORMATS:
            raise DatabaseError(
                f"Unsupported export format '{fmt}'. Use one of: {', '.join(EXPORT_FORMATS)}"
            )
        ads = self.list_ads(category=category, status=status)
        path = Path(output_path)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            if fmt == "csv":
                self._export_csv(path, ads)
            elif fmt == "json":
                self._export_json(path, ads)
            else:
                self._export_txt(path, ads)
        except OSError as exc:
            raise DatabaseError(f"Cannot write export file '{path}': {exc}") from exc
        return path

    @staticmethod
    def _export_csv(path: Path, ads: list[dict[str, Any]]) -> None:
        fieldnames = list(ADS_COLUMNS)
        # utf-8-sig keeps Excel happy with punctuation in ad copy.
        with path.open("w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=fieldnames)
            writer.writeheader()
            for ad in ads:
                writer.writerow({key: ad.get(key, "") for key in fieldnames})

    @staticmethod
    def _export_json(path: Path, ads: list[dict[str, Any]]) -> None:
        with path.open("w", encoding="utf-8") as handle:
            json.dump(ads, handle, ensure_ascii=False, indent=2)
            handle.write("\n")

    @staticmethod
    def _export_txt(path: Path, ads: list[dict[str, Any]]) -> None:
        blocks: list[str] = []
        for ad in ads:
            extra = ""
            if ad.get("post_url"):
                extra = f"\nURL: {ad['post_url']}"
            blocks.append(
                "\n".join(
                    [
                        f"#{ad['id']} [{ad['status']}] {ad['category']} | {ad['platform']}",
                        f"Location: {ad['location']}",
                        f"Title: {ad['title']}",
                        "",
                        ad["description"].rstrip(),
                        extra.lstrip("\n") if extra else "",
                        "-" * 48,
                    ]
                ).replace("\n\n\n", "\n\n")
            )
        path.write_text("\n".join(blocks) + ("\n" if blocks else ""), encoding="utf-8")
