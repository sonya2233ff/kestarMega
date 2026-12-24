"""SQLite storage for generated ads and template usage history."""

from __future__ import annotations

import csv
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator


ALLOWED_STATUSES = ("pending", "posted", "failed")
EXPORT_FORMATS = ("csv", "json", "txt")


class DatabaseError(Exception):
    """Raised when a SQLite operation cannot be completed."""


def utc_now() -> str:
    """Return an ISO-8601 UTC timestamp."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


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
        """Create tables if they do not exist yet."""
        schema = """
        CREATE TABLE IF NOT EXISTS ads (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            platform TEXT NOT NULL,
            category TEXT NOT NULL,
            title TEXT NOT NULL,
            description TEXT NOT NULL,
            location TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'posted', 'failed')),
            posted_at TEXT,
            created_at TEXT NOT NULL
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

    def add_ad(
        self,
        *,
        platform: str,
        category: str,
        title: str,
        description: str,
        location: str,
        status: str = "pending",
        posted_at: str | None = None,
    ) -> int:
        """Insert one generated ad and return its id."""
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
                    status, posted_at, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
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

    def update_status(self, ad_id: int, status: str) -> dict[str, Any]:
        """Mark an ad pending, posted, or failed."""
        if status not in ALLOWED_STATUSES:
            raise DatabaseError(
                f"Invalid status '{status}'. Use one of: {', '.join(ALLOWED_STATUSES)}"
            )
        posted_at = utc_now() if status == "posted" else None
        with self.connect() as conn:
            cursor = conn.execute(
                """
                UPDATE ads
                SET status = ?, posted_at = CASE
                    WHEN ? = 'posted' THEN ?
                    ELSE posted_at
                END
                WHERE id = ?
                """,
                (status, status, posted_at, ad_id),
            )
            if cursor.rowcount == 0:
                raise DatabaseError(f"Ad id {ad_id} was not found")
        ad = self.get_ad(ad_id)
        if ad is None:
            raise DatabaseError(f"Ad id {ad_id} was not found after update")
        return ad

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
        fieldnames = [
            "id",
            "platform",
            "category",
            "title",
            "description",
            "location",
            "status",
            "posted_at",
            "created_at",
        ]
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
            blocks.append(
                "\n".join(
                    [
                        f"#{ad['id']} [{ad['status']}] {ad['category']} | {ad['platform']}",
                        f"Location: {ad['location']}",
                        f"Title: {ad['title']}",
                        "",
                        ad["description"].rstrip(),
                        "-" * 48,
                    ]
                )
            )
        path.write_text("\n".join(blocks) + ("\n" if blocks else ""), encoding="utf-8")
