-- Rollback Migration 022: removes feature usage tracking and every event recorded.
BEGIN;
DROP TABLE IF EXISTS feature_events;
DELETE FROM schema_version WHERE version = 22;
COMMIT;
