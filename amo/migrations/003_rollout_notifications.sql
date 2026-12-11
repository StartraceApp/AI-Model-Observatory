CREATE TABLE rollout_notifications (
 live_thread TEXT NOT NULL, import_thread TEXT NOT NULL, experiment TEXT NOT NULL,
 enrolled INTEGER NOT NULL CHECK(enrolled IN (0,1)), imported_at TEXT NOT NULL,
 PRIMARY KEY(live_thread,experiment,enrolled)
);
