# -*- coding: utf-8 -*-
from __future__ import annotations

import os
import sqlite3
from pathlib import Path
from typing import Iterable

from .core import ImageMetadata


class LibraryDB:
    def __init__(self, db_path: str | os.PathLike[str]):
        self.db_path = str(db_path)
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.db_path)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self._init_schema()

    def _init_schema(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS images (
                id INTEGER PRIMARY KEY,
                path TEXT NOT NULL UNIQUE,
                filename TEXT NOT NULL,
                source_dir TEXT NOT NULL,
                capture_ts REAL NOT NULL,
                modified_ts REAL NOT NULL,
                imported_ts REAL NOT NULL,
                date_key TEXT NOT NULL,
                year INTEGER NOT NULL,
                month INTEGER NOT NULL,
                day INTEGER NOT NULL,
                width INTEGER,
                height INTEGER,
                last_seen_ts REAL,
                last_dragged_ts REAL
            );
            CREATE INDEX IF NOT EXISTS idx_images_capture ON images(capture_ts DESC);
            CREATE INDEX IF NOT EXISTS idx_images_date ON images(date_key, capture_ts DESC);
            CREATE INDEX IF NOT EXISTS idx_images_ym ON images(year DESC, month DESC);
            CREATE INDEX IF NOT EXISTS idx_images_filename ON images(filename);
            """
        )
        self.conn.commit()

    def close(self) -> None:
        try:
            self.conn.close()
        except Exception:
            pass

    def upsert_many(self, records: Iterable[ImageMetadata]) -> int:
        rows = [
            (
                r.path, r.filename, r.source_dir, r.capture_ts, r.modified_ts,
                r.imported_ts, r.date_key, r.year, r.month, r.day, r.width, r.height,
                r.imported_ts,
            )
            for r in records
        ]
        if not rows:
            return 0
        with self.conn:
            self.conn.executemany(
                """
                INSERT INTO images (
                    path, filename, source_dir, capture_ts, modified_ts, imported_ts,
                    date_key, year, month, day, width, height, last_seen_ts
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(path) DO UPDATE SET
                    filename=excluded.filename,
                    source_dir=excluded.source_dir,
                    capture_ts=excluded.capture_ts,
                    modified_ts=excluded.modified_ts,
                    date_key=excluded.date_key,
                    year=excluded.year,
                    month=excluded.month,
                    day=excluded.day,
                    width=excluded.width,
                    height=excluded.height,
                    last_seen_ts=excluded.last_seen_ts
                """,
                rows,
            )
        return len(rows)

    @staticmethod
    def _search_clause(search: str) -> tuple[str, list[str]]:
        search = search.strip()
        if not search:
            return "", []
        like = f"%{search}%"
        return " WHERE (filename LIKE ? OR path LIKE ? OR source_dir LIKE ?)", [like, like, like]

    def total_count(self, search: str = "") -> int:
        where, params = self._search_clause(search)
        row = self.conn.execute(f"SELECT COUNT(*) AS n FROM images{where}", params).fetchone()
        return int(row["n"] if row else 0)

    def date_groups(self, search: str = "") -> list[sqlite3.Row]:
        where, params = self._search_clause(search)
        sql = f"""
            SELECT date_key, year, month, day, COUNT(*) AS count,
                   MAX(capture_ts) AS max_ts
            FROM images
            {where}
            GROUP BY date_key, year, month, day
            ORDER BY max_ts DESC
        """
        return list(self.conn.execute(sql, params))

    def images_for_date(self, date_key: str, search: str = "") -> list[sqlite3.Row]:
        search = search.strip()
        params: list[object] = [date_key]
        extra = ""
        if search:
            like = f"%{search}%"
            extra = " AND (filename LIKE ? OR path LIKE ? OR source_dir LIKE ?)"
            params += [like, like, like]
        sql = f"""
            SELECT * FROM images
            WHERE date_key = ? {extra}
            ORDER BY capture_ts DESC, filename COLLATE NOCASE ASC
        """
        return list(self.conn.execute(sql, params))

    def years(self, search: str = "") -> list[sqlite3.Row]:
        where, params = self._search_clause(search)
        sql = f"""
            SELECT year, COUNT(*) AS count, MAX(capture_ts) AS max_ts,
                   (SELECT path FROM images i2
                    WHERE i2.year = images.year
                    ORDER BY i2.capture_ts DESC LIMIT 1) AS rep_path
            FROM images
            {where}
            GROUP BY year
            ORDER BY year DESC
        """
        return list(self.conn.execute(sql, params))

    def months(self, year: int | None = None, search: str = "") -> list[sqlite3.Row]:
        conditions: list[str] = []
        params: list[object] = []
        if year is not None:
            conditions.append("year = ?")
            params.append(year)
        if search.strip():
            like = f"%{search.strip()}%"
            conditions.append("(filename LIKE ? OR path LIKE ? OR source_dir LIKE ?)")
            params += [like, like, like]
        where = (" WHERE " + " AND ".join(conditions)) if conditions else ""
        sql = f"""
            SELECT year, month, COUNT(*) AS count, MAX(capture_ts) AS max_ts,
                   (SELECT path FROM images i2
                    WHERE i2.year = images.year AND i2.month = images.month
                    ORDER BY i2.capture_ts DESC LIMIT 1) AS rep_path
            FROM images
            {where}
            GROUP BY year, month
            ORDER BY year DESC, month DESC
        """
        return list(self.conn.execute(sql, params))

    def days(self, year: int | None = None, month: int | None = None, search: str = "") -> list[sqlite3.Row]:
        conditions: list[str] = []
        params: list[object] = []
        if year is not None:
            conditions.append("year = ?")
            params.append(year)
        if month is not None:
            conditions.append("month = ?")
            params.append(month)
        if search.strip():
            like = f"%{search.strip()}%"
            conditions.append("(filename LIKE ? OR path LIKE ? OR source_dir LIKE ?)")
            params += [like, like, like]
        where = (" WHERE " + " AND ".join(conditions)) if conditions else ""
        sql = f"""
            SELECT date_key, year, month, day, COUNT(*) AS count, MAX(capture_ts) AS max_ts,
                   (SELECT path FROM images i2
                    WHERE i2.date_key = images.date_key
                    ORDER BY i2.capture_ts DESC LIMIT 1) AS rep_path
            FROM images
            {where}
            GROUP BY date_key, year, month, day
            ORDER BY max_ts DESC
        """
        return list(self.conn.execute(sql, params))

    def mark_dragged(self, path: str, timestamp: float) -> None:
        with self.conn:
            self.conn.execute("UPDATE images SET last_dragged_ts=? WHERE path=?", (timestamp, path))

    def remove_paths(self, paths: Iterable[str]) -> int:
        values = [(p,) for p in paths]
        if not values:
            return 0
        with self.conn:
            self.conn.executemany("DELETE FROM images WHERE path=?", values)
        return len(values)


    def remove_under_directory(self, directory: str | os.PathLike[str]) -> int:
        """Remove library records located under *directory* without deleting files."""
        try:
            root = os.path.normcase(os.path.abspath(os.fspath(directory)))
        except Exception:
            return 0
        victims: list[str] = []
        for row in self.conn.execute("SELECT path FROM images"):
            path = row["path"]
            try:
                normalized = os.path.normcase(os.path.abspath(path))
                if os.path.commonpath([root, normalized]) == root:
                    victims.append(path)
            except (OSError, ValueError):
                continue
        return self.remove_paths(victims)

    def cleanup_missing(self) -> int:
        paths = [row["path"] for row in self.conn.execute("SELECT path FROM images")]
        missing = [p for p in paths if not os.path.isfile(p)]
        return self.remove_paths(missing)
