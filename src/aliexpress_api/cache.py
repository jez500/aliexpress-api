"""A small SQLite cache with a time-to-live for each entry."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from pathlib import Path
from typing import Any


class Cache:
    def __init__(self, path: str):
        self.path = path
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS cache "
            "(key TEXT PRIMARY KEY, value TEXT NOT NULL, expires REAL NOT NULL)"
        )
        self._db.commit()
        self._lock = asyncio.Lock()

    async def get(self, key: str) -> Any | None:
        async with self._lock:
            row = self._db.execute("SELECT value, expires FROM cache WHERE key = ?", (key,)).fetchone()
        if row is None or row[1] < time.time():
            return None
        return json.loads(row[0])

    async def set(self, key: str, value: Any, ttl: int) -> None:
        if ttl <= 0:
            return
        async with self._lock:
            self._db.execute(
                "INSERT OR REPLACE INTO cache (key, value, expires) VALUES (?, ?, ?)",
                (key, json.dumps(value, default=str), time.time() + ttl),
            )
            self._db.commit()

    async def purge_expired(self) -> int:
        async with self._lock:
            cursor = self._db.execute("DELETE FROM cache WHERE expires < ?", (time.time(),))
            self._db.commit()
        return cursor.rowcount

    def close(self) -> None:
        self._db.close()
