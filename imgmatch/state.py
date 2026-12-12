"""SQLite state: one row per barcode, plus a cache of every API response.

Each product is committed as soon as it is decided, and each API response as
soon as it arrives, so a run that is stopped at any point resumes without
redoing work or paying for the same search twice.
"""
from __future__ import annotations

import json
import sqlite3
import time

MISS = object()

_SCHEMA = """
CREATE TABLE IF NOT EXISTS products (
  barcode TEXT PRIMARY KEY, name TEXT NOT NULL, quantity TEXT,
  status TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0,
  result TEXT, updated_at REAL);
CREATE TABLE IF NOT EXISTS api_cache (
  provider TEXT NOT NULL, key TEXT NOT NULL, response TEXT NOT NULL, created_at REAL NOT NULL,
  PRIMARY KEY (provider, key));
CREATE TABLE IF NOT EXISTS counters (name TEXT PRIMARY KEY, value INTEGER NOT NULL);
"""


class State:
    def __init__(self, path: str):
        self.db = sqlite3.connect(path)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(_SCHEMA)
        self.db.commit()

    def add_products(self, products) -> int:
        cur = self.db.executemany(
            "INSERT OR IGNORE INTO products (barcode, name, quantity) VALUES (?,?,?)",
            [(p.barcode, p.name, p.qty.label if p.qty else None) for p in products])
        self.db.commit()
        return cur.rowcount

    def pending(self) -> set[str]:
        return {r[0] for r in self.db.execute("SELECT barcode FROM products WHERE status='pending'")}

    def set_result(self, barcode: str, status: str, result: dict) -> None:
        self.db.execute("UPDATE products SET status=?, result=?, updated_at=? WHERE barcode=?",
                        (status, json.dumps(result, ensure_ascii=False), time.time(), barcode))
        self.db.commit()

    def bump_attempts(self, barcode: str) -> int:
        self.db.execute("UPDATE products SET attempts=attempts+1 WHERE barcode=?", (barcode,))
        self.db.commit()
        return self.db.execute("SELECT attempts FROM products WHERE barcode=?", (barcode,)).fetchone()[0]

    def results(self, status: str | None = None):
        q = "SELECT barcode, status, result FROM products"
        args: tuple = ()
        if status:
            q, args = q + " WHERE status=?", (status,)
        for barcode, st, result in self.db.execute(q + " ORDER BY barcode", args):
            yield barcode, st, json.loads(result) if result else None

    def counts(self) -> dict[str, int]:
        return dict(self.db.execute("SELECT status, COUNT(*) FROM products GROUP BY status"))

    def cache_get(self, provider: str, key: str):
        row = self.db.execute("SELECT response FROM api_cache WHERE provider=? AND key=?",
                              (provider, key)).fetchone()
        return MISS if row is None else json.loads(row[0])

    def cache_put(self, provider: str, key: str, response) -> None:
        self.db.execute("INSERT OR REPLACE INTO api_cache VALUES (?,?,?,?)",
                        (provider, key, json.dumps(response, ensure_ascii=False), time.time()))
        self.db.commit()

    def incr(self, name: str, n: int = 1) -> None:
        self.db.execute("INSERT INTO counters VALUES (?,?) ON CONFLICT(name) DO UPDATE SET value=value+?",
                        (name, n, n))
        self.db.commit()

    def counter(self, name: str) -> int:
        row = self.db.execute("SELECT value FROM counters WHERE name=?", (name,)).fetchone()
        return row[0] if row else 0

    def close(self) -> None:
        self.db.close()
