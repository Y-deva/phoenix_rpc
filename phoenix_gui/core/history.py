"""Daily balance snapshots used by the dashboard history chart.

Only totals are stored: the wallet never writes addresses, txids or payment
identifiers here.  Each connection is short lived, the database uses WAL and
the file is written next to the GUI settings (an encrypted profile directory
on the user's machine).  A damaged database is reported by
:meth:`BalanceHistoryStore.integrity_ok` instead of breaking the dashboard.
"""

from __future__ import annotations

import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path


SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS snapshots (
    day TEXT PRIMARY KEY,
    total TEXT NOT NULL,
    available TEXT NOT NULL,
    pending TEXT NOT NULL,
    immature TEXT NOT NULL,
    updated_at INTEGER NOT NULL
);
"""


def _decimal(value: Decimal | float | str | int) -> Decimal:
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return Decimal("0")


class BalanceHistoryStore:
    """SQLite store with one snapshot per local calendar day."""

    def __init__(self, db_path: Path | str) -> None:
        """Open or create the history database at *db_path*."""
        self.path = Path(db_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._connection = self._connect()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=5.0, check_same_thread=False)
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA synchronous=NORMAL")
        connection.execute("PRAGMA busy_timeout=5000")
        return connection

    @contextmanager
    def _session(self):
        """Yield the persistent connection guarded by a re-entrant lock."""
        with self._lock:
            try:
                yield self._connection
                self._connection.commit()
            except Exception:
                self._connection.rollback()
                raise

    def close(self) -> None:
        """Close the persistent connection."""
        with self._lock:
            try:
                self._connection.close()
            except sqlite3.Error:
                pass

    def _init_schema(self) -> None:
        with self._session() as connection:
            connection.executescript(SCHEMA)
            connection.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES('version', '1')"
            )

    def record(
        self,
        day: date,
        total: Decimal | float | str,
        available: Decimal | float | str = Decimal("0"),
        pending: Decimal | float | str = Decimal("0"),
        immature: Decimal | float | str = Decimal("0"),
    ) -> None:
        """Upsert the last known values for one day."""
        with self._session() as connection:
            connection.execute(
                "INSERT INTO snapshots(day, total, available, pending, immature, updated_at)"
                " VALUES(?, ?, ?, ?, ?, ?)"
                " ON CONFLICT(day) DO UPDATE SET"
                " total=excluded.total, available=excluded.available,"
                " pending=excluded.pending, immature=excluded.immature,"
                " updated_at=excluded.updated_at",
                (
                    day.isoformat(),
                    format(_decimal(total), "f"),
                    format(_decimal(available), "f"),
                    format(_decimal(pending), "f"),
                    format(_decimal(immature), "f"),
                    int(time.time()),
                ),
            )

    def last_day(self) -> date | None:
        """Return the most recent stored day."""
        with self._session() as connection:
            row = connection.execute("SELECT MAX(day) FROM snapshots").fetchone()
        if not row or not row[0]:
            return None
        try:
            return date.fromisoformat(str(row[0]))
        except ValueError:
            return None

    def series(self, days: int = 30, today: date | None = None) -> list[tuple[date, float]]:
        """Return a continuous day series, carrying the last value forward.

        Missing days keep the previous stored total, so the chart does not
        collapse to zero when the wallet was offline for a few days.  Days
        before the first snapshot are omitted.
        """
        days = max(2, int(days))
        end = today or date.today()
        start = end - timedelta(days=days - 1)
        with self._session() as connection:
            rows = connection.execute(
                "SELECT day, total FROM snapshots WHERE day <= ? ORDER BY day",
                (end.isoformat(),),
            ).fetchall()
        stored: dict[date, float] = {}
        for day_text, total_text in rows:
            try:
                day = date.fromisoformat(str(day_text))
            except ValueError:
                continue
            try:
                stored[day] = float(Decimal(str(total_text)))
            except (InvalidOperation, ValueError):
                continue
        if not stored:
            return []
        end = min(end, max(stored))
        start = end - timedelta(days=days - 1)
        previous: float | None = None
        for day in sorted(stored):
            if day < start:
                previous = stored[day]
            else:
                break
        result: list[tuple[date, float]] = []
        current = start
        while current <= end:
            if current in stored:
                previous = stored[current]
            if previous is not None:
                result.append((current, previous))
            current += timedelta(days=1)
        return result

    def values(self, days: int = 30, today: date | None = None) -> list[float]:
        """Return only the totals for a continuous series."""
        return [value for _day, value in self.series(days, today)]

    def labels(self, days: int = 30, today: date | None = None) -> list[str]:
        """Return short Russian style day labels."""
        return [
            day.strftime("%d.%m") for day, _value in self.series(days, today)
        ]

    def integrity_ok(self) -> bool:
        """Run SQLite's quick check and report a readable database."""
        try:
            with self._session() as connection:
                row = connection.execute("PRAGMA quick_check").fetchone()
            return bool(row and str(row[0]).lower() == "ok")
        except sqlite3.DatabaseError:
            return False

    def clear(self) -> None:
        """Delete every snapshot, keeping the schema."""
        with self._session() as connection:
            connection.execute("DELETE FROM snapshots")
