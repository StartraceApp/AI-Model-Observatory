"""SQLite transactions, numbered migrations and local pairing."""

import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from platformdirs import user_data_dir

BRANCHES_SINCE = "monitor_user_branches_since"
DEFAULTS = {
    "retention_days": 90,
    "recovery_enabled": True,
    "save_raw": False,
    "capture_enabled": True,
    "codex_enabled": True,
    "monitor_enabled": False,
    "monitor_new_branches": False,
    "reminders_enabled": True,
    "desktop_reminders": True,
    "reply_reminders": True,
    "rollouts_enabled": True,
    "receipts_enabled": True,
    "features_enabled": True,
    "inference_enabled": True,
    "probe_context_enabled": True,
    "drift_enabled": True,
    "active_enabled": False,
    "store_vectors": False,
}


def now():
    return datetime.now(UTC).isoformat()


def dump(obj):
    return json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def home():
    return Path(
        os.environ.get("AMO_HOME") or user_data_dir("AMO", appauthor=False)
    ).resolve()


def local_key(salt, *parts):
    return hmac.new(salt, dump(parts).encode(), hashlib.sha256).hexdigest()[:32]


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


class Store:
    def __init__(self, path=None):
        self.root = Path(path or home())
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = self.root / "amo.sqlite3"
        with self.db() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("BEGIN IMMEDIATE")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            scripts = sorted((Path(__file__).parent / "migrations").glob("*.sql"))
            if version > len(scripts):
                raise RuntimeError("数据库来自更新版本，请升级 AMO")
            for script in scripts:
                number = int(script.name.split("_")[0])
                if number <= version:
                    continue
                statement = ""
                for line in script.read_text(encoding="utf-8").splitlines(
                    keepends=True
                ):
                    statement += line
                    if sqlite3.complete_statement(statement):
                        db.execute(statement)
                        statement = ""
                if statement.strip():
                    raise ValueError(f"Incomplete AMO migration {number}")
                db.execute(f"PRAGMA user_version={number}")
            db.execute(
                "INSERT OR IGNORE INTO settings VALUES ('salt',?)",
                (dump(secrets.token_hex(32)),),
            )
            self.salt = json.loads(
                db.execute("SELECT value FROM settings WHERE name='salt'").fetchone()[0]
            ).encode()
        if os.name != "nt":
            self.path.chmod(0o600)

    @contextmanager
    def db(self, write=False):
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA secure_delete=ON")
            if write:
                db.execute("BEGIN IMMEDIATE")
            with db:
                yield db
        finally:
            db.close()

    def key(self, *parts):
        return local_key(self.salt, *parts)

    @staticmethod
    def settings(db):
        saved = {
            r[0]: json.loads(r[1])
            for r in db.execute("SELECT name,value FROM settings")
            if r[0] in DEFAULTS
        }
        # Old profiles used a single switch for both. Read-only clients may
        # open such a profile before the running service has upgraded it.
        if "rollouts_enabled" in saved:
            saved.setdefault("receipts_enabled", saved["rollouts_enabled"])
        # The opt-in date, including dates saved by previous versions, is
        # the single source of truth. Never expose it as a writable setting.
        row = db.execute(
            "SELECT value FROM settings WHERE name=?", (BRANCHES_SINCE,)
        ).fetchone()
        if row:
            try:
                saved["monitor_new_branches"] = (
                    datetime.fromisoformat(json.loads(row[0])).tzinfo is not None
                )
            except (TypeError, ValueError):
                saved["monitor_new_branches"] = False
        return DEFAULTS | saved

    def _issue(self, key, seconds):
        with self.db(True) as db:
            db.execute("DELETE FROM pairing WHERE expires<=?", (time.time(),))
            db.execute(
                "INSERT INTO pairing VALUES (?,?)",
                (key, int(time.time()) + seconds),
            )

    def pairing(self):
        code = secrets.token_hex(10)
        self._issue(digest(code), 300)
        return code

    @contextmanager
    def panel_launch(self, origin):
        """Only the explicit local launcher can issue a dashboard handoff."""
        code = "panel-" + secrets.token_hex(20)
        key = self.key("panel-launch", origin, code)
        self._issue(key, 60)

        def pending():
            with self.db() as db:
                return (
                    db.execute(
                        "SELECT 1 FROM pairing WHERE digest=? AND expires>?",
                        (key, time.time()),
                    ).fetchone()
                    is not None
                )

        try:
            yield code, pending
        finally:
            with self.db(True) as db:
                db.execute("DELETE FROM pairing WHERE digest=?", (key,))

    def pair(self, code, origin, *, existing=""):
        launch = code.startswith("panel-")
        key = self.key("panel-launch", origin, code) if launch else digest(code)
        with self.db(True) as db:
            used = db.execute(
                "DELETE FROM pairing WHERE digest=? AND expires>?",
                (key, time.time()),
            )
            if used.rowcount != 1:
                return None
            db.execute("DELETE FROM sessions WHERE expires<=?", (time.time(),))
            if (
                launch
                and existing
                and db.execute(
                    "SELECT 1 FROM sessions WHERE digest=? AND origin=?",
                    (digest(existing), origin),
                ).fetchone()
            ):
                return existing
            token = secrets.token_urlsafe(32)
            db.execute(
                "INSERT INTO sessions VALUES (?,?,?)",
                (digest(token), origin, int(time.time()) + 30 * 86400),
            )
            return token

    def authorized(self, token, origin):
        with self.db() as db:
            return bool(
                db.execute(
                    "SELECT 1 FROM sessions WHERE digest=? AND origin=? AND expires>?",
                    (digest(token), origin, time.time()),
                ).fetchone()
            )
