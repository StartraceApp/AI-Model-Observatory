CREATE TABLE rollout_behavior_weeks (week_end TEXT PRIMARY KEY, panel_digest TEXT NOT NULL);
CREATE INDEX codex_behavior_completion_idx ON replies(updated_at) WHERE client='codex' AND source IN ('live','import');
