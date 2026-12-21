"""Weekly public facts. Never fetch or score a model answer in this worker."""

import threading
from datetime import date, timedelta
from time import time

from . import probe_queue as q
from .gray_lab import _Pack

STATE = "gray-weekly-v1"
PREFIX = "gray:weekly:"
RETRY = 6 * 3600


def installed(store, pack_id=None):
    # Keep older test IDs usable after a refresh, without growing the picker forever.
    with store.db() as db:
        if pack_id is not None:
            rows = db.execute(
                "SELECT id,state FROM cursors WHERE id=?", (PREFIX + pack_id,)
            )
        else:
            rows = db.execute(
                "SELECT id,state FROM cursors WHERE id GLOB 'gray:weekly:*' "
                "ORDER BY id DESC LIMIT 13"
            )
        for key, raw in rows:
            try:
                pack = _Pack.model_validate_json(raw)
                if (
                    pack.id.startswith("weekly-")
                    and key == PREFIX + pack.id
                    and pack.target_model is None
                    and pack.published <= date.today()
                ):
                    yield pack
            except ValueError:
                continue


class WeeklyPacks:
    def __init__(self, store):
        self.store = store
        self.lock = threading.Lock()

    def configure(self, automatic):
        with self.store.db(True) as db:
            state = q.setting(db, STATE) or {}
            q.set_value(db, STATE, state | {"automatic": automatic})

    def status(self):
        with self.store.db() as db:
            state = q.setting(db, STATE) or {}
        latest = next(installed(self.store), None)
        due = latest.published + timedelta(days=7) if latest else date.today()
        return {
            "automatic": state.get("automatic") is True,
            "published": latest.published.isoformat() if latest else None,
            "due": due.isoformat(),
            "failed": state.get("failed", False),
            "updating": self.lock.locked(),
        }

    def tick(self):
        if not self.lock.acquire(blocking=False):
            return
        try:
            self._refresh()
        finally:
            self.lock.release()

    def _refresh(self):
        today = date.today()
        with self.store.db() as db:
            state = q.setting(db, STATE) or {}
        if not state.get("automatic") or time() < state.get("retry", 0):
            return
        latest = next(installed(self.store), None)
        if latest and (today - latest.published).days < 7:
            return
        with self.store.db(True) as db:
            state = q.setting(db, STATE) or {}
            if not state.get("automatic") or time() < state.get("retry", 0):
                return
            # Claim before doing any I/O. A crash must not cause a retry loop.
            q.set_value(db, STATE, state | {"retry": time() + RETRY})
        try:
            from .gray_sources import build_pack

            pack = _Pack.model_validate_json(build_pack(today).model_dump_json())
            if (
                not pack.id.startswith("weekly-")
                or pack.published != today
                or pack.target_model is not None
                or (latest and not (_recent(pack) - _recent(latest)))
            ):
                raise ValueError("no fresh general questions")
        except (OSError, ValueError, RuntimeError, TypeError):
            # An unavailable public feed must not stop maintenance or replace a set.
            with self.store.db(True) as db:
                state = q.setting(db, STATE)
                q.set_value(db, STATE, state | {"failed": True})
            return
        with self.store.db(True) as db:
            state = q.setting(db, STATE)
            if not state["automatic"]:
                q.set_value(db, STATE, {"automatic": False})
                return
            db.execute(
                "INSERT OR IGNORE INTO cursors(id,state) VALUES(?,?)",
                (PREFIX + pack.id, pack.model_dump_json()),
            )
            q.set_value(db, STATE, {"automatic": True})


def _recent(pack):
    return {q.question for q in pack.questions if q.group == "recent"}
