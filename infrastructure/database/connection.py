"""One connection per Store. No network work belongs inside a transaction."""

import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path


class Database:
    def __init__(self, dsn: str):
        self._dsn = str(dsn)
        self._postgres = self._dsn.startswith(
            ("postgresql://", "postgres://", "service=")
        )
        self._lock = threading.Lock()
        self._closed = False
        self._worker = False
        self._conn = self._connect()

    @staticmethod
    def _lock_session(db):
        locked = db.execute(
            "SELECT pg_try_advisory_lock(hashtext(current_schema()), 701424) AS acquired"
        ).fetchone()
        if not locked["acquired"]:
            raise RuntimeError("another worker is active")

    def acquire_worker_lock(self):
        """One session owns both the worker lock and all subsequent writes."""
        with self._lock:
            if self._closed:
                raise RuntimeError("store is closed")
            if self._postgres and not self._worker:
                self._lock_session(self._conn)
                self._worker = True

    def _connect(self):
        if self._postgres:
            import psycopg
            from psycopg.rows import dict_row

            db = psycopg.connect(
                self._dsn, row_factory=dict_row, autocommit=True, connect_timeout=5
            )
            try:
                db.execute("SET statement_timeout = '10s'")
                # The old PostgreSQL session lost its advisory lock. Resume only
                # if no new worker acquired it while we were disconnected.
                if self._worker:
                    self._lock_session(db)
            except Exception:
                db.close()
                raise
            return db

        if not self._dsn:
            raise ValueError("database path is required")
        if self._dsn != ":memory:":
            Path(self._dsn).parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(
            self._dsn, check_same_thread=False, isolation_level=None, timeout=5
        )
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("PRAGMA journal_mode = WAL")
        return db

    @contextmanager
    def transaction(self, *, write=False):
        with self._lock:
            if self._closed:
                raise RuntimeError("store is closed")
            if self._postgres:
                # A dropped connection never triggers an automatic transaction replay.
                if self._conn.closed:
                    self._conn = self._connect()
                with self._conn.transaction():
                    if write:
                        # Serialize short read/modify/write operations across processes,
                        # including the very first schema initialization.
                        self._conn.execute(
                            "SELECT pg_advisory_xact_lock(hashtext(current_schema()), 701423)"
                        )
                    else:
                        # A poll must not mix an old stage with newer responses.
                        self._conn.execute(
                            "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"
                        )
                    yield self._execute
            else:
                with self._conn:
                    self._conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                    yield self._execute

    def _execute(self, sql, params=()):
        # SQL is static. '?' is used only as a parameter marker.
        return self._conn.execute(
            sql.replace("?", "%s") if self._postgres else sql, params
        )

    def close(self):
        with self._lock:
            self._closed = True
            self._conn.close()
