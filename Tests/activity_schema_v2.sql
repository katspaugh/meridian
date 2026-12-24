-- What version 2 of Sources/activity_schema.py adds to version 1, which is activity_schema_v0.sql.
CREATE TABLE activity_reasons (id TEXT PRIMARY KEY, detail TEXT NOT NULL, reason TEXT NOT NULL);
CREATE TRIGGER activity_reasons_follow AFTER UPDATE OF state, detail ON activity
    WHEN NEW.state IS NOT OLD.state OR NEW.detail IS NOT OLD.detail
    BEGIN DELETE FROM activity_reasons WHERE id = NEW.id; END;
