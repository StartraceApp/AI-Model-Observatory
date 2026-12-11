CREATE TABLE monitor_alerts (
    id TEXT PRIMARY KEY, kind TEXT NOT NULL, time TEXT NOT NULL, source TEXT NOT NULL,
    title TEXT NOT NULL, evidence TEXT NOT NULL, profile TEXT, epoch TEXT NOT NULL,
    delivery_status TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0,
    next_delivery TEXT NOT NULL DEFAULT '', delivery_token TEXT, delivery_detail TEXT
);
CREATE INDEX monitor_alert_time ON monitor_alerts(time DESC);
CREATE INDEX monitor_alert_delivery ON monitor_alerts(delivery_status,next_delivery,time);
CREATE TABLE monitor_alert_dependencies (
    alert_id TEXT NOT NULL REFERENCES monitor_alerts(id) ON DELETE CASCADE,
    reply_id TEXT NOT NULL REFERENCES replies(id) ON DELETE CASCADE,
    PRIMARY KEY(alert_id,reply_id)
);
CREATE INDEX monitor_alert_dependency_reply ON monitor_alert_dependencies(reply_id);
CREATE TABLE monitor_alert_receipts (
    id TEXT PRIMARY KEY, anchor TEXT NOT NULL REFERENCES replies(id) ON DELETE CASCADE
);
CREATE TABLE monitor_week_checks (
    week_end TEXT PRIMARY KEY, epoch TEXT NOT NULL, row_count INTEGER NOT NULL,
    last_row INTEGER NOT NULL, decided INTEGER NOT NULL
);
CREATE TRIGGER monitor_remove_reply_evidence BEFORE DELETE ON replies BEGIN
    DELETE FROM monitor_alerts WHERE id IN (
        SELECT alert_id FROM monitor_alert_dependencies WHERE reply_id=OLD.id
    ) OR (kind='suspected_routing_change' AND OLD.client='codex' AND OLD.source='live' AND profile=OLD.profile AND time>=OLD.updated_at);
END;
CREATE TRIGGER monitor_retry_changed_week AFTER UPDATE OF record,phase,updated_at ON replies
WHEN NEW.client='codex' AND NEW.source IN ('live','import') BEGIN
    DELETE FROM monitor_week_checks WHERE decided=0 AND (
        (datetime(NEW.updated_at)>=datetime(week_end,'-14 days') AND datetime(NEW.updated_at)<datetime(week_end)) OR
        (datetime(OLD.updated_at)>=datetime(week_end,'-14 days') AND datetime(OLD.updated_at)<datetime(week_end))
    );
END;
