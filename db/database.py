"""SQLite storage for generated ads and template usage history.

Updated for automated posting support — adds get_draft_post() and
update_status() with URL/error logging.
"""

from __future__ import annotations

import csv
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator


ALLOWED_STATUSES = ("draft", "posted", "failed")
EXPORT_FORMATS = ("csv", "json", "txt")


class DatabaseError(Exception):
    """Raised when a SQLite operation cannot be completed."""


def utc_now() -> str:
    """Return the current UTC timestamp as an ISO-8601 string."""
    return datetime.now(timezone.utc).isoformat()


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
        """Create tables if they do not exist yet, add missing columns."""
        schema = """
        CREATE TABLE IF NOT EXISTS ads (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            platform TEXT NOT NULL,
            category TEXT NOT NULL,
            title TEXT NOT NULL,
            description TEXT NOT NULL,
            location TEXT NOT NULL,
            price TEXT,
            phone TEXT,
            email TEXT,
            website TEXT,
            status TEXT DEFAULT 'pending',
            posted_at TEXT,
            created_at TEXT NOT NULL,
            photo_paths TEXT
        );
        """
        with self.connect() as conn:
            conn.executescript(schema)
            # Add columns that may be missing from older schemas
            for col_sql in [
                "ALTER TABLE ads ADD COLUMN post_url TEXT",
                "ALTER TABLE ads ADD COLUMN error_log TEXT",
                "ALTER TABLE ads ADD COLUMN schedule_at TEXT",
                "ALTER TABLE ads ADD COLUMN phone TEXT",
                "ALTER TABLE ads ADD COLUMN email TEXT",
                "ALTER TABLE ads ADD COLUMN website TEXT",
                "ALTER TABLE ads ADD COLUMN price TEXT",
                "ALTER TABLE ads ADD COLUMN photo_paths TEXT",
            ]:
                try:
                    conn.execute(col_sql)
                except sqlite3.OperationalError:
                    pass  # column already exists

    @staticmethod
    def _dict_from_row(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        if isinstance(d.get("photo_paths"), str):
            try:
                d["photo_paths"] = json.loads(d["photo_paths"])
            except (json.JSONDecodeError, TypeError):
                d["photo_paths"] = []
        return d

    def add_ad(self, ad: dict[str, Any]) -> int:
        """Insert a new ad and return its id."""
        now = utc_now()
        photos = ad.get("photo_paths") or ad.get("images") or []
        with self.connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO ads
                    (platform, category, title, description, location,
                     price, phone, email, website, status,
                     created_at, photo_paths)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'draft', ?, ?)
                """,
                (
                    ad.get("platform", "manual"),
                    ad.get("category", ""),
                    ad.get("title", ""),
                    ad.get("description", ""),
                    ad.get("location", ""),
                    str(ad.get("price", "")) if ad.get("price") else None,
                    ad.get("phone", ""),
                    ad.get("email", ""),
                    ad.get("website", ""),
                    now,
                    json.dumps(photos, ensure_ascii=False),
                ),
            )
            return cursor.lastrowid  # type: ignore[return-value]

    def get_ad(self, ad_id: int) -> dict[str, Any] | None:
        """Return one ad by id, or None if it does not exist."""
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM ads WHERE id = ?", (ad_id,)).fetchone()
        return self._dict_from_row(row) if row else None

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
        return [self._dict_from_row(row) for row in rows]

    def get_draft_post(self) -> dict[str, Any] | None:
        """Fetch the next draft ad eligible for posting (returns None if none)."""
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM ads
                WHERE status = 'draft'
                ORDER BY created_at ASC
                LIMIT 1
                """,
            ).fetchone()
        return self._dict_from_row(row) if row else None

    def update_status(
        self,
        ad_id: int,
        status: str,
        *,
        url: str | None = None,
        error: str | None = None,
    ) -> dict[str, Any]:
        """Mark an ad as posted or failed, optionally storing URL / error."""
        if status not in ALLOWED_STATUSES:
            raise DatabaseError(
                f"Invalid status '{status}'. Use one of: {', '.join(ALLOWED_STATUSES)}"
            )
        posted_at = utc_now() if status == "posted" else None
        with self.connect() as conn:
            cursor = conn.execute(
                """
                UPDATE ads
                SET status     = ?,
                    posted_at  = ?,
                    post_url   = COALESCE(?, post_url),
                    error_log  = ?
                WHERE id = ?
                """,
                (status, posted_at, url, error, ad_id),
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
            "price",
            "phone",
            "status",
            "posted_at",
            "post_url",
            "created_at",
        ]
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
