CREATE TABLE settings (name TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE pairing (digest TEXT PRIMARY KEY, expires INTEGER NOT NULL);
CREATE TABLE sessions (digest TEXT PRIMARY KEY, origin TEXT NOT NULL, expires INTEGER NOT NULL);
CREATE TABLE replies (
 id TEXT PRIMARY KEY, client TEXT NOT NULL, source TEXT NOT NULL,
 conversation_id TEXT NOT NULL, message_id TEXT NOT NULL, observed_at TEXT NOT NULL,
 updated_at TEXT NOT NULL, sequence INTEGER NOT NULL, phase TEXT NOT NULL,
 profile TEXT NOT NULL, record TEXT NOT NULL, raw TEXT, review TEXT NOT NULL DEFAULT 'pending'
);
CREATE INDEX time_idx ON replies(observed_at);
CREATE INDEX profile_idx ON replies(profile,observed_at);
CREATE INDEX thread_idx ON replies(conversation_id,observed_at);
CREATE TABLE receipts (id TEXT PRIMARY KEY, reply_id TEXT NOT NULL REFERENCES replies(id) ON DELETE CASCADE);
CREATE TABLE profiles (id TEXT PRIMARY KEY, state TEXT NOT NULL, version INTEGER NOT NULL);
CREATE TABLE baselines (profile TEXT NOT NULL, version INTEGER NOT NULL, created TEXT NOT NULL, state TEXT NOT NULL, PRIMARY KEY(profile,version));
CREATE TABLE diagnostics (id INTEGER PRIMARY KEY, created TEXT NOT NULL, result TEXT NOT NULL);
CREATE TABLE cursors (id TEXT PRIMARY KEY, state TEXT NOT NULL);
CREATE TABLE changes (id INTEGER PRIMARY KEY, reply_id TEXT NOT NULL REFERENCES replies(id) ON DELETE CASCADE, observed_at TEXT NOT NULL, kind TEXT NOT NULL, evidence TEXT NOT NULL);
CREATE INDEX change_reply_idx ON changes(reply_id);

