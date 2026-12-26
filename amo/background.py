"""Opt-in local monitor owned by the AMO service, independent of dashboard clients."""

import asyncio
import json
import os
import sqlite3
import threading
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic

from .codex import session_root
from .codex_history import timestamp
from .monitor_capture import SessionTails, epoch_from
from .monitor_policy import desktop_reminders_on, pause_reason
from .storage import BRANCHES_SINCE, Store, dump, now

INTERVAL = 15
EVALUATE_SECONDS = 300


def reset_epoch(db, *, keep_standalone=False):
    from .monitor_signals import BACKEND_CURSOR, prime_reported_trend, prime_trend
    from .probe_queue import cancel_pending, prime

    cancel_pending(db, keep_standalone=keep_standalone)
    # A new opt-in, resume or data wipe must never replay a disabled interval.
    start = now()
    db.execute(
        "INSERT OR REPLACE INTO settings VALUES ('monitor_since',?)", (dump(start),)
    )
    db.execute("DELETE FROM cursors WHERE id LIKE 'bg:%'")
    prime(db)
    if Store.settings(db)["monitor_enabled"]:
        prime_trend(db, start)
        prime_reported_trend(db, start)
        prime_trend(db, start, BACKEND_CURSOR)


def configure(db, updates):
    before = Store.settings(db)
    if "rollouts_enabled" in updates and "receipts_enabled" not in updates:
        # Preserve the effective receipt preference when splitting the legacy switch.
        db.execute(
            "INSERT OR IGNORE INTO settings VALUES ('receipts_enabled',?)",
            (dump(before["receipts_enabled"]),),
        )
    for key, value in updates.items():
        if key == "monitor_new_branches":
            if not value:
                db.execute("DELETE FROM settings WHERE name=?", (BRANCHES_SINCE,))
            elif not before[key]:
                db.execute(
                    "INSERT OR REPLACE INTO settings VALUES (?,?)",
                    (BRANCHES_SINCE, dump(now())),
                )
            continue
        db.execute("INSERT OR REPLACE INTO settings VALUES (?,?)", (key, dump(value)))
    after = before | updates
    if desktop_reminders_on(before) and not desktop_reminders_on(after):
        # Keep the audit trail, but retire outstanding deliveries, including
        # any leases held by the worker, before committing the preference.
        db.execute(
            """UPDATE monitor_alerts SET delivery_status=?,delivery_token=NULL
            WHERE delivery_status IN ('pending','leased','retry')""",
            ("desktop_muted" if after["reminders_enabled"] else "muted",),
        )
    # The indexer may collect older alerts after a channel is re-enabled.
    # Use a separate cutoff for each channel, preserving the legacy global one.
    for option, cutoff in (
        ("reminders_enabled", "reminders_since"),
        ("desktop_reminders", "desktop_reminders_since"),
        ("reply_reminders", "reply_reminders_since"),
    ):
        if not before[option] and after[option]:
            db.execute(
                "INSERT OR REPLACE INTO settings VALUES (?,?)", (cutoff, dump(now()))
            )
    if after["monitor_enabled"] and any(
        before[k] != after[k]
        for k in ("receipts_enabled", "drift_enabled", "inference_enabled")
    ):
        from .monitor_signals import prime_reported_trend, prime_trend
        from .probe_queue import reset_screen

        reset_screen(db)
        start = now()
        prime_trend(db, start)
        prime_reported_trend(db, start)
    if before["rollouts_enabled"] != after["rollouts_enabled"]:
        from .monitor_catalog import CURSOR

        # Re-establish a quiet baseline after a pause, without replaying
        # changes to the model catalog that happened while auditing was off.
        db.execute("DELETE FROM cursors WHERE id=?", (CURSOR,))
    if before["receipts_enabled"] != after["receipts_enabled"]:
        from .monitor_signals import BACKEND_CURSOR, prime_trend
        from .probe_queue import cancel_pending

        prime_trend(db, now(), BACKEND_CURSOR)
        db.execute("DELETE FROM cursors WHERE id GLOB 'bg:receipt-v1:*'")
        db.execute(
            "DELETE FROM cursors WHERE id GLOB 'bg:probe-*' AND id NOT GLOB 'bg:probe-fixed:*'"
        )
        cancel_pending(db, keep_standalone=True)
    if before["monitor_enabled"] != after["monitor_enabled"] or (
        after["monitor_enabled"] and pause_reason(before) != pause_reason(after)
    ):
        # Synthetic, explicitly requested checks do not read monitored chats.
        # A data wipe still uses the default full cancellation.
        reset_epoch(db, keep_standalone=True)
    elif not before["receipts_enabled"] and after["receipts_enabled"]:
        from .probe_queue import prime

        prime(db)


def coverage(db, since):
    row = db.execute(
        """SELECT count(DISTINCT coalesce(json_extract(record,'$.training_thread'),conversation_id)),
           count(DISTINCT coalesce(json_extract(record,'$.training_message'),id)),
           count(DISTINCT CASE WHEN json_type(record,'$.metadata.background_main')='true'
              AND updated_at>=? THEN coalesce(json_extract(record,'$.training_message'),id) END)
           FROM replies WHERE client='codex' AND source IN ('live','import') AND phase='final'
           AND (json_type(record,'$.metadata.background_main')='true' OR
                json_type(record,'$.metadata.rollout_audited')='true')
           AND json_type(record,'$.features.behavior')='object'""",
        (since,),
    ).fetchone()
    return dict(zip(("threads", "turns", "background_turns"), row, strict=True))


def status(store):
    from .monitor_alerts import list_alerts

    with store.db() as db:
        settings = store.settings(db)
        since = epoch_from(db)
        samples = coverage(db, since)
    enabled = settings["monitor_enabled"]
    reason = pause_reason(settings) if enabled else None
    scan = None
    state = "starting" if enabled else "disabled"
    delivery = {"mode": "dashboard", "available": False, "last_error": None}
    if enabled:
        try:
            snapshot = json.loads(
                (store.root / "monitor-status.json").read_text(encoding="utf8")
            )
            if snapshot["epoch"] == since:
                scan = snapshot["last_scan_at"]
                state, delivery = snapshot["state"], snapshot["delivery"]
                reason = reason or snapshot.get("reason")
                if (datetime.now(UTC) - timestamp(scan)).total_seconds() > 4 * INTERVAL:
                    state, reason = "degraded", "stale_heartbeat"
        except (OSError, ValueError, KeyError, TypeError):
            pass
    if enabled and pause_reason(settings):
        state, reason = "paused", pause_reason(settings)
    if not desktop_reminders_on(settings):
        delivery = dict(delivery, mode="dashboard", last_error=None)
    return {
        "enabled": enabled,
        "running": state == "running",
        "state": state,
        "reason": reason,
        "started_at": since if enabled else None,
        "last_scan_at": scan,
        "interval_seconds": INTERVAL,
        "coverage": samples,
        "alerts": list_alerts(store),
        "delivery": delivery,
    }


class BackgroundMonitor:
    def __init__(self, store, root=None):
        self.store = store
        self.root = Path(root) if root else session_root()
        self.stop = threading.Event()
        self.tails = None
        self.last_eval = self.last_delivery_check = float("-inf")
        self.rollouts_enabled = None
        self.delivery = {"mode": "dashboard", "available": False, "last_error": None}
        self.epoch = None

    def heartbeat(self, state, reason=None):
        payload = {
            "state": state,
            "reason": reason,
            "epoch": self.epoch,
            "last_scan_at": now(),
            "delivery": self.delivery,
        }
        temp = self.store.root / f"monitor-status-{os.getpid()}.tmp"
        temp.write_text(dump(payload), encoding="utf8")
        os.replace(temp, self.store.root / "monitor-status.json")

    def tick(self):
        with self.store.db() as db:
            policy = self.store.settings(db)
            since = epoch_from(db)
        if not policy["monitor_enabled"]:
            self.tails = self.epoch = None
            return
        if not since:
            # Also supports old/manual settings written without an activation epoch.
            with self.store.db(True) as db:
                if not epoch_from(db) and self.store.settings(db)["monitor_enabled"]:
                    reset_epoch(db)
                since = epoch_from(db)
        if since != self.epoch:
            self.epoch, self.tails = since, None
            self.last_eval = self.last_delivery_check = float("-inf")
        if reason := pause_reason(policy):
            self.tails = None
            self.heartbeat("paused", reason)
            return
        if not self.tails:
            self.tails = SessionTails(self.store, self.root, since)
        reason = None
        changed = 0
        try:
            changed, failures = self.tails.scan(policy, self.stop)
            if failures:
                reason = "scan_error"
        except (OSError, ValueError):
            reason = "source_unavailable"
        if self.stop.is_set():
            return
        if self.rollouts_enabled != policy["rollouts_enabled"]:
            self.rollouts_enabled = policy["rollouts_enabled"]
            self.last_eval = float("-inf")
        if changed or monotonic() - self.last_eval >= EVALUATE_SECONDS:
            from .monitor_alerts import update_alerts
            from .probe_queue import discover
            from .receipt_cache import prune

            try:
                update_alerts(self.store, since)
                discover(self.store, since)
                with self.store.db(True) as db:
                    prune(db, datetime.now(UTC))
                self.last_eval = monotonic()
            except (ValueError, OSError, sqlite3.Error, RuntimeError):
                self.last_eval = float("-inf")
                reason = "evaluation_error"
        self.deliver(since)
        self.heartbeat("degraded" if reason else "running", reason)

    def deliver(self, since):
        from .monitor_alerts import mark_delivery, pending_notifications
        from .monitor_notify import delivery_status, notify

        if monotonic() - self.last_delivery_check >= EVALUATE_SECONDS:
            self.delivery = delivery_status(self.store.root)
            self.last_delivery_check = monotonic()
        if not self.delivery["available"]:
            return
        # Acquire one short lease at a time; retain the evidence in the dashboard.
        for _ in range(4):
            if self.stop.is_set():
                break
            pending = pending_notifications(self.store, since, limit=1)
            if not pending:
                break
            alert = pending[0]
            with self.store.db() as db:
                if not db.execute(
                    "SELECT 1 FROM monitor_alerts WHERE id=? AND delivery_token=?",
                    (alert["id"], alert["delivery_token"]),
                ).fetchone():
                    break
            result = notify(alert, self.store.root)
            mark_delivery(
                self.store,
                alert["id"],
                result["delivered"],
                result.get("error"),
                token=alert["delivery_token"],
            )
            self.delivery["last_error"] = result.get("error")
            if not result["delivered"]:
                break

    async def run(self, finished):
        while not finished.is_set():
            try:
                await asyncio.to_thread(self.tick)
            except Exception:  # noqa: BLE001 -- keep the worker alive and expose a sanitized failure
                if self.epoch:
                    try:
                        self.heartbeat("degraded", "scan_error")
                    except OSError:
                        pass
            try:
                timeout = 1 if self.tails and self.tails.backlog else INTERVAL
                await asyncio.wait_for(finished.wait(), timeout=timeout)
            except TimeoutError:
                pass
