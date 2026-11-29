"""联网查询三态缓存（SQLite，stdlib）。

三态语义：hit（命中带载荷）| negative（查过无结果，防重复打 API）|
miss（未查过或已过期→重新联网）。默认 7 天 TTL；库文件损坏自动重建；
单连接 + 锁线程安全。缓存只服务联网查询，与音乐数据完全无关，可随时删。
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path

_SCHEMA = ("CREATE TABLE IF NOT EXISTS online_cache ("
           "key TEXT PRIMARY KEY, state TEXT NOT NULL, payload TEXT, fetched_at REAL NOT NULL)")


class SQLiteCache:
    def __init__(self, path: Path, *, ttl_hours: float = 168.0, clock=time.time) -> None:
        self.path = Path(path)
        self.ttl = max(ttl_hours, 0.001) * 3600.0
        self.clock = clock
        self._lock = threading.Lock()
        self._conn = self._open()

    def _open(self) -> sqlite3.Connection:
        conn = None
        try:
            conn = sqlite3.connect(self.path, check_same_thread=False, timeout=5)
            conn.execute(_SCHEMA)
            conn.commit()
            return conn
        except sqlite3.Error:
            # 库文件损坏：先关连接（否则 Windows 文件锁挡住删除）再删除重建
            # （缓存可牺牲，绝不影响音乐数据）
            if conn is not None:
                try:
                    conn.close()
                except sqlite3.Error:
                    pass
            try:
                self.path.unlink()
            except OSError:
                pass
            conn = sqlite3.connect(self.path, check_same_thread=False, timeout=5)
            conn.execute(_SCHEMA)
            conn.commit()
            return conn

    def get(self, key: str) -> tuple[str, object]:
        with self._lock:
            row = self._conn.execute(
                "SELECT state, payload, fetched_at FROM online_cache WHERE key=?",
                (key,)).fetchone()
        if row is None:
            return ("miss", None)
        state, payload, fetched_at = row
        if self.clock() - fetched_at > self.ttl:
            return ("miss", None)
        if state == "negative":
            return ("negative", None)
        try:
            return ("hit", json.loads(payload) if payload else None)
        except ValueError:
            return ("miss", None)

    def put_hit(self, key: str, payload) -> None:
        self._put(key, "hit", json.dumps(payload, ensure_ascii=False))

    def put_negative(self, key: str) -> None:
        self._put(key, "negative", None)

    def _put(self, key: str, state: str, payload: str | None) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO online_cache(key, state, payload, fetched_at)"
                " VALUES(?,?,?,?)", (key, state, payload, self.clock()))
            self._conn.commit()

    def clear(self) -> int:
        with self._lock:
            cursor = self._conn.execute("DELETE FROM online_cache")
            self._conn.commit()
            return cursor.rowcount
