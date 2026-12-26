import json
import sqlite3
import threading
import time
from pathlib import Path


class _SqliteBackedState:
    def __init__(self, db_path: Path | object):
        self.db_path = db_path
        self._lock = threading.Lock()

    def _resolve_path(self) -> Path:
        return self.db_path() if callable(self.db_path) else self.db_path

    def _connect(self) -> sqlite3.Connection:
        path = self._resolve_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(path, timeout=30.0, isolation_level=None, check_same_thread=False)
        conn.execute("PRAGMA busy_timeout=30000;")
        return conn


class LoginRateLimiter(_SqliteBackedState):
    def __init__(self, db_path: Path | object, max_failures: int = 5, window_sec: int = 300, lockout_sec: int = 900):
        super().__init__(db_path)
        self.max_failures = max_failures
        self.window_sec = window_sec
        self.lockout_sec = lockout_sec
        self._ops = 0

    def is_blocked(self, ip: str) -> int:
        now = time.time()
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute("SELECT blocked_until FROM login_attempts WHERE ip = ?", (ip,)).fetchone()
                if not row:
                    return 0
                until = float(row[0] or 0.0)
                if until > now:
                    return int(until - now)
                conn.execute("UPDATE login_attempts SET blocked_until = 0 WHERE ip = ?", (ip,))
                return 0
            except sqlite3.OperationalError:
                return 0
            finally:
                conn.close()

    def record_failure(self, ip: str) -> None:
        now = time.time()
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE;")
                row = conn.execute("SELECT failures_json FROM login_attempts WHERE ip = ?", (ip,)).fetchone()
                prev = json.loads(row[0]) if row and row[0] else []
                recent = [ts for ts in prev if now - float(ts) < self.window_sec]
                recent.append(now)
                if len(recent) >= self.max_failures:
                    conn.execute(
                        """
                        INSERT INTO login_attempts (ip, failures_json, blocked_until)
                        VALUES (?, '[]', ?)
                        ON CONFLICT(ip) DO UPDATE SET failures_json = '[]', blocked_until = excluded.blocked_until
                        """,
                        (ip, now + self.lockout_sec),
                    )
                else:
                    conn.execute(
                        """
                        INSERT INTO login_attempts (ip, failures_json, blocked_until)
                        VALUES (?, ?, 0)
                        ON CONFLICT(ip) DO UPDATE SET failures_json = excluded.failures_json, blocked_until = 0
                        """,
                        (ip, json.dumps(recent)),
                    )
                self._ops += 1
                if self._ops % 100 == 0:
                    conn.execute("DELETE FROM login_attempts WHERE blocked_until > 0 AND blocked_until < ?", (now - 3600,))
                conn.execute("COMMIT;")
            except Exception:
                try:
                    conn.execute("ROLLBACK;")
                except Exception:
                    pass
            finally:
                conn.close()

    def reset(self, ip: str) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("DELETE FROM login_attempts WHERE ip = ?", (ip,))
            except sqlite3.OperationalError:
                pass
            finally:
                conn.close()


class DynamicWindowLimiter(_SqliteBackedState):
    def __init__(self, db_path: Path | object):
        super().__init__(db_path)
        self._ops = 0

    def check(self, key: str, max_requests: int, window_sec: int) -> tuple[bool, float]:
        if max_requests <= 0 or window_sec <= 0:
            return True, 0.0
        now = time.time()
        cutoff = now - window_sec
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE;")
                conn.execute("DELETE FROM rate_limit_hits WHERE bucket_key = ? AND ts <= ?", (key, cutoff))
                row = conn.execute(
                    "SELECT COUNT(*), MIN(ts) FROM rate_limit_hits WHERE bucket_key = ?",
                    (key,),
                ).fetchone()
                cnt = int(row[0] or 0)
                if cnt >= max_requests:
                    oldest = float(row[1] or now)
                    conn.execute("COMMIT;")
                    return False, max(0.1, window_sec - (now - oldest))
                conn.execute("INSERT INTO rate_limit_hits (bucket_key, ts) VALUES (?, ?)", (key, now))
                self._ops += 1
                if self._ops % 250 == 0:
                    conn.execute("DELETE FROM rate_limit_hits WHERE ts < ?", (now - 86400,))
                conn.execute("COMMIT;")
                return True, 0.0
            except Exception:
                try:
                    conn.execute("ROLLBACK;")
                except Exception:
                    pass
                return True, 0.0
            finally:
                conn.close()


class CooldownLimiter(_SqliteBackedState):
    def __init__(self, db_path: Path | object):
        super().__init__(db_path)
        self._ops = 0

    def check(self, key: str, cooldown_sec: float) -> tuple[bool, float]:
        if cooldown_sec <= 0:
            return True, 0.0
        now = time.time()
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE;")
                row = conn.execute("SELECT last_ts FROM rate_limit_cooldowns WHERE bucket_key = ?", (key,)).fetchone()
                if row is not None:
                    elapsed = now - float(row[0])
                    if elapsed < cooldown_sec:
                        conn.execute("COMMIT;")
                        return False, max(0.1, cooldown_sec - elapsed)
                conn.execute(
                    """
                    INSERT INTO rate_limit_cooldowns (bucket_key, last_ts) VALUES (?, ?)
                    ON CONFLICT(bucket_key) DO UPDATE SET last_ts = excluded.last_ts
                    """,
                    (key, now),
                )
                self._ops += 1
                if self._ops % 250 == 0:
                    conn.execute("DELETE FROM rate_limit_cooldowns WHERE last_ts < ?", (now - 86400,))
                conn.execute("COMMIT;")
                return True, 0.0
            except Exception:
                try:
                    conn.execute("ROLLBACK;")
                except Exception:
                    pass
                return True, 0.0
            finally:
                conn.close()
