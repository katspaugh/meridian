-- What version 3 of Sources/activity_schema.py adds to version 2: what Lead owns, asked and did.
CREATE TABLE lead_commitments (stream TEXT PRIMARY KEY, project TEXT NOT NULL, subject TEXT NOT NULL,
    outcome TEXT NOT NULL, waiting_on TEXT NOT NULL, waiting_for TEXT NOT NULL, next_step TEXT NOT NULL,
    check_at REAL NOT NULL, holder TEXT NOT NULL, hold TEXT NOT NULL, state TEXT NOT NULL, result TEXT NOT NULL,
    updated REAL NOT NULL);
CREATE TABLE lead_questions (ask INTEGER PRIMARY KEY, stream TEXT NOT NULL, kind TEXT NOT NULL, pull TEXT NOT NULL,
    asked REAL NOT NULL, status TEXT NOT NULL, requested INTEGER);
CREATE UNIQUE INDEX lead_questions_once ON lead_questions (stream, kind, pull) WHERE status<>'closed';
CREATE TABLE lead_actions (id INTEGER PRIMARY KEY, stream TEXT NOT NULL, kind TEXT NOT NULL, target TEXT NOT NULL,
    key TEXT UNIQUE, state TEXT NOT NULL, text TEXT NOT NULL, reason TEXT NOT NULL, expect TEXT NOT NULL,
    check_at REAL NOT NULL, before TEXT NOT NULL, after TEXT NOT NULL, found TEXT NOT NULL, time REAL NOT NULL);
