-- SQLite schema for pump_control.sqlite3

BEGIN;

CREATE TABLE commands (
                    id TEXT PRIMARY KEY, action TEXT NOT NULL, duration_ms INTEGER NOT NULL,
                    state TEXT NOT NULL, created_at REAL NOT NULL, sent_at REAL,
                    finished_at REAL, event TEXT, error TEXT, boot_id TEXT
                );

CREATE TABLE link (
                    id INTEGER PRIMARY KEY CHECK(id=1), collector TEXT, tick REAL NOT NULL DEFAULT 0,
                    last_event REAL NOT NULL DEFAULT 0, payload TEXT NOT NULL DEFAULT '{}',
                    state TEXT NOT NULL DEFAULT 'offline', active_id TEXT,
                    started_at REAL, cooldown_until REAL NOT NULL DEFAULT 0
                );

COMMIT;
