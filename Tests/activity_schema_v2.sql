-- What version 2 of Sources/activity_schema.py adds to version 1, which is activity_schema_v0.sql.
CREATE TABLE activity_reasons (id TEXT PRIMARY KEY, detail TEXT NOT NULL, reason TEXT NOT NULL);
