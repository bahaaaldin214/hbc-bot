-- Job history shared by the bot, the CLI and detached workers (SQLite). Applied via executescript.
-- Older databases get the owner columns from migrate_001_owner.sql (see store.py).
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tool TEXT NOT NULL,
    command TEXT NOT NULL,
    args TEXT NOT NULL,
    user_id INTEGER NOT NULL,
    user_name TEXT NOT NULL,
    status TEXT NOT NULL,
    returncode INTEGER,
    created_at REAL NOT NULL,
    started_at REAL,
    ended_at REAL,
    log_path TEXT,
    owner_pid INTEGER,
    pgid INTEGER,
    host TEXT,
    lane TEXT,
    grp TEXT,
    argv TEXT,
    cancel_requested INTEGER NOT NULL DEFAULT 0
);
